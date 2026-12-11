from datetime import datetime, timezone, timedelta, date
from typing import Optional
from zoneinfo import ZoneInfo

from db import db, get_settings

# Stati di prenotazione che occupano le date sul calendario.
#  pending          = pagamento online in corso (modalità immediata)
#  request          = richiesta in attesa di risposta del proprietario
#  awaiting_payment = richiesta accettata, in attesa del pagamento dal link
#  blocked          = date chiuse dal proprietario (uso personale, manutenzione...)
BLOCKING_STATUSES = ['pending', 'confirmed', 'external', 'request', 'awaiting_payment', 'blocked']


def daterange(start: str, end: str):
    s = datetime.strptime(start, '%Y-%m-%d').date()
    e = datetime.strptime(end, '%Y-%m-%d').date()
    cur = s
    while cur < e:
        yield cur
        cur += timedelta(days=1)


def rate_for_date(d: date, settings: dict) -> tuple:
    """Tariffa di una notte da tariffe stagionali/base: (prezzo, nome tariffa o None)."""
    rates = settings.get('seasonal_rates', [])
    best = None
    for r in rates:
        sd = r['start_date']
        ed = r['end_date']
        try:
            if len(sd) == 10:
                s = datetime.strptime(sd, '%Y-%m-%d').date()
                e = datetime.strptime(ed, '%Y-%m-%d').date()
                in_range = s <= d <= e
            else:
                sm, sday = map(int, sd.split('-'))
                em, eday = map(int, ed.split('-'))
                s = date(d.year, sm, sday)
                e = date(d.year, em, eday)
                if s <= e:
                    in_range = s <= d <= e
                else:
                    in_range = d >= s or d <= e
            if in_range:
                if best is None or r.get('priority', 1) > best.get('priority', 1):
                    best = r
        except Exception:
            continue
    if best:
        return float(best['price_per_night']), best.get('name')
    return float(settings.get('default_price_per_night', 120.0)), None


def price_for_date(d: date, settings: dict, overrides: Optional[dict] = None) -> float:
    """Prezzo di una notte: prezzo personalizzato dal calendario > tariffa stagionale > prezzo base."""
    if overrides and d.isoformat() in overrides:
        return float(overrides[d.isoformat()])
    return rate_for_date(d, settings)[0]


ROME = ZoneInfo('Europe/Rome')


def last_minute_window(settings: dict, today: Optional[date] = None):
    """Notti in offerta last minute: da oggi a oggi + «giorni di anticipo» (compresi), ora italiana.
    None se l'offerta è spenta, lo sconto è zero o è passata la data di fine (si può prenotare con lo sconto
    fino a quel giorno compreso). Stessa finestra della fascia «Last minute» della home."""
    pct = float(settings.get('last_minute_discount_percent') or 0)
    if not settings.get('last_minute_enabled') or pct <= 0:
        return None
    today = today or datetime.now(ROME).date()
    end_date = (settings.get('last_minute_end_date') or '').strip()
    if end_date and today.isoformat() > end_date:       # l'offerta è scaduta: si spegne da sola
        return None
    return today, today + timedelta(days=int(settings.get('last_minute_window_days', 14))), pct


async def load_price_overrides(start: str, end: str) -> dict:
    """Prezzi personalizzati {YYYY-MM-DD: prezzo} per le notti in [start, end)."""
    docs = await db.price_overrides.find(
        {'date': {'$gte': start, '$lt': end}}, {'_id': 0, 'date': 1, 'price': 1}
    ).to_list(1000)
    return {x['date']: x['price'] for x in docs}


