"""Recensioni: pagina pubblica (modulo con link personale) e elenco delle recensioni pubblicate."""
import asyncio
import re

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from pymongo.errors import DuplicateKeyError

import reviews as R
from db import db, get_settings
from notifications import notify
from ratelimit import rate_limit

router = APIRouter()


@router.get("/reviews")
async def published_reviews():
    """Recensioni pubblicate, con media e numero (per la home del sito)."""
    return await R.published_summary()


async def _booking_from_token(token: str) -> dict:
    booking_id = R.booking_id_from_token(token)
    b = await db.bookings.find_one({'id': booking_id}, {'_id': 0}) if booking_id else None
    if not b:
        raise HTTPException(404, 'Link non valido')
    return b


@router.get("/reviews/form/{token}")
async def review_form(token: str, request: Request):
    rate_limit(request, 'review-form', 60, 3600)
    b = await _booking_from_token(token)
    settings = await get_settings()
    already = await db.reviews.find_one({'booking_id': b['id']}, {'_id': 0, 'id': 1})
    if already:
        state = 'gia_lasciata'
    elif b.get('status') != 'confirmed' or b.get('source') not in R.SOURCES:
        state = 'non_disponibile'
    elif not R.eligible(b):
        state = 'troppo_presto'
    else:
        state = 'aperto'
    return {
        'state': state,
        'first_name': (b.get('guest_name') or '').split(' ')[0] if b.get('guest_name') else '',
        'suggested_name': R.suggested_name(b.get('guest_name')),
        'stay': R.stay_label(b.get('check_in')),
        'google_url': settings.get('review_url') or '',
    }


class ReviewCreate(BaseModel):
    rating: int = Field(ge=1, le=5)
    text: str = Field(min_length=10, max_length=2000)
    display_name: str = Field(min_length=2, max_length=60)
    consent: bool

    @field_validator('display_name')
    @classmethod
    def _one_line(cls, v: str) -> str:
        return ' '.join(v.split())

    @field_validator('text')
    @classmethod
    def _tidy(cls, v: str) -> str:
        lines = [' '.join(x.split()) for x in v.replace('\r', '').split('\n')]
        return re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()

    @field_validator('consent')
    @classmethod
    def _consent(cls, v: bool) -> bool:
        if not v:
            raise ValueError('Per inviare la recensione serve il consenso alla pubblicazione')
        return v


@router.post("/reviews/{token}")
async def submit_review(token: str, payload: ReviewCreate, request: Request):
    rate_limit(request, 'review-submit', 10, 3600)
    b = await _booking_from_token(token)
    if not R.eligible(b):
        raise HTTPException(400, 'La recensione si può lasciare dal giorno della partenza')
    if len(payload.text) < 10:
        raise HTTPException(422, 'Scrivi almeno qualche parola (minimo 10 caratteri)')
    try:
        review = await R.create(b, payload.rating, payload.text, payload.display_name)
    except DuplicateKeyError:
        raise HTTPException(409, 'Hai già lasciato una recensione per questo soggiorno, grazie!')
    asyncio.create_task(notify('new_review', review=review))
    settings = await get_settings()
    return {'ok': True, 'google_url': settings.get('review_url') or ''}
