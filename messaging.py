"""Messaggi all'ospite e al proprietario: modelli modificabili, email e WhatsApp «al tocco».

Punto d'ingresso unico: `invia(chiave, prenotazione)` → manda l'email (se il modello email è attivo) e mette in
coda il WhatsApp (se c'è un modello WhatsApp attivo con la stessa chiave e l'ospite può essere contattato).
Un errore di email o WhatsApp non fa MAI fallire l'operazione che l'ha chiamato.
Logica descritta in docs/GUIDA_EMAIL_WHATSAPP.md; testi di partenza in message_templates.py.
"""
import base64
import html
import logging
import re
from datetime import date, datetime, timezone
from urllib.parse import quote
from zoneinfo import ZoneInfo

import message_templates as T
import money
import payment_plan
import reviews
import short_links
import whatsapp_queue
from calendar_event import build_ics, google_calendar_link
from db import db, get_settings, FRONTEND_URL
from email_helpers import _eur, is_placeholder_email, owner_email, send_email_async

ROME = ZoneInfo('Europe/Rome')
GIORNI = ['lunedì', 'martedì', 'mercoledì', 'giovedì', 'venerdì', 'sabato', 'domenica']
MESI = ['gennaio', 'febbraio', 'marzo', 'aprile', 'maggio', 'giugno', 'luglio', 'agosto',
        'settembre', 'ottobre', 'novembre', 'dicembre']
PLACEHOLDER_PHONE = '+39 000 000 0000'
DEFAULT_SIGNATURE = 'Light Blue Anguillara'

# ------------------------------------------------------------------ render
_VAR = re.compile(r'\{([a-z_]+)\}')


def render(template: str, variables: dict) -> str:
    """{variabile} → valore. Una riga in cui TUTTI i dati mancano sparisce intera
    (es. «Check-in: dalle {ora_checkin}» senza orario, «Wi-Fi: {wifi}» senza Wi-Fi), così lo stesso
    modello va bene in casi diversi e non restano mai frasi a metà."""
    out = []
    for line in (template or '').split('\n'):
        names = _VAR.findall(line)
        if names and all(not variables.get(n) for n in names):
            continue
        out.append(_VAR.sub(lambda m: str(variables.get(m.group(1)) or ''), line))
    text = re.sub(r'[ \t]{2,}', ' ', '\n'.join(out))
    return re.sub(r'\n{3,}', '\n\n', text).strip()


def unknown_vars(key: str, *texts: str) -> list:
    allowed = set(T.allowed_vars(key))
    return sorted({n for t in texts for n in _VAR.findall(t or '') if n not in allowed})


# ------------------------------------------------------------------ modelli nel database
async def ensure_indexes() -> None:
    await db.message_templates.create_index([('key', 1), ('channel', 1)], unique=True)
    await db.email_outbox.create_index('provider_id')
    await db.email_outbox.create_index([('booking_id', 1), ('key', 1), ('created_at', -1)])


async def seed() -> int:
    """Crea i modelli mancanti. Non sovrascrive mai quelli modificati dal proprietario:
    aggiorna solo il «testo originale» (quello di «Ripristina») e i modelli mai toccati."""
    created = 0
    await db.message_templates.delete_many({'key': {'$in': list(T.REMOVED_KEYS)}})
    for i, t in enumerate(T.SEED):
        subject = t.get('subject')
        doc = await db.message_templates.find_one({'key': t['key'], 'channel': t['channel']}, {'_id': 0})
        base = {'original_subject': subject, 'original_body': t['body'], 'order': i,
                'recipient': 'gestore' if t['key'] in T.GESTORE_KEYS else 'manuale' if t['key'] in T.MANUAL_KEYS else 'ospite'}
        if t['key'] in T.MANUAL_GROUPS:
            base['group'] = T.MANUAL_GROUPS[t['key']]
        if not doc:
            await db.message_templates.insert_one({
                'key': t['key'], 'channel': t['channel'], 'subject': subject, 'body': t['body'], 'active': True,
                'created_at': datetime.now(timezone.utc).isoformat(), **base})
            created += 1
            continue
        untouched = doc.get('body') == doc.get('original_body') and doc.get('subject') == doc.get('original_subject')
        update = dict(base)
        if untouched:
            update.update(subject=subject, body=t['body'])
        await db.message_templates.update_one({'key': t['key'], 'channel': t['channel']}, {'$set': update})
    return created


