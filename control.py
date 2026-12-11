import os
import sys
import time
import json
import socket
import ctypes
import urllib.parse
import datetime
import threading
import subprocess
import cv2
import numpy as np
import psutil
import requests
import sounddevice as sd
from scipy.io.wavfile import write as wav_write
from PIL import ImageGrab

_LOCK_SOCK = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
try:
    _LOCK_SOCK.bind(("127.0.0.1", 47291))
except OSError:
    sys.exit(0)

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config.json")

def load_config():
    cfg = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                cfg = json.load(f)
        except Exception:
            pass
    token = os.environ.get("TG_BOT_TOKEN") or cfg.get("bot_token", "")
    chat_id = str(os.environ.get("TG_CHAT_ID") or cfg.get("chat_id", ""))
    work_dir = cfg.get("base_dir") or BASE_DIR
    return token, chat_id, work_dir

TOKEN, CHAT_ID, WORK_DIR = load_config()
API = f"https://api.telegram.org/bot{TOKEN}"
USER_HOME = os.path.expanduser("~")
INBOX_DIR = os.path.join(WORK_DIR, "Inbox")
os.makedirs(INBOX_DIR, exist_ok=True)

MODEL_PATH = os.path.join(WORK_DIR, "owner_face.yml")
LAST_SESS = os.path.join(WORK_DIR, "last_session.txt")
TMP_PHOTO = os.path.join(WORK_DIR, "cmd_cam.jpg")
TMP_VIDEO = os.path.join(WORK_DIR, "cmd_vid.mp4")
TMP_SCREEN = os.path.join(WORK_DIR, "cmd_scr.png")
TMP_AUDIO = os.path.join(WORK_DIR, "cmd_mic.wav")
PYW_EXE = sys.executable
NO_WINDOW = 0x08000000
LAST_SEARCH = []
SESSION = requests.Session()

HELP_TEXT = (
    "HOST SECURITY MONITOR — PANNELLO COMANDI\n\n"
    "SICUREZZA & SENSORI:\n"
    "/volto - Registra profilo facciale locale\n"
    "/foto - Scatto webcam frontale\n"
    "/video [sec] - Clip video MP4 dalla webcam\n"
    "/screen - Screenshot immediato\n"
    "/mic [sec] - Registra audio microfono\n"
    "/popupmes [testo] - Avviso ATTENZIONE! in primo piano\n"
    "/blocca - Blocca subito la sessione Windows\n\n"
    "FINESTRE & BROWSER:\n"
    "/appaperte - Elenco finestre attive\n"
    "/chiudi <nome> - Termina applicazione\n"
    "/cercaweb <query o url> - Apre browser con ricerca o link\n\n"
    "SISTEMA, FILE & RETE:\n"
    "/stato - CPU, RAM, rete e stato sistema\n"
    "/scrivi <file.txt> | <testo> - Salva nota sul Desktop\n"
    "/cerca <nome> - Cerca file nelle cartelle utente\n"
    "/ultima_sessione - Mostra ultimo riepilogo sessione\n"
    "/ping - Latenza Internet in ms\n"
    "/dispositivi - Host rilevati nella tabella ARP locale\n"
    "/isola | /ripristina - Quarantena rete via Windows Firewall\n"
    "/spegni - Salva riepilogo e spegne la macchina\n"
    "/pulisci - Rimuove messaggi recenti in chat"
)

def send_msg(text, reply_markup=None):
    try:
        chunks = [text[i:i+4000] for i in range(0, len(text), 4000)] or [""]
        for idx, chunk in enumerate(chunks):
            data = {"chat_id": CHAT_ID, "text": chunk}
            if reply_markup and idx == len(chunks) - 1:
                data["reply_markup"] = json.dumps(reply_markup)
            SESSION.post(f"{API}/sendMessage", data=data, timeout=5)
    except Exception:
        pass

def send_photo(path, caption):
    try:
        with open(path, "rb") as f:
            SESSION.post(f"{API}/sendPhoto", data={"chat_id": CHAT_ID, "caption": caption}, files={"photo": f}, timeout=15)
    except Exception as e:
        send_msg(f"Errore invio foto: {e}")
    finally:
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass

