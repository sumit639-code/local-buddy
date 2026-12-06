"""Lightweight FastAPI localhost backend for Focus Buddy."""
import csv
import ctypes
import ctypes.wintypes as wt
import datetime as dt
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel

import db
from activity import _normalize_pattern, extract_site, match_goal
from config import APP_HOST, APP_PORT, BASE, CALIB_PATH, DB_PATH, LABELS, LIVE_FRAME, SOUNDS_DIR, THUMBS, UNKNOWN
from notifier import format_duration, play_sound, send_notification
from train import train
import updater

UI_DIR = Path(__file__).resolve().parent / "ui"
app = FastAPI(title="Focus Buddy")

_engine = None
_last_ui_ping_db = 0.0
_cpu_sample = {"wall": time.perf_counter(), "proc": time.process_time(), "pct": 0.0}


class _PROCESS_MEMORY_COUNTERS(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD), ("PageFaultCount", wt.DWORD), ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t), ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t), ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def _process_metrics() -> dict:
    now_w, now_p = time.perf_counter(), time.process_time()
    dw = now_w - _cpu_sample["wall"]
    if dw >= 0.8:
        dp = max(0.0, now_p - _cpu_sample["proc"])
        cores = max(1, os.cpu_count() or 1)
        _cpu_sample["pct"] = round(min(100.0, 100.0 * dp / (dw * cores)), 2)
        _cpu_sample["wall"] = now_w
        _cpu_sample["proc"] = now_p

    ram_mb, peak_ram_mb = 0.0, 0.0
    if sys.platform == "win32":
        try:
            k = ctypes.windll.kernel32
            p = ctypes.windll.psapi
            k.GetCurrentProcess.restype = wt.HANDLE
            p.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(_PROCESS_MEMORY_COUNTERS), wt.DWORD]
            p.GetProcessMemoryInfo.restype = wt.BOOL
            pmc = _PROCESS_MEMORY_COUNTERS()
            pmc.cb = ctypes.sizeof(pmc)
            if p.GetProcessMemoryInfo(k.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb):
                ram_mb = round(pmc.WorkingSetSize / (1024 * 1024), 1)
                peak_ram_mb = round(pmc.PeakWorkingSetSize / (1024 * 1024), 1)
        except Exception:
            pass

    db_bytes = DB_PATH.stat().st_size if DB_PATH.exists() else 0
    wal_path = DB_PATH.with_name(DB_PATH.name + "-wal")
    if wal_path.exists():
        db_bytes += wal_path.stat().st_size
    thumbs = list(THUMBS.glob("*.jpg")) if THUMBS.exists() else []
    thumbs_bytes = sum(t.stat().st_size for t in thumbs)
    with db.connect() as con:
        total_rows = int(con.execute("SELECT COUNT(*) FROM samples").fetchone()[0])
    snap = _engine.snapshot() if _engine is not None else {}
    return {
        "ram_mb": ram_mb,
        "peak_ram_mb": peak_ram_mb,
        "cpu_pct": _cpu_sample["pct"],
        "threads": threading.active_count(),
        "db_mb": round(db_bytes / (1024 * 1024), 2),
        "total_rows": total_rows,
        "thumbs_count": len(thumbs),
        "thumbs_mb": round(thumbs_bytes / (1024 * 1024), 2),
        "camera_status": snap.get("camera_status", "unknown"),
    }


def set_engine(engine):
    global _engine
    _engine = engine


def _day_bounds(day_str: str | None) -> tuple[float, float]:
    d = dt.date.fromisoformat(day_str) if day_str else dt.date.today()
    s = dt.datetime.combine(d, dt.time.min).timestamp()
    return s, s + 86400


def _touch_ui():
    global _last_ui_ping_db
    now = time.time()
    if now - _last_ui_ping_db >= 5.0:
        _last_ui_ping_db = now
        db.update_settings({"ui_last_seen": now})


@app.get("/", response_class=HTMLResponse)
def index():
    _touch_ui()
    html_file = UI_DIR / "index.html"
    return HTMLResponse(html_file.read_text(encoding="utf-8"))


