"""Windows notification & custom roast formatter (popup + WinRT toast)."""
import base64
import ctypes
import html
import random
import subprocess
import sys
import threading
from pathlib import Path

from config import NOTIFY_SOUND, SOUNDS_DIR

POPUP_SCRIPT = Path(__file__).resolve().parent / "popup_toast.py"

TONE_PRESETS = {
    "gentle": {
        "distracted_app": "Heads up: {site} is outside your goal '{goal}'.",
        "distracted_cam": "Gentle nudge: you've been looking away for {duration}.",
        "away": "Stepped away for {duration}.",
        "return": "Welcome back after {duration} ({state}). Ready for '{goal}'?",
        "goal_hit": "Goal '{goal}' complete! Awesome focus today.",
    },
    "direct": {
        "distracted_app": "Off-goal app: {site} ({duration}). Switch back to '{goal}'.",
        "distracted_cam": "Distracted for {duration}. Back to the screen.",
        "away": "Away for {duration}.",
        "return": "Back from {state} ({duration}). Resume '{goal}'.",
        "goal_hit": "Target reached for '{goal}'.",
    },
    "roast": {
        "distracted_app": "{site}? Bold move pretending that finishes '{goal}'.",
        "distracted_cam": "Staring away for {duration} won't magically finish '{goal}'.",
        "away": "Ghosting your desk for {duration}, huh?",
        "return": "Oh look who's back after {duration} of {state}. Let's actually work on '{goal}'.",
        "goal_hit": "You actually hit '{goal}'! Respect.",
    },
}

ACCENTS = {
    "distracted_app": "#e5594f",
    "distracted_cam": "#f0b429",
    "away": "#9aa5b1",
    "return": "#3fb97f",
    "goal_hit": "#3fb97f",
    "pomo_done": "#10b981",
    "pomo_break": "#4f46e5",
    "app_limit": "#ef4444",
    "test": "#5ea2ff",
}


class _SafeDict(dict):
    def __missing__(self, key):
        return ""


def format_duration(seconds: float) -> str:
    total = max(1, int(round(seconds)))
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m}m"
    return f"{m}m {s}s" if m else f"{s}s"


_ROAST_DECKS: dict[str, list[str]] = {}
_ROAST_LAST: dict[str, str] = {}


def _next_roast(kind: str, lines: list[str]) -> str:
    """Shuffle-bag picker: never repeats any line until the entire pool is exhausted."""
    deck = _ROAST_DECKS.get(kind) or []
    valid = set(lines)
    deck = [x for x in deck if x in valid]
    if not deck:
        deck = list(lines)
        random.shuffle(deck)
        if len(deck) > 1 and deck[-1] == _ROAST_LAST.get(kind):
            deck[0], deck[-1] = deck[-1], deck[0]
    pick = deck.pop()
    _ROAST_DECKS[kind] = deck
    _ROAST_LAST[kind] = pick
    return pick


def render_message(kind: str, settings: dict, ctx: dict) -> tuple[str, str]:
    tone = settings.get("notify_tone", "roast")
    titles = {
        "distracted_app": "Focus Buddy · Distraction Alert",
        "distracted_cam": "Focus Buddy · Eyes Up",
        "away": "Focus Buddy · Away",
        "return": "Focus Buddy · Welcome Back",
        "goal_hit": "Focus Buddy · Goal Reached",
        "pomo_done": "Focus Buddy · Focus Complete",
        "pomo_break": "Focus Buddy · Break Over",
        "app_limit": "Focus Buddy · Daily Limit Reached",
        "test": "Focus Buddy · Test",
    }
    title = titles.get(kind, "Focus Buddy")

    extra_defaults = {
        "pomo_done": "{duration} focus block done! Time for a break.",
        "pomo_break": "Break finished ({duration})! Ready for the next block.",
        "app_limit": "Daily limit reached for {site} ({duration} used today).",
    }
    if kind in extra_defaults and tone != "custom":
        tpl = extra_defaults[kind]
    elif tone == "custom":
        tpls = settings.get("custom_templates") or {}
        tpl = tpls.get(kind) or TONE_PRESETS["direct"].get(kind, "{state}")
    elif tone == "roast":
        pool_map = {
            "distracted_app": settings.get("roast_lines") or [],
            "away": settings.get("roast_away_lines") or [],
            "return": settings.get("roast_return_lines") or [],
            "goal_hit": settings.get("roast_goal_lines") or [],
        }
        lines = pool_map.get(kind) or []
        tpl = _next_roast(kind, lines) if lines else TONE_PRESETS["roast"].get(kind, "{state}")
    else:
        tpl = TONE_PRESETS.get(tone, TONE_PRESETS["direct"]).get(kind, "{state}")

    safe_ctx = _SafeDict({k: str(v or "") for k, v in ctx.items()})
    try:
        body = tpl.format_map(safe_ctx)
    except Exception:
        body = tpl
    return title, body


