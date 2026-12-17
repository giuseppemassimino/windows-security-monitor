import ctypes
import datetime
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse

import cv2
import numpy as np
import psutil
import sounddevice as sd
from PIL import ImageGrab
from scipy.io.wavfile import write as wav_write

from soc_common import (BASE_DIR, SESSION, api_url, ensure_dir, flush_outbox,
                        load_config, log, log_exc, outbox_pending, response_json,
                        response_ok, send_file, spool_message, tg_get, tg_post)

TOKEN, CHAT_ID, WORK_DIR = load_config()
ensure_dir(WORK_DIR)
INBOX_DIR = os.path.join(WORK_DIR, "Inbox")
ensure_dir(INBOX_DIR)

USER_HOME = os.path.expanduser("~")
MODEL_PATH = os.path.join(WORK_DIR, "owner_face.yml")
LAST_SESS = os.path.join(WORK_DIR, "last_session.txt")
PID = os.getpid()
TMP_PHOTO = os.path.join(WORK_DIR, f"cmd_cam_{PID}.jpg")
TMP_VIDEO = os.path.join(WORK_DIR, f"cmd_vid_{PID}.mp4")
TMP_SCREEN = os.path.join(WORK_DIR, f"cmd_scr_{PID}.png")
TMP_AUDIO = os.path.join(WORK_DIR, f"cmd_mic_{PID}.wav")
NO_WINDOW = 0x08000000
FACE_THRESHOLD = 82.0

LAST_SEARCH = []
LAST_SEARCH_LOCK = threading.Lock()
_MUTEX_HANDLE = None

PROTECTED_PROCESSES = {
    "system", "idle", "registry", "memory compression", "smss", "csrss", "wininit",
    "winlogon", "services", "lsass", "lsaiso", "lsm", "svchost", "dwm", "fontdrvhost",
    "msmpeng", "nissrv", "securityhealthservice", "securityhealthsystray", "wudfhost",
    "python", "pythonw", "conhost", "sihost",
}
WINDOWS_RESERVED = {
    "con", "prn", "aux", "nul", "com1", "com2", "com3", "com4", "com5", "com6", "com7",
    "com8", "com9", "lpt1", "lpt2", "lpt3", "lpt4", "lpt5", "lpt6", "lpt7", "lpt8", "lpt9",
}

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
    "/chiudi <nome> - Termina applicazione (nome esatto, processi critici protetti)\n"
    "/cercaweb <query o url> - Apre browser con ricerca o link\n\n"
    "SISTEMA, FILE & RETE:\n"
    "/stato - CPU, RAM, rete e stato sistema\n"
    "/scrivi <file.txt> | <testo> - Salva nota sul Desktop\n"
    "/cerca <nome> - Cerca file nelle cartelle utente\n"
    "/ultima_sessione - Mostra ultimo riepilogo sessione\n"
    "/ping - Latenza Internet in ms\n"
    "/dispositivi - Host rilevati nella tabella ARP locale\n"
    "/isola | /ripristina - Quarantena rete via Windows Firewall (richiede admin)\n"
    "/spegni - Salva riepilogo e spegne la macchina\n"
    "/pulisci - Rimuove messaggi recenti in chat"
)


def is_admin():
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except Exception:
        return False


def cleanup(path):
    if path and os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def send_msg(text, reply_markup=None):
    """Invia un messaggio Telegram; se non riesce lo mette nella coda offline."""
    if not TOKEN or not CHAT_ID:
        return
    chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
    for idx, chunk in enumerate(chunks):
        data = {"chat_id": CHAT_ID, "text": chunk}
        markup = reply_markup if idx == len(chunks) - 1 else None
        if markup:
            data["reply_markup"] = json.dumps(markup, ensure_ascii=False)
        resp = tg_post(TOKEN, "sendMessage", data=data, timeout=8, retries=3)
        if not response_ok(resp):
            spool_message(WORK_DIR, chunk, markup)


def send_photo(path, caption):
    try:
        resp = send_file(TOKEN, CHAT_ID, "sendPhoto", "photo", path,
                         data={"caption": caption}, timeout=25, retries=3)
        if not response_ok(resp):
            desc = response_json(resp).get("description") or "rete non disponibile"
            send_msg(f"Errore invio foto: {desc}")
    finally:
        cleanup(path)


