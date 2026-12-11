"""Come paga l'ospite: regole comuni a sito, pannello, messaggi e promemoria.

Tre modi (le impostazioni sono in «Prezzi e offerte» del pannello):
  full      tutto online con Stripe (sempre disponibile)
  deposit   acconto online subito, saldo online con un link personale entro `balance_due_days` giorni
            prima dell'arrivo (acceso con `deposit_enabled`)
  property  tutto in struttura all'arrivo, nessun pagamento online (acceso con `pay_at_property_enabled`,
            solo con le prenotazioni su richiesta: il proprietario approva ogni richiesta)

Acconto e pagamento in struttura valgono solo per la tariffa rimborsabile (la non rimborsabile è scontata
proprio perché si paga subito per intero). L'acconto serve solo se il saldo scade dopo oggi: chi prenota
a ridosso dell'arrivo paga tutto.
"""
import secrets
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import money
from db import FRONTEND_URL

ROME = ZoneInfo('Europe/Rome')
BALANCE_NOTICE_DAYS = 3
FREE_CANCEL_DAYS = 10   # disdetta gratuita della tariffa rimborsabile, se non impostata


def cancel_days(settings: dict) -> int:
    """Giorni di disdetta gratuita impostati ora in «Prezzi e offerte» (valgono per le prenotazioni nuove)."""
    try:
        return max(0, int(settings.get('free_cancellation_days') or FREE_CANCEL_DAYS))
    except (TypeError, ValueError):
        return FREE_CANCEL_DAYS


def booking_cancel_days(b: dict) -> int:
    """Giorni di disdetta gratuita di una prenotazione: quelli in vigore quando è stata fatta
    (le prenotazioni di prima, senza il dato, hanno i 10 giorni di allora)."""
    try:
        return int(b['free_cancellation_days']) if b.get('free_cancellation_days') is not None else FREE_CANCEL_DAYS
    except (TypeError, ValueError):
        return FREE_CANCEL_DAYS      # il link del saldo parte 3 giorni prima della scadenza
DEFAULT_DUE_DAYS = 10


def today() -> date:
    return datetime.now(ROME).date()


def due_days(settings: dict) -> int:
    try:
        return max(1, min(60, int(settings.get('balance_due_days') or DEFAULT_DUE_DAYS)))
    except (TypeError, ValueError):
        return DEFAULT_DUE_DAYS


def due_date(check_in: str, days: int) -> str:
    return (date.fromisoformat(check_in) - timedelta(days=int(days))).isoformat()


def deposit_possible(settings: dict, check_in: str, is_refundable: bool) -> bool:
    pct = float(settings.get('deposit_percent') or 0)
    return (bool(settings.get('deposit_enabled')) and is_refundable and 0 < pct < 100
            and due_date(check_in, due_days(settings)) > today().isoformat())


def allowed_choices(settings: dict, check_in: str, is_refundable: bool, mode: str) -> list:
    """Modi di pagamento che l'ospite può scegliere per queste date e questa tariffa."""
    choices = ['full']
    if deposit_possible(settings, check_in, is_refundable):
        choices.append('deposit')
    if settings.get('pay_at_property_enabled') and is_refundable and mode == 'request':
        choices.append('property')
    return choices


def deposit_fields(check_in: str, settings: dict) -> dict:
    """Dati da salvare su una prenotazione con acconto: scadenza del saldo e link personale."""
    days = due_days(settings)
    return {'balance_due_days': days, 'balance_due_date': due_date(check_in, days),
            'balance_token': secrets.token_urlsafe(18)}


NO_DEPOSIT = {'balance_due_days': None, 'balance_due_date': None, 'balance_token': None}


def balance_link(b: dict) -> str:
    return f"{FRONTEND_URL}/saldo/{b['balance_token']}" if b.get('balance_token') else ''


def amount_now(b: dict) -> float:
    """Quanto paga l'ospite con il primo link (acconto o totale)."""
    if b.get('payment_choice') == 'deposit':
        return round(float(b.get('deposit_amount') or 0), 2)
    return round(float(b.get('total_price') or 0), 2)


def balance_due(b: dict) -> float:
    """Quanto resta da pagare (0 se non c'è nulla da saldare)."""
    total = float(b.get('total_price') or 0)
    ps, choice = b.get('payment_status'), b.get('payment_choice')
    if ps == 'deposit_paid':
        return round(max(0.0, total - money.received(b)), 2)
    if ps == 'unpaid' and choice == 'deposit':
        return round(max(0.0, total - amount_now(b)), 2)     # previsto, prima che arrivi l'acconto
    if ps == 'unpaid' and choice == 'property':
        return round(total, 2)
    return 0.0
