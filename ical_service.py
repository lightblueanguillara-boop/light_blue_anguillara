"""iCal helper used by both admin sync endpoint and background scheduler."""
import asyncio
import logging
import uuid
from datetime import date, datetime, timedelta, timezone

import requests
from icalendar import Calendar

from db import db, get_settings
from notifications import notify


HORIZON_DAYS = 363   # con un po' di margine: il limite cade a 365/366 giorni da oggi


def is_airbnb_horizon(src: str, summary, start: date, end: date) -> bool:
    """True solo per la notte che Airbnb chiude da sola in fondo al calendario (tra un anno) e sposta ogni notte:
    resta bloccata ma senza avvisi, altrimenti ogni mattina sembrava arrivare una prenotazione.

    La scritta «Not available» da sola NON basta: in questo calendario Airbnb la usa anche per le prenotazioni vere
    (verificato con il proprietario il 2026-12-20). Se una prenotazione vera cade proprio su quella notte, l'avviso
    arriva qualche giorno dopo, quando la data esce dal limite.
    """
    return (src == 'airbnb' and 'not available' in str(summary or '').lower()
            and (end - start).days == 1 and (start - date.today()).days >= HORIZON_DAYS)


async def _started_stay(src: str, start: date, end: date):
    """Soggiorno già iniziato che la piattaforma ora mostra accorciato (toglie le notti passate), con lo stesso
    codice o con uno nuovo: si riconosce dalla stessa partenza. Serve a non perdere notti e importo ricevuto."""
    today = date.today().isoformat()
    if end.isoformat() <= today:
        return None
    return await db.bookings.find_one(
        {'source': src, 'status': 'external', 'check_out': end.isoformat(),
         'check_in': {'$lt': min(today, start.isoformat())}}, {'_id': 0})


_sync_lock = asyncio.Lock()      # una lettura alla volta
FRESH_SECONDS = 60               # letti da meno di un minuto: non serve richiederli ad Airbnb/Booking


async def ical_sync_run():
    """Legge i calendari e controlla se sono nate doppie prenotazioni."""
    async with _sync_lock:
        result = await _sync()
    # fuori dal blocco: chiudere un link di pagamento può richiedere a sua volta calendari aggiornati
    await _check_conflicts()
    return result


async def _check_conflicts() -> None:
    from conflicts import check_conflicts
    try:
        await check_conflicts()
    except Exception:
        logging.exception('Controllo delle doppie prenotazioni non riuscito')


def _is_fresh(s: dict) -> bool:
    try:
        age = datetime.now(timezone.utc) - datetime.fromisoformat(s['last_ical_sync_at'])
    except (KeyError, TypeError, ValueError):
        return False
    return age < timedelta(seconds=FRESH_SECONDS)


async def refresh_calendars(max_wait: float = 8) -> None:
    """Aggiorna i calendari subito prima di un passo importante (richiesta, accettazione, link, pagamento).

    Non solleva mai errori e non fa aspettare più di `max_wait` secondi: se Airbnb o Booking non rispondono si
    prosegue con le date già note (come prima) e la lettura finisce da sola in sottofondo."""
    try:
        s = await get_settings()
        if not (s.get('ical_airbnb_url') or s.get('ical_booking_url')) or _is_fresh(s):
            return

        async def run():
            async with _sync_lock:
                if _is_fresh(await get_settings()):
                    return              # letti da un'altra richiesta mentre aspettavamo
                await _sync()
            await _check_conflicts()

        task = asyncio.create_task(run())
        _background.add(task)
        task.add_done_callback(_refresh_done)
        done, _ = await asyncio.wait({task}, timeout=max_wait)
        if not done:
            logging.warning('Calendari lenti a rispondere: proseguo con le date già note')
    except Exception:
        logging.exception('Aggiornamento dei calendari non riuscito: proseguo con le date già note')


_background: set = set()


def _refresh_done(task: asyncio.Task) -> None:
    _background.discard(task)
    if not task.cancelled() and task.exception():
        logging.error('Aggiornamento dei calendari non riuscito', exc_info=task.exception())


