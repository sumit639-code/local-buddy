"""SQLite storage (WAL mode). One row per second + goals, settings, and event logs."""
import json
import sqlite3
import time
from contextlib import contextmanager

import pandas as pd

from config import (DB_PATH, IDLE_SLEEP_SEC, ROASTS_AWAY_PATH, ROASTS_GOAL_PATH,
                    ROASTS_PATH, ROASTS_RETURN_PATH)

SCHEMA = """
CREATE TABLE IF NOT EXISTS samples(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  face INTEGER, nfaces INTEGER,
  yaw REAL, pitch REAL, ear REAL,
  phone INTEGER DEFAULT 0, motion REAL, brightness REAL,
  state TEXT, source TEXT, conf REAL,
  flag TEXT DEFAULT '',
  label TEXT,
  thumb TEXT,
  app TEXT DEFAULT '',
  title TEXT DEFAULT '',
  url TEXT DEFAULT '',
  idle_sec REAL DEFAULT 0,
  goal_id INTEGER,
  on_goal INTEGER
);
CREATE INDEX IF NOT EXISTS idx_ts ON samples(ts);

CREATE TABLE IF NOT EXISTS goals(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name TEXT NOT NULL,
  target_mins INTEGER DEFAULT 120,
  allowed TEXT DEFAULT '',
  blocked TEXT DEFAULT '',
  active INTEGER DEFAULT 0,
  strict_mode INTEGER DEFAULT 0,
  created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS settings(
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  kind TEXT NOT NULL,
  state TEXT DEFAULT '',
  app TEXT DEFAULT '',
  title TEXT DEFAULT '',
  duration REAL DEFAULT 0,
  message TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_events_ts ON events(ts);

CREATE TABLE IF NOT EXISTS app_limits(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  pattern TEXT NOT NULL,
  daily_limit_mins INTEGER NOT NULL DEFAULT 30,
  enabled INTEGER NOT NULL DEFAULT 1,
  created_at REAL NOT NULL
);
"""

COLS = [
    "ts", "face", "nfaces", "yaw", "pitch", "ear", "phone", "motion",
    "brightness", "state", "source", "conf", "flag", "label", "thumb",
    "app", "title", "url", "idle_sec", "goal_id", "on_goal",
]

_EXTRA_SAMPLE_COLS = {
    "app": "TEXT DEFAULT ''",
    "title": "TEXT DEFAULT ''",
    "url": "TEXT DEFAULT ''",
    "idle_sec": "REAL DEFAULT 0",
    "goal_id": "INTEGER",
    "on_goal": "INTEGER",
}

