"""Frosted Acrylic glassmorphic Windows floating popup notification (no focus stealing)."""
import argparse
import ctypes
import ctypes.wintypes as wt
import tkinter as tk


class _MARGINS(ctypes.Structure):
    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


class _ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(_ACCENT_POLICY)),
        ("SizeOfData", ctypes.c_size_t),
    ]


def _set_region(hwnd: int, w: int, h: int, corner_px: int):
    try:
        gdi = ctypes.windll.gdi32
        usr = ctypes.windll.user32
        if corner_px > 0:
            rgn = gdi.CreateRoundRectRgn(0, 0, w + 1, h + 1, corner_px, corner_px)
        else:
            rgn = gdi.CreateRectRgn(0, 0, w, h)
        usr.SetWindowRgn(wt.HWND(hwnd), rgn, True)
    except Exception:
        pass


def _apply_style(hwnd: int, w: int, h: int, theme: str, blur: bool, opacity: float, corner: str):
    """Apply physical corner clipping + optional Windows Acrylic backdrop blur."""
    corner_px = {"none": 0, "small": 10, "round": 24, "pill": min(w, h)}.get(corner, 10)
    corner_dwm = {"none": 1, "round": 2, "pill": 2, "small": 3}.get(corner, 3)
    _set_region(hwnd, w, h, corner_px)
    try:
        dwm = ctypes.windll.dwmapi
        if blur:
            margins = _MARGINS(-1, -1, -1, -1)
            dwm.DwmExtendFrameIntoClientArea(wt.HWND(hwnd), ctypes.byref(margins))
        pref = ctypes.c_int(corner_dwm)
        dwm.DwmSetWindowAttribute(wt.HWND(hwnd), 33, ctypes.byref(pref), ctypes.sizeof(pref))
    except Exception:
        pass
    if blur:
        try:
            user32 = ctypes.windll.user32
            alpha_byte = max(0x30, min(0xFF, int(opacity * 255)))
            base_bgr = 0xF8F4F0 if theme == "light" else 0x1E1712
            tint = (alpha_byte << 24) | base_bgr
            accent = _ACCENT_POLICY(4, 2, tint, 0)
            data = _WINDOWCOMPOSITIONATTRIBDATA(19, ctypes.pointer(accent), ctypes.sizeof(accent))
            user32.SetWindowCompositionAttribute(wt.HWND(hwnd), ctypes.byref(data))
        except Exception:
            pass


def _snooze_minutes(mins: float):
    try:
        import time
        import db
        db.update_settings({"notify_snooze_until": time.time() + mins * 60.0})
    except Exception:
        pass


