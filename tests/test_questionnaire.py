"""Questionario del proprietario (temporaneo)."""
import pytest

from test_api import wait_for

GOOD = {'answers': [{'k': 'checkin_time', 'q': 'Da che ora?', 'a': '15:00'}, {'k': 'wifi_info', 'q': 'Wi-Fi', 'a': 'rete segreta'}]}


@pytest.fixture()
def token(client, auth, mongo):
    mongo.questionnaire.delete_many({})
    yield client.post('/api/admin/questionnaire', headers=auth).json()['link'].split('#')[1]
    mongo.questionnaire.delete_many({})


def test_send_and_read(client, auth, mongo, token, sent_emails):
    before = client.get('/api/admin/settings', headers=auth).json()
    assert client.post(f'/api/questionnaire/{token}', json=GOOD).json() == {'ok': True}      # nessuna risposta torna indietro
    got = client.get('/api/admin/questionnaire', headers=auth).json()
    assert got['answers'] == GOOD['answers'] and got['sent_at'] and token in got['link']
    assert client.get('/api/admin/settings', headers=auth).json() == before                   # nulla cambia da solo
    wait_for(lambda: any('Questionario' in e['subject'] for e in sent_emails))
    assert 'rete segreta' not in str([e for e in sent_emails if 'Questionario' in e['subject']])
    assert client.post('/api/admin/questionnaire', headers=auth).json()['link'].endswith(token)   # il link resta lo stesso


def test_protected(client, auth, token):
    assert client.post('/api/questionnaire/sbagliato', json=GOOD).status_code == 404
    assert client.get(f'/api/questionnaire/{token}').status_code == 405
    for m in ('get', 'post', 'delete'):
        assert getattr(client, m)('/api/admin/questionnaire').status_code in (401, 403)
    assert client.post(f'/api/questionnaire/{token}', json={'answers': [{'k': '$set', 'q': '', 'a': ''}]}).status_code == 422
    assert client.post(f'/api/questionnaire/{token}', json={'answers': [{'k': 'note', 'q': '', 'a': 'x' * 1501}]}).status_code == 422
    client.delete('/api/admin/questionnaire', headers=auth)
    assert client.post(f'/api/questionnaire/{token}', json=GOOD).status_code == 404
