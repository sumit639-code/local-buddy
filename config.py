"""All settings in one place. Edit here, nothing else needs to change."""
import json
import os
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
THUMBS = DATA / "thumbs"
DATA.mkdir(exist_ok=True)
THUMBS.mkdir(exist_ok=True)

DB_PATH = DATA / "watcher.db"
MODEL_PATH = DATA / "model.joblib"
CALIB_PATH = DATA / "calibration.json"
ROASTS_PATH = BASE / "roasts.json"
ROASTS_AWAY_PATH = BASE / "roasts_away.json"
ROASTS_RETURN_PATH = BASE / "roasts_return.json"
ROASTS_GOAL_PATH = BASE / "roasts_goal.json"
LIVE_FRAME = DATA / "live.jpg"
YOLO_WEIGHTS = BASE / "models" / "yolov8n.pt"   # optional, place file here manually
FACE_MODEL = BASE / "models" / "face_landmarker.task"
SOUNDS_DIR = BASE / "sounds"
SOUNDS_DIR.mkdir(exist_ok=True)
NOTIFY_SOUND = SOUNDS_DIR / "notify.wav"

# 0 = default webcam. For a phone camera over your home Wi-Fi use its LAN URL, e.g.
#   set FW_CAMERA=http://192.168.1.5:8080/video   (no internet needed, same Wi-Fi only)
_cam = os.environ.get("FW_CAMERA", "0")
CAMERA_SOURCE = int(_cam) if _cam.isdigit() else _cam

SAMPLE_EVERY = 1.0        # seconds between samples
WINDOW = 10               # samples (seconds) looked at together
LABELS = ["focused", "distracted", "chilling", "away"]
UNKNOWN = "unknown"       # anything the system cannot judge -> shown as "needs improvement"
CONF_MIN = 0.60           # model confidence below this -> unknown
MIN_LABELED_ROWS = 60

# rule thresholds (used before a model exists, and to bootstrap labels)
YAW_AWAY = 0.22           # head turned away from screen (deviation from your calibrated centre)
PITCH_DOWN = 0.14         # head tilted down (phone / desk)
EAR_CLOSED_FACTOR = 0.65  # eyes "closed" when below this fraction of your calibrated eye openness
LOW_LIGHT = 40            # mean gray level below this = too dark to trust

SAVE_FLAGGED_THUMBS = True   # tiny 160px stills only for unknown/flagged moments, never full video
THUMB_EVERY = 10             # at most one thumbnail per N seconds

APP_HOST = "127.0.0.1"
APP_PORT = 8765
APP_URL = f"http://{APP_HOST}:{APP_PORT}"
IDLE_SLEEP_SEC = 60          # idle + no face for this long -> release camera

NOTIFY_ON_RETURN = True      # Windows notification when returning to focused after being distracted
DISTRACTED_MIN_SEC = 5       # minimum distracted duration (seconds) before notifying on return
NOTIFY_COOLDOWN_SEC = 30     # minimum seconds between notifications


def load_calib() -> dict:
    default = {"yaw": 0.5, "pitch": 0.55, "ear": 0.28}
    try:
        data = json.loads(CALIB_PATH.read_text())
        return {**default, **{k: float(v) for k, v in data.items() if k in default}}
    except (OSError, ValueError):
        return default
