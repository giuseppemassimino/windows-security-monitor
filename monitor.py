import datetime
import os
import subprocess
import sys
import threading
import time

import cv2
import numpy as np
import psutil
from PIL import ImageGrab

from soc_common import (auto_webcam_enabled, ensure_dir, flush_outbox, load_config, log, log_exc,
                        response_ok, send_file, send_text)

TOKEN, CHAT_ID, WORK_DIR = load_config()
ensure_dir(WORK_DIR)

USER_HOME = os.path.expanduser("~")
MODEL_PATH = os.path.join(WORK_DIR, "owner_face.yml")
PID = os.getpid()
TMP_CAM = os.path.join(WORK_DIR, f"alert_cam_{PID}.jpg")
TMP_SCR = os.path.join(WORK_DIR, f"alert_scr_{PID}.png")
LAST_SESS = os.path.join(WORK_DIR, "last_session.txt")
NO_WINDOW = 0x08000000
FACE_THRESHOLD = 82.0
HEAVY_DIRS = {
    "node_modules", ".venv", "venv", "env", "__pycache__", ".git", "site-packages",
    ".cache", ".gradle", ".idea", ".vs", "target", "Virtual Machines",
}


def check_debounce(mode, cooldown=4):
    sf = os.path.join(WORK_DIR, f".last_{mode}")
    now = time.time()
    try:
        if os.path.exists(sf):
            with open(sf, "r", encoding="utf-8") as f:
                last = float(f.read().strip() or "0")
            if now - last < cooldown:
                return False
        with open(sf, "w", encoding="utf-8") as f:
            f.write(str(now))
    except Exception:
        pass
    return True


def wait_net(max_tries=12):
    import socket
    for _ in range(max_tries):
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=1.0).close()
            return True
        except Exception:
            time.sleep(0.25)
    return False


def send_msg(text, timeout=8, retries=3):
    if not TOKEN or not CHAT_ID:
        return False
    ok = send_text(TOKEN, CHAT_ID, WORK_DIR, text, spool_on_fail=True, timeout=timeout, retries=retries)
    if not ok:
        log(WORK_DIR, "monitor", "Messaggio non recapitato subito: salvato in coda offline")
    return ok


def _cleanup(path):
    if os.path.exists(path):
        try:
            os.remove(path)
        except Exception:
            pass


def send_photo_file(path, caption):
    if not TOKEN or not CHAT_ID:
        _cleanup(path)
        return False
    try:
        resp = send_file(TOKEN, CHAT_ID, "sendPhoto", "photo", path,
                         data={"caption": caption}, timeout=20, retries=3)
        ok = response_ok(resp)
        if not ok:
            log(WORK_DIR, "monitor", f"Invio foto fallito: {os.path.basename(path)}")
        return ok
    finally:
        _cleanup(path)


def grab_frames(idx, count=8):
    for backend in (cv2.CAP_DSHOW, cv2.CAP_ANY):
        cap = cv2.VideoCapture(idx, backend)
        if not cap.isOpened():
            cap.release()
            continue
        frames = []
        try:
            for _ in range(count):
                ret, frame = cap.read()
                if ret and frame is not None:
                    frames.append(frame)
                time.sleep(0.04)
        finally:
            cap.release()
        if frames:
            return frames
    return []


def grab_frame_warm():
    """Apre la webcam (indice 0, poi 1) e restituisce un frame caldo, o None."""
    for idx in (0, 1):
        frames = grab_frames(idx)
        if frames:
            return frames[-1]
    return None


def grab_login_frames(max_frames=16, budget=2.5, warmup=4):
    """Cattura più frame allo sblocco: scarta i primi (camera ancora fredda) e lascia il tempo di guardare la webcam."""
    deadline = time.time() + budget
    for idx in (0, 1):
        for backend in (cv2.CAP_DSHOW, cv2.CAP_ANY):
            cap = cv2.VideoCapture(idx, backend)
            if not cap.isOpened():
                cap.release()
                continue
            frames = []
            read = 0
            try:
                while len(frames) < max_frames and time.time() < deadline:
                    ok, frame = cap.read()
                    read += 1
                    if ok and frame is not None:
                        if read > warmup:
                            frames.append(frame)
                        time.sleep(0.03)
                    else:
                        time.sleep(0.05)
            finally:
                cap.release()
            if frames:
                return frames
    return []


