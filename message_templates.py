"""Testi di partenza dei messaggi (approvati dal committente il 2026-11-15, vedi docs/TESTI_MESSAGGI.md).

Ogni voce è un modello per (chiave, canale). All'avvio del server i modelli mancanti vengono creati nel
database; quelli modificati dal proprietario dal pannello non vengono mai sovrascritti (vedi messaging.seed).
"""

# Variabili disponibili per i messaggi legati a una prenotazione
BOOKING_VARS = [
    'nome', 'nome_completo', 'data_arrivo', 'data_partenza', 'notti', 'ospiti', 'totale', 'pagato', 'da_saldare',
    'modalita_saldo', 'politica_cancellazione', 'tassa_soggiorno', 'indirizzo', 'link_mappa', 'telefono',
    'ora_checkin', 'ora_checkout', 'come_arrivare', 'parcheggio', 'istruzioni_ingresso', 'wifi',
    'istruzioni_checkout', 'link_recensione', 'ore_risposta', 'link_sito', 'link_pannello', 'firma',
    'acconto', 'scadenza_saldo', 'nota_saldo', 'link_saldo', 'scelta_pagamento',
]
CONTACT_VARS = ['nome', 'nome_completo', 'messaggio', 'telefono', 'link_sito', 'link_pannello', 'firma']
# Modelli da usare a mano (scheda «Scrivi email»: Inbox, prenotazione, marketing). Le righe con dati che mancano spariscono.
MANUAL_VARS = ['nome', 'nome_completo', 'data_arrivo', 'data_partenza', 'notti', 'telefono', 'indirizzo',
               'link_sito', 'link_prenota', 'firma']

EXTRA_VARS = {
    'richiesta_ricevuta': ['dopo_accettazione'],
    'richiesta_accettata': ['scadenza_pagamento', 'link_pagamento'],
    'saldo_ricevuto': ['importo_pagato'],
    'gestore_saldo_ricevuto': ['importo_pagato'],
    'richiesta_rifiutata': ['motivo'],
    'prenotazione_cancellata': ['nota_rimborso'],
}

# Pulsanti nelle email: (etichetta, variabile con il link, principale?)
BUTTONS = {
    'richiesta_accettata': [('Paga e conferma', 'link_pagamento', True)],
    'saldo_richiesto': [('Paga il saldo', 'link_saldo', True)],
    'promemoria_saldo': [('Paga il saldo', 'link_saldo', True)],
    'istruzioni_arrivo': [('Apri la mappa', 'link_mappa', False)],
    'grazie_recensione': [('Lascia una recensione', 'link_recensione', True)],
    'risposta_date_disponibili': [('Prenota ora', 'link_prenota', True)],
    'risposta_date_non_disponibili': [('Vedi le date libere', 'link_prenota', True)],
    'offerta_last_minute': [('Vedi le date libere', 'link_prenota', True)],
    'auguri_natale': [('Scopri la casa', 'link_sito', True)],
    'auguri_pasqua': [('Vedi le date libere', 'link_prenota', True)],
    'estate_lago': [('Prenota la tua estate', 'link_prenota', True)],
    'gestore_nuova_richiesta': [('Apri nel pannello', 'link_pannello', True)],
    'gestore_nuovo_messaggio': [('Rispondi dal pannello', 'link_pannello', True)],
    'gestore_pagamento_ricevuto': [('Apri nel pannello', 'link_pannello', True)],
    'gestore_saldo_ricevuto': [('Apri nel pannello', 'link_pannello', True)],
    'gestore_saldo_non_pagato': [('Apri nel pannello', 'link_pannello', True)],
}

# Email con l'evento per il calendario (.ics + pulsanti Google / Apple-Outlook)
CALENDAR_KEYS = {'prenotazione_confermata': 'publish', 'prenotazione_modificata': 'publish',
                 'prenotazione_cancellata': 'cancel'}

