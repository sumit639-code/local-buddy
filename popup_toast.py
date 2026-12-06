"""60fps frosted-glass Dynamic-Island-style Windows popup notification (per-pixel alpha)."""
import argparse
import ctypes
import ctypes.wintypes as wt
import math
import time
import tkinter as tk
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageGrab

# Win32 constants for UpdateLayeredWindow
_WS_EX_LAYERED = 0x00080000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_NOACTIVATE = 0x08000000
_GWL_EXSTYLE = -20
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_DIB_RGB_COLORS = 0


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


class _SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_long), ("cy", ctypes.c_long)]


class _BLENDFUNCTION(ctypes.Structure):
    _fields_ = [
        ("BlendOp", ctypes.c_ubyte),
        ("BlendFlags", ctypes.c_ubyte),
        ("SourceConstantAlpha", ctypes.c_ubyte),
        ("AlphaFormat", ctypes.c_ubyte),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
        ("biPlanes", wt.WORD), ("biBitCount", wt.WORD), ("biCompression", wt.DWORD),
        ("biSizeImage", wt.DWORD), ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
        ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD),
    ]


def _load_font(size: int, bold: bool = False):
    candidates = (
        ["C:/Windows/Fonts/seguisb.ttf", "C:/Windows/Fonts/segoeui.ttf"]
        if bold else ["C:/Windows/Fonts/segoeui.ttf"]
    )
    for p in candidates:
        try:
            return ImageFont.truetype(p, size)
        except OSError:
            pass
    return ImageFont.load_default()


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font, max_w: int) -> list[str]:
    words = text.split()
    lines, cur = [], ""
    for w in words:
        test = f"{cur} {w}".strip()
        if draw.textlength(test, font=font) <= max_w:
            cur = test
        else:
            if cur:
                lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines or [""]


def _push_layered(hwnd: int, img: Image.Image, x: int, y: int):
    """Blit a premultiplied-alpha RGBA Pillow image onto a layered Win32 HWND."""
    w, h = img.size
    # Convert RGBA -> premultiplied BGRA (top-down DIB via negative biHeight)
    rgba = img.convert("RGBA")
    r, g, b, a = rgba.split()
    # Premultiply RGB by A using Pillow point/composite
    zero = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    premult = Image.alpha_composite(zero, rgba)
    r, g, b, a = premult.split()
    bgra = Image.merge("RGBA", (b, g, r, a)).tobytes()

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32

    screen_dc = user32.GetDC(0)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bmi = _BITMAPINFOHEADER()
    bmi.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.biWidth = w
    bmi.biHeight = -h  # top-down
    bmi.biPlanes = 1
    bmi.biBitCount = 32
    bmi.biCompression = 0

    bits = ctypes.c_void_p()
    hbmp = gdi32.CreateDIBSection(mem_dc, ctypes.byref(bmi), _DIB_RGB_COLORS, ctypes.byref(bits), None, 0)
    old_bmp = gdi32.SelectObject(mem_dc, hbmp)
    ctypes.memmove(bits, bgra, len(bgra))

    pt_dst = _POINT(x, y)
    sz = _SIZE(w, h)
    pt_src = _POINT(0, 0)
    blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)

    user32.UpdateLayeredWindow(
        wt.HWND(hwnd), screen_dc, ctypes.byref(pt_dst), ctypes.byref(sz),
        mem_dc, ctypes.byref(pt_src), 0, ctypes.byref(blend), _ULW_ALPHA,
    )
    gdi32.SelectObject(mem_dc, old_bmp)
    gdi32.DeleteObject(hbmp)
    gdi32.DeleteDC(mem_dc)
    user32.ReleaseDC(0, screen_dc)


