"""Doppie prenotazioni: le stesse notti occupate da due prenotazioni diverse.

Succede quando Airbnb o Booking.com vendono date già prese altrove prima che i calendari si aggiornino.
Dopo ogni lettura dei calendari `check_conflicts()`:
  - avvisa subito il proprietario, una volta sola per conflitto (notifica urgente + email);
  - chiude il link di pagamento dell'ospite del sito che non ha ancora pagato.
Nessuna prenotazione viene cancellata e nessun messaggio parte verso gli ospiti: decide il proprietario.

Limite noto: Airbnb segna allo stesso modo prenotazioni e date chiuse a mano, quindi un conflitto può essere
solo una chiusura fatta dal proprietario per proteggere una prenotazione. I testi lo dicono.
"""
import html
import logging
from datetime import date, datetime, timezone

from pymongo.errors import DuplicateKeyError

import whatsapp_queue
from db import db
from notifications import notify, periodo, piattaforma
from pricing import BLOCKING_STATUSES


def _overlap(a: dict, b: dict) -> bool:
    return a['check_in'] < b['check_out'] and b['check_in'] < a['check_out']


def _same_dates(a: dict, b: dict) -> bool:
    return a['check_in'] == b['check_in'] and a['check_out'] == b['check_out']


async def find_conflicts(booking: dict) -> list:
    """Altre prenotazioni sulle stesse notti. La notte limite di Airbnb (tra 12 mesi) non è una prenotazione."""
    return await db.bookings.find({
        'id': {'$ne': booking['id']}, 'status': {'$in': BLOCKING_STATUSES}, 'horizon_block': {'$ne': True},
        'check_in': {'$lt': booking['check_out']}, 'check_out': {'$gt': booking['check_in']},
    }, {'_id': 0}).sort('check_in', 1).to_list(20)


def who(b: dict) -> str:
    """Chi occupa le date, in parole semplici."""
    if b.get('status') == 'external':
        return piattaforma(b.get('source'))
    if b.get('status') == 'blocked':
        return 'date chiuse dal pannello'
    return (b.get('guest_name') or '').strip() or 'un altro ospite'


def _is_conflict(ext: dict, other: dict) -> bool:
    if other['id'] == ext['id'] or other.get('horizon_block') or not _overlap(ext, other):
        return False
    if other['status'] == 'external':
        return ext['source'] < other['source']      # piattaforme diverse, ogni coppia una volta sola
    if other['status'] == 'blocked':
        return not _same_dates(ext, other)           # stesse date chiuse ovunque dal proprietario: normale
    return True


def _key(ext: dict, other: dict) -> str:
    """Dalle date e non dall'id delle piattaforme, che può cambiare da una lettura all'altra."""
    def part(b):
        return f"{b['source']}:{b['check_in']}:{b['check_out']}" if b['status'] == 'external' else b['id']
    return f'{part(ext)}|{part(other)}'


async def _stop_payment(b: dict) -> str:
    """Chiude il link di chi non ha ancora pagato: 'closed', 'released' (mai confermata, tolta), 'paid', 'open'."""
    from routers.payments import _expire_session, _release_pending_booking, latest_tx

    async def paid_now():
        now = await db.bookings.find_one({'id': b['id']}, {'_id': 0, 'payment_status': 1})
        return bool(now) and now.get('payment_status') != 'unpaid'

    if b['status'] == 'pending':
        if await _release_pending_booking(b['id']):
            return 'released'
        return 'paid' if await paid_now() else 'open'
    tx = await latest_tx(b['id'])
    if tx and b.get('conflict_closed_session') != tx['session_id']:
        status = await _expire_session(tx['session_id'])
        if status == 'complete':
            return 'paid' if await paid_now() else 'open'
        if status != 'expired':
            return 'open'
        await db.bookings.update_one({'id': b['id']}, {'$set': {'conflict_closed_session': tx['session_id']}})
        # il WhatsApp con il link ormai chiuso non va più inviato
        await whatsapp_queue.cancel_for_booking(b['id'], keys=['richiesta_accettata'])
        logging.warning(f"Doppia prenotazione: chiuso il link di pagamento di {b['id']}")
    return 'closed'


def describe(ext: dict, other: dict, link: str = None) -> str:
    """Testo dell'avviso (notifica ed email)."""
    p = piattaforma(ext['source'])
    a, b = periodo(ext['check_in'], ext['check_out']), periodo(other['check_in'], other['check_out'])
    if other['status'] == 'external':
        q = piattaforma(other['source'])
        return (f"{p} {a} e {q} {b} occupano le stesse notti. Se non hai chiuso tu quelle date e le due piattaforme "
                "non sono collegate tra loro, contatta subito gli ospiti.")
    if other['status'] == 'blocked':
        return f"{p} occupa le notti {a}, ma dal pannello avevi chiuso le date {b}. Controlla la prenotazione su {p}."
    text = f"{p} occupa le notti {a}, già di {who(other)} ({b}). "
    if other['status'] == 'request':
        return text + 'La richiesta non è ancora accettata: controlla e rispondi all\'ospite.'
    if other['status'] in ('awaiting_payment', 'pending'):
        return text + ("Non aveva ancora pagato: ho chiuso il suo link di pagamento. Controlla e rispondi all'ospite."
                       if link == 'closed' else
                       "Non sono riuscito a chiudere il suo link di pagamento: controlla subito.")
    return text + f"Se non hai chiuso tu le date su {p}, contatta subito gli ospiti."


async def alert(ext: dict, other: dict, link: str = None) -> None:
    from routers.payments import _alert_owner
    text = describe(ext, other, link)
    booking = ext if other['status'] in ('external', 'blocked') else other
    logging.critical(f"Doppia prenotazione: {ext['id']} e {other['id']}")
    await notify('double_booking', booking=booking, text=text, tag=_key(ext, other))
    _alert_owner('[Light Blue] ATTENZIONE: possibile doppia prenotazione', (
        f"<p>{html.escape(text)}</p>"
        "<p>Non ho cancellato nulla e non ho scritto agli ospiti: decidi tu quale prenotazione tenere.</p>"),
        key='gestore:doppia_prenotazione')


async def check_conflicts() -> int:
    """Confronta le prenotazioni di Airbnb/Booking con tutte le altre. Ritorna quanti conflitti ci sono ora."""
    today = date.today().isoformat()
    live = await db.bookings.find({'status': {'$in': BLOCKING_STATUSES}, 'check_out': {'$gt': today}},
                                  {'_id': 0}).to_list(10000)
    keys = []
    for ext in (b for b in live if b['status'] == 'external' and not b.get('horizon_block')):
        for other in live:
            if not _is_conflict(ext, other):
                continue
            try:
                link = None
                if other['status'] in ('pending', 'awaiting_payment'):
                    link = 'paid' if other.get('payment_status') != 'unpaid' else await _stop_payment(other)
                    if link == 'released':
                        continue        # non era confermata e non può più pagare: nessun conflitto
                key = _key(ext, other)
                keys.append(key)
                try:
                    await db.conflict_alerts.insert_one({'_id': key, 'at': datetime.now(timezone.utc).isoformat()})
                except DuplicateKeyError:
                    continue            # già avvisato
                if link != 'paid':      # pagata: l'avviso «pagamento da decidere» è già partito
                    await alert(ext, other, link)
            except Exception:
                logging.exception(f"Controllo doppia prenotazione non riuscito per {other.get('id')}")
                keys.append(_key(ext, other))
    # conflitti risolti: se si ripresentano, si avvisa di nuovo
    await db.conflict_alerts.delete_many({'_id': {'$nin': keys}})
    return len(keys)
