"""Recensioni sul sito: link personale, una per soggiorno, approvazione, richiesta quando vuoi."""
import re

import reviews
from test_api import d
from test_messaging import _at, _expand, _manual, _reminders

GOOD = {'rating': 5, 'text': 'Casa bellissima, vista sul lago stupenda.', 'display_name': 'Anna B.', 'consent': True}


def _token(link: str) -> str:
    return link.rsplit('/recensione/', 1)[1]


def _past_stay(client, auth, **kw):
    return _manual(client, auth, ci=-6, co=-2, **kw)['booking']


def test_token_roundtrip_and_tampering():
    t = reviews.token_for('abc-123')
    assert reviews.booking_id_from_token(t) == 'abc-123'
    raw, sig = t.rsplit('.', 1)
    assert reviews.booking_id_from_token(f'{raw}.{"0" * len(sig)}') is None
    assert reviews.booking_id_from_token('rotto') is None
    assert reviews.suggested_name('Giulia Maria Russo') == 'Giulia R.'


def test_review_flow(client, auth, mongo, pushes):
    b = _past_stay(client, auth)
    token = reviews.token_for(b['id'])
    form = client.get(f'/api/reviews/form/{token}').json()
    assert form['state'] == 'aperto' and form['suggested_name'] == 'Anna B.' and form['first_name'] == 'Anna'

    assert client.post(f'/api/reviews/{token}', json={**GOOD, 'consent': False}).status_code == 422
    assert client.post(f'/api/reviews/{token}', json={**GOOD, 'rating': 6}).status_code == 422
    r = client.post(f'/api/reviews/{token}', json=GOOD)
    assert r.status_code == 200, r.text
    assert client.post(f'/api/reviews/{token}', json=GOOD).status_code == 409        # una sola per soggiorno
    assert client.get(f'/api/reviews/form/{token}').json()['state'] == 'gia_lasciata'

    # finché non la approvi non compare sul sito
    assert client.get('/api/reviews').json() == {'count': 0, 'average': None, 'reviews': []}
    assert any(p['kind'] == 'new_review' for p in pushes)

    admin = client.get('/api/admin/reviews', headers=auth).json()
    assert admin['counts']['da_approvare'] == 1
    rid = admin['reviews'][0]['id']
    out = client.patch(f'/api/admin/reviews/{rid}', headers=auth,
                       json={'status': 'pubblicata', 'reply': 'Grazie Anna, a presto!'}).json()
    assert out['status'] == 'pubblicata' and out['published_at']

    pub = client.get('/api/reviews').json()
    assert pub['count'] == 1 and pub['average'] == 5.0
    shown = pub['reviews'][0]
    assert shown['display_name'] == 'Anna B.' and shown['reply'] == 'Grazie Anna, a presto!'
    assert 'guest_name' not in shown and 'booking_id' not in shown                  # niente dati privati

    client.patch(f'/api/admin/reviews/{rid}', headers=auth, json={'status': 'nascosta'})
    assert client.get('/api/reviews').json()['count'] == 0
    assert client.delete(f'/api/admin/reviews/{rid}', headers=auth).status_code == 200


def test_review_not_allowed(client, auth, mongo):
    future = _manual(client, auth, ci=10, co=12)['booking']
    t = reviews.token_for(future['id'])
    assert client.get(f'/api/reviews/form/{t}').json()['state'] == 'troppo_presto'
    assert client.post(f'/api/reviews/{t}', json=GOOD).status_code == 400
    mongo.bookings.insert_one({'id': 'air1', 'source': 'airbnb', 'status': 'confirmed',
                               'check_in': d(-5), 'check_out': d(-2), 'guest_name': 'Airbnb'})
    t = reviews.token_for('air1')
    assert client.get(f'/api/reviews/form/{t}').json()['state'] == 'non_disponibile'
    assert client.post(f'/api/reviews/{t}', json=GOOD).status_code == 400
    assert client.get('/api/reviews/form/rotto.123').status_code == 404


