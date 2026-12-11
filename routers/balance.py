"""Saldo online: il link personale dell'ospite (/saldo/<token>) che non scade.

Ogni clic su «Paga il saldo» crea una pagina di pagamento Stripe nuova (le pagine Stripe durano poco),
dopo aver chiuso quelle ancora aperte: così l'ospite non può mai pagare il saldo due volte.
"""
import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, HTTPException, Request

import money
import payment_plan
from db import db, get_settings, FRONTEND_URL
from ratelimit import rate_limit

router = APIRouter()


async def _booking(token: str) -> dict:
    if not token or len(token) > 64:
        raise HTTPException(404, 'Link non valido')
    b = await db.bookings.find_one({'balance_token': token}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Link non valido')
    return b


def _state(b: dict) -> str:
    if b.get('status') != 'confirmed':
        return 'closed'
    if b.get('payment_status') == 'deposit_paid' and payment_plan.balance_due(b) >= 0.5:
        return 'due'
    if b.get('payment_status') == 'fully_paid':
        return 'paid'
    return 'closed'


@router.get("/balance/{token}")
async def balance_info(token: str, request: Request):
    rate_limit(request, 'balance-info', 30, 600)
    b = await _booking(token)
    state = _state(b)
    name = (b.get('guest_name') or '').strip()
    return {
        'state': state, 'name': name.split(' ')[0] if name else '',
        'check_in': b.get('check_in'), 'check_out': b.get('check_out'),
        'total': round(float(b.get('total_price') or 0), 2), 'paid': money.received(b),
        'due': payment_plan.balance_due(b) if state == 'due' else 0, 'due_date': b.get('balance_due_date'),
    }


@router.post("/balance/{token}/checkout")
async def balance_checkout(token: str, request: Request):
    from routers.payments import CHECKOUT_MINUTES, close_balance_pages, create_checkout_session

    rate_limit(request, 'balance-checkout', 10, 600)
    b = await _booking(token)
    if _state(b) != 'due':
        raise HTTPException(409, 'Non c\'è nessun saldo da pagare per questa prenotazione.')
    # chiude le pagine del saldo ancora aperte: un solo pagamento possibile alla volta
    closed = await close_balance_pages(b['id'])
    b = await _booking(token)
    if _state(b) != 'due':     # pagato proprio sulla pagina appena chiusa
        raise HTTPException(409, 'Non c\'è nessun saldo da pagare per questa prenotazione.')
    if not closed:             # Stripe non raggiungibile: meglio non aprire una seconda pagina
        raise HTTPException(503, 'Il pagamento non è al momento disponibile. Riprova tra qualche minuto.')
    amount = payment_plan.balance_due(b)
    expires = int((datetime.now(timezone.utc) + timedelta(minutes=CHECKOUT_MINUTES, seconds=30)).timestamp())
    try:
        session = await create_checkout_session(b, amount, 'balance', FRONTEND_URL, expires, await get_settings(),
                                                cancel_url=f'{FRONTEND_URL}/saldo/{token}?annullato=1')
    except Exception:
        logging.exception('Stripe session create failed (saldo)')
        raise HTTPException(502, 'Il pagamento non è al momento disponibile. Riprova tra qualche minuto o contattaci.')
    return {'url': session.url, 'amount': amount}
