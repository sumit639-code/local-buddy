"""Draggable, always-on-top square-rounded Focus Timer overlay synced with Focus Buddy."""
import ctypes
import ctypes.wintypes as wt
import time
import tkinter as tk

import db


class _MARGINS(ctypes.Structure):
    _fields_ = [("l", ctypes.c_int), ("r", ctypes.c_int), ("t", ctypes.c_int), ("b", ctypes.c_int)]


class _ACCENT(ctypes.Structure):
    _fields_ = [("State", ctypes.c_int), ("Flags", ctypes.c_int), ("Color", ctypes.c_uint32), ("Anim", ctypes.c_int)]


class _WCA(ctypes.Structure):
    _fields_ = [("Attr", ctypes.c_int), ("Data", ctypes.POINTER(_ACCENT)), ("Size", ctypes.c_size_t)]


def _style_overlay(hwnd: int, w: int, h: int):
    try:
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1, 22, 22)
        ctypes.windll.user32.SetWindowRgn(wt.HWND(hwnd), rgn, True)
    except Exception:
        pass
    try:
        dwm = ctypes.windll.dwmapi
        dwm.DwmExtendFrameIntoClientArea(wt.HWND(hwnd), ctypes.byref(_MARGINS(-1, -1, -1, -1)))
        pref = ctypes.c_int(2)
        dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
        acc = _ACCENT(4, 2, 0xCC1E1712, 0)
        wca = _WCA(19, ctypes.pointer(acc), ctypes.sizeof(acc))
        ctypes.windll.user32.SetWindowCompositionAttribute(wt.HWND(hwnd), ctypes.byref(wca))
    except Exception:
        pass


def main():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#000000")

    w, h = 152, 122
    sw = root.winfo_screenwidth()
    root.geometry(f"{w}x{h}+{sw - w - 24}+24")

    canvas = tk.Canvas(root, width=w, height=h, bg="#000000", highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    # Top row: status dot + phase label + close X
    dot_id = canvas.create_oval(14, 15, 22, 23, fill="#10b981", outline="")
    phase_id = canvas.create_text(28, 19, text="READY", anchor="w", fill="#94a3b8", font=("Segoe UI Semibold", 8))
    canvas.create_text(w - 14, 18, text="✕", anchor="e", fill="#64748b", font=("Segoe UI", 9))

    # Center: big clean countdown
    time_id = canvas.create_text(w // 2, 55, text="25:00", anchor="center", fill="#f8fafc", font=("Segoe UI Semibold", 24))

    # Bottom row: clean pill buttons (Pause/Start + Stop)
    p_x1, p_y1, p_x2, p_y2 = 14, 84, 96, 108
    s_x1, s_y1, s_x2, s_y2 = 102, 84, w - 14, 108
    play_bg = canvas.create_rectangle(p_x1, p_y1, p_x2, p_y2, fill="#10b981", outline="")
    play_txt = canvas.create_text((p_x1 + p_x2) // 2, (p_y1 + p_y2) // 2, text="Start", fill="#ffffff", font=("Segoe UI Semibold", 8))
    canvas.create_rectangle(s_x1, s_y1, s_x2, s_y2, fill="#1e293b", outline="#334155")
    canvas.create_text((s_x1 + s_x2) // 2, (s_y1 + s_y2) // 2, text="Reset", fill="#cbd5e1", font=("Segoe UI Semibold", 8))

    root.update_idletasks()
    top_hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    _style_overlay(top_hwnd, w, h)

    drag = {"x": 0, "y": 0, "moved": False}

    def on_press(e):
        drag["x"], drag["y"], drag["moved"] = e.x_root - root.winfo_x(), e.y_root - root.winfo_y(), False

    def on_drag(e):
        drag["moved"] = True
        root.geometry(f"{w}x{h}+{e.x_root - drag['x']}+{e.y_root - drag['y']}")

    def on_release(e):
        if drag["moved"]:
            return
        if e.x >= w - 28 and e.y <= 32:
            db.update_settings({"pomo_overlay": False})
            root.destroy()
        elif p_x1 <= e.x <= p_x2 and p_y1 <= e.y <= p_y2:
            s = db.get_settings()
            st = s.get("pomo_state", "idle")
            paused = bool(s.get("pomo_paused", False))
            fm = int(s.get("pomo_focus_mins", 25))
            if st == "idle":
                db.update_settings({"pomo_state": "focus", "pomo_paused": False, "pomo_end_ts": time.time() + fm * 60.0})
            elif paused:
                rem = int(s.get("pomo_paused_rem", fm * 60))
                db.update_settings({"pomo_paused": False, "pomo_end_ts": time.time() + rem})
            else:
                rem = max(0, int(round(float(s.get("pomo_end_ts", 0)) - time.time())))
                db.update_settings({"pomo_paused": True, "pomo_paused_rem": rem})
        elif s_x1 <= e.x <= s_x2 and s_y1 <= e.y <= s_y2:
            db.update_settings({"pomo_state": "idle", "pomo_paused": False, "pomo_paused_rem": 0, "pomo_end_ts": 0.0})

    canvas.bind("<ButtonPress-1>", on_press)
    canvas.bind("<B1-Motion>", on_drag)
    canvas.bind("<ButtonRelease-1>", on_release)

    def tick():
        try:
            s = db.get_settings()
            if not s.get("pomo_overlay", True):
                root.destroy()
                return
            st = s.get("pomo_state", "idle")
            paused = bool(s.get("pomo_paused", False))
            fm = int(s.get("pomo_focus_mins", 25))
            if st == "idle":
                secs = fm * 60
                dot_col, label, btn_lbl, btn_col = "#94a3b8", "READY", "Start", "#10b981"
            elif paused:
                secs = int(s.get("pomo_paused_rem", 0))
                dot_col, label, btn_lbl, btn_col = "#f59e0b", "PAUSED", "Resume", "#10b981"
            else:
                secs = max(0, int(round(float(s.get("pomo_end_ts", 0.0)) - time.time())))
                dot_col = "#10b981" if st == "focus" else "#6366f1"
                label = "FOCUS" if st == "focus" else "BREAK"
                btn_lbl, btn_col = "Pause", "#d97706"

            mm, ss = divmod(secs, 60)
            canvas.itemconfig(dot_id, fill=dot_col)
            canvas.itemconfig(time_id, text=f"{mm:02d}:{ss:02d}")
            canvas.itemconfig(phase_id, text=label)
            canvas.itemconfig(play_txt, text=btn_lbl)
            canvas.itemconfig(play_bg, fill=btn_col)
        except Exception:
            pass
        root.after(450, tick)

    tick()
    root.mainloop()


if __name__ == "__main__":
    main()
