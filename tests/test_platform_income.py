"""Incassi di Airbnb e Booking: soggiorni finiti conservati, importo scritto a mano, totali in Panoramica."""
import pytest

import money
from test_api import _Resp, d
from test_notifications import _ics


def ext(id, a, b, source='airbnb', **kw):
    return {'id': id, 'guest_name': 'Ospite', 'status': 'external', 'source': source, 'check_in': d(a),
            'check_out': d(b), 'total_price': 0, 'payment_status': 'unpaid', **kw}


@pytest.fixture()
def sync(client, auth, monkeypatch):
    import requests
    feed = {}
    client.put('/api/admin/settings', headers=auth, json={'ical_airbnb_url': 'https://airbnb.test/c.ics'})
    monkeypatch.setattr(requests, 'get', lambda url, timeout=15: _Resp(200, feed['data']))

    def run(*events):
        feed['data'] = _ics(*events)
        r = client.post('/api/admin/ical/sync', headers=auth).json()
        assert not r['errors']
    return run


def ids(mongo):
    return sorted(b['id'] for b in mongo.bookings.find({}))


def test_finished_stays_survive_future_cancellations_do_not(sync, mongo):
    mongo.bookings.insert_many([ext('ext-airbnb-finito', -5, -2), ext('ext-airbnb-oggi', -3, 0),
                                ext('ext-airbnb-corso', -1, 3), ext('ext-airbnb-corso-pagato', -2, 2, platform_payout=200),
                                ext('ext-airbnb-futuro', 10, 12), ext('ext-airbnb-limite', -2, -1, horizon_block=True)])
    sync(('altra', d(30), d(32)))
    assert ids(mongo) == ['ext-airbnb-altra', 'ext-airbnb-corso-pagato', 'ext-airbnb-finito', 'ext-airbnb-oggi']


@pytest.mark.parametrize('uid', ['a', 'b'])     # stesso codice, oppure codice nuovo
def test_running_stay_shortened_keeps_nights_and_amount(sync, mongo, pushes, uid):
    sync(('x', d(50), d(52)))
    mongo.bookings.insert_one(ext('ext-airbnb-a', -3, 4, platform_payout=500))
    sync(('x', d(50), d(52)), (uid, d(0), d(4)))
    assert ids(mongo) == [f'ext-airbnb-{uid}', 'ext-airbnb-x']
    b = mongo.bookings.find_one({'id': f'ext-airbnb-{uid}'})
    assert b['check_in'] == d(-3) and b['check_out'] == d(4) and b['platform_payout'] == 500
    assert not [p for p in pushes if p['kind'].startswith('external')]


def test_sync_never_touches_the_amount(sync, client, auth, mongo):
    sync(('a', d(-1), d(2)))
    assert client.put('/api/admin/bookings/ext-airbnb-a/platform-payout', headers=auth, json={'amount': 321.5}).status_code == 200
    sync(('a', d(-1), d(2)))
    assert mongo.bookings.find_one({'id': 'ext-airbnb-a'})['platform_payout'] == 321.5


def test_payout_endpoint_rules(client, auth, mongo, sent_emails):
    mongo.bookings.insert_many([ext('e', -5, -2), ext('f', 5, 7),
                                dict(ext('w', -5, -2, source='website'), status='confirmed')])
    put = lambda i, body, h=auth: client.put(f'/api/admin/bookings/{i}/platform-payout', headers=h, json=body).status_code
    assert client.put('/api/admin/bookings/e/platform-payout', json={'amount': 1}).status_code in (401, 403)
    assert put('e', {'amount': -1}) == 422 and put('e', {'amount': 'tanto'}) == 422
    assert put('f', {'amount': 10}) == 400 and put('w', {'amount': 10}) == 400 and put('boh', {'amount': 10}) == 404
    assert put('e', {'amount': 0}) == 200 and mongo.bookings.find_one({'id': 'e'})['platform_payout'] == 0
    assert put('e', {'amount': 50, 'not_a_stay': True}) == 200
    b = mongo.bookings.find_one({'id': 'e'})
    assert b['platform_payout'] is None and b['not_a_stay'] and not sent_emails


def test_overview_totals_split_and_missing(client, auth, mongo):
    site = {'source': 'website', 'status': 'confirmed', 'payment_status': 'fully_paid', 'check_in': d(-4), 'check_out': d(-3)}
    mongo.bookings.insert_many([
        dict(site, id='s', total_price=100),
        ext('a', -10, -7, platform_payout=250.5), ext('b', -14, -12, source='booking', platform_payout=80),
        ext('manca', -20, -18), ext('chiusa', -30, -25, not_a_stay=True), ext('zero', -35, -33, platform_payout=0),
        ext('futura', 10, 12)])
    r = client.get('/api/admin/analytics', headers=auth).json()
    t = r['totals']
    assert t['revenue'] == 430.5 and t['revenue_by_source'] == {'site': 100, 'airbnb': 250.5, 'booking': 80}
    assert [m['id'] for m in r['missing_payouts']] == ['manca'] and t['revenue_comparable'] is False
    assert sum(m['revenue'] for m in r['monthly']) == 430.5
    # la pagina Pagamenti resta solo per i soldi passati dal sito
    assert [p['id'] for p in client.get('/api/admin/payments', headers=auth).json()] == ['s']


def test_money_platform():
    assert money.platform_payout(ext('a', -3, -1, platform_payout=99.999)) == 100
    assert money.platform_payout(ext('a', -3, -1, platform_payout=99, not_a_stay=True)) == 0
    assert money.net(ext('a', -3, -1, platform_payout=99)) == 0