def check_faces(frames):
    """Verifica il volto su più frame; basta un frame riconosciuto sotto soglia."""
    if not frames:
        return False, "Webcam non accessibile"
    if not os.path.exists(MODEL_PATH):
        return False, "Modello volto non registrato (usa /volto)"
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        rec = cv2.face.LBPHFaceRecognizer_create()
        rec.read(MODEL_PATH)
        best_conf = 999.0
        seen_face = False
        for frame in frames:
            gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
            faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=3, minSize=(60, 60))
            for (x, y, w, h) in faces:
                seen_face = True
                roi = cv2.resize(gray[y:y + h, x:x + w], (200, 200))
                label, conf = rec.predict(roi)
                if conf < best_conf:
                    best_conf = conf
                if label == 1 and conf < FACE_THRESHOLD:
                    return True, f"Proprietario riconosciuto (conf: {round(conf, 1)})"
        if not seen_face:
            return False, "Nessun volto rilevato allo sblocco"
        return False, f"Volto non riconosciuto (conf: {round(best_conf, 1)})"
    except Exception as e:
        return False, f"Errore verifica volto: {e}"


def check_face(frame):
    return check_faces([frame] if frame is not None else [])


def send_intruder_pack(title, frame=None, use_camera=True):
    if use_camera and frame is None:
        frame = grab_frame_warm()

    def _cam():
        if not use_camera:
            return
        if frame is not None:
            try:
                cv2.imwrite(TMP_CAM, frame)
                send_photo_file(TMP_CAM, title)
            except Exception:
                log_exc(WORK_DIR, "monitor", "invio foto webcam")

    def _scr():
        try:
            ImageGrab.grab().save(TMP_SCR, "PNG")
            send_photo_file(TMP_SCR, f"Schermo - {title}")
        except Exception:
            log_exc(WORK_DIR, "monitor", "cattura/invio screenshot")

    t1 = threading.Thread(target=_cam)
    t2 = threading.Thread(target=_scr)
    t1.start()
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)


def context_summary():
    bat = psutil.sensors_battery()
    bat_s = f"{bat.percent}% ({'In carica' if bat.power_plugged else 'A batteria'})" if bat else "Alimentazione rete"
    try:
        wifi_out = subprocess.check_output(
            ["netsh", "wlan", "show", "interfaces"],
            text=True,
            timeout=3,
            creationflags=NO_WINDOW
        )
        ssid = next(
            (l.split(":")[1].strip() for l in wifi_out.splitlines() if "SSID" in l and "BSSID" not in l),
            "Ethernet / N/D"
        )
    except Exception:
        ssid = "N/D"
    return f"Stato: {bat_s} | Rete: {ssid}"