@app.get("/api/live.jpg")
def live_image():
    _touch_ui()
    if _engine is not None:
        jpg, ts = _engine.get_frame_jpg()
        if jpg is not None and (time.time() - ts) < 12:
            return Response(
                content=jpg,
                media_type="image/jpeg",
                headers={"Cache-Control": "no-store, max-age=0"},
            )
    if LIVE_FRAME.exists() and (time.time() - LIVE_FRAME.stat().st_mtime) < 12:
        return FileResponse(
            LIVE_FRAME,
            media_type="image/jpeg",
            headers={"Cache-Control": "no-store, max-age=0"},
        )
    raise HTTPException(status_code=404, detail="No live frame")


@app.get("/api/thumb/{name}")
def thumb_image(name: str):
    safe = Path(name).name
    path = THUMBS / safe
    if not path.exists():
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type="image/jpeg")


_SUMMARY_CACHE: dict[tuple, tuple[float, dict]] = {}


def _compute_day_summary(day: str | None, goal: dict | None) -> tuple[dict, dict | None]:
    goal_id = goal["id"] if goal else None
    key = (day or dt.date.today().isoformat(), goal_id)
    now = time.time()
    cached = _SUMMARY_CACHE.get(key)
    if cached and (now - cached[0]) < 3.0:
        return cached[1], None

    start, end = _day_bounds(day)
    df = db.fetch_range(start, end)
    if df.empty:
        summary = {
            "score": 0, "mins": {k: 0 for k in [*LABELS, UNKNOWN]},
            "on_goal_mins": 0.0, "longest_min": 0, "worst_hour": None,
            "timeline": [], "hourly": [], "apps": [],
        }
        _SUMMARY_CACHE[key] = (now, summary)
        return summary, df
    return None, df


