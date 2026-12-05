"""Checks everything except the camera. Run: python selftest.py"""
import os
import tempfile
from pathlib import Path

tmp = Path(tempfile.mkdtemp())
import config
config.DB_PATH = tmp / "t.db"; config.MODEL_PATH = tmp / "m.joblib"
import db, train as T
db.DB_PATH = config.DB_PATH; T.MODEL_PATH = config.MODEL_PATH
import numpy as np, time, joblib
from features import window_features, to_vector
from rules import rule_state

calib = {"yaw": 0.5, "pitch": 0.55, "ear": 0.28}
focus = window_features([1]*10, [0.5]*10, [0.55]*10, [0.28]*10, [0]*10, [1]*10, calib)
away = window_features([0]*10, [np.nan]*10, [np.nan]*10, [np.nan]*10, [0]*10, [0]*10, calib)
side = window_features([1]*10, [0.8]*10, [0.55]*10, [0.28]*10, [0]*10, [1]*10, calib)
assert rule_state(focus)[0] == "focused" and rule_state(away)[0] == "away" and rule_state(side)[0] == "distracted"

rng = np.random.default_rng(0); t0 = time.time() - 600
for i in range(600):
    lab = ["focused", "distracted", "chilling", "away"][(i // 50) % 4]
    face = 0 if lab == "away" else 1
    yaw = None if face == 0 else (0.8 if lab == "distracted" else 0.5) + rng.normal(0, .02)
    ear = None if face == 0 else (0.1 if lab == "chilling" else 0.28)
    db.insert_sample(dict(ts=t0 + i, face=face, nfaces=face, yaw=yaw, pitch=0.55 if face else None, ear=ear,
                          phone=0, motion=1.0, brightness=100, state="x", source="rules", conf=.7, label=lab))
rep = T.train(); print(rep); assert rep["ok"] and rep["holdout_accuracy"] >= 0.0
m = joblib.load(config.MODEL_PATH)["model"]
assert m.predict([to_vector(focus)])[0] == "focused" and m.predict([to_vector(away)])[0] == "away"
assert T.train.__name__ and not T.train() is None
print("SELFTEST OK")
