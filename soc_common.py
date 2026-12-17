"""Funzioni condivise tra monitor.py e control.py (config, log, invio Telegram con retry e coda offline)."""

import json
import os
import random
import time
import traceback

import requests

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")
DEFAULT_BASE_DIR = r"C:\HostSOC"

# Rete: un solo Session condiviso per processo per riusare le connessioni.
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "HostSOC/2.0"})

MAX_TEXT = 4000


def _clean_value(value):
    v = str(value or "").strip()
    if not v or v.upper().startswith(("YOUR_", "<", "INSERISCI")):
        return ""
    return v


def _load_config_dict():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f) or {}
        except Exception:
            cfg = {}
    return cfg


def _as_bool(value, default=True):
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in ("", "0", "false", "no", "off")
    return bool(value)


def auto_webcam_enabled():
    """True se i controlli automatici (sblocco, accesso fallito) possono aprire la webcam."""
    env = _clean_value(os.environ.get("HOSTSOC_AUTO_WEBCAM"))
    if env:
        return _as_bool(env, True)
    return _as_bool(_load_config_dict().get("auto_webcam"), True)


def load_config():
    """Restituisce (token, chat_id, work_dir). Token/chat vuoti se non configurati."""
    cfg = _load_config_dict()
    token = _clean_value(os.environ.get("TG_BOT_TOKEN") or cfg.get("bot_token"))
    chat_id = _clean_value(os.environ.get("TG_CHAT_ID") or cfg.get("chat_id"))
    work_dir = str(cfg.get("base_dir") or DEFAULT_BASE_DIR).strip() or DEFAULT_BASE_DIR
    return token, chat_id, work_dir


def ensure_dir(path):
    try:
        os.makedirs(path, exist_ok=True)
    except Exception:
        pass
    return path


