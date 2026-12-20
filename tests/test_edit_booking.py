"""«Modifica» prenotazione: si salvano tutti i campi del modulo, con il prezzo protetto se c'è di mezzo Stripe."""
import pytest

from test_api import d


def add(mongo, **kw):
    b = {'id': 'b1', 'guest_name': 'Mario Rossi', 'guest_email': 'mario@example.com', 'guest_phone': '3331234567',
         'check_in': d(20), 'check_out': d(23), 'adults': 2, 'children': 0, 'total_price': 360, 'deposit_amount': 0,
         'is_refundable': True, 'status': 'confirmed', 'payment_status': 'fully_paid', 'source': 'manual', 'notes': 'x', **kw}
    mongo.bookings.insert_one(dict(b))
    return b


def patch(client, auth, **body):
    return client.patch('/api/admin/bookings/b1', headers=auth, json=body)


def test_all_fields_are_saved(client, auth, mongo):
    add(mongo)
    new = {'guest_phone': '3409876543', 'adults': 3, 'children': 1, 'notes': 'culla', 'total_price': 400.5}
    r = patch(client, auth, **new)
    assert r.status_code == 200 and {k: r.json()[k] for k in new} == new
    saved = mongo.bookings.find_one({'id': 'b1'})
    assert {k: saved[k] for k in new} == new
    patch(client, auth, notes='', guest_phone=None)                  # note svuotate; telefono non indicato
    saved = mongo.bookings.find_one({'id': 'b1'})
    assert saved['notes'] == '' and saved['guest_phone'] == '3409876543'


@pytest.mark.parametrize('bad', [{'adults': 0}, {'children': -1}, {'total_price': -5}, {'adults': 50}])
def test_wrong_values_are_refused(client, auth, mongo, bad):
    add(mongo)
    assert patch(client, auth, **bad).status_code == 422


@pytest.mark.parametrize('state,code', [
    ({'payment_intent_id': 'pi_1', 'source': 'website'}, 409),
    ({'payment_intent_id': 'pi_1', 'source': 'website', 'payment_status': 'deposit_paid'}, 409),
    ({'status': 'awaiting_payment', 'payment_status': 'unpaid'}, 409),
    ({'status': 'request', 'payment_status': 'unpaid'}, 409),
    ({'status': 'external', 'source': 'airbnb', 'total_price': 0}, 400),
    ({'payment_choice': 'property', 'payment_status': 'unpaid', 'source': 'website'}, 200),
])
def test_price_protected_when_stripe_is_involved(client, auth, mongo, state, code):
    b = add(mongo, **state)
    assert patch(client, auth, total_price=999, adults=4).status_code == code
    saved = mongo.bookings.find_one({'id': 'b1'})
    assert (saved['total_price'], saved['adults']) == ((999, 4) if code == 200 else (b['total_price'], 2))
    # con il prezzo invariato gli altri dati si cambiano sempre
    assert patch(client, auth, total_price=saved['total_price'], notes='ok').status_code == 200
    assert mongo.bookings.find_one({'id': 'b1'})['notes'] == 'ok'


def test_new_phone_updates_waiting_whatsapp(client, auth, mongo):
    add(mongo)
    mongo.whatsapp_queue.insert_many([
        {'id': 'w1', 'booking_id': 'b1', 'phone': '393331234567', 'status': 'da_inviare', 'key': 'k1', 'created_at': '2026'},
        {'id': 'w2', 'booking_id': 'b1', 'phone': '393331234567', 'status': 'inviato', 'key': 'k2', 'created_at': '2026'}])
    patch(client, auth, guest_phone='340 9876543')
    phones = {w['id']: w['phone'] for w in mongo.whatsapp_queue.find({})}
    assert phones == {'w1': '393409876543', 'w2': '393331234567'}
