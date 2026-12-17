#!/usr/bin/env python3
"""Diagnostica HostSOC: verifica dipendenze, configurazione, Telegram, webcam, task e audit.

Uso:
    python doctor.py
    python doctor.py --send-test
"""

import ctypes
import importlib.util
import os
import subprocess
import sys
import time

from soc_common import (BASE_DIR, CONFIG_PATH, api_url, ensure_dir, load_config,
                        response_json, send_text, tg_get, tg_post)

NO_WINDOW = 0x08000000
RESULTS = []


def check(name, ok, detail="", warn=False):
    status = "OK  " if ok else ("WARN" if warn else "FAIL")
    RESULTS.append((status, name, detail))
    line = f"[{status}] {name}"
    if detail:
        line += f" - {detail}"
    print(line)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def run_cmd(args, timeout=10):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as exc:
        return -1, str(exc)


def main():
    send_test = "--send-test" in sys.argv
    print("=== HostSOC - diagnostica ===")
    print(f"Cartella progetto: {BASE_DIR}")
    admin = is_admin()
    print(f"Privilegi amministratore: {'SI' if admin else 'NO (alcune verifiche richiedono PowerShell come admin)'}")
    print()

    # 1. Python e dipendenze
    check("Python", sys.version_info >= (3, 9), sys.version.split()[0])
    for mod, pip_name in [("cv2", "opencv-contrib-python"), ("numpy", "numpy"), ("psutil", "psutil"),
                          ("requests", "requests"), ("PIL", "pillow"), ("sounddevice", "sounddevice"),
                          ("scipy", "scipy")]:
        found = importlib.util.find_spec(mod) is not None
        check(f"Pacchetto {pip_name}", found, "" if found else f"installa con: pip install {pip_name}")
    try:
        import cv2
        cv2_ok = hasattr(cv2, "face") and hasattr(cv2.face, "LBPHFaceRecognizer_create")
        check("OpenCV contrib (modulo face/LBPH)", cv2_ok, f"cv2 {cv2.__version__}" if cv2_ok else "serve opencv-contrib-python")
    except Exception as exc:
        check("OpenCV contrib (modulo face/LBPH)", False, str(exc))

    # 2. Configurazione
    token, chat_id, work_dir = load_config()
    check("config.json presente", os.path.exists(CONFIG_PATH), CONFIG_PATH if os.path.exists(CONFIG_PATH) else "esegui: python setup_config.py")
    check("Token Telegram configurato", bool(token))
    check("Chat ID configurato", bool(chat_id))
    check("Cartella dati", ensure_dir(work_dir) and os.path.isdir(work_dir), work_dir)

    # 3. Telegram
    if token:
        r = tg_get(token, "getMe", timeout=8)
        body = response_json(r)
        if body.get("ok"):
            check("Token Telegram valido (getMe)", True, "@" + str(body.get("result", {}).get("username", "")))
        else:
            check("Token Telegram valido (getMe)", False, body.get("description", "rete non raggiungibile"))
        if chat_id:
            r = tg_get(token, "getChat", params={"chat_id": chat_id}, timeout=8)
            body = response_json(r)
            if body.get("ok"):
                title = body.get("result", {}).get("title") or body.get("result", {}).get("first_name") or chat_id
                check("Chat Telegram valida (getChat)", True, str(title))
            else:
                check("Chat Telegram valida (getChat)", False, body.get("description", "errore"))
    if token and chat_id and send_test:
        r = tg_post(token, "sendMessage", data={"chat_id": chat_id, "text": "HostSOC: messaggio di prova dalla diagnostica."}, timeout=10, retries=1)
        check("Invio messaggio di prova", response_json(r).get("ok", False) if r is not None else False,
              "controlla Telegram" if r is None else str(response_json(r).get("description", "")))
    else:
        r = None
        try:
            import requests
            requests.get("https://api.telegram.org", timeout=6)
            net_ok = True
        except Exception:
            net_ok = False
        check("Raggiungibilità api.telegram.org", net_ok, "" if net_ok else "controlla connessione/proxy")

    # 4. Webcam e modello volto
    try:
        import cv2
        frame = None
        shape = ""
        for idx in (0, 1):
            cap = cv2.VideoCapture(idx, cv2.CAP_DSHOW)
            if cap.isOpened():
                for _ in range(6):
                    ret, f = cap.read()
                    if ret and f is not None:
                        frame = f
                        shape = f"{f.shape[1]}x{f.shape[0]}"
                cap.release()
                if frame is not None:
                    break
            else:
                cap.release()
        check("Webcam", frame is not None, f"frame {shape}" if frame is not None else "nessun frame da indice 0/1")
    except Exception as exc:
        check("Webcam", False, str(exc))
    model_path = os.path.join(work_dir, "owner_face.yml")
    check("Modello volto registrato", os.path.exists(model_path),
          model_path if os.path.exists(model_path) else "manca: invia /volto al bot per registrarlo")
    try:
        import sounddevice as sd
        inputs = [d["name"] for d in sd.query_devices() if d.get("max_input_channels", 0) > 0]
        check("Microfono", bool(inputs), inputs[0] if inputs else "nessun dispositivo di input")
    except Exception as exc:
        check("Microfono", False, str(exc))

    # 5. Task Scheduler
    tasks = ["HostSOC_Control", "HostSOC_Intrusion", "HostSOC_Unlock", "HostSOC_Lock",
             "HostSOC_Boot", "HostSOC_Power", "HostSOC_USB"]
    missing = []
    denied = []
    for t in tasks:
        code, out = run_cmd(["schtasks", "/Query", "/TN", t])
        if code != 0:
            low = out.lower()
            if "accesso negato" in low or "access is denied" in low or "access denied" in low:
                denied.append(t)
            else:
                missing.append(t)
    if missing:
        check("Task pianificati HostSOC", False,
              "mancano: " + ", ".join(missing) + " (esegui setup_tasks.ps1 come admin)")
    elif denied:
        check("Task pianificati HostSOC", False,
              "presenti ma non verificabili senza privilegi di amministratore (rilancia doctor da PowerShell admin)",
              warn=True)
    else:
        check("Task pianificati HostSOC", True, f"{len(tasks)}/{len(tasks)} presenti")

    # 6. Criteri di audit
    audit_guids = ["{0CCE9215-69AE-11D9-BED3-505054503030}", "{0CCE923F-69AE-11D9-BED3-505054503030}",
                   "{0CCE9248-69AE-11D9-BED3-505054503030}"]
    if admin:
        lines = []
        for guid in audit_guids:
            code, out = run_cmd(["auditpol", "/get", f"/subcategory:{guid}"])
            lines.append("ok" if code == 0 and "No Auditing" not in out and "Nessun controllo" not in out else "da attivare")
        check("Criteri di audit", all(x == "ok" for x in lines), ", ".join(lines))
    else:
        code, out = run_cmd(["auditpol", "/get", f"/subcategory:{audit_guids[0]}"])
        if code == 0:
            ok = "No Auditing" not in out and "Nessun controllo" not in out
            check("Criterio audit Logon", ok)
        else:
            check("Criteri di audit", False, "non verificabili senza privilegi di amministratore", warn=True)

    # 7. Log USB operativo
    code, out = run_cmd(["wevtutil", "gl", "Microsoft-Windows-DriverFrameworks-UserMode/Operational"])
    enabled = code == 0 and "enabled: true" in out.lower()
    check("Log USB (DriverFrameworks-UserMode/Operational)", enabled,
          "" if enabled else "disabilitato: viene attivato da setup_tasks.ps1")

    # 8. Stato runtime
    try:
        import psutil
        running = any("control.py" in " ".join(p.info.get("cmdline") or []) for p in psutil.process_iter(["cmdline"]))
        check("Agente control.py in esecuzione", running, "" if running else "parte al prossimo accesso o con l'attività HostSOC_Control", warn=True)
    except Exception:
        pass
    outbox = os.path.join(work_dir, "outbox")
    pending = len([n for n in os.listdir(outbox) if n.endswith(".json")]) if os.path.isdir(outbox) else 0
    check("Coda offline", pending == 0, "vuota" if pending == 0 else f"{pending} messaggi in attesa")

    fails = [r for r in RESULTS if r[0] == "FAIL"]
    warns = [r for r in RESULTS if r[0] == "WARN"]
    print()
    print(f"Risultato: {len(RESULTS) - len(fails) - len(warns)} OK, {len(warns)} avvisi, {len(fails)} errori")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
