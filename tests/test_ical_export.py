"""Calendario per Airbnb e Booking: solo le date decise sul sito, senza dati degli ospiti."""
from icalendar import Calendar

from test_api import d
from test_booking_requests import request_payload


def _export(client):
    r = client.get('/api/ical/export.ics')
    assert r.status_code == 200 and r.headers['content-type'].startswith('text/calendar')
    return r.text, [(str(e.decoded('dtstart')), str(e.decoded('dtend'))) for e in Calendar.from_ical(r.content).walk('VEVENT')]


def test_export_from_acceptance_until_rejection(client, auth):
    bid = client.post('/api/bookings/request', json=request_payload()).json()['booking_id']
    assert _export(client)[1] == []                                   # richiesta ancora da valutare
    client.post(f'/api/admin/bookings/{bid}/approve', headers=auth)
    text, events = _export(client)
    assert events == [(d(40), d(43))] and 'Mario' not in text and 'mario' not in text
    client.post(f'/api/admin/bookings/{bid}/reject', headers=auth, json={})
    assert _export(client)[1] == []                                   # rifiutata: le date si riaprono


def test_export_only_site_dates(client, mongo):
    def add(id, status, source, a, b):
        mongo.bookings.insert_one({'id': id, 'status': status, 'source': source, 'check_in': d(a), 'check_out': d(b)})
    add('conf', 'confirmed', 'website', 10, 12)
    add('mano', 'confirmed', 'manual', 20, 22)
    add('chiuse', 'blocked', 'block', 30, 32)
    add('ext-airbnb-x', 'external', 'airbnb', 50, 52)
    add('ext-booking-x', 'external', 'booking', 60, 62)
    add('mano-booking', 'confirmed', 'booking', 64, 66)               # prenotazione Booking inserita a mano
    add('pagando', 'pending', 'website', 70, 72)
    add('annullata', 'cancelled', 'website', 80, 82)
    add('scaduta', 'expired', 'website', 84, 86)
    add('passata', 'confirmed', 'website', -5, -2)
    assert sorted(_export(client)[1]) == [(d(10), d(12)), (d(20), d(22)), (d(30), d(32))]
