"""Simple rules. Used before a model is trained, and to pre-fill labels."""
from config import PITCH_DOWN, YAW_AWAY


def rule_state(f: dict):
    if f["face_frac"] < 0.3:
        return "away", 0.9
    if f["phone_frac"] > 0.3:
        return "distracted", 0.8
    if f["closed_frac"] > 0.5:
        return "chilling", 0.6
    if f["yaw_dev"] > YAW_AWAY or f["pitch_down"] > PITCH_DOWN:
        return "distracted", 0.7
    return "focused", 0.7
