"""Operations: analytics, settings, iCal sync, and Image management."""
import asyncio
import os
import logging
from datetime import datetime, timezone, timedelta
from typing import List, Optional

import cloudinary
import cloudinary.uploader
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Form

from auth import get_current_admin
from db import db, get_settings
from ical_service import ical_sync_run
import money
from models import SettingsUpdate, GalleryImage, GalleryImageUpdate

router = APIRouter()
MAX_UPLOAD_BYTES = 15 * 1024 * 1024

# Configurazione Cloudinary
cloudinary.config(
    cloud_name=os.getenv("CLOUDINARY_CLOUD_NAME"),
    api_key=os.getenv("CLOUDINARY_API_KEY"),
    api_secret=os.getenv("CLOUDINARY_API_SECRET"),
    secure=True
)

def _month_keys(today, count=12, back=0):
    """Gli ultimi `count` mesi di calendario (dal più vecchio al mese corrente), spostati indietro di `back` anni."""
    y, m = today.year - back, today.month
    keys = []
    for _ in range(count):
        keys.append((y, m))
        m -= 1
        if m == 0:
            y, m = y - 1, 12
    return list(reversed(keys))


def _nights(b) -> int:
    try:
        d_in = datetime.strptime(str(b['check_in'])[:10], '%Y-%m-%d').date()
        d_out = datetime.strptime(str(b['check_out'])[:10], '%Y-%m-%d').date()
    except (KeyError, TypeError, ValueError):
        return 0
    return max(0, (d_out - d_in).days)


def _month_of(b):
    try:
        d_in = datetime.strptime(str(b['check_in'])[:10], '%Y-%m-%d').date()
    except (KeyError, TypeError, ValueError):
        return None
    return (d_in.year, d_in.month)


@router.get("/admin/analytics")
async def analytics(admin=Depends(get_current_admin)):
    """Statistiche degli ultimi 12 mesi (per mese di arrivo) e confronto con gli stessi mesi dell'anno prima.
    Guadagni: quanto è stato incassato davvero meno i rimborsi (anche acconti e cancellazioni non rimborsate),
    più quanto il proprietario ha scritto di aver ricevuto da Airbnb e Booking.
    Notti: confermate e saldate + Airbnb/Booking."""
    bookings = await db.bookings.find({}, {'_id': 0}).to_list(10000)
    today = datetime.now(timezone.utc).date()

    paid = [b for b in bookings if b.get('status') == 'confirmed' and b.get('payment_status') == 'fully_paid']
    external = [b for b in bookings if b.get('status') == 'external' and not b.get('not_a_stay')]

    def window(back):
        keys = _month_keys(today, back=back)
        rows = {k: {'year': k[0], 'month': k[1], 'label': f'{k[1]:02d}/{k[0]}', 'nights': 0, 'revenue': 0.0,
                    'site': 0.0, 'airbnb': 0.0, 'booking': 0.0}
                for k in keys}
        for b in bookings:
            k = _month_of(b)
            if k in rows:
                for who, amount in (('site', money.net(b)), (b.get('source'), money.platform_payout(b))):
                    if amount:
                        rows[k][who] = round(rows[k][who] + amount, 2)
                        rows[k]['revenue'] = round(rows[k]['revenue'] + amount, 2)
        for b in paid + external:
            k = _month_of(b)
            if k in rows:
                rows[k]['nights'] += _nights(b)
        return [rows[k] for k in keys]

    months, previous = window(0), window(1)
    confirmed = [b for b in bookings if b.get('status') == 'confirmed']

    # soggiorni Airbnb/Booking finiti a cui manca l'importo: senza, il totale è più basso del vero
    def missing(rows):
        keys = {(r['year'], r['month']) for r in rows}
        return sorted((b for b in bookings if money.is_platform_stay(b) and b.get('platform_payout') is None
                       and b['check_out'] <= today.isoformat() and _month_of(b) in keys),
                      key=lambda b: b['check_in'], reverse=True)

    def total(rows, key):
        return round(sum(m[key] for m in rows), 2)

    to_fill = missing(months)
    # il confronto con l'anno prima vale solo se i due periodi contano le stesse cose
    platforms_now = total(months, 'airbnb') + total(months, 'booking')
    platforms_prev = total(previous, 'airbnb') + total(previous, 'booking')
    comparable = not to_fill and not missing(previous) and bool(platforms_now) == bool(platforms_prev)
    return {
        'monthly': months,
        'missing_payouts': [{'id': b['id'], 'source': b.get('source'), 'check_in': b['check_in'],
                             'check_out': b['check_out']} for b in to_fill],
        'totals': {
            'revenue': round(sum(m['revenue'] for m in months), 2),
            'revenue_by_source': {k: total(months, k) for k in ('site', 'airbnb', 'booking')},
            'revenue_comparable': comparable,
            'revenue_prev': round(sum(m['revenue'] for m in previous), 2),
            'nights': sum(m['nights'] for m in months),
            'nights_prev': sum(m['nights'] for m in previous),
            'confirmed_bookings': len(confirmed),
            'pending_bookings': sum(1 for b in bookings if b.get('status') == 'pending'),
            'external_bookings': len(external),
            # Richieste in attesa di risposta del proprietario
            'open_requests': sum(1 for b in bookings if b.get('status') == 'request'),
            'awaiting_payment': sum(1 for b in bookings if b.get('status') == 'awaiting_payment'),
            'new_messages': await db.contact_messages.count_documents({'status': 'new'}),
            'reviews_pending': await db.reviews.count_documents({'status': 'da_approvare'}),
        },
    }