def session_report(prefix="RIEPILOGO SESSIONE WORKSTATION", fast=False):
    bat = psutil.sensors_battery()
    bat_str = f"{bat.percent}% ({'In carica' if bat.power_plugged else 'A batteria'})" if bat else "Alimentazione rete"
    now = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    recent_files = []
    cutoff = time.time() - 10800
    for label, folder in [("Desktop", "Desktop"), ("Documenti", "Documents"), ("Download", "Downloads")]:
        p = os.path.join(USER_HOME, folder)
        if not os.path.exists(p):
            continue
        for root, dirs, files in os.walk(p):
            depth = 0 if root == p else os.path.relpath(root, p).count(os.sep) + 1
            if depth >= 3:
                dirs[:] = []
            else:
                dirs[:] = [d for d in dirs if not d.startswith(".") and d not in HEAVY_DIRS]
            for fn in files:
                if fn.startswith("~$") or fn == "desktop.ini":
                    continue
                fp = os.path.join(root, fn)
                try:
                    mt = os.path.getmtime(fp)
                    if mt >= cutoff:
                        recent_files.append((mt, f"- {fn} ({label})"))
                except Exception:
                    pass
    recent_files.sort(key=lambda x: x[0], reverse=True)
    files_txt = "\n".join(x[1] for x in recent_files[:12]) if recent_files else "- Nessun file modificato nelle ultime 3 ore"
    report = f"{prefix}\nOra: {now}\n{bat_str}\n\nFile recenti:\n{files_txt}"
    try:
        with open(LAST_SESS, "w", encoding="utf-8") as f:
            f.write(report)
    except Exception:
        pass
    if not TOKEN or not CHAT_ID:
        return
    if fast:
        # Spegnimento: budget breve, il riepilogo non deve ritardare lo shutdown.
        # Se la rete non risponde, finisce in outbox e viene inviato al prossimo avvio.
        wait_net(2)
        send_msg(report, timeout=4, retries=1)
    else:
        wait_net(4)
        send_msg(report)


def run(mode):
    now_s = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    if mode == "login":
        if not auto_webcam_enabled():
            log(WORK_DIR, "monitor", "login: verifica volto automatica disattivata (auto_webcam=false)")
            return
        frames = grab_login_frames()
        ok, reason = check_faces(frames)
        if ok:
            log(WORK_DIR, "monitor", f"login: {reason}")
            return
        log(WORK_DIR, "monitor", f"login NON riconosciuto: {reason}")
        wait_net()
        ctx = context_summary()
        send_msg(f"ALLARME SBLOCCO NON RICONOSCIUTO\nOra: {now_s}\nMotivo: {reason}\n{ctx}")
        send_intruder_pack(f"Sblocco non riconosciuto ({now_s})", frames[-1] if frames else None)
        return

    if mode == "lock":
        session_report("RIEPILOGO SESSIONE (BLOCCO)")
        return
    if mode == "shutdown":
        session_report("RIEPILOGO SESSIONE (SPEGNIMENTO)", fast=True)
        return

    if mode == "intrusion":
        time.sleep(2.5)
        last_login_file = os.path.join(WORK_DIR, ".last_login")
        if os.path.exists(last_login_file):
            try:
                if time.time() - float(open(last_login_file, encoding="utf-8").read().strip() or "0") < 5:
                    return
            except Exception:
                pass
        wait_net()
        ctx = context_summary()
        send_msg(f"TENTATIVO DI ACCESSO FALLITO (EventID 4625)\nOra: {now_s}\n{ctx}")
        send_intruder_pack(f"Tentativo errato ({now_s})", use_camera=auto_webcam_enabled())
        return

    if mode == "boot":
        wait_net()
        flush_outbox(TOKEN, CHAT_ID, WORK_DIR)
        ctx = context_summary()
        send_msg(f"SISTEMA AVVIATO / RISVEGLIATO\nOra: {now_s}\n{ctx}")
        return

    if mode == "power":
        wait_net()
        bat = psutil.sensors_battery()
        st = "Alimentatore COLLEGATO" if (bat and bat.power_plugged) else "Alimentatore SCOLLEGATO"
        send_msg(f"VARIAZIONE ALIMENTAZIONE\nOra: {now_s}\n{st}")
        return

    if mode == "usb":
        wait_net()
        send_msg(f"DISPOSITIVO USB COLLEGATO\nOra: {now_s}")
        return


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "login"
    try:
        if not TOKEN or not CHAT_ID:
            log(WORK_DIR, "monitor", f"Configurazione Telegram mancante: modalita '{mode}' ignorata")
            return 0
        if not check_debounce(mode, cooldown=4):
            return 0
        run(mode)
        return 0
    except Exception:
        log_exc(WORK_DIR, "monitor", f"mode={mode}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
