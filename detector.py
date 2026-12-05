"""Camera frame -> raw measurements. Fully offline once models/face_landmarker.task is present."""
import urllib.request

import cv2
import numpy as np

from config import FACE_MODEL, YOLO_WEIGHTS
from features import eye_aspect_ratio, pitch_ratio, yaw_ratio

FACE_MODEL_URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "face_landmarker/face_landmarker/float16/1/face_landmarker.task"
)


def _ensure_face_model():
    if FACE_MODEL.exists():
        return
    FACE_MODEL.parent.mkdir(parents=True, exist_ok=True)
    print(f"[detector] downloading {FACE_MODEL.name} (once)...")
    try:
        urllib.request.urlretrieve(FACE_MODEL_URL, str(FACE_MODEL))
    except Exception as e:
        raise SystemExit(
            f"Missing {FACE_MODEL} and auto-download failed: {e}\n"
            f"Download {FACE_MODEL_URL} manually to {FACE_MODEL}."
        )


class Detector:
    def __init__(self):
        try:
            import mediapipe as mp
        except ImportError as e:
            raise SystemExit("MediaPipe not available. Run: pip install -r requirements.txt\n" + str(e))

        self._mp = mp
        self.mesh = None
        self.landmarker = None
        if hasattr(mp, "solutions") and hasattr(mp.solutions, "face_mesh"):
            self.mesh = mp.solutions.face_mesh.FaceMesh(
                max_num_faces=2, refine_landmarks=True,
                min_detection_confidence=0.5, min_tracking_confidence=0.5)
        else:
            _ensure_face_model()
            from mediapipe.tasks.python import BaseOptions, vision
            opts = vision.FaceLandmarkerOptions(
                base_options=BaseOptions(model_asset_path=str(FACE_MODEL)),
                running_mode=vision.RunningMode.IMAGE,
                num_faces=2,
                min_face_detection_confidence=0.5,
                min_face_presence_confidence=0.5,
                min_tracking_confidence=0.5,
            )
            self.landmarker = vision.FaceLandmarker.create_from_options(opts)

        self.prev_gray = None
        self.yolo = None
        if YOLO_WEIGHTS.exists():
            try:
                from ultralytics import YOLO
                self.yolo = YOLO(str(YOLO_WEIGHTS))
                print("[detector] phone detection ON")
            except Exception as e:  # optional feature, never fatal
                print(f"[detector] phone detection disabled: {e}")
        else:
            print("[detector] phone detection OFF (optional, see README)")

    def process(self, frame) -> dict:
        out = {"face": 0, "nfaces": 0, "yaw": None, "pitch": None, "ear": None,
               "phone": 0, "motion": 0.0, "brightness": 0.0}
        small = cv2.resize(frame, (320, 240))
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        out["brightness"] = float(gray.mean())
        if self.prev_gray is not None:
            out["motion"] = float(np.abs(gray.astype(np.int16) - self.prev_gray).mean())
        self.prev_gray = gray.astype(np.int16)

        rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
        if self.mesh is not None:
            res = self.mesh.process(rgb)
            faces = [f.landmark for f in (res.multi_face_landmarks or [])]
        else:
            mp_img = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
            res = self.landmarker.detect(mp_img)
            faces = res.face_landmarks or []

        out["nfaces"] = len(faces)
        if faces:
            lm = faces[0]
            out.update(face=1, yaw=yaw_ratio(lm), pitch=pitch_ratio(lm), ear=eye_aspect_ratio(lm))

        if self.yolo is not None:
            try:
                r = self.yolo.predict(small, classes=[67], conf=0.4, verbose=False)[0]  # 67 = cell phone
                out["phone"] = int(len(r.boxes) > 0)
            except Exception:
                pass
        return out
