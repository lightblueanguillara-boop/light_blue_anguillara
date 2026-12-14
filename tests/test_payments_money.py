"""Incassato vero (Panoramica e pagina Pagamenti) e «Invia nuovo link di pagamento»."""
import pytest

import money
from test_api import _webhook_event, d
from test_booking_requests import request_payload
from test_safety import HOOK


# ------------------------------------------------------------ calcolo dell'incassato
@pytest.mark.parametrize('b,got,net', [
    ({'payment_status': 'fully_paid', 'total_price': 360}, 360, 360),
    ({'payment_status': 'deposit_paid', 'deposit_amount': 108, 'total_price': 360}, 108, 108),
    ({'payment_status': 'deposit_paid', 'amount_paid': 100, 'deposit_amount': 108}, 100, 100),
    # acconto online + saldo a mano segnato «Saldato»: incassato tutto
    ({'payment_status': 'fully_paid', 'amount_paid': 108, 'total_price': 360}, 360, 360),
    ({'payment_status': 'refunded', 'amount_paid': 360, 'refund_amount': 360}, 360, 0),
    ({'payment_status': 'refunded', 'total_price': 360, 'refund_amount': 200}, 360, 160),    # vecchie, senza amount_paid
    ({'payment_status': 'fully_paid', 'total_price': 360, 'refund_amount': 100}, 360, 260),  # rimborso parziale da Stripe
    ({'payment_status': 'fully_paid', 'total_price': 360, 'status': 'cancelled'}, 360, 360),  # non rimborsabile: tenuti
    ({'payment_status': 'unpaid', 'total_price': 360}, 0, 0),
    ({'payment_status': 'fully_paid', 'total_price': 360, 'source': 'airbnb'}, 0, 0),
])
def test_money(b, got, net):
    assert money.received(b) == got and money.net(b) == net


def test_analytics_revenue_is_real_money(client, auth, mongo):
    base = {'source': 'website', 'check_in': d(-3), 'check_out': d(-1), 'total_price': 300, 'deposit_amount': 90}
    mongo.bookings.insert_many([
        dict(base, id='r1', status='confirmed', payment_status='fully_paid'),                          # 300
        dict(base, id='r2', status='confirmed', payment_status='deposit_paid'),                        # 90
        dict(base, id='r3', status='cancelled', payment_status='fully_paid', is_refundable=False),     # 300 tenuti
        dict(base, id='r4', status='cancelled', payment_status='refunded', amount_paid=300, refund_amount=200),  # 100
        dict(base, id='r5', status='cancelled', payment_status='refunded', amount_paid=300, refund_amount=300),  # 0
        dict(base, id='r6', status='confirmed', payment_status='unpaid'),                              # 0
    ])
    t = client.get('/api/admin/analytics', headers=auth).json()['totals']
    assert t['revenue'] == 790


def test_payments_list(client, auth, mongo):
    mongo.bookings.insert_many([
        {'id': 'p1', 'guest_name': 'Uno', 'source': 'website', 'status': 'cancelled', 'payment_status': 'refunded',
         'check_in': d(10), 'check_out': d(12), 'total_price': 300, 'amount_paid': 300, 'refund_amount': 100,
         'payment_intent_id': 'pi_x', 'paid_at': '2026-11-01T10:00:00+00:00', 'refund_at': '2026-11-05T10:00:00+00:00'},
        {'id': 'p2', 'guest_name': 'Due', 'source': 'manual', 'status': 'confirmed', 'payment_status': 'fully_paid',
         'check_in': d(20), 'check_out': d(22), 'total_price': 200, 'created_at': '2026-12-01T10:00:00+00:00'},
        {'id': 'p3', 'guest_name': 'Tre', 'source': 'website', 'status': 'request', 'payment_status': 'unpaid',
         'check_in': d(30), 'check_out': d(32), 'total_price': 200},
    ])
    rows = client.get('/api/admin/payments', headers=auth).json()
    assert [r['id'] for r in rows] == ['p2', 'p1']                # più recenti prima; niente non pagate
    p1 = rows[1]
    assert (p1['received'], p1['refunded'], p1['net'], p1['online']) == (300, 100, 200, True)
    assert rows[0]['online'] is False and rows[0]['paid_at'].startswith('2026-12-01')
    assert client.get('/api/admin/payments').status_code == 401


def test_paid_at_saved_on_payment(client, auth, mongo, fake_stripe):
    bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
    client.post(f'/api/admin/bookings/{bid}/approve', headers=auth)
    sid = mongo.payment_transactions.find_one({'booking_id': bid})['session_id']
    fake_stripe.pay(sid)
    client.get(f'/api/payments/status/{sid}')
    assert mongo.bookings.find_one({'id': bid})['paid_at']


