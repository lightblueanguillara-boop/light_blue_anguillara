"""Scheda «Scrivi email»: un solo modo per scrivere a mano, con la stessa carta intestata delle email automatiche.

Si usa da: Inbox (risposta a un messaggio), scheda di una prenotazione, Marketing (iscritti alla newsletter).
Il proprietario sceglie un modello dal menu a tendina (o testo libero), lo modifica in testo normale (niente HTML),
vede l'anteprima, può mandarsi una prova e poi invia. Tutto passa da send_email_async: registro, blocco di sicurezza,
limite giornaliero.
"""
import logging
import re
import uuid
from datetime import datetime, timezone
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field, field_validator

import message_templates as T
import messaging
import short_links
from auth import get_current_admin, newsletter_token
from db import db, get_settings, FRONTEND_URL
from email_helpers import BLOCK_REASONS, is_placeholder_email, owner_email, send_email_async
from ratelimit import rate_limit

router = APIRouter()
Kind = Literal['booking', 'message', 'marketing']


class Button(BaseModel):
    label: str = Field(min_length=1, max_length=60)
    url: str = Field(max_length=1000)

    @field_validator('url')
    @classmethod
    def _url(cls, v: str) -> str:
        v = v.strip()
        if not re.match(r'^https?://\S+$', v):
            raise ValueError('Il link del pulsante deve iniziare con https://')
        return v


class Draft(BaseModel):
    kind: Kind
    id: Optional[str] = None                 # prenotazione o messaggio (non per il marketing)
    key: Optional[str] = None                # modello di partenza (solo per il registro)
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=8000)
    button: Optional[Button] = None


class MarketingDraft(Draft):
    kind: Kind = 'marketing'
    recipients: List[EmailStr]


# ------------------------------------------------------------------ contesto: a chi e con quali dati
async def _context(kind: str, item_id: Optional[str], settings: dict) -> dict:
    if kind == 'booking':
        b = await db.bookings.find_one({'id': item_id}, {'_id': 0}) if item_id else None
        if not b:
            raise HTTPException(404, 'Prenotazione non trovata')
        email = (b.get('guest_email') or '').strip()
        return {'to': '' if is_placeholder_email(email) else email, 'name': b.get('guest_name') or '',
                'vars': messaging.booking_vars(b, settings), 'booking': b, 'message': None}
    if kind == 'message':
        m = await db.contact_messages.find_one({'id': item_id}, {'_id': 0}) if item_id else None
        if not m:
            raise HTTPException(404, 'Messaggio non trovato')
        return {'to': m.get('email') or '', 'name': m.get('name') or '',
                'vars': messaging.contact_vars(m, settings), 'booking': None, 'message': m}
    # marketing: i dati della persona si inseriscono al momento dell'invio, uno per uno
    return {'to': '', 'name': '', 'vars': messaging.common_vars(settings) | {'nome': '', 'nome_completo': ''},
            'booking': None, 'message': None}


async def _templates_for(kind: str) -> list:
    """Modelli del menu a tendina: solo quelli attivi e non eliminati.
    Marketing: gruppo «Offerte». Inbox: modelli a mano. Prenotazione: modelli a mano + messaggi della prenotazione."""
    docs = await db.message_templates.find({'channel': 'email', 'active': {'$ne': False}, 'deleted': {'$ne': True}},
                                           {'_id': 0}).sort('order', 1).to_list(500)
    out = []
    for t in docs:
        k = t['key']
        if T.is_manual(k):
            group = t.get('group') or T.MANUAL_GROUPS.get(k, 'Offerte')
            if kind == 'marketing' and group != 'Offerte':
                continue
        elif kind == 'booking' and k not in T.GESTORE_KEYS and k not in T.CONTACT_KEYS:
            group = 'Prenotazione'
        else:
            continue
        out.append({'key': k, 'title': t.get('title') or T.TITLES.get(k, k), 'group': group})
    order = {'Risposte': 0, 'Offerte': 1, 'Prenotazione': 2}
    return sorted(out, key=lambda x: order.get(x['group'], 9))


def _fill(text: str, variables: dict) -> str:
    """Inserisce i dati ({nome}, {data_arrivo}...). Senza nome, «Ciao {nome},» diventa «Ciao,»."""
    if not variables.get('nome'):
        text = re.sub(r'Ciao \{nome\}([,!])', r'Ciao\1', text or '')
    return messaging.render(text, variables)