def log(work_dir, component, message):
    """Log su file (pythonw non ha console). Ruota a 2 MB."""
    try:
        ensure_dir(work_dir)
        path = os.path.join(work_dir, f"{component}.log")
        if os.path.exists(path) and os.path.getsize(path) > 2 * 1024 * 1024:
            try:
                os.replace(path, path + ".1")
            except Exception:
                pass
        line = time.strftime("%Y-%m-%d %H:%M:%S") + " | " + str(message).replace("\r", " ").replace("\n", " / ")
        with open(path, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def log_exc(work_dir, component, context=""):
    tb = traceback.format_exc().strip().replace("\r", " ").replace("\n", " | ")
    log(work_dir, component, f"ERRORE {context}: {tb}")


def api_url(token, method):
    return f"https://api.telegram.org/bot{token}/{method}"


def tg_post(token, method, data=None, files=None, timeout=10, retries=3, backoff=(0.8, 1.8, 3.5)):
    """POST verso l'API Telegram con retry. Ritorna requests.Response oppure None."""
    url = api_url(token, method)
    for attempt in range(max(1, retries)):
        try:
            r = SESSION.post(url, data=data, files=files, timeout=timeout)
            if r.status_code < 500:
                return r
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(backoff[min(attempt, len(backoff) - 1)])
    return None


def tg_get(token, method, params=None, timeout=10, retries=2):
    url = api_url(token, method)
    for attempt in range(max(1, retries)):
        try:
            r = SESSION.get(url, params=params, timeout=timeout)
            if r.status_code < 500:
                return r
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(0.8)
    return None


def response_ok(resp):
    if resp is None:
        return False
    try:
        body = resp.json()
        if isinstance(body, dict) and "ok" in body:
            return bool(body["ok"])
    except Exception:
        pass
    return resp.status_code == 200


def response_json(resp):
    if resp is None:
        return {}
    try:
        body = resp.json()
        return body if isinstance(body, dict) else {}
    except Exception:
        return {}


# ----------------------------- coda offline -----------------------------

def _outbox_dir(work_dir):
    d = os.path.join(work_dir, "outbox")
    ensure_dir(d)
    return d


def spool_message(work_dir, text, reply_markup=None):
    """Salva un messaggio non recapitato; verrà reinviato da flush_outbox()."""
    try:
        d = _outbox_dir(work_dir)
        item = {"text": text, "reply_markup": reply_markup, "ts": time.time(), "attempts": 0}
        name = f"{int(time.time() * 1000)}-{os.getpid()}-{random.randint(1000, 9999)}.json"
        tmp = os.path.join(d, name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(item, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(d, name))
        return True
    except Exception:
        return False


def outbox_pending(work_dir):
    try:
        d = os.path.join(work_dir, "outbox")
        return len([n for n in os.listdir(d) if n.endswith(".json")])
    except Exception:
        return 0


def flush_outbox(token, chat_id, work_dir, max_age_days=3, max_attempts=6):
    """Tenta di inviare i messaggi in coda. Ritorna quanti ne ha consegnati."""
    if not token or not chat_id:
        return 0
    d = _outbox_dir(work_dir)
    try:
        names = sorted(n for n in os.listdir(d) if n.endswith(".json"))
    except Exception:
        return 0
    now = time.time()
    sent = 0
    for name in names:
        path = os.path.join(d, name)
        try:
            with open(path, "r", encoding="utf-8") as f:
                item = json.load(f)
        except Exception:
            try:
                os.remove(path)
            except Exception:
                pass
            continue
        if now - float(item.get("ts", 0)) > max_age_days * 86400:
            try:
                os.remove(path)
            except Exception:
                pass
            continue
        data = {"chat_id": chat_id, "text": item.get("text", "")}
        if item.get("reply_markup"):
            data["reply_markup"] = json.dumps(item["reply_markup"], ensure_ascii=False)
        resp = tg_post(token, "sendMessage", data=data, timeout=8, retries=1)
        if response_ok(resp):
            sent += 1
            try:
                os.remove(path)
            except Exception:
                pass
            continue
        item["attempts"] = int(item.get("attempts", 0)) + 1
        if item["attempts"] >= max_attempts:
            log(work_dir, "telegram", f"Messaggio in coda scartato dopo {item['attempts']} tentativi")
            try:
                os.remove(path)
            except Exception:
                pass
        else:
            try:
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump(item, f, ensure_ascii=False)
                os.replace(tmp, path)
            except Exception:
                pass
        # Probabile problema di rete: non martellare, si riprova al prossimo giro.
        break
    return sent


def send_text(token, chat_id, work_dir, text, spool_on_fail=True, timeout=8, retries=3):
    """Invia un messaggio (spezzato a 4000 caratteri) con retry; se fallisce lo mette in coda."""
    if not token or not chat_id:
        return False
    chunks = [text[i:i + MAX_TEXT] for i in range(0, len(text), MAX_TEXT)] or [""]
    all_ok = True
    for chunk in chunks:
        resp = tg_post(token, "sendMessage", data={"chat_id": chat_id, "text": chunk}, timeout=timeout, retries=retries)
        if not response_ok(resp):
            all_ok = False
            if spool_on_fail:
                spool_message(work_dir, chunk)
    return all_ok


def send_file(token, chat_id, method, field, path, data=None, timeout=30, retries=3):
    """Invia un file (photo/document/video/audio) riaprendolo a ogni tentativo."""
    if not token or not chat_id:
        return None
    payload = {"chat_id": chat_id}
    if data:
        payload.update(data)
    for attempt in range(max(1, retries)):
        try:
            with open(path, "rb") as fh:
                resp = SESSION.post(api_url(token, method), data=payload,
                                    files={field: (os.path.basename(path), fh)}, timeout=timeout)
            if resp.status_code < 500:
                return resp
        except Exception:
            pass
        if attempt < retries - 1:
            time.sleep(1.0 + attempt * 1.5)
    return None
