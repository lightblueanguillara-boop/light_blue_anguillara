"""Stripe payments: booking checkout, status polling, webhook, and cleanup."""
import asyncio
import html
import logging
import os
from datetime import datetime, timezone, timedelta
from typing import Optional

import stripe
from fastapi import APIRouter, HTTPException, Request, BackgroundTasks

from db import db, get_settings, STRIPE_API_KEY, STRIPE_WEBHOOK_SECRET, FRONTEND_URL
from conflicts import find_conflicts, who
from email_helpers import _eur, owner_email, send_email_async
from ical_service import refresh_calendars
import messaging
import money
import payment_plan
import whatsapp_queue
from models import Booking, BookingCreate, PaymentTransaction, Subscriber
from pricing import BLOCKING_STATUSES, compute_dual_pricing, dates_available
from notifications import notify
from ratelimit import rate_limit

router = APIRouter()
stripe.api_key = STRIPE_API_KEY

# Durata della pagina di pagamento Stripe (minimo consentito da Stripe: 30 minuti).
CHECKOUT_MINUTES = 30
# Le prenotazioni "pending" vengono ripulite solo DOPO la scadenza della sessione Stripe,
# così un ospite che paga all'ultimo minuto non perde mai la prenotazione.
CLEANUP_AFTER_MINUTES = CHECKOUT_MINUTES + 5


def _allowed_origins() -> list:
    raw = os.environ.get('CORS_ORIGINS', '*')
    return [o.strip().rstrip('/') for o in raw.split(',') if o.strip()]


def _return_base_url(origin_url: str) -> str:
    """URL a cui Stripe rimanda l'ospite: solo domini nostri, mai un URL arbitrario."""
    origin = (origin_url or '').rstrip('/')
    allowed = _allowed_origins()
    if origin and ('*' in allowed or origin in allowed):
        return origin
    return FRONTEND_URL


def _obj_get(obj, key):
    """Legge un campo sia da StripeObject sia da dict."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(key)
    return getattr(obj, key, None)


# --- PAGAMENTO RIUSCITO -----------------------------------------------------

async def _mark_paid(session_id: str, payment_intent: Optional[str]):
    """Segna come pagata la transazione e conferma la prenotazione (idempotente)."""
    tx = await db.payment_transactions.find_one({'session_id': session_id}, {'_id': 0})
    if not tx:
        logging.error(f'Pagamento ricevuto per sessione sconosciuta {session_id}')
        return
    if tx.get('payment_status') != 'paid' and (tx.get('metadata') or {}).get('payment_choice') != 'balance':
        # prima di confermare: Airbnb o Booking hanno venduto le stesse notti mentre il link era aperto?
        await refresh_calendars(max_wait=5)
    # aggiornamento atomico: solo il primo chiamante (webhook o polling) procede
    res = await db.payment_transactions.update_one(
        {'session_id': session_id, 'payment_status': {'$ne': 'paid'}},
        {'$set': {'payment_status': 'paid', 'status': 'complete', 'payment_intent_id': payment_intent}},
    )
    if res.modified_count == 0:
        return  # già gestito

    choice = (tx.get('metadata') or {}).get('payment_choice', 'deposit')
    if choice == 'balance':
        await _mark_balance_paid(tx, payment_intent)
        return
    payment = {'payment_status': 'fully_paid' if choice == 'full' else 'deposit_paid',
               'amount_paid': tx.get('amount'),   # quanto è passato davvero da Stripe
               'paid_at': datetime.now(timezone.utc).isoformat()}
    if payment_intent:
        payment['payment_intent_id'] = payment_intent
    settings = await get_settings()
    current = await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})

    if current and not await _can_confirm(current):
        # Prenotazione già chiusa (cancellata, rifiutata, o scaduta con date ormai occupate):
        # NON va riattivata, altrimenti si rischia una doppia prenotazione. Registriamo il
        # pagamento e avvisiamo subito il proprietario, che potrà rimborsare dal pannello.
        await _record_payment_on_closed(current, payment, tx)
        return

    if current and current.get('status') in ('pending', 'awaiting_payment'):
        taken = await find_conflicts(current)
        if taken:
            await _hold_payment(current, payment, tx, taken[0])
            return

    # conferma solo se nel frattempo lo stato non è cambiato (es. cancellata in quel momento)
    query = {'id': tx['booking_id']}
    if current:
        query['status'] = current.get('status')
    r = await db.bookings.update_one(query, {'$set': {'status': 'confirmed', **payment}})
    if current and r.matched_count == 0:
        latest = await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})
        if latest:
            await _record_payment_on_closed(latest, payment, tx)
            return

    if r.matched_count == 0:
        # Non dovrebbe più succedere, ma se succede il gestore DEVE saperlo subito.
        logging.critical(f"Pagamento incassato ma prenotazione {tx['booking_id']} assente (sessione {session_id})")
        await notify('payment_orphan', amount=tx.get('amount'), tag=session_id)
        owner = owner_email(await get_settings())
        if owner:
            subject = '[Light Blue] ATTENZIONE: pagamento senza prenotazione'
            asyncio.create_task(send_email_async(owner, subject, await messaging.owner_alert_html(
                subject,
                f"<p>Stripe ha incassato la sessione <b>{session_id}</b> ma la prenotazione "
                f"<b>{tx['booking_id']}</b> non esiste più. Verifica su Stripe e contatta l'ospite.</p>"),
                key='gestore:pagamento_orfano'))
        return

    booking = await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})
    if booking:
        await _announce_confirmed(booking, settings)


async def _announce_confirmed(booking: dict, settings: dict) -> None:
    """Prenotazione pagata e confermata: messaggi all'ospite e al proprietario."""
    asyncio.create_task(notify('booking_confirmed', booking=booking))
    # il WhatsApp "richiesta accettata, paga qui" non serve più: ha pagato
    await whatsapp_queue.cancel_for_booking(booking['id'], keys=['richiesta_accettata'])
    asyncio.create_task(messaging.invia('prenotazione_confermata', booking, settings=settings))
    asyncio.create_task(messaging.notify_owner('gestore_pagamento_ricevuto',
                                               messaging.booking_vars(booking, settings),
                                               booking=booking, settings=settings))


