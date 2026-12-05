"""Windows mini-tray launcher: runs the low-resource capture engine + localhost app in one process."""
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser

from config import APP_HOST, APP_PORT, APP_URL, DATA

# pythonw.exe has sys.stdout/stderr = None, which crashes uvicorn's logging formatter.
if sys.stdout is None or sys.stderr is None:
    _log = open(DATA / "tray.log", "a", encoding="utf-8", buffering=1)
    if sys.stdout is None:
        sys.stdout = _log
    if sys.stderr is None:
        sys.stderr = _log

import pystray
import uvicorn
from PIL import Image, ImageDraw

import db
import server
from capture import CaptureEngine
from popup_toast import ask_camera_startup

STATE_COLORS = {
    "focused": (22, 163, 74),
    "distracted": (220, 38, 38),
    "chilling": (217, 119, 6),
    "away": (100, 116, 139),
    "paused": (148, 163, 184),
}


def make_icon(rgb=(22, 163, 74)) -> Image.Image:
    """Draw a clean leaf icon colored by the current focus state."""
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    # Leaf body
    leaf = [(52, 10), (34, 12), (20, 22), (12, 36), (14, 50), (28, 52), (42, 44), (52, 28)]
    draw.polygon(leaf, fill=(*rgb, 255))
    # Stem & center vein
    draw.line([(10, 54), (24, 40), (42, 22)], fill=(255, 255, 255, 230), width=4)
    draw.line([(10, 54), (16, 48)], fill=(*rgb, 255), width=4)
    return img


def is_already_running() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.4)
        return s.connect_ex((APP_HOST, APP_PORT)) == 0


def open_app_window():
    """Open localhost UI in standalone app-mode Edge/Chrome window, or default browser."""
    candidates = [
        shutil.which("msedge"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        shutil.which("chrome"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    ]
    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={APP_URL}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                pass
    webbrowser.open(APP_URL)


def main():
    if is_already_running():
        open_app_window()
        return

    s0 = db.get_settings()
    if s0.get("ask_camera_on_start", True):
        use_cam, remember = ask_camera_startup()
        db.update_settings({
            "camera_enabled": use_cam,
            "ask_camera_on_start": not remember,
        })

    engine = CaptureEngine(quiet=True)
    server.set_engine(engine)

    t_eng = threading.Thread(target=engine.run, daemon=True)
    t_eng.start()

    uvi_cfg = uvicorn.Config(server.app, host=APP_HOST, port=APP_PORT, log_level="warning", log_config=None)
    uvi_srv = uvicorn.Server(uvi_cfg)
    t_srv = threading.Thread(target=uvi_srv.run, daemon=True)
    t_srv.start()

    stop_ui_watch = threading.Event()

    def toggle_camera(icon, item):
        s = db.get_settings()
        db.update_settings({"camera_enabled": not bool(s.get("camera_enabled", True))})

    def go_away(icon, item):
        db.update_settings({"away_sleep_req": time.time(), "camera_enabled": True})

    def toggle_pause(icon, item):
        s = db.get_settings()
        db.update_settings({"tracking_paused": not bool(s.get("tracking_paused", False))})

    def is_cam_on(_):
        return bool(db.get_settings().get("camera_enabled", True))

    def is_paused(_):
        return bool(db.get_settings().get("tracking_paused", False))

    def quit_app(icon, item):
        stop_ui_watch.set()
        engine.stop()
        uvi_srv.should_exit = True
        icon.stop()

    menu = pystray.Menu(
        pystray.MenuItem("Open Focus Buddy", lambda icon, item: open_app_window(), default=True),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Go Away (Cam OFF until input)", go_away),
        pystray.MenuItem("Camera Capture Enabled", toggle_camera, checked=is_cam_on),
        pystray.MenuItem("Pause All Tracking", toggle_pause, checked=is_paused),
        pystray.Menu.SEPARATOR,
        pystray.MenuItem("Quit", quit_app),
    )

    icon = pystray.Icon("FocusBuddy", make_icon(), "Focus Buddy — Starting...", menu)

    def on_ready(ic):
        ic.visible = True
        threading.Thread(target=open_app_window, daemon=True).start()
        last_key = None
        while not stop_ui_watch.is_set():
            snap = engine.snapshot()
            st = snap.get("state", "starting")
            cam = snap.get("camera_status", "")
            site = snap.get("site") or snap.get("app") or ""
            key = (st, cam, site)
            if key != last_key:
                last_key = key
                rgb = STATE_COLORS.get(st, (37, 99, 235))
                ic.icon = make_icon(rgb)
                tip = f"Focus Buddy: {st.upper()} | Cam: {cam}"
                if site:
                    tip += f" | {site}"
                ic.title = tip[:120]
            stop_ui_watch.wait(2.0)

    print(f"Focus Buddy running in system tray. App URL: {APP_URL}")
    icon.run(setup=on_ready)


if __name__ == "__main__":
    main()
