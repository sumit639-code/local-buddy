"""Windows active app, window title, and mouse/keyboard idle detector (pure ctypes, offline)."""
import ctypes
import ctypes.wintypes as wt
import os
import sys
import time
import urllib.parse

_BROWSER_APPS = {"msedge.exe", "chrome.exe", "brave.exe", "opera.exe", "vivaldi.exe", "firefox.exe"}
_PRIVATE_MARKERS = ("inprivate", "incognito", "private browsing")
_url_cache = {"key": None, "ts": 0.0, "url": ""}

_BROWSER_SUFFIXES = (
    " - Google Chrome",
    " - Microsoft Edge",
    " - Mozilla Firefox",
    " - Brave",
    " - Opera",
    " - Vivaldi",
)

if sys.platform == "win32":
    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

    class _LASTINPUTINFO(ctypes.Structure):
        _fields_ = [("cbSize", wt.UINT), ("dwTime", wt.DWORD)]

    _user32.GetForegroundWindow.restype = wt.HWND
    _user32.GetWindowTextLengthW.argtypes = [wt.HWND]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    _user32.GetWindowThreadProcessId.restype = wt.DWORD
    _kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
    _kernel32.OpenProcess.restype = wt.HANDLE
    _kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
    _kernel32.QueryFullProcessImageNameW.restype = wt.BOOL
    _kernel32.CloseHandle.argtypes = [wt.HANDLE]
    _kernel32.CloseHandle.restype = wt.BOOL


def get_idle_seconds() -> float:
    """Seconds since last mouse move, click, or keystroke."""
    if sys.platform != "win32":
        return 0.0
    lii = _LASTINPUTINFO()
    lii.cbSize = ctypes.sizeof(_LASTINPUTINFO)
    if not _user32.GetLastInputInfo(ctypes.byref(lii)):
        return 0.0
    now_ms = _kernel32.GetTickCount()
    elapsed_ms = (now_ms - lii.dwTime) & 0xFFFFFFFF
    return elapsed_ms / 1000.0


def is_screen_locked(app: str = "") -> bool:
    """Return True when Windows lock screen / UAC desktop is active."""
    if app and app.lower() in ("lockapp.exe", "logonui.exe"):
        return True
    if sys.platform != "win32":
        return False
    try:
        h = _user32.OpenInputDesktop(0, False, 0x0001)
        if not h:
            return True
        _user32.CloseDesktop(h)
    except Exception:
        pass
    return False


_audio_meter_tls = {}


