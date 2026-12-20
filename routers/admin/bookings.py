"""Bookings CRUD + refund + saldo (link e promemoria)."""
import asyncio
import logging
import uuid
import urllib.parse
from datetime import date, datetime, timezone

import stripe
from fastapi import APIRouter, Depends, HTTPException

from auth import get_current_admin
from db import db, get_settings, STRIPE_API_KEY
from email_helpers import is_placeholder_email, _it_date
import messaging
import payment_plan
import whatsapp_queue
from models import BookingUpdate, PlatformPayoutUpdate, RefundRequest, _validate_iso_date
from pricing import BLOCKING_STATUSES, compute_refund_amount
import money

router = APIRouter()
stripe.api_key = STRIPE_API_KEY

@router.get("/admin/bookings")
async def list_bookings(admin=Depends(get_current_admin)):
    return await db.bookings.find({}, {'_id': 0}).sort('created_at', -1).to_list(10000)

@router.post("/admin/bookings/manual")
async def create_manual_booking(payload: dict, admin=Depends(get_current_admin)):
    """Crea una prenotazione manuale e invia email di conferma all'ospite."""
    try:
        total_price = float(payload.get('total_price', 0))
        deposit_amount = float(payload.get('deposit_amount', 0))

        # Estrazione corretta degli ospiti dal payload inviato dal front-end
        adults = int(payload.get('adults', 2))
        children = int(payload.get('children', 0))

        # Allineamento con la gestione politiche rimborsabili delle email
        is_refundable = bool(payload.get('is_refundable', True))

        guest_email = payload.get('guest_email', '').strip()
        placeholder_email = not guest_email or guest_email == ""

        if placeholder_email:
            guest_email = "manual@booking.com"

        check_in = payload.get('check_in')
        check_out = payload.get('check_out')

        if not check_in or not check_out:
            raise HTTPException(400, "Date check-in e check-out mancanti")
        try:
            _validate_iso_date(check_in)
            _validate_iso_date(check_out)
        except ValueError:
            raise HTTPException(400, "Date non valide (formato AAAA-MM-GG)")
        if check_out <= check_in:
            raise HTTPException(400, "La data di partenza deve essere successiva a quella di arrivo")

        # Controllo sovrapposizione date per nuove prenotazioni manuali
        existing_overlap = await db.bookings.find_one({
            "status": {"$in": BLOCKING_STATUSES},
            "check_in": {"$lt": check_out},
            "check_out": {"$gt": check_in}
        })
        if existing_overlap:
            raise HTTPException(
                400,
                f"Le date richieste si sovrappongono con la prenotazione di {existing_overlap.get('guest_name')} ({_it_date(existing_overlap.get('check_in'))} → {_it_date(existing_overlap.get('check_out'))})"
            )

        settings = await get_settings()

        booking_data = {
            "id": payload.get('id') or f"bk_{uuid.uuid4().hex[:12]}",
            "guest_name": payload.get('guest_name', 'Ospite Manuale'),
            "guest_email": guest_email,
            "guest_phone": payload.get('guest_phone', ''),
            "check_in": check_in,
            "check_out": check_out,
            "adults": adults,
            "children": children,
            "total_price": total_price,
            "deposit_amount": deposit_amount,
            "payment_choice": payload.get('payment_choice', 'full'),
            "is_refundable": is_refundable,
            "free_cancellation_days": payment_plan.cancel_days(settings),
            "status": 'confirmed',
            "payment_status": payload.get('payment_status', 'unpaid'),
            "source": 'manual',
            "notes": payload.get('notes', ''),
            "consent_newsletter": False,
            "created_at": datetime.now(timezone.utc).isoformat()
        }

        await db.bookings.insert_one(booking_data)

        if "_id" in booking_data:
            del booking_data["_id"]

        sent = await messaging.invia('prenotazione_confermata', booking_data, settings=settings)
        return {
            "ok": True,
            "message": "Prenotazione creata con successo",
            "booking": booking_data,
            "email_sent": bool(sent['email']),
            "whatsapp_id": sent['whatsapp_id'],
        }

    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"Errore creazione manuale: {e}")
        raise HTTPException(500, f"Errore durante il salvataggio: {str(e)}")