# --- Gestione Settings ---
@router.get("/admin/settings")
async def get_admin_settings(admin=Depends(get_current_admin)):
    return await get_settings()

@router.put("/admin/settings")
async def update_admin_settings(
    updates: SettingsUpdate,
    admin=Depends(get_current_admin)
):
    patch = updates.model_dump(exclude_unset=True)

    if not patch:
        raise HTTPException(400, 'No fields to update')

    current = await get_settings()
    if 'reminders' in patch:   # si aggiornano solo i promemoria inviati, gli altri restano come sono
        patch['reminders'] = {**(current.get('reminders') or {}), **patch['reminders']}
    changed = [src for src in ('airbnb', 'booking')
               if f'ical_{src}_url' in patch and patch[f'ical_{src}_url'] != current.get(f'ical_{src}_url')]
    if changed:
        patch['ical_initialized'] = [x for x in (current.get('ical_initialized') or []) if x not in changed]
        fail = dict(current.get('ical_fail') or {})
        for src in changed:
            fail.pop(src, None)
        patch['ical_fail'] = fail

    await db.settings.update_one(
        {'id': 'global'},
        {'$set': patch},
        upsert=True
    )

    return await get_settings()

# --- Sincronizzazione iCal ---
@router.post("/admin/ical/sync")
async def ical_sync(admin=Depends(get_current_admin)):
    return await ical_sync_run()

# --- Gestione Galleria Immagini ---
@router.get("/admin/gallery", response_model=List[GalleryImage])
async def list_gallery_images(admin=Depends(get_current_admin)):
    return await db.gallery.find(
        {},
        {'_id': 0}
    ).sort("order", 1).to_list(1000)

@router.post("/admin/gallery/upload", response_model=GalleryImage)
async def upload_gallery_image(
    file: UploadFile = File(...),
    category: str = Form("gallery"),
    caption: Optional[str] = Form(""),
    admin=Depends(get_current_admin)
):
    if category not in ('gallery', 'home', 'rooms', 'general'):
        raise HTTPException(400, 'Categoria non valida')
    if (file.content_type or '') not in ('image/jpeg', 'image/png', 'image/webp', 'image/avif'):
        raise HTTPException(400, 'Sono ammesse solo immagini JPG, PNG, WEBP o AVIF')
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(413, 'Immagine troppo grande (massimo 15 MB)')
    try:
        upload_result = await asyncio.to_thread(
            cloudinary.uploader.upload,
            data,
            folder="light_blue_gallery",
            resource_type="image",
        )

        new_image = GalleryImage(
            url=upload_result['secure_url'],
            public_id=upload_result['public_id'],
            caption=caption,
            category=category,
            order=0
        )

        await db.gallery.insert_one(new_image.model_dump())

        return new_image

    except Exception:
        logging.exception('Upload Cloudinary fallito')
        raise HTTPException(status_code=502, detail='Caricamento immagine non riuscito')

@router.patch("/admin/gallery/{image_id}", response_model=GalleryImage)
async def update_image_info(
    image_id: str,
    updates: GalleryImageUpdate,
    admin=Depends(get_current_admin)
):
    patch = updates.model_dump(exclude_unset=True)

    result = await db.gallery.find_one_and_update(
        {"id": image_id},
        {"$set": patch},
        projection={'_id': 0},
        return_document=True
    )

    if not result:
        raise HTTPException(404, "Immagine non trovata")

    return result

@router.delete("/admin/gallery/{image_id}")
async def delete_gallery_image(
    image_id: str,
    admin=Depends(get_current_admin)
):
    image = await db.gallery.find_one({"id": image_id})

    if not image:
        raise HTTPException(404, "Immagine non trovata")

    try:
        await asyncio.to_thread(cloudinary.uploader.destroy, image['public_id'])

        await db.gallery.delete_one({"id": image_id})

        return {
            "status": "success",
            "message": "Eliminata correttamente"
        }

    except Exception:
        logging.exception('Eliminazione Cloudinary fallita')
        raise HTTPException(status_code=502, detail='Eliminazione immagine non riuscita')