# Ordine e descrizione in pannello
INFO = {
    'richiesta_ricevuta': 'Quando un ospite invia una richiesta dal sito',
    'richiesta_accettata': 'Quando accetti una richiesta (contiene il link di pagamento)',
    'richiesta_rifiutata': 'Quando rifiuti una richiesta, o annulli una richiesta accettata non ancora pagata',
    'richiesta_scaduta': 'Quando una richiesta si chiude perché non hai risposto in tempo',
    'pagamento_scaduto': "Quando l'ospite non paga entro la scadenza del link",
    'prenotazione_confermata': 'Quando arriva il pagamento o crei una prenotazione manuale',
    'prenotazione_modificata': "Quando cambi date, ospiti o tariffa di una prenotazione",
    'prenotazione_cancellata': 'Quando cancelli una prenotazione (con o senza rimborso)',
    'saldo_richiesto': "Automatico, qualche giorno prima della scadenza del saldo (chi ha pagato l'acconto online): contiene il link per pagare il saldo. Puoi mandarlo anche a mano dalla scheda della prenotazione",
    'promemoria_saldo': "Automatico: il giorno dopo la scadenza, se il saldo non è ancora arrivato (avvisa anche te). Per un acconto segnato a mano parte qualche giorno prima della scadenza",
    'saldo_ricevuto': "Quando l'ospite paga il saldo online",
    'istruzioni_arrivo': "Automatico, qualche giorno prima dell'arrivo",
    'promemoria_checkout': 'Automatico, la sera prima della partenza',
    'grazie_recensione': "Automatico, il giorno dopo la partenza (porta alla pagina delle recensioni del sito). Puoi mandarlo anche quando vuoi da «Recensioni»",
    'contatto_ricevuto': 'Quando qualcuno scrive dal modulo contatti del sito',
    'gestore_nuova_richiesta': 'A te, quando arriva una nuova richiesta',
    'gestore_nuovo_messaggio': 'A te, quando qualcuno scrive dal sito',
    'gestore_pagamento_ricevuto': 'A te, quando un ospite paga e la prenotazione si conferma',
    'gestore_saldo_ricevuto': "A te, quando un ospite paga il saldo online",
    'gestore_saldo_non_pagato': "A te, il giorno dopo la scadenza, se un ospite non ha ancora pagato il saldo",
    'risposta_date_disponibili': 'Da usare a mano: risposta a chi chiede se le date sono libere',
    'risposta_date_non_disponibili': 'Da usare a mano: risposta quando le date sono già occupate',
    'offerta_last_minute': 'Da usare a mano o nel Marketing: offerta per i prossimi giorni',
    'auguri_natale': 'Da usare a mano o nel Marketing: auguri di Natale e buone feste',
    'auguri_pasqua': 'Da usare a mano o nel Marketing: auguri di Buona Pasqua',
    'estate_lago': "Da usare a mano o nel Marketing: invito per l'estate sul lago",
}

TITLES = {
    'richiesta_ricevuta': 'Richiesta ricevuta', 'richiesta_accettata': 'Richiesta accettata',
    'richiesta_rifiutata': 'Richiesta non accettata', 'richiesta_scaduta': 'Richiesta scaduta senza risposta',
    'pagamento_scaduto': 'Pagamento non completato', 'prenotazione_confermata': 'Prenotazione confermata',
    'prenotazione_modificata': 'Prenotazione modificata', 'prenotazione_cancellata': 'Prenotazione cancellata',
    'saldo_richiesto': 'Link per il saldo', 'saldo_ricevuto': 'Saldo ricevuto',
    'promemoria_saldo': 'Promemoria del saldo', 'istruzioni_arrivo': "Istruzioni per l'arrivo",
    'promemoria_checkout': 'Promemoria check-out', 'grazie_recensione': 'Grazie e recensione',
    'contatto_ricevuto': 'Messaggio ricevuto', 'gestore_nuova_richiesta': 'Nuova richiesta (a te)',
    'gestore_nuovo_messaggio': 'Nuovo messaggio dal sito (a te)',
    'gestore_pagamento_ricevuto': 'Pagamento ricevuto (a te)',
    'gestore_saldo_ricevuto': 'Saldo ricevuto (a te)', 'gestore_saldo_non_pagato': 'Saldo non pagato (a te)',
    'risposta_date_disponibili': 'Risposta: date disponibili', 'risposta_date_non_disponibili': 'Risposta: date non disponibili',
    'offerta_last_minute': 'Offerta last minute', 'auguri_natale': 'Auguri di Natale e buone feste',
    'auguri_pasqua': 'Buona Pasqua', 'estate_lago': "Arriva l'estate sul lago",
}

