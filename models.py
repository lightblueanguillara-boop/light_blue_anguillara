from datetime import date, datetime, timezone
from typing import List, Optional, Literal
from pydantic import BaseModel, Field, EmailStr, field_validator, model_validator
import uuid

MAX_STAY_NIGHTS = 60          # soggiorno massimo prenotabile online
MAX_BOOKING_AHEAD_DAYS = 730  # prenotabile fino a 2 anni in anticipo

def _validate_iso_date(v: Optional[str]) -> Optional[str]:
    if v is None:
        return v
    try:
        datetime.strptime(v, '%Y-%m-%d')
        return v
    except (ValueError, TypeError):
        raise ValueError('Date must be in YYYY-MM-DD format')

def validate_stay(check_in: str, check_out: str, allow_past: bool = False) -> None:
    """Controlli comuni su un intervallo di soggiorno (date ISO già validate)."""
    ci = datetime.strptime(check_in, '%Y-%m-%d').date()
    co = datetime.strptime(check_out, '%Y-%m-%d').date()
    if co <= ci:
        raise ValueError('La data di partenza deve essere successiva a quella di arrivo')
    if (co - ci).days > MAX_STAY_NIGHTS:
        raise ValueError(f'Soggiorno massimo prenotabile online: {MAX_STAY_NIGHTS} notti')
    today = date.today()
    if not allow_past and ci < today:
        raise ValueError('La data di arrivo non può essere nel passato')
    if (ci - today).days > MAX_BOOKING_AHEAD_DAYS:
        raise ValueError('Data di arrivo troppo lontana nel tempo')


class AdminLogin(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)
    device_id: Optional[str] = Field(default=None, max_length=64)   # per riconoscere i nuovi dispositivi
    device_label: Optional[str] = Field(default=None, max_length=120)


class PushSubscribe(BaseModel):
    endpoint: str = Field(max_length=1000)
    keys: dict
    label: Optional[str] = Field(default=None, max_length=120)

    @field_validator('keys')
    @classmethod
    def _keys(cls, v):
        if not isinstance(v.get('p256dh'), str) or not isinstance(v.get('auth'), str) or len(v['p256dh']) > 200 or len(v['auth']) > 100:
            raise ValueError('Chiavi di iscrizione non valide')
        return {'p256dh': v['p256dh'], 'auth': v['auth']}


class PasswordChange(BaseModel):
    current_password: str = Field(max_length=200)
    new_password: str = Field(min_length=10, max_length=200)