def ps_quote(value):
    return "'" + str(value).replace("'", "''") + "'"


def run_ps(script, timeout=30):
    """Esegue uno script PowerShell temporaneo e ritorna (exit_code, output)."""
    path = os.path.join(WORK_DIR, f"cmd_fw_{os.getpid()}_{threading.get_ident()}.ps1")
    try:
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("$ErrorActionPreference = 'Stop'\n" + script)
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", path],
            capture_output=True, text=True, timeout=timeout, creationflags=NO_WINDOW
        )
        out = ((proc.stdout or "") + (proc.stderr or "")).strip()
        return proc.returncode, out
    except Exception as exc:
        return -1, str(exc)
    finally:
        cleanup(path)


def sanitize_filename(name, fallback):
    raw = str(name or "").replace("\\", "/").strip()
    fn = os.path.basename(raw).strip().strip(".")
    fn = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", fn)
    if not fn or fn in (".", ".."):
        return fallback
    if os.path.splitext(fn)[0].lower() in WINDOWS_RESERVED:
        fn = "_" + fn
    return fn[:180]


# ----------------------------- comandi -----------------------------

def handle_volto():
    send_msg("Calibrazione volto in corso (guarda la webcam per qualche secondo)...")
    cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    cap = None
    for idx in (0, 1):
        for backend in (cv2.CAP_DSHOW, cv2.CAP_ANY):
            c = cv2.VideoCapture(idx, backend)
            if c.isOpened():
                cap = c
                break
            c.release()
        if cap is not None:
            break
    if cap is None:
        log(WORK_DIR, "control", "volto: webcam non disponibile")
        send_msg("Webcam non disponibile.")
        return
    samples = []
    read = 0
    deadline = time.time() + 12
    try:
        while len(samples) < 30 and time.time() < deadline:
            ret, frame = cap.read()
            read += 1
            if not ret or frame is None:
                time.sleep(0.05)
                continue
            if read <= 8:
                # scarta i primi frame (spesso bui mentre la camera si assesta)
                time.sleep(0.03)
                continue
            gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=3, minSize=(60, 60))
            if len(faces) == 0:
                time.sleep(0.06)
                continue
            # un solo volto per frame: il più grande (evita di mescolare altre persone)
            x, y, w, h = max(faces, key=lambda r: r[2] * r[3])
            samples.append(cv2.resize(gray[y:y + h, x:x + w], (200, 200)))
            time.sleep(0.08)
    finally:
        cap.release()
    if len(samples) < 8:
        log(WORK_DIR, "control", f"volto: calibrazione fallita (campioni={len(samples)}, frame letti={read})")
        send_msg("Volto non rilevato chiaramente. Avvicinati alla webcam, migliora la luce e riprova /volto.")
        return
    tmp = MODEL_PATH + ".new.yml"
    try:
        rec = cv2.face.LBPHFaceRecognizer_create()
        rec.train(samples, np.ones(len(samples), dtype=np.int32))
        rec.save(tmp)
        # verifica il modello appena salvato prima di sostituire quello attivo
        check = cv2.face.LBPHFaceRecognizer_create()
        check.read(tmp)
        label, conf = check.predict(samples[0])
        if label != 1 or conf >= FACE_THRESHOLD:
            raise RuntimeError(f"modello non valido (label={label}, conf={round(float(conf), 1)})")
        os.replace(tmp, MODEL_PATH)
        log(WORK_DIR, "control", f"volto: profilo salvato ({len(samples)} campioni, verifica conf {round(float(conf), 1)}) in {MODEL_PATH}")
        send_msg(f"Profilo facciale salvato ({len(samples)} campioni).")
    except Exception:
        cleanup(tmp)
        log_exc(WORK_DIR, "control", "volto: salvataggio modello")
        send_msg("Salvataggio profilo facciale non riuscito. Dettagli in control.log.")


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
                    apps.append(f"{len(apps) + 1}. [{pname}] {title}")
        return True

    EnumWindows(EnumWindowsProc(foreach_window), 0)
    send_msg("APPLICAZIONI APERTE:\n\n" + ("\n".join(apps) if apps else "Nessuna finestra visibile."))