def test_thanks_message_links_to_site(client, auth, mongo, sent_emails):
    b = _past_stay(client, auth, guest_email='partito@example.com', contact_whatsapp=True)
    assert _reminders(client, _at(19))['grazie_recensione'] == 1
    mail = next(m for m in sent_emails if m['subject'] == 'Grazie per il tuo soggiorno')
    links = [_expand(client, u) for u in re.findall(r'https?://\S+', mail['text'])]
    assert any(u.endswith('/recensione/' + reviews.token_for(b['id'])) for u in links)
    wa = mongo.whatsapp_queue.find_one({'key': 'grazie_recensione'})
    assert '/recensione/' in _expand(client, wa['text'])


def test_no_automatic_request_after_review(client, auth, mongo, sent_emails):
    b = _past_stay(client, auth, guest_email='partito@example.com')
    client.post(f"/api/reviews/{reviews.token_for(b['id'])}", json=GOOD)
    assert _reminders(client, _at(19)).get('grazie_recensione', 0) == 0
    assert not any(m['subject'] == 'Grazie per il tuo soggiorno' for m in sent_emails)


def test_request_review_on_demand(client, auth, mongo, sent_emails):
    b = _manual(client, auth, ci=-40, co=-35, guest_email='vecchio@example.com')['booking']
    stays = client.get('/api/admin/reviews/stays', headers=auth).json()['stays']
    row = next(s for s in stays if s['booking_id'] == b['id'])
    assert row['has_email'] and row['has_phone'] and not row['reviewed'] and not row['requested_at']

    r = client.post('/api/admin/reviews/request', headers=auth, json={'booking_id': b['id'], 'channel': 'email'})
    assert r.status_code == 200 and r.json()['ok']
    assert [m for m in sent_emails if m['to'] == ['vecchio@example.com']][-1]['subject'] == 'Grazie per il tuo soggiorno'

    r = client.post('/api/admin/reviews/request', headers=auth, json={'booking_id': b['id'], 'channel': 'whatsapp'})
    assert r.status_code == 200
    item = mongo.whatsapp_queue.find_one({'id': r.json()['whatsapp_id']})
    assert item['key'] == 'grazie_recensione' and item['status'] == 'da_inviare'
    row = next(s for s in client.get('/api/admin/reviews/stays', headers=auth).json()['stays'] if s['booking_id'] == b['id'])
    assert row['requested_at']

    client.post(f"/api/reviews/{reviews.token_for(b['id'])}", json=GOOD)
    again = client.post('/api/admin/reviews/request', headers=auth, json={'booking_id': b['id'], 'channel': 'email'})
    assert again.status_code == 409

    no_mail = _manual(client, auth, ci=-20, co=-18, guest_email='manual@booking.com')['booking']
    r = client.post('/api/admin/reviews/request', headers=auth, json={'booking_id': no_mail['id'], 'channel': 'email'})
    assert r.status_code == 400
    future = _manual(client, auth, ci=30, co=33)['booking']
    assert future['id'] not in [s['booking_id'] for s in client.get('/api/admin/reviews/stays', headers=auth).json()['stays']]


def test_reviews_admin_requires_login(client):
    assert client.get('/api/admin/reviews').status_code in (401, 403)
    assert client.post('/api/admin/reviews/request', json={'booking_id': 'x', 'channel': 'email'}).status_code in (401, 403)


def test_menu_badges(client, auth, mongo):
    b = _past_stay(client, auth)
    client.post(f"/api/reviews/{reviews.token_for(b['id'])}", json=GOOD)
    out = client.get('/api/admin/badges', headers=auth).json()
    assert out['reviews'] == 1 and set(out) == {'whatsapp', 'inbox', 'requests', 'reviews'}
    assert client.get('/api/admin/badges').status_code in (401, 403)