DEFAULT_SETTINGS = {
    "camera_enabled": True,
    "ask_camera_on_start": True,
    "tracking_paused": False,
    "away_sleep_req": 0.0,
    "idle_sleep_sec": IDLE_SLEEP_SEC,
    "app_idle_away_sec": 60,
    "app_audio_keep_awake": True,
    "ui_last_seen": 0.0,
    "notify_enabled": True,
    "notify_snooze_until": 0.0,
    "notify_sound_enabled": True,
    "notify_sound_file": "notify.wav",
    "notify_style": "popup",          # popup | toast | both
    "notify_position": "bottom-right",# bottom-right | top-right | top-left | bottom-left | top-center
    "notify_offset_x": 20,            # horizontal distance from left/right edge (px)
    "notify_offset_y": 32,            # vertical distance from top/bottom edge (px)
    "notify_theme": "dark",           # dark | light
    "notify_blur": True,
    "notify_opacity": 88,             # 30..100
    "notify_round": "small",          # none | small | round | pill
    "notify_anim": True,
    "notify_duration_sec": 5,
    "notify_tone": "roast",           # gentle | direct | roast | custom
    "notify_on_distracted_app": True,
    "distracted_app_delay_sec": 3,
    "distracted_app_repeat_sec": 60,
    "notify_on_distracted_cam": True,
    "distracted_cam_delay_sec": 12,
    "notify_on_away": False,
    "away_delay_sec": 60,
    "notify_on_return": True,
    "return_min_sec": 5,
    "return_confirm_sec": 4,
    "notify_on_goal_hit": True,
    "notify_cooldown_sec": 25,
    "pomo_state": "idle",             # idle | focus | break
    "pomo_focus_mins": 25,
    "pomo_break_mins": 5,
    "pomo_end_ts": 0.0,
    "pomo_paused": False,
    "pomo_paused_rem": 0,
    "pomo_cycles": 0,
    "pomo_auto_break": True,
    "pomo_show_sidebar": True,
    "pomo_overlay": True,
    "update_repo": "",
    "update_branch": "main",
    "update_auto_check": True,
    "custom_templates": {
        "distracted_app": "Close {site}! That is not helping '{goal}'.",
        "distracted_cam": "Eyes back on the screen — drifting for {duration}.",
        "away": "Stepped away for {duration}.",
        "return": "Welcome back! You were {state} for {duration}. Lock in on '{goal}'.",
        "goal_hit": "Goal '{goal}' hit! Nice work.",
    },
    "roast_lines": [
        "{site}? Bhai '{goal}' ka kya hua?",
        "Caught in 4K on {site}. '{goal}' abhi bhi wait kar raha hai.",
        "{duration} waste ho gaye {site} pe. Focus kar le yaar!",
        "Abhi {site} band kar, '{goal}' khud complete nahi hoga.",
        "Wah! {site} pe {duration} — bada productive lag raha hai.",
        "{site} se paise mil rahe hain kya? '{goal}' pe wapas aa.",
        "Bhai {duration} nikal gaya {site} pe, thoda sharam kar le.",
        "Goal tha '{goal}', aur tu {site} chala raha hai?",
        "Bas 2 minute bolke {duration} ho gaya {site} pe.",
        "{site} baad mein dekh lena, pehle '{goal}' khatam kar.",
        "Focus mode ON karne aaya tha ya {site} chalane?",
        "Tera future self ro raha hai {site} dekh ke.",
        "Kya mast distraction hai {site} — '{goal}' gaya bhaad mein?",
        "{duration} se {site} pe atka hai. Alt+Tab maar abhi!",
        "Ye {site} ka addiction '{goal}' le doobega.",
        "Aaj bhi '{goal}' kal pe taalna hai kya? Band kar {site}.",
        "Scroll karte karte {duration} nikal gaya on {site}!",
        "Ek aur tab on {site}? Bhai control kar.",
        "Padhai / kaam chhod ke {site}? Classic move.",
        "'{goal}' incomplete hai aur tu {site} pe chill maar raha hai.",
        "Screen time badh raha hai {site} pe, output zero hai.",
        "Chhod de {site} yaar, {duration} already gaya.",
        "Focus Buddy dekh raha hai tujhe {site} pe!",
        "Thoda discipline dikha, {site} band karke '{goal}' pe aa.",
        "Last warning: {site} band kar aur kaam pe lag!",
    ],
}

_initialized_path = None


def _ensure_schema(con: sqlite3.Connection):
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    existing = {r[1] for r in con.execute("PRAGMA table_info(samples)").fetchall()}
    for col, ddl in _EXTRA_SAMPLE_COLS.items():
        if col not in existing:
            con.execute(f"ALTER TABLE samples ADD COLUMN {col} {ddl}")
    gcols = {r[1] for r in con.execute("PRAGMA table_info(goals)").fetchall()}
    if "strict_mode" not in gcols:
        con.execute("ALTER TABLE goals ADD COLUMN strict_mode INTEGER DEFAULT 0")
    cnt = con.execute("SELECT COUNT(*) FROM goals").fetchone()[0]
    if cnt == 0:
        con.execute(
            "INSERT INTO goals(name, target_mins, allowed, blocked, active, created_at) VALUES(?,?,?,?,1,?)",
            (
                "Deep Work",
                120,
                "Code.exe, WindowsTerminal.exe, python.exe, github, localhost, stackoverflow, docs",
                "youtube, reddit, instagram, twitter, x.com, netflix, twitch, discord, steam",
                time.time(),
            ),
        )