async def _hold_payment(booking: dict, payment: dict, tx: dict, other: dict) -> None:
    """Pagamento arrivato mentre le stesse notti risultano occupate altrove: i soldi sono registrati, ma la
    prenotazione non si conferma da sola. Il proprietario sceglie dal pannello: conferma, oppure rimborsa."""
    await db.bookings.update_one({'id': booking['id']}, {'$set': {**payment, 'paid_conflict': True}})
    await whatsapp_queue.cancel_for_booking(booking['id'], keys=['richiesta_accettata'])
    logging.critical(f"Pagamento ricevuto con date già occupate: {booking['id']} e {other['id']}")
    await notify('payment_conflict', booking=booking, amount=tx.get('amount'), other=who(other))
    _alert_owner('[Light Blue] ATTENZIONE: pagamento su date già occupate', (
        f"<p>{html.escape(booking.get('guest_name') or 'Un ospite')} ha pagato <b>{tx.get('amount')} €</b> per il "
        f"soggiorno dal {booking.get('check_in')} al {booking.get('check_out')}, ma quelle notti risultano occupate da "
        f"<b>{html.escape(who(other))}</b> (dal {other.get('check_in')} al {other.get('check_out')}).</p>"
        "<p>La prenotazione <b>non</b> è stata confermata e l'ospite non ha ricevuto la conferma. Aprila nel pannello: "
        "se le date le avevi chiuse tu, premi <i>Conferma la prenotazione</i>; altrimenti contatta l'ospite e usa "
        "<i>Cancella e rimborsa</i>.</p>"), key='gestore:pagamento_in_conflitto')