@router.patch("/admin/bookings/{booking_id}")
async def update_booking(booking_id: str, updates: BookingUpdate, admin=Depends(get_current_admin)):
    decoded_id = urllib.parse.unquote(booking_id)
    patch = updates.model_dump(exclude_unset=True)

    if not patch:
        raise HTTPException(400, 'No fields to update')

    current_b = await db.bookings.find_one({'id': decoded_id})
    if not current_b and decoded_id != booking_id:
        current_b = await db.bookings.find_one({'id': booking_id})

    for k in ('guest_phone', 'adults', 'children', 'notes', 'total_price'):
        if k in patch and patch[k] is None:
            del patch[k]                # campo non compilato: resta com'era
    if 'guest_phone' in patch:
        patch['guest_phone'] = patch['guest_phone'].strip()
    if current_b and 'total_price' in patch:
        patch['total_price'] = round(patch['total_price'], 2)
        if patch['total_price'] != round(float(current_b.get('total_price') or 0), 2):
            await _check_price_editable(current_b)

    if current_b:
        new_check_in = patch.get('check_in', current_b.get('check_in'))
        new_check_out = patch.get('check_out', current_b.get('check_out'))
        new_status = patch.get('status', current_b.get('status'))
        
        if new_status in BLOCKING_STATUSES and new_check_in and new_check_out:
            existing_overlap = await db.bookings.find_one({
                "id": {"$ne": current_b['id']},
                "status": {"$in": BLOCKING_STATUSES},
                "check_in": {"$lt": new_check_out},
                "check_out": {"$gt": new_check_in}
            })
            if existing_overlap:
                raise HTTPException(
                    400,
                    f"Le date modificate si sovrappongono con la prenotazione di {existing_overlap.get('guest_name')} ({_it_date(existing_overlap.get('check_in'))} → {_it_date(existing_overlap.get('check_out'))})"
                )

    if current_b and patch.get('payment_status') and patch['payment_status'] != current_b.get('payment_status'):
        if patch['payment_status'] != 'deposit_paid':
            # segnata a mano come saldata (o altro): il link del saldo ancora aperto non deve più incassare
            from routers.payments import close_balance_pages
            if not await close_balance_pages(current_b['id']):
                raise HTTPException(409, "L'ospite sta pagando il saldo online proprio ora, o Stripe non risponde: "
                                         "ricarica la pagina tra poco.")
        if patch['payment_status'] in PAID_STATES and not current_b.get('paid_at'):
            patch['paid_at'] = datetime.now(timezone.utc).isoformat()   # incasso segnato a mano: data per i Pagamenti
    if current_b and current_b.get('balance_due_days') and 'check_in' in patch:
        patch['balance_due_date'] = payment_plan.due_date(patch['check_in'], current_b['balance_due_days'])

    patch['updated_at'] = datetime.now(timezone.utc).isoformat()
    result = await db.bookings.update_one({'id': decoded_id}, {'$set': patch})
    if result.matched_count == 0 and decoded_id != booking_id:
        await db.bookings.update_one({'id': booking_id}, {'$set': patch})

    updated_booking = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not updated_booking and decoded_id != booking_id:
        updated_booking = await db.bookings.find_one({'id': booking_id}, {'_id': 0})

    if current_b and updated_booking and (patch.get('check_in', current_b.get('check_in')) != current_b.get('check_in')
                                          or patch.get('check_out', current_b.get('check_out')) != current_b.get('check_out')):
        # date spostate: promemoria da rifare per le date nuove, evento del calendario aggiornato
        await messaging.booking_dates_changed(updated_booking['id'])
        updated_booking = await db.bookings.find_one({'id': updated_booking['id']}, {'_id': 0})

    if current_b and 'guest_phone' in patch and patch['guest_phone'] != (current_b.get('guest_phone') or ''):
        await whatsapp_queue.change_phone(current_b['id'], patch['guest_phone'])

    # Il messaggio all'ospite parte solo se cambiano dati che lo riguardano (non per stato/pagamento)
    guest_relevant = {'check_in', 'check_out', 'guest_name', 'guest_email', 'is_refundable', 'adults', 'children',
                      'total_price'}
    changed = current_b and any(k in patch and patch[k] != current_b.get(k) for k in guest_relevant)
    if updated_booking and changed and updated_booking.get('status') == 'confirmed':
        await messaging.invia('prenotazione_modificata', updated_booking)

    return updated_booking