async def _build(settings: dict, draft: Draft, variables: dict, unsubscribe_url: str = None) -> tuple:
    subject = ' '.join(_fill(draft.subject, variables).split())
    body = await short_links.shorten_text(_fill(draft.body, variables))
    buttons = []
    if draft.button:
        buttons.append((draft.button.label.strip(), await short_links.shorten(draft.button.url), True))
    html_body, text = messaging.compose_email(settings, subject, body, buttons, unsubscribe_url=unsubscribe_url)
    return subject, html_body, text


def _reason(record: dict) -> str:
    return BLOCK_REASONS.get(record.get('reason') or 'errore', 'invio non riuscito')


# ------------------------------------------------------------------ API
class StartRequest(BaseModel):
    kind: Kind
    id: Optional[str] = None
    key: Optional[str] = None


@router.post("/admin/email/compose/start")
async def start(p: StartRequest, admin=Depends(get_current_admin)):
    """Prepara la scheda: destinatario, modelli del menu, testo del modello scelto (con i dati già inseriti)."""
    settings = await get_settings()
    ctx = await _context(p.kind, p.id, settings)
    templates = await _templates_for(p.kind)
    subject, body, button = '', '', None
    if p.key:
        if p.key not in {t['key'] for t in templates}:
            raise HTTPException(404, 'Modello non disponibile qui')
        tpl = await db.message_templates.find_one({'key': p.key, 'channel': 'email'}, {'_id': 0})
        if tpl:
            subject, body = tpl.get('subject') or '', tpl['body']
            if p.kind != 'marketing':        # per una persona sola il testo si mostra già compilato
                subject, body = _fill(subject, ctx['vars']), _fill(body, ctx['vars'])
            for label, var, _ in messaging.template_buttons(tpl):
                if ctx['vars'].get(var):
                    button = {'label': label, 'url': ctx['vars'][var]}
                    break
    elif p.kind == 'message' and ctx['message']:
        subject = f"Re: {ctx['message'].get('subject') or 'La tua richiesta'}"
        body = f"Ciao {ctx['vars'].get('nome') or ''},\n\n\n\n{ctx['vars'].get('firma')}".replace('Ciao ,', 'Ciao,')
    else:
        body = f"Ciao {{nome}},\n\n\n\n{ctx['vars'].get('firma')}" if p.kind == 'marketing' else \
            f"Ciao {ctx['vars'].get('nome') or ''},\n\n\n\n{ctx['vars'].get('firma')}".replace('Ciao ,', 'Ciao,')
    return {'to': ctx['to'], 'name': ctx['name'], 'key': p.key, 'subject': subject, 'body': body, 'button': button,
            'templates': templates, 'variables': T.MANUAL_VARS,
            'links': {'link_prenota': f'{FRONTEND_URL}/book', 'link_sito': FRONTEND_URL}}


class PreviewDraft(Draft):
    preview_name: Optional[str] = Field(default=None, max_length=120)   # marketing: nome di esempio


async def _preview_parts(d: PreviewDraft) -> tuple:
    settings = await get_settings()
    ctx = await _context(d.kind, d.id, settings)
    variables = dict(ctx['vars'])
    if d.kind == 'marketing':
        full = (d.preview_name or '').strip()
        variables.update(nome=full.split(' ')[0] if full else '', nome_completo=full)
    unsub = f'{FRONTEND_URL}/disiscrizione' if d.kind == 'marketing' else None
    return await _build(settings, d, variables, unsub)


@router.post("/admin/email/compose/preview")
async def preview(d: PreviewDraft, admin=Depends(get_current_admin)):
    subject, html_body, _ = await _preview_parts(d)
    return {'subject': subject, 'html': html_body}


@router.post("/admin/email/compose/test")
async def send_test(d: PreviewDraft, request: Request, admin=Depends(get_current_admin)):
    """«Mandala a me per prova»: arriva al proprietario, identica (con [Prova] nell'oggetto)."""
    rate_limit(request, 'compose-test', 20, 3600)
    to = owner_email(await get_settings())
    if not to:
        raise HTTPException(400, "Manca l'email del proprietario: scrivila in Impostazioni, «Email generale»")
    subject, html_body, text = await _preview_parts(d)
    rec = await send_email_async(to, f'[Prova] {subject}', html_body, text=text,
                                 key=f"prova:{d.key or 'libero'}", details=True)
    return {'ok': rec['status'] == 'inviata', 'to': to,
            'reason': None if rec['status'] == 'inviata' else _reason(rec)}