@app.get("/api/live")
def api_live(day: str | None = None):
    _touch_ui()
    settings = db.get_settings()
    goal = db.get_active_goal()
    cached_summary, df = _compute_day_summary(day, goal)

    live_snap = _engine.snapshot() if _engine is not None else None
    if live_snap is None:
        if df is None:
            start, end = _day_bounds(day)
            df = db.fetch_range(start, end)
        if not df.empty:
            r = df.iloc[-1]
            live_snap = {
                "state": r["state"] or UNKNOWN,
                "source": r["source"] or "db",
                "conf": float(r["conf"] or 0.0),
                "app": r["app"] or "",
                "site": extract_site(r["app"] or "", r["title"] or ""),
                "title": r["title"] or "",
                "idle_sec": float(r["idle_sec"] or 0.0),
                "camera_status": "on" if settings.get("camera_enabled", True) else "off",
                "flag": r["flag"] or "",
                "goal_name": goal["name"] if goal else "",
                "goal_target_mins": goal["target_mins"] if goal else 120,
            }
        else:
            live_snap = {
                "state": "paused" if settings.get("tracking_paused") else "waiting",
                "source": "system",
                "conf": 0.0,
                "app": "",
                "site": "",
                "title": "",
                "idle_sec": 0.0,
                "camera_status": "off" if not settings.get("camera_enabled", True) else "waiting",
                "flag": "",
                "goal_name": goal["name"] if goal else "",
                "goal_target_mins": goal["target_mins"] if goal else 120,
            }

    if _engine is not None:
        jpg, ts = _engine.get_frame_jpg()
        live_snap["has_frame"] = jpg is not None and (time.time() - ts) < 10
    else:
        live_snap["has_frame"] = LIVE_FRAME.exists() and (time.time() - LIVE_FRAME.stat().st_mtime) < 10
    live_snap["has_frame"] = live_snap.get("has_frame", False)
    live_snap["camera_enabled"] = bool(settings.get("camera_enabled", True))
    live_snap["tracking_paused"] = bool(settings.get("tracking_paused", False))
    live_snap["snooze_secs"] = max(0, int(round(float(settings.get("notify_snooze_until", 0.0)) - time.time())))
    pomo_end = float(settings.get("pomo_end_ts", 0.0))
    pomo_st = settings.get("pomo_state", "idle")
    live_snap["pomo"] = {
        "state": pomo_st,
        "paused": bool(settings.get("pomo_paused", False)),
        "remaining_secs": (
            int(settings.get("pomo_paused_rem", 0))
            if settings.get("pomo_paused", False)
            else (max(0, int(round(pomo_end - time.time()))) if pomo_st in ("focus", "break") and pomo_end > 0 else 0)
        ),
        "focus_mins": int(settings.get("pomo_focus_mins", 25)),
        "break_mins": int(settings.get("pomo_break_mins", 5)),
        "cycles": int(settings.get("pomo_cycles", 0)),
        "auto_break": bool(settings.get("pomo_auto_break", True)),
        "show_sidebar": bool(settings.get("pomo_show_sidebar", True)),
        "overlay": bool(settings.get("pomo_overlay", True)),
    }

    if cached_summary is not None:
        live_snap["goal_mins_today"] = cached_summary["on_goal_mins"]
        return {"live": live_snap, "goal": goal, "summary": cached_summary}

    if df.empty:
        return {
            "live": live_snap,
            "goal": goal,
            "summary": {
                "score": 0, "mins": {k: 0 for k in [*LABELS, UNKNOWN]},
                "on_goal_mins": 0.0, "longest_min": 0, "worst_hour": None,
                "timeline": [], "hourly": [], "apps": [],
            },
        }

    df["shown"] = df["label"].fillna(df["state"]).fillna(UNKNOWN)
    counts = df["shown"].value_counts()
    # Include PC sleep/off gaps (> 30s between consecutive samples) in 'away'
    diffs = df["ts"].diff().fillna(0)
    sleep_gap_secs = float(diffs[diffs > 30].sum())
    mins = {k: round(float(counts.get(k, 0)) / 60.0, 1) for k in [*LABELS, UNKNOWN]}
    mins["away"] = round(mins["away"] + sleep_gap_secs / 60.0, 1)
    judged = sum(int(counts.get(k, 0)) for k in ("focused", "distracted", "chilling"))
    score = int(round(100 * int(counts.get("focused", 0)) / judged)) if judged else 0
    on_goal_secs = int((df["on_goal"].fillna(0) == 1).sum()) if "on_goal" in df.columns else int(counts.get("focused", 0))

    df["minute"] = (df["ts"] // 60 * 60)
    per_min = df.groupby("minute")["shown"].agg(lambda s: s.mode().iat[0]).reset_index()
    per_min["dt"] = [dt.datetime.fromtimestamp(t) for t in per_min["minute"]]
    per_min["hour"] = [d.hour for d in per_min["dt"]]

    bad = per_min[per_min["shown"] == "distracted"].groupby("hour").size()
    worst_hour = int(bad.idxmax()) if not bad.empty else None
    run = best = 0
    for s in per_min["shown"]:
        run = run + 1 if s == "focused" else 0
        best = max(best, run)

    timeline = [
        {"time": d.strftime("%H:%M"), "state": s}
        for d, s in zip(per_min["dt"], per_min["shown"])
    ]

    hourly_map = {}
    for h, st_val in zip(per_min["hour"], per_min["shown"]):
        hourly_map.setdefault(int(h), {"hour": int(h), "focused": 0, "distracted": 0, "chilling": 0, "away": 0, "unknown": 0})
        if st_val in hourly_map[int(h)]:
            hourly_map[int(h)][st_val] += 1
    hourly = [hourly_map[h] for h in sorted(hourly_map)]

    # Top apps / sites breakdown
    apps_list = []
    if "app" in df.columns:
        urls = df["url"].fillna("") if "url" in df.columns else [""] * len(df)
        df["site_name"] = [
            extract_site(a or "", t or "", u or "")
            for a, t, u in zip(df["app"].fillna(""), df["title"].fillna(""), urls)
        ]
        non_empty = df[df["site_name"] != "Unknown"]
        if not non_empty.empty:
            grp = non_empty.groupby(["site_name", "app"], dropna=False).agg(
                secs=("ts", "count"),
                focused_secs=("shown", lambda s: int((s == "focused").sum())),
                distracted_secs=("shown", lambda s: int((s == "distracted").sum())),
            ).reset_index().sort_values("secs", ascending=False).head(12)
            allowed_raw = goal["allowed"] if goal else ""
            blocked_raw = goal["blocked"] if goal else ""
            strict = bool(goal and goal.get("strict_mode", False))
            for _, row in grp.iterrows():
                gm = match_goal(str(row["app"] or ""), str(row["site_name"] or ""), allowed_raw, blocked_raw, "", strict)
                apps_list.append({
                    "site": row["site_name"],
                    "app": row["app"] or "",
                    "mins": round(float(row["secs"]) / 60.0, 1),
                    "secs": int(row["secs"]),
                    "focused_secs": int(row["focused_secs"]),
                    "distracted_secs": int(row["distracted_secs"]),
                    "category": gm,
                })

    live_snap["goal_mins_today"] = round(on_goal_secs / 60.0, 1)

    summary = {
        "score": score,
        "mins": mins,
        "on_goal_mins": round(on_goal_secs / 60.0, 1),
        "longest_min": best,
        "worst_hour": worst_hour,
        "timeline": timeline,
        "hourly": hourly,
        "apps": apps_list,
    }
    key = (day or dt.date.today().isoformat(), goal["id"] if goal else None)
    _SUMMARY_CACHE[key] = (time.time(), summary)

    return {
        "live": live_snap,
        "goal": goal,
        "summary": summary,
    }


@app.get("/api/logs")
def api_logs(day: str | None = None, filter: str = "all"):
    start, end = _day_bounds(day)
    df = db.fetch_range(start, end)
    segments = []
    if not df.empty:
        df["shown"] = df["label"].fillna(df["state"]).fillna(UNKNOWN)
        gap = df["ts"].diff().fillna(0) > 10
        state_chg = df["shown"] != df["shown"].shift()
        df["seg"] = (gap | state_chg).cumsum()
        prev_end_ts = None
        for _, g in df.groupby("seg"):
            seg_start = float(g["ts"].min())
            seg_end = float(g["ts"].max())
            if prev_end_ts is not None and (seg_start - prev_end_ts) > 30:
                gap_s = int(round(seg_start - prev_end_ts))
                if filter in ("all", "away_distracted", "away"):
                    segments.append({
                        "from": dt.datetime.fromtimestamp(prev_end_ts).strftime("%H:%M:%S"),
                        "to": dt.datetime.fromtimestamp(seg_start).strftime("%H:%M:%S"),
                        "duration": format_duration(gap_s),
                        "secs": gap_s,
                        "state": "away",
                        "app": "PC Sleep",
                        "site": "PC Sleep",
                        "flags": "pc_sleep",
                    })
            prev_end_ts = seg_end

            st_val = g["shown"].iat[0]
            if filter == "away_distracted" and st_val not in ("away", "distracted"):
                continue
            elif filter not in ("all", "away_distracted") and st_val != filter:
                continue
            dur_s = max(1, int(round(seg_end - seg_start)) + 1)
            flags_txt = ", ".join(sorted(set(g["flag"].fillna("").str.cat(sep=",").split(",")) - {""}))
            app_val = ""
            site_val = ""
            if "app" in g.columns and not g["app"].dropna().empty:
                app_val = str(g["app"].mode().iat[0] or "")
                title_val = str(g["title"].mode().iat[0] or "") if "title" in g.columns and not g["title"].dropna().empty else ""
                url_val = str(g["url"].mode().iat[0] or "") if "url" in g.columns and not g["url"].dropna().empty else ""
                site_val = extract_site(app_val, title_val, url_val)
            segments.append({
                "from": dt.datetime.fromtimestamp(float(g["ts"].min())).strftime("%H:%M:%S"),
                "to": dt.datetime.fromtimestamp(float(g["ts"].max())).strftime("%H:%M:%S"),
                "duration": format_duration(dur_s),
                "secs": dur_s,
                "state": st_val,
                "app": app_val,
                "site": site_val,
                "flags": flags_txt,
            })
        segments.reverse()

    raw_events = db.fetch_events(start, end, limit=120)
    events = [
        {
            "time": dt.datetime.fromtimestamp(e["ts"]).strftime("%H:%M:%S"),
            "kind": e["kind"],
            "state": e["state"],
            "app": e["app"],
            "title": e["title"],
            "duration": format_duration(e["duration"]) if e["duration"] else "",
            "message": e["message"],
        }
        for e in raw_events
    ]
    return {"segments": segments[:200], "events": events, "resources": _process_metrics()}


@app.get("/api/improve")
def api_improve(day: str | None = None):
    start, end = _day_bounds(day)
    df = db.fetch_range(start, end)
    if cached_summary is not None:
        live_snap["goal_mins_today"] = cached_summary["on_goal_mins"]
        return {"live": live_snap, "goal": goal, "summary": cached_summary}

    if df.empty:
        return {"total_secs": 0, "pct": 0.0, "clusters": []}
    todo = df[df["label"].isna() & ((df["state"] == UNKNOWN) | (df["flag"].fillna("") != ""))].copy()
    pct = round(100.0 * len(todo) / len(df), 1)
    if todo.empty:
        return {"total_secs": 0, "pct": 0.0, "clusters": []}
    todo["cluster"] = (todo["ts"].diff().fillna(999) > 60).cumsum()
    clusters = []
    for cid, g in list(todo.groupby("cluster"))[:20]:
        thumbs = [Path(t).name for t in g["thumb"].dropna() if Path(t).exists()]
        flags = sorted(set(g["flag"].fillna("").str.cat(sep=",").split(",")) - {""})
        clusters.append({
            "cid": int(cid),
            "ids": [int(x) for x in g["id"].tolist()],
            "from": dt.datetime.fromtimestamp(float(g["ts"].min())).strftime("%H:%M:%S"),
            "to": dt.datetime.fromtimestamp(float(g["ts"].max())).strftime("%H:%M:%S"),
            "secs": int(len(g)),
            "flags": flags or ["unclear"],
            "thumb": f"/api/thumb/{thumbs[0]}" if thumbs else None,
        })
    return {"total_secs": int(len(todo)), "pct": pct, "clusters": clusters}


class LabelReq(BaseModel):
    ids: list[int] | None = None
    start_ts: float | None = None
    end_ts: float | None = None
    label: str


@app.post("/api/label")
def api_label(req: LabelReq):
    if req.label not in LABELS:
        raise HTTPException(status_code=400, detail="Invalid label")
    if req.ids is not None:
        n = db.set_labels_by_ids(req.ids, req.label)
    elif req.start_ts is not None and req.end_ts is not None:
        n = db.set_label(req.start_ts, req.end_ts, req.label)
    else:
        raise HTTPException(status_code=400, detail="Provide ids or start_ts/end_ts")
    return {"updated": n}


class ControlReq(BaseModel):
    camera_enabled: bool | None = None
    tracking_paused: bool | None = None
    idle_sleep_sec: int | None = None
    go_away: bool | None = None
    snooze_mins: float | None = None


@app.post("/api/control")
def api_control(req: ControlReq):
    patch = {k: v for k, v in req.model_dump().items() if v is not None and k not in ("go_away", "snooze_mins")}
    if req.go_away:
        patch["away_sleep_req"] = time.time()
        patch["camera_enabled"] = True
    if req.snooze_mins is not None:
        patch["notify_snooze_until"] = (time.time() + req.snooze_mins * 60.0) if req.snooze_mins > 0 else 0.0
    s = db.update_settings(patch)
    return {"ok": True, "settings": s}


@app.post("/api/calibrate")
def api_calibrate():
    recent = db.fetch_range(time.time() - 20, time.time() + 1)
    ok_rows = recent[(recent["face"] == 1) & (recent["nfaces"] == 1)] if not recent.empty else recent
    if len(ok_rows) < 8:
        return {"ok": False, "msg": "Need at least 8s of clear face view in the last 20s. Look at the screen and retry."}
    calib = {
        "yaw": float(ok_rows["yaw"].median()),
        "pitch": float(ok_rows["pitch"].median()),
        "ear": float(ok_rows["ear"].median()),
    }
    CALIB_PATH.write_text(json.dumps(calib, indent=2))
    return {"ok": True, "calib": calib, "msg": "Calibrated to your current position!"}


@app.get("/api/goals")
def api_goals():
    return {"goals": db.list_goals()}


class GoalReq(BaseModel):
    id: int | None = None
    name: str
    target_mins: int = 120
    allowed: str = ""
    blocked: str = ""
    active: bool = True
    strict_mode: bool = False


@app.post("/api/goals")
def api_save_goal(req: GoalReq):
    g = db.save_goal(req.name, req.target_mins, req.allowed, req.blocked, req.id, req.active, req.strict_mode)
    return {"ok": True, "goal": g}


@app.post("/api/goals/{goal_id}/activate")
def api_activate_goal(goal_id: int):
    db.activate_goal(goal_id)
    return {"ok": True}


@app.delete("/api/goals/{goal_id}")
def api_delete_goal(goal_id: int):
    db.delete_goal(goal_id)
    return {"ok": True}


@app.get("/api/settings")
def api_get_settings():
    return db.get_settings()


@app.post("/api/settings")
def api_set_settings(patch: dict):
    s = db.update_settings(patch)
    return {"ok": True, "settings": s}


class TestNotifyReq(BaseModel):
    kind: str = "distracted_app"


@app.post("/api/notify/test")
def api_test_notify(req: TestNotifyReq):
    s = db.get_settings()
    g = db.get_active_goal()
    title, msg = send_notification(req.kind, s, {
        "site": "YouTube", "app": "chrome.exe", "duration": "45s",
        "state": "distracted", "goal": g["name"] if g else "Deep Work",
    })
    return {"ok": True, "title": title, "message": msg}


@app.post("/api/sound/upload")
async def api_sound_upload(file: UploadFile = File(...)):
    safe = Path(file.filename or "notify.wav").name
    ext = Path(safe).suffix.lower()
    if ext not in (".wav", ".mp3"):
        raise HTTPException(status_code=400, detail="Only .wav or .mp3 supported")
    dest = SOUNDS_DIR / safe
    data = await file.read()
    if not data or len(data) > 10 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="File empty or >10MB")
    dest.write_bytes(data)
    s = db.update_settings({"notify_sound_file": safe, "notify_sound_enabled": True})
    return {"ok": True, "file": safe, "settings": s}