def handle_volto():
    send_msg("Calibrazione volto in corso (guarda la webcam per 3 secondi)...")
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        send_msg("Webcam non disponibile.")
        return
    samples = []
    try:
        for _ in range(6):
            cap.read()
        t0 = time.time()
        while len(samples) < 25 and time.time() - t0 < 8:
            ret, frame = cap.read()
            if not ret or frame is None:
                continue
            gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(70, 70))
            for (x, y, w, h) in faces:
                samples.append(cv2.resize(gray[y:y+h, x:x+w], (200, 200)))
            time.sleep(0.08)
    finally:
        cap.release()
    if len(samples) < 6:
        send_msg("Volto non rilevato chiaramente. Riprova /volto in condizioni di luce migliori.")
        return
    rec = cv2.face.LBPHFaceRecognizer_create()
    rec.train(samples, np.ones(len(samples), dtype=np.int32))
    rec.save(MODEL_PATH)
    send_msg(f"Profilo facciale salvato ({len(samples)} campioni).")

def handle_appaperte():
    EnumWindows = ctypes.windll.user32.EnumWindows
    EnumWindowsProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int))
    GetWindowText = ctypes.windll.user32.GetWindowTextW
    GetWindowTextLength = ctypes.windll.user32.GetWindowTextLengthW
    IsWindowVisible = ctypes.windll.user32.IsWindowVisible
    GetWindowThreadProcessId = ctypes.windll.user32.GetWindowThreadProcessId

    ignore_titles = {"Program Manager", "Impostazioni", "Settings", "Microsoft Text Input Application"}
    apps = []

    def foreach_window(hwnd, lParam):
        if IsWindowVisible(hwnd):
            length = GetWindowTextLength(hwnd)
            if length > 0:
                buff = ctypes.create_unicode_buffer(length + 1)
                GetWindowText(hwnd, buff, length + 1)
                title = buff.value.strip()
                if title and title not in ignore_titles:
                    pid = ctypes.c_ulong()
                    GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                    try:
                        pname = psutil.Process(pid.value).name().replace(".exe", "")
                    except Exception:
                        pname = "app"
                    if len(title) > 55:
                        title = title[:52] + "..."
                    apps.append(f"{len(apps)+1}. [{pname}] {title}")
        return True

    EnumWindows(EnumWindowsProc(foreach_window), 0)
    send_msg("APPLICAZIONI APERTE:\n\n" + ("\n".join(apps) if apps else "Nessuna finestra visibile."))

def handle_chiudi(raw_text):
    parts = raw_text.split(" ", 1)
    if len(parts) < 2 or not parts[1].strip():
        send_msg("Uso: /chiudi <nome_processo>")
        return
    target = parts[1].strip().replace(".exe", "").lower()
    killed = 0
    for p in psutil.process_iter(["name"]):
        try:
            if p.info["name"] and target in p.info["name"].lower():
                p.terminate()
                killed += 1
        except Exception:
            pass
    send_msg(f"Terminati {killed} processi per '{target}'." if killed else f"Nessun processo trovato per '{target}'.")

def handle_cercaweb(raw_text):
    parts = raw_text.split(" ", 1)
    if len(parts) < 2 or not parts[1].strip():
        send_msg("Uso: /cercaweb <ricerca o url>")
        return
    q = parts[1].strip()
    if q.startswith(("http://", "https://")):
        url = q
    elif "." in q and " " not in q:
        url = "https://" + q
    else:
        url = "https://www.google.com/search?q=" + urllib.parse.quote_plus(q)
    try:
        os.startfile(url)
        send_msg(f"Aperto nel browser: {url}")
    except Exception as e:
        send_msg(f"Errore apertura browser: {e}")

def handle_stato():
    cpu = psutil.cpu_percent(interval=0.1)
    ram = psutil.virtual_memory().percent
    bat = psutil.sensors_battery()
    bat_s = f"{bat.percent}% ({'In carica' if bat.power_plugged else 'A batteria'})" if bat else "Alimentazione rete"
    face_ok = "Attivo" if os.path.exists(MODEL_PATH) else "Non registrato"
    send_msg(f"STATO SISTEMA\nEnergia: {bat_s}\nCPU: {cpu}% | RAM: {ram}%\nProfilo volto: {face_ok}")

def handle_foto():
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        send_msg("Webcam non disponibile.")
        return
    frame = None
    try:
        for _ in range(5):
            ret, f = cap.read()
            if ret and f is not None:
                frame = f
    finally:
        cap.release()
    if frame is not None:
        cv2.imwrite(TMP_PHOTO, frame)
        send_photo(TMP_PHOTO, f"Webcam ({datetime.datetime.now().strftime('%H:%M:%S')})")