def handle_chiudi(raw_text):
    parts = raw_text.split(" ", 1)
    if len(parts) < 2 or not parts[1].strip():
        send_msg("Uso: /chiudi <nome_processo>")
        return
    target = parts[1].strip().strip('"').lower()
    if target.endswith(".exe"):
        target = target[:-4]
    if not target or len(target) > 80 or any(c in target for c in "\\/ "):
        send_msg("Nome processo non valido.")
        return
    if target in PROTECTED_PROCESSES:
        send_msg(f"Rifiutato: '{target}' e un processo protetto o critico.")
        return
    killed = 0
    failed = 0
    for p in psutil.process_iter(["name", "pid"]):
        try:
            name = (p.info.get("name") or "").lower()
            base = name[:-4] if name.endswith(".exe") else name
            if base != target:
                continue
            if p.pid == os.getpid():
                continue
            p.terminate()
            killed += 1
        except psutil.NoSuchProcess:
            continue
        except Exception:
            failed += 1
    if killed:
        msg = f"Terminati {killed} processi per '{target}'."
        if failed:
            msg += f" ({failed} non terminati)"
        send_msg(msg)
    elif failed:
        send_msg(f"Nessun processo terminato per '{target}' ({failed} accesso negato o gia chiusi).")
    else:
        send_msg(f"Nessun processo trovato con nome esatto '{target}'.")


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
    send_msg(
        f"STATO SISTEMA\nEnergia: {bat_s}\nCPU: {cpu}% | RAM: {ram}%\n"
        f"Profilo volto: {face_ok}\nCoda offline: {outbox_pending(WORK_DIR)} messaggi"
    )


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
    if frame is None:
        send_msg("Webcam: nessun frame acquisito.")
        return
    out = os.path.join(WORK_DIR, f"cmd_cam_{os.getpid()}_{int(time.time())}.jpg")
    cv2.imwrite(out, frame)
    send_photo(out, f"Webcam ({datetime.datetime.now().strftime('%H:%M:%S')})")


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
    out = os.path.join(WORK_DIR, f"cmd_vid_{os.getpid()}_{int(time.time())}.mp4")
    writer = cv2.VideoWriter(out, cv2.VideoWriter_fourcc(*"mp4v"), fps, (w, h))
    try:
        for f in frames:
            writer.write(f)
    finally:
        writer.release()
    try:
        resp = send_file(TOKEN, CHAT_ID, "sendVideo", "video", out, data={
            "caption": f"Video ({sec}s)", "width": w, "height": h, "supports_streaming": True
        }, timeout=60, retries=3)
        if not response_ok(resp):
            send_msg("Errore invio video: " + (response_json(resp).get("description") or "rete non disponibile"))
    finally:
        cleanup(out)


def handle_screen():
    out = os.path.join(WORK_DIR, f"cmd_scr_{os.getpid()}_{int(time.time())}.png")
    try:
        ImageGrab.grab().save(out, "PNG")
        send_photo(out, f"Screenshot ({datetime.datetime.now().strftime('%H:%M:%S')})")
    except Exception as e:
        cleanup(out)
        send_msg(f"Errore screenshot: {e}")


def handle_mic(raw_text):
    parts = raw_text.split()
    sec = max(1, min(45, int(parts[1]))) if len(parts) > 1 and parts[1].isdigit() else 8
    send_msg(f"Registrazione audio ({sec}s)...")
    fs = 16000
    try:
        rec = sd.rec(int(sec * fs), samplerate=fs, channels=1, dtype="int16")
        sd.wait()
    except Exception as e:
        send_msg(f"Errore registrazione audio: {e}")
        return
    out = os.path.join(WORK_DIR, f"cmd_mic_{os.getpid()}_{int(time.time())}.wav")
    wav_write(out, fs, rec)
    try:
        resp = send_file(TOKEN, CHAT_ID, "sendAudio", "audio", out,
                         data={"caption": f"Audio ({sec}s)"}, timeout=45, retries=3)
        if not response_ok(resp):
            send_msg("Errore invio audio: " + (response_json(resp).get("description") or "rete non disponibile"))
    finally:
        cleanup(out)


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
    if not fname:
        send_msg("Formato: /scrivi nomefile.txt | Contenuto")
        return
    safe_name = sanitize_filename(fname, "nota.txt")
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
    with LAST_SEARCH_LOCK:
        LAST_SEARCH = [m[1] for m in top]
    if not top:
        send_msg(f"Nessun file trovato per \"{parts[1].strip()}\".")
        return
    lines, btns = [f"Trovati {len(top)} file:\n"], []
    for i, (mt, fp, fn, lbl, sz) in enumerate(top, 1):
        lines.append(f"{i}. {fn} ({lbl} - {round(sz / 1024, 1)} KB)")
        btns.append([{"text": f"Scarica {i}. {fn[:22]}", "callback_data": f"dl_{i - 1}"}])
    send_msg("\n".join(lines), reply_markup={"inline_keyboard": btns})


