"""Run:  streamlit run dashboard.py     (local only: http://localhost:8501)"""
import datetime as dt
import json
import os
import time

import altair as alt
import pandas as pd
import streamlit as st

import db
from config import CALIB_PATH, LABELS, LIVE_FRAME, UNKNOWN
from train import train

st.set_page_config(page_title="Focus Buddy", page_icon="🌿", layout="wide")
st.markdown("""
<style>
.hero{padding:28px 32px;border-radius:20px;background:linear-gradient(135deg,#1f3b2d,#2d5a45);color:#f4fff8;margin-bottom:18px}
.hero h1{margin:0 0 6px 0;font-size:2rem}.hero p{margin:0;opacity:.9;font-size:1.05rem}
.card{padding:16px 18px;border-radius:16px;background:rgba(127,127,127,.10);text-align:center}
.card b{display:block;font-size:1.8rem}.card span{opacity:.7;font-size:.85rem}
</style>""", unsafe_allow_html=True)

COLORS = {"focused": "#3fb97f", "distracted": "#e5594f", "chilling": "#f0b429",
          "away": "#9aa5b1", UNKNOWN: "#7a5cd6"}
TZ = dt.datetime.now().astimezone().tzinfo


def day_bounds(d):
    s = dt.datetime.combine(d, dt.time.min).timestamp()
    return s, s + 86400


def load_day(d):
    df = db.fetch_range(*day_bounds(d))
    if df.empty:
        return df
    df["shown"] = df["label"].fillna(df["state"]).fillna(UNKNOWN)   # your label wins over the guess
    df["time"] = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(TZ).dt.tz_localize(None)
    return df


def message(pct, worst_hour, longest_min):
    if pct >= 80:
        return "Good job today! You were locked in 🌟", f"Longest focus streak: {longest_min} min. Keep it up."
    if pct >= 55:
        return "Pretty good, nice effort 💪", f"Your dip was around {worst_hour}:00. Tomorrow you can beat it."
    if pct >= 30:
        return "Okay day, no stress 🌱", f"Most distractions hit around {worst_hour}:00. Try a phone-free hour then."
    return "Rough one, but tomorrow is a fresh start 🌤️", "Pick just one 25-minute focus block tomorrow and win that."


day = st.sidebar.date_input("Day", dt.date.today())
live = st.sidebar.toggle("Live updates (1s)", value=True)
st.sidebar.caption("100% local. No internet, no video stored.")


@st.fragment(run_every=1 if live else None)
def render_live_cam():
    st.sidebar.markdown("**Live camera**")
    if LIVE_FRAME.exists() and (time.time() - LIVE_FRAME.stat().st_mtime) < 10:
        st.sidebar.image(str(LIVE_FRAME), width="stretch")
    else:
        st.sidebar.caption("Waiting for `capture.py`...")
    latest = db.fetch_range(time.time() - 10, time.time() + 1)
    if not latest.empty:
        r = latest.iloc[-1]
        st_ = r["state"] or UNKNOWN
        color = COLORS.get(st_, COLORS[UNKNOWN])
        conf = float(r["conf"] or 0.0)
        st.sidebar.markdown(
            f'<div style="padding:8px 12px;border-radius:10px;background:rgba(127,127,127,.12)">'
            f'<b style="color:{color}">{st_.upper()}</b> · {conf:.0%} ({r["source"]})</div>',
            unsafe_allow_html=True,
        )


render_live_cam()

if st.sidebar.button("Calibrate to me (last 15s)", key="calibrate_btn",
                     help="Look straight at your screen for 15s, then click this"):
    recent = db.fetch_range(time.time() - 20, time.time() + 1)
    ok_rows = recent[(recent["face"] == 1) & (recent["nfaces"] == 1)] if not recent.empty else recent
    if len(ok_rows) < 8:
        st.sidebar.warning("Need at least 8s of clear face view in the last 20s. Look at the screen and try again.")
    else:
        calib = {
            "yaw": float(ok_rows["yaw"].median()),
            "pitch": float(ok_rows["pitch"].median()),
            "ear": float(ok_rows["ear"].median()),
        }
        CALIB_PATH.write_text(json.dumps(calib, indent=2))
        st.sidebar.success("Calibrated! capture.py reloaded.")