def show_popup(title: str, body: str, accent: str = "#10b981", duration_ms: int = 5200,
               pos: str = "bottom-right", ox: int = 20, oy: int = 32,
               theme: str = "dark", blur: bool = True, opacity: float = 0.88, corner: str = "small",
               anim: bool = True):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    is_light = theme == "light"
    bg_hex = "#000000" if blur else ("#ffffff" if is_light else "#111827")
    border_hex = "#cbd5e1" if is_light else "#334155"
    fg_hex = "#0f172a" if is_light else "#f8fafc"
    sub_hex = "#64748b" if is_light else "#94a3b8"

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg=bg_hex)
    if not blur:
        try:
            root.attributes("-alpha", 0.0)
        except tk.TclError:
            pass

    w, h = 368, 92
    probe = tk.Label(root, text=body, font=("Segoe UI Semibold", 10), wraplength=296, justify="left")
    probe.update_idletasks()
    h = max(84, min(176, probe.winfo_reqheight() + 44))
    probe.destroy()

    canvas = tk.Canvas(root, width=w, height=h, bg=bg_hex, highlightthickness=0, bd=0)
    canvas.pack(fill="both", expand=True)

    pad_x = 32 if corner == "pill" else 26
    canvas.create_rectangle(0, 0, w - 1, h - 1, outline=border_hex, tags="card")
    bar_id = canvas.create_rectangle(pad_x - 15, h // 2, pad_x - 11, h // 2, fill=accent, outline="", tags="card")

    canvas.create_text(pad_x, 14, text=body, anchor="nw", fill=fg_hex, font=("Segoe UI Semibold", 10), width=w - pad_x - 32)
    canvas.create_text(w - 16, 12, text="✕", anchor="ne", fill=sub_hex, font=("Segoe UI", 8))
    canvas.create_text(pad_x, h - 13, text="🌿 " + title, anchor="sw", fill=sub_hex, font=("Segoe UI", 7))

    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    mx, my = max(0, int(ox)), max(0, int(oy))
    if pos == "top-right":
        x, target_y, start_y = sw - w - mx, my, my - 16
    elif pos == "top-left":
        x, target_y, start_y = mx, my, my - 16
    elif pos == "bottom-left":
        x, target_y, start_y = mx, sh - h - my, sh - h - my + 16
    elif pos == "top-center":
        x, target_y, start_y = (sw - w) // 2, my, my - 16
    else:
        x, target_y, start_y = sw - w - mx, sh - h - my, sh - h - my + 16

    root.geometry(f"{w}x{h}+{x}+{start_y if anim else target_y}")
    root.update_idletasks()
    top_hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    _apply_style(top_hwnd, w, h, theme, blur, opacity, corner)

    target_alpha = max(0.3, min(1.0, float(opacity)))
    closing = {"active": False}

    def animate_out(step=1, total=7):
        p = step / total
        e = p * p  # smooth ease-in exit
        cur_y = int(target_y + (start_y - target_y) * e)
        half_bar = max(0, int(((h - 26) / 2) * (1 - e)))
        try:
            root.geometry(f"{w}x{h}+{x}+{cur_y}")
            canvas.coords(bar_id, pad_x - 15, h // 2 - half_bar, pad_x - 11, h // 2 + half_bar)
            if not blur:
                root.attributes("-alpha", target_alpha * (1 - e))
        except tk.TclError:
            return
        if step < total:
            root.after(12, lambda: animate_out(step + 1, total))
        else:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def close(_=None):
        if closing["active"]:
            return
        closing["active"] = True
        if anim:
            animate_out()
        else:
            try:
                root.destroy()
            except tk.TclError:
                pass

    def animate_in(step=1, total=7):
        p = step / total
        e = 1 - (1 - p) ** 3  # fast cubic ease-out (~84ms)
        cur_y = int(start_y + (target_y - start_y) * e)
        half_bar = int(((h - 26) / 2) * e)
        try:
            root.geometry(f"{w}x{h}+{x}+{cur_y}")
            canvas.coords(bar_id, pad_x - 15, h // 2 - half_bar, pad_x - 11, h // 2 + half_bar)
            if not blur:
                root.attributes("-alpha", target_alpha * e)
        except tk.TclError:
            return
        if step < total:
            root.after(12, lambda: animate_in(step + 1, total))

    canvas.bind("<Button-1>", close)
    if anim:
        root.after(1, animate_in)
    else:
        canvas.coords(bar_id, pad_x - 15, 13, pad_x - 11, h - 13)
        if not blur:
            root.attributes("-alpha", target_alpha)
    root.after(duration_ms, close)
    root.mainloop()


def ask_camera_startup() -> tuple[bool, bool]:
    """Modern centered startup prompt asking whether to enable the webcam feature."""
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    result = {"cam": True, "remember": False}
    root = tk.Tk()
    root.title("Focus Buddy")
    root.resizable(False, False)
    root.configure(bg="#f8fafc")
    root.attributes("-topmost", True)

    w, h = 440, 275
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{(sw - w) // 2}+{(sh - h) // 2}")

    wrap = tk.Frame(root, bg="#f8fafc", padx=26, pady=22)
    wrap.pack(fill="both", expand=True)

    tk.Label(wrap, text="🌿  Focus Buddy", bg="#f8fafc", fg="#0f172a",
             font=("Segoe UI Semibold", 15), anchor="w").pack(fill="x")
    tk.Label(wrap, text="How would you like to track focus this session?",
             bg="#f8fafc", fg="#64748b", font=("Segoe UI", 10), anchor="w").pack(fill="x", pady=(4, 16))

    rem_var = tk.BooleanVar(value=False)

    def pick(use_cam: bool):
        result["cam"] = use_cam
        result["remember"] = bool(rem_var.get())
        root.destroy()

    btns = tk.Frame(wrap, bg="#f8fafc")
    btns.pack(fill="x", pady=(0, 14))

    tk.Button(
        btns, text="Use Camera + App Tracking\nDetects posture, away & active apps",
        command=lambda: pick(True), bg="#10b981", fg="#ffffff",
        activebackground="#059669", activeforeground="#ffffff",
        relief="flat", bd=0, padx=14, pady=12, font=("Segoe UI Semibold", 10),
        cursor="hand2", justify="left", anchor="w"
    ).pack(fill="x", pady=(0, 8))

    tk.Button(
        btns, text="App-Only Mode (No Camera)\nTracks apps, websites & idle time with 0% camera use",
        command=lambda: pick(False), bg="#ffffff", fg="#0f172a",
        activebackground="#f1f5f9", activeforeground="#0f172a",
        relief="solid", bd=1, padx=14, pady=10, font=("Segoe UI", 9),
        cursor="hand2", justify="left", anchor="w"
    ).pack(fill="x")

    tk.Checkbutton(
        wrap, text="Remember my choice (don't ask every startup)",
        variable=rem_var, bg="#f8fafc", fg="#475569",
        activebackground="#f8fafc", selectcolor="#ffffff",
        font=("Segoe UI", 9), anchor="w"
    ).pack(fill="x")

    root.protocol("WM_DELETE_WINDOW", lambda: pick(True))
    root.mainloop()
    return result["cam"], result["remember"]


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--title", default="Focus Buddy")
    ap.add_argument("--body", default="")
    ap.add_argument("--accent", default="#10b981")
    ap.add_argument("--ms", type=int, default=5200)
    ap.add_argument("--pos", default="bottom-right")
    ap.add_argument("--ox", type=int, default=20)
    ap.add_argument("--oy", type=int, default=32)
    ap.add_argument("--theme", default="dark")
    ap.add_argument("--blur", type=int, default=1)
    ap.add_argument("--opacity", type=float, default=0.88)
    ap.add_argument("--round", dest="corner", default="small")
    ap.add_argument("--anim", type=int, default=1)
    args = ap.parse_args()
    show_popup(args.title, args.body, args.accent, args.ms, args.pos, args.ox, args.oy,
               args.theme, bool(args.blur), args.opacity, args.corner, bool(args.anim))