class Booking(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    guest_name: str
    guest_email: EmailStr
    guest_phone: Optional[str] = None
    check_in: str  
    check_out: str
    adults: int = 2
    children: int = 0
    total_price: float
    deposit_amount: float
    # come paga l'ospite: tutto online, acconto online + saldo online più tardi, tutto in struttura all'arrivo
    payment_choice: Literal['deposit', 'full', 'property'] = 'full'
    is_refundable: bool = True
    status: Literal['pending', 'confirmed', 'cancelled', 'external', 'request', 'awaiting_payment', 'rejected', 'expired', 'blocked'] = 'pending'
    payment_status: Literal['unpaid', 'deposit_paid', 'fully_paid', 'refunded'] = 'unpaid'
    source: Literal['website', 'airbnb', 'booking', 'manual', 'block'] = 'website'
    notes: Optional[str] = None
    consent_newsletter: bool = False
    payment_intent_id: Optional[str] = None
    refund_amount: Optional[float] = None
    last_reminder_at: Optional[str] = None
    terms_accepted_at: Optional[str] = None
    # Prenotazione su richiesta
    contact_whatsapp: bool = False          # l'ospite accetta di essere contattato su WhatsApp
    request_expires_at: Optional[str] = None  # entro quando il proprietario deve rispondere
    payment_due_at: Optional[str] = None      # entro quando l'ospite deve pagare dopo l'ok
    payment_url: Optional[str] = None
    decided_at: Optional[str] = None
    rejection_reason: Optional[str] = None
    # Acconto: entro quando va pagato il saldo e link personale (non scade) per pagarlo
    balance_due_days: Optional[int] = None    # giorni prima dell'arrivo (fissati al momento della richiesta)
    free_cancellation_days: Optional[int] = None   # disdetta gratuita (tariffa rimborsabile) in vigore alla prenotazione
    balance_due_date: Optional[str] = None    # AAAA-MM-GG
    balance_token: Optional[str] = None
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

MAX_GUESTS = 4   # posti letto della casa, bambini compresi


class BookingCreate(BaseModel):
    guest_name: str = Field(min_length=2, max_length=120)
    guest_email: EmailStr
    guest_phone: Optional[str] = Field(default=None, max_length=40)
    check_in: str
    check_out: str
    adults: int = Field(default=2, ge=1, le=10)
    children: int = Field(default=0, ge=0, le=10)
    payment_choice: Literal['deposit', 'full', 'property'] = 'full'
    is_refundable: bool = True
    notes: Optional[str] = Field(default=None, max_length=2000)
    consent_newsletter: bool = False
    accept_terms: bool = False
    origin_url: str = Field(default='', max_length=300)

    @field_validator('check_in', 'check_out')
    @classmethod
    def _date_format(cls, v):
        return _validate_iso_date(v)

    @model_validator(mode='after')
    def _check_stay(self):
        validate_stay(self.check_in, self.check_out)
        if self.adults + self.children > MAX_GUESTS:
            raise ValueError(f'La casa può ospitare al massimo {MAX_GUESTS} persone, bambini compresi')
        if not self.accept_terms:
            raise ValueError('È necessario accettare le Condizioni di prenotazione')
        return self

class BookingRequestCreate(BookingCreate):
    """Richiesta di prenotazione (modalità "su richiesta"): il telefono è obbligatorio."""
    guest_phone: str = Field(min_length=6, max_length=40)
    contact_whatsapp: bool = False


class RejectRequest(BaseModel):
    reason: Optional[str] = Field(default=None, max_length=1000)


class BlockCreate(BaseModel):
    """Date chiuse dal proprietario. check_out = giorno successivo all'ultima notte bloccata."""
    check_in: str
    check_out: str
    note: Optional[str] = Field(default=None, max_length=300)

    @field_validator('check_in', 'check_out')
    @classmethod
    def _date_format(cls, v):
        return _validate_iso_date(v)

    @model_validator(mode='after')
    def _check(self):
        ci = datetime.strptime(self.check_in, '%Y-%m-%d').date()
        co = datetime.strptime(self.check_out, '%Y-%m-%d').date()
        if co <= ci:
            raise ValueError('Seleziona almeno una notte')
        if (co - ci).days > 366:
            raise ValueError('Puoi bloccare al massimo un anno alla volta')
        if ci < date.today():
            raise ValueError('Non puoi bloccare date passate')
        return self


class PriceUpdate(BaseModel):
    """Prezzo personalizzato per le notti in [start, end). price=None ripristina la tariffa normale."""
    start: str
    end: str
    price: Optional[float] = Field(default=None, gt=0, le=100000)

    @field_validator('start', 'end')
    @classmethod
    def _date_format(cls, v):
        return _validate_iso_date(v)

    @model_validator(mode='after')
    def _check(self):
        s = datetime.strptime(self.start, '%Y-%m-%d').date()
        e = datetime.strptime(self.end, '%Y-%m-%d').date()
        if e <= s:
            raise ValueError('Seleziona almeno una notte')
        if (e - s).days > 366:
            raise ValueError('Puoi modificare al massimo un anno alla volta')
        return self


class BookingUpdate(BaseModel):
    status: Optional[Literal['pending', 'confirmed', 'cancelled', 'external', 'request', 'awaiting_payment', 'rejected', 'expired', 'blocked']] = None
    payment_status: Optional[Literal['unpaid', 'deposit_paid', 'fully_paid', 'refunded']] = None
    guest_name: Optional[str] = None
    guest_email: Optional[EmailStr] = None
    check_in: Optional[str] = None
    check_out: Optional[str] = None
    is_refundable: Optional[bool] = None
    guest_phone: Optional[str] = Field(default=None, max_length=40)
    adults: Optional[int] = Field(default=None, ge=1, le=10)
    children: Optional[int] = Field(default=None, ge=0, le=10)
    notes: Optional[str] = Field(default=None, max_length=2000)
    total_price: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)

    @field_validator('check_in', 'check_out')
    @classmethod
    def _date_format(cls, v):
        return _validate_iso_date(v)