async def _mark_balance_paid(tx: dict, payment_intent: Optional[str]) -> None:
    """Saldo pagato dal link personale: la prenotazione (già confermata con l'acconto) diventa saldata."""
    b = await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})
    amount = round(float(tx.get('amount') or 0), 2)
    now = datetime.now(timezone.utc).isoformat()
    if b:
        res = await db.bookings.update_one(
            {'id': b['id'], 'status': 'confirmed', 'payment_status': 'deposit_paid'},
            {'$set': {'payment_status': 'fully_paid', 'amount_paid': round(money.received(b) + amount, 2),
                      'balance_paid_at': now, 'balance_payment_intent_id': payment_intent}})
        if res.modified_count:
            booking = await db.bookings.find_one({'id': b['id']}, {'_id': 0})
            settings = await get_settings()
            await whatsapp_queue.cancel_for_booking(b['id'], keys=['saldo_richiesto', 'promemoria_saldo'])
            asyncio.create_task(notify('balance_paid', booking=booking, amount=amount))
            asyncio.create_task(messaging.invia('saldo_ricevuto', booking, {'importo_pagato': _eur(amount)},
                                                settings=settings))
            asyncio.create_task(messaging.notify_owner(
                'gestore_saldo_ricevuto', messaging.booking_vars(booking, settings, {'importo_pagato': _eur(amount)}),
                booking=booking, settings=settings))
            return
    # Prenotazione cancellata nel frattempo, o già segnata come saldata a mano: i soldi sono arrivati
    # lo stesso. Li registriamo a parte (senza toccare la prenotazione) e il proprietario deve saperlo subito.
    logging.critical(f"Saldo pagato ma non atteso: prenotazione {tx['booking_id']}, {amount} EUR")
    if b:
        await db.bookings.update_one({'id': b['id']}, {'$push': {'extra_payments': {
            'amount': amount, 'payment_intent_id': payment_intent, 'at': now}}})
    await notify('balance_unexpected', booking=b, amount=amount, tag=tx['session_id'])
    who = html.escape((b or {}).get('guest_name') or 'Un ospite')
    state = 'cancellata' if (b or {}).get('status') == 'cancelled' else 'già segnata come saldata'
    _alert_owner('[Light Blue] ATTENZIONE: saldo pagato su prenotazione non in attesa', (
        f"<p>{who} ha pagato il saldo di <b>{amount:.2f} €</b> (soggiorno dal {(b or {}).get('check_in')} al "
        f"{(b or {}).get('check_out')}), ma la prenotazione era {state}.</p>"
        "<p>Il pagamento è registrato nella scheda della prenotazione. Controlla e, se l'ospite ha pagato due volte "
        "o il soggiorno è annullato, restituisci l'importo dalla Dashboard di Stripe.</p>"),
        key='gestore:saldo_inatteso')


async def _can_confirm(booking: dict) -> bool:
    """Un pagamento può confermare la prenotazione solo se è ancora in attesa di pagamento,
    oppure se è scaduta da poco e nel frattempo le date sono rimaste libere."""
    status = booking.get('status')
    if status in ('pending', 'awaiting_payment', 'confirmed'):
        return True
    if status == 'expired':
        return await dates_available(booking['check_in'], booking['check_out'], exclude_id=booking['id'])
    return False


async def _record_payment_on_closed(booking: dict, payment: dict, tx: dict) -> None:
    """Pagamento arrivato su una prenotazione chiusa: lo registra senza riattivarla e avvisa subito."""
    await db.bookings.update_one({'id': booking['id']}, {'$set': {**payment, 'paid_while_closed': True}})
    logging.critical(f"Pagamento ricevuto su prenotazione chiusa {booking['id']} (stato {booking.get('status')})")
    await notify('payment_on_closed', booking=booking, amount=tx.get('amount'))
    owner = owner_email(await get_settings())
    if owner:
        subject = '[Light Blue] ATTENZIONE: pagamento su prenotazione chiusa'
        asyncio.create_task(send_email_async(owner, subject, await messaging.owner_alert_html(
            subject,
            f"<p>{html.escape(booking.get('guest_name') or 'Un ospite')} ha pagato <b>{tx.get('amount')} €</b> "
            f"per il soggiorno dal {booking.get('check_in')} al {booking.get('check_out')}, ma la prenotazione "
            f"era già chiusa (stato: {html.escape(str(booking.get('status')))}).</p>"
            "<p>La prenotazione <b>non</b> è stata riattivata. Aprila nel pannello e, se le date non sono più "
            "disponibili, usa <i>Cancella e rimborsa</i>.</p>"),
            key='gestore:pagamento_su_chiusa'))


async def _expire_session(session_id: str) -> str:
    """Chiude la pagina di pagamento Stripe. Ritorna lo stato finale ('expired', 'complete', ...).

    Prima la segna come «chiusa da noi»: l'avviso di Stripe (checkout.session.expired) può arrivare in pochi
    millisecondi, prima che il nuovo link sia registrato, e non deve far scadere la prenotazione."""
    await db.payment_transactions.update_one({'session_id': session_id}, {'$set': {'closed_by_us': True}})
    status = await _close_on_stripe(session_id)
    if status != 'expired':      # non chiusa da noi: se scadrà da sola, l'avviso vale
        await db.payment_transactions.update_one({'session_id': session_id}, {'$unset': {'closed_by_us': ''}})
    return status


async def _close_on_stripe(session_id: str) -> str:
    try:
        s = await asyncio.to_thread(stripe.checkout.Session.expire, session_id)
        return _obj_get(s, 'status') or 'expired'
    except Exception:
        # già scaduta o già pagata: leggiamo lo stato reale
        try:
            s = await asyncio.to_thread(stripe.checkout.Session.retrieve, session_id)
            if _obj_get(s, 'payment_status') == 'paid':
                await _mark_paid(session_id, _obj_get(s, 'payment_intent'))
                return 'complete'
            return _obj_get(s, 'status') or 'unknown'
        except Exception as e:
            logging.error(f'Impossibile verificare la sessione Stripe {session_id}: {e}')
            return 'unknown'


