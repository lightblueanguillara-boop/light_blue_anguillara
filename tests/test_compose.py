"""Scheda «Scrivi email»: stessa carta intestata per Inbox, prenotazioni, marketing; tutto nel registro e col blocco di prova."""
import re

from test_api import d
from test_messaging import _manual

ACQUA = '#2FA4C7'


def _contact(client):
    client.post('/api/contact', json={'name': 'Elena Conti', 'email': 'elena@example.com', 'message': 'Libero a dicembre?'})


def test_start_lists_templates_and_fills_data(client, auth, mongo):
    b = _manual(client, auth, ci=20, co=23)['booking']
    r = client.post('/api/admin/email/compose/start', headers=auth,
                    json={'kind': 'booking', 'id': b['id'], 'key': 'risposta_date_disponibili'}).json()
    assert r['to'] == 'anna@example.com' and r['body'].startswith('Ciao Anna,') and '{' not in r['body']
    assert r['button']['label'] == 'Prenota ora' and r['button']['url'].endswith('/book')
    groups = {t['group'] for t in r['templates']}
    assert {'Risposte', 'Offerte', 'Prenotazione'} <= groups
    mk = client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'marketing', 'key': 'offerta_last_minute'}).json()
    assert '{nome}' in mk['body'] and all(t['group'] == 'Offerte' for t in mk['templates'])
    assert {t['key'] for t in mk['templates']} == {'offerta_last_minute', 'auguri_natale', 'auguri_pasqua', 'estate_lago'}
    bad = client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'marketing', 'key': 'risposta_date_disponibili'})
    assert bad.status_code == 404


def test_reply_from_inbox_uses_letterhead_and_stays_in_chat(client, auth, mongo, sent_emails):
    _contact(client)
    m = mongo.contact_messages.find_one({'email': 'elena@example.com'})
    start = client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'message', 'id': m['id']}).json()
    assert start['subject'].startswith('Re:') and start['body'].startswith('Ciao Elena,')
    body = 'Ciao {nome},\n\nsì, la casa è libera.\nVieni a trovarci!\n\nLight Blue'
    r = client.post('/api/admin/email/compose/send', headers=auth, json={
        'kind': 'message', 'id': m['id'], 'subject': 'Re: dicembre', 'body': body,
        'button': {'label': 'Prenota ora', 'url': 'https://www.lightblueanguillara.com/book'}})
    assert r.status_code == 200, r.text
    mail = [x for x in sent_emails if x['to'] == ['elena@example.com'] and x['subject'] == 'Re: dicembre'][-1]
    assert ACQUA in mail['html'] and '/api/brand/logo-256.png' in mail['html']        # carta intestata
    assert 'Ciao Elena,' in mail['html'] and '<br>' in mail['html'] and 'Prenota ora' in mail['html']
    assert 'Disiscriviti' not in mail['html']
    chat = r.json()['message']['chat'][-1]
    assert chat['subject'] == 'Re: dicembre' and 'Ciao Elena,' in chat['content']
    assert r.json()['message']['status'] == 'replied'
    assert mongo.email_outbox.find_one({'id': r.json()['email_id']})['key'] == 'manuale:libero'


def test_email_from_booking_card_and_preview(client, auth, mongo, sent_emails):
    b = _manual(client, auth, ci=20, co=23)['booking']
    draft = {'kind': 'booking', 'id': b['id'], 'key': 'risposta_date_disponibili', 'subject': 'Per te, {nome}',
             'body': 'Ciao {nome},\n\narrivi {data_arrivo}.\n\n{firma}'}
    pv = client.post('/api/admin/email/compose/preview', headers=auth, json=draft).json()
    assert pv['subject'] == 'Per te, Anna' and ACQUA in pv['html']
    r = client.post('/api/admin/email/compose/send', headers=auth, json=draft)
    assert r.status_code == 200
    rec = mongo.email_outbox.find_one({'id': r.json()['email_id']})
    assert rec['booking_id'] == b['id'] and rec['key'] == 'manuale:risposta_date_disponibili'
    bad = client.post('/api/admin/email/compose/preview', headers=auth,
                      json={**draft, 'button': {'label': 'X', 'url': 'javascript:alert(1)'}})
    assert bad.status_code == 422


def test_safety_block_applies_to_manual_and_marketing(client, auth, mongo, sent_emails, monkeypatch):
    monkeypatch.setenv('EMAIL_SOLO_A', 'proprietario@example.com')
    b = _manual(client, auth, ci=20, co=23)['booking']
    sent_emails.clear()
    r = client.post('/api/admin/email/compose/send', headers=auth,
                    json={'kind': 'booking', 'id': b['id'], 'subject': 'Ciao', 'body': 'Ciao!'})
    assert r.status_code == 502 and 'prova' in r.json()['detail']
    mongo.subscribers.insert_one({'id': 's1', 'email': 'iscritto@example.com', 'name': 'Marco Neri'})
    m = client.post('/api/admin/marketing/send', headers=auth,
                    json={'subject': 'Offerta', 'body': 'Ciao {nome}!', 'recipients': ['iscritto@example.com']}).json()
    assert m['sent'] == 0 and m['failed'] == 1
    assert sent_emails == []                                                      # nessuna email è partita davvero
    assert mongo.email_outbox.count_documents({'reason': 'solo_prove', 'key': {'$in': ['manuale:libero', 'marketing']}}) == 2


