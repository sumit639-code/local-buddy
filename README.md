# 🌿 Focus Buddy (100% Local)

A lightweight, 100% offline Windows focus & productivity tracker that lives in your system tray and opens as a clean localhost app (`http://127.0.0.1:8765`).

- **No internet at runtime** — everything runs locally on your PC.
- **No video stored** — only 1 summary row/sec in `data/watcher.db` (plus tiny 160px stills only for unclear moments).
- **Low resources** — camera automatically sleeps when you step away, and live preview encodes in RAM only when the UI is open.

---

## Quick Start

### 1. Setup (once)
```powershell
python -m venv .venv
.\.venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Launch Focus Buddy
Double-click **`FocusBuddy.bat`** (or run `.\.venv\Scripts\python.exe tray.py`).

1. **Startup Prompt**: Choose **Use Camera + App Tracking** or **App-Only Mode (No Camera)** (you can check *Remember my choice* or change it anytime in **Settings & Roast**).
2. **System Tray**: A colored leaf icon (`🌿`) sits in your Windows tray (Green = Focused, Red = Distracted, Amber = Chilling, Gray = Away/Paused). Right-click it to **Open Focus Buddy**, **Go Away (Cam OFF)**, toggle camera, pause, or **Quit**.
3. **Standalone Window**: Opens at `http://127.0.0.1:8765` in an app-style window. Closing the window leaves tracking running quietly in the tray.

---

## What Each Tab Does

| Tab | What you can do |
|---|---|
| **Overview** | See your live camera & state, Focus Score %, daily Goal progress bar, minute-by-minute timeline, hour-by-hour chart, and **Top Apps & Websites** used today. |
| **Goals & Apps** | Create/edit/activate goals (e.g., *Deep Work — 120m*) with your own **Allowed** apps/sites (`Code.exe`, `github`, `docs`) and **Distracting/Blocked** apps/sites (`youtube`, `reddit`, `instagram`). |
| **Settings & Roast** | Toggle the **Camera Feature**, **Ask on Startup**, **Auto-Sleep Idle timer**, **Notification Style** (rounded floating popup / Windows toast / both), **Tone** (`Roast`, `Direct`, `Gentle`, `Custom`), per-trigger delays, and custom roast lines. |
| **Logs & Resources** | View live **RAM / CPU / DB / Thumbnail usage**, every **Activity Interval** (with app/site & state filter), and **Sleep / Wake / Notification Events**. |
| **Improve & Train** | Label unclear/flagged moments (`low_light`, `multi_face`, `low_conf`) or time ranges, then click **Train Model Now** to personalize the classifier to your posture. |

---

## Smart Camera & Idle Features
- **Calibrate in 1 click**: Look normally at your screen for 15s and click **Calibrate to me (15s)** in the sidebar.
- **Go Away (Cam OFF)**: Click **Go Away (Cam OFF)** in the sidebar or tray menu — the camera turns off immediately and sets your state to `away`. The moment you move your mouse, click, or type (after a 3s grace period), the camera wakes back up automatically.
- **Auto-Sleep**: If you are idle (no mouse/keyboard input) and away from the camera for 60s (configurable), the webcam turns off automatically until you return.

---

## Optional Extras
- **Phone as webcam (offline over home Wi-Fi)**:
  `$env:FW_CAMERA="http://PHONE_IP:8080/video"; .\.venv\Scripts\python.exe tray.py`
- **Phone-in-hand detection**:
  `pip install ultralytics` and place `yolov8n.pt` at `models/yolov8n.pt`.
- **Legacy CLI + Streamlit mode**:
  `.\.venv\Scripts\python.exe capture.py` and `.\.venv\Scripts\streamlit.exe run dashboard.py`
- **Offline self-test**:
  `.\.venv\Scripts\python.exe selftest.py`

---

## Project Files
- `tray.py` / `FocusBuddy.bat` — Windows system-tray host & launcher
- `server.py` + `ui/index.html` — FastAPI backend & standalone localhost UI
- `capture.py` — 1 Hz capture, auto-sleep camera, goal & notification engine
- `activity.py` — Windows active app, browser title & idle-time tracker (`ctypes`)
- `detector.py` / `features.py` / `rules.py` / `train.py` — MediaPipe `FaceLandmarker`, features, rules & `RandomForestClassifier`
- `popup_toast.py` / `notifier.py` — Rounded animated Windows popup & toast/roast engine
- `db.py` / `config.py` — SQLite WAL storage & configuration
- `calibrate.py` / `dashboard.py` / `selftest.py` — CLI calibration, Streamlit UI & self-test