async def get_template(key: str, channel: str):
    """Modello attivo, o None se manca, è spento o è stato eliminato."""
    tpl = await db.message_templates.find_one({'key': key, 'channel': channel}, {'_id': 0})
    return tpl if tpl and tpl.get('active', True) and not tpl.get('deleted') else None


def template_buttons(tpl: dict) -> list:
    """Pulsante del modello: quello scelto dal proprietario (modelli a mano), altrimenti quello di partenza."""
    if tpl and tpl.get('button_label') and tpl.get('button_var'):
        return [(tpl['button_label'], tpl['button_var'], True)]
    if tpl and tpl.get('button_label') == '':      # tolto dal proprietario
        return []
    return T.BUTTONS.get((tpl or {}).get('key'), [])


# ------------------------------------------------------------------ dati per i testi
def fmt_date(iso: str) -> str:
    """'2026-12-12' → 'sabato 12 dicembre' (con l'anno se non è quello in corso)."""
    if not iso:
        return ''
    d = date.fromisoformat(str(iso)[:10])
    s = f'{GIORNI[d.weekday()]} {d.day} {MESI[d.month - 1]}'
    return s if d.year == datetime.now(ROME).year else f'{s} {d.year}'


def fmt_deadline(iso: str) -> str:
    """Scadenza in ora italiana: '13 dicembre alle 18:30'."""
    if not iso:
        return ''
    dt = datetime.fromisoformat(iso).astimezone(ROME)
    s = f'{dt.day} {MESI[dt.month - 1]}'
    if dt.year != datetime.now(ROME).year:
        s += f' {dt.year}'
    return f'{s} alle {dt:%H:%M}'


def _nights(b: dict) -> str:
    try:
        n = (date.fromisoformat(b['check_out']) - date.fromisoformat(b['check_in'])).days
    except (KeyError, ValueError, TypeError):
        return ''
    return '1 notte' if n == 1 else f'{n} notti'


def _guests(b: dict) -> str:
    a, c = int(b.get('adults') or 0), int(b.get('children') or 0)
    if not a and not c:
        return ''
    s = '1 adulto' if a == 1 else f'{a} adulti'
    if c:
        s += ', 1 bambino' if c == 1 else f', {c} bambini'
    return s


def _policy(b: dict) -> str:
    if b.get('is_refundable', True) is False:
        return 'Tariffa non rimborsabile: in caso di cancellazione non è previsto alcun rimborso.'
    n = payment_plan.booking_cancel_days(b)
    giorni = '1 giorno' if n == 1 else f'{n} giorni'
    text = (f'Tariffa rimborsabile: rimborso completo se disdici almeno {giorni} prima del check-in, '
            f'nessun rimborso nei {giorni} precedenti.' if n != 1 else
            'Tariffa rimborsabile: rimborso completo se disdici almeno 1 giorno prima del check-in, '
            'nessun rimborso il giorno prima.')
    try:
        limit = date.fromisoformat(b['check_in']).toordinal() - n
        d = date.fromordinal(limit)
        if d >= date.today():
            text += f' Disdetta gratuita entro il {d.day} {MESI[d.month - 1]}.'
    except (KeyError, ValueError, TypeError):
        pass
    return text


def paid_amount(b: dict) -> float:
    """Quanto ha pagato l'ospite (acconto, acconto + saldo, o tutto)."""
    if b.get('payment_status') in ('deposit_paid', 'fully_paid'):
        return money.received(b)
    return 0.0


