"""Soldi di una prenotazione: quanto è stato incassato davvero, quanto restituito, quanto resta.

Usato da Panoramica (guadagni) e dalla pagina Pagamenti, così i due numeri coincidono sempre.
"""

NO_MONEY_SOURCES = ('airbnb', 'booking', 'block')   # incassano le piattaforme, non il sito


def _f(v) -> float:
    try:
        return float(v or 0)
    except (TypeError, ValueError):
        return 0.0


def received(b: dict) -> float:
    """Quanto l'ospite ha pagato (online o a mano), prima dei rimborsi."""
    if b.get('source') in NO_MONEY_SOURCES:
        return 0.0
    ps = b.get('payment_status')
    if ps == 'fully_paid':
        return round(_f(b.get('total_price')), 2)   # anche acconto online + saldo a mano
    if ps == 'deposit_paid':
        return round(_f(b.get('amount_paid')) if b.get('amount_paid') is not None else _f(b.get('deposit_amount')), 2)
    if ps == 'refunded':
        if b.get('amount_paid') is not None:
            return round(_f(b.get('amount_paid')), 2)
        return round(_f(b.get('deposit_amount') if b.get('payment_choice') == 'deposit' else b.get('total_price')), 2)
    return 0.0


def is_platform_stay(b: dict) -> bool:
    """Soggiorno arrivato dal calendario di Airbnb/Booking: non la notte limite né le date chiuse a mano là."""
    return b.get('status') == 'external' and not b.get('horizon_block') and not b.get('not_a_stay')


def platform_payout(b: dict) -> float:
    """Quanto Airbnb/Booking hanno versato al proprietario, scritto a mano: i calendari non contengono prezzi."""
    return round(_f(b.get('platform_payout')), 2) if is_platform_stay(b) else 0.0


def refunded(b: dict) -> float:
    return round(_f(b.get('refund_amount')), 2) if received(b) else 0.0


def net(b: dict) -> float:
    """Quanto resta davvero al proprietario (incassato meno rimborsi)."""
    return round(max(0.0, received(b) - refunded(b)), 2)
