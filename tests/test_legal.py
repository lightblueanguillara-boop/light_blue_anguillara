"""Obblighi legali: CIR, codice fiscale mai pubblico, posti letto, conservazione dei messaggi."""
from datetime import datetime, timedelta, timezone

from test_api import checkout_payload


def _put(client, auth, **body):
    return client.put('/api/admin/settings', headers=auth, json=body)


def test_cir_saved_public_and_in_emails(client, auth):
    assert client.get('/api/villa/info').json()['cir_regional'] == ''
    assert _put(client, auth, villa_cir_regional=' 058005-loc-00001 ').status_code == 200
    assert client.get('/api/villa/info').json()['cir_regional'] == '058005-LOC-00001'
    import messaging
    assert any('CIN IT058' in x and 'CIR 058005-LOC-00001' in x
               for x in messaging._footer_lines(client.get('/api/admin/settings', headers=auth).json()))
    assert _put(client, auth, villa_cir_regional='<b>ciao</b>').status_code == 422
    assert _put(client, auth, villa_cir_regional='').status_code == 200


def test_personal_tax_code_never_public(client, auth):
    _put(client, auth, legal_owner_tax_id='BNCMRA80A01H501Z')
    r = client.get('/api/villa/info')
    assert r.json()['legal_owner_tax_id'] == '' and 'BNCMRA80A01H501Z' not in r.text
    _put(client, auth, legal_owner_tax_id='IT 12345678903')
    assert client.get('/api/villa/info').json()['legal_owner_tax_id'] == '12345678903'


def test_max_four_guests(client):
    for a, c, ok in ((4, 0, True), (2, 2, True), (4, 1, False), (5, 0, False)):
        r = client.post('/api/bookings/request', json=checkout_payload(adults=a, children=c, guest_phone='+39 333 1234567'))
        assert (r.status_code == 422) is (not ok), (a, c, r.text)
        if not ok:
            assert 'massimo 4' in r.text


def test_old_contact_messages_are_deleted(client, mongo):
    import guest_reminders
    now = datetime.now(timezone.utc)
    old, recent = (now - timedelta(days=800)).isoformat(), (now - timedelta(days=30)).isoformat()
    mongo.contact_messages.insert_many([
        {'id': 'vecchio', 'created_at': old}, {'id': 'risposto-da-poco', 'created_at': old, 'updated_at': recent},
        {'id': 'risposto-tanto-fa', 'created_at': old, 'updated_at': old}, {'id': 'nuovo', 'created_at': recent}])
    client.portal.call(guest_reminders._cleanup, now)
    assert {m['id'] for m in mongo.contact_messages.find()} == {'risposto-da-poco', 'nuovo'}
