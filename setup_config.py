#!/usr/bin/env python3
"""Configurazione guidata di HostSOC: token Telegram, chat_id e cartella dati.

Uso:
    python setup_config.py

Il file config.json viene scritto nella cartella del progetto ed è già in .gitignore.
"""

import getpass
import json
import os
import sys

import requests

from soc_common import CONFIG_PATH, DEFAULT_BASE_DIR, ensure_dir


def api_get(token, method, params=None, timeout=10):
    try:
        r = requests.get(f"https://api.telegram.org/bot{token}/{method}", params=params, timeout=timeout)
        return r.json()
    except Exception as exc:
        return {"ok": False, "description": str(exc)}


def main():
    print("=== HostSOC - configurazione ===")
    if not sys.stdin or not sys.stdin.isatty():
        print("Avvia questo script da un terminale interattivo (PowerShell / Prompt).")
        return 1

    existing = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                existing = json.load(f) or {}
        except Exception:
            existing = {}

    token = str(existing.get("bot_token", "") or "").strip()
    if not token or token.upper().startswith("YOUR_"):
        try:
            token = getpass.getpass("Bot token di @BotFather (non viene mostrato): ").strip()
        except Exception:
            token = input("Bot token di @BotFather: ").strip()
    if not token:
        print("Token mancante: configurazione annullata.")
        return 1

    me = api_get(token, "getMe")
    if not me.get("ok"):
        print("Token non valido:", me.get("description", "errore sconosciuto"))
        return 1
    bot_username = me.get("result", {}).get("username") or "bot"
    print(f"Bot valido: @{bot_username}")

    chat_id = str(existing.get("chat_id", "") or "").strip()
    if not chat_id or chat_id.upper().startswith("YOUR_"):
        print(f"1) Apri Telegram e invia /start a @{bot_username}")
        input("2) Quando hai inviato /start, premi Invio qui per rilevare la chat...")
        detected = None
        updates = api_get(token, "getUpdates", timeout=10)
        if updates.get("ok"):
            for upd in reversed(updates.get("result", [])):
                msg = upd.get("message") or upd.get("edited_message") or upd.get("channel_post") or {}
                cid = (msg.get("chat") or {}).get("id")
                if cid is not None:
                    detected = str(cid)
                    break
        elif updates.get("error_code") == 409:
            print("Nota: un'altra istanza del bot è in esecuzione (getUpdates in conflitto).")
        if detected:
            chat_id = detected
            print("Chat ID rilevato automaticamente:", chat_id)
        else:
            chat_id = input("Chat ID non rilevato automaticamente. Inseriscilo a mano: ").strip()
    if not chat_id:
        print("Chat ID mancante: configurazione annullata.")
        return 1

    chat = api_get(token, "getChat", params={"chat_id": chat_id})
    if not chat.get("ok"):
        print("Chat ID non valido:", chat.get("description", "errore sconosciuto"))
        return 1
    chat_title = chat.get("result", {}).get("title") or chat.get("result", {}).get("first_name") or chat_id
    print(f"Chat verificata: {chat_title} ({chat_id})")

    base_dir = str(existing.get("base_dir") or DEFAULT_BASE_DIR).strip() or DEFAULT_BASE_DIR
    candidate = input(f"Cartella dati/evidenze [{base_dir}] (Invio per confermare): ").strip()
    if candidate:
        base_dir = candidate
    ensure_dir(base_dir)
    probe = os.path.join(base_dir, f".write_test_{os.getpid()}")
    try:
        with open(probe, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe)
    except Exception as exc:
        print(f"Cartella non scrivibile ({base_dir}): {exc}")
        return 1

    config = {"bot_token": token, "chat_id": chat_id, "base_dir": base_dir}
    if "auto_webcam" in existing:
        config["auto_webcam"] = existing["auto_webcam"]
    tmp = CONFIG_PATH + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(config, f, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception as exc:
        print("Impossibile salvare config.json:", exc)
        return 1

    print(f"Configurazione salvata in: {CONFIG_PATH}")
    print("Prossimi passi:")
    print("  1) setup_tasks.ps1 da PowerShell come amministratore (se non l'hai già fatto)")
    print("  2) python doctor.py            (diagnostica completa)")
    print("  3) python doctor.py --send-test (invia un messaggio di prova su Telegram)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