def _balance_date(b: dict, settings: dict) -> str:
    """Scadenza del saldo (AAAA-MM-GG): quella fissata con l'acconto online; per un acconto segnato a mano,
    i giorni impostati in «Prezzi e offerte»."""
    if b.get('balance_due_date'):
        return b['balance_due_date']
    if b.get('payment_status') == 'deposit_paid' and b.get('check_in'):
        try:
            return payment_plan.due_date(b['check_in'], payment_plan.due_days(settings))
        except (ValueError, TypeError):
            return ''
    return ''


def payment_vars(b: dict, settings: dict) -> dict:
    """Come paga l'ospite: acconto, saldo, scadenza, link del saldo, frasi pronte per i messaggi."""
    choice, ps = b.get('payment_choice'), b.get('payment_status')
    due = payment_plan.balance_due(b)
    deposit = choice == 'deposit' and ps in ('unpaid', 'deposit_paid')
    when = fmt_date(_balance_date(b, settings)) if due > 0 and (deposit or ps == 'deposit_paid') else ''
    online = bool(b.get('balance_token')) and due > 0
    if choice == 'property' and ps == 'unpaid':
        mode = 'in struttura, al tuo arrivo'
    elif online:
        mode = 'online con la carta'
    else:
        mode = settings.get('balance_payment_method') or ''
    if choice == 'deposit' and ps == 'unpaid':
        scelta = f"acconto di {_eur(payment_plan.amount_now(b))} online, saldo di {_eur(due)} entro {when}"
        dopo = "ti mandiamo un link per pagare l'acconto in modo sicuro"
    elif choice == 'property':
        scelta, dopo = "tutto in struttura, all'arrivo", "la prenotazione è subito confermata e paghi tutto all'arrivo, in struttura"
    else:
        # «tutto online» si scrive solo se l'ospite poteva scegliere altro (con le opzioni spente i testi restano come prima)
        other = settings.get('deposit_enabled') or settings.get('pay_at_property_enabled')
        scelta, dopo = ('tutto online' if other else ''), 'ti mandiamo un link per pagare in modo sicuro'
    return {
        'da_saldare': _eur(due) if due > 0 else '',
        'acconto': _eur(payment_plan.amount_now(b)) if deposit else '',
        'scadenza_saldo': when,
        'modalita_saldo': mode if due > 0 else '',
        'nota_saldo': ('Qualche giorno prima della scadenza ti mandiamo il link per pagare il saldo con la carta.'
                       if online and ps == 'deposit_paid' else ''),
        'link_saldo': payment_plan.balance_link(b) if online and ps == 'deposit_paid' else '',
        'scelta_pagamento': scelta,
        'dopo_accettazione': dopo,
    }


def refund_note(paid: float, refund) -> str:
    """Frase sul rimborso per la cancellazione ('' = nessuna frase)."""
    if refund is None or paid <= 0:
        return ''
    if refund > 0:
        return (f'Ti abbiamo rimborsato {_eur(refund)} sul metodo di pagamento che hai usato: di solito compare '
                f"sull'estratto conto entro 5-10 giorni lavorativi.")
    return 'In base alle condizioni della tariffa scelta non è previsto alcun rimborso.'


def _clean_phone(settings: dict) -> str:
    p = (settings.get('villa_phone') or '').strip()
    return '' if p == PLACEHOLDER_PHONE else p


def _maps_link(address: str) -> str:
    return f'https://www.google.com/maps/search/?api=1&query={quote(address)}' if address else ''


def common_vars(settings: dict) -> dict:
    address = settings.get('villa_address') or ''
    return {
        'indirizzo': address, 'link_mappa': _maps_link(address), 'telefono': _clean_phone(settings),
        'link_sito': FRONTEND_URL, 'link_prenota': f'{FRONTEND_URL}/book', 'firma': settings.get('message_signature') or DEFAULT_SIGNATURE,
        'tassa_soggiorno': settings.get('tourist_tax_note') or '',
        'ora_checkin': settings.get('checkin_time') or '', 'ora_checkout': settings.get('checkout_time') or '',
        'come_arrivare': settings.get('arrival_directions') or '', 'parcheggio': settings.get('parking_info') or '',
        'istruzioni_ingresso': settings.get('entry_instructions') or '', 'wifi': settings.get('wifi_info') or '',
        'istruzioni_checkout': settings.get('checkout_instructions') or '',
        'ore_risposta': str(settings.get('request_hold_hours', 24)),
    }


