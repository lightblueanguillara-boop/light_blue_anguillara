"""Acconto online + saldo online con link personale, e pagamento in struttura (entrambi spenti di base)."""
import time

import pytest
import stripe

from test_api import d, wait_for
from test_booking_requests import _expand, request_payload
from test_messaging import _at, _manual, _reminders
from test_safety import HOOK, _pay_via_webhook, refunds  # noqa: F401  (fixture)
from test_api import _webhook_event


@pytest.fixture()
def deposit_on(client, mongo):
    mongo.settings.update_one({'id': 'global'}, {'$set': {'deposit_enabled': True, 'deposit_percent': 30,
                                                          'balance_due_days': 10}}, upsert=True)


@pytest.fixture()
def property_on(client, mongo):
    mongo.settings.update_one({'id': 'global'}, {'$set': {'pay_at_property_enabled': True}}, upsert=True)


def _request(client, **kw):
    r = client.post('/api/bookings/request', json=request_payload(**kw))
    assert r.status_code == 200, r.text
    return r.json()


def _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe, ci=40, co=43):
    """Richiesta con acconto, accettata e acconto pagato (360 € totali, 108 € di acconto)."""
    bid = _request(client, ci=ci, co=co, payment_choice='deposit')['booking_id']
    assert client.post(f'/api/admin/bookings/{bid}/approve', headers=auth).status_code == 200
    sid = list(fake_stripe.sessions)[-1]
    _pay_via_webhook(client, monkeypatch, sid, pi='pi_acconto')
    return mongo.bookings.find_one({'id': bid}, {'_id': 0})


def _pay_balance(client, monkeypatch, fake_stripe, token, pi='pi_saldo'):
    r = client.post(f'/api/balance/{token}/checkout')
    assert r.status_code == 200, r.text
    sid = list(fake_stripe.sessions)[-1]
    _pay_via_webhook(client, monkeypatch, sid, pi=pi)
    return r.json()


# ------------------------------------------------------------ quali modi di pagamento si possono scegliere
def test_options_off_by_default(client):
    info = client.get('/api/villa/info').json()
    assert info['deposit_enabled'] is False and info['pay_at_property_enabled'] is False
    assert info['balance_due_days'] == 10
    for choice in ('deposit', 'property'):
        r = client.post('/api/bookings/request', json=request_payload(payment_choice=choice))
        assert r.status_code == 400 and 'non è disponibile' in r.json()['detail']
    assert client.post('/api/bookings/request', json=request_payload(payment_choice='full')).status_code == 200


def test_deposit_rules(client, deposit_on, property_on):
    # tariffa non rimborsabile: si paga tutto
    assert client.post('/api/bookings/request', json=request_payload(payment_choice='deposit', is_refundable=False)).status_code == 400
    assert client.post('/api/bookings/request', json=request_payload(payment_choice='property', is_refundable=False)).status_code == 400
    # arrivo entro i 10 giorni del saldo: si paga tutto
    assert client.post('/api/bookings/request', json=request_payload(ci=8, co=10, payment_choice='deposit')).status_code == 400
    assert client.post('/api/bookings/request', json=request_payload(ci=8, co=10, payment_choice='property')).status_code == 200


def test_settings_validation(client, auth):
    ok = client.put('/api/admin/settings', headers=auth, json={'deposit_enabled': True, 'balance_due_days': 14,
                                                                'pay_at_property_enabled': True})
    assert ok.status_code == 200
    s = client.get('/api/admin/settings', headers=auth).json()
    assert s['deposit_enabled'] and s['balance_due_days'] == 14 and s['pay_at_property_enabled']
    assert client.put('/api/admin/settings', headers=auth, json={'balance_due_days': 0}).status_code == 422
    assert client.put('/api/admin/settings', headers=auth, json={'balance_due_days': 61}).status_code == 422


def test_property_not_in_instant_mode(client, mongo, property_on, deposit_on):
    from test_api import checkout_payload
    mongo.settings.update_one({'id': 'global'}, {'$set': {'booking_mode': 'instant'}})
    assert client.post('/api/bookings/checkout', json=checkout_payload(payment_choice='property')).status_code == 400
    r = client.post('/api/bookings/checkout', json=checkout_payload(payment_choice='deposit'))
    assert r.status_code == 200 and r.json()['amount'] == 108.0