async def close_balance_pages(booking_id: str) -> bool:
    """Chiude le pagine Stripe del saldo ancora aperte (prima di cancellare o di segnare a mano come saldata).
    False se una risulta già pagata o Stripe non risponde: in quel caso non si procede."""
    async for tx in db.payment_transactions.find(
            {'booking_id': booking_id, 'metadata.payment_choice': 'balance', 'status': 'open',
             'payment_status': {'$ne': 'paid'}}, {'_id': 0}):
        if await _expire_session(tx['session_id']) != 'expired':
            return False
        await db.payment_transactions.update_one({'session_id': tx['session_id']}, {'$set': {'status': 'expired'}})
    return True


async def latest_tx(booking_id: str) -> Optional[dict]:
    """L'ultima pagina di pagamento creata per la prenotazione (dopo «nuovo link» ce n'è più d'una)."""
    return await db.payment_transactions.find_one({'booking_id': booking_id}, {'_id': 0}, sort=[('created_at', -1)])


async def _release_pending_booking(booking_id: str) -> bool:
    """Elimina una prenotazione dal sito non pagata, dopo aver chiuso la sessione Stripe."""
    tx = await latest_tx(booking_id)
    if tx:
        status = await _expire_session(tx['session_id'])
        if status in ('complete', 'unknown'):
            # pagata, oppure Stripe non raggiungibile: non cancelliamo nulla
            return False
    res = await db.bookings.delete_one({
        'id': booking_id, 'status': 'pending', 'payment_status': 'unpaid', 'source': 'website',
    })
    if tx:
        await db.payment_transactions.update_one(
            {'session_id': tx['session_id']}, {'$set': {'status': 'expired'}}
        )
    return res.deleted_count > 0


# --- RIMBORSI E CONTESTAZIONI (notizie da Stripe) -------------------------------

DISPUTE_REASONS = {
    'fraudulent': "il titolare della carta dice di non aver fatto lui il pagamento",
    'unrecognized': "il titolare della carta non riconosce l'addebito",
    'duplicate': "l'ospite dice di aver pagato due volte",
    'product_not_received': "l'ospite dice di non aver ricevuto il servizio",
    'product_unacceptable': "l'ospite dice che il servizio non era come descritto",
    'credit_not_processed': "l'ospite dice di non aver ricevuto un rimborso promesso",
    'subscription_canceled': "l'ospite dice di aver annullato",
}
DISPUTE_STATUS = {
    'warning_needs_response': 'da gestire', 'needs_response': 'da gestire',
    'warning_under_review': 'in esame', 'under_review': 'in esame',
    'won': 'vinta', 'lost': 'persa', 'warning_closed': 'chiusa',
}


async def _booking_by_payment_intent(pi: Optional[str]) -> Optional[dict]:
    if not pi:
        return None
    b = await db.bookings.find_one({'payment_intent_id': pi}, {'_id': 0})
    if b:
        return b
    tx = await db.payment_transactions.find_one({'payment_intent_id': pi}, {'_id': 0})
    if tx:
        return await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})
    return None


def _alert_owner(subject: str, body_html: str, key: str) -> None:
    """Email urgente al proprietario, in sottofondo."""
    async def _send():
        owner = owner_email(await get_settings())
        if owner:
            await send_email_async(owner, subject, await messaging.owner_alert_html(subject, body_html), key=key)
    asyncio.create_task(_send())