def handle_video(raw_text):
    parts = raw_text.split()
    sec = max(2, min(15, int(parts[1]))) if len(parts) > 1 and parts[1].isdigit() else 5
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        send_msg("Webcam non disponibile.")
        return
    send_msg(f"Registrazione clip ({sec}s)...")
    frames = []
    w, h, elapsed = 640, 480, sec
    try:
        for _ in range(4):
            cap.read()
        w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)) or 640
        h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)) or 480
        t0 = time.time()
        while time.time() - t0 < sec:
            ret, f = cap.read()
            if ret and f is not None:
                frames.append(f)
            time.sleep(0.03)
        elapsed = max(0.5, time.time() - t0)
    finally:
        cap.release()
    if len(frames) < 2:
        send_msg("Clip non acquisita.")
        return
    fps = max(5.0, min(30.0, len(frames) / elapsed))
    out = cv2.VideoWriter(TMP_VIDEO, cv2.VideoWriter_fourcc(*'mp4v'), fps, (w, h))
    try:
        for f in frames:
            out.write(f)
    finally:
        out.release()
    try:
        with open(TMP_VIDEO, "rb") as vf:
            SESSION.post(
                f"{API}/sendVideo",
                data={"chat_id": CHAT_ID, "caption": f"Video ({sec}s)", "width": w, "height": h, "supports_streaming": True},
                files={"video": ("clip.mp4", vf, "video/mp4")},
                timeout=45
            )
    finally:
        if os.path.exists(TMP_VIDEO):
            try:
                os.remove(TMP_VIDEO)
            except Exception:
                pass

def handle_screen():
    try:
        ImageGrab.grab().save(TMP_SCREEN, "PNG")
        send_photo(TMP_SCREEN, f"Screenshot ({datetime.datetime.now().strftime('%H:%M:%S')})")
    except Exception as e:
        send_msg(f"Errore screenshot: {e}")

def handle_mic(raw_text):
    parts = raw_text.split()
    sec = max(1, min(45, int(parts[1]))) if len(parts) > 1 and parts[1].isdigit() else 8
    send_msg(f"Registrazione audio ({sec}s)...")
    fs = 16000
    rec = sd.rec(int(sec * fs), samplerate=fs, channels=1, dtype='int16')
    sd.wait()
    wav_write(TMP_AUDIO, fs, rec)
    try:
        with open(TMP_AUDIO, "rb") as af:
            SESSION.post(f"{API}/sendAudio", data={"chat_id": CHAT_ID, "caption": f"Audio ({sec}s)"}, files={"audio": af}, timeout=30)
    finally:
        if os.path.exists(TMP_AUDIO):
            try:
                os.remove(TMP_AUDIO)
            except Exception:
                pass

def handle_popupmes(raw_text):
    parts = raw_text.split(" ", 1)
    msg_txt = parts[1].strip() if len(parts) > 1 and parts[1].strip() else "Avviso di sicurezza"
    send_msg(f"Pop-up inviato in primo piano: \"{msg_txt}\"")
    u32, k32 = ctypes.windll.user32, ctypes.windll.kernel32
    fg = u32.GetForegroundWindow()
    fg_tid = u32.GetWindowThreadProcessId(fg, None) if fg else 0
    cur_tid = k32.GetCurrentThreadId()
    if fg_tid and fg_tid != cur_tid:
        u32.AttachThreadInput(cur_tid, fg_tid, True)
    u32.MessageBoxW(0, msg_txt, "ATTENZIONE!", 0x30 | 0x1000 | 0x10000 | 0x40000)
    if fg_tid and fg_tid != cur_tid:
        u32.AttachThreadInput(cur_tid, fg_tid, False)

def handle_scrivi(raw_text):
    parts = raw_text.split(" ", 1)
    if len(parts) < 2 or "|" not in parts[1]:
        send_msg("Formato: /scrivi nomefile.txt | Contenuto")
        return
    fname, content = [x.strip() for x in parts[1].split("|", 1)]
    safe_name = os.path.basename(fname) or "nota.txt"
    if "." not in safe_name:
        safe_name += ".txt"
    desk = os.path.join(USER_HOME, "Desktop")
    dest = os.path.join(desk if os.path.isdir(desk) else INBOX_DIR, safe_name)
    try:
        with open(dest, "w", encoding="utf-8") as f:
            f.write(content + "\n")
        send_msg(f"Nota salvata: {dest}")
    except Exception as e:
        send_msg(f"Errore scrittura: {e}")

