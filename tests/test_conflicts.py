"""Doppie prenotazioni: avviso urgente, link di pagamento chiuso, pagamento sospeso, calendari letti al momento giusto."""
import time
from datetime import datetime, timedelta, timezone

import pytest
import requests

import ical_service
import notifications
from test_api import checkout_payload, d, wait_for
from test_booking_requests import _run, request_payload
from test_notifications import _ics_named, _Resp
from test_safety import _pay_via_webhook

NA = 'Airbnb (Not available)'


@pytest.fixture()
def feeds(client, auth, mongo, monkeypatch):
    """Calendari finti di Airbnb e Booking, già sincronizzati una volta (vuoti)."""
    box = {'airbnb': [], 'booking': [], 'calls': 0, 'down': False, 'slow': 0}

    def get(url, timeout=15):
        box['calls'] += 1
        time.sleep(box['slow'])
        return _Resp(503) if box['down'] else _Resp(200, _ics_named(*box['airbnb' if 'airbnb' in url else 'booking']))
    monkeypatch.setattr(requests, 'get', get)
    client.put('/api/admin/settings', headers=auth, json={'ical_airbnb_url': 'https://airbnb.test/c.ics',
                                                          'ical_booking_url': 'https://booking.test/c.ics'})
    client.post('/api/admin/ical/sync', headers=auth)

    def stale():
        mongo.settings.update_one({'id': 'global'}, {'$set': {
            'last_ical_sync_at': (datetime.now(timezone.utc) - timedelta(minutes=20)).isoformat()}})
    box['stale'] = stale
    box['sync'] = lambda: client.post('/api/admin/ical/sync', headers=auth)
    stale()
    box['calls'] = 0
    return box


def _kinds(pushes, kind):
    return [p for p in pushes if p['kind'] == kind]


def _accepted(client, auth, mongo):
    bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
    assert client.post(f'/api/admin/bookings/{bid}/approve', headers=auth).status_code == 200
    return bid, mongo.payment_transactions.find_one({'booking_id': bid})['session_id']


def _confirmed(mongo, **kw):
    mongo.bookings.insert_one({'id': 'anna', 'guest_name': 'Anna Rossi', 'guest_email': 'anna@example.com',
                               'status': 'confirmed', 'payment_status': 'fully_paid', 'source': 'website',
                               'check_in': d(40), 'check_out': d(43), **kw})


# ------------------------------------------------------------ 1. avviso
def test_alert_once_even_at_night_and_again_if_it_returns(feeds, pushes, mongo, sent_emails, monkeypatch):
    monkeypatch.setattr(notifications, '_in_quiet_hours', lambda settings, now: True)
    _confirmed(mongo)
    feeds['airbnb'] = [('x', NA, d(42), d(45))]
    feeds['sync'](); feeds['sync']()
    sent = _kinds(pushes, 'double_booking')
    assert len(sent) == 1 and 'Anna Rossi' in sent[0]['body'] and 'Airbnb' in sent[0]['body']
    assert sent[0]['url'] == '/admin/bookings?open=anna'
    assert wait_for(lambda: any('doppia prenotazione' in m['subject'] for m in sent_emails))
    assert all(m['to'] != ['anna@example.com'] for m in sent_emails)        # mai messaggi automatici all'ospite
    assert mongo.bookings.find_one({'id': 'anna'})['status'] == 'confirmed'
    feeds['airbnb'] = [('altra', NA, d(90), d(92))]; feeds['sync']()
    feeds['airbnb'] = [('x', NA, d(42), d(45))]; feeds['sync']()
    assert len(_kinds(pushes, 'double_booking')) == 2


def test_airbnb_against_booking_alerts_once(feeds, pushes):
    feeds['airbnb'] = [('x', NA, d(10), d(13))]
    feeds['booking'] = [('y', 'CLOSED - Not available', d(12), d(14))]
    feeds['sync']()
    sent = _kinds(pushes, 'double_booking')
    assert len(sent) == 1 and 'Airbnb' in sent[0]['body'] and 'Booking.com' in sent[0]['body']