def is_audio_playing(threshold: float = 0.001) -> bool:
    """Return True when default Windows speakers are actively outputting audio."""
    if sys.platform != "win32":
        return False
    try:
        import threading
        import comtypes
        from ctypes import POINTER, c_float, c_uint32
        from comtypes import COMMETHOD, GUID, HRESULT

        tid = threading.get_ident()
        meter = _audio_meter_tls.get(tid)
        if meter is None:
            comtypes.CoInitialize()
            CLSID_MMDeviceEnumerator = GUID("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
            IID_IAudioMeterInformation = GUID("{C02216F6-8C67-4B5B-9D00-D008E73E0064}")

            class IAudioMeterInformation(comtypes.IUnknown):
                _iid_ = IID_IAudioMeterInformation
                _methods_ = [
                    COMMETHOD([], HRESULT, "GetPeakValue", (["out"], POINTER(c_float), "pfPeak")),
                    COMMETHOD([], HRESULT, "GetMeteringChannelCount", (["out"], POINTER(c_uint32), "pnChannels")),
                    COMMETHOD([], HRESULT, "GetChannelsPeakValues", (["in"], c_uint32, "u32ChannelCount"), (["out"], POINTER(c_float), "afPeakValues")),
                    COMMETHOD([], HRESULT, "QueryHardwareSupport", (["out"], POINTER(c_uint32), "pdwHardwareSupportMask")),
                ]

            class IMMDevice(comtypes.IUnknown):
                _iid_ = GUID("{D666063F-1587-4E43-81F1-B948E807363F}")
                _methods_ = [
                    COMMETHOD([], HRESULT, "Activate", (["in"], POINTER(GUID), "iid"), (["in"], c_uint32, "dwClsCtx"), (["in"], ctypes.c_void_p, "pActivationParams"), (["out"], POINTER(ctypes.c_void_p), "ppInterface")),
                ]

            class IMMDeviceEnumerator(comtypes.IUnknown):
                _iid_ = GUID("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
                _methods_ = [
                    COMMETHOD([], HRESULT, "EnumAudioEndpoints", (["in"], c_uint32, "dataFlow"), (["in"], c_uint32, "dwStateMask"), (["out"], POINTER(ctypes.c_void_p), "ppDevices")),
                    COMMETHOD([], HRESULT, "GetDefaultAudioEndpoint", (["in"], c_uint32, "dataFlow"), (["in"], c_uint32, "role"), (["out"], POINTER(POINTER(IMMDevice)), "ppEndpoint")),
                ]

            enum = comtypes.CoCreateInstance(CLSID_MMDeviceEnumerator, IMMDeviceEnumerator, comtypes.CLSCTX_ALL)
            dev = enum.GetDefaultAudioEndpoint(0, 1)
            ptr = dev.Activate(ctypes.byref(IID_IAudioMeterInformation), comtypes.CLSCTX_ALL, None)
            meter = ctypes.cast(ptr, POINTER(IAudioMeterInformation))
            _audio_meter_tls[tid] = meter

        return float(meter.GetPeakValue()) > threshold
    except Exception:
        _audio_meter_tls.clear()
        return False


def get_browser_url(hwnd: int, app: str, title: str) -> str:
    """Read active tab URL from Edge/Chrome address bar via UI Automation (cached 2s)."""
    if sys.platform != "win32" or not hwnd or app.lower() not in _BROWSER_APPS:
        return ""
    now = time.time()
    key = (hwnd, title)
    if _url_cache["key"] == key and (now - _url_cache["ts"]) < 2.0:
        return _url_cache["url"]
    url = ""
    try:
        import uiautomation as auto
        with auto.UIAutomationInitializerInThread():
            ctrl = auto.ControlFromHandle(hwnd)
            if ctrl:
                # Edge/Chrome address bar
                edit = ctrl.EditControl(searchDepth=10, Name="Address and search bar")
                if not edit.Exists(0, 0):
                    edit = ctrl.EditControl(searchDepth=10)
                if edit.Exists(0, 0):
                    url = (edit.GetValuePattern().Value or "").strip()
    except Exception:
        url = ""
    _url_cache.update(key=key, ts=now, url=url)
    return url


def get_active_window() -> tuple[str, str]:
    """Return (process_name, window_title) of the current foreground window."""
    if sys.platform != "win32":
        return "", ""
    hwnd = _user32.GetForegroundWindow()
    if not hwnd:
        return "", ""

    length = _user32.GetWindowTextLengthW(hwnd)
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

    pid = wt.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    app = ""
    if pid.value:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
        if handle:
            try:
                size = wt.DWORD(512)
                pbuf = ctypes.create_unicode_buffer(512)
                if _kernel32.QueryFullProcessImageNameW(handle, 0, pbuf, ctypes.byref(size)):
                    app = os.path.basename(pbuf.value)
            finally:
                _kernel32.CloseHandle(handle)
    return app, title


def is_private_window(app: str, title: str) -> bool:
    """Return True if the active browser window is InPrivate / Incognito / Private."""
    if not app or app.lower() not in _BROWSER_APPS:
        return False
    tl = (title or "").lower()
    return any(m in tl for m in _PRIVATE_MARKERS)


def get_active_context() -> tuple[str, str, str]:
    """Return (app, title, url) for the foreground window."""
    if sys.platform != "win32":
        return "", "", ""
    hwnd = _user32.GetForegroundWindow()
    app, title = get_active_window()
    if is_private_window(app, title):
        return app, "Private", ""
    url = get_browser_url(hwnd or 0, app, title) if hwnd else ""
    return app, title, url


def extract_site(app: str, title: str, url: str = "") -> str:
    """Return clean domain from URL if available, else strip browser suffix from title."""
    if is_private_window(app, title) or (app.lower() in _BROWSER_APPS and title == "Private"):
        return "Private"
    if url:
        raw = url if "://" in url else f"https://{url}"
        host = urllib.parse.urlparse(raw).netloc.lower()
        if host.startswith("www."):
            host = host[4:]
        if host in ("127.0.0.1:8765", "localhost:8765"):
            return "Focus Buddy"
        if host:
            return host
    if app.lower() not in _BROWSER_APPS:
        if "whatsapp" in (title or "").lower():
            return "WhatsApp"
        return app[:-4] if app.lower().endswith(".exe") else (app or title or "Unknown")
    if not title:
        return app or "Unknown"
    for suf in _BROWSER_SUFFIXES:
        if title.endswith(suf):
            clean = title[: -len(suf)].strip()
            return clean or app
    return title or app


def _normalize_pattern(pat: str) -> str:
    p = pat.strip().lower()
    for prefix in ("https://", "http://"):
        if p.startswith(prefix):
            p = p[len(prefix):]
    if p.startswith("www."):
        p = p[4:]
    return p.rstrip("/")


def parse_patterns(raw: str) -> list[str]:
    return [n for n in (_normalize_pattern(p) for p in (raw or "").replace("\n", ",").split(",")) if n]


_STRICT_EXEMPT_APPS = {"shellexperiencehost.exe", "searchhost.exe", "lockapp.exe", "logonui.exe", "pythonw.exe"}


def match_goal(app: str, title: str, allowed_raw: str, blocked_raw: str,
               url: str = "", strict_mode: bool = False) -> str:
    """Return 'blocked', 'allowed', or 'neutral' for the active app + title + url."""
    hay = f"{app} {title} {url}".lower()
    if not hay.strip():
        return "neutral"
    # Don't penalize the user for checking Focus Buddy itself
    if "focus buddy" in hay or "127.0.0.1:8765" in hay or "localhost:8765" in hay:
        return "neutral"
    for pat in parse_patterns(blocked_raw):
        if pat in hay:
            return "blocked"
    for pat in parse_patterns(allowed_raw):
        if pat in hay:
            return "allowed"
    if strict_mode and app.lower() not in _STRICT_EXEMPT_APPS:
        return "blocked"
    return "neutral"