def booking_vars(b: dict, settings: dict, extra: dict = None) -> dict:
    """Tutti i dati di una prenotazione, con gli stessi nomi in ogni modello e in ogni invio automatico."""
    total = float(b.get('total_price') or 0)
    paid = paid_amount(b)
    full_name = (b.get('guest_name') or '').strip()
    v = common_vars(settings) | {
        'nome': full_name.split(' ')[0] if full_name else '',
        'nome_completo': full_name,
        'data_arrivo': fmt_date(b.get('check_in')), 'data_partenza': fmt_date(b.get('check_out')),
        'notti': _nights(b), 'ospiti': _guests(b),
        'totale': _eur(total) if total else '', 'pagato': _eur(paid) if paid else '',
        **payment_vars(b, settings),
        'politica_cancellazione': _policy(b),
        'scadenza_pagamento': fmt_deadline(b.get('payment_due_at')),
        'link_pagamento': b.get('payment_url') or '',
        'motivo': (b.get('rejection_reason') or '').strip(),
        'link_pannello': f"{FRONTEND_URL}/admin/bookings?open={quote(str(b.get('id', '')))}",
        # pagina del sito per lasciare la recensione (link personale, vale solo per questa prenotazione)
        'link_recensione': reviews.link_for(b.get('id')),
    }
    return v | (extra or {})


def contact_vars(msg: dict, settings: dict) -> dict:
    full_name = (msg.get('name') or '').strip()
    return common_vars(settings) | {
        'nome': full_name.split(' ')[0] if full_name else '', 'nome_completo': full_name,
        'messaggio': (msg.get('message') or '').strip(),
        'link_pannello': f"{FRONTEND_URL}/admin/inbox?open={quote(str(msg.get('id', '')))}",
    }


SAMPLE_BOOKING = {
    'id': 'esempio', 'guest_name': 'Giulia Russo', 'guest_email': 'giulia@example.com', 'guest_phone': '3331234567',
    'check_in': '2026-12-12', 'check_out': '2026-12-15', 'adults': 2, 'children': 1, 'total_price': 360,
    'deposit_amount': 108, 'payment_status': 'deposit_paid', 'payment_choice': 'deposit', 'is_refundable': True,
    'balance_due_date': '2026-12-02', 'balance_token': 'esempio',
    'payment_url': 'https://checkout.stripe.com/c/pay/cs_test_esempio_di_link_di_pagamento_molto_lungo',
    'payment_due_at': '2026-12-01T17:30:00+00:00', 'rejection_reason': 'la casa non è disponibile in quelle date',
}


def sample_vars(key: str, settings: dict) -> dict:
    """Dati d'esempio per anteprime e prove (mai dati veri di ospiti)."""
    if key in T.CONTACT_KEYS:
        return contact_vars({'id': 'esempio', 'name': 'Elena Conti',
                             'message': 'Buongiorno, la casa è libera il primo weekend di dicembre?'}, settings)
    sample = {**SAMPLE_BOOKING, 'free_cancellation_days': payment_plan.cancel_days(settings)}
    return booking_vars(sample, settings, {'nota_rimborso': refund_note(360, 200), 'importo_pagato': _eur(252)})


# ------------------------------------------------------------------ email
_URL_HTML = re.compile(r'https?://[^\s<]+')
# Carta intestata unica per TUTTE le email (automatiche, scritte a mano, marketing, avvisi al proprietario):
# stessi colori del sito e del pannello (blu acqua del lago). Logo e recapiti vengono dalle Impostazioni.
INK, MUTED, BG, BORDER = '#2A333C', '#66727E', '#EEF4F7', '#E2E8EC'
ACQUA, ACQUA_DARK = '#2FA4C7', '#2490B0'
FONT = "Manrope,'Segoe UI',Arial,Helvetica,sans-serif"