async def _check_price_editable(b: dict) -> None:
    """Il prezzo si cambia a mano solo se non ci sono pagamenti online fatti o in corso: altrimenti incassi,
    saldo e rimborsi non corrisponderebbero più ai soldi passati da Stripe."""
    if b.get('status') == 'external':
        raise HTTPException(400, 'Per Airbnb e Booking scrivi la cifra in «Quanto hai ricevuto», nella scheda della prenotazione.')
    if b.get('payment_intent_id') or await _stripe_payment_intent(b):
        raise HTTPException(409, "Il prezzo non si può cambiare: l'ospite ha già pagato online.")
    if b.get('status') != 'confirmed':
        raise HTTPException(409, 'Il prezzo si può cambiare solo sulle prenotazioni confermate e non pagate online.')


@router.put("/admin/bookings/{booking_id}/platform-payout")
async def set_platform_payout(booking_id: str, payload: PlatformPayoutUpdate, admin=Depends(get_current_admin)):
    """Scrive quanto Airbnb/Booking hanno versato per un soggiorno. Nessun messaggio parte verso gli ospiti."""
    decoded_id = urllib.parse.unquote(booking_id)
    b = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Prenotazione non trovata')
    if b.get('status') != 'external':
        raise HTTPException(400, "L'importo ricevuto si scrive solo sulle prenotazioni di Airbnb e Booking")
    if b['check_in'] > date.today().isoformat():
        raise HTTPException(400, "Potrai scrivere l'importo dal giorno di arrivo")
    await db.bookings.update_one({'id': decoded_id}, {'$set': {
        'platform_payout': None if payload.not_a_stay or payload.amount is None else round(payload.amount, 2),
        'not_a_stay': payload.not_a_stay,
        'updated_at': datetime.now(timezone.utc).isoformat(),
    }})
    return await db.bookings.find_one({'id': decoded_id}, {'_id': 0})


@router.delete("/admin/bookings/{booking_id}")
async def delete_booking(booking_id: str, admin=Depends(get_current_admin)):
    """Archivia/Cancella una prenotazione dal pannello admin."""
    decoded_id = urllib.parse.unquote(booking_id)

    b = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Booking not found')

    if b.get('payment_status') in PAID_STATES and await _stripe_payment_intent(b):
        # pagata online: cancellarla senza rimborso lascerebbe l'ospite senza soldi né soggiorno
        raise HTTPException(409, 'Questa prenotazione è stata pagata online: per cancellarla usa '
                                 '"Cancella e rimborsa" dalla scheda della prenotazione.')
    if b.get('status') in ('pending', 'awaiting_payment'):
        # chiude la pagina di pagamento Stripe ancora aperta, così l'ospite non può più pagare
        from routers.payments import _expire_session, latest_tx
        tx = await latest_tx(b['id'])
        if tx and await _expire_session(tx['session_id']) in ('complete', 'unknown'):
            raise HTTPException(409, 'Il pagamento risulta completato o in verifica: ricarica la pagina e riprova tra poco.')
    from routers.payments import close_balance_pages
    if not await close_balance_pages(decoded_id):
        raise HTTPException(409, "L'ospite sta pagando il saldo online proprio ora, o Stripe non risponde: ricarica la pagina tra poco.")

    settings = await get_settings()

    await db.bookings.update_one(
        {'id': decoded_id},
        {'$set': {
            'status': 'cancelled',
            'cancelled_at': datetime.now(timezone.utc).isoformat(),
        }},
    )

    # i messaggi ancora in coda per questa prenotazione non hanno più senso
    await whatsapp_queue.cancel_for_booking(decoded_id)
    # messaggio di cortesia solo per prenotazioni confermate (niente frase sul rimborso: non ne parte nessuno)
    sent = {'email': None, 'whatsapp_id': None}
    if b.get('status') == 'confirmed':
        sent = await messaging.invia('prenotazione_cancellata', b, {'nota_rimborso': ''}, settings=settings)
    logging.info(f"Prenotazione {decoded_id} archiviata (email inviata: {bool(sent['email'])})")
    return {'ok': True, 'archived': True, 'email_sent': bool(sent['email']), 'whatsapp_id': sent['whatsapp_id']}