# ------------------------------------------------------------ acconto: richiesta, link, pagamento
def test_deposit_request_flow(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, sent_emails, pushes):
    j = _request(client, payment_choice='deposit')
    assert j['amount_now'] == 108.0 and j['balance_due_date'] == d(30)
    b = mongo.bookings.find_one({'id': j['booking_id']})
    assert b['payment_choice'] == 'deposit' and b['balance_due_days'] == 10 and len(b['balance_token']) > 20
    assert wait_for(lambda: any(m['subject'] == 'Abbiamo ricevuto la tua richiesta' for m in sent_emails))
    assert wait_for(lambda: any(m['subject'].startswith('Nuova richiesta') for m in sent_emails))
    ricevuta = next(m for m in sent_emails if m['subject'] == 'Abbiamo ricevuto la tua richiesta')
    assert 'acconto di € 108,00 online' in ricevuta['text'] and "pagare l'acconto" in ricevuta['text']
    owner = next(m for m in sent_emails if m['subject'].startswith('Nuova richiesta'))
    assert 'Pagamento scelto: acconto di € 108,00' in owner['text']

    assert client.post(f"/api/admin/bookings/{j['booking_id']}/approve", headers=auth).status_code == 200
    sid = list(fake_stripe.sessions)[-1]
    kw = fake_stripe.sessions[sid]['kw']
    assert kw['line_items'][0]['price_data']['unit_amount'] == 10800
    assert kw['metadata']['payment_choice'] == 'deposit' and 'Acconto' in kw['line_items'][0]['price_data']['product_data']['name']
    accettata = next(m for m in sent_emails if m['subject'].startswith('Richiesta accettata'))
    assert 'Acconto da pagare ora: € 108,00' in accettata['text'] and 'Saldo: € 252,00 entro' in accettata['text']
    wa = mongo.whatsapp_queue.find_one({'key': 'richiesta_accettata'})
    assert '€ 108,00' in wa['text'] and '€ 252,00' in wa['text']

    _pay_via_webhook(client, monkeypatch, sid, pi='pi_acconto')
    b = mongo.bookings.find_one({'id': j['booking_id']})
    assert b['status'] == 'confirmed' and b['payment_status'] == 'deposit_paid' and b['amount_paid'] == 108.0
    assert wait_for(lambda: any(m['subject'].startswith('Prenotazione confermata, ti') for m in sent_emails))
    conf = next(m for m in sent_emails if m['subject'].startswith('Prenotazione confermata, ti'))
    assert 'Pagato: € 108,00' in conf['text'] and 'Da saldare: € 252,00' in conf['text']
    assert 'Scadenza del saldo:' in conf['text'] and 'Modalità del saldo: online con la carta' in conf['text']
    assert 'ti mandiamo il link per pagare il saldo' in conf['text']
    # Panoramica / Pagamenti: incassato solo l'acconto
    pay = client.get('/api/admin/payments', headers=auth).json()
    assert pay[0]['received'] == 108.0


def test_deposit_dropped_if_approved_after_balance_deadline(client, auth, mongo, fake_stripe, deposit_on):
    bid = _request(client, payment_choice='deposit')['booking_id']
    # nel frattempo la scadenza del saldo è arrivata (es. date spostate a ridosso dell'arrivo)
    mongo.bookings.update_one({'id': bid}, {'$set': {'balance_due_date': d(0)}})
    assert client.post(f'/api/admin/bookings/{bid}/approve', headers=auth).status_code == 200
    kw = fake_stripe.sessions[list(fake_stripe.sessions)[-1]]['kw']
    assert kw['line_items'][0]['price_data']['unit_amount'] == 36000 and kw['metadata']['payment_choice'] == 'full'
    b = mongo.bookings.find_one({'id': bid})
    assert b['payment_choice'] == 'full' and b['balance_token'] is None