def _linkify(escaped_line: str) -> str:
    def repl(m):
        url, tail = m.group(0), ''
        while url and url[-1] in '.,;:!?)]}':
            tail, url = url[-1] + tail, url[:-1]
        return f'<a href="{url}" style="color:{ACQUA_DARK};text-decoration:underline">{url}</a>{tail}'
    return _URL_HTML.sub(repl, escaped_line)


def _footer_lines(settings: dict) -> list:
    email = settings.get('villa_email') or ''
    lines = [settings.get('message_signature') or DEFAULT_SIGNATURE, settings.get('villa_address') or '',
             ' · '.join(f'{k} {settings[f]}' for k, f in (('CIN', 'villa_cir'), ('CIR', 'villa_cir_regional')) if settings.get(f)),
             _clean_phone(settings),
             '' if is_placeholder_email(email) else email]
    return [x for x in lines if x]


def text_to_html(body: str) -> str:
    """Testo normale → paragrafi HTML (a capo, righe vuote, link cliccabili). Nessun HTML scritto a mano."""
    paragraphs = [p for p in re.sub(r'\n{3,}', '\n\n', (body or '').strip()).split('\n\n') if p.strip()]
    return ''.join(
        f'<p style="margin:0 0 16px 0;line-height:1.6">'
        f"{'<br>'.join(_linkify(html.escape(x)) for x in p.split(chr(10)))}</p>" for p in paragraphs)


def _buttons_html(buttons) -> str:
    out = ''
    for label, url, primary in buttons:
        style = (f'background:{ACQUA};color:#ffffff;border:1px solid {ACQUA}' if primary else
                 f'background:#ffffff;color:{ACQUA_DARK};border:1px solid {ACQUA}')
        out += (f'<a href="{html.escape(url)}" style="display:inline-block;margin:4px 6px;padding:12px 24px;'
                f'border-radius:999px;text-decoration:none;font-weight:700;font-size:14px;{style}">{html.escape(label)}</a>')
    return out


def _header_html(settings: dict) -> str:
    villa = html.escape(str(settings.get('villa_name') or 'Light Blue'))
    from email_helpers import _logo_url
    return (f'<tr><td align="center" bgcolor="{ACQUA}" style="background:{ACQUA};'
            f'background-image:linear-gradient(135deg,{ACQUA},#43BCC4);border-radius:18px 18px 0 0;padding:24px 16px 20px">'
            f'<img src="{_logo_url(settings)}" alt="{villa}" width="64" height="64" '
            f'style="display:inline-block;border:3px solid #ffffff;border-radius:50%;background:#ffffff" />'
            f'<div style="font-family:{FONT};font-size:12px;letter-spacing:2px;text-transform:uppercase;color:#ffffff;'
            f'margin-top:10px">{villa}</div></td></tr>')


def wrap_email(settings: dict, subject: str, inner_html: str, *, unsubscribe_url: str = None, preheader: str = '') -> str:
    """La carta intestata: fascia blu acqua con il logo, testo in una scheda bianca, recapiti in fondo.
    `inner_html` è il contenuto già pronto (paragrafi, pulsanti). Con `unsubscribe_url` aggiunge «Disiscriviti»."""
    footer = '<br>'.join(html.escape(x) for x in _footer_lines(settings))
    if unsubscribe_url:
        villa = html.escape(str(settings.get('villa_name') or 'Light Blue'))
        footer += (f'<br><br>Ricevi questa email perché ti sei iscritto alle comunicazioni di {villa}.<br>'
                   f'<a href="{html.escape(unsubscribe_url)}" style="color:{MUTED};text-decoration:underline">'
                   f'Disiscriviti</a> in qualsiasi momento.')
    pre = html.escape(' '.join((preheader or '').split())[:110])
    return (
        f'<!DOCTYPE html><html lang="it"><head><meta charset="utf-8">'
        f'<meta name="viewport" content="width=device-width"><meta name="color-scheme" content="light">'
        f'<title>{html.escape(subject)}</title></head>'
        f'<body style="margin:0;padding:0;background:{BG}">'
        f'<div style="display:none;max-height:0;overflow:hidden;opacity:0">{pre}</div>'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" bgcolor="{BG}" style="background:{BG}"><tr>'
        f'<td align="center" style="padding:24px 12px">'
        f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:560px">'
        f'{_header_html(settings)}'
        f'<tr><td bgcolor="#ffffff" style="background:#ffffff;border:1px solid {BORDER};border-top:0;'
        f'border-radius:0 0 18px 18px;padding:28px 26px;font-family:{FONT};font-size:15px;color:{INK}">{inner_html}</td></tr>'
        f'<tr><td style="padding:20px 8px;font-family:{FONT};font-size:12px;line-height:1.6;color:{MUTED};'
        f'text-align:center">{footer}</td></tr>'
        f'</table></td></tr></table></body></html>')


