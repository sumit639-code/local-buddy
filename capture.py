"""Low-resource background tracker: webcam + active app/site + idle auto-sleep + notifications."""
import argparse
import collections
import datetime as dt
import os
import signal
import threading
import time

import cv2
import joblib
import numpy as np

import db
from activity import (_normalize_pattern, extract_site, get_active_context, get_active_window,
                      get_idle_seconds, is_audio_playing, is_screen_locked, match_goal)
from config import (CALIB_PATH, CAMERA_SOURCE, CONF_MIN, LIVE_FRAME, LOW_LIGHT, MODEL_PATH,
                    SAMPLE_EVERY, SAVE_FLAGGED_THUMBS, THUMB_EVERY, THUMBS, UNKNOWN, WINDOW,
                    load_calib)
from detector import Detector
from features import to_vector, window_features
from notifier import format_duration, send_notification
from rules import rule_state


class ModelHolder:
    """Reloads model.joblib automatically when you retrain, no restart needed."""
    def __init__(self):
        self.mtime, self.bundle = 0, None

    def get(self):
        try:
            m = MODEL_PATH.stat().st_mtime
        except OSError:
            return None
        if m != self.mtime:
            try:
                self.bundle = joblib.load(MODEL_PATH)
                self.mtime = m
                print("[model] loaded")
            except Exception as e:
                print(f"[model] could not load, using rules: {e}")
                self.bundle, self.mtime = None, m
        return self.bundle


def open_camera():
    cap = cv2.VideoCapture(CAMERA_SOURCE)
    return cap if cap.isOpened() else None


def decide(win, calib, holder):
    f = window_features(*zip(*win), calib) if win else None
    bundle = holder.get()
    if bundle is not None:
        try:
            proba = bundle["model"].predict_proba([to_vector(f)])[0]
            i = int(np.argmax(proba))
            return bundle["model"].classes_[i], float(proba[i]), "model"
        except Exception as e:
            print(f"[model] predict failed, using rules: {e}")
    state, conf = rule_state(f)
    return state, conf, "rules"