async def _sync_refund(charge) -> None:
    """Rimborso registrato da Stripe (anche fatto dalla Dashboard di Stripe): lo riporta nel pannello."""
    b = await _booking_by_payment_intent(_obj_get(charge, 'payment_intent'))
    if not b:
        logging.warning(f"Rimborso Stripe per un pagamento senza prenotazione ({_obj_get(charge, 'payment_intent')})")
        return
    if b.get('refund_lock'):
        return  # rimborso dal pannello in corso: lo registra il pannello stesso
    from routers.admin.bookings import refunded_by_intent
    pi = _obj_get(charge, 'payment_intent')
    # con acconto + saldo i pagamenti sono due: Stripe dice quanto è stato restituito su QUESTO pagamento
    by_pi = refunded_by_intent(b)
    on_this = round((_obj_get(charge, 'amount_refunded') or 0) / 100.0, 2)
    if on_this <= by_pi.get(pi, 0.0):
        return  # già noto (es. fatto dal pannello)
    by_pi[pi] = on_this
    refunded = round(sum(by_pi.values()), 2)
    full = refunded >= money.received(b) - 0.005
    update = {'refund_amount': refunded, 'refunded_by_pi': by_pi, 'refund_at': datetime.now(timezone.utc).isoformat(),
              'refund_source': 'stripe'}
    if full:
        update['payment_status'] = 'refunded'
    await db.bookings.update_one({'id': b['id']}, {'$set': update})
    logging.info(f"Rimborso da Stripe registrato: {b['id']} {refunded} EUR (totale: {full})")
    await notify('refund_external', booking=b, amount=refunded, full=full)
    name = html.escape(b.get('guest_name') or "l'ospite")
    _alert_owner('[Light Blue] Rimborso fatto da Stripe', (
        f"<p>Su Stripe risulta un rimborso di <b>{refunded:.2f} €</b> a {name} "
        f"(soggiorno dal {b.get('check_in')} al {b.get('check_out')}). L'ho segnato nel pannello.</p>"
        "<p>La prenotazione <b>non</b> è stata cancellata e l'ospite non ha ricevuto messaggi dal sito: "
        "se il soggiorno è annullato, cancellala dal pannello.</p>"), key='gestore:rimborso_stripe')


async def _refund_failed(refund) -> None:
    """Stripe non è riuscito a restituire i soldi (raro: es. carta chiusa)."""
    b = await _booking_by_payment_intent(_obj_get(refund, 'payment_intent'))
    amount = round((_obj_get(refund, 'amount') or 0) / 100.0, 2)
    if b:
        await db.bookings.update_one({'id': b['id']}, {'$set': {
            'refund_failed_at': datetime.now(timezone.utc).isoformat(), 'refund_failed_amount': amount}})
    logging.critical(f"Rimborso fallito: {amount} EUR, prenotazione {(b or {}).get('id')}")
    await notify('refund_failed', booking=b, amount=amount, tag=_obj_get(refund, 'id'))
    who = html.escape((b or {}).get('guest_name') or "l'ospite")
    _alert_owner('[Light Blue] ATTENZIONE: rimborso non riuscito', (
        f"<p>Stripe non è riuscito a restituire <b>{amount:.2f} €</b> a {who} "
        f"(motivo: {html.escape(str(_obj_get(refund, 'failure_reason') or 'non indicato'))}).</p>"
        "<p>I soldi sono tornati sul tuo saldo Stripe: contatta l'ospite e rimborsalo in un altro modo "
        "(per esempio con un bonifico).</p>"), key='gestore:rimborso_fallito')


async def _sync_dispute(dispute, created: bool) -> None:
    """Contestazione (chargeback): l'ospite ha chiesto alla banca di annullare il pagamento."""
    b = await _booking_by_payment_intent(_obj_get(dispute, 'payment_intent'))
    status = _obj_get(dispute, 'status') or ''
    amount = round((_obj_get(dispute, 'amount') or 0) / 100.0, 2)
    reason = DISPUTE_REASONS.get(_obj_get(dispute, 'reason') or '', 'motivo generico')
    due_ts = _obj_get(_obj_get(dispute, 'evidence_details'), 'due_by')
    due = datetime.fromtimestamp(due_ts, timezone.utc).isoformat() if due_ts else None
    if b:
        await db.bookings.update_one({'id': b['id']}, {'$set': {'dispute': {
            'id': _obj_get(dispute, 'id'), 'status': status, 'status_label': DISPUTE_STATUS.get(status, status),
            'amount': amount, 'reason': reason, 'due_by': due,
            'updated_at': datetime.now(timezone.utc).isoformat()}}})
    if created:
        logging.critical(f"Contestazione Stripe: {amount} EUR, prenotazione {(b or {}).get('id')}")
        await notify('payment_dispute', booking=b, amount=amount, tag=_obj_get(dispute, 'id'))
        who = html.escape((b or {}).get('guest_name') or 'un ospite')
        when = ''
        if due_ts:
            d = datetime.fromtimestamp(due_ts, timezone.utc)
            when = f" entro il <b>{d.day:02d}/{d.month:02d}/{d.year}</b>"
        _alert_owner('[Light Blue] ATTENZIONE: pagamento contestato', (
            f"<p>{who} ha contestato con la sua banca un pagamento di <b>{amount:.2f} €</b> "
            f"({html.escape(reason)}).</p>"
            "<p>Stripe ha trattenuto l'importo. Per provare a riaverlo devi rispondere su Stripe"
            f"{when}: apri la Dashboard di Stripe → Pagamenti → Contestazioni e allega le prove "
            "(email di conferma, condizioni accettate, messaggi con l'ospite).</p>"), key='gestore:contestazione')
    elif status in ('won', 'lost'):
        await notify('payment_dispute_closed', booking=b, amount=amount, won=status == 'won',
                     tag=_obj_get(dispute, 'id'))