class PlatformPayoutUpdate(BaseModel):
    """Soggiorno Airbnb/Booking: quanto ha ricevuto il proprietario, oppure «non era una prenotazione»."""
    amount: Optional[float] = Field(default=None, ge=0, le=100000, allow_inf_nan=False)
    not_a_stay: bool = False


class ContactMessage(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str
    email: EmailStr
    phone: Optional[str] = None
    subject: Optional[str] = None
    message: str
    consent_newsletter: bool = False
    status: Literal['new', 'read', 'replied'] = 'new'
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    replies: List[dict] = Field(default_factory=list)

class ContactCreate(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: Optional[str] = Field(default=None, max_length=40)
    subject: Optional[str] = Field(default=None, max_length=200)
    message: str = Field(min_length=2, max_length=5000)
    consent_newsletter: bool = False
    website: Optional[str] = Field(default=None, max_length=200)  # campo trappola anti-bot

# Usato da inbox.py per aggiornare lo stato di un messaggio (new/read/replied)
class MessageUpdate(BaseModel):
    status: Optional[Literal['new', 'read', 'replied']] = None

class Subscriber(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    email: EmailStr
    name: Optional[str] = None
    source: str = 'website'
    consent: bool = True
    consent_date: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

class SeasonalRate(BaseModel):
    """Periodo con prezzo diverso. Date «MM-GG» = ogni anno (anche a cavallo d'anno, es. 12-20 → 01-06),
    «AAAA-MM-GG» = solo quell'anno. Se due periodi si sovrappongono vince la priorità più alta."""
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    name: str = Field(min_length=1, max_length=80)
    start_date: str
    end_date: str
    price_per_night: float = Field(gt=0, le=100000)
    priority: int = Field(default=1, ge=1, le=10)

    @model_validator(mode='after')
    def _dates(self):
        def kind(v):
            try:
                if len(v) == 10:
                    datetime.strptime(v, '%Y-%m-%d')
                    return 'unica'
                if len(v) == 5:
                    datetime.strptime(f'2000-{v}', '%Y-%m-%d')      # 2000 è bisestile: il 29 febbraio va bene
                    return 'ricorrente'
            except ValueError:
                pass
            raise ValueError(f'Data non valida nel periodo «{self.name}»: {v}')
        if kind(self.start_date) != kind(self.end_date):
            raise ValueError(f'Nel periodo «{self.name}» le due date devono essere entrambe «ogni anno» o entrambe con l\'anno')
        if len(self.start_date) == 10 and self.end_date < self.start_date:
            raise ValueError(f'Nel periodo «{self.name}» la fine è prima dell\'inizio')
        return self

# Domande frequenti iniziali: solo fatti già scritti sul sito. Il proprietario le cambia dal pannello.
DEFAULT_FAQ = [
    {'q': 'Dove si trova Light Blue?',
     'a': 'Nel centro storico di Anguillara Sabazia, in provincia di Roma, sulla riva del Lago di Bracciano. Il lungolago e le spiagge si raggiungono a piedi in pochi passi.'},
    {'q': 'Quante persone può ospitare la casa?',
     'a': 'Fino a 4 ospiti: una camera matrimoniale e un divano letto da una piazza e mezza nel salotto con cucina. Il bagno è uno, con box doccia.'},
    {'q': 'Dalla casa si vede il lago?',
     'a': 'Sì, la camera matrimoniale ha la vista sul Lago di Bracciano.'},
    {'q': 'Quali servizi ci sono in casa?',
     'a': 'Wi-Fi, aria condizionata e cucina.'},
    {'q': 'Si può arrivare da Roma senza auto?',
     'a': 'Sì. Si prende il treno regionale della linea FL3 fino alla stazione di Anguillara e poi il bus per il centro. Conviene controllare gli orari su Trenitalia prima di partire.'},
    {'q': 'Come si prenota?',
     'a': 'Dalla pagina Prenota di questo sito: scegli le date, vedi subito il prezzo e invii la prenotazione direttamente a noi.'},
]


class FaqItem(BaseModel):
    q: str = Field(min_length=3, max_length=160)
    a: str = Field(min_length=2, max_length=900)

    @field_validator('q', 'a', mode='before')
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v


class VillaSettings(BaseModel):
    id: str = 'global'
    default_price_per_night: float = 120.0
    deposit_percent: float = 30.0
    non_refundable_discount_percent: float = 5.0
    # Modi di pagamento in più (in Prezzi e offerte): partono spenti, il proprietario li accende se vuole
    deposit_enabled: bool = False          # acconto online, saldo online entro balance_due_days prima dell'arrivo
    balance_due_days: int = 10             # consigliato = free_cancellation_days
    free_cancellation_days: int = 10       # tariffa rimborsabile: rimborso completo fino a N giorni prima dell'arrivo
    pay_at_property_enabled: bool = False  # tutto in struttura all'arrivo (solo prenotazioni su richiesta)
    ical_airbnb_url: str = ''
    ical_booking_url: str = ''
    villa_name: str = 'Light Blue - Anguillara Sabazia'
    villa_address: str = 'Piazza del Comune, 00061 Anguillara Sabazia (RM), Italia'
    villa_phone: str = '+39 000 000 0000'
    villa_email: str = 'info@lightblue-anguillara.it'
    villa_cir: str = 'IT058005C2MZEX4AR8'     # CIN nazionale (il nome del campo è storico)
    villa_cir_regional: str = ''              # CIR della Regione Lazio: obbligatorio in annunci e sito
    villa_lake: str = 'Lago di Bracciano'
    villa_description: str = "Descrizione Villa..."
    seasonal_rates: List[SeasonalRate] = []
    last_minute_enabled: bool = False
    last_minute_window_days: int = 14
    last_minute_discount_percent: float = 15.0
    last_minute_end_date: str = ''          # facoltativa: dopo questo giorno l'offerta si spegne da sola
    last_minute_title: str = 'Last Minute'
    last_minute_subtitle: str = 'Sconto prossime date'
    # Modalità di prenotazione: 'request' (su richiesta, default) o 'instant' (pagamento immediato)
    booking_mode: Literal['instant', 'request'] = 'request'
    request_hold_hours: int = 24   # ore per rispondere a una richiesta (date bloccate)
    payment_link_hours: int = 24   # ore per pagare dopo l'accettazione (max 24, limite Stripe)
    # Versioni di logo e immagine di anteprima (cambiano a ogni caricamento: servono per la cache)
    logo_version: str = 'default'
    share_version: str = 'default'
    # Notifiche sul telefono
    notify_groups: dict = Field(default_factory=lambda: {'A': True, 'B': True, 'C': True, 'D': True})
    notify_detail: Literal['detailed', 'discreet'] = 'detailed'
    notify_quiet_enabled: bool = True
    notify_quiet_start: str = '23:00'
    notify_quiet_end: str = '08:00'
    # Dati legali (Informativa privacy, Condizioni di prenotazione, footer)
    legal_owner_name: str = ''
    legal_owner_tax_id: str = ''
    legal_owner_address: str = ''
    tourist_tax_note: str = ''
    backup_email_frequency: str = 'weekly'   # backup automatico per email: daily | weekly | off
    # --- Informazioni per gli ospiti (usate nei messaggi; righe vuote = non compaiono) ---
    checkin_time: str = ''
    checkout_time: str = ''
    arrival_directions: str = ''
    entry_instructions: str = ''
    parking_info: str = ''
    wifi_info: str = ''
    checkout_instructions: str = ''
    balance_payment_method: str = ''
    review_url: str = ''
    # --- Google e motori di ricerca (pagina «Google e SEO» del pannello). Titolo e descrizione vuoti = testo automatico ---
    seo_title: str = ''
    seo_description: str = ''
    seo_google_code: str = ''              # codice di verifica di Google Search Console
    seo_faq: list = Field(default_factory=lambda: [dict(x) for x in DEFAULT_FAQ])
    # --- Messaggi ---
    message_signature: str = 'Light Blue Anguillara'
    email_reply_to: str = ''
    whatsapp_open_with: Literal['auto', 'app', 'web'] = 'auto'
    owner_whatsapp: str = ''
    reminders: dict = Field(default_factory=lambda: {
        'saldo_richiesto': {'enabled': True, 'time': '10:00'},
        'promemoria_saldo': {'enabled': True, 'days': 7, 'time': '10:00'},
        'istruzioni_arrivo': {'enabled': True, 'days': 2, 'time': '10:00'},
        'promemoria_checkout': {'enabled': True, 'time': '18:00'},
        'grazie_recensione': {'enabled': True, 'time': '11:00'},
        'whatsapp_da_inviare': {'enabled': True, 'time': '19:00'},
    })

# Usato da operations.py per aggiornare le impostazioni globali della villa
class SettingsUpdate(BaseModel):
    default_price_per_night: Optional[float] = Field(default=None, gt=0, le=100000)
    deposit_percent: Optional[float] = Field(default=None, ge=1, le=99)
    non_refundable_discount_percent: Optional[float] = Field(default=None, ge=0, le=90)
    deposit_enabled: Optional[bool] = None
    balance_due_days: Optional[int] = Field(default=None, ge=1, le=60)
    free_cancellation_days: Optional[int] = Field(default=None, ge=1, le=60)
    pay_at_property_enabled: Optional[bool] = None
    ical_airbnb_url: Optional[str] = None
    ical_booking_url: Optional[str] = None
    villa_name: Optional[str] = None
    villa_address: Optional[str] = None
    villa_phone: Optional[str] = None
    villa_email: Optional[str] = None
    villa_cir: Optional[str] = None
    villa_cir_regional: Optional[str] = Field(default=None, max_length=40)
    villa_lake: Optional[str] = None
    villa_description: Optional[str] = None
    seasonal_rates: Optional[List[SeasonalRate]] = None
    last_minute_enabled: Optional[bool] = None
    last_minute_window_days: Optional[int] = Field(default=None, ge=1, le=90)
    last_minute_discount_percent: Optional[float] = Field(default=None, ge=0, le=90)
    last_minute_end_date: Optional[str] = Field(default=None, pattern=r'^(\d{4}-\d{2}-\d{2})?$')
    last_minute_title: Optional[str] = None
    last_minute_subtitle: Optional[str] = None
    booking_mode: Optional[Literal['instant', 'request']] = None
    notify_groups: Optional[dict] = None
    notify_detail: Optional[Literal['detailed', 'discreet']] = None
    notify_quiet_enabled: Optional[bool] = None
    notify_quiet_start: Optional[str] = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    notify_quiet_end: Optional[str] = Field(default=None, pattern=r'^([01]\d|2[0-3]):[0-5]\d$')
    request_hold_hours: Optional[int] = Field(default=None, ge=1, le=168)
    payment_link_hours: Optional[int] = Field(default=None, ge=1, le=24)
    legal_owner_name: Optional[str] = Field(default=None, max_length=200)
    legal_owner_tax_id: Optional[str] = Field(default=None, max_length=40)
    legal_owner_address: Optional[str] = Field(default=None, max_length=300)
    tourist_tax_note: Optional[str] = Field(default=None, max_length=1000)
    backup_email_frequency: Optional[str] = Field(default=None, pattern=r'^(daily|weekly|off)$')
    checkin_time: Optional[str] = Field(default=None, pattern=r'^(([01]\d|2[0-3]):[0-5]\d)?$')
    checkout_time: Optional[str] = Field(default=None, pattern=r'^(([01]\d|2[0-3]):[0-5]\d)?$')
    arrival_directions: Optional[str] = Field(default=None, max_length=1500)
    entry_instructions: Optional[str] = Field(default=None, max_length=1500)
    parking_info: Optional[str] = Field(default=None, max_length=800)
    wifi_info: Optional[str] = Field(default=None, max_length=300)
    checkout_instructions: Optional[str] = Field(default=None, max_length=1500)
    balance_payment_method: Optional[str] = Field(default=None, max_length=300)
    review_url: Optional[str] = Field(default=None, max_length=500, pattern=r'^(https://\S+)?$')
    message_signature: Optional[str] = Field(default=None, min_length=2, max_length=80)
    email_reply_to: Optional[str] = Field(default=None, max_length=200)
    whatsapp_open_with: Optional[Literal['auto', 'app', 'web']] = None
    owner_whatsapp: Optional[str] = Field(default=None, max_length=40)
    reminders: Optional[dict] = None
    seo_title: Optional[str] = Field(default=None, max_length=90)
    seo_description: Optional[str] = Field(default=None, max_length=300)
    seo_google_code: Optional[str] = Field(default=None, max_length=300)
    seo_faq: Optional[List[FaqItem]] = Field(default=None, max_length=20)

    @field_validator('villa_cir_regional')
    @classmethod
    def _cir(cls, v):
        if not v or not v.strip():
            return ''
        import re as _re
        v = _re.sub(r'\s+', '', v).upper()
        if not _re.fullmatch(r'\d{6}-[A-Z]{2,5}-\d{3,6}', v):
            raise ValueError('Codice CIR non valido (esempio: 058005-LOC-00000)')
        return v

    @field_validator('seo_title', 'seo_description')
    @classmethod
    def _one_line(cls, v):
        return ' '.join(v.split()) if v else v

    @field_validator('seo_google_code')
    @classmethod
    def _google_code(cls, v):
        """Accetta il solo codice oppure l'intero tag <meta ... content="..."> copiato da Google."""
        if not v or not v.strip():
            return ''
        import re as _re
        m = _re.search(r'content=["\']([^"\']+)["\']', v)
        code = (m.group(1) if m else v).strip()
        if not _re.fullmatch(r'[A-Za-z0-9_-]{10,100}', code):
            raise ValueError('Codice di verifica di Google non valido')
        return code

    @field_validator('email_reply_to', 'villa_email')
    @classmethod
    def _valid_address(cls, v):
        v = v.strip() if v else v
        if v:
            from email_validator import validate_email, EmailNotValidError
            try:
                validate_email(v, check_deliverability=False)
            except EmailNotValidError:
                raise ValueError("Indirizzo email non valido")
        return v

    @field_validator('reminders')
    @classmethod
    def _reminders(cls, v):
        if v is None:
            return v
        import re as _re
        allowed = {'saldo_richiesto': None, 'promemoria_saldo': (1, 30), 'istruzioni_arrivo': (0, 14), 'promemoria_checkout': None,
                   'grazie_recensione': None, 'whatsapp_da_inviare': None}
        clean = {}
        for key, conf in v.items():
            if key not in allowed or not isinstance(conf, dict):
                raise ValueError(f'Promemoria sconosciuto: {key}')
            item = {'enabled': bool(conf.get('enabled', True))}
            t = str(conf.get('time', ''))
            if not _re.fullmatch(r'([01]\d|2[0-3]):[0-5]\d', t):
                raise ValueError('Orario del promemoria non valido (formato HH:MM)')
            item['time'] = t
            if allowed[key]:
                lo, hi = allowed[key]
                try:
                    days = int(conf.get('days'))
                except (TypeError, ValueError):
                    raise ValueError('Giorni del promemoria non validi')
                if not lo <= days <= hi:
                    raise ValueError(f'Giorni del promemoria fuori intervallo ({lo}-{hi})')
                item['days'] = days
            clean[key] = item
        return clean

class GalleryImage(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    url: str
    public_id: str
    caption: Optional[str] = ""
    alt: Optional[str] = ""      # cosa si vede nella foto: per Google e per chi non vede le immagini
    category: Literal['gallery', 'home', 'rooms', 'general'] = 'general'
    order: int = 0
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

# Usato da operations.py per aggiornare i metadati di un'immagine
class GalleryImageUpdate(BaseModel):
    caption: Optional[str] = None
    alt: Optional[str] = Field(default=None, max_length=200)
    category: Optional[Literal['gallery', 'home', 'rooms', 'general']] = None
    order: Optional[int] = None

class MarketingEmail(BaseModel):
    subject: str
    html_content: str
    recipients: List[EmailStr]  # coincide con selectedEmails inviato dal JSX

class RefundRequest(BaseModel):
    amount: Optional[float] = Field(default=None, ge=0, le=100000)
    reason: Optional[str] = Field(default=None, max_length=500)

class PaymentTransaction(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    session_id: str
    booking_id: str
    amount: float
    payment_status: Literal['initiated', 'paid', 'unpaid', 'failed'] = 'initiated'
    status: Literal['open', 'complete', 'expired', 'cancelled'] = 'open'
    payment_intent_id: Optional[str] = None
    metadata: dict = {}
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