async def _sync():
    s = await get_settings()
    urls = [
        ('airbnb', s.get('ical_airbnb_url', '')),
        ('booking', s.get('ical_booking_url', '')),
    ]
    imported = 0
    new_external_ids = []
    synced_sources = []   # piattaforme scaricate con successo
    errors = []
    replaced = []         # stesso soggiorno, tornato con un codice nuovo: la copia vecchia va tolta
    inserted = []         # prenotazioni esterne comparse per la prima volta (per le notifiche)

    for src, url in urls:
        if not url:
            continue
        try:
            logging.info(f"Inizio sincronizzazione iCal per {src}...")
            r = await asyncio.to_thread(lambda u=url: requests.get(u, timeout=15))
            
            if r.status_code != 200:
                logging.error(f"Errore download iCal {src}: Status {r.status_code}")
                errors.append(f"{src}: HTTP {r.status_code}")
                continue

            cal = Calendar.from_ical(r.content)
            if not any(c.name == 'VEVENT' for c in cal.walk()) and await _has_future_external(src):
                # Calendario arrivato vuoto ma abbiamo ancora prenotazioni future da questa
                # piattaforma: quasi sempre è un errore temporaneo di Airbnb/Booking. Non
                # cancelliamo nulla (meglio una data bloccata in più che una doppia prenotazione):
                # lo trattiamo come un download fallito, così dopo un'ora arriva l'avviso.
                logging.warning(f"Calendario {src} vuoto ma con prenotazioni future: date mantenute")
                errors.append(f"{src}: calendario vuoto, date mantenute per sicurezza")
                continue
            synced_sources.append(src)
            blocks = 0
            for comp in cal.walk():
                if comp.name == 'VEVENT':
                    try:
                        dtstart = comp.get('dtstart')
                        dtend = comp.get('dtend')
                        
                        if not dtstart or not dtend:
                            continue

                        # Estrazione robusta della data
                        start = dtstart.dt
                        end = dtend.dt

                        if isinstance(start, datetime):
                            start = start.date()
                        if isinstance(end, datetime):
                            end = end.date()

                        uid = str(comp.get('uid', uuid.uuid4()))
                        booking_id = f"ext-{src}-{uid}"

                        horizon = is_airbnb_horizon(src, comp.get('summary'), start, end)
                        before = await db.bookings.find_one({'id': booking_id}, {'_id': 0, 'horizon_block': 1})

                        started = await _started_stay(src, start, end)
                        kept = {}
                        if started:
                            start = date.fromisoformat(started['check_in'])
                            if started['id'] != booking_id:
                                replaced.append(started['id'])
                                kept = {k: started[k] for k in ('platform_payout', 'not_a_stay') if k in started}

                        # LOGICA DI PROTEZIONE PREZZO:
                        # $set aggiorna solo i campi dinamici (date/stato)
                        # $setOnInsert scrive i campi statici SOLO alla creazione del record
                        await db.bookings.update_one(
                            {'id': booking_id}, 
                            {
                                '$set': {
                                    'check_in': start.isoformat(),
                                    'check_out': end.isoformat(),
                                    'status': 'external',
                                    'source': src,
                                    'horizon_block': horizon,
                                },
                                '$unset': {'external_block': ''},   # campo della versione precedente
                                '$setOnInsert': {
                                    'id': booking_id,
                                    'guest_name': f"Ospite {src.capitalize()}",
                                    'guest_email': f"sync-{src}-{imported}@lightblue-anguillara.it",
                                    'total_price': 0,
                                    'deposit_amount': 0,
                                    'payment_status': 'unpaid',
                                    'created_at': datetime.now(timezone.utc).isoformat(),
                                    **kept,
                                }
                            }, 
                            upsert=True
                        )
                        
                        new_external_ids.append(booking_id)
                        blocks += horizon
                        # nuova, oppure una notte limite che si è rivelata una prenotazione vera
                        if not horizon and not started and (before is None or before.get('horizon_block')):
                            inserted.append(booking_id)
                        imported += 1
                        
                    except Exception as vevent_error:
                        logging.warning(f"Salto un evento iCal per errore parsing: {vevent_error}")
                        continue
            if src == 'airbnb':
                logging.info(f"Calendario airbnb: {blocks} notti al limite dei 12 mesi (senza avviso)")

        except Exception as e:
            logging.exception(f'Errore critico durante sync iCal per {src}: {e}')
            errors.append(f"{src}: {type(e).__name__}")
            if src in synced_sources:
                synced_sources.remove(src)

    # Pulizia: eliminiamo le prenotazioni esterne non più presenti nel calendario,
    # SOLO per le piattaforme scaricate correttamente. Se un download fallisce
    # (Airbnb/Booking irraggiungibili) le date restano bloccate: meglio una data
    # bloccata in più che una doppia prenotazione.
    removed = []
    if synced_sources:
        # I soggiorni FINITI restano (le piattaforme li tolgono dal calendario, ma servono per notti e incassi),
        # e così quelli in corso di cui il proprietario ha già scritto l'importo ricevuto.
        today = date.today().isoformat()
        await db.bookings.delete_many({'id': {'$in': [i for i in replaced if i not in new_external_ids]}})
        stale_query = {'source': {'$in': synced_sources}, 'status': 'external', 'id': {'$nin': new_external_ids},
                       '$or': [{'horizon_block': True},
                               {'check_out': {'$gt': today}, 'platform_payout': None}]}
        removed = await db.bookings.find(stale_query, {'_id': 0}).to_list(500)
        await db.bookings.delete_many(stale_query)

    await _notify_changes(s, urls, synced_sources, inserted, removed)

    # Aggiornamento statistiche nel database
    await db.settings.update_one(
        {'id': 'global'},
        {'$set': {
            'last_ical_sync_at': datetime.now(timezone.utc).isoformat(),
            'last_ical_sync_count': imported,
            'last_ical_sync_errors': errors,
        }},
    )
    
    logging.info(f"Sincronizzazione iCal completata: {imported} eventi, errori: {errors or 'nessuno'}")
    return {'imported': imported, 'errors': errors, 'at': datetime.now(timezone.utc).isoformat()}


