"""Pannello: recensioni (pubblica / nascondi / rispondi) e «Chiedi recensione» quando vuoi, via email o WhatsApp."""
from datetime import date, datetime, timedelta, timezone
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

import messaging
import reviews as R
from auth import get_current_admin
from db import db, get_settings
from email_helpers import is_placeholder_email
import whatsapp_queue as W

router = APIRouter()


@router.get("/admin/reviews")
async def list_reviews(admin=Depends(get_current_admin)):
    items = await db.reviews.find({}, {'_id': 0}).sort('created_at', -1).to_list(1000)
    for r in items:
        r['stay'] = R.stay_label(r.get('check_in'))
    counts = {s: sum(1 for r in items if r['status'] == s) for s in R.STATUSES}
    return {'reviews': items, 'counts': counts}


class ReviewUpdate(BaseModel):
    status: Optional[Literal['da_approvare', 'pubblicata', 'nascosta']] = None
    reply: Optional[str] = Field(default=None, max_length=2000)


@router.patch("/admin/reviews/{review_id}")
async def update_review(review_id: str, payload: ReviewUpdate, admin=Depends(get_current_admin)):
    r = await db.reviews.find_one({'id': review_id}, {'_id': 0})
    if not r:
        raise HTTPException(404, 'Recensione non trovata')
    now = datetime.now(timezone.utc).isoformat()
    patch = {'updated_at': now}
    if payload.status is not None:
        patch['status'] = payload.status
        if payload.status == R.PUBLISHED and not r.get('published_at'):
            patch['published_at'] = now
    if payload.reply is not None:
        reply = payload.reply.strip()
        patch['reply'] = reply
        patch['reply_at'] = now if reply else None
    await db.reviews.update_one({'id': review_id}, {'$set': patch})
    r = await db.reviews.find_one({'id': review_id}, {'_id': 0})
    r['stay'] = R.stay_label(r.get('check_in'))
    return r


@router.delete("/admin/reviews/{review_id}")
async def delete_review(review_id: str, admin=Depends(get_current_admin)):
    res = await db.reviews.delete_one({'id': review_id})
    if not res.deleted_count:
        raise HTTPException(404, 'Recensione non trovata')
    return {'ok': True}


@router.get("/admin/reviews/stays")
async def past_stays(days: int = 365, admin=Depends(get_current_admin)):
    """Soggiorni conclusi a cui si può chiedere una recensione (dal sito o inseriti a mano)."""
    today = date.today()
    since = (today - timedelta(days=max(1, min(days, 3 * 365)))).isoformat()
    stays = await db.bookings.find(
        {'status': 'confirmed', 'source': {'$in': list(R.SOURCES)},
         'check_out': {'$lte': today.isoformat(), '$gte': since}},
        {'_id': 0, 'id': 1, 'guest_name': 1, 'guest_email': 1, 'guest_phone': 1, 'check_in': 1, 'check_out': 1,
         'source': 1, 'contact_whatsapp': 1, 'reminders': 1},
    ).sort('check_out', -1).to_list(1000)
    done = await R.reviewed_booking_ids(s['id'] for s in stays)
    out = []
    for s in stays:
        email = s.get('guest_email')
        out.append({
            'booking_id': s['id'], 'guest_name': s.get('guest_name') or '', 'check_in': s.get('check_in'),
            'check_out': s.get('check_out'), 'source': s.get('source'),
            'has_email': not is_placeholder_email(email), 'has_phone': bool(W.normalize_phone(s.get('guest_phone'))),
            'whatsapp_consent': messaging.whatsapp_allowed(s),
            'requested_at': (s.get('reminders') or {}).get('grazie_recensione'),
            'reviewed': s['id'] in done,
        })
    return {'stays': out}


class RequestReview(BaseModel):
    booking_id: str
    channel: Literal['email', 'whatsapp']


@router.post("/admin/reviews/request")
async def request_review(payload: RequestReview, admin=Depends(get_current_admin)):
    """Manda subito l'email di richiesta recensione, o mette il WhatsApp nella lista «al tocco»."""
    b = await db.bookings.find_one({'id': payload.booking_id}, {'_id': 0})
    if not b:
        raise HTTPException(404, 'Prenotazione non trovata')
    if b.get('source') not in R.SOURCES or b.get('status') != 'confirmed':
        raise HTTPException(400, 'Si può chiedere la recensione solo per i soggiorni confermati del sito o inseriti a mano')
    if await db.reviews.find_one({'booking_id': b['id']}, {'_id': 1}):
        raise HTTPException(409, 'Questo ospite ha già lasciato la recensione')
    settings = await get_settings()
    variables = messaging.booking_vars(b, settings)
    now = datetime.now(timezone.utc).isoformat()
    if payload.channel == 'email':
        if is_placeholder_email(b.get('guest_email')):
            raise HTTPException(400, "Per questo ospite non c'è un indirizzo email")
        sent = await messaging.send_template_email('grazie_recensione', b['guest_email'], variables,
                                                   settings=settings, booking=b)
        if sent is None:
            raise HTTPException(400, "Il modello email «Grazie e recensione» è spento: riattivalo in Messaggi automatici")
        await db.bookings.update_one({'id': b['id']}, {'$set': {'reminders.grazie_recensione': now}})
        return {'ok': bool(sent), 'channel': 'email'}
    if not W.normalize_phone(b.get('guest_phone')):
        raise HTTPException(400, "Per questo ospite non c'è un numero di telefono valido")
    item_id = await messaging.queue_whatsapp('grazie_recensione', b, variables, for_date=b.get('check_out'))
    if not item_id:
        raise HTTPException(400, "Il modello WhatsApp «Grazie e recensione» è spento: riattivalo in Messaggi automatici")
    await db.bookings.update_one({'id': b['id']}, {'$set': {'reminders.grazie_recensione': now}})
    return {'ok': True, 'channel': 'whatsapp', 'whatsapp_id': item_id}