@app.post("/api/sound/test")
def api_sound_test():
    play_sound(db.get_settings())
    return {"ok": True}


class TrainReq(BaseModel):
    from_rules: bool = False


@app.post("/api/train")
def api_train(req: TrainReq):
    return train(req.from_rules)


# ---------------- Pomodoro ----------------

_overlay_proc = None


def _launch_overlay():
    global _overlay_proc
    if _overlay_proc is not None and _overlay_proc.poll() is None:
        return
    script = BASE / "timer_overlay.py"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        _overlay_proc = subprocess.Popen(
            [sys.executable, str(script)],
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        pass


class PomoReq(BaseModel):
    action: str  # start | pause | resume | break | stop | config | overlay
    focus_mins: int | None = None
    break_mins: int | None = None
    auto_break: bool | None = None
    show_sidebar: bool | None = None
    overlay: bool | None = None


@app.post("/api/pomodoro")
def api_pomodoro(req: PomoReq):
    s = db.get_settings()
    fm = max(1, int(req.focus_mins or s.get("pomo_focus_mins", 25)))
    bm = max(1, int(req.break_mins or s.get("pomo_break_mins", 5)))
    now = time.time()
    patch = {"pomo_focus_mins": fm, "pomo_break_mins": bm}
    if req.auto_break is not None:
        patch["pomo_auto_break"] = bool(req.auto_break)
    if req.show_sidebar is not None:
        patch["pomo_show_sidebar"] = bool(req.show_sidebar)
    if req.overlay is not None:
        patch["pomo_overlay"] = bool(req.overlay)

    if req.action == "start":
        patch.update({"pomo_state": "focus", "pomo_paused": False, "pomo_paused_rem": 0, "pomo_end_ts": now + fm * 60.0})
    elif req.action == "pause":
        if s.get("pomo_state") in ("focus", "break") and not s.get("pomo_paused"):
            rem = max(0, int(round(float(s.get("pomo_end_ts", 0)) - now)))
            patch.update({"pomo_paused": True, "pomo_paused_rem": rem})
    elif req.action == "resume":
        if s.get("pomo_state") in ("focus", "break") and s.get("pomo_paused"):
            rem = int(s.get("pomo_paused_rem", fm * 60))
            patch.update({"pomo_paused": False, "pomo_end_ts": now + rem})
    elif req.action == "break":
        patch.update({"pomo_state": "break", "pomo_paused": False, "pomo_paused_rem": 0, "pomo_end_ts": now + bm * 60.0})
    elif req.action == "stop":
        patch.update({"pomo_state": "idle", "pomo_paused": False, "pomo_paused_rem": 0, "pomo_end_ts": 0.0})
    elif req.action == "overlay":
        patch["pomo_overlay"] = True

    updated = db.update_settings(patch)
    if updated.get("pomo_overlay") and req.action in ("start", "break", "resume", "overlay"):
        _launch_overlay()
    return {"ok": True, "settings": updated}


# ---------------- App Limits ----------------

@app.get("/api/limits")
def api_list_limits():
    limits = db.list_limits()
    day_start = dt.datetime.combine(dt.date.today(), dt.time.min).timestamp()
    with db.connect() as con:
        for lim in limits:
            pat = _normalize_pattern(lim["pattern"])
            if pat:
                secs = con.execute(
                    "SELECT COUNT(*) FROM samples WHERE ts>=? AND "
                    "(LOWER(app) LIKE ? OR LOWER(title) LIKE ? OR LOWER(url) LIKE ?)",
                    (day_start, f"%{pat}%", f"%{pat}%", f"%{pat}%"),
                ).fetchone()[0]
            else:
                secs = 0
            lim["used_mins"] = round(secs / 60.0, 1)
    return {"limits": limits}


class LimitReq(BaseModel):
    id: int | None = None
    pattern: str
    daily_limit_mins: int = 30
    enabled: bool = True


@app.post("/api/limits")
def api_save_limit(req: LimitReq):
    lim = db.save_limit(req.pattern, req.daily_limit_mins, req.enabled, req.id)
    return {"ok": True, "limit": lim}


@app.delete("/api/limits/{limit_id}")
def api_delete_limit(limit_id: int):
    db.delete_limit(limit_id)
    return {"ok": True}


# ---------------- Reports & CSV Export ----------------

@app.get("/api/report")
def api_report(range: str = "week", anchor: str | None = None):
    end_d = dt.date.fromisoformat(anchor) if anchor else dt.date.today()
    n_days = 30 if range == "month" else 7
    start_d = end_d - dt.timedelta(days=n_days - 1)
    start_ts = dt.datetime.combine(start_d, dt.time.min).timestamp()
    end_ts = dt.datetime.combine(end_d, dt.time.min).timestamp() + 86400
    df = db.fetch_range(start_ts, end_ts)

    days_map = {}
    cur = start_d
    while cur <= end_d:
        days_map[cur.isoformat()] = {
            "date": cur.isoformat(), "label": cur.strftime("%m/%d"),
            "focused": 0.0, "distracted": 0.0, "chilling": 0.0, "away": 0.0, "score": 0,
        }
        cur += dt.timedelta(days=1)

    top_apps = []
    totals = {"focused": 0.0, "distracted": 0.0, "chilling": 0.0, "away": 0.0, "on_goal": 0.0}
    if not df.empty:
        df["shown"] = df["label"].fillna(df["state"]).fillna(UNKNOWN)
        df["day"] = [dt.datetime.fromtimestamp(t).date().isoformat() for t in df["ts"]]
        for d_str, g in df.groupby("day"):
            if d_str not in days_map:
                continue
            vc = g["shown"].value_counts()
            f_m = round(float(vc.get("focused", 0)) / 60.0, 1)
            d_m = round(float(vc.get("distracted", 0)) / 60.0, 1)
            c_m = round(float(vc.get("chilling", 0)) / 60.0, 1)
            a_m = round(float(vc.get("away", 0)) / 60.0, 1)
            judged = int(vc.get("focused", 0) + vc.get("distracted", 0) + vc.get("chilling", 0))
            sc = int(round(100 * int(vc.get("focused", 0)) / judged)) if judged else 0
            days_map[d_str].update(focused=f_m, distracted=d_m, chilling=c_m, away=a_m, score=sc)

        vc_all = df["shown"].value_counts()
        totals["focused"] = round(float(vc_all.get("focused", 0)) / 60.0, 1)
        totals["distracted"] = round(float(vc_all.get("distracted", 0)) / 60.0, 1)
        totals["chilling"] = round(float(vc_all.get("chilling", 0)) / 60.0, 1)
        totals["away"] = round(float(vc_all.get("away", 0)) / 60.0, 1)
        if "on_goal" in df.columns:
            totals["on_goal"] = round(float((df["on_goal"].fillna(0) == 1).sum()) / 60.0, 1)

        if "app" in df.columns:
            urls = df["url"].fillna("") if "url" in df.columns else [""] * len(df)
            df["site_name"] = [
                extract_site(a or "", t or "", u or "")
                for a, t, u in zip(df["app"].fillna(""), df["title"].fillna(""), urls)
            ]
            sub = df[df["site_name"] != "Unknown"]
            if not sub.empty:
                grp = sub.groupby("site_name").size().sort_values(ascending=False).head(10)
                top_apps = [{"site": k, "mins": round(float(v) / 60.0, 1)} for k, v in grp.items()]

    days = list(days_map.values())
    active_days = [d["score"] for d in days if (d["focused"] + d["distracted"] + d["chilling"]) > 0]
    avg_score = int(round(sum(active_days) / len(active_days))) if active_days else 0
    return {"range": range, "days": days, "totals": totals, "avg_score": avg_score, "top_apps": top_apps}


@app.get("/api/export.csv")
def api_export_csv(start: str | None = None, end: str | None = None):
    d1 = dt.date.fromisoformat(start) if start else (dt.date.today() - dt.timedelta(days=6))
    d2 = dt.date.fromisoformat(end) if end else dt.date.today()
    s_ts = dt.datetime.combine(d1, dt.time.min).timestamp()
    e_ts = dt.datetime.combine(d2, dt.time.min).timestamp() + 86400
    df = db.fetch_range(s_ts, e_ts)

    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["timestamp", "local_time", "state", "source", "app", "site", "url", "on_goal", "idle_sec", "flag"])
    if not df.empty:
        urls = df["url"].fillna("") if "url" in df.columns else [""] * len(df)
        for (_, r), u in zip(df.iterrows(), urls):
            app_v = r.get("app") or ""
            title_v = r.get("title") or ""
            w.writerow([
                round(float(r["ts"]), 2),
                dt.datetime.fromtimestamp(float(r["ts"])).strftime("%Y-%m-%d %H:%M:%S"),
                r.get("label") or r.get("state") or "",
                r.get("source") or "",
                app_v,
                extract_site(app_v, title_v, u or ""),
                u or "",
                int(r.get("on_goal") or 0),
                round(float(r.get("idle_sec") or 0), 1),
                r.get("flag") or "",
            ])
    fname = f"focus-buddy-{d1.isoformat()}-to-{d2.isoformat()}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