async def compute_dual_pricing(check_in: str, check_out: str):
    """
    Calcola entrambe le tariffe: Rimborsabile e Non Rimborsabile.
    
    Ritorna un dizionario con:
    - refundable_total: prezzo pieno (Rimborsabile)
    - non_refundable_total: prezzo scontato (Non Rimborsabile)
    - nights: numero di notti
    - deposit_amount: acconto calcolato sul totale rimborsabile
    - discount_percent: percentuale di sconto applicata
    - breakdown: elenco prezzi giornalieri

    Last minute: se l'offerta è accesa, ogni notte che cade nella finestra (da oggi a oggi + giorni di anticipo)
    costa il prezzo della notte meno lo sconto last minute. Le altre notti restano a prezzo pieno.
    Lo sconto della tariffa non rimborsabile si applica poi sul totale già scontato.
    """
    settings = await get_settings()
    overrides = await load_price_overrides(check_in, check_out)
    window = last_minute_window(settings)
    total = full_total = 0.0
    nights = lm_nights = 0
    breakdown = []
    for d in daterange(check_in, check_out):
        full = price_for_date(d, settings, overrides)
        p = full
        in_offer = bool(window and window[0] <= d <= window[1])
        if in_offer:
            p = round(full * (1 - window[2] / 100.0), 2)
            lm_nights += 1
        total += p
        full_total += full
        nights += 1
        breakdown.append({'date': d.isoformat(), 'price': p, 'full_price': full, 'last_minute': in_offer})

    deposit_pct = settings.get('deposit_percent', 30.0)
    deposit = round(total * deposit_pct / 100.0, 2)
    
    # Calcolo sconto per tariffa non rimborsabile
    discount_pct = settings.get('non_refundable_discount_percent', 5.0)
    non_refundable_total = round(total * (1 - discount_pct / 100.0), 2)
    
    return {
        'nights': nights,
        'refundable_total': round(total, 2),
        'non_refundable_total': non_refundable_total,
        'deposit_amount': deposit,
        'deposit_percent': deposit_pct,
        'discount_percent': discount_pct,
        'breakdown': breakdown,
        # offerta last minute (0 se nessuna notte è in offerta)
        'last_minute_percent': window[2] if lm_nights else 0,
        'last_minute_nights': lm_nights,
        'last_minute_saving': round(full_total - total, 2),
        'full_total': round(full_total, 2),
    }


async def dates_available(check_in: str, check_out: str, exclude_id: Optional[str] = None) -> bool:
    bookings = await db.bookings.find(
        {'status': {'$in': BLOCKING_STATUSES}}, {'_id': 0}
    ).to_list(10000)
    ci = datetime.strptime(check_in, '%Y-%m-%d').date()
    co = datetime.strptime(check_out, '%Y-%m-%d').date()
    for b in bookings:
        if exclude_id and b.get('id') == exclude_id:
            continue
        bci = datetime.strptime(b['check_in'], '%Y-%m-%d').date()
        bco = datetime.strptime(b['check_out'], '%Y-%m-%d').date()
        if ci < bco and bci < co:
            return False
    return True


def compute_refund_amount(booking: dict) -> dict:
    """
    Logica semplificata di rimborso basata su is_refundable:
    - is_refundable = True:  100% rimborso se cancellato almeno N giorni prima del check-in (N = disdetta gratuita
      in vigore quando è stata fatta la prenotazione, di base 10); 0% altrimenti
    - is_refundable = False: 0% sempre
    """
    import money
    import payment_plan
    is_refundable = booking.get('is_refundable', True)
    total_paid = money.received(booking) if booking.get('payment_status') in ('deposit_paid', 'fully_paid') else 0.0
    
    # Se non è rimborsabile, rimborso sempre 0
    if not is_refundable:
        return {
            'refund': 0.0,
            'percent': 0,
            'reason': 'Tariffa Non Rimborsabile: nessun rimborso',
            'paid': total_paid
        }
    
    # Se è rimborsabile, applica la regola degli N giorni
    limit = payment_plan.booking_cancel_days(booking)
    now = datetime.now(timezone.utc)
    try:
        check_in = datetime.strptime(booking['check_in'], '%Y-%m-%d').replace(tzinfo=timezone.utc)
    except (KeyError, ValueError, TypeError):
        return {'refund': 0.0, 'percent': 0, 'reason': 'Data check-in non valida', 'paid': total_paid}
    
    days_to_checkin = (check_in - now).total_seconds() / (3600 * 24)
    
    pct, reason = 0, ''
    if days_to_checkin >= limit:
        pct, reason = 100, f'Rimborsabile: almeno {limit} giorni dal check-in'
    else:
        pct, reason = 0, f'Rimborsabile: meno di {limit} giorni dal check-in'
    
    refund = round(total_paid * pct / 100.0, 2)
    return {'refund': refund, 'percent': pct, 'reason': reason, 'paid': total_paid}