async def _has_future_external(src: str) -> bool:
    """True se ci sono prenotazioni di questa piattaforma non ancora concluse."""
    today = date.today().isoformat()
    return await db.bookings.count_documents(
        {'source': src, 'status': 'external', 'check_out': {'$gt': today}}, limit=1) > 0


MAX_NOTIFY_PER_SYNC = 5
FAIL_NOTIFY_AFTER = timedelta(hours=1)


async def _notify_changes(s: dict, urls, synced_sources, inserted_ids, removed) -> None:
    """Notifiche 6, 7 e 8. La prima sincronizzazione di un calendario non genera avvisi
    (altrimenti arriverebbe una notifica per ogni prenotazione già esistente)."""
    today = date.today().isoformat()
    initialized = set(s.get('ical_initialized') or [])
    newly_initialized = [src for src in synced_sources if src not in initialized]

    for src in synced_sources:
        if src not in initialized:
            continue
        new_docs = await db.bookings.find({'id': {'$in': inserted_ids}, 'source': src, 'check_out': {'$gte': today}},
                                          {'_id': 0}).sort('check_in', 1).to_list(MAX_NOTIFY_PER_SYNC)
        for b in new_docs:
            await notify('external_new', booking=b)
        gone = sorted([b for b in removed if b.get('source') == src and not b.get('horizon_block') and b.get('check_out', '') >= today],
                      key=lambda b: b['check_in'])[:MAX_NOTIFY_PER_SYNC]
        for b in gone:
            await notify('external_removed', booking=b)

    # calendario illeggibile da almeno un'ora
    fail = dict(s.get('ical_fail') or {})
    now = datetime.now(timezone.utc)
    for src, url in urls:
        if not url or src in synced_sources:
            fail.pop(src, None)
            continue
        state = fail.get(src) or {'since': now.isoformat(), 'notified': False}
        if not state.get('notified') and now - datetime.fromisoformat(state['since']) >= FAIL_NOTIFY_AFTER:
            await notify('ical_failing', source=src, tag=src)
            state['notified'] = True
        fail[src] = state

    update = {'ical_fail': fail}
    if newly_initialized:
        update['ical_initialized'] = sorted(initialized | set(newly_initialized))
    await db.settings.update_one({'id': 'global'}, {'$set': update})