# ------------------------------------------------------------ saldo con il link personale
def test_balance_page_and_payment(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, sent_emails, pushes):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    token = b['balance_token']
    info = client.get(f'/api/balance/{token}').json()
    assert info == {'state': 'due', 'name': 'Mario', 'check_in': d(40), 'check_out': d(43), 'total': 360.0,
                    'paid': 108.0, 'due': 252.0, 'due_date': d(30)}
    assert client.get('/api/balance/sconosciuto').status_code == 404

    # due clic: la prima pagina Stripe viene chiusa, un solo pagamento possibile
    first = client.post(f'/api/balance/{token}/checkout').json()
    second = client.post(f'/api/balance/{token}/checkout').json()
    sids = list(fake_stripe.sessions)
    assert first['amount'] == second['amount'] == 252.0
    assert fake_stripe.sessions[sids[-2]]['status'] == 'expired' and fake_stripe.sessions[sids[-1]]['status'] == 'open'
    kw = fake_stripe.sessions[sids[-1]]['kw']
    assert kw['metadata']['payment_choice'] == 'balance' and kw['line_items'][0]['price_data']['unit_amount'] == 25200
    assert 'Saldo' in kw['payment_intent_data']['description']

    _pay_via_webhook(client, monkeypatch, sids[-1], pi='pi_saldo')
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['status'] == 'confirmed' and after['payment_status'] == 'fully_paid'
    assert after['amount_paid'] == 360.0 and after['balance_payment_intent_id'] == 'pi_saldo'
    assert wait_for(lambda: any(m['subject'] == 'Saldo ricevuto, grazie!' for m in sent_emails))
    assert 'saldo di € 252,00' in next(m for m in sent_emails if m['subject'] == 'Saldo ricevuto, grazie!')['text']
    assert wait_for(lambda: any(m['subject'].startswith('Saldo ricevuto: Mario') for m in sent_emails))
    assert wait_for(lambda: any(p['kind'] == 'balance_paid' for p in pushes))
    assert mongo.whatsapp_queue.find_one({'key': 'saldo_ricevuto'})
    # pagina «pagamento riuscito»
    st = client.get(f'/api/payments/status/{sids[-1]}').json()
    assert st['kind'] == 'balance' and st['booking_confirmed'] is True
    # ora non c'è più niente da pagare
    assert client.get(f'/api/balance/{token}').json()['state'] == 'paid'
    assert client.post(f'/api/balance/{token}/checkout').status_code == 409
    assert client.get('/api/admin/payments', headers=auth).json()[0]['received'] == 360.0


def test_balance_paid_on_cancelled_booking_alerts_owner(client, auth, mongo, monkeypatch, fake_stripe, deposit_on,
                                                         sent_emails, pushes):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    client.post(f"/api/balance/{b['balance_token']}/checkout")
    sid = list(fake_stripe.sessions)[-1]
    mongo.bookings.update_one({'id': b['id']}, {'$set': {'status': 'cancelled'}})
    _pay_via_webhook(client, monkeypatch, sid, pi='pi_saldo')
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['status'] == 'cancelled' and after['payment_status'] == 'deposit_paid'
    assert after['extra_payments'][0]['amount'] == 252.0
    assert wait_for(lambda: any(p['kind'] == 'balance_unexpected' for p in pushes))
    assert wait_for(lambda: any('saldo pagato su prenotazione' in m['subject'] for m in sent_emails))
    assert client.get(f'/api/payments/status/{sid}').json()['booking_confirmed'] is False


def test_marking_paid_by_hand_closes_open_balance_page(client, auth, mongo, monkeypatch, fake_stripe, deposit_on):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    client.post(f"/api/balance/{b['balance_token']}/checkout")
    sid = list(fake_stripe.sessions)[-1]
    r = client.patch(f"/api/admin/bookings/{b['id']}", headers=auth, json={'payment_status': 'fully_paid'})
    assert r.status_code == 200
    assert fake_stripe.sessions[sid]['status'] == 'expired'
    assert client.get(f"/api/balance/{b['balance_token']}").json()['state'] == 'paid'


def test_moving_dates_moves_balance_deadline(client, auth, mongo, monkeypatch, fake_stripe, deposit_on):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    client.patch(f"/api/admin/bookings/{b['id']}", headers=auth, json={'check_in': d(50), 'check_out': d(53)})
    assert mongo.bookings.find_one({'id': b['id']})['balance_due_date'] == d(40)


