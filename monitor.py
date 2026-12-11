import os
import sys
import time
import json
import socket
import datetime
import threading
import subprocess
import cv2
import numpy as np
import psutil
import requests
from PIL import ImageGrab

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
MODEL_PATH = os.path.join(WORK_DIR, "owner_face.yml")
TMP_CAM = os.path.join(WORK_DIR, "alert_cam.jpg")
TMP_SCR = os.path.join(WORK_DIR, "alert_scr.png")
LAST_SESS = os.path.join(WORK_DIR, "last_session.txt")
NO_WINDOW = 0x08000000
SESSION = requests.Session()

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

def wait_net(max_tries=8):
    for _ in range(max_tries):
        try:
            socket.create_connection(("1.1.1.1", 443), timeout=1.0).close()
            return True
        except Exception:
            time.sleep(0.25)
    return False

def send_msg(text):
    if not TOKEN or not CHAT_ID:
        return
    try:
        SESSION.post(f"{API}/sendMessage", data={"chat_id": CHAT_ID, "text": text}, timeout=6)
    except Exception:
        pass

def send_photo_file(path, caption):
    if not TOKEN or not CHAT_ID:
        return
    try:
        with open(path, "rb") as img:
            SESSION.post(
                f"{API}/sendPhoto",
                data={"chat_id": CHAT_ID, "caption": caption},
                files={"photo": img},
                timeout=15
            )
    except Exception:
        pass
    finally:
        if os.path.exists(path):
            try:
                os.remove(path)
            except Exception:
                pass

def grab_frame_warm():
    cap = cv2.VideoCapture(0, cv2.CAP_DSHOW)
    if not cap.isOpened():
        return None
    frame = None
    try:
        for _ in range(8):
            ret, f = cap.read()
            if ret and f is not None:
                frame = f
            time.sleep(0.04)
    finally:
        cap.release()
    return frame

def check_face(frame):
    if frame is None:
        return False, "Webcam non accessibile"
    if not os.path.exists(MODEL_PATH):
        return False, "Modello volto non registrato (usa /volto)"
    try:
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
        gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        faces = cascade.detectMultiScale(gray, scaleFactor=1.15, minNeighbors=4, minSize=(70, 70))
        if len(faces) == 0:
            return False, "Nessun volto rilevato allo sblocco"
        rec = cv2.face.LBPHFaceRecognizer_create()
        rec.read(MODEL_PATH)
        best_conf = 999.0
        for (x, y, w, h) in faces:
            roi = cv2.resize(gray[y:y+h, x:x+w], (200, 200))
            label, conf = rec.predict(roi)
            if conf < best_conf:
                best_conf = conf
            if label == 1 and conf < 78.0:
                return True, f"Proprietario riconosciuto (conf: {round(conf, 1)})"
        return False, f"Volto non riconosciuto (conf: {round(best_conf, 1)})"
    except Exception as e:
        return False, f"Errore verifica volto: {e}"

def send_intruder_pack(title, frame=None):
    if frame is None:
        frame = grab_frame_warm()

    def _cam():
        if frame is not None:
            cv2.imwrite(TMP_CAM, frame)
            send_photo_file(TMP_CAM, title)

    def _scr():
        try:
            ImageGrab.grab().save(TMP_SCR, "PNG")
            send_photo_file(TMP_SCR, f"Schermo - {title}")
        except Exception:
            pass

    t1 = threading.Thread(target=_cam)
    t2 = threading.Thread(target=_scr)
    t1.start()
    t2.start()
    t1.join(timeout=15)
    t2.join(timeout=15)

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

def session_report(prefix="RIEPILOGO SESSIONE WORKSTATION"):
    bat = psutil.sensors_battery()
    bat_str = f"{bat.percent}% ({'In carica' if bat.power_plugged else 'A batteria'})" if bat else "Alimentazione rete"
    now = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    recent_files = []
    cutoff = time.time() - 10800
    for label, folder in [("Desktop", "Desktop"), ("Documenti", "Documents"), ("Download", "Downloads")]:
        p = os.path.join(USER_HOME, folder)
        if os.path.exists(p):
            for root, dirs, files in os.walk(p):
                dirs[:] = [d for d in dirs if not d.startswith(".")]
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
    wait_net(4)
    send_msg(report)

if __name__ == "__main__":
    mode = sys.argv[1] if len(sys.argv) > 1 else "login"
    if not check_debounce(mode, cooldown=4):
        sys.exit(0)
    now_s = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")

    if mode == "login":
        frame = grab_frame_warm()
        ok, reason = check_face(frame)
        if ok:
            sys.exit(0)
        wait_net()
        ctx = context_summary()
        send_msg(f"ALLARME SBLOCCO NON RICONOSCIUTO\nOra: {now_s}\nMotivo: {reason}\n{ctx}")
        send_intruder_pack(f"Sblocco non riconosciuto ({now_s})", frame)
        sys.exit(0)

    if mode == "lock":
        session_report("RIEPILOGO SESSIONE (BLOCCO)")
        sys.exit(0)
    if mode == "shutdown":
        session_report("RIEPILOGO SESSIONE (SPEGNIMENTO)")
        sys.exit(0)

    if mode == "intrusion":
        time.sleep(2.5)
        last_login_file = os.path.join(WORK_DIR, ".last_login")
        if os.path.exists(last_login_file):
            try:
                if time.time() - float(open(last_login_file, encoding="utf-8").read().strip() or "0") < 5:
                    sys.exit(0)
            except Exception:
                pass
        wait_net()
        ctx = context_summary()
        send_msg(f"TENTATIVO DI ACCESSO FALLITO (EventID 4625)\nOra: {now_s}\n{ctx}")
        send_intruder_pack(f"Tentativo errato ({now_s})")
        sys.exit(0)

    wait_net()
    ctx = context_summary()
    if mode == "boot":
        send_msg(f"SISTEMA AVVIATO / RISVEGLIATO\nOra: {now_s}\n{ctx}")
    elif mode == "power":
        bat = psutil.sensors_battery()
        st = "Alimentatore COLLEGATO" if (bat and bat.power_plugged) else "Alimentatore SCOLLEGATO"
        send_msg(f"VARIAZIONE ALIMENTAZIONE\nOra: {now_s}\n{st}")
    elif mode == "usb":
        send_msg(f"DISPOSITIVO USB COLLEGATO\nOra: {now_s}")
