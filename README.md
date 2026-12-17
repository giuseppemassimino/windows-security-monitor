# Windows Host Security Monitor & Automation Agent

Progetto pratico personale sviluppato in **Python** e **PowerShell** per monitorare gli eventi di sicurezza locali su una workstation Windows e ricevere notifiche o eseguire controlli rapidi tramite API Telegram.

> **Nota sul progetto:** Lo sviluppo è stato realizzato utilizzando strumenti AI come supporto alla stesura del codice, seguito da una fase iterativa di test, debugging e ottimizzazione sul campo in ambiente Windows reale per approfondire il funzionamento di Windows Event Log, Task Scheduler, criteri di audit (`auditpol`) e regole Windows Defender Firewall.

## Architettura

```
Windows Event Viewer / Session Events
          │
          ▼
Windows Task Scheduler (pythonw.exe in background)
          │
          ├──► monitor.py  ──► Rilevamento eventi, verifica facciale locale, cattura evidenze
          └──► control.py  ──► Agente multi-thread per diagnostica, rete e firewall
```

## Funzionalità Principali

**Monitoraggio Eventi Windows (`monitor.py`):**

- Rilevamento tentativi di accesso locale falliti (`EventID 4625`, `LogonType 2/7`) con finestra di verifica anti-falso positivo.
- Controllo allo sblocco di sessione (`SessionUnlock`) con riconoscimento facciale locale opzionale tramite OpenCV (`LBPHFaceRecognizer`).
- Report automatici di attività al blocco (`SessionLock`) e allo spegnimento del sistema.
- Notifiche su avvio/risveglio, inserimento dispositivi USB e variazioni di alimentazione.
- Invio Telegram con retry e **coda offline**: se la rete non è disponibile, il messaggio viene salvato in `outbox/` e reinviato appena possibile (all'avvio o dall'agente `control.py`).

**Agente di Controllo e Diagnostica (`control.py`):**

- Protezione single-instance tramite mutex nominato Windows e gestione comandi non bloccante tramite `threading`.
- Visibilità di sistema e rete: stato risorse (`psutil`), elenco finestre attive tramite Win32 API (`ctypes`), test latenza e scansione dispositivi nella tabella ARP locale.
- Isolamento di rete rapido tramite regole temporanee su Windows Defender Firewall (`/isola` e `/ripristina`), con verifica dell'esito reale: se lo script fallisce o mancano i privilegi di amministratore, il bot lo segnala e non dichiara un isolamento inesistente.
- Coda offline e log su file (`control.log`, `monitor.log`) in `base_dir`.

## Installazione e Configurazione

1. Clona la repository e installa le dipendenze:

```
pip install -r requirements.txt
```