# ------------------------------------------------------------ messaggi automatici del saldo
def test_balance_link_then_overdue_reminder(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, sent_emails, pushes):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe, ci=40, co=43)   # saldo entro d(30)
    assert _reminders(client, _at(10)).get('saldo_richiesto', 0) == 0            # scadenza lontana: niente
    # 3 giorni prima della scadenza: parte il link del saldo (una volta sola)
    mongo.bookings.update_one({'id': b['id']}, {'$set': {'balance_due_date': d(3)}})
    assert _reminders(client, _at(10))['saldo_richiesto'] == 1
    assert _reminders(client, _at(10, 10))['saldo_richiesto'] == 0
    mail = next(m for m in sent_emails if m['subject'] == 'È il momento del saldo')
    assert '€ 252,00' in mail['text'] and 'Paga il saldo' in mail['html']
    wa = mongo.whatsapp_queue.find_one({'key': 'saldo_richiesto'})
    assert f"/saldo/{b['balance_token']}" in _expand(client, wa['text'])
    assert not any(p['kind'] == 'balance_overdue' for p in pushes)
    # scaduto e non pagato: promemoria all'ospite e avviso a te, una volta sola
    mongo.bookings.update_one({'id': b['id']}, {'$set': {'balance_due_date': d(-1)}})
    assert _reminders(client, _at(10, 20))['promemoria_saldo'] == 1
    assert _reminders(client, _at(10, 30))['promemoria_saldo'] == 0
    prom = next(m for m in sent_emails if m['subject'] == 'Promemoria del saldo')
    assert 'resta da saldare € 252,00' in prom['text'] and 'Paga il saldo' in prom['html']
    assert wait_for(lambda: any(p['kind'] == 'balance_overdue' for p in pushes))
    assert any(m['subject'].startswith('Saldo non pagato: Mario') for m in sent_emails)
    assert mongo.bookings.find_one({'id': b['id']})['status'] == 'confirmed'      # niente si cancella da solo


def test_no_balance_messages_once_paid(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, sent_emails):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    _pay_balance(client, monkeypatch, fake_stripe, b['balance_token'])
    mongo.bookings.update_one({'id': b['id']}, {'$set': {'balance_due_date': d(-1)}})
    done = _reminders(client, _at(10))
    assert done.get('saldo_richiesto', 0) == 0 and done.get('promemoria_saldo', 0) == 0


def test_manual_deposit_booking_reminder_and_link_by_hand(client, auth, mongo, sent_emails):
    # acconto segnato a mano: promemoria qualche giorno prima della scadenza (10 + 3 giorni prima dell'arrivo)
    j = _manual(client, auth, ci=12, co=15, payment_status='deposit_paid', deposit_amount=100,
                guest_email='mano@example.com')
    bid = j['booking']['id']
    assert _reminders(client, _at(10))['promemoria_saldo'] == 1
    prom = next(m for m in sent_emails if m['subject'] == 'Promemoria del saldo')
    assert '€ 260,00' in prom['text'] and 'Paga il saldo' not in prom['html']     # senza link: non gliel'hai mandato
    # «Manda link del saldo» dal pannello
    r = client.post(f'/api/admin/bookings/{bid}/balance-link', headers=auth)
    assert r.status_code == 200 and r.json()['email_sent'] and '/saldo/' in r.json()['link']
    b = mongo.bookings.find_one({'id': bid})
    assert b['balance_token'] and b['balance_due_date'] == d(2)
    assert any(m['subject'] == 'È il momento del saldo' and m['to'] == ['mano@example.com'] for m in sent_emails)
    full = _manual(client, auth, ci=20, co=22, payment_status='fully_paid', guest_email='pagato@example.com')
    assert client.post(f"/api/admin/bookings/{full['booking']['id']}/balance-link", headers=auth).status_code == 409