@contextmanager
def connect():
    global _initialized_path
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        if _initialized_path != DB_PATH:
            _ensure_schema(con)
            _initialized_path = DB_PATH
        yield con
        con.commit()
    finally:
        con.close()


def insert_sample(row: dict) -> bool:
    try:
        with connect() as con:
            con.execute(
                f"INSERT INTO samples({','.join(COLS)}) VALUES({','.join('?' * len(COLS))})",
                [row.get(c) for c in COLS],
            )
        return True
    except sqlite3.Error as e:
        print(f"[db] insert failed: {e}")
        return False


def fetch_range(start: float, end: float) -> pd.DataFrame:
    with connect() as con:
        return pd.read_sql_query(
            "SELECT * FROM samples WHERE ts>=? AND ts<? ORDER BY ts", con, params=(start, end)
        )


def fetch_all() -> pd.DataFrame:
    with connect() as con:
        return pd.read_sql_query("SELECT * FROM samples ORDER BY ts", con)


def set_label(start: float, end: float, label: str) -> int:
    with connect() as con:
        cur = con.execute("UPDATE samples SET label=? WHERE ts>=? AND ts<=?", (label, start, end))
        return cur.rowcount


def set_labels_by_ids(ids: list[int], label: str) -> int:
    if not ids:
        return 0
    placeholders = ",".join("?" * len(ids))
    with connect() as con:
        cur = con.execute(f"UPDATE samples SET label=? WHERE id IN ({placeholders})", [label, *ids])
        return cur.rowcount


# ---------------- Settings ----------------

def _load_json_list(path, fallback: list[str]) -> list[str]:
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, list) and data:
                return [str(x).strip() for x in data if str(x).strip()]
    except (OSError, ValueError):
        pass
    return fallback


def get_settings() -> dict:
    out = {k: (v.copy() if isinstance(v, (dict, list)) else v) for k, v in DEFAULT_SETTINGS.items()}
    with connect() as con:
        rows = con.execute("SELECT key, value FROM settings").fetchall()
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value"])
        except (ValueError, TypeError):
            pass
    out["roast_lines"] = _load_json_list(ROASTS_PATH, out["roast_lines"])
    out["roast_away_lines"] = _load_json_list(ROASTS_AWAY_PATH, [])
    out["roast_return_lines"] = _load_json_list(ROASTS_RETURN_PATH, [])
    out["roast_goal_lines"] = _load_json_list(ROASTS_GOAL_PATH, [])
    return out


def update_settings(patch: dict) -> dict:
    if "roast_lines" in patch and isinstance(patch["roast_lines"], list):
        clean = [str(x).strip() for x in patch["roast_lines"] if str(x).strip()]
        try:
            ROASTS_PATH.write_text(json.dumps(clean, indent=2, ensure_ascii=False), encoding="utf-8")
        except OSError:
            pass
    with connect() as con:
        for k, v in patch.items():
            if k in DEFAULT_SETTINGS:
                con.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (k, json.dumps(v)),
                )
    return get_settings()


# ---------------- Goals ----------------

def _row_to_goal(r) -> dict:
    return {
        "id": r["id"],
        "name": r["name"],
        "target_mins": r["target_mins"],
        "allowed": r["allowed"] or "",
        "blocked": r["blocked"] or "",
        "active": bool(r["active"]),
        "strict_mode": bool(r["strict_mode"]) if "strict_mode" in r.keys() else False,
        "created_at": r["created_at"],
    }


def list_goals() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM goals ORDER BY active DESC, id DESC").fetchall()
    return [_row_to_goal(r) for r in rows]


def get_active_goal() -> dict | None:
    with connect() as con:
        r = con.execute("SELECT * FROM goals WHERE active=1 ORDER BY id DESC LIMIT 1").fetchone()
    return _row_to_goal(r) if r else None