# --- CLEANUP ------------------------------------------------------------------

async def cleanup_expired_bookings():
    """
    Rimuove le prenotazioni PENDING provenienti dal SITO abbandonate (sessione Stripe scaduta).
    NON tocca le prenotazioni manuali o esterne.
    """
    try:
        cutoff_iso = (datetime.now(timezone.utc) - timedelta(minutes=CLEANUP_AFTER_MINUTES)).isoformat()
        expired = await db.bookings.find({
            'status': 'pending',
            'payment_status': 'unpaid',
            'source': 'website',
            'created_at': {'$lt': cutoff_iso},
        }, {'_id': 0, 'id': 1}).to_list(length=100)
        for b in expired:
            if await _release_pending_booking(b['id']):
                logging.info(f"Cleanup: rimossa prenotazione abbandonata {b['id']}")
    except Exception as e:
        logging.error(f"Cleanup Error: {e}")


async def create_checkout_session(booking: dict, amount: float, payment_choice: str,
                                  return_base: str, expires_ts: int, settings: dict, cancel_url: str = None):
    """Crea la pagina di pagamento Stripe per una prenotazione e registra la transazione."""
    what = {'deposit': 'Acconto soggiorno', 'balance': 'Saldo soggiorno'}.get(payment_choice, 'Soggiorno')
    session = await asyncio.to_thread(
        stripe.checkout.Session.create,
        payment_method_types=['card'],
        line_items=[{
            'price_data': {
                'currency': 'eur',
                'product_data': {'name': f"{what} presso {settings.get('villa_name', 'Light Blue')} "
                                         f"({booking['check_in']} → {booking['check_out']})"},
                'unit_amount': int(round(amount * 100)),
            },
            'quantity': 1,
        }],
        mode='payment',
        customer_email=booking['guest_email'],
        expires_at=expires_ts,
        success_url=f"{return_base}/payment/success?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=cancel_url or f"{return_base}/payment/cancel?session_id={{CHECKOUT_SESSION_ID}}",
        metadata={'booking_id': booking['id'], 'payment_choice': payment_choice},
        # nome e prenotazione visibili anche nella Dashboard di Stripe, sul pagamento
        payment_intent_data={
            'description': f"{what} · {booking.get('guest_name', '')} · {booking['check_in']} → {booking['check_out']} "
                           f"· prenotazione {booking['id']}"[:500],
            'metadata': {'booking_id': booking['id'], 'guest_name': (booking.get('guest_name') or '')[:100]},
        },
    )
    tx = PaymentTransaction(
        session_id=session.id,
        booking_id=booking['id'],
        amount=amount,
        payment_status='initiated',
        status='open',
        metadata={'payment_choice': payment_choice, 'booking_id': booking['id']},
    )
    await db.payment_transactions.insert_one(tx.model_dump())
    return session


# --- ROUTES -------------------------------------------------------------------