# ------------------------------------------------------------ pagamento in struttura
def test_pay_at_property_flow(client, auth, mongo, fake_stripe, property_on, sent_emails, pushes):
    j = _request(client, payment_choice='property')
    assert wait_for(lambda: any(m['subject'] == 'Abbiamo ricevuto la tua richiesta' for m in sent_emails))
    assert wait_for(lambda: any(m['subject'].startswith('Nuova richiesta') for m in sent_emails))
    ricevuta = next(m for m in sent_emails if m['subject'] == 'Abbiamo ricevuto la tua richiesta')
    assert "Pagamento: tutto in struttura, all'arrivo" in ricevuta['text']
    assert "paghi tutto all'arrivo, in struttura" in ricevuta['text']
    r = client.post(f"/api/admin/bookings/{j['booking_id']}/approve", headers=auth)
    assert r.status_code == 200 and r.json()['confirmed'] is True
    assert not fake_stripe.sessions                                   # nessun pagamento online
    b = mongo.bookings.find_one({'id': j['booking_id']})
    assert b['status'] == 'confirmed' and b['payment_status'] == 'unpaid'
    assert wait_for(lambda: any(m['subject'].startswith('Prenotazione confermata, ti') for m in sent_emails))
    conf = next(m for m in sent_emails if m['subject'].startswith('Prenotazione confermata, ti'))
    assert 'Da saldare: € 360,00' in conf['text'] and 'Modalità del saldo: in struttura, al tuo arrivo' in conf['text']
    assert 'Pagato:' not in conf['text']
    wa = mongo.whatsapp_queue.find_one({'key': 'prenotazione_confermata'})
    assert 'in struttura' in wa['text']
    assert not any(p['kind'] == 'booking_confirmed' for p in pushes)
    # nessun promemoria del saldo né link per chi paga in struttura
    assert _reminders(client, _at(10)).get('promemoria_saldo', 0) == 0
    # l'ospite paga all'arrivo: lo segni tu, e l'incasso entra nei Pagamenti con la data
    client.patch(f"/api/admin/bookings/{j['booking_id']}", headers=auth, json={'payment_status': 'fully_paid'})
    b = mongo.bookings.find_one({'id': j['booking_id']})
    assert b['paid_at']
    assert client.get('/api/admin/payments', headers=auth).json()[0]['received'] == 360.0


# ------------------------------------------------------------ rimborsi con acconto + saldo (due pagamenti)
def test_refund_split_across_deposit_and_balance(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, refunds):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    _pay_balance(client, monkeypatch, fake_stripe, b['balance_token'])
    p = client.get(f"/api/admin/bookings/{b['id']}/refund-preview", headers=auth).json()
    assert p['paid'] == 360.0 and p['max'] == 360.0 and p['online']
    r = client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 300})
    assert r.status_code == 200, r.text
    # prima dal saldo (252), poi il resto dall'acconto (48)
    assert [(c['payment_intent'], c['amount']) for c in refunds.calls] == [('pi_saldo', 25200), ('pi_acconto', 4800)]
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['status'] == 'cancelled' and after['refund_amount'] == 300.0
    assert after['refunded_by_pi'] == {'pi_saldo': 252.0, 'pi_acconto': 48.0}


def test_refund_half_done_can_be_completed(client, auth, mongo, monkeypatch, fake_stripe, deposit_on):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    _pay_balance(client, monkeypatch, fake_stripe, b['balance_token'])
    calls = []

    def second_fails(**kw):
        calls.append((kw['payment_intent'], kw['amount'], kw['idempotency_key']))
        if kw['payment_intent'] == 'pi_acconto' and len(calls) == 2:
            raise stripe.error.InvalidRequestError('Carta chiusa', 'charge')
        return type('R', (), {'id': f're_{len(calls)}'})()
    monkeypatch.setattr(stripe.Refund, 'create', second_fails)
    r = client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 360})
    assert r.status_code == 502 and 'restituiti finora 252.00' in r.json()['detail']
    mid = mongo.bookings.find_one({'id': b['id']})
    assert mid['status'] == 'confirmed' and mid['refunded_by_pi'] == {'pi_saldo': 252.0} and 'refund_lock' not in mid
    p = client.get(f"/api/admin/bookings/{b['id']}/refund-preview", headers=auth).json()
    assert p['refunded_before'] == 252.0 and p['max'] == 108.0
    r = client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 108})
    assert r.status_code == 200, r.text
    assert calls[-1][:2] == ('pi_acconto', 10800) and calls[-1][2] != calls[1][2]   # chiave nuova dopo il rifiuto
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['status'] == 'cancelled' and after['payment_status'] == 'refunded' and after['refund_amount'] == 360.0