def save_goal(name: str, target_mins: int, allowed: str, blocked: str,
              goal_id: int | None = None, active: bool = True, strict_mode: bool = False) -> dict:
    with connect() as con:
        if active:
            con.execute("UPDATE goals SET active=0")
        if goal_id:
            con.execute(
                "UPDATE goals SET name=?, target_mins=?, allowed=?, blocked=?, active=?, strict_mode=? WHERE id=?",
                (name.strip() or "Focus Goal", int(target_mins), allowed, blocked, int(active), int(strict_mode), int(goal_id)),
            )
            gid = int(goal_id)
        else:
            cur = con.execute(
                "INSERT INTO goals(name, target_mins, allowed, blocked, active, strict_mode, created_at) VALUES(?,?,?,?,?,?,?)",
                (name.strip() or "Focus Goal", int(target_mins), allowed, blocked, int(active), int(strict_mode), time.time()),
            )
            gid = int(cur.lastrowid)
        r = con.execute("SELECT * FROM goals WHERE id=?", (gid,)).fetchone()
    return _row_to_goal(r)


def activate_goal(goal_id: int):
    with connect() as con:
        con.execute("UPDATE goals SET active=0")
        con.execute("UPDATE goals SET active=1 WHERE id=?", (int(goal_id),))


def delete_goal(goal_id: int):
    with connect() as con:
        con.execute("DELETE FROM goals WHERE id=?", (int(goal_id),))
        if not con.execute("SELECT 1 FROM goals WHERE active=1").fetchone():
            con.execute("UPDATE goals SET active=1 WHERE id=(SELECT id FROM goals ORDER BY id DESC LIMIT 1)")


# ---------------- Events ----------------

def log_event(kind: str, state: str = "", app: str = "", title: str = "", duration: float = 0.0, message: str = ""):
    try:
        with connect() as con:
            con.execute(
                "INSERT INTO events(ts, kind, state, app, title, duration, message) VALUES(?,?,?,?,?,?,?)",
                (time.time(), kind, state, app, title, float(duration), message),
            )
    except sqlite3.Error as e:
        print(f"[db] event log failed: {e}")


def fetch_events(start: float, end: float, limit: int = 200) -> list[dict]:
    with connect() as con:
        rows = con.execute(
            "SELECT * FROM events WHERE ts>=? AND ts<? ORDER BY ts DESC LIMIT ?",
            (start, end, int(limit)),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------- App Limits ----------------

def list_limits() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM app_limits ORDER BY id DESC").fetchall()
    return [
        {
            "id": r["id"],
            "pattern": r["pattern"],
            "daily_limit_mins": r["daily_limit_mins"],
            "enabled": bool(r["enabled"]),
            "created_at": r["created_at"],
        }
        for r in rows
    ]


def save_limit(pattern: str, daily_limit_mins: int, enabled: bool = True, limit_id: int | None = None) -> dict:
    pat = (pattern or "").strip()
    if not pat:
        raise ValueError("Pattern required")
    with connect() as con:
        if limit_id:
            con.execute(
                "UPDATE app_limits SET pattern=?, daily_limit_mins=?, enabled=? WHERE id=?",
                (pat, int(daily_limit_mins), int(enabled), int(limit_id)),
            )
            lid = int(limit_id)
        else:
            cur = con.execute(
                "INSERT INTO app_limits(pattern, daily_limit_mins, enabled, created_at) VALUES(?,?,?,?)",
                (pat, int(daily_limit_mins), int(enabled), time.time()),
            )
            lid = int(cur.lastrowid)
        r = con.execute("SELECT * FROM app_limits WHERE id=?", (lid,)).fetchone()
    return {
        "id": r["id"],
        "pattern": r["pattern"],
        "daily_limit_mins": r["daily_limit_mins"],
        "enabled": bool(r["enabled"]),
        "created_at": r["created_at"],
    }


def delete_limit(limit_id: int):
    with connect() as con:
        con.execute("DELETE FROM app_limits WHERE id=?", (int(limit_id),))