# Gruppi del menu a tendina della scheda «Scrivi email»
MANUAL_GROUPS = {
    'risposta_date_disponibili': 'Risposte', 'risposta_date_non_disponibili': 'Risposte',
    'offerta_last_minute': 'Offerte', 'auguri_natale': 'Offerte', 'auguri_pasqua': 'Offerte', 'estate_lago': 'Offerte',
}
MANUAL_KEYS = set(MANUAL_GROUPS)
GROUPS = ('Risposte', 'Offerte')          # gli «Offerte» compaiono anche nel Marketing
CUSTOM_PREFIX = 'custom_'                  # modelli creati dal proprietario
REMOVED_KEYS = {'sconto_ritorno', 'auguri_stagione'}   # tolti: il server li cancella all'avvio


def is_manual(key: str) -> bool:
    """Modello da usare a mano (di partenza o creato dal proprietario)."""
    return key in MANUAL_KEYS or str(key).startswith(CUSTOM_PREFIX)

GESTORE_KEYS = {'gestore_nuova_richiesta', 'gestore_nuovo_messaggio', 'gestore_pagamento_ricevuto',
                'gestore_saldo_ricevuto', 'gestore_saldo_non_pagato'}
CONTACT_KEYS = {'contatto_ricevuto', 'gestore_nuovo_messaggio'}


def allowed_vars(key: str) -> list:
    if is_manual(key):
        return MANUAL_VARS
    base = CONTACT_VARS if key in CONTACT_KEYS else BOOKING_VARS
    return base + EXTRA_VARS.get(key, [])