def test_stripe_dashboard_refund_on_balance_payment(client, auth, mongo, monkeypatch, fake_stripe, deposit_on, pushes):
    b = _deposit_booking(client, auth, mongo, monkeypatch, fake_stripe)
    _pay_balance(client, monkeypatch, fake_stripe, b['balance_token'])
    charge = {'id': 'ch_2', 'payment_intent': 'pi_saldo', 'amount': 25200, 'amount_refunded': 25200, 'refunded': True}
    _webhook_event(monkeypatch, 'charge.refunded', charge)
    assert client.post('/api/webhook/stripe', content=b'{}', headers=HOOK).status_code == 200
    after = mongo.bookings.find_one({'id': b['id']})
    # restituito tutto il saldo, ma non l'acconto: non è un rimborso totale
    assert after['refund_amount'] == 252.0 and after['payment_status'] == 'fully_paid'
    assert wait_for(lambda: any(p['kind'] == 'refund_external' for p in pushes))
    _webhook_event(monkeypatch, 'charge.refunded', {**charge, 'id': 'ch_1', 'payment_intent': 'pi_acconto',
                                                    'amount': 10800, 'amount_refunded': 10800})
    client.post('/api/webhook/stripe', content=b'{}', headers=HOOK)
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['refund_amount'] == 360.0 and after['payment_status'] == 'refunded'
    time.sleep(0.1)


def test_texts_unchanged_when_options_off(client, sent_emails):
    _request(client)
    assert wait_for(lambda: any(m['subject'] == 'Abbiamo ricevuto la tua richiesta' for m in sent_emails))
    mail = next(m for m in sent_emails if m['subject'] == 'Abbiamo ricevuto la tua richiesta')
    assert 'Pagamento:' not in mail['text'] and 'ti mandiamo un link per pagare in modo sicuro' in mail['text']


def test_new_reminder_switch_saves(client, auth):
    r = client.put('/api/admin/settings', headers=auth, json={'reminders': {'saldo_richiesto': {'enabled': False, 'time': '09:30'}}})
    assert r.status_code == 200
    assert client.get('/api/admin/settings', headers=auth).json()['reminders']['saldo_richiesto'] == {'enabled': False, 'time': '09:30'}


def test_free_cancellation_days_setting(client, auth):
    """La disdetta gratuita si imposta in Prezzi; ogni prenotazione tiene i giorni in vigore quando è stata fatta."""
    assert client.get('/api/villa/info').json()['free_cancellation_days'] == 10
    assert client.put('/api/admin/settings', headers=auth, json={'free_cancellation_days': 0}).status_code == 422
    assert client.put('/api/admin/settings', headers=auth, json={'free_cancellation_days': 61}).status_code == 422
    assert client.put('/api/admin/settings', headers=auth, json={'free_cancellation_days': 20}).status_code == 200
    assert client.get('/api/villa/info').json()['free_cancellation_days'] == 20
    bid = _request(client)['booking_id']
    b = next(x for x in client.get('/api/admin/bookings', headers=auth).json() if x['id'] == bid)
    assert b['free_cancellation_days'] == 20
    # cambiare l'impostazione dopo non tocca la prenotazione già fatta
    assert client.put('/api/admin/settings', headers=auth, json={'free_cancellation_days': 5}).status_code == 200
    b = next(x for x in client.get('/api/admin/bookings', headers=auth).json() if x['id'] == bid)
    assert b['free_cancellation_days'] == 20


def test_refund_uses_booking_cancellation_days():
    import pricing, messaging
    from datetime import date, timedelta
    ci = (date.today() + timedelta(days=15)).isoformat()
    base = {'check_in': ci, 'is_refundable': True, 'payment_status': 'fully_paid', 'total_price': 300}
    assert pricing.compute_refund_amount(base)['percent'] == 100                                 # vecchie: 10 giorni
    assert pricing.compute_refund_amount({**base, 'free_cancellation_days': 20})['percent'] == 0
    assert pricing.compute_refund_amount({**base, 'free_cancellation_days': 14})['percent'] == 100
    assert 'almeno 20 giorni' in messaging._policy({**base, 'free_cancellation_days': 20})
    assert 'almeno 10 giorni' in messaging._policy(base)
