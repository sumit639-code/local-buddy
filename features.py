"""Turns raw face landmarks + a window of samples into a few numbers."""
import numpy as np

from config import EAR_CLOSED_FACTOR

R_EYE = (33, 160, 158, 133, 153, 144)

FEATURE_NAMES = ["face_frac", "yaw_dev", "yaw_std", "pitch_down", "pitch_std",
                 "ear_mean", "closed_frac", "phone_frac", "motion_mean"]


def yaw_ratio(lm) -> float:
    """~0.5 when facing the screen; moves toward 0 or 1 as the head turns."""
    left, right, nose = lm[234].x, lm[454].x, lm[1].x
    w = right - left
    return float((nose - left) / w) if abs(w) > 1e-6 else 0.5


def pitch_ratio(lm) -> float:
    """Nose position between forehead and chin; grows when looking down."""
    top, bot, nose = lm[10].y, lm[152].y, lm[1].y
    h = bot - top
    return float((nose - top) / h) if abs(h) > 1e-6 else 0.5


def eye_aspect_ratio(lm) -> float:
    p = [np.array([lm[i].x, lm[i].y]) for i in R_EYE]
    v = np.linalg.norm(p[1] - p[5]) + np.linalg.norm(p[2] - p[4])
    h = np.linalg.norm(p[0] - p[3])
    return float(v / (2 * h)) if h > 1e-6 else 0.0


def _nanmean(a, default=0.0):
    a = a[~np.isnan(a)]
    return float(a.mean()) if a.size else default


def _nanstd(a):
    a = a[~np.isnan(a)]
    return float(a.std()) if a.size > 1 else 0.0


def window_features(face, yaw, pitch, ear, phone, motion, calib: dict) -> dict:
    """Each arg is a sequence for the last N seconds (NaN allowed)."""
    face, yaw, pitch, ear, phone, motion = (np.asarray(x, dtype=float)
                                            for x in (face, yaw, pitch, ear, phone, motion))
    closed_thr = calib["ear"] * EAR_CLOSED_FACTOR
    ear_ok = ear[~np.isnan(ear)]
    return {
        "face_frac": _nanmean(face, 0.0),
        "yaw_dev": _nanmean(np.abs(yaw - calib["yaw"]), 0.0),
        "yaw_std": _nanstd(yaw),
        "pitch_down": _nanmean(pitch - calib["pitch"], 0.0),
        "pitch_std": _nanstd(pitch),
        "ear_mean": _nanmean(ear, calib["ear"]),
        "closed_frac": float((ear_ok < closed_thr).mean()) if ear_ok.size else 0.0,
        "phone_frac": _nanmean(phone, 0.0),
        "motion_mean": _nanmean(motion, 0.0),
    }


def to_vector(f: dict) -> list:
    return [f[k] for k in FEATURE_NAMES]
