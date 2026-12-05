"""Run once (and again if you change desk/chair/camera):  python calibrate.py
Look at your screen normally for 15 seconds."""
import json
import time

import cv2
import numpy as np

from config import CALIB_PATH, CAMERA_SOURCE
from detector import Detector


def main():
    cap = cv2.VideoCapture(CAMERA_SOURCE)
    if not cap.isOpened():
        raise SystemExit("Cannot open camera.")
    det, ys, ps, es = Detector(), [], [], []
    print("Look at your screen normally for 15 seconds...")
    end = time.time() + 15
    try:
        while time.time() < end:
            ok, frame = cap.read()
            if not ok:
                continue
            m = det.process(frame)
            if m["face"] and m["nfaces"] == 1:
                ys.append(m["yaw"]); ps.append(m["pitch"]); es.append(m["ear"])
            time.sleep(0.2)
    finally:
        cap.release()
    if len(ys) < 20:
        raise SystemExit("Face not seen enough. Check light/camera angle and retry.")
    calib = {"yaw": float(np.median(ys)), "pitch": float(np.median(ps)), "ear": float(np.median(es))}
    CALIB_PATH.write_text(json.dumps(calib, indent=2))
    print("Saved:", calib, "\nIf you already trained a model, retrain it after recalibrating.")


if __name__ == "__main__":
    main()
