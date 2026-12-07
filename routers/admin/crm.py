"""CRM: iscritti e storico del marketing (l'invio è in compose.py, con la carta intestata unica)."""
from fastapi import APIRouter, Depends
from auth import get_current_admin
from db import db

router = APIRouter()


@router.get("/admin/subscribers")
async def list_subscribers(admin=Depends(get_current_admin)):
    """Recupera la lista completa dei sottoscrittori ordinata per data."""
    return await db.subscribers.find({}, {'_id': 0}).sort('created_at', -1).to_list(10000)


@router.delete("/admin/subscribers/{sub_id}")
async def delete_subscriber(sub_id: str, admin=Depends(get_current_admin)):
    """Elimina un sottoscrittore dal database."""
    await db.subscribers.delete_one({'id': sub_id})
    return {'ok': True}


@router.get("/admin/marketing/logs")
async def marketing_logs(admin=Depends(get_current_admin)):
    """Recupera lo storico delle campagne inviate."""
    return await db.marketing_logs.find({}, {'_id': 0}).sort('created_at', -1).to_list(500)


@router.delete("/admin/marketing/logs/{log_id}")
async def delete_marketing_log(log_id: str, admin=Depends(get_current_admin)):
    """Elimina un record dallo storico dei log."""
    await db.marketing_logs.delete_one({'id': log_id})
    return {'ok': True}