def handle_cerca(raw_text):
    global LAST_SEARCH
    parts = raw_text.split(" ", 1)
    if len(parts) < 2 or not parts[1].strip():
        send_msg("Uso: /cerca <nome_file>")
        return
    q = parts[1].strip().lower()
    matches = []
    for label, folder in [("Desktop", "Desktop"), ("Documenti", "Documents"), ("Download", "Downloads")]:
        root_p = os.path.join(USER_HOME, folder)
        if not os.path.exists(root_p):
            continue
        for r, dirs, files in os.walk(root_p):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in files:
                if q in fn.lower() and not fn.startswith("~$"):
                    fp = os.path.join(r, fn)
                    try:
                        matches.append((os.path.getmtime(fp), fp, fn, label, os.path.getsize(fp)))
                    except Exception:
                        pass
    matches.sort(key=lambda x: x[0], reverse=True)
    top = matches[:8]
    LAST_SEARCH = [m[1] for m in top]
    if not top:
        send_msg(f"Nessun file trovato per \"{parts[1].strip()}\".")
        return
    lines, btns = [f"Trovati {len(top)} file:\n"], []
    for i, (mt, fp, fn, lbl, sz) in enumerate(top, 1):
        lines.append(f"{i}. {fn} ({lbl} - {round(sz/1024, 1)} KB)")
        btns.append([{"text": f"Scarica {i}. {fn[:22]}", "callback_data": f"dl_{i-1}"}])
    send_msg("\n".join(lines), reply_markup={"inline_keyboard": btns})

def handle_ping():
    out = subprocess.check_output(["ping", "-n", "3", "-w", "1000", "1.1.1.1"], text=True, timeout=6, creationflags=NO_WINDOW)
    times = []
    for l in out.splitlines():
        if "ms" in l and ("TTL=" in l or "ttl=" in l):
            for t in l.split():
                if "=" in t and t.lower().startswith(("durata=", "time=")):
                    v = "".join(c for c in t.split("=")[1] if c.isdigit())
                    if v:
                        times.append(int(v))
    send_msg(f"PING (1.1.1.1): {round(sum(times)/len(times), 1)} ms" if times else "PING: Timeout / Offline")

def handle_dispositivi():
    out = subprocess.check_output(["arp", "-a"], text=True, timeout=6, creationflags=NO_WINDOW)
    devs = [
        f"- {l.split()[0]} ({l.split()[1].upper()})"
        for l in out.splitlines()
        if len(l.split()) >= 3 and l.split()[2] == "dynamic" and not l.split()[0].startswith(("224.", "239."))
    ]
    send_msg("HOST SULLA RETE LOCALE (ARP):\n\n" + ("\n".join(devs) if devs else "Nessuno rilevato"))

def handle_isola():
    ps = (
        "New-NetFirewallRule -DisplayName 'HostSOC_DNS' -Direction Outbound -Protocol UDP -RemotePort 53 -Action Allow -ErrorAction SilentlyContinue; "
        f"New-NetFirewallRule -DisplayName 'HostSOC_TG' -Direction Outbound -Protocol TCP -RemotePort 443 -Program '{PYW_EXE}' -Action Allow -ErrorAction SilentlyContinue; "
        "Set-NetFirewallProfile -Profile Domain,Public,Private -DefaultOutboundAction Block"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=NO_WINDOW)
    send_msg("WORKSTATION ISOLATA DALLA RETE (solo canale API attivo). Usa /ripristina per riaprire.")

def handle_ripristina():
    ps = "Set-NetFirewallProfile -Profile Domain,Public,Private -DefaultOutboundAction Allow; Remove-NetFirewallRule -DisplayName 'HostSOC_DNS','HostSOC_TG' -ErrorAction SilentlyContinue"
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], creationflags=NO_WINDOW)
    send_msg("TRAFFICO DI RETE RIPRISTINATO.")

def handle_spegni():
    send_msg("Salvataggio riepilogo sessione e spegnimento...")
    subprocess.run([PYW_EXE, os.path.join(BASE_DIR, "monitor.py"), "shutdown"], timeout=15, creationflags=NO_WINDOW)
    subprocess.Popen(["shutdown", "/s", "/t", "5"], creationflags=NO_WINDOW)

def handle_pulisci(last_id):
    streak = 0
    for mid in range(last_id, max(0, last_id - 200), -1):
        try:
            r = SESSION.post(f"{API}/deleteMessage", data={"chat_id": CHAT_ID, "message_id": mid}, timeout=2).json()
            if r.get("ok"):
                streak = 0
            else:
                streak += 1
                if streak >= 15:
                    break
        except Exception:
            break