PAID_STATES = ('deposit_paid', 'fully_paid')


async def _stripe_payment_intent(b: dict):
    """Pagamento Stripe da cui rimborsare (None se la prenotazione non è stata pagata online)."""
    intents = await _paid_intents(b)
    return intents[0][0] if intents else None


async def _paid_intents(b: dict) -> list:
    """Pagamenti online della prenotazione [(payment_intent, importo)], dal più recente: saldo, poi acconto."""
    out = []
    async for tx in db.payment_transactions.find({'booking_id': b['id'], 'payment_status': 'paid'},
                                                  {'_id': 0}).sort('created_at', -1):
        if not tx.get('payment_intent_id'):
            continue
        if (tx.get('metadata') or {}).get('payment_choice') == 'balance' and \
                tx['payment_intent_id'] != b.get('balance_payment_intent_id'):
            continue   # saldo arrivato quando non era atteso (vedi «extra_payments»): non fa parte dell'incassato
        out.append((tx['payment_intent_id'], round(float(tx.get('amount') or 0), 2)))
    if not out and b.get('payment_intent_id'):
        out.append((b['payment_intent_id'], round(money.received(b), 2)))
    return out


def refunded_by_intent(b: dict) -> dict:
    """Quanto è già stato restituito su ciascun pagamento online. Le prenotazioni di prima (un solo
    pagamento) non hanno il dettaglio: il rimborso registrato vale per il loro unico pagamento."""
    if b.get('refunded_by_pi'):
        return {k: round(float(v or 0), 2) for k, v in b['refunded_by_pi'].items()}
    if b.get('refund_amount') and b.get('payment_intent_id'):
        return {b['payment_intent_id']: round(float(b['refund_amount']), 2)}
    return {}


def _refunded_before(b: dict) -> float:
    """Rimborsi già fatti prima di questo: dalla Dashboard di Stripe (registrati dal webhook) o da un
    rimborso dal pannello rimasto a metà (acconto restituito, saldo no)."""
    if b.get('refunded_by_pi'):
        return round(sum(float(v or 0) for v in b['refunded_by_pi'].values()), 2)
    return round(float(b.get('refund_amount') or 0), 2) if b.get('refund_source') == 'stripe' else 0.0


def _paid_amount(b: dict) -> float:
    return money.received(b)


