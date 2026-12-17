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
  "base_dir": "C:\\HostSOC"
}
```

3. Avvia `setup_tasks.ps1` da PowerShell come Amministratore per abilitare i criteri di audit necessari, il log USB operativo e registrare le 7 attività pianificate:

| Attività | Trigger | Azione |
|---|---|---|
| `HostSOC_Control` | Accesso utente (ritardo 10s) | `control.py` |
| `HostSOC_Intrusion` | Security, EventID 4625 (LogonType 2/7) | `monitor.py intrusion` |
| `HostSOC_Unlock` | Sblocco sessione | `monitor.py login` |
| `HostSOC_Lock` | Blocco sessione | `monitor.py lock` |
| `HostSOC_Boot` | Accesso utente (ritardo 20s) + Kernel-Power 107 (risveglio) | `monitor.py boot` |
| `HostSOC_Power` | Kernel-Power 105 (variazione alimentazione) | `monitor.py power` |
| `HostSOC_USB` | DriverFrameworks-UserMode/Operational, EventID 2003 (USB collegato) | `monitor.py usb` |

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
- **Webcam non rilevata:** `monitor.py` prova gli indici 0 e 1 con backend DirectShow e poi default.
- **Riconoscimento volto:** LBPH con Haar cascade è locale e leggero ma non include liveness anti-spoofing (una foto del proprietario può ingannarlo). Allo sblocco Windows richiede comunque PIN/biometria; la verifica facciale è un livello aggiuntivo. Per una sicurezza più forte usare Windows Hello o aggiungere una challenge di liveness.

## Disclaimer

Questo software è stato realizzato esclusivamente a scopo didattico e per il monitoraggio difensivo della propria workstation personale.
