"""GitHub self-updater for Focus Buddy (supports both git clones and ZIP installs)."""
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
import zipfile
from pathlib import Path

from config import BASE, DATA

VERSION_FILE = DATA / "version.json"
_PRESERVE_PREFIXES = ("data/", ".venv/", "models/", "sounds/")


def _run_git(args: list[str]) -> tuple[int, str]:
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=str(BASE),
            capture_output=True,
            text=True,
            timeout=15,
            creationflags=flags,
        )
        return r.returncode, (r.stdout or r.stderr or "").strip()
    except Exception as e:
        return 1, str(e)


def detect_github_repo() -> str:
    """Try to parse owner/repo from `git remote get-url origin`."""
    if not (BASE / ".git").exists():
        return ""
    rc, out = _run_git(["remote", "get-url", "origin"])
    if rc != 0 or not out:
        return ""
    m = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", out.strip())
    return m.group(1) if m else ""


def get_local_version() -> dict:
    if (BASE / ".git").exists():
        rc1, sha = _run_git(["rev-parse", "--short", "HEAD"])
        rc2, msg = _run_git(["show", "-s", "--format=%s", "HEAD"])
        if rc1 == 0 and sha:
            return {"sha": sha, "msg": msg if rc2 == 0 else "", "mode": "git"}
    try:
        if VERSION_FILE.exists():
            d = json.loads(VERSION_FILE.read_text(encoding="utf-8"))
            return {"sha": d.get("sha", "local"), "msg": d.get("msg", ""), "mode": "zip"}
    except Exception:
        pass
    return {"sha": "local", "msg": "Local install", "mode": "zip"}


def check_for_updates(repo: str, branch: str = "main") -> dict:
    repo = (repo or "").strip().strip("/")
    branch = (branch or "main").strip()
    local = get_local_version()
    if not repo or "/" not in repo:
        return {"ok": False, "msg": "Enter a GitHub repo like username/focus-watcher", "local": local, "has_update": False}

    url = f"https://api.github.com/repos/{repo}/commits/{branch}"
    req = urllib.request.Request(url, headers={"User-Agent": "FocusBuddy-Updater", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "msg": f"GitHub check failed: {e}", "local": local, "has_update": False}

    full_sha = data.get("sha", "")
    short_sha = full_sha[:7]
    commit = data.get("commit") or {}
    msg = (commit.get("message") or "").splitlines()[0]
    date = ((commit.get("committer") or {}).get("date") or "")[:19].replace("T", " ")
    html_url = data.get("html_url") or f"https://github.com/{repo}"

    has_update = bool(short_sha and short_sha != local.get("sha"))
    return {
        "ok": True,
        "has_update": has_update,
        "local": local,
        "remote": {"sha": short_sha, "full_sha": full_sha, "msg": msg, "date": date, "url": html_url},
        "msg": "Update available!" if has_update else "You are up to date.",
    }


def _file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else ""


def apply_update(repo: str, branch: str = "main") -> dict:
    repo = (repo or "").strip().strip("/")
    branch = (branch or "main").strip()
    if not repo or "/" not in repo:
        return {"ok": False, "msg": "Invalid GitHub repo"}

    req_file = BASE / "requirements.txt"
    req_before = _file_hash(req_file)

    if (BASE / ".git").exists():
        rc, out = _run_git(["pull", "--ff-only", "origin", branch])
        if rc != 0:
            return {"ok": False, "msg": f"git pull failed: {out}"}
    else:
        chk = check_for_updates(repo, branch)
        if not chk.get("ok"):
            return chk
        zip_url = f"https://github.com/{repo}/archive/refs/heads/{branch}.zip"
        req = urllib.request.Request(zip_url, headers={"User-Agent": "FocusBuddy-Updater"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                raw = resp.read()
        except Exception as e:
            return {"ok": False, "msg": f"Download failed: {e}"}

        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                names = zf.namelist()
                root_prefix = names[0].split("/")[0] + "/" if names else ""
                for member in names:
                    if not member.startswith(root_prefix):
                        continue
                    rel = member[len(root_prefix):]
                    if not rel or rel.endswith("/"):
                        continue
                    if any(rel.startswith(p) for p in _PRESERVE_PREFIXES):
                        continue
                    dest = BASE / rel
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(member) as src, open(dest, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            VERSION_FILE.write_text(json.dumps({
                "sha": chk["remote"]["sha"],
                "msg": chk["remote"]["msg"],
            }, indent=2), encoding="utf-8")
        except Exception as e:
            return {"ok": False, "msg": f"Extract failed: {e}"}

    if _file_hash(req_file) != req_before:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        subprocess.run(
            [sys.executable, "-m", "pip", "install", "-r", str(req_file)],
            capture_output=True,
            timeout=180,
            creationflags=flags,
        )

    return {"ok": True, "msg": "Update downloaded! Restarting Focus Buddy..."}


def schedule_restart():
    """Spawn a fresh tray.py after 2s and exit the current process cleanly."""
    pyw = BASE / ".venv" / "Scripts" / "pythonw.exe"
    exe = str(pyw if pyw.exists() else Path(sys.executable))
    tray = str(BASE / "tray.py")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    code = f"import time, subprocess; time.sleep(2); subprocess.Popen([{exe!r}, {tray!r}], cwd={str(BASE)!r})"

    def _do():
        subprocess.Popen(
            [exe, "-c", code],
            cwd=str(BASE),
            creationflags=flags,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        os._exit(0)

    threading.Timer(0.4, _do).start()