class CaptureEngine:
    """Runs the 1 Hz capture + app + idle loop; supports clean threading & camera auto-sleep."""
    def __init__(self, quiet: bool = False):
        self.quiet = quiet
        self.stop_event = threading.Event()
        self.live_state = {
            "state": "starting",
            "source": "system",
            "conf": 0.0,
            "app": "",
            "site": "",
            "title": "",
            "idle_sec": 0.0,
            "camera_status": "starting",  # on | sleep | off | error
            "goal_name": "",
            "goal_mins_today": 0.0,
            "goal_target_mins": 120,
            "flag": "",
        }
        self._lock = threading.Lock()
        self._live_jpg: bytes | None = None
        self._live_jpg_ts: float = 0.0

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.live_state)

    def get_frame_jpg(self) -> tuple[bytes | None, float]:
        with self._lock:
            return self._live_jpg, self._live_jpg_ts

    def stop(self):
        self.stop_event.set()

    def _set_live(self, **kw):
        with self._lock:
            self.live_state.update(kw)

    def run(self):
        det = Detector()
        holder = ModelHolder()
        calib = load_calib()
        calib_mtime = CALIB_PATH.stat().st_mtime if CALIB_PATH.exists() else 0

        win = collections.deque(maxlen=WINDOW)
        cap = None
        fails = 0
        last_sample = 0.0
        last_thumb = 0.0
        last_cfg_refresh = 0.0
        settings = db.get_settings()
        goal = db.get_active_goal()

        camera_sleeping = False
        away_no_face_since = None
        last_away_req = float(settings.get("away_sleep_req", 0.0))
        sleep_grace_until = 0.0

        # Notification tracking
        off_since = None
        off_state = None
        return_since = None
        distracted_app_since = None
        distracted_app_site = None
        distracted_app_last_sent = 0.0
        distracted_cam_since = None
        distracted_cam_notified = False
        away_notify_count = 0
        away_last_sent = 0.0
        goal_hit_day = None
        goal_hit_id = None
        limit_last_sent: dict[int, float] = {}
        ignore_audio_until = 0.0
        last_state = None
        last_notify = 0.0
        last_app_notify = 0.0
        last_return_notify = 0.0

        print("Watching... Ctrl+C to stop.")
        try:
            while not self.stop_event.is_set():
                try:
                    now = time.time()
                    if now - last_cfg_refresh >= 2.0:
                        settings = db.get_settings()
                        goal = db.get_active_goal()
                        last_cfg_refresh = now
                        if CALIB_PATH.exists():
                            cm = CALIB_PATH.stat().st_mtime
                            if cm != calib_mtime:
                                calib = load_calib()
                                calib_mtime = cm
                                print("[calib] reloaded", calib)

                    paused = bool(settings.get("tracking_paused", False))
                    away_req = float(settings.get("away_sleep_req", 0.0))
                    if away_req > last_away_req:
                        last_away_req = away_req
                        camera_sleeping = True
                        sleep_grace_until = now + 3.0
                        away_no_face_since = None
                        if off_since is None:
                            off_since = now
                        off_state = "away"
                        db.log_event("sleep", state="away", message="Stepped away (Camera OFF)")
                        print("[camera] manual away -> sleeping camera until input")

                    cam_wanted = bool(settings.get("camera_enabled", True)) and not paused and not camera_sleeping

                    # Handle camera release/open transitions
                    if not cam_wanted and cap is not None:
                        cap.release()
                        cap = None
                        fails = 0
                        with self._lock:
                            self._live_jpg = None

                    if paused:
                        self._set_live(state="paused", camera_status="paused", source="system")
                        time.sleep(0.5)
                        continue

                    idle_sec = get_idle_seconds()
                    idle_thr = float(settings.get("idle_sleep_sec", 60))

                    # Auto-wake from camera sleep on mouse/keyboard activity (after grace window)
                    if camera_sleeping:
                        if now >= sleep_grace_until and idle_sec < 1.5:
                            camera_sleeping = False
                            away_no_face_since = None
                            db.log_event("wake", state="focused", message="Input detected — camera resumed")
                            print("[camera] input detected -> waking camera")
                            cam_wanted = bool(settings.get("camera_enabled", True))
                        else:
                            if now - last_sample >= SAMPLE_EVERY:
                                last_sample = now
                                app, title, url = get_active_context()
                                row = {
                                    "ts": now, "face": 0, "nfaces": 0, "state": "away",
                                    "source": "idle", "conf": 1.0, "flag": "cam_sleep",
                                    "app": app, "title": title, "url": url, "idle_sec": idle_sec,
                                    "goal_id": goal["id"] if goal else None, "on_goal": 0,
                                }
                                db.insert_sample(row)
                                self._set_live(
                                    state="away", source="idle", conf=1.0, app=app,
                                    site=extract_site(app, title, url), title=title,
                                    idle_sec=idle_sec, camera_status="sleep", flag="cam_sleep",
                                    goal_name=goal["name"] if goal else "",
                                    goal_target_mins=goal["target_mins"] if goal else 120,
                                )
                            time.sleep(0.4)
                            continue

                    if cam_wanted and cap is None:
                        cap = open_camera()
                        if cap is None:
                            time.sleep(2.0)
                            cap = open_camera()
                            if cap is None:
                                app, title = get_active_window()
                                db.insert_sample({
                                    "ts": time.time(), "face": 0, "nfaces": 0, "state": UNKNOWN,
                                    "source": "system", "conf": 0.0, "flag": "camera_error",
                                    "app": app, "title": title, "idle_sec": idle_sec,
                                    "goal_id": goal["id"] if goal else None, "on_goal": 0,
                                })
                                self._set_live(state=UNKNOWN, camera_status="error", flag="camera_error")
                                continue

                    frame = None
                    if cap is not None:
                        ok, frame = cap.read()
                        if not ok:
                            fails += 1
                            if fails >= 10:
                                cap.release()
                                cap, fails = None, 0
                            time.sleep(0.25)
                            continue
                        fails = 0

                    if now - last_sample < SAMPLE_EVERY:
                        time.sleep(0.05)
                        continue
                    last_sample = now

                    app, title, url = get_active_context()
                    site = extract_site(app, title, url)
                    g_match = match_goal(
                        app, title,
                        goal["allowed"] if goal else "",
                        goal["blocked"] if goal else "",
                        url,
                        bool(goal and goal.get("strict_mode", False)),
                    )

                    m = {"face": 0, "nfaces": 0, "yaw": None, "pitch": None, "ear": None,
                         "phone": 0, "motion": 0.0, "brightness": 0.0}
                    flags = []
                    thumb = None
                    cam_status = "off"

                    if frame is not None:
                        cam_status = "on"
                        try:
                            m = det.process(frame)
                        except Exception as e:
                            print(f"[detector] frame failed: {e}")
                            continue

                        nan = float("nan")
                        win.append((
                            m["face"],
                            m["yaw"] if m["yaw"] is not None else nan,
                            m["pitch"] if m["pitch"] is not None else nan,
                            m["ear"] if m["ear"] is not None else nan,
                            m["phone"],
                            m["motion"],
                        ))

                        if m["brightness"] < LOW_LIGHT:
                            flags.append("low_light")
                        if m["nfaces"] > 1:
                            flags.append("multi_face")

                        state, conf, source = decide(win, calib, holder)
                        if "low_light" in flags:
                            state = UNKNOWN
                        elif source == "model" and conf < CONF_MIN:
                            state = UNKNOWN
                            flags.append("low_conf")

                        # Combine with lock screen, input idle & goal rules
                        if is_screen_locked(app):
                            state, conf, source = "away", 1.0, "lock"
                            flags.append("screen_locked")
                        elif idle_sec >= idle_thr and m["face"] == 0:
                            state, conf, source = "away", 1.0, "idle"
                        elif g_match == "blocked":
                            state, conf, source = "distracted", 0.95, "goal"
                            flags.append("blocked_app")

                        # Auto-sleep check: idle >= threshold AND no face >= threshold
                        if m["face"] == 0 and idle_sec >= idle_thr:
                            if away_no_face_since is None:
                                away_no_face_since = now - min(idle_sec, 1.0)
                            elif (now - away_no_face_since) >= idle_thr:
                                camera_sleeping = True
                                db.log_event("sleep", state="away", message=f"Camera slept (idle + away {int(idle_thr)}s)")
                                print(f"[camera] idle + no face for {int(idle_thr)}s -> sleeping camera")
                        else:
                            away_no_face_since = None

                        # Encode live preview into RAM ONLY when UI is active (no disk locks!)
                        ui_active = (now - float(settings.get("ui_last_seen", 0.0))) < 15.0
                        if ui_active:
                            ok_jpg, buf = cv2.imencode(".jpg", cv2.resize(frame, (240, 180)), [cv2.IMWRITE_JPEG_QUALITY, 78])
                            if ok_jpg:
                                with self._lock:
                                    self._live_jpg = buf.tobytes()
                                    self._live_jpg_ts = now
                        else:
                            with self._lock:
                                self._live_jpg = None

                        if SAVE_FLAGGED_THUMBS and (state == UNKNOWN or flags) and (now - last_thumb > THUMB_EVERY):
                            path = THUMBS / f"{int(now)}.jpg"
                            if cv2.imwrite(str(path), cv2.resize(frame, (160, 120))):
                                thumb, last_thumb = str(path), now
                    else:
                        # Smart App-Only mode (camera turned off)
                        away_no_face_since = None
                        app_idle_thr = float(settings.get("app_idle_away_sec", 180))
                        keep_audio = bool(settings.get("app_audio_keep_awake", True))
                        if is_screen_locked(app):
                            state, conf, source = "away", 1.0, "lock"
                            flags.append("screen_locked")
                        elif g_match == "blocked":
                            state, conf, source = "distracted", 0.95, "goal"
                            flags.append("blocked_app")
                        elif idle_sec >= app_idle_thr:
                            # Don't wake from an existing 'away' streak purely on audio (only real input < 3s wakes),
                            # and ignore Focus Buddy's own notification chime.
                            audio_ok = (
                                keep_audio
                                and now >= ignore_audio_until
                                and off_state != "away"
                                and is_audio_playing()
                            )
                            if audio_ok:
                                state, conf, source = "focused", 0.85, "media"
                            else:
                                state, conf, source = "away", 1.0, "idle"
                        else:
                            state, conf, source = "focused", 0.85, "app"

                    on_goal = int(state == "focused" and g_match != "blocked")
                    row = {
                        **m,
                        "ts": now,
                        "state": state,
                        "source": source,
                        "conf": conf,
                        "flag": ",".join(flags),
                        "thumb": thumb,
                        "app": app,
                        "title": title,
                        "url": url,
                        "idle_sec": idle_sec,
                        "goal_id": goal["id"] if goal else None,
                        "on_goal": on_goal,
                    }
                    db.insert_sample(row)

                    if state != last_state:
                        db.log_event("state", state=state, app=app, title=site, message=f"{last_state or 'start'} -> {state}")
                        print(f"[state] {time.strftime('%H:%M:%S')} {last_state} -> {state} ({site})")
                        last_state = state

                    # -------- Notifications Engine --------
                    snooze_until = float(settings.get("notify_snooze_until", 0.0))
                    notify_on = bool(settings.get("notify_enabled", True)) and (now >= snooze_until)
                    cooldown = float(settings.get("notify_cooldown_sec", 25))
                    goal_name = goal["name"] if goal else "Focus"

                    if state in ("distracted", "away", "chilling"):
                        if off_since is None:
                            off_since = now
                        off_state = state
                        return_since = None
                    elif state == "focused":
                        if off_since is not None:
                            if off_state == "distracted":
                                if return_since is None:
                                    return_since = now
                                confirm_sec = max(0.0, float(settings.get("return_confirm_sec", 4)) - 0.5)
                                if (now - return_since) < confirm_sec:
                                    # Wait for continuous focused confirmation before ending distraction streak
                                    pass
                                else:
                                    dur = return_since - off_since
                                    prev = off_state
                                    off_since, off_state, return_since = None, None, None
                                    distracted_app_since = None
                                    distracted_app_site = None
                                    distracted_app_last_sent = 0.0
                                    if (notify_on and settings.get("notify_on_return", True)
                                            and dur >= float(settings.get("return_min_sec", 5))
                                            and (now - last_return_notify) >= cooldown):
                                        _, msg = send_notification("return", settings, {
                                            "state": prev, "duration": format_duration(dur),
                                            "app": app, "site": site, "goal": goal_name,
                                        })
                                        ignore_audio_until = now + 2.5
                                        db.log_event("notify", state="focused", app=app, title=site, duration=dur, message=msg)
                                        last_return_notify = now
                            else:
                                dur = now - off_since
                                prev = off_state
                                off_since, off_state, return_since = None, None, None
                                if (notify_on and settings.get("notify_on_return", True)
                                        and dur >= float(settings.get("return_min_sec", 5))
                                        and (now - last_return_notify) >= cooldown):
                                    _, msg = send_notification("return", settings, {
                                        "state": prev, "duration": format_duration(dur),
                                        "app": app, "site": site, "goal": goal_name,
                                    })
                                    ignore_audio_until = now + 2.5
                                    db.log_event("notify", state="focused", app=app, title=site, duration=dur, message=msg)
                                    last_return_notify = now

                    # Distracted on blocked app/site
                    if state == "distracted" and g_match == "blocked":
                        if distracted_app_since is None or site != distracted_app_site:
                            distracted_app_since = now
                            distracted_app_site = site
                            distracted_app_last_sent = 0.0
                        dur = now - distracted_app_since
                        delay = max(1.0, float(settings.get("distracted_app_delay_sec", 3)) - 0.5)
                        repeat_sec = float(settings.get("distracted_app_repeat_sec", 60))
                        due = (distracted_app_last_sent == 0.0 and dur >= delay) or (
                            distracted_app_last_sent > 0.0 and repeat_sec > 0 and (now - distracted_app_last_sent) >= repeat_sec
                        )
                        if (notify_on and settings.get("notify_on_distracted_app", True)
                                and due and (now - last_app_notify) >= min(cooldown, repeat_sec if repeat_sec > 0 else cooldown)):
                            _, msg = send_notification("distracted_app", settings, {
                                "state": state, "duration": format_duration(dur),
                                "app": app, "site": site, "goal": goal_name,
                            })
                            db.log_event("notify", state=state, app=app, title=site, duration=dur, message=msg)
                            distracted_app_last_sent = now
                            last_app_notify = now
                    elif return_since is None:
                        distracted_app_since = None
                        distracted_app_site = None
                        distracted_app_last_sent = 0.0

                    # Distracted on camera (looking away / phone)
                    if state == "distracted" and g_match != "blocked":
                        if distracted_cam_since is None:
                            distracted_cam_since = now
                            distracted_cam_notified = False
                        dur = now - distracted_cam_since
                        if (notify_on and settings.get("notify_on_distracted_cam", True)
                                and not distracted_cam_notified
                                and dur >= float(settings.get("distracted_cam_delay_sec", 12))
                                and (now - last_notify) >= cooldown):
                            _, msg = send_notification("distracted_cam", settings, {
                                "state": state, "duration": format_duration(dur),
                                "app": app, "site": site, "goal": goal_name,
                            })
                            db.log_event("notify", state=state, app=app, title=site, duration=dur, message=msg)
                            distracted_cam_notified = True
                            last_notify = now
                    else:
                        distracted_cam_since = None
                        distracted_cam_notified = False

                    # Away alert (up to 3 times per away streak, then quiet until you return)
                    if state == "away":
                        dur = now - (off_since or now)
                        delay = float(settings.get("away_delay_sec", 60))
                        due = (away_notify_count == 0 and dur >= delay) or (
                            0 < away_notify_count < 3 and (now - away_last_sent) >= delay
                        )
                        if notify_on and settings.get("notify_on_away", False) and due and (now - last_notify) >= cooldown:
                            _, msg = send_notification("away", settings, {
                                "state": state, "duration": format_duration(dur),
                                "app": app, "site": site, "goal": goal_name,
                            })
                            ignore_audio_until = now + 2.5
                            db.log_event("notify", state=state, app=app, title=site, duration=dur, message=msg)
                            away_notify_count += 1
                            away_last_sent = now
                            last_notify = now
                    else:
                        away_notify_count = 0
                        away_last_sent = 0.0

                    # Goal milestone check (once per day per goal)
                    today_str = dt.date.today().isoformat()
                    goal_mins_today = 0.0
                    if goal:
                        day_start = dt.datetime.combine(dt.date.today(), dt.time.min).timestamp()
                        with db.connect() as con:
                            c = con.execute(
                                "SELECT COUNT(*) FROM samples WHERE ts>=? AND on_goal=1", (day_start,)
                            ).fetchone()[0]
                        goal_mins_today = round(c / 60.0, 1)
                        if (notify_on and settings.get("notify_on_goal_hit", True)
                                and goal_mins_today >= goal["target_mins"]
                                and (goal_hit_day != today_str or goal_hit_id != goal["id"])):
                            _, msg = send_notification("goal_hit", settings, {
                                "goal": goal_name, "duration": f"{int(goal_mins_today)}m",
                            })
                            db.log_event("notify", state="focused", message=msg)
                            goal_hit_day, goal_hit_id = today_str, goal["id"]

                    # Pomodoro timer completion check
                    pomo_st = settings.get("pomo_state", "idle")
                    pomo_paused = bool(settings.get("pomo_paused", False))
                    pomo_end = float(settings.get("pomo_end_ts", 0.0))
                    if pomo_st in ("focus", "break") and not pomo_paused and pomo_end > 0 and now >= pomo_end:
                        if pomo_st == "focus":
                            mins_done = int(settings.get("pomo_focus_mins", 25))
                            b_mins = int(settings.get("pomo_break_mins", 5))
                            cycles = int(settings.get("pomo_cycles", 0)) + 1
                            auto_brk = bool(settings.get("pomo_auto_break", True))
                            settings = db.update_settings({
                                "pomo_state": "break" if auto_brk else "idle",
                                "pomo_end_ts": (now + b_mins * 60.0) if auto_brk else 0.0,
                                "pomo_cycles": cycles,
                            })
                            _, msg = send_notification("pomo_done", settings, {"duration": f"{mins_done}m"})
                            db.log_event("notify", state="focused", message=msg)
                        else:
                            b_mins = int(settings.get("pomo_break_mins", 5))
                            settings = db.update_settings({"pomo_state": "idle", "pomo_end_ts": 0.0})
                            _, msg = send_notification("pomo_break", settings, {"duration": f"{b_mins}m"})
                            db.log_event("notify", state="focused", message=msg)

                    # Per-app daily time limits check
                    limits = db.list_limits()
                    if limits and app:
                        hay = f"{app} {title} {url}".lower()
                        day_start = dt.datetime.combine(dt.date.today(), dt.time.min).timestamp()
                        for lim in limits:
                            if not lim["enabled"]:
                                continue
                            pat = _normalize_pattern(lim["pattern"])
                            if not pat or pat not in hay:
                                continue
                            with db.connect() as con:
                                secs_used = con.execute(
                                    "SELECT COUNT(*) FROM samples WHERE ts>=? AND "
                                    "(LOWER(app) LIKE ? OR LOWER(title) LIKE ? OR LOWER(url) LIKE ?)",
                                    (day_start, f"%{pat}%", f"%{pat}%", f"%{pat}%"),
                                ).fetchone()[0]
                            used_mins = secs_used / 60.0
                            if used_mins >= lim["daily_limit_mins"]:
                                lid = lim["id"]
                                rep = max(30.0, float(settings.get("distracted_app_repeat_sec", 60) or 60))
                                if notify_on and (now - limit_last_sent.get(lid, 0.0)) >= rep:
                                    _, msg = send_notification("app_limit", settings, {
                                        "site": site, "app": app, "duration": f"{int(used_mins)}m / {lim['daily_limit_mins']}m",
                                    })
                                    db.log_event("notify", state=state, app=app, title=site, duration=secs_used, message=msg)
                                    limit_last_sent[lid] = now
                            break

                    self._set_live(
                        state=state, source=source, conf=conf, app=app, site=site, title=title,
                        idle_sec=idle_sec, camera_status=cam_status, flag=",".join(flags),
                        goal_name=goal_name, goal_mins_today=goal_mins_today,
                        goal_target_mins=goal["target_mins"] if goal else 120,
                    )

                    if not self.quiet:
                        print(time.strftime("%H:%M:%S"), state, f"{conf:.2f}", source, site, ",".join(flags))
                except Exception as e:
                    print(f"[engine] loop error (recovering): {e}")
                    time.sleep(0.5)

        except KeyboardInterrupt:
            print("\nStopped.")
        finally:
            if cap is not None:
                cap.release()
            LIVE_FRAME.unlink(missing_ok=True)


def _on_sigterm(*_):
    raise KeyboardInterrupt


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args()
    signal.signal(signal.SIGTERM, _on_sigterm)
    CaptureEngine(quiet=args.quiet).run()


if __name__ == "__main__":
    main()