@router.get("/admin/bookings/{booking_id}/refund-preview")
async def refund_preview(booking_id: str, admin=Depends(get_current_admin)):
    """Quanto ha pagato l'ospite e quanto prevedono le condizioni, prima di cancellare e rimborsare."""
    b = await db.bookings.find_one({'id': urllib.parse.unquote(booking_id)}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Prenotazione non trovata')
    policy = compute_refund_amount(b)
    paid = round(_paid_amount(b), 2)
    before = _refunded_before(b)
    remaining = round(max(0.0, paid - before), 2)
    return {
        'paid': paid,
        'refunded_before': before,     # già rimborsato (es. dalla Dashboard di Stripe)
        'max': remaining,              # quanto si può ancora rimborsare
        'suggested': min(policy['refund'], remaining),
        'reason': policy['reason'],
        'online': bool(await _stripe_payment_intent(b)),
        'already_refunded': b.get('payment_status') == 'refunded',
        'email': not is_placeholder_email(b.get('guest_email')),
    }


@router.post("/admin/bookings/{booking_id}/cancel-refund")
async def cancel_and_refund(booking_id: str, payload: RefundRequest, admin=Depends(get_current_admin)):
    decoded_id = urllib.parse.unquote(booking_id)
    b = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Prenotazione non trovata')
    if b.get('payment_status') == 'refunded' or (b.get('refund_at') and b.get('refund_source') != 'stripe'):
        raise HTTPException(409, 'Questa prenotazione è già stata rimborsata')
    paid = round(_paid_amount(b), 2)   # 0 se non pagata: si può solo cancellare, senza rimborso
    before = _refunded_before(b)       # rimborsi già fatti dalla Dashboard di Stripe
    remaining = round(max(0.0, paid - before), 2)
    refund_amount = round(float(payload.amount), 2) if payload.amount is not None else \
        min(compute_refund_amount(b)['refund'], remaining)
    if refund_amount < 0 or refund_amount > remaining:
        raise HTTPException(400, f'Importo non valido: puoi rimborsare da 0 a {remaining:.2f} €')

    refund_id = None
    by_pi = refunded_by_intent(b)
    if refund_amount > 0:
        intents = await _paid_intents(b)
        if not intents:
            raise HTTPException(400, 'Pagamento non effettuato online: il rimborso va fatto a mano '
                                     '(poi segna la prenotazione come cancellata)')
        from routers.payments import close_balance_pages
        if not await close_balance_pages(decoded_id):
            raise HTTPException(409, "L'ospite sta pagando il saldo online proprio ora, o Stripe non risponde: "
                                     "ricarica la pagina tra poco.")
        # "prenota" il rimborso: due clic ravvicinati non possono generarne due
        lock = await db.bookings.update_one({'id': decoded_id, 'refund_lock': {'$exists': False}},
                                            {'$set': {'refund_lock': datetime.now(timezone.utc).isoformat()}})
        if lock.modified_count == 0:
            raise HTTPException(409, 'Rimborso già in corso')
        # Con acconto + saldo i pagamenti sono due: si restituisce prima dal più recente (il saldo), poi dall'altro.
        # Stessa chiave = Stripe non esegue due volte lo stesso rimborso (es. se la risposta si perde per strada).
        # Dopo un rifiuto netto di Stripe serve una chiave nuova, altrimenti riprovando si riceve lo stesso errore.
        attempt = int(b.get('refund_attempt') or 0)
        left = refund_amount
        for pi, amount in intents:
            take = round(min(left, amount - by_pi.get(pi, 0.0)), 2)
            if take <= 0:
                continue
            key = f'refund-{decoded_id}' + ('' if pi == b.get('payment_intent_id') or len(intents) == 1 else f'-{pi}') \
                + (f'-{attempt}' if attempt else '')
            try:
                refund = await asyncio.to_thread(
                    stripe.Refund.create,
                    payment_intent=pi,
                    amount=int(round(take * 100)),
                    reason='requested_by_customer',
                    idempotency_key=key,
                )
                refund_id = getattr(refund, 'id', None) or refund_id
            except Exception as e:
                # rifiuto netto di Stripe (dati, carta, saldo...) = sì; rete assente o guasto di Stripe (5xx) = no
                definitive = isinstance(e, stripe.error.StripeError) and \
                    not isinstance(e, stripe.error.APIConnectionError) and (getattr(e, 'http_status', None) or 0) < 500
                done = round(refund_amount - left, 2)
                partial = {'refunded_by_pi': by_pi, 'refund_amount': round(sum(by_pi.values()), 2)} if done > 0 else {}
                await db.bookings.update_one({'id': decoded_id}, {'$unset': {'refund_lock': ''},
                                                                  **({'$set': partial} if partial else {}),
                                                                  **({'$inc': {'refund_attempt': 1}} if definitive else {})})
                logging.exception('Stripe refund failed')
                msg = getattr(e, 'user_message', None) or 'Stripe non ha accettato il rimborso'
                if done > 0:
                    msg += f' (restituiti finora {done:.2f} €: riprova per il resto)'
                raise HTTPException(502, f'Rimborso non riuscito: {msg}')
            by_pi[pi] = round(by_pi.get(pi, 0.0) + take, 2)
            left = round(left - take, 2)
            if left <= 0:
                break

    now = datetime.now(timezone.utc).isoformat()
    await db.bookings.update_one(
        {'id': decoded_id},
        {'$set': {
            'status': 'cancelled',
            'cancelled_at': b.get('cancelled_at') or now,
            'payment_status': 'refunded' if refund_amount + before > 0 else b.get('payment_status'),
            'refund_amount': round(refund_amount + before, 2),
            **({'refunded_by_pi': by_pi} if by_pi else {}),
            'refund_id': refund_id or b.get('refund_id'),
            'refund_at': now,
            'refund_source': 'pannello',
            'refund_reason': (payload.reason or '').strip()[:500] or None,
        }, '$unset': {'refund_lock': ''}},
    )

    await whatsapp_queue.cancel_for_booking(decoded_id)
    note = messaging.refund_note(paid, round(refund_amount + before, 2) if paid > 0 else None)
    sent = await messaging.invia('prenotazione_cancellata', b, {'nota_rimborso': note})
    return {'ok': True, 'refund_amount': refund_amount, 'email_sent': bool(sent['email']),
            'whatsapp_id': sent['whatsapp_id']}

@router.get("/admin/payments")
async def list_payments(admin=Depends(get_current_admin)):
    """Pagina Pagamenti: ogni prenotazione con soldi incassati (online o a mano), rimborsi e netto."""
    rows = []
    for b in await db.bookings.find({}, {'_id': 0}).to_list(10000):
        got = money.received(b)
        if got <= 0:
            continue
        rows.append({
            'id': b['id'], 'guest_name': b.get('guest_name'), 'check_in': b.get('check_in'),
            'check_out': b.get('check_out'), 'status': b.get('status'), 'source': b.get('source'),
            'payment_status': b.get('payment_status'), 'online': bool(b.get('payment_intent_id')),
            'payment_intent_id': b.get('payment_intent_id'),
            # data dell'incasso: esatta dai pagamenti nuovi; per i vecchi la più vicina che abbiamo
            'paid_at': b.get('paid_at') or b.get('decided_at') or b.get('created_at'),
            'received': got, 'refunded': money.refunded(b), 'net': money.net(b),
            'refund_at': b.get('refund_at'), 'dispute': (b.get('dispute') or {}).get('status_label'),
        })
    rows.sort(key=lambda r: r.get('paid_at') or '', reverse=True)
    return rows


@router.post("/admin/bookings/{booking_id}/balance-reminder")
async def balance_reminder(booking_id: str, admin=Depends(get_current_admin)):
    decoded_id = urllib.parse.unquote(booking_id)

    b = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Booking not found')

    sent = await messaging.invia('promemoria_saldo', b)
    now = datetime.now(timezone.utc).isoformat()
    await db.bookings.update_one({'id': decoded_id},
                                 {'$set': {'last_reminder_at': now, 'reminders.promemoria_saldo': now}})
    return {'ok': bool(sent['email']), 'email_sent': bool(sent['email']), 'whatsapp_id': sent['whatsapp_id']}


@router.post("/admin/bookings/{booking_id}/balance-link")
async def send_balance_link(booking_id: str, admin=Depends(get_current_admin)):
    """«Manda link del saldo»: email (e WhatsApp in coda) con il link personale per pagare il saldo online.
    Vale anche per le prenotazioni inserite a mano con «Acconto pagato»."""
    decoded_id = urllib.parse.unquote(booking_id)
    b = await db.bookings.find_one({'id': decoded_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Prenotazione non trovata')
    if b.get('status') != 'confirmed' or b.get('payment_status') != 'deposit_paid' or payment_plan.balance_due(b) < 0.5:
        raise HTTPException(409, 'Il link del saldo si manda solo a una prenotazione confermata con «Acconto pagato» '
                                 'e una cifra ancora da saldare.')
    if is_placeholder_email(b.get('guest_email')) and not b.get('guest_phone'):
        raise HTTPException(400, "Manca l'email (e il telefono) dell'ospite: non c'è modo di mandargli il link.")
    if not b.get('balance_token'):
        settings = await get_settings()
        fields = payment_plan.deposit_fields(b['check_in'], settings)
        if b.get('balance_due_date'):
            fields.pop('balance_due_days'), fields.pop('balance_due_date')
        await db.bookings.update_one({'id': decoded_id}, {'$set': fields})
        b.update(fields)
    # un WhatsApp precedente con lo stesso link è superato da questo
    await whatsapp_queue.cancel_for_booking(decoded_id, keys=['saldo_richiesto'])
    sent = await messaging.invia('saldo_richiesto', b)
    now = datetime.now(timezone.utc).isoformat()
    await db.bookings.update_one({'id': decoded_id}, {'$set': {'reminders.saldo_richiesto': now, 'last_reminder_at': now}})
    return {'ok': True, 'email_sent': bool(sent['email']), 'whatsapp_id': sent['whatsapp_id'],
            'link': payment_plan.balance_link(b)}