# ---------------- Windows Auto-Start ----------------

_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_RUN_NAME = "FocusBuddy"


def _autostart_cmd() -> str:
    pyw = BASE / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw if pyw.exists() else Path(sys.executable))
    return f'"{exe}" "{BASE / "tray.py"}"'


@app.get("/api/autostart")
def api_get_autostart():
    if sys.platform != "win32":
        return {"enabled": False, "supported": False}
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_READ) as k:
            winreg.QueryValueEx(k, _RUN_NAME)
            return {"enabled": True, "supported": True}
    except OSError:
        return {"enabled": False, "supported": True}


class AutoStartReq(BaseModel):
    enabled: bool


@app.post("/api/autostart")
def api_set_autostart(req: AutoStartReq):
    if sys.platform != "win32":
        return {"enabled": False, "supported": False}
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if req.enabled:
            winreg.SetValueEx(k, _RUN_NAME, 0, winreg.REG_SZ, _autostart_cmd())
        else:
            try:
                winreg.DeleteValue(k, _RUN_NAME)
            except FileNotFoundError:
                pass
    return {"enabled": req.enabled, "supported": True}


# ---------------- GitHub Updates ----------------

@app.get("/api/update/status")
def api_update_status():
    s = db.get_settings()
    repo = s.get("update_repo") or updater.detect_github_repo()
    return {
        "repo": repo,
        "branch": s.get("update_branch", "main"),
        "auto_check": bool(s.get("update_auto_check", True)),
        "local": updater.get_local_version(),
    }


