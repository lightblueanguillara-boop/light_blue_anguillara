"""TEMPORANEO: questionario per il proprietario (pagina /questionario.htm del sito), da eliminare quando è completo.

Chi compila ha un link personale con un codice segreto e può solo INVIARE: le risposte si leggono soltanto dal
pannello, dove si controllano e si inseriscono nelle impostazioni con un clic. Nulla cambia sul sito da solo.
"""
import asyncio
import hmac
import secrets
from datetime import datetime, timezone
from typing import List

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from auth import get_current_admin
from db import db, get_settings, FRONTEND_URL
from email_helpers import owner_email, send_email_async
from ratelimit import rate_limit

router = APIRouter()
DOC = {'id': 'proprietario'}


class Answer(BaseModel):
    k: str = Field(pattern=r'^[a-z_]{2,40}$')
    q: str = Field(max_length=200)
    a: str = Field(max_length=1500)


class Answers(BaseModel):
    answers: List[Answer] = Field(min_length=1, max_length=60)


@router.post("/questionnaire/{token}")
async def send_answers(token: str, payload: Answers, request: Request):
    rate_limit(request, 'questionnaire', 20, 3600)
    doc = await db.questionnaire.find_one(DOC)
    if not doc or not hmac.compare_digest(doc['token'].encode(), token.encode()):
        raise HTTPException(404, 'Questo link non è più valido: chiedine uno nuovo.')
    await db.questionnaire.update_one(DOC, {'$set': {
        'answers': [a.model_dump() for a in payload.answers], 'sent_at': datetime.now(timezone.utc).isoformat()}})
    to = owner_email(await get_settings())
    if to:      # solo l'avviso: le risposte (Wi-Fi, ingresso, codice fiscale) non viaggiano per email
        import messaging
        subject = '[Light Blue] Questionario compilato'
        asyncio.create_task(send_email_async(to, subject, await messaging.owner_alert_html(
            subject, '<p>Sono arrivate le risposte del questionario. Le trovi nel pannello, in Impostazioni: '
                     'controllale e inseriscile con un clic.</p>'), key='gestore:questionario'))
    return {'ok': True}


async def _state() -> dict:
    doc = await db.questionnaire.find_one(DOC, {'_id': 0}) or {}
    return {'link': f"{FRONTEND_URL}/questionario.htm#{doc['token']}" if doc else None,
            'answers': doc.get('answers') or [], 'sent_at': doc.get('sent_at')}


@router.get("/admin/questionnaire")
async def read_answers(admin=Depends(get_current_admin)):
    return await _state()


@router.post("/admin/questionnaire")
async def create_link(admin=Depends(get_current_admin)):
    await db.questionnaire.update_one(DOC, {'$setOnInsert': {'token': secrets.token_urlsafe(24)}}, upsert=True)
    return await _state()


@router.delete("/admin/questionnaire")
async def close(admin=Depends(get_current_admin)):
    """Cancella le risposte e spegne il link."""
    await db.questionnaire.delete_many({})
    return {'ok': True}