tab_today, tab_improve, tab_label, tab_model = st.tabs(
    ["Today", "Needs improvement", "Label", "Train"])

# ---------------- TODAY ----------------
with tab_today:
    @st.fragment(run_every=2 if (live and day == dt.date.today()) else None)
    def render_today():
        df = load_day(day)
        if df.empty:
            st.info("No data for this day. Start `python capture.py` and come back.")
            return
        counts = df["shown"].value_counts()
        mins = {k: int(counts.get(k, 0) // 60) for k in COLORS}
        judged = sum(counts.get(k, 0) for k in ["focused", "distracted", "chilling"])
        pct = int(round(100 * counts.get("focused", 0) / judged)) if judged else 0

        df["minute"] = (df["ts"] // 60 * 60)
        per_min = df.groupby("minute")["shown"].agg(lambda s: s.mode().iat[0]).reset_index()
        per_min["hour"] = pd.to_datetime(per_min["minute"], unit="s", utc=True).dt.tz_convert(TZ).dt.hour
        bad = per_min[per_min["shown"] == "distracted"].groupby("hour").size()
        worst = int(bad.idxmax()) if not bad.empty else 0
        run = best = 0
        for s in per_min["shown"]:
            run = run + 1 if s == "focused" else 0
            best = max(best, run)

        head, sub = message(pct, worst, best)
        st.markdown(f'<div class="hero"><h1>{head}</h1><p>Focus score {pct}% · {sub}</p></div>',
                    unsafe_allow_html=True)
        cols = st.columns(5)
        for c, (k, label) in zip(cols, [("focused", "Focused"), ("distracted", "Distracted"),
                                        ("chilling", "Chilling"), ("away", "Away"),
                                        (UNKNOWN, "Not sure yet")]):
            c.markdown(f'<div class="card"><b style="color:{COLORS[k]}">{mins[k]} min</b>'
                       f'<span>{label}</span></div>', unsafe_allow_html=True)

        per_min["start"] = pd.to_datetime(per_min["minute"], unit="s", utc=True).dt.tz_convert(TZ).dt.tz_localize(None)
        per_min["end"] = per_min["start"] + pd.Timedelta(minutes=1)
        scale = alt.Scale(domain=list(COLORS), range=list(COLORS.values()))
        st.subheader("Your day")
        st.altair_chart(alt.Chart(per_min).mark_rect().encode(
            x=alt.X("start:T", title=None), x2="end:T",
            color=alt.Color("shown:N", scale=scale, legend=alt.Legend(title=None)),
            tooltip=["start:T", "shown:N"]).properties(height=90), use_container_width=True)

        hourly = per_min.groupby(["hour", "shown"]).size().reset_index(name="minutes")
        st.subheader("Hour by hour")
        st.altair_chart(alt.Chart(hourly).mark_bar().encode(
            x=alt.X("hour:O", title="Hour"), y=alt.Y("minutes:Q", title="Minutes"),
            color=alt.Color("shown:N", scale=scale, legend=None),
            tooltip=["hour", "shown", "minutes"]).properties(height=220), use_container_width=True)

        st.subheader("Activity log")
        log_filter = st.selectbox("Filter log", ["All", "Away & Distracted", "Focused", "Chilling", "Unknown"],
                                  key="log_filter")
        gap = df["ts"].diff().fillna(0) > 10
        state_chg = df["shown"] != df["shown"].shift()
        df["seg"] = (gap | state_chg).cumsum()
        segs = []
        for _, g in df.groupby("seg"):
            st_val = g["shown"].iat[0]
            dur_s = max(1, int(round(g["ts"].max() - g["ts"].min())) + 1)
            m, s = divmod(dur_s, 60)
            dur_txt = f"{m}m {s}s" if m else f"{s}s"
            flags_txt = ", ".join(sorted(set(g["flag"].fillna("").str.cat(sep=",").split(",")) - {""}))
            segs.append({
                "From": g["time"].min().strftime("%H:%M:%S"),
                "To": g["time"].max().strftime("%H:%M:%S"),
                "Duration": dur_txt,
                "State": st_val,
                "Flags": flags_txt,
            })
        log_df = pd.DataFrame(segs).iloc[::-1]
        if log_filter == "Away & Distracted":
            log_df = log_df[log_df["State"].isin(["away", "distracted"])]
        elif log_filter != "All":
            log_df = log_df[log_df["State"] == log_filter.lower()]
        st.dataframe(log_df, width="stretch", hide_index=True)

    render_today()

df = load_day(day)

# ---------------- NEEDS IMPROVEMENT ----------------
with tab_improve:
    if df.empty:
        st.info("Nothing recorded for this day.")
    else:
        todo = df[df["label"].isna() & ((df["state"] == UNKNOWN) | (df["flag"].fillna("") != ""))].copy()
        pct_bad = 100 * len(todo) / len(df)
        st.metric("Moments I could not judge confidently", f"{len(todo)} s", f"{pct_bad:.1f}% of the day",
                  delta_color="off")
        if todo.empty:
            st.success("Nothing to fix. Everything was judged confidently 🎉")
        else:
            why = {"low_light": "Too dark in the room", "multi_face": "More than one face in view",
                   "camera_error": "Camera was not working", "low_conf": "Model was unsure"}
            flat = todo["flag"].fillna("").str.split(",").explode().replace("", "unclear")
            st.write("**Why:**", " · ".join(f"{why.get(k, k)}: {v}s" for k, v in flat.value_counts().items()))
            st.caption("Label these moments and press Train. That's how it improves. "
                       "For 'Camera was not working' or 'too dark', fix the setup instead.")

            todo["cluster"] = (todo["ts"].diff().fillna(999) > 60).cumsum()
            for cid, g in list(todo.groupby("cluster"))[:15]:
                a, b = g["ts"].min(), g["ts"].max()
                c1, c2, c3 = st.columns([1, 2, 2])
                thumbs = [t for t in g["thumb"].dropna() if os.path.exists(t)]
                if thumbs:
                    c1.image(thumbs[0], width=140)
                c2.write(f"**{g['time'].min():%H:%M:%S} – {g['time'].max():%H:%M:%S}** ({len(g)} s)")
                c2.caption(", ".join(sorted(set(g['flag'].fillna('').str.cat(sep=',').split(',')) - {''})) or "unclear")
                pick = c3.selectbox("What was this?", LABELS, key=f"p{cid}")
                if c3.button("Save label", key=f"b{cid}"):
                    n = db.set_labels_by_ids(g["id"].astype(int).tolist(), pick)
                    st.toast(f"Labeled {n} seconds as {pick}")
                    st.rerun()

# ---------------- LABEL ----------------
with tab_label:
    st.write("Pick a time range from this day and tell me what you were really doing.")
    c1, c2, c3 = st.columns(3)
    t1 = c1.time_input("From", dt.time(9, 0))
    t2 = c2.time_input("To", dt.time(10, 0))
    lab = c3.selectbox("It was…", LABELS)
    if st.button("Apply label"):
        a = dt.datetime.combine(day, t1).timestamp()
        b = dt.datetime.combine(day, t2).timestamp()
        if b <= a:
            st.error("'To' must be after 'From'.")
        else:
            n = db.set_label(a, b, lab)
            st.toast(f"Labeled {n} seconds as {lab}.")
            st.rerun()

# ---------------- TRAIN ----------------
with tab_model:
    st.write("Trains on everything you labeled, across all days. Takes a few seconds.")
    rules = st.checkbox("Also use rule-based guesses for rows I did not label (quick start)")
    if st.button("Train now"):
        try:
            rep = train(rules)
            (st.success if rep["ok"] else st.warning)(rep["msg"])
            if rep["ok"]:
                st.json({k: v for k, v in rep.items() if k not in ("ok", "msg")})
        except Exception as e:
            st.error(f"Training failed: {e}")