SEED = [
    # ------------------------------------------------------------------ 1
    dict(key='richiesta_ricevuta', channel='email', subject='Abbiamo ricevuto la tua richiesta', body="""Ciao {nome},

grazie per aver scelto la nostra casa! Abbiamo ricevuto la tua richiesta di soggiorno:

Arrivo: {data_arrivo}
Partenza: {data_partenza}
Notti: {notti}
Ospiti: {ospiti}
Totale: {totale}
Pagamento: {scelta_pagamento}

Ti rispondiamo entro {ore_risposta} ore. Se la richiesta viene accettata {dopo_accettazione}: fino ad allora non ti addebitiamo nulla e le date restano riservate per te.

A presto,
{firma}"""),
    # ------------------------------------------------------------------ 2
    dict(key='richiesta_accettata', channel='email', subject='Richiesta accettata: completa la prenotazione', body="""Ciao {nome},

buone notizie: abbiamo accettato la tua richiesta!

Per confermare la prenotazione completa il pagamento entro {scadenza_pagamento}:
{link_pagamento}

Arrivo: {data_arrivo}
Partenza: {data_partenza}
Ospiti: {ospiti}
Totale: {totale}
Acconto da pagare ora: {acconto}
Saldo: {da_saldare} entro {scadenza_saldo} (ti mandiamo noi il link per pagarlo)

Se il pagamento non arriva entro la scadenza le date tornano disponibili per altri ospiti.

{politica_cancellazione}

A presto,
{firma}"""),
    dict(key='richiesta_accettata', channel='whatsapp', body="""Ciao {nome} 🌊

abbiamo accettato la tua richiesta!

📅 *{data_arrivo} → {data_partenza}*
Totale: {totale}
Acconto da pagare ora: *{acconto}*
Saldo: {da_saldare} entro {scadenza_saldo}

Per confermare completa il pagamento entro *{scadenza_pagamento}*:
👉 {link_pagamento}

Trovi lo stesso link anche nella tua email.

_{firma}_"""),
    # ------------------------------------------------------------------ 3
    dict(key='richiesta_rifiutata', channel='email', subject='La tua richiesta di soggiorno', body="""Ciao {nome},

grazie per averci scritto. Purtroppo non possiamo accettare la tua richiesta dal {data_arrivo} al {data_partenza}.

Motivo: {motivo}

Non ti abbiamo addebitato nulla. Se le tue date sono flessibili, dai un'occhiata alle altre disponibilità sul nostro sito: ci farebbe piacere ospitarti.
{link_sito}

A presto,
{firma}"""),
    dict(key='richiesta_rifiutata', channel='whatsapp', body="""Ciao {nome} 🌊

grazie per la tua richiesta. Purtroppo non possiamo accettarla per le date *{data_arrivo} → {data_partenza}*.
Motivo: {motivo}

Non ti abbiamo addebitato nulla. Se hai altre date in mente scrivici pure qui!

_{firma}_"""),
    # ------------------------------------------------------------------ 4
    dict(key='richiesta_scaduta', channel='email', subject='La tua richiesta di soggiorno', body="""Ciao {nome},

ci dispiace: non siamo riusciti a rispondere in tempo alla tua richiesta dal {data_arrivo} al {data_partenza}, quindi è stata chiusa automaticamente.

Non ti abbiamo addebitato nulla. Se quelle date ti interessano ancora, scrivici o invia una nuova richiesta dal sito: faremo il possibile per rispondere subito.
{link_sito}

A presto,
{firma}"""),
    # ------------------------------------------------------------------ 5
    dict(key='pagamento_scaduto', channel='email', subject='Il tempo per il pagamento è scaduto', body="""Ciao {nome},

il tempo per completare il pagamento del soggiorno dal {data_arrivo} al {data_partenza} è scaduto e le date sono tornate disponibili.

Non ti abbiamo addebitato nulla. Se vuoi ancora venire da noi, invia una nuova richiesta dal sito o rispondi a questa email.
{link_sito}

A presto,
{firma}"""),
    dict(key='pagamento_scaduto', channel='whatsapp', body="""Ciao {nome},

il tempo per il pagamento del soggiorno *{data_arrivo} → {data_partenza}* è scaduto e le date sono tornate disponibili.

Non ti abbiamo addebitato nulla. Se vuoi ancora venire da noi scrivici pure qui!

_{firma}_"""),
    # ------------------------------------------------------------------ 6
    dict(key='prenotazione_confermata', channel='email', subject='Prenotazione confermata, ti aspettiamo!', body="""Ciao {nome},

la tua prenotazione è confermata: ti aspettiamo!

Arrivo: {data_arrivo}
Check-in: dalle {ora_checkin}
Partenza: {data_partenza}
Check-out: entro le {ora_checkout}
Ospiti: {ospiti}
Totale: {totale}
Pagato: {pagato}
Da saldare: {da_saldare}
Scadenza del saldo: {scadenza_saldo}
Modalità del saldo: {modalita_saldo}
{nota_saldo}

Indirizzo: {indirizzo}
{link_mappa}

Qualche giorno prima dell'arrivo ti mandiamo le istruzioni per raggiungerci ed entrare in casa.

{politica_cancellazione}
{tassa_soggiorno}

Per qualsiasi domanda rispondi pure a questa email o chiamaci al {telefono}.

A presto,
{firma}"""),
    dict(key='prenotazione_confermata', channel='whatsapp', body="""Ciao {nome} 🌊

la tua prenotazione è confermata, ti aspettiamo!

📅 *{data_arrivo} → {data_partenza}*
🕘 Check-in dalle *{ora_checkin}*
📍 {indirizzo}
Da saldare: *{da_saldare}*
Scadenza del saldo: {scadenza_saldo}
Modalità del saldo: {modalita_saldo}

Qualche giorno prima dell'arrivo ti scriviamo con tutte le istruzioni.

_{firma}_"""),
    # ------------------------------------------------------------------ 7
    dict(key='prenotazione_modificata', channel='email', subject='La tua prenotazione è stata aggiornata', body="""Ciao {nome},

abbiamo aggiornato la tua prenotazione. Ecco i dati aggiornati:

Arrivo: {data_arrivo}
Check-in: dalle {ora_checkin}
Partenza: {data_partenza}
Check-out: entro le {ora_checkout}
Ospiti: {ospiti}
Totale: {totale}

Se qualcosa non ti torna rispondi a questa email o chiamaci al {telefono}.

A presto,
{firma}"""),
    dict(key='prenotazione_modificata', channel='whatsapp', body="""Ciao {nome} 🌊

abbiamo aggiornato la tua prenotazione:

📅 *{data_arrivo} → {data_partenza}*
Ospiti: {ospiti}

Trovi tutti i dettagli nella tua email.

_{firma}_"""),
    # ------------------------------------------------------------------ 8
    dict(key='prenotazione_cancellata', channel='email', subject='Prenotazione cancellata', body="""Ciao {nome},

la tua prenotazione dal {data_arrivo} al {data_partenza} è stata cancellata.

{nota_rimborso}

Per qualsiasi domanda rispondi a questa email o chiamaci al {telefono}.

Speriamo di ospitarti in un'altra occasione,
{firma}"""),
    dict(key='prenotazione_cancellata', channel='whatsapp', body="""Ciao {nome},

ti confermiamo che la prenotazione *{data_arrivo} → {data_partenza}* è stata cancellata.
{nota_rimborso}

Trovi i dettagli nella tua email.

_{firma}_"""),
    # ------------------------------------------------------------------ 9
    dict(key='saldo_richiesto', channel='email', subject='È il momento del saldo', body="""Ciao {nome},

il tuo soggiorno dal {data_arrivo} al {data_partenza} si avvicina! Come previsto, ti chiediamo di pagare il saldo entro {scadenza_saldo}.

Totale del soggiorno: {totale}
Già pagato: {pagato}
Saldo da pagare: {da_saldare}

Puoi pagarlo con la carta, in modo sicuro, da questo link personale:
{link_saldo}

Il link resta valido: puoi usarlo quando vuoi, entro la scadenza.

Per qualsiasi domanda rispondi pure a questa email.

A presto,
{firma}"""),
    dict(key='saldo_richiesto', channel='whatsapp', body="""Ciao {nome} 🌊

il tuo soggiorno si avvicina!
📅 *{data_arrivo} → {data_partenza}*

Ti ricordiamo il saldo di *{da_saldare}* entro *{scadenza_saldo}*.
Puoi pagarlo con la carta da qui:
👉 {link_saldo}

_{firma}_"""),
    dict(key='promemoria_saldo', channel='email', subject='Promemoria del saldo', body="""Ciao {nome},

ti ricordiamo che per il soggiorno dal {data_arrivo} al {data_partenza} resta da saldare {da_saldare}.

Scadenza: {scadenza_saldo}
Modalità del saldo: {modalita_saldo}

Puoi pagarlo con la carta da questo link personale:
{link_saldo}

Se hai già pagato, ignora pure questo messaggio. Per qualsiasi domanda rispondi a questa email.

A presto,
{firma}"""),
    dict(key='promemoria_saldo', channel='whatsapp', body="""Ciao {nome} 🌊

ti ricordiamo il saldo di *{da_saldare}* per il soggiorno *{data_arrivo} → {data_partenza}*.
Scadenza: {scadenza_saldo}
Modalità: {modalita_saldo}
👉 {link_saldo}

Se hai già pagato ignora pure questo messaggio.

_{firma}_"""),
    dict(key='saldo_ricevuto', channel='email', subject='Saldo ricevuto, grazie!', body="""Ciao {nome},

abbiamo ricevuto il saldo di {importo_pagato}: il soggiorno dal {data_arrivo} al {data_partenza} è interamente pagato.

Totale pagato: {pagato}

Qualche giorno prima dell'arrivo ti mandiamo le istruzioni per raggiungerci ed entrare in casa.

A presto,
{firma}"""),
    dict(key='saldo_ricevuto', channel='whatsapp', body="""Ciao {nome} 🌊

abbiamo ricevuto il saldo di *{importo_pagato}*, grazie! Il soggiorno *{data_arrivo} → {data_partenza}* è interamente pagato.

_{firma}_"""),
    # ------------------------------------------------------------------ 10
    dict(key='istruzioni_arrivo', channel='email', subject='Tutto pronto per il tuo arrivo', body="""Ciao {nome},

manca poco al tuo soggiorno! Ecco tutto quello che ti serve.

Arrivo: {data_arrivo}
Check-in: dalle {ora_checkin}
Partenza: {data_partenza}
Check-out: entro le {ora_checkout}

Indirizzo: {indirizzo}
{link_mappa}
Come arrivare: {come_arrivare}
Parcheggio: {parcheggio}
Come entrare: {istruzioni_ingresso}
Wi-Fi: {wifi}

{tassa_soggiorno}

Se pensi di arrivare più tardi del previsto avvisaci al {telefono}.

Buon viaggio,
{firma}"""),
    dict(key='istruzioni_arrivo', channel='whatsapp', body="""Ciao {nome} 🌊

manca poco al tuo arrivo!

📅 *{data_arrivo}*
🕘 Check-in dalle *{ora_checkin}*
📍 {indirizzo}
👉 {link_mappa}

Parcheggio: {parcheggio}
Come entrare: {istruzioni_ingresso}
Wi-Fi: {wifi}

Se arrivi più tardi del previsto scrivici qui.

_{firma}_"""),
    # ------------------------------------------------------------------ 11
    dict(key='promemoria_checkout', channel='whatsapp', body="""Ciao {nome} 🌊

speriamo che il soggiorno ti stia piacendo!
Ti ricordiamo che domani il check-out è entro le *{ora_checkout}*.

{istruzioni_checkout}

Grazie e buon rientro!

_{firma}_"""),
    # ------------------------------------------------------------------ 12
    dict(key='grazie_recensione', channel='email', subject='Grazie per il tuo soggiorno', body="""Ciao {nome},

grazie per aver soggiornato da noi! Speriamo che il soggiorno ti sia piaciuto.

Se hai un minuto, una tua recensione ci aiuterebbe tantissimo:
{link_recensione}

Ti aspettiamo di nuovo sul lago!
{firma}"""),
    dict(key='grazie_recensione', channel='whatsapp', body="""Ciao {nome} 🌊

grazie per aver soggiornato da noi, speriamo che il soggiorno ti sia piaciuto!

Se hai un minuto, una recensione ci aiuterebbe tantissimo:
👉 {link_recensione}

_{firma}_"""),
    # ------------------------------------------------------------------ 13
    dict(key='contatto_ricevuto', channel='email', subject='Abbiamo ricevuto il tuo messaggio', body="""Ciao {nome},

grazie per averci scritto! Abbiamo ricevuto il tuo messaggio e ti rispondiamo al più presto.

Il tuo messaggio:
{messaggio}

A presto,
{firma}"""),
    # ------------------------------------------------------------------ 14-16 (al proprietario)
    dict(key='gestore_nuova_richiesta', channel='email', subject='Nuova richiesta da {nome_completo}', body="""Nuova richiesta di prenotazione dal sito.

Ospite: {nome_completo}
Arrivo: {data_arrivo}
Partenza: {data_partenza}
Ospiti: {ospiti}
Totale: {totale}
Pagamento scelto: {scelta_pagamento}

Hai {ore_risposta} ore per rispondere, poi la richiesta si chiude da sola:
{link_pannello}"""),
    dict(key='gestore_nuovo_messaggio', channel='email', subject='Nuovo messaggio da {nome_completo}', body="""{nome_completo} ti ha scritto dal sito:

{messaggio}

Rispondi dal pannello:
{link_pannello}"""),
    dict(key='gestore_pagamento_ricevuto', channel='email', subject='Prenotazione confermata: {nome_completo}', body="""{nome_completo} ha pagato {pagato}: la prenotazione è confermata.

Arrivo: {data_arrivo}
Partenza: {data_partenza}
Ospiti: {ospiti}
Da saldare: {da_saldare}
Scadenza del saldo: {scadenza_saldo}

{link_pannello}"""),
    dict(key='gestore_saldo_ricevuto', channel='email', subject='Saldo ricevuto: {nome_completo}', body="""{nome_completo} ha pagato il saldo di {importo_pagato}: la prenotazione è interamente pagata.

Arrivo: {data_arrivo}
Partenza: {data_partenza}
Totale pagato: {pagato}

{link_pannello}"""),
    dict(key='gestore_saldo_non_pagato', channel='email', subject='Saldo non pagato: {nome_completo}', body="""{nome_completo} non ha ancora pagato il saldo di {da_saldare}, che scadeva {scadenza_saldo}.

Arrivo: {data_arrivo}
Partenza: {data_partenza}
Già pagato: {pagato}

All'ospite abbiamo mandato un promemoria con il link per pagare. Dalla scheda della prenotazione puoi rimandargli il link del saldo oppure cancellare la prenotazione: decidi tu, niente si cancella da solo.

{link_pannello}"""),
    # ------------------------------------------------------------------ modelli da usare a mano
    dict(key='risposta_date_disponibili', channel='email', subject='Le date che cerchi sono libere', body="""Ciao {nome},

grazie per averci scritto! Le date che cerchi sono libere.

Puoi prenotare direttamente dal sito: scegli le date, invia la richiesta e ti rispondiamo al più presto.

Per qualsiasi domanda rispondi pure a questa email.

A presto,
{firma}"""),
    dict(key='risposta_date_non_disponibili', channel='email', subject='Le date che cerchi sono già occupate', body="""Ciao {nome},

grazie per averci scritto! Purtroppo le date che cerchi sono già occupate.

Sul sito trovi il calendario sempre aggiornato: se trovi altre date che ti vanno bene, saremo felici di ospitarti.

A presto,
{firma}"""),
    dict(key='offerta_last_minute', channel='email', subject='Last minute sul Lago di Bracciano', body="""Ciao {nome},

nei prossimi giorni abbiamo ancora qualche data libera e ti proponiamo un prezzo speciale per un soggiorno last minute ad Anguillara Sabazia.

Sul sito trovi le date libere con lo sconto già applicato.

Ti aspettiamo sul lago!
{firma}"""),
    dict(key='auguri_natale', channel='email', subject='Buone feste dal Lago di Bracciano', body="""Ciao {nome},

da tutti noi di Light Blue tanti auguri di buon Natale e di un felice anno nuovo!

Anguillara Sabazia d'inverno ha un fascino speciale: il lago calmo, il centro storico illuminato, le passeggiate sul lungolago.

Se ti va di regalarti qualche giorno di relax, sul sito trovi le date libere.

Buone feste!
{firma}"""),
    dict(key='auguri_pasqua', channel='email', subject='Buona Pasqua dal Lago di Bracciano', body="""Ciao {nome},

ti auguriamo una serena Pasqua!

La primavera è il momento ideale per scoprire il Lago di Bracciano: giornate più lunghe, passeggiate sul lungolago e gite in barca.

Sul sito trovi le date ancora libere per i ponti di primavera.

A presto,
{firma}"""),
    dict(key='estate_lago', channel='email', subject="Arriva l'estate sul Lago di Bracciano", body="""Ciao {nome},

l'estate si avvicina e il lago è pronto ad accoglierti: spiagge a pochi passi, tramonti sull'acqua e serate nel centro storico di Anguillara Sabazia.

Le date estive si riempiono in fretta: sul sito trovi quelle ancora libere.

Ti aspettiamo sul lago!
{firma}"""),
]

KEYS = list(dict.fromkeys(t['key'] for t in SEED))