2. Configura token e chat ID con la procedura guidata (oppure copia `config.example.json` in `config.json` e inserisci i parametri del tuo bot Telegram, oppure imposta le variabili d'ambiente `TG_BOT_TOKEN` e `TG_CHAT_ID`):

```
python setup_config.py
```

Lo script verifica il token con `getMe`, rileva il `chat_id` dopo `/start` al bot e crea `config.json` (già in `.gitignore`). La cartella dati predefinita è `C:\HostSOC`:

```
{
  "bot_token": "YOUR_TELEGRAM_BOT_TOKEN",
  "chat_id": "YOUR_TELEGRAM_CHAT_ID",
  "base_dir": "C:\\HostSOC",
  "auto_webcam": true
}
```

`auto_webcam` (predefinito `true`): se impostato a `false`, i controlli automatici di sblocco e tentativo di accesso fallito **non aprono la webcam** (quindi il led non si accende); i comandi manuali `/foto`, `/video` e `/volto` continuano a usarla quando li invii tu. Al posto dello scatto webcam, l'avviso di tentativo fallito invia solo lo screenshot. Modificabile anche con la variabile d'ambiente `HOSTSOC_AUTO_WEBCAM=0`.

3. Avvia `setup_tasks.ps1` da PowerShell come Amministratore per abilitare i criteri di audit necessari, il log USB operativo e registrare le 7 attività pianificate:

```
.\setup_tasks.ps1
```

| Attività | Trigger | Azione |
|---|---|---|
| `HostSOC_Control` | Accesso utente (ritardo 3s) | `control.py` |
| `HostSOC_Intrusion` | Security, EventID 4625 (LogonType 2/7) | `monitor.py intrusion` |
| `HostSOC_Unlock` | Sblocco sessione | `monitor.py login` |
| `HostSOC_Lock` | Blocco sessione | `monitor.py lock` |
| `HostSOC_Boot` | Accesso utente (ritardo 8s) + Kernel-Power 107 (risveglio) | `monitor.py boot` |
| `HostSOC_Power` | Kernel-Power 105 (variazione alimentazione) | `monitor.py power` |
| `HostSOC_USB` | DriverFrameworks-UserMode/Operational, EventID 2003 (USB collegato) | `monitor.py usb` |

### Modalità prova (temporanea) e rimozione

Per provare il progetto per un periodo limitato, senza lasciare modifiche permanenti al sistema:

```
.\setup_tasks.ps1 -TrialDays 7
```

- Registra le stesse attività della modalità permanente più `HostSOC_TrialExpiry`, un'attività con trigger a data/ora che allo scadere esegue automaticamente `setup_tasks.ps1 -Uninstall`.
- `TrialDays` accetta da 1 a 3650 giorni (`0` = installazione permanente).
- Alla scadenza vengono fermati agente e processi del progetto, rimossi tutti i task `HostSOC_*`, rimosse le regole firewall `HostSOC_DNS`/`HostSOC_TG` (ripristinando l'outbound `Allow` se necessario), disattivati i criteri di audit usati e il log USB operativo.
- I dati in `base_dir` (`C:\HostSOC`) e `config.json` **non** vengono eliminati.
- Se il PC è spento al momento della scadenza, la pulizia parte al primo avvio successivo.
- Per convertire una prova in installazione permanente basta rilanciare `.\setup_tasks.ps1` senza `-TrialDays`: la vecchia scadenza viene rimossa.
- Per rimuovere subito tutto: `.\setup_tasks.ps1 -Uninstall`.
- Le operazioni di setup, prova e rimozione vengono registrate in `%ProgramData%\HostSOC\setup_tasks.log`.

4. Verifica l'installazione:

```
python doctor.py
python doctor.py --send-test
```

`doctor.py` controlla dipendenze, configurazione, token/chat Telegram, webcam, microfono, modello volto, task pianificati, criteri di audit, log USB e coda offline.

5. Apri la chat del tuo bot Telegram e premi `/start` per abilitare l'invio delle notifiche. Per registrare il volto del proprietario invia `/volto` (poi riavvia o blocca/sblocca la sessione per testare).

## Comandi Telegram

Invia `/help` al bot per l'elenco completo. In sintesi:

- **Sicurezza e sensori:** `/volto`, `/foto`, `/video [sec]`, `/screen`, `/mic [sec]`, `/popupmes [testo]`, `/blocca`
- **Finestre e browser:** `/appaperte`, `/chiudi <nome>`, `/cercaweb <query o url>`
- **Sistema, file e rete:** `/stato`, `/scrivi <file.txt> | <testo>`, `/cerca <nome>`, `/ultima_sessione`, `/ping`, `/dispositivi`, `/isola`, `/ripristina`, `/spegni`, `/pulisci`

Note sui comandi:

- `/chiudi` accetta solo il **nome esatto** del processo (con o senza `.exe`) e rifiuta i processi critici e l'interprete Python dell'agente.
- `/isola` e `/ripristina` richiedono che l'agente giri con privilegi di amministratore; l'esito viene verificato prima di rispondere. Durante l'isolamento sono consentiti solo DNS (UDP 53) e API Telegram (TCP 443 verso gli intervalli pubblicati da Telegram) per `pythonw.exe`.
- I file ricevuti dal bot vengono salvati in `Inbox/` con nome ripulito (nessun path traversal).
- `/ping` e `/dispositivi` funzionano anche con output localizzato in italiano.

## Risoluzione problemi

- **Il bot non risponde:** controlla `doctor.py`, `control.log` in `base_dir` e verifica che `config.json` esista nella cartella del progetto. Se hai due PC con lo stesso bot, solo uno può fare polling `getUpdates`: usa un bot dedicato per ogni macchina (le notifiche di `monitor.py` possono usare lo stesso bot).
- **`setup_tasks.ps1` non parte:** serve PowerShell come Amministratore; lo script verifica anche che l'interprete Python selezionato abbia tutte le dipendenze.
- **Scadenza prova non rispettata a PC spento:** è normale, l'attività `HostSOC_TrialExpiry` parte al primo avvio successivo (con `StartWhenAvailable`). Per controllare lo stato: `Get-ScheduledTask -TaskName "HostSOC_*"`. Per rimuovere a mano: `.\setup_tasks.ps1 -Uninstall`.
- **Webcam non rilevata:** `monitor.py` prova gli indici 0 e 1 con backend DirectShow e poi default.
- **Riconoscimento volto:** LBPH con Haar cascade è locale e leggero ma non include liveness anti-spoofing (una foto del proprietario può ingannarlo). Allo sblocco Windows richiede comunque PIN/biometria; la verifica facciale è un livello aggiuntivo. Per una sicurezza più forte usare Windows Hello o aggiungere una challenge di liveness. `/volto` raccoglie più campioni (scartando i primi frame della webcam), verifica e salva il modello in modo atomico; allo sblocco vengono analizzati più frame per evitare falsi allarmi dovuti alla camera ancora fredda. Esito e motivazione di ogni tentativo sono in `monitor.log`.
- **`/spegni`:** il riepilogo viene inviato con un timeout breve e lo spegnimento parte dopo circa 3 secondi; se la rete non risponde il riepilogo resta in `outbox/` e viene recapitato al successivo avvio.
- **Led webcam:** sulla webcam integrata il led è comandato dall'hardware e si accende ogni volta che la webcam viene aperta; non è disattivabile via software. Con `"auto_webcam": false` la webcam non viene aperta dai controlli automatici, quindi il led resta spento finché non usi un comando manuale che richiede la webcam.

## Disclaimer

Questo software è stato realizzato esclusivamente a scopo didattico e per il monitoraggio difensivo della propria workstation personale.