def compose_email(settings: dict, subject: str, body: str, buttons=(), *, unsubscribe_url: str = None) -> tuple:
    """(html, testo) di un'email scritta in testo normale, nella carta intestata del sito."""
    button_urls = {u for _, u, _ in buttons}
    lines = [ln for ln in body.split('\n') if ln.strip() not in button_urls]   # il link diventa il pulsante
    body = re.sub(r'\n{3,}', '\n\n', '\n'.join(lines)).strip()
    paragraphs = [p for p in body.split('\n\n') if p.strip()]
    pre = next((p for p in paragraphs if not p.lower().startswith('ciao')), paragraphs[0] if paragraphs else '')
    btns = _buttons_html(buttons)
    # pulsanti centrati sotto il testo (in tutte le email)
    inner = text_to_html(body) + (f'<div style="margin-top:12px;text-align:center">{btns}</div>' if btns else '')
    html_body = wrap_email(settings, subject, inner, unsubscribe_url=unsubscribe_url, preheader=pre)
    text = body
    if buttons:
        text += '\n\n' + '\n'.join(f'{label}: {url}' for label, url, _ in buttons)
    text += '\n\n--\n' + '\n'.join(_footer_lines(settings))
    if unsubscribe_url:
        text += f'\n\nPer non ricevere più queste email: {unsubscribe_url}'
    return html_body, text


async def owner_alert_html(subject: str, inner_html: str) -> str:
    """Avvisi al proprietario (backup, pagamenti da controllare): stessa carta intestata."""
    return wrap_email(await get_settings(), subject, inner_html)


def guest_reply_to(settings: dict) -> str:
    for candidate in (settings.get('email_reply_to'), owner_email(settings)):
        if candidate and not is_placeholder_email(candidate):
            return candidate.strip()
    return ''


async def build_template_email(key: str, variables: dict, settings: dict, booking: dict = None,
                               subject: str = None, body: str = None, button_spec: list = None):
    """Prepara (oggetto, html, testo, allegati) di un modello email; None se il modello è spento."""
    tpl = None
    if body is None:
        tpl = await get_template(key, 'email')
        if not tpl:
            return None
        subject, body = tpl.get('subject') or '', tpl['body']
    if button_spec is None:
        button_spec = template_buttons(tpl or await db.message_templates.find_one({'key': key, 'channel': 'email'}, {'_id': 0})
                                       or {'key': key})
    subject = ' '.join(render(subject or '', variables).split())
    text = await short_links.shorten_text(render(body, variables))
    buttons = []
    for label, var, primary in button_spec:
        if variables.get(var):
            buttons.append((label, await short_links.shorten(variables[var]), primary))
    attachments = []
    method = T.CALENDAR_KEYS.get(key)
    if method and booking and booking.get('check_in') and booking.get('check_out'):
        ics = build_ics(booking, settings, method)
        attachments.append({'filename': 'prenotazione.ics', 'content': base64.b64encode(ics).decode(),
                            'content_type': 'text/calendar'})
        if method == 'publish':
            buttons.append(('Aggiungi a Google Calendar',
                            await short_links.shorten(google_calendar_link(booking, settings)), False))
    html_body, plain = compose_email(settings, subject, text, buttons)
    return subject, html_body, plain, attachments