# ------------------------------------------------------------ nuovo link di pagamento
def _approved(client, auth, mongo, ci=40, co=43):
    bid = client.post('/api/bookings/request', json=request_payload(ci, co)).json()['booking_id']
    assert client.post(f'/api/admin/bookings/{bid}/approve', headers=auth).status_code == 200
    return bid


def test_new_link_after_expiry(client, auth, mongo, fake_stripe, sent_emails):
    bid = _approved(client, auth, mongo)
    old = mongo.bookings.find_one({'id': bid})
    mongo.bookings.update_one({'id': bid}, {'$set': {'status': 'expired'}})
    r = client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth)
    assert r.status_code == 200, r.text
    b = mongo.bookings.find_one({'id': bid})
    assert b['status'] == 'awaiting_payment' and b['payment_url'] != old['payment_url']
    assert mongo.payment_transactions.count_documents({'booking_id': bid}) == 2
    # l'ospite paga dal link nuovo: confermata
    new_sid = b['payment_url'].rsplit('/', 1)[1]
    fake_stripe.pay(new_sid)
    client.get(f'/api/payments/status/{new_sid}')
    assert mongo.bookings.find_one({'id': bid})['status'] == 'confirmed'


def test_new_link_closes_old_one(client, auth, mongo, fake_stripe):
    bid = _approved(client, auth, mongo)
    old_sid = mongo.payment_transactions.find_one({'booking_id': bid})['session_id']
    assert client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth).status_code == 200
    assert fake_stripe.sessions[old_sid]['status'] == 'expired'          # il vecchio link non si può più pagare


def test_old_link_expiry_webhook_does_not_close_booking(client, auth, mongo, fake_stripe, monkeypatch):
    bid = _approved(client, auth, mongo)
    old_sid = mongo.payment_transactions.find_one({'booking_id': bid})['session_id']
    client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth)
    _webhook_event(monkeypatch, 'checkout.session.expired', {'id': old_sid})
    assert client.post('/api/webhook/stripe', content=b'{}', headers=HOOK).status_code == 200
    assert mongo.bookings.find_one({'id': bid})['status'] == 'awaiting_payment'


@pytest.mark.parametrize('action', ['new-payment-link', 'reject'])
def test_expiry_webhook_arriving_during_our_own_close(client, auth, mongo, fake_stripe, monkeypatch, sent_emails, action):
    """Stripe avvisa della chiusura in pochi millisecondi, prima che il nuovo link sia registrato: con lo Stripe vero
    la prenotazione risultava scaduta e l'ospite riceveva «pagamento scaduto»."""
    import asyncio
    import routers.payments as p
    bid = _approved(client, auth, mongo)
    real = p._close_on_stripe

    class Req:
        headers = {}

        async def body(self):
            return b'{}'

    async def close_then_webhook(sid):
        status = await real(sid)
        _webhook_event(monkeypatch, 'checkout.session.expired', {'id': sid})
        await p.stripe_webhook(Req())
        await asyncio.sleep(0.05)
        return status
    monkeypatch.setattr(p, '_close_on_stripe', close_then_webhook)
    assert client.post(f'/api/admin/bookings/{bid}/{action}', headers=auth, json={}).status_code == 200
    assert mongo.bookings.find_one({'id': bid})['status'] == ('awaiting_payment' if action == 'new-payment-link' else 'rejected')
    assert not mongo.email_outbox.find_one({'booking_id': bid, 'key': 'pagamento_scaduto'})


def test_natural_expiry_still_closes_booking(client, auth, mongo, fake_stripe, monkeypatch):
    bid = _approved(client, auth, mongo)
    sid = mongo.payment_transactions.find_one({'booking_id': bid})['session_id']
    _webhook_event(monkeypatch, 'checkout.session.expired', {'id': sid})
    assert client.post('/api/webhook/stripe', content=b'{}', headers=HOOK).status_code == 200
    assert mongo.bookings.find_one({'id': bid})['status'] == 'expired'


@pytest.mark.parametrize('setup', ['request', 'paid', 'never_approved', 'dates_taken'])
def test_new_link_refused(client, auth, mongo, fake_stripe, setup):
    if setup == 'request':
        bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
    elif setup == 'never_approved':
        bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
        mongo.bookings.update_one({'id': bid}, {'$set': {'status': 'expired'}})
    else:
        bid = _approved(client, auth, mongo)
        if setup == 'paid':
            mongo.bookings.update_one({'id': bid}, {'$set': {'status': 'confirmed', 'payment_status': 'fully_paid'}})
        else:
            mongo.bookings.update_one({'id': bid}, {'$set': {'status': 'expired'}})
            mongo.bookings.insert_one({'id': 'altra', 'status': 'external', 'source': 'airbnb',
                                       'check_in': d(41), 'check_out': d(42)})
    assert client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth).status_code == 409
