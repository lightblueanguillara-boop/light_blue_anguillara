"""Notizie da Stripe: rimborsi fatti dalla Dashboard, rimborsi falliti, contestazioni; pagina «pagamento riuscito»."""
import time

import pytest
import stripe

from test_api import _webhook_event, checkout_payload, wait_for
from test_safety import HOOK, _paid_booking, refunds  # noqa: F401  (fixture)


def _hook(client, monkeypatch, etype, obj):
    _webhook_event(monkeypatch, etype, obj)
    r = client.post('/api/webhook/stripe', content=b'{}', headers=HOOK)
    assert r.status_code == 200, r.text


def _charge(amount_refunded, refunded=False, pi='pi_1'):
    return {'id': 'ch_1', 'payment_intent': pi, 'amount': 36000, 'amount_refunded': amount_refunded, 'refunded': refunded}


# ------------------------------------------------------------ pagamento: dati per la Dashboard di Stripe
def test_checkout_sends_guest_and_booking_to_stripe(client, fake_stripe, instant):
    j = client.post('/api/bookings/checkout', json=checkout_payload()).json()
    kw = fake_stripe.sessions[j['session_id']]['kw']
    pid = kw['payment_intent_data']
    assert j['booking_id'] in pid['description'] and 'Mario' in pid['description']
    assert pid['metadata']['booking_id'] == j['booking_id']


def test_paid_booking_records_amount_paid(client, mongo, monkeypatch, instant):
    b = _paid_booking(client, monkeypatch, mongo)
    assert b['amount_paid'] == 360.0


# ------------------------------------------------------------ pagina «pagamento riuscito»
def test_status_says_confirmed(client, mongo, monkeypatch, instant):
    j = client.post('/api/bookings/checkout', json=checkout_payload()).json()
    from test_safety import _pay_via_webhook
    _pay_via_webhook(client, monkeypatch, j['session_id'])
    r = client.get(f"/api/payments/status/{j['session_id']}").json()
    assert r['payment_status'] == 'paid' and r['booking_confirmed'] is True


def test_status_paid_on_closed_booking_is_not_confirmed(client, mongo, monkeypatch, instant, fake_stripe):
    j = client.post('/api/bookings/checkout', json=checkout_payload()).json()
    mongo.bookings.update_one({'id': j['booking_id']}, {'$set': {'status': 'cancelled'}})
    fake_stripe.pay(j['session_id'])
    r = client.get(f"/api/payments/status/{j['session_id']}").json()      # primo controllo (dal polling)
    assert r['payment_status'] == 'paid' and r['booking_confirmed'] is False
    r = client.get(f"/api/payments/status/{j['session_id']}").json()      # già registrato
    assert r['booking_confirmed'] is False


# ------------------------------------------------------------ rimborso fatto dalla Dashboard di Stripe
def test_dashboard_full_refund_is_recorded(client, mongo, monkeypatch, instant, pushes, sent_emails):
    b = _paid_booking(client, monkeypatch, mongo)
    _hook(client, monkeypatch, 'charge.refunded', _charge(36000, refunded=True))
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['payment_status'] == 'refunded' and after['refund_amount'] == 360.0
    assert after['refund_source'] == 'stripe' and after['status'] == 'confirmed'   # non cancellata da sola
    assert wait_for(lambda: any(p['kind'] == 'refund_external' for p in pushes))
    assert wait_for(lambda: any('Rimborso fatto da Stripe' in m['subject'] for m in sent_emails))
    # Stripe può ripetere lo stesso evento: nessun secondo avviso
    _hook(client, monkeypatch, 'charge.refunded', _charge(36000, refunded=True))
    time.sleep(0.3)
    assert len([p for p in pushes if p['kind'] == 'refund_external']) == 1


def test_dashboard_partial_refund_then_cancel_from_panel(client, auth, mongo, monkeypatch, instant, refunds, sent_emails):
    b = _paid_booking(client, monkeypatch, mongo)
    _hook(client, monkeypatch, 'charge.refunded', _charge(10000))          # 100 € restituiti da Stripe
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['payment_status'] == 'fully_paid' and after['refund_amount'] == 100.0
    p = client.get(f"/api/admin/bookings/{b['id']}/refund-preview", headers=auth).json()
    assert p['refunded_before'] == 100.0 and p['max'] == 260.0 and p['suggested'] == 260.0
    # non si può rimborsare più di quanto resta
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 300}).status_code == 400
    r = client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 260})
    assert r.status_code == 200
    assert refunds.calls[0]['amount'] == 26000
    done = mongo.bookings.find_one({'id': b['id']})
    assert done['status'] == 'cancelled' and done['refund_amount'] == 360.0 and done['refund_source'] == 'pannello'
    assert 'refund_lock' not in done
    # la notizia di Stripe sul rimborso fatto dal pannello non crea doppioni
    _hook(client, monkeypatch, 'charge.refunded', _charge(36000, refunded=True))
    assert mongo.bookings.find_one({'id': b['id']})['refund_source'] == 'pannello'