def test_no_false_alerts(feeds, pushes, mongo):
    _confirmed(mongo)
    mongo.bookings.insert_one({'id': 'chiuso', 'status': 'blocked', 'source': 'block', 'check_in': d(60), 'check_out': d(62)})
    feeds['airbnb'] = [('a', NA, d(43), d(45)), ('b', NA, d(38), d(40)),       # attaccate, non sovrapposte
                       ('c', NA, d(60), d(62)),                               # le stesse date chiuse anche dal pannello
                       ('lim', NA, d(365), d(366))]                          # notte limite di Airbnb...
    feeds['booking'] = [('z', 'CLOSED - Not available', d(360), d(400))]      # ...dentro una lunga chiusura di Booking
    feeds['sync']()
    assert not _kinds(pushes, 'double_booking')


# ------------------------------------------------------------ 2. pagamento
def test_link_closed_and_owner_decides(feeds, client, auth, mongo, pushes, fake_stripe, sent_emails):
    from routers.booking_requests import expire_requests
    bid, sid = _accepted(client, auth, mongo)
    feeds['airbnb'] = [('x', NA, d(41), d(44))]
    feeds['sync']()
    assert fake_stripe.sessions[sid]['status'] == 'expired'
    assert mongo.bookings.find_one({'id': bid})['status'] == 'awaiting_payment'
    assert 'ho chiuso il suo link' in _kinds(pushes, 'double_booking')[0]['body']
    # alla scadenza niente «tempo scaduto, date di nuovo libere» all'ospite: un solo promemoria al proprietario
    mongo.bookings.update_one({'id': bid}, {'$set': {'payment_due_at': '2020-01-01T00:00:00+00:00'}})
    _run(client, expire_requests); _run(client, expire_requests)
    assert len(_kinds(pushes, 'double_booking')) == 2 and not _kinds(pushes, 'payment_expired')
    assert not any('scaduto' in m['subject'] for m in sent_emails)
    r = client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth)
    assert r.status_code == 409 and 'Airbnb' in r.json()['detail']
    # la prenotazione Airbnb viene annullata: si può mandare un link nuovo e pagare
    feeds['airbnb'] = [('altra', NA, d(90), d(92))]; feeds['stale']()
    assert client.post(f'/api/admin/bookings/{bid}/new-payment-link', headers=auth).status_code == 200
    new = [s for s in fake_stripe.sessions if s != sid][0]
    fake_stripe.pay(new)
    assert client.get(f'/api/payments/status/{new}').json()['booking_confirmed'] is True


def test_can_reject_after_link_closed(feeds, client, auth, mongo, pushes):
    bid, _ = _accepted(client, auth, mongo)
    feeds['airbnb'] = [('x', NA, d(41), d(44))]; feeds['sync']()
    assert client.post(f'/api/admin/bookings/{bid}/reject', headers=auth, json={}).status_code == 200


def test_payment_held_then_confirmed_by_owner(feeds, client, auth, mongo, monkeypatch, pushes, sent_emails):
    """Airbnb vende le date mentre il link è aperto e l'ospite paga prima della lettura successiva."""
    bid, sid = _accepted(client, auth, mongo)
    feeds['airbnb'] = [('x', NA, d(41), d(44))]
    feeds['stale']()
    _pay_via_webhook(client, monkeypatch, sid)
    b = mongo.bookings.find_one({'id': bid})
    assert b['status'] == 'awaiting_payment' and b['payment_status'] == 'fully_paid' and b['paid_conflict'] is True
    assert client.get(f'/api/payments/status/{sid}').json()['booking_confirmed'] is False
    assert 'Airbnb' in _kinds(pushes, 'payment_conflict')[0]['body'] and not _kinds(pushes, 'booking_confirmed')
    assert not any('confermata' in m['subject'].lower() and m['to'] == ['mario@example.com'] for m in sent_emails)
    feeds['sync']()
    assert mongo.bookings.find_one({'id': bid})['payment_status'] == 'fully_paid'
    url = f'/api/admin/bookings/{bid}/confirm-paid'
    assert client.post(url).status_code in (401, 403)
    assert client.post(url, headers=auth).status_code == 200
    assert client.post(url, headers=auth).status_code == 409                # doppio clic
    assert mongo.bookings.find_one({'id': bid})['status'] == 'confirmed'
    assert wait_for(lambda: len(_kinds(pushes, 'booking_confirmed')) == 1)
    assert wait_for(lambda: any('confermata' in m['subject'].lower() and m['to'] == ['mario@example.com'] for m in sent_emails))


