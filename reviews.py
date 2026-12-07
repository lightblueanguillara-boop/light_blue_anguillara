"""Recensioni sul sito, solo da ospiti che hanno soggiornato davvero.

Ogni prenotazione ha un link personale /recensione/<token> (token = id della prenotazione + firma HMAC, non
indovinabile, nessun dato da salvare). Il link arriva con il messaggio «grazie_recensione» (automatico il giorno
dopo la partenza, oppure mandato dal proprietario quando vuole). Una sola recensione per prenotazione.
Le recensioni restano «da approvare» finché il proprietario non le pubblica dal pannello.
"""
import base64
import hashlib
import hmac
import uuid
from datetime import date, datetime, timezone

from db import db, FRONTEND_URL, JWT_SECRET

PENDING, PUBLISHED, HIDDEN = 'da_approvare', 'pubblicata', 'nascosta'
STATUSES = (PENDING, PUBLISHED, HIDDEN)
# solo prenotazioni vere fatte dal sito o inserite dal proprietario (Airbnb/Booking hanno le loro recensioni)
SOURCES = ('website', 'manual')
MESI = ['gennaio', 'febbraio', 'marzo', 'aprile', 'maggio', 'giugno', 'luglio', 'agosto',
        'settembre', 'ottobre', 'novembre', 'dicembre']


def _sig(booking_id: str) -> str:
    return hmac.new(f'review:{JWT_SECRET}'.encode(), booking_id.encode(), hashlib.sha256).hexdigest()[:24]


def token_for(booking_id: str) -> str:
    raw = base64.urlsafe_b64encode(str(booking_id).encode()).decode().rstrip('=')
    return f'{raw}.{_sig(str(booking_id))}'


def booking_id_from_token(token: str):
    try:
        raw, sig = str(token).rsplit('.', 1)
        booking_id = base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4)).decode()
    except Exception:
        return None
    return booking_id if booking_id and hmac.compare_digest(sig, _sig(booking_id)) else None


def link_for(booking_id: str) -> str:
    return f'{FRONTEND_URL}/recensione/{token_for(booking_id)}' if booking_id else ''


def eligible(b: dict, today: date = None) -> bool:
    """Si può lasciare la recensione: soggiorno confermato, dal sito o manuale, dal giorno della partenza in poi."""
    today = today or date.today()
    return (b.get('status') == 'confirmed' and b.get('source') in SOURCES
            and (b.get('check_out') or '9999') <= today.isoformat())


def suggested_name(full_name: str) -> str:
    """'Giulia Russo' → 'Giulia R.' (il nome da mostrare lo sceglie comunque l'ospite)."""
    parts = (full_name or '').split()
    if not parts:
        return ''
    return parts[0] if len(parts) == 1 else f'{parts[0]} {parts[-1][0].upper()}.'


def stay_label(check_in: str) -> str:
    try:
        d = date.fromisoformat(str(check_in)[:10])
    except (TypeError, ValueError):
        return ''
    return f'{MESI[d.month - 1]} {d.year}'


async def ensure_indexes() -> None:
    await db.reviews.create_index('booking_id', unique=True)
    await db.reviews.create_index([('status', 1), ('created_at', -1)])


async def create(b: dict, rating: int, text: str, display_name: str) -> dict:
    now = datetime.now(timezone.utc).isoformat()
    doc = {
        'id': uuid.uuid4().hex, 'booking_id': b['id'], 'rating': int(rating), 'text': text.strip(),
        'display_name': display_name.strip(), 'guest_name': b.get('guest_name') or '',
        'check_in': b.get('check_in'), 'check_out': b.get('check_out'),
        'status': PENDING, 'reply': '', 'reply_at': None, 'created_at': now, 'updated_at': now,
        'published_at': None,
    }
    await db.reviews.insert_one(dict(doc))
    return doc


def public(r: dict) -> dict:
    return {'id': r['id'], 'rating': r['rating'], 'text': r['text'], 'display_name': r['display_name'],
            'stay': stay_label(r.get('check_in')), 'reply': r.get('reply') or '',
            'published_at': r.get('published_at')}


async def published_summary(limit: int = 50) -> dict:
    items = await db.reviews.find({'status': PUBLISHED}, {'_id': 0}).sort('published_at', -1).to_list(limit)
    pipeline = [{'$match': {'status': PUBLISHED}},
                {'$group': {'_id': None, 'avg': {'$avg': '$rating'}, 'count': {'$sum': 1}}}]
    agg = await db.reviews.aggregate(pipeline).to_list(1)
    count = agg[0]['count'] if agg else 0
    average = round(agg[0]['avg'], 1) if agg else None
    return {'count': count, 'average': average, 'reviews': [public(r) for r in items]}


async def reviewed_booking_ids(booking_ids) -> set:
    docs = await db.reviews.find({'booking_id': {'$in': list(booking_ids)}}, {'_id': 0, 'booking_id': 1}).to_list(None)
    return {d['booking_id'] for d in docs}
