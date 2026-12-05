"""Train on your labeled seconds:  python train.py [--from-rules]
--from-rules : also use the rule-based states as pseudo-labels for rows you did not label."""
import argparse

import joblib
import numpy as np
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score

import db
from config import LABELS, MIN_LABELED_ROWS, MODEL_PATH, WINDOW, load_calib
from features import FEATURE_NAMES, to_vector, window_features


def build_dataset(df, from_rules=False):
    calib = load_calib()
    cols = [df[c].to_numpy(dtype=float) for c in ["face", "yaw", "pitch", "ear", "phone", "motion"]]
    labels = df["label"].where(df["label"].notna(), None).tolist()
    if from_rules:
        for i, (lab, st, src) in enumerate(zip(labels, df["state"], df["source"])):
            if lab is None and src == "rules" and st in LABELS:
                labels[i] = st
    ts = df["ts"].to_numpy(dtype=float)
    X, y = [], []
    for i, lab in enumerate(labels):
        if lab not in LABELS:
            continue
        lo = i
        while lo > 0 and (i - lo + 1) < WINDOW and (ts[lo] - ts[lo - 1]) <= 5.0:
            lo -= 1
        X.append(to_vector(window_features(*[c[lo:i + 1] for c in cols], calib)))
        y.append(lab)
    return np.array(X), np.array(y)


def train(from_rules=False) -> dict:
    df = db.fetch_all()
    if df.empty:
        return {"ok": False, "msg": "No data yet. Run capture.py first."}
    X, y = build_dataset(df, from_rules)
    if len(y) < MIN_LABELED_ROWS:
        return {"ok": False, "msg": f"Only {len(y)} labeled seconds, need {MIN_LABELED_ROWS}+. Label more in the dashboard."}
    if len(set(y)) < 2:
        return {"ok": False, "msg": f"Only one class labeled ({y[0]}). Label at least two different states."}

    report = {"ok": True, "rows": int(len(y)), "classes": {str(k): int((y == k).sum()) for k in sorted(set(y))}}
    split = int(len(y) * 0.8)                       # time-ordered split, no shuffling
    if split >= 30 and len(set(y[:split])) > 1 and len(y) - split >= 10:
        m = RandomForestClassifier(n_estimators=150, class_weight="balanced", random_state=0)
        m.fit(X[:split], y[:split])
        report["holdout_accuracy"] = round(float(accuracy_score(y[split:], m.predict(X[split:]))), 3)
    model = RandomForestClassifier(n_estimators=150, class_weight="balanced", random_state=0).fit(X, y)
    joblib.dump({"model": model, "features": FEATURE_NAMES}, MODEL_PATH)
    report["msg"] = "Model saved. capture.py picks it up automatically."
    return report


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--from-rules", action="store_true")
    print(train(ap.parse_args().from_rules))