@router.post("/bookings/checkout")
async def create_booking_checkout(payload: BookingCreate, request: Request, background_tasks: BackgroundTasks):
    rate_limit(request, 'checkout', 10, 10 * 60)
    background_tasks.add_task(cleanup_expired_bookings)
    if (await get_settings()).get('booking_mode', 'request') != 'instant':
        raise HTTPException(403, 'Le prenotazioni online avvengono su richiesta: invia una richiesta di prenotazione.')

    if await dates_available(payload.check_in, payload.check_out):
        await refresh_calendars()      # libere per quanto ne sappiamo: chiediamo conferma ad Airbnb e Booking
    if not await dates_available(payload.check_in, payload.check_out):
        raise HTTPException(409, 'Date non disponibili')

    pricing = await compute_dual_pricing(payload.check_in, payload.check_out)
    settings = await get_settings()
    deposit_pct = settings.get('deposit_percent', 30.0)
    if payload.payment_choice not in payment_plan.allowed_choices(settings, payload.check_in, payload.is_refundable, 'instant'):
        raise HTTPException(400, 'Questo modo di pagamento non è disponibile per le date o la tariffa scelte.')

    base_price = pricing['refundable_total'] if payload.is_refundable else pricing['non_refundable_total']
    deposit_amount = round(base_price * deposit_pct / 100.0, 2)
    amount = base_price if payload.payment_choice == 'full' else deposit_amount
    amount_cents = int(round(amount * 100))
    if amount_cents < 50:
        raise HTTPException(400, 'Importo non valido')

    booking = Booking(
        guest_name=payload.guest_name.strip(),
        guest_email=payload.guest_email,
        guest_phone=payload.guest_phone,
        check_in=payload.check_in,
        check_out=payload.check_out,
        adults=payload.adults,
        children=payload.children,
        total_price=base_price,
        deposit_amount=deposit_amount,
        payment_choice=payload.payment_choice,
        is_refundable=payload.is_refundable,
        free_cancellation_days=payment_plan.cancel_days(settings),
        status='pending',
        payment_status='unpaid',
        source='website',
        notes=payload.notes,
        consent_newsletter=payload.consent_newsletter,
        terms_accepted_at=datetime.now(timezone.utc).isoformat(),
        **(payment_plan.deposit_fields(payload.check_in, settings) if payload.payment_choice == 'deposit' else {}),
    )
    await db.bookings.insert_one(booking.model_dump())

    # Protezione da doppia prenotazione simultanea: se nel frattempo un'altra richiesta
    # ha occupato le stesse date, vince la prima e questa viene annullata.
    rivals = await db.bookings.find({
        'id': {'$ne': booking.id},
        'status': {'$in': BLOCKING_STATUSES},
        'check_in': {'$lt': booking.check_out},
        'check_out': {'$gt': booking.check_in},
    }, {'_id': 0, 'created_at': 1}).to_list(10)
    if any(r.get('created_at', '') <= booking.created_at for r in rivals):
        await db.bookings.delete_one({'id': booking.id})
        raise HTTPException(409, 'Date non disponibili')

    host_url = _return_base_url(payload.origin_url)
    expires_ts = int((datetime.now(timezone.utc) + timedelta(minutes=CHECKOUT_MINUTES, seconds=30)).timestamp())
    try:
        session = await create_checkout_session(booking.model_dump(), amount, payload.payment_choice, host_url, expires_ts, settings)
    except Exception:
        logging.exception('Stripe session create failed')
        await db.bookings.delete_one({'id': booking.id})
        # il dettaglio tecnico resta nei log: all'ospite un messaggio generico
        raise HTTPException(502, 'Il pagamento non è al momento disponibile. Riprova tra qualche minuto o contattaci.')

    # newsletter solo dopo che la sessione di pagamento è stata creata
    if payload.consent_newsletter:
        existing = await db.subscribers.find_one({'email': payload.guest_email})
        if not existing:
            sub = Subscriber(email=payload.guest_email, name=payload.guest_name, source='booking')
            await db.subscribers.insert_one(sub.model_dump())
        # nuovo consenso esplicito: annulla un'eventuale disiscrizione precedente
        await db.unsubscribed.delete_one({'email': payload.guest_email.lower()})

    return {'url': session.url, 'session_id': session.id, 'booking_id': booking.id, 'amount': amount}


@router.delete("/bookings/checkout/{session_id}")
async def cancel_booking_checkout(session_id: str):
    """
    Chiamato dal frontend quando l'utente annulla il pagamento su Stripe.
    Chiude la sessione Stripe (così non è più pagabile) e libera subito le date.
    """
    tx = await db.payment_transactions.find_one({'session_id': session_id}, {'_id': 0})
    if not tx:
        return {'cancelled': False, 'reason': 'transaction not found'}
    booking = await db.bookings.find_one({'id': tx['booking_id']}, {'_id': 0})
    if not booking:
        return {'cancelled': False, 'reason': 'booking not found'}
    if booking.get('status') != 'pending' or booking.get('payment_status') != 'unpaid':
        return {'cancelled': False, 'reason': 'booking already processed'}
    if booking.get('source') != 'website':
        return {'cancelled': False, 'reason': 'not a website booking'}

    if await _release_pending_booking(tx['booking_id']):
        logging.info(f"Cancel checkout: rimossa prenotazione {tx['booking_id']} (session {session_id})")
        return {'cancelled': True}
    return {'cancelled': False, 'reason': 'payment in progress or completed'}