def test_payment_held_can_be_refunded(feeds, client, auth, mongo, monkeypatch, pushes):
    import stripe
    refunds = []
    monkeypatch.setattr(stripe.Refund, 'create', lambda **kw: refunds.append(kw) or type('R', (), {'id': 're_1'})())
    bid, sid = _accepted(client, auth, mongo)
    feeds['airbnb'] = [('x', NA, d(41), d(44))]; feeds['stale']()
    _pay_via_webhook(client, monkeypatch, sid)
    r = client.post(f'/api/admin/bookings/{bid}/cancel-refund', headers=auth, json={'amount': 360})
    assert r.status_code == 200 and refunds[0]['amount'] == 36000
    assert client.post(f'/api/admin/bookings/{bid}/confirm-paid', headers=auth).status_code == 409


def test_paid_just_before_link_is_closed(feeds, client, auth, mongo, fake_stripe, pushes):
    """L'ospite ha già pagato ma l'avviso di Stripe non è arrivato: la lettura se ne accorge da sola."""
    bid, sid = _accepted(client, auth, mongo)
    fake_stripe.pay(sid)
    feeds['airbnb'] = [('x', NA, d(41), d(44))]
    feeds['sync']()
    b = mongo.bookings.find_one({'id': bid})
    assert b['paid_conflict'] is True and b['status'] == 'awaiting_payment'
    assert len(_kinds(pushes, 'payment_conflict')) == 1 and not _kinds(pushes, 'double_booking')


def test_instant_checkout_released(feeds, client, auth, mongo, fake_stripe, pushes, instant):
    j = client.post('/api/bookings/checkout', json=checkout_payload()).json()
    feeds['airbnb'] = [('x', NA, d(31), d(34))]
    feeds['sync']()
    assert fake_stripe.sessions[j['session_id']]['status'] == 'expired'
    assert not mongo.bookings.find_one({'id': j['booking_id']}) and not _kinds(pushes, 'double_booking')


def test_horizon_night_never_holds_a_payment(feeds, client, auth, mongo, monkeypatch):
    bid, sid = _accepted(client, auth, mongo)
    mongo.bookings.update_one({'id': bid}, {'$set': {'check_in': d(364), 'check_out': d(367)}})
    feeds['airbnb'] = [('lim', NA, d(365), d(366))]; feeds['stale']()
    _pay_via_webhook(client, monkeypatch, sid)
    assert mongo.bookings.find_one({'id': bid})['status'] == 'confirmed'


# ------------------------------------------------------------ 3. calendari letti al momento giusto
def test_request_reads_calendars_first(feeds, client):
    feeds['airbnb'] = [('x', NA, d(41), d(44))]                              # venduta un minuto fa
    assert client.post('/api/bookings/request', json=request_payload()).status_code == 409
    assert feeds['calls'] == 2


def test_approve_reads_calendars_first(feeds, client, auth, mongo, pushes):
    bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
    feeds['airbnb'] = [('x', NA, d(41), d(44))]; feeds['stale']()
    r = client.post(f'/api/admin/bookings/{bid}/approve', headers=auth)
    assert r.status_code == 409 and 'Airbnb' in r.json()['detail']
    assert mongo.bookings.find_one({'id': bid})['status'] == 'request'
    assert 'non è ancora accettata' in _kinds(pushes, 'double_booking')[0]['body']


def test_checkout_reads_calendars_first(feeds, client, instant):
    feeds['booking'] = [('x', 'CLOSED - Not available', d(31), d(34))]
    assert client.post('/api/bookings/checkout', json=checkout_payload()).status_code == 409


def test_no_repeated_reads_within_a_minute(feeds, client):
    client.post('/api/bookings/request', json=request_payload(40, 43))
    client.post('/api/bookings/request', json=request_payload(50, 53))
    assert feeds['calls'] == 2


def test_platform_down_does_not_stop_bookings(feeds, client):
    feeds['down'] = True
    assert client.post('/api/bookings/request', json=request_payload()).status_code == 200


def test_slow_platform_does_not_make_guests_wait(feeds, client, monkeypatch):
    real = ical_service.refresh_calendars
    import routers.booking_requests as br

    async def short():
        await real(max_wait=0.2)
    monkeypatch.setattr(br, 'refresh_calendars', short)
    feeds['slow'] = 1
    t = time.time()
    assert client.post('/api/bookings/request', json=request_payload()).status_code == 200
    assert time.time() - t < 0.9
    time.sleep(2.3)                                                          # la lettura finisce in sottofondo
    feeds['slow'] = 0
    assert feeds['calls'] == 2