class UpdateCheckReq(BaseModel):
    repo: str | None = None
    branch: str | None = None
    auto_check: bool | None = None


@app.post("/api/update/check")
def api_update_check(req: UpdateCheckReq):
    s = db.get_settings()
    patch = {}
    if req.repo is not None:
        patch["update_repo"] = req.repo.strip()
    if req.branch is not None:
        patch["update_branch"] = req.branch.strip() or "main"
    if req.auto_check is not None:
        patch["update_auto_check"] = bool(req.auto_check)
    if patch:
        s = db.update_settings(patch)
    repo = s.get("update_repo") or updater.detect_github_repo()
    return updater.check_for_updates(repo, s.get("update_branch", "main"))


@app.post("/api/update/apply")
def api_update_apply(req: UpdateCheckReq):
    s = db.get_settings()
    repo = (req.repo or s.get("update_repo") or updater.detect_github_repo()).strip()
    branch = (req.branch or s.get("update_branch") or "main").strip()
    res = updater.apply_update(repo, branch)
    if res.get("ok"):
        if _engine is not None:
            _engine.stop()
        updater.schedule_restart()
    return res


if __name__ == "__main__":
    import uvicorn
    from capture import CaptureEngine

    eng = CaptureEngine(quiet=False)
    set_engine(eng)
    t = threading.Thread(target=eng.run, daemon=True)
    t.start()
    try:
        uvicorn.run(app, host=APP_HOST, port=APP_PORT, log_level="warning")
    finally:
        eng.stop()