@router.get("/payments/status/{session_id}")
async def payment_status(session_id: str):
    tx = await db.payment_transactions.find_one({'session_id': session_id}, {'_id': 0})
    if not tx:
        raise HTTPException(404, 'Transaction not found')
    kind = (tx.get('metadata') or {}).get('payment_choice', 'full')
    if tx.get('payment_status') == 'paid':
        return {'payment_status': 'paid', 'status': 'complete', 'booking_id': tx.get('booking_id'), 'kind': kind,
                'booking_confirmed': await _booking_confirmed(tx.get('booking_id'), kind)}

    try:
        session = await asyncio.to_thread(stripe.checkout.Session.retrieve, session_id)
    except Exception as e:
        logging.warning(f'Payment status check failed for {session_id}: {e}')
        return {'payment_status': tx.get('payment_status'), 'status': tx.get('status'), 'booking_id': tx.get('booking_id')}

    paid = _obj_get(session, 'payment_status') == 'paid'
    status = _obj_get(session, 'status')
    if paid:
        await _mark_paid(session_id, _obj_get(session, 'payment_intent'))
        return {'payment_status': 'paid', 'status': status, 'booking_id': tx.get('booking_id'), 'kind': kind,
                'booking_confirmed': await _booking_confirmed(tx.get('booking_id'), kind)}
    await db.payment_transactions.update_one({'session_id': session_id}, {'$set': {'status': status}})
    return {'payment_status': 'unpaid', 'status': status, 'booking_id': tx.get('booking_id'), 'kind': kind}


async def _booking_confirmed(booking_id: str, kind: str = 'full') -> bool:
    """Per la pagina «pagamento riuscito»: la prenotazione è davvero confermata?
    (No se l'ospite ha pagato quando era già chiusa: in quel caso non va scritto «confermata».
    Per il saldo: sì solo se il saldo è stato registrato, non se era inatteso.)"""
    b = await db.bookings.find_one({'id': booking_id}, {'_id': 0, 'status': 1, 'paid_while_closed': 1,
                                                        'payment_status': 1})
    if kind == 'balance':
        return bool(b) and b.get('status') == 'confirmed' and b.get('payment_status') == 'fully_paid'
    return bool(b) and b.get('status') == 'confirmed' and not b.get('paid_while_closed')


@router.post("/webhook/stripe")
async def stripe_webhook(request: Request):
    if not STRIPE_WEBHOOK_SECRET:
        # Senza segreto non possiamo verificare che la richiesta arrivi davvero da Stripe.
        logging.error('Webhook Stripe ricevuto ma STRIPE_WEBHOOK_SECRET non è configurato: ignorato')
        raise HTTPException(503, 'Webhook non configurato')

    body = await request.body()
    sig = request.headers.get('Stripe-Signature', '')
    try:
        event = stripe.Webhook.construct_event(body, sig, STRIPE_WEBHOOK_SECRET)
    except Exception:
        raise HTTPException(400, 'Firma webhook non valida')

    etype, data = event.type, event.data.object
    try:
        if etype in ('checkout.session.completed', 'checkout.session.async_payment_succeeded'):
            if _obj_get(data, 'payment_status') == 'paid':
                await _mark_paid(_obj_get(data, 'id'), _obj_get(data, 'payment_intent'))
        elif etype == 'checkout.session.expired':
            tx = await db.payment_transactions.find_one({'session_id': _obj_get(data, 'id')}, {'_id': 0})
            # solo se è l'ultimo link: un link vecchio, sostituito da uno nuovo, non deve chiudere la prenotazione
            current = await latest_tx(tx['booking_id']) if tx else None
            if tx and tx.get('closed_by_us'):
                # chiusa dal sito (nuovo link, rifiuto, annullo...): chi l'ha chiusa aggiorna già la prenotazione
                await db.payment_transactions.update_one({'session_id': tx['session_id']}, {'$set': {'status': 'expired'}})
            elif tx and current and current['session_id'] == tx['session_id']:
                from routers.booking_requests import expire_awaiting_payment
                await expire_awaiting_payment(tx['booking_id'])
                await db.bookings.delete_one({
                    'id': tx['booking_id'], 'status': 'pending', 'payment_status': 'unpaid', 'source': 'website',
                })
                await db.payment_transactions.update_one(
                    {'session_id': tx['session_id']}, {'$set': {'status': 'expired'}}
                )
        elif etype == 'charge.refunded':
            await _sync_refund(data)
        elif etype == 'refund.failed':
            await _refund_failed(data)
        elif etype in ('charge.dispute.created', 'charge.dispute.updated', 'charge.dispute.closed'):
            await _sync_dispute(data, created=etype == 'charge.dispute.created')
    except Exception:
        logging.exception('Stripe webhook processing error')
        raise HTTPException(500, 'Errore elaborazione webhook')  # Stripe ritenterà
    return {'received': True}