def _launch_popup(title: str, body: str, accent: str, settings: dict):
    pos = settings.get("notify_position", "bottom-right")
    ox = int(settings.get("notify_offset_x", 20))
    oy = int(settings.get("notify_offset_y", 32))
    theme = settings.get("notify_theme", "dark")
    blur = 1 if settings.get("notify_blur", True) else 0
    opacity = max(0.3, min(1.0, float(settings.get("notify_opacity", 88)) / 100.0))
    corner = settings.get("notify_round", "small")
    anim = 1 if settings.get("notify_anim", True) else 0
    ms = max(1500, min(30000, int(float(settings.get("notify_duration_sec", 5)) * 1000)))
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            [sys.executable, str(POPUP_SCRIPT), "--title", title, "--body", body,
             "--accent", accent, "--pos", pos, "--ox", str(ox), "--oy", str(oy),
             "--theme", theme, "--blur", str(blur), "--opacity", f"{opacity:.2f}",
             "--round", corner, "--anim", str(anim), "--ms", str(ms)],
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def _launch_toast(title: str, body: str):
    xt, xm = html.escape(title), html.escape(body)
    bt, bm = title.replace("'", "''"), body.replace("'", "''")
    ps = (
        "try {"
        " [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] | Out-Null;"
        " [Windows.Data.Xml.Dom.XmlDocument, Windows.Data.Xml.Dom.XmlDocument, ContentType = WindowsRuntime] | Out-Null;"
        " $x = New-Object Windows.Data.Xml.Dom.XmlDocument;"
        f" $x.LoadXml('<toast><visual><binding template=\"ToastText02\"><text id=\"1\">{xt}</text><text id=\"2\">{xm}</text></binding></visual></toast>');"
        " $t = [Windows.UI.Notifications.ToastNotification]::new($x);"
        " [Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('Microsoft.Windows.Shell.RunDialog').Show($t);"
        "} catch {"
        " Add-Type -AssemblyName System.Windows.Forms;"
        " $n = New-Object System.Windows.Forms.NotifyIcon;"
        " $n.Icon = [System.Drawing.SystemIcons]::Information;"
        f" $n.BalloonTipTitle = '{bt}';"
        f" $n.BalloonTipText = '{bm}';"
        " $n.Visible = $true;"
        " $n.ShowBalloonTip(5000);"
        " Start-Sleep -Seconds 6;"
        " $n.Dispose()"
        "}"
    )
    enc = base64.b64encode(ps.encode("utf-16le")).decode("ascii")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-EncodedCommand", enc],
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


def play_sound(settings: dict):
    """Play notification audio (.wav via winsound, .mp3/other via Windows MCI) without blocking."""
    if sys.platform != "win32" or not settings.get("notify_sound_enabled", True):
        return
    fname = Path(str(settings.get("notify_sound_file") or "notify.wav")).name
    path = SOUNDS_DIR / fname
    if not path.exists():
        path = NOTIFY_SOUND
    if not path.exists():
        return
    if path.suffix.lower() == ".wav":
        try:
            import winsound
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
            return
        except Exception:
            pass

    def _mci():
        try:
            winmm = ctypes.windll.winmm
            alias = f"fb_{threading.get_ident()}"
            winmm.mciSendStringW(f'open "{path}" type mpegvideo alias {alias}', None, 0, None)
            winmm.mciSendStringW(f'play {alias} wait', None, 0, None)
            winmm.mciSendStringW(f'close {alias}', None, 0, None)
        except Exception:
            pass

    threading.Thread(target=_mci, daemon=True).start()


def send_notification(kind: str, settings: dict, ctx: dict | None = None) -> tuple[str, str]:
    title, body = render_message(kind, settings, ctx or {})
    print(f"[notify] {title}: {body}")
    if sys.platform != "win32":
        return title, body
    play_sound(settings)
    style = settings.get("notify_style", "popup")
    accent = ACCENTS.get(kind, "#5ea2ff")
    if style in ("popup", "both"):
        _launch_popup(title, body, accent, settings)
    if style in ("toast", "both"):
        _launch_toast(title, body)
    return title, body
