"""Descrizioni iniziali delle foto già caricate (scritte guardandole). Valgono solo se la foto non ha mai avuto
una descrizione: quelle scritte o svuotate dal pannello non si toccano."""
from db import db

ALT = {
    '4ab2d408-91f8-4244-be59-482f5e61c9f7': 'Camera matrimoniale con tessili azzurri e parete decorata nei toni del lago',
    '9e915dd9-aef5-4166-aaab-0235d89c6655': 'Salotto con tavolo da pranzo, divano azzurro e angolo cottura',
    '12c834bf-b457-4dba-9386-b56e76773873': 'Cucina attrezzata con tavolo, televisore e aria condizionata',
    'a9cf8b0e-f935-4064-9b8e-3469f878b676': 'Biglietto da visita di Light Blue Holiday Accommodation',
    'b32678b6-f5f4-4b08-ac3b-d35909e1c078': 'Cesto di benvenuto con asciugamani e prodotti da bagno',
    'c100c5e6-898d-4e73-b5df-6fd0ecc8503d': 'Dettaglio del cesto di benvenuto con la scritta Welcome to Light Blue',
    'fba1addc-9fcf-4aad-ba50-3d829d4fe794': 'Due aperitivi sul davanzale con il Lago di Bracciano sullo sfondo',
    'fb8a7896-2168-4a26-af55-d3356e6f7b67': 'Persone sul pontile al tramonto sul Lago di Bracciano',
    'd796950d-d5e6-440f-a296-22e93f13d762': 'Monumento sul lungolago al tramonto, Lago di Bracciano',
    'f2b04601-d146-4e8b-963b-f198737afed6': 'Piatto di polpo in riva al lago con il borgo di Anguillara Sabazia sullo sfondo',
    'ccbb6f39-97be-4e9f-9595-56fbefd1b782': 'Vista sul Lago di Bracciano e sul pontile dalla finestra',
}


async def seed_alt():
    for image_id, alt in ALT.items():
        await db.gallery.update_one({'id': image_id, 'alt': {'$exists': False}}, {'$set': {'alt': alt}})