async def send_template_email(key: str, to: str, variables: dict, *, settings: dict = None, booking: dict = None,
                              message_id: str = None, reply_to: str = None):
    """Manda l'email del modello. None se il modello è spento o l'indirizzo non è valido; altrimenti True/False."""
    if is_placeholder_email(to):
        return None
    settings = settings or await get_settings()
    built = await build_template_email(key, variables, settings, booking)
    if not built:
        logging.info(f'Modello email {key} spento o mancante: nessun invio')
        return None
    subject, html_body, plain, attachments = built
    if reply_to is None:
        reply_to = guest_reply_to(settings) if key not in T.GESTORE_KEYS else ''
    return await send_email_async(
        to.strip(), subject, html_body, attachments=attachments or None, text=plain, key=key,
        booking_id=(booking or {}).get('id'), message_id=message_id, reply_to=reply_to or None,
        ref_url=f"/admin/bookings?open={booking['id']}" if booking else None)


# ------------------------------------------------------------------ WhatsApp
def whatsapp_allowed(b: dict) -> bool:
    """WhatsApp in coda solo se l'ospite ha accettato di essere contattato (o l'hai inserito tu a mano)."""
    return bool(b.get('contact_whatsapp')) or b.get('source') == 'manual'


async def queue_whatsapp(key: str, b: dict, variables: dict, *, for_date: str = None):
    tpl = await get_template(key, 'whatsapp')
    if not tpl or not b.get('guest_phone'):
        return None
    text = await short_links.shorten_text(render(tpl['body'], variables))
    return await whatsapp_queue.enqueue(key, b['guest_phone'], text, name=b.get('guest_name'),
                                        booking_id=b.get('id'), for_date=for_date or b.get('check_in'))


# ------------------------------------------------------------------ punto d'ingresso unico
async def invia(key: str, booking: dict, extra: dict = None, *, settings: dict = None, whatsapp: bool = True,
                for_date: str = None) -> dict:
    """Manda la comunicazione `key` all'ospite: email + WhatsApp in coda. Mai bloccante."""
    result = {'email': None, 'whatsapp_id': None}
    try:
        settings = settings or await get_settings()
        variables = booking_vars(booking, settings, extra)
    except Exception:
        logging.exception(f'Messaggio {key}: dati non preparati')
        return result
    try:
        result['email'] = await send_template_email(key, booking.get('guest_email'), variables,
                                                    settings=settings, booking=booking)
    except Exception:
        logging.exception(f'Email {key} non registrata')
    if whatsapp and whatsapp_allowed(booking):
        try:
            result['whatsapp_id'] = await queue_whatsapp(key, booking, variables, for_date=for_date)
        except Exception:
            logging.exception(f'WhatsApp {key} non messo in coda')
    return result


async def notify_owner(key: str, variables: dict, *, booking: dict = None, settings: dict = None,
                       reply_to: str = None):
    """Email al proprietario (se il modello è attivo e l'indirizzo è configurato). Mai bloccante."""
    try:
        settings = settings or await get_settings()
        to = owner_email(settings)
        if not to:
            return None
        return await send_template_email(key, to, variables, settings=settings, booking=booking,
                                         reply_to=reply_to or '')
    except Exception:
        logging.exception(f'Email al proprietario {key} non registrata')
        return None


async def booking_dates_changed(booking_id: str) -> None:
    """Date spostate: i promemoria ripartiranno per le date nuove e l'evento del calendario si aggiorna."""
    await db.bookings.update_one({'id': booking_id}, {'$unset': {'reminders': ''}, '$inc': {'ics_sequence': 1}})
    await whatsapp_queue.cancel_for_booking(booking_id, keys=REMINDER_KEYS + ['prenotazione_confermata'])


REMINDER_KEYS = ['saldo_richiesto', 'promemoria_saldo', 'istruzioni_arrivo', 'promemoria_checkout', 'grazie_recensione']