@router.post("/admin/email/compose/send")
async def send(d: Draft, request: Request, admin=Depends(get_current_admin)):
    """Invia a una persona (ospite di una prenotazione o chi ha scritto dal sito)."""
    rate_limit(request, 'compose-send', 60, 3600)
    if d.kind == 'marketing':
        raise HTTPException(400, 'Per il marketing usa l\'invio agli iscritti')
    settings = await get_settings()
    ctx = await _context(d.kind, d.id, settings)
    if not ctx['to']:
        raise HTTPException(400, "Per questa persona non c'è un indirizzo email")
    subject, html_body, text = await _build(settings, d, ctx['vars'])
    b, m = ctx['booking'], ctx['message']
    rec = await send_email_async(
        ctx['to'], subject, html_body, text=text, key=f"manuale:{d.key or 'libero'}",
        booking_id=(b or {}).get('id'), message_id=(m or {}).get('id'),
        reply_to=messaging.guest_reply_to(settings) or None, details=True,
        ref_url=f"/admin/bookings?open={b['id']}" if b else (f"/admin/inbox?open={m['id']}" if m else None))
    if rec['status'] != 'inviata':
        raise HTTPException(502, f"Email non partita: {_reason(rec)}. La trovi comunque nel registro email.")
    if m:   # risposta dall'Inbox: resta nella conversazione
        now = datetime.now(timezone.utc).isoformat()
        reply = {'id': str(uuid.uuid4()), 'subject': subject, 'text': text,
                 'content': messaging.text_to_html(_fill(d.body, ctx['vars'])),
                 'created_at': now, 'sender': 'admin', 'email_id': rec['id']}
        await db.contact_messages.update_one({'id': m['id']}, {'$push': {'chat': reply},
                                                              '$set': {'status': 'replied', 'updated_at': now}})
        return {'ok': True, 'email_id': rec['id'],
                'message': await db.contact_messages.find_one({'id': m['id']}, {'_id': 0})}
    return {'ok': True, 'email_id': rec['id']}


@router.post("/admin/marketing/send")
async def send_marketing(d: MarketingDraft, request: Request, admin=Depends(get_current_admin)):
    """Email agli iscritti scelti. Per legge: solo a chi ha dato il consenso e mai a chi si è disiscritto.
    Ognuno riceve la sua copia, con il suo nome e il suo link per disiscriversi."""
    rate_limit(request, 'marketing-send', 10, 3600)
    requested = list(dict.fromkeys(str(e).lower().strip() for e in d.recipients))
    if not requested:
        raise HTTPException(400, 'Nessun destinatario selezionato nella lista di invio.')
    subs = {s['email'].lower(): s for s in await db.subscribers.find({}, {'_id': 0}).to_list(100000)}
    unsub = {u['email'].lower() for u in await db.unsubscribed.find({}, {'_id': 0, 'email': 1}).to_list(100000)}
    targets = [e for e in requested if e in subs and e not in unsub]
    skipped = [e for e in requested if e not in targets]
    if not targets:
        raise HTTPException(400, 'Nessuno dei destinatari selezionati risulta iscritto alla newsletter.')

    settings = await get_settings()
    base = await _context('marketing', None, settings)
    reply_to = messaging.guest_reply_to(settings) or None     # se l'iscritto risponde, arriva a te
    sent, failed, errors, first_html = 0, 0, [], None
    for addr in targets:
        full = (subs[addr].get('name') or '').strip()
        variables = base['vars'] | {'nome': full.split(' ')[0] if full else '', 'nome_completo': full}
        unsub_url = f'{FRONTEND_URL}/disiscrizione?token={newsletter_token(addr)}'
        subject, html_body, text = await _build(settings, d, variables, unsub_url)
        first_html = first_html or html_body
        rec = await send_email_async(addr, subject, html_body, text=text, key='marketing', details=True,
                                     reply_to=reply_to, headers={'List-Unsubscribe': f'<{unsub_url}>'})
        if rec['status'] == 'inviata':
            sent += 1
        else:
            failed += 1
            errors.append(f'{addr}: {_reason(rec)}')
    await db.marketing_logs.insert_one({
        'id': str(uuid.uuid4()), 'subject': d.subject, 'body': d.body,
        'button': d.button.model_dump() if d.button else None, 'key': d.key, 'html_content': first_html,
        'sent_count': sent, 'failed_count': failed, 'total': len(targets), 'recipients_list': targets,
        'skipped_not_subscribed': skipped, 'created_at': datetime.now(timezone.utc).isoformat(),
    })
    logging.info(f'Marketing: {sent} inviate, {failed} non partite su {len(targets)}')
    return {'sent': sent, 'failed': failed, 'total': len(targets), 'skipped': len(skipped), 'errors': errors[:5]}
