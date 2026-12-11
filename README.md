# Windows Host Security Monitor & Automation Agent

Progetto pratico personale sviluppato in **Python** e **PowerShell** per monitorare gli eventi di sicurezza locali su una workstation Windows e ricevere notifiche o eseguire controlli rapidi tramite API Telegram.

> **Nota sul progetto:** Lo sviluppo è stato realizzato utilizzando strumenti AI come supporto alla stesura del codice, seguito da una fase iterativa di test, debugging e ottimizzazione sul campo in ambiente Windows reale per approfondire il funzionamento di Windows Event Log, Task Scheduler, criteri di audit (`auditpol`) e regole Windows Defender Firewall.

## Architettura

```text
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
- Notifiche su inserimento dispositivi USB e variazioni di alimentazione.

**Agente di Controllo e Diagnostica (`control.py`):**
- Protezione single-instance tramite socket locale e gestione comandi non bloccante tramite `threading`.
- Visibilità di sistema e rete: stato risorse (`psutil`), elenco finestre attive tramite Win32 API (`ctypes`), test latenza e scansione dispositivi nella tabella ARP locale.
- Isolamento di rete rapido tramite regole temporanee su Windows Defender Firewall (`/isola` e `/ripristina`).

## Installazione e Configurazione

1. Clona la repository e installa le dipendenze:
```bash
pip install -r requirements.txt
```

2. Copia `config.example.json` in `config.json` e inserisci i parametri del tuo bot Telegram (oppure imposta le variabili d'ambiente `TG_BOT_TOKEN` e `TG_CHAT_ID`):
```json
{
  "bot_token": "YOUR_TELEGRAM_BOT_TOKEN",
  "chat_id": "YOUR_TELEGRAM_CHAT_ID",
  "base_dir": "C:\\HostSOC"
}
```

3. Avvia `setup_tasks.ps1` da PowerShell come Amministratore per abilitare i criteri di audit necessari e registrare le attività pianificate.

4. Apri la chat del tuo bot Telegram appena creato e premi `/start` per abilitare l'invio delle notifiche.

## Disclaimer

Questo software è stato realizzato esclusivamente a scopo didattico e per il monitoraggio difensivo della propria workstation personale.