def handle_ping():
    out = subprocess.check_output(["ping", "-n", "3", "-w", "1000", "1.1.1.1"],
                                  text=True, timeout=8, creationflags=NO_WINDOW)
    times = [int(x) for x in re.findall(r"(?:tempo|time|durata)\s*[=<]\s*(\d+)\s*ms", out, re.IGNORECASE)]
    if times:
        send_msg(f"PING (1.1.1.1): media {round(sum(times) / len(times), 1)} ms (min {min(times)}, max {max(times)})")
    else:
        send_msg("PING: Timeout / Offline")


def handle_dispositivi():
    out = subprocess.check_output(["arp", "-a"], text=True, timeout=8, creationflags=NO_WINDOW)
    devs = []
    seen = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        ip, mac, typ = parts[0], parts[1], parts[2].lower()
        if typ in ("dynamic", "dinamico") and not ip.startswith(("224.", "239.", "255.")):
            if ip in seen:
                continue
            seen.add(ip)
            devs.append(f"- {ip} ({mac.upper()})")
    send_msg("HOST SULLA RETE LOCALE (ARP):\n\n" + ("\n".join(devs) if devs else "Nessuno rilevato"))


def handle_isola():
    if not is_admin():
        send_msg("Isolamento NON eseguito: l'agente non gira con privilegi di amministratore.")
        return
    pyw = sys.executable
    script = (
        "try {\n"
        "    Get-NetFirewallRule -DisplayName 'HostSOC_DNS','HostSOC_TG' -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction Stop\n"
        "    New-NetFirewallRule -DisplayName 'HostSOC_DNS' -Direction Outbound -Protocol UDP -RemotePort 53 -Action Allow -ErrorAction Stop | Out-Null\n"
        "    New-NetFirewallRule -DisplayName 'HostSOC_TG' -Direction Outbound -Protocol TCP -RemotePort 443 "
        f"-RemoteAddress @('149.154.160.0/20','91.108.4.0/22') -Program {ps_quote(pyw)} -Action Allow -ErrorAction Stop | Out-Null\n"
        "    Set-NetFirewallProfile -Profile Domain,Private,Public -DefaultOutboundAction Block -ErrorAction Stop\n"
        "    $profiles = Get-NetFirewallProfile -Profile Domain,Private,Public\n"
        "    $bad = @($profiles | Where-Object { $_.DefaultOutboundAction -ne 'Block' })\n"
        "    if ($bad.Count -gt 0) { throw 'Uno o piu profili non risultano isolati' }\n"
        "    exit 0\n"
        "} catch {\n"
        "    Write-Output $_.Exception.Message\n"
        "    exit 1\n"
        "}\n"
    )
    rc, out = run_ps(script, timeout=45)
    if rc == 0:
        send_msg("WORKSTATION ISOLATA DALLA RETE (consentiti solo DNS e API Telegram). Usa /ripristina per riaprire.")
    else:
        log(WORK_DIR, "control", f"isola fallita rc={rc}: {out[:500]}")
        detail = (out or f"codice {rc}")[:300]
        send_msg(f"Isolamento NON riuscito: {detail}. La rete e rimasta com'era.")