def show_popup(title: str, body: str, accent: str = "#10b981", duration_ms: int = 5200,
               pos: str = "bottom-right", ox: int = 20, oy: int = 32,
               theme: str = "dark", blur: bool = True, opacity: float = 0.88, corner: str = "round",
               anim: bool = True):
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    font_body = _load_font(17, bold=True)
    font_sub = _load_font(12, bold=False)

    w = 480
    probe_img = Image.new("RGBA", (w, 240))
    probe_draw = ImageDraw.Draw(probe_img)
    lines = _wrap_text(probe_draw, body, font_body, w - 82)
    line_h = 24
    h = max(112, min(220, 56 + len(lines) * line_h))

    root = tk.Tk()
    root.withdraw()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    sw, sh = root.winfo_screenwidth(), root.winfo_screenheight()

    mx, my = max(0, int(ox)), max(0, int(oy))
    if pos == "top-right":
        x, y = sw - w - mx, my
    elif pos == "top-left":
        x, y = mx, my
    elif pos == "bottom-left":
        x, y = mx, sh - h - my
    elif pos == "top-center":
        x, y = (sw - w) // 2, my
    else:
        x, y = sw - w - mx, sh - h - my

    pad_win = 14
    cw_max, ch_max = w + pad_win * 2, h + pad_win * 2
    wx, wy = x - pad_win, y - pad_win

    # Capture & blur the exact screen region behind the popup BEFORE showing the window
    bg_blur = None
    if blur:
        try:
            grab = ImageGrab.grab(bbox=(wx, wy, wx + cw_max, wy + ch_max)).convert("RGBA")
            bg_blur = grab.filter(ImageFilter.GaussianBlur(radius=18))
        except Exception:
            bg_blur = None

    root.geometry(f"{cw_max}x{ch_max}+{wx}+{wy}")
    root.deiconify()
    root.update_idletasks()

    hwnd = ctypes.windll.user32.GetParent(root.winfo_id()) or root.winfo_id()
    ex = ctypes.windll.user32.GetWindowLongW(wt.HWND(hwnd), _GWL_EXSTYLE)
    ctypes.windll.user32.SetWindowLongW(
        wt.HWND(hwnd), _GWL_EXSTYLE,
        ex | _WS_EX_LAYERED | _WS_EX_TOPMOST | _WS_EX_TOOLWINDOW | _WS_EX_NOACTIVATE,
    )

    is_light = theme == "light"
    op = max(0.3, min(1.0, float(opacity)))
    tint_rgb = (255, 255, 255) if is_light else (18, 22, 32)
    tint_alpha = int(255 * (op * 0.72 if bg_blur is not None else op))
    fg_rgb = (15, 23, 42) if is_light else (248, 250, 252)
    sub_rgb = (100, 116, 139) if is_light else (160, 174, 192)
    border_rgb = (255, 255, 255, 165) if is_light else (255, 255, 255, 58)
    max_rad = {"none": 2, "small": 12, "round": 24, "pill": min(w, h) // 2}.get(corner, 24)

    # Pre-composite frosted backdrop + tint ONCE (halves per-frame CPU work for 60fps)
    if bg_blur is not None:
        base_card = Image.alpha_composite(bg_blur, Image.new("RGBA", (cw_max, ch_max), (*tint_rgb, tint_alpha)))
    else:
        base_card = Image.new("RGBA", (cw_max, ch_max), (*tint_rgb, tint_alpha))

    def render_frame(pw: float, ph: float, text_alpha: float, overall_alpha: float = 1.0):
        cw = max(16, min(cw_max, int(round(pw))))
        ch = max(12, min(ch_max, int(round(ph))))
        cx0 = pad_win + ((w - cw) // 2 if pos == "top-center" else (w - cw if "right" in pos else 0))
        cy0 = pad_win + (0 if "top" in pos else (h - ch))
        rad = min(max_rad, min(cw, ch) // 2)

        mask_2x = Image.new("L", (cw_max * 2, ch_max * 2), 0)
        md = ImageDraw.Draw(mask_2x)
        md.rounded_rectangle(
            (cx0 * 2, cy0 * 2, (cx0 + cw) * 2 - 1, (cy0 + ch) * 2 - 1),
            radius=rad * 2, fill=int(255 * overall_alpha),
        )
        mask = mask_2x.resize((cw_max, ch_max), Image.Resampling.BILINEAR)

        card = base_card.copy()
        d = ImageDraw.Draw(card)
        d.rounded_rectangle((cx0, cy0, cx0 + cw - 1, cy0 + ch - 1), radius=rad, outline=border_rgb, width=1)

        if text_alpha > 0.04 and ch >= 60:
            ta = int(255 * max(0.0, min(1.0, text_alpha)))
            ax = cx0 + (26 if corner == "pill" else 18)
            d.rounded_rectangle((ax, cy0 + 18, ax + 5, cy0 + ch - 18), radius=2, fill=accent)
            tx = ax + 16
            ty = cy0 + 18
            for ln in lines:
                d.text((tx, ty), ln, font=font_body, fill=(*fg_rgb, ta))
                ty += line_h
            d.text((tx, cy0 + ch - 28), title, font=font_sub, fill=(*sub_rgb, ta))
            d.text((cx0 + cw - 28, cy0 + 15), "\u00d7", font=font_sub, fill=(*sub_rgb, ta))

        card.putalpha(mask)
        _push_layered(hwnd, card, wx, wy)

    closing = {"active": False}

    def animate_out(t0=None):
        if t0 is None:
            t0 = time.perf_counter()
        p = min(1.0, (time.perf_counter() - t0) / 0.19)
        if p < 0.55:
            k = (p / 0.55) ** 2
            pw = w * (1 - 0.35 * k)
            ph = h + (14 - h) * k
            ta = max(0.0, 1.0 - p * 3.2)
            oa = 1.0
        else:
            k = (p - 0.55) / 0.45
            pw = w * 0.65 * (1 - k * 0.85)
            ph = 14 * (1 - k * 0.5)
            ta = 0.0
            oa = 1.0 - k
        try:
            render_frame(pw, ph, ta, oa)
        except Exception:
            pass
        if p < 1.0:
            root.after(10, lambda: animate_out(t0))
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

    def animate_in(t0=None):
        if t0 is None:
            t0 = time.perf_counter()
        p = min(1.0, (time.perf_counter() - t0) / 0.23)
        # Subtle easeOutBack (~4% overshoot bounce, then smooth settle)
        c1 = 1.25
        c3 = c1 + 1.0
        e = 1.0 + c3 * ((p - 1.0) ** 3) + c1 * ((p - 1.0) ** 2)
        pw = 38 + (w - 38) * e
        ph = 38 + (h - 38) * e
        ta = max(0.0, (p - 0.3) / 0.7)
        try:
            render_frame(pw, ph, ta, min(1.0, p * 2.5))
        except Exception:
            pass
        if p < 1.0:
            root.after(10, lambda: animate_in(t0))

    root.bind("<Button-1>", close)
    if anim:
        root.after(1, animate_in)
    else:
        render_frame(w, h, 1.0, 1.0)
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
    ap.add_argument("--round", dest="corner", default="round")
    ap.add_argument("--anim", type=int, default=1)
    args = ap.parse_args()
    show_popup(args.title, args.body, args.accent, args.ms, args.pos, args.ox, args.oy,
               args.theme, bool(args.blur), args.opacity, args.corner, bool(args.anim))