def dispatch_command(raw, mid):
    t = raw.lower()
    if t in ("/listacomandi", "/start", "/help"):
        send_msg(HELP_TEXT)
    elif t == "/volto":
        handle_volto()
    elif t == "/appaperte":
        handle_appaperte()
    elif t.startswith("/chiudi"):
        handle_chiudi(raw)
    elif t.startswith("/cercaweb"):
        handle_cercaweb(raw)
    elif t == "/stato":
        handle_stato()
    elif t == "/foto":
        handle_foto()
    elif t.startswith("/video"):
        handle_video(raw)
    elif t == "/screen":
        handle_screen()
    elif t.startswith("/mic"):
        handle_mic(raw)
    elif t.startswith("/popupmes"):
        handle_popupmes(raw)
    elif t == "/blocca":
        send_msg("Sessione bloccata.")
        ctypes.windll.user32.LockWorkStation()
    elif t.startswith("/scrivi"):
        handle_scrivi(raw)
    elif t.startswith("/cerca"):
        handle_cerca(raw)
    elif t == "/ping":
        handle_ping()
    elif t == "/dispositivi":
        handle_dispositivi()
    elif t == "/ultima_sessione":
        send_msg(open(LAST_SESS, encoding="utf-8").read() if os.path.exists(LAST_SESS) else "Nessun riepilogo salvato.")
    elif t == "/isola":
        handle_isola()
    elif t == "/ripristina":
        handle_ripristina()
    elif t == "/spegni":
        handle_spegni()
    elif t == "/pulisci":
        handle_pulisci(mid)

def main():
    if not TOKEN or not CHAT_ID:
        sys.exit(1)
    offset = None
    try:
        r = SESSION.get(f"{API}/getUpdates", params={"timeout": 0}, timeout=4).json()
        if r.get("result"):
            offset = r["result"][-1]["update_id"] + 1
    except Exception:
        pass

    poll_sess = requests.Session()
    while True:
        try:
            params = {"timeout": 5, "allowed_updates": '["message","callback_query"]'}
            if offset is not None:
                params["offset"] = offset
            resp = poll_sess.get(f"{API}/getUpdates", params=params, timeout=8).json()
            for upd in resp.get("result", []):
                offset = upd["update_id"] + 1
                if "callback_query" in upd:
                    cb = upd["callback_query"]
                    threading.Thread(
                        target=lambda c=cb: SESSION.post(f"{API}/answerCallbackQuery", data={"callback_query_id": c["id"]}, timeout=4),
                        daemon=True
                    ).start()
                    if str(cb.get("from", {}).get("id", "")) == CHAT_ID and cb.get("data", "").startswith("dl_"):
                        idx = int(cb["data"].split("_")[1])
                        if 0 <= idx < len(LAST_SEARCH) and os.path.isfile(LAST_SEARCH[idx]):
                            def _send_doc(fp=LAST_SEARCH[idx]):
                                with open(fp, "rb") as f:
                                    SESSION.post(f"{API}/sendDocument", data={"chat_id": CHAT_ID}, files={"document": f}, timeout=45)
                            threading.Thread(target=_send_doc, daemon=True).start()
                    continue

                msg = upd.get("message", {})
                if str(msg.get("chat", {}).get("id", "")) != CHAT_ID:
                    continue
                if "document" in msg or "photo" in msg:
                    def _save_file(m=msg):
                        fid = m["document"]["file_id"] if "document" in m else m["photo"][-1]["file_id"]
                        fn = m.get("document", {}).get("file_name", f"file_{int(time.time())}.jpg")
                        fp = SESSION.get(f"{API}/getFile", params={"file_id": fid}, timeout=10).json()["result"]["file_path"]
                        data = SESSION.get(f"https://api.telegram.org/file/bot{TOKEN}/{fp}", timeout=30).content
                        dest = os.path.join(INBOX_DIR, fn)
                        with open(dest, "wb") as f:
                            f.write(data)
                        send_msg(f"File salvato in: {dest}")
                    threading.Thread(target=_save_file, daemon=True).start()
                    continue

                mid = msg.get("message_id", 0)
                raw = msg.get("text", "").strip()
                if raw:
                    threading.Thread(target=dispatch_command, args=(raw, mid), daemon=True).start()
        except Exception:
            time.sleep(0.3)

if __name__ == "__main__":
    main()