def handle_ripristina():
    if not is_admin():
        send_msg("Ripristino NON eseguito: l'agente non gira con privilegi di amministratore.")
        return
    script = (
        "try {\n"
        "    Set-NetFirewallProfile -Profile Domain,Private,Public -DefaultOutboundAction Allow -ErrorAction Stop\n"
        "    Remove-NetFirewallRule -DisplayName 'HostSOC_DNS','HostSOC_TG' -ErrorAction SilentlyContinue\n"
        "    $profiles = Get-NetFirewallProfile -Profile Domain,Private,Public\n"
        "    $bad = @($profiles | Where-Object { $_.DefaultOutboundAction -ne 'Allow' })\n"
        "    if ($bad.Count -gt 0) { throw 'Uno o piu profili non risultano ripristinati' }\n"
        "    exit 0\n"
        "} catch {\n"
        "    Write-Output $_.Exception.Message\n"
        "    exit 1\n"
        "}\n"
    )
    rc, out = run_ps(script, timeout=30)
    if rc == 0:
        send_msg("TRAFFICO DI RETE RIPRISTINATO.")
    else:
        log(WORK_DIR, "control", f"ripristina fallita rc={rc}: {out[:500]}")
        detail = (out or f"codice {rc}")[:300]
        send_msg(f"Ripristino NON riuscito: {detail}.")


def handle_spegni():
    send_msg("Salvataggio riepilogo sessione e spegnimento...")
    try:
        subprocess.run([sys.executable, os.path.join(BASE_DIR, "monitor.py"), "shutdown"],
                       timeout=10, creationflags=NO_WINDOW)
    except subprocess.TimeoutExpired:
        log(WORK_DIR, "control", "spegnimento: riepilogo oltre 10s, proseguo con lo spegnimento")
    except Exception:
        log_exc(WORK_DIR, "control", "spegnimento: riepilogo")
    subprocess.Popen(["shutdown", "/s", "/t", "3"], creationflags=NO_WINDOW)


def handle_pulisci(last_id):
    streak = 0
    for mid in range(last_id, max(0, last_id - 200), -1):
        try:
            resp = tg_post(TOKEN, "deleteMessage", data={"chat_id": CHAT_ID, "message_id": mid}, timeout=3, retries=1)
            if response_json(resp).get("ok"):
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
        if os.path.exists(LAST_SESS):
            with open(LAST_SESS, encoding="utf-8") as f:
                send_msg(f.read())
        else:
            send_msg("Nessun riepilogo salvato.")
    elif t == "/isola":
        handle_isola()
    elif t == "/ripristina":
        handle_ripristina()
    elif t == "/spegni":
        handle_spegni()
    elif t == "/pulisci":
        handle_pulisci(mid)


def _dispatch_safe(raw, mid):
    try:
        dispatch_command(raw, mid)
    except Exception:
        log_exc(WORK_DIR, "control", f"comando '{raw[:40]}'")
        send_msg("Errore interno durante il comando. Dettagli in control.log.")


def save_incoming(msg):
    try:
        if "document" in msg:
            doc = msg["document"] or {}
            fid = doc.get("file_id")
            raw_fn = doc.get("file_name") or ""
            fallback = f"file_{int(time.time())}.bin"
        else:
            photos = msg.get("photo") or []
            if not photos:
                return
            fid = photos[-1].get("file_id")
            raw_fn = f"photo_{int(time.time())}.jpg"
            fallback = raw_fn
        fn = sanitize_filename(raw_fn, fallback)
        dest = os.path.join(INBOX_DIR, fn)
        if os.path.exists(dest):
            stem, ext = os.path.splitext(fn)
            dest = os.path.join(INBOX_DIR, f"{stem}_{int(time.time())}{ext}")
        if not fid:
            send_msg("File non valido (file_id mancante).")
            return
        info = response_json(tg_get(TOKEN, "getFile", params={"file_id": fid}, timeout=10))
        fp = (info.get("result") or {}).get("file_path")
        if not fp:
            send_msg("Salvataggio file non riuscito (getFile).")
            return
        url = f"https://api.telegram.org/file/bot{TOKEN}/{fp}"
        resp = None
        for _ in range(3):
            try:
                resp = SESSION.get(url, timeout=60)
                if resp.status_code == 200:
                    break
            except Exception:
                pass
            time.sleep(1.0)
        if resp is None or resp.status_code != 200:
            send_msg("Download file non riuscito.")
            return
        data = resp.content
        if len(data) > 50 * 1024 * 1024:
            send_msg("File troppo grande (max 50 MB).")
            return
        tmp = dest + ".part"
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dest)
        send_msg(f"File salvato in: {dest}")
    except Exception:
        log_exc(WORK_DIR, "control", "salvataggio file in arrivo")
        send_msg("Errore nel salvataggio del file in arrivo.")