def test_panel_refund_webhook_is_not_reported_as_external(client, auth, mongo, monkeypatch, instant, refunds, pushes):
    b = _paid_booking(client, monkeypatch, mongo)
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 200}).status_code == 200
    _hook(client, monkeypatch, 'charge.refunded', _charge(20000))
    time.sleep(0.3)
    assert not any(p['kind'] == 'refund_external' for p in pushes)


def test_webhook_during_panel_refund_is_ignored(client, mongo, monkeypatch, instant, pushes):
    b = _paid_booking(client, monkeypatch, mongo)
    mongo.bookings.update_one({'id': b['id']}, {'$set': {'refund_lock': 'adesso'}})
    _hook(client, monkeypatch, 'charge.refunded', _charge(20000))
    assert 'refund_at' not in mongo.bookings.find_one({'id': b['id']})


def test_refund_for_unknown_payment_is_ignored(client, monkeypatch):
    _hook(client, monkeypatch, 'charge.refunded', _charge(500, pi='pi_sconosciuto'))


# ------------------------------------------------------------ riprovare un rimborso dopo un errore
def test_refund_retry_after_stripe_refusal_uses_new_key(client, auth, mongo, monkeypatch, instant, refunds):
    b = _paid_booking(client, monkeypatch, mongo)
    refunds.fail = True
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 100}).status_code == 502
    refunds.fail = False
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 100}).status_code == 200
    assert refunds.calls[-1]['idempotency_key'] == f"refund-{b['id']}-1"


def test_refund_retry_after_network_error_keeps_key(client, auth, mongo, monkeypatch, instant, refunds):
    b = _paid_booking(client, monkeypatch, mongo)
    calls = []

    def flaky(**kw):
        calls.append(kw['idempotency_key'])
        if len(calls) == 1:
            raise stripe.error.APIConnectionError('rete assente')
        return type('R', (), {'id': 're_ok'})()
    monkeypatch.setattr(stripe.Refund, 'create', flaky)
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 100}).status_code == 502
    assert client.post(f"/api/admin/bookings/{b['id']}/cancel-refund", headers=auth, json={'amount': 100}).status_code == 200
    assert calls == [f"refund-{b['id']}", f"refund-{b['id']}"]   # stessa chiave: Stripe non rimborsa due volte


# ------------------------------------------------------------ rimborso non riuscito
def test_refund_failed_alerts_owner(client, mongo, monkeypatch, instant, pushes, sent_emails):
    b = _paid_booking(client, monkeypatch, mongo)
    _hook(client, monkeypatch, 'refund.failed',
          {'id': 're_9', 'payment_intent': 'pi_1', 'amount': 20000, 'failure_reason': 'expired_or_canceled_card'})
    after = mongo.bookings.find_one({'id': b['id']})
    assert after['refund_failed_amount'] == 200.0
    assert wait_for(lambda: any(p['kind'] == 'refund_failed' for p in pushes))
    assert wait_for(lambda: any('rimborso non riuscito' in m['subject'] for m in sent_emails))


# ------------------------------------------------------------ contestazioni (chargeback)
def _dispute(status, reason='fraudulent'):
    return {'id': 'dp_1', 'payment_intent': 'pi_1', 'amount': 36000, 'status': status, 'reason': reason,
            'evidence_details': {'due_by': 1893412800}}   # 31/12/2029 ore 12 UTC


def test_dispute_created_alerts_owner(client, mongo, monkeypatch, instant, pushes, sent_emails):
    b = _paid_booking(client, monkeypatch, mongo)
    _hook(client, monkeypatch, 'charge.dispute.created', _dispute('needs_response'))
    d = mongo.bookings.find_one({'id': b['id']})['dispute']
    assert d['status_label'] == 'da gestire' and d['amount'] == 360.0 and 'non aver fatto lui' in d['reason']
    assert d['due_by'].startswith('2029-12-31')
    assert wait_for(lambda: any(p['kind'] == 'payment_dispute' for p in pushes))
    assert wait_for(lambda: any('pagamento contestato' in m['subject'] for m in sent_emails))
    mail = next(m for m in sent_emails if 'pagamento contestato' in m['subject'])
    assert '31/12/2029' in mail['html']


@pytest.mark.parametrize('status,label,won', [('won', 'vinta', True), ('lost', 'persa', False)])
def test_dispute_closed(client, mongo, monkeypatch, instant, pushes, status, label, won):
    b = _paid_booking(client, monkeypatch, mongo)
    _hook(client, monkeypatch, 'charge.dispute.closed', _dispute(status))
    assert mongo.bookings.find_one({'id': b['id']})['dispute']['status_label'] == label
    assert wait_for(lambda: any(p['kind'] == 'payment_dispute_closed' for p in pushes))


def test_dispute_without_booking_still_alerts(client, monkeypatch, pushes):
    obj = dict(_dispute('needs_response'), payment_intent='pi_altro')
    _hook(client, monkeypatch, 'charge.dispute.created', obj)
    assert wait_for(lambda: any(p['kind'] == 'payment_dispute' for p in pushes))