def test_marketing_personal_name_and_unsubscribe(client, auth, mongo, sent_emails):
    mongo.subscribers.insert_many([{'id': 's1', 'email': 'marco@example.com', 'name': 'Marco Neri'},
                                   {'id': 's2', 'email': 'anonimo@example.com'}])
    r = client.post('/api/admin/marketing/send', headers=auth, json={
        'subject': 'Last minute', 'key': 'offerta_last_minute', 'body': 'Ciao {nome},\n\nabbiamo date libere.',
        'button': {'label': 'Vedi le date', 'url': 'https://www.lightblueanguillara.com/book'},
        'recipients': ['marco@example.com', 'anonimo@example.com']}).json()
    assert r['sent'] == 2
    by_to = {x['to'][0]: x for x in sent_emails}
    assert 'Ciao Marco,' in by_to['marco@example.com']['html']
    assert 'Ciao,' in by_to['anonimo@example.com']['html'] and '{nome}' not in by_to['anonimo@example.com']['html']
    for x in by_to.values():
        assert ACQUA in x['html'] and 'Disiscriviti' in x['html'] and '/disiscrizione?token=' in x['html']
        assert 'List-Unsubscribe' in x['headers'] and x.get('reply_to')          # le risposte arrivano al gestore
        assert 'text-align:center' in x['html']                                   # pulsante centrato
    log = client.get('/api/admin/marketing/logs', headers=auth).json()[0]
    assert log['body'].startswith('Ciao {nome}') and log['sent_count'] == 2


def test_owner_test_email(client, auth, mongo, sent_emails):
    _contact(client)
    m = mongo.contact_messages.find_one({'email': 'elena@example.com'})
    r = client.post('/api/admin/email/compose/test', headers=auth,
                    json={'kind': 'message', 'id': m['id'], 'subject': 'Re', 'body': 'Ciao {nome}'}).json()
    assert r['ok'] and any(x['subject'] == '[Prova] Re' and x['to'] == ['notify@example.com'] for x in sent_emails)


def test_compose_requires_login(client):
    assert client.post('/api/admin/email/compose/start', json={'kind': 'marketing'}).status_code in (401, 403)
    assert client.post('/api/admin/email/compose/send', json={}).status_code in (401, 403, 422)


def test_custom_templates_create_edit_delete(client, auth, mongo):
    r = client.post('/api/admin/messages/templates', headers=auth, json={
        'title': 'Ponte del 2 giugno', 'group': 'Offerte', 'subject': 'Un ponte sul lago, {nome}?',
        'body': 'Ciao {nome},\n\nil 2 giugno è vicino.\n\n{firma}', 'button_label': 'Prenota', 'button_var': 'link_prenota'})
    assert r.status_code == 200, r.text
    key = r.json()['key']
    assert key.startswith('custom_') and r.json()['custom'] and r.json()['group'] == 'Offerte'
    bad = client.post('/api/admin/messages/templates', headers=auth, json={
        'title': 'X1', 'group': 'Offerte', 'subject': 'S', 'body': 'Ciao {wifi}'})
    assert bad.status_code == 400                                         # dato non disponibile nei modelli a mano
    # compare nel Marketing e si apre con il suo pulsante
    mk = client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'marketing', 'key': key}).json()
    assert mk['subject'] == 'Un ponte sul lago, {nome}?' and mk['button']['label'] == 'Prenota'
    # modifica: diventa una risposta, sparisce dal Marketing
    client.put(f'/api/admin/messages/templates/{key}/email', headers=auth, json={'group': 'Risposte', 'title': 'Ponte'})
    keys = {t['key'] for t in client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'marketing'}).json()['templates']}
    assert key not in keys
    # spento: non compare nel menu
    client.put('/api/admin/messages/templates/estate_lago/email', headers=auth, json={'active': False})
    keys = {t['key'] for t in client.post('/api/admin/email/compose/start', headers=auth, json={'kind': 'marketing'}).json()['templates']}
    assert 'estate_lago' not in keys
    # eliminazione: il creato sparisce, quello di partenza resta eliminato anche dopo il riavvio
    assert client.delete(f'/api/admin/messages/templates/{key}/email', headers=auth).status_code == 200
    assert client.delete('/api/admin/messages/templates/auguri_pasqua/email', headers=auth).status_code == 200
    assert client.delete('/api/admin/messages/templates/prenotazione_confermata/email', headers=auth).status_code == 400
    client.portal.call(__import__('messaging').seed)
    listed = {i['key'] for i in client.get('/api/admin/messages/templates', headers=auth).json()}
    assert key not in listed and 'auguri_pasqua' not in listed and 'sconto_ritorno' not in listed
    # rimettiamo come prima per gli altri test
    mongo.message_templates.update_many({}, {'$unset': {'deleted': ''}})


def test_reply_to_general_email_then_optional_override(client, auth, mongo, sent_emails):
    """Le risposte degli ospiti vanno all'email generale; «Rispondi a» (facoltativo) la sostituisce."""
    b = _manual(client, auth, ci=20, co=23)['booking']
    draft = {'kind': 'booking', 'id': b['id'], 'subject': 'Ciao', 'body': 'Ciao {nome}'}
    client.put('/api/admin/settings', headers=auth, json={'villa_email': 'info@casa-esempio.it', 'email_reply_to': ''})
    client.post('/api/admin/email/compose/send', headers=auth, json=draft)
    assert sent_emails[-1]['reply_to'] == 'info@casa-esempio.it'
    client.put('/api/admin/settings', headers=auth, json={'email_reply_to': 'personale@esempio.it'})
    client.post('/api/admin/email/compose/send', headers=auth, json=draft)
    assert sent_emails[-1]['reply_to'] == 'personale@esempio.it'
    assert client.put('/api/admin/settings', headers=auth, json={'email_reply_to': 'non-valida'}).status_code == 422