def send_document_callback(fp):
    try:
        resp = send_file(TOKEN, CHAT_ID, "sendDocument", "document", fp, timeout=60, retries=3)
        if not response_ok(resp):
            send_msg("Invio file non riuscito.")
    except Exception:
        log_exc(WORK_DIR, "control", "invio documento")


def acquire_single_instance():
    global _MUTEX_HANDLE
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        handle = k32.CreateMutexW(None, False, "Local\\HostSOC_Control_Agent")
        err = ctypes.get_last_error()
        if not handle:
            return True
        if err == 183:  # ERROR_ALREADY_EXISTS
            k32.CloseHandle(handle)
            return False
        _MUTEX_HANDLE = handle
        return True
    except Exception:
        return True


def outbox_worker():
    while True:
        try:
            sent = flush_outbox(TOKEN, CHAT_ID, WORK_DIR)
            if sent:
                log(WORK_DIR, "control", f"Coda offline: inviati {sent} messaggi")
        except Exception:
            log_exc(WORK_DIR, "control", "outbox_worker")
        time.sleep(15)


def main():
    if not TOKEN or not CHAT_ID:
        log(WORK_DIR, "control", "Configurazione Telegram mancante: esegui 'python setup_config.py'. Agente non avviato.")
        return 1
    if not acquire_single_instance():
        return 0
    ensure_dir(WORK_DIR)
    ensure_dir(INBOX_DIR)
    log(WORK_DIR, "control", f"Avvio agente (pid {os.getpid()}, admin={is_admin()})")
    threading.Thread(target=outbox_worker, daemon=True).start()

    offset = None
    try:
        resp = response_json(SESSION.get(api_url(TOKEN, "getUpdates"), params={"timeout": 0}, timeout=6))
        if resp.get("result"):
            offset = max(int(u.get("update_id", 0)) for u in resp["result"]) + 1
    except Exception:
        pass

    last_err_log = 0.0
    while True:
        try:
            params = {"timeout": 5, "allowed_updates": '["message","callback_query"]'}
            if offset is not None:
                params["offset"] = offset
            r = SESSION.get(api_url(TOKEN, "getUpdates"), params=params, timeout=12)
            resp = response_json(r)
            if not resp.get("ok"):
                if time.time() - last_err_log > 60:
                    detail = resp.get("description") or f"HTTP {r.status_code}"
                    log(WORK_DIR, "control", f"getUpdates errore: {detail}")
                    last_err_log = time.time()
                time.sleep(2)
                continue
            for upd in resp.get("result", []):
                offset = int(upd.get("update_id", 0)) + 1
                if "callback_query" in upd:
                    cb = upd.get("callback_query") or {}
                    cb_id = cb.get("id")
                    if cb_id:
                        threading.Thread(
                            target=lambda cid=cb_id: tg_post(TOKEN, "answerCallbackQuery",
                                                             data={"callback_query_id": cid}, timeout=4, retries=1),
                            daemon=True
                        ).start()
                    try:
                        from_id = str((cb.get("from") or {}).get("id", ""))
                        data = str(cb.get("data", ""))
                    except Exception:
                        from_id, data = "", ""
                    if from_id == str(CHAT_ID) and data.startswith("dl_"):
                        try:
                            idx = int(data.split("_", 1)[1])
                        except Exception:
                            idx = -1
                        with LAST_SEARCH_LOCK:
                            target = LAST_SEARCH[idx] if 0 <= idx < len(LAST_SEARCH) else None
                        if target and os.path.isfile(target):
                            threading.Thread(target=send_document_callback, args=(target,), daemon=True).start()
                    continue

                msg = upd.get("message") or {}
                if str((msg.get("chat") or {}).get("id", "")) != str(CHAT_ID):
                    continue
                if "document" in msg or "photo" in msg:
                    threading.Thread(target=save_incoming, args=(msg,), daemon=True).start()
                    continue
                mid = msg.get("message_id", 0)
                raw = (msg.get("text") or "").strip()
                if raw:
                    threading.Thread(target=_dispatch_safe, args=(raw, mid), daemon=True).start()
        except Exception:
            if time.time() - last_err_log > 60:
                log_exc(WORK_DIR, "control", "polling")
                last_err_log = time.time()
            time.sleep(1)


if __name__ == "__main__":
    sys.exit(main())
