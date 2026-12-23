"""Update Tarab.exe from the newest GitHub release, from the app or from Discord (/update).

A release carries two files: Tarab.exe and Tarab.exe.sha256 (built by .github/workflows/release.yml).
Installing an update:
  1. download the new exe next to the running one, as Tarab.new.exe, and check its SHA-256;
  2. rename the running exe to Tarab.old.exe (Windows allows renaming a running program, not deleting it)
     and the new one to Tarab.exe;
  3. the caller restarts (the app relaunches itself; the bot starts a new bot and exits).
Tarab.old.exe is removed at the next start. Nothing in the music folder is touched.
Only works for the built exe: when running from source, update with git instead.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.request
from dataclasses import dataclass
from typing import Callable

from . import __version__, net

REPO = "AnmarRahman/tarab"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
EXE_NAME = "Tarab.exe"
UA = {"User-Agent": "Tarab-updater", "Accept": "application/vnd.github+json"}


class UpdateError(Exception):
    pass


@dataclass
class Release:
    version: str
    notes: str
    exe_url: str
    sha_url: str
    size: int
    page: str


def parse_version(v: str) -> tuple:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3]) or (0,)


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def exe_path() -> str:
    return os.path.abspath(sys.executable)


def _get(url: str, timeout: float = 20) -> bytes:
    req = urllib.request.Request(url, headers=UA)
    with net.urlopen(req, timeout=timeout) as r:
        return r.read()


def latest() -> Release:
    try:
        data = json.loads(_get(API))
    except Exception as e:
        raise UpdateError(f"Couldn't reach GitHub to check for updates ({e}).") from e
    assets = {a["name"]: a for a in data.get("assets", [])}
    exe, sha = assets.get(EXE_NAME), assets.get(EXE_NAME + ".sha256")
    if not exe or not sha:
        raise UpdateError("The newest release on GitHub has no Tarab.exe yet (it may still be building).")
    return Release(version=data.get("tag_name", "").lstrip("v"), notes=(data.get("body") or "").strip(),
                   exe_url=exe["browser_download_url"], sha_url=sha["browser_download_url"],
                   size=int(exe.get("size") or 0), page=data.get("html_url", ""))


def check() -> tuple[bool, Release]:
    """(newer than this copy?, release)"""
    r = latest()
    return parse_version(r.version) > parse_version(__version__), r


def _old_exes(folder: str) -> list[str]:
    try:
        return [os.path.join(folder, f) for f in os.listdir(folder) if re.fullmatch(r"Tarab\.old(-\d+)?\.exe", f)]
    except OSError:
        return []


def cleanup_old() -> None:
    """Remove exes left by updates. One that is still running can't be removed: it goes next time."""
    if is_frozen():
        for old in _old_exes(os.path.dirname(exe_path())):
            _rm(old)


def install(r: Release, progress: Callable[[str], None] | None = None) -> str:
    """Download and swap in the new exe. Returns the path of the (new) Tarab.exe."""
    say = progress or (lambda m: None)
    if not is_frozen():
        raise UpdateError("This copy runs from source code: update it with git instead.")
    cur = exe_path()
    folder = os.path.dirname(cur)
    new = os.path.join(folder, "Tarab.new.exe")
    old = os.path.join(folder, "Tarab.old.exe")
    say(f"Downloading Tarab {r.version}…")
    try:
        expected = _get(r.sha_url).decode("ascii", "replace").split()[0].lower()
        req = urllib.request.Request(r.exe_url, headers=UA)
        h = hashlib.sha256()
        done = 0
        with net.urlopen(req, timeout=60) as resp, open(new, "wb") as f:
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                f.write(chunk); h.update(chunk); done += len(chunk)
                if r.size:
                    say(f"Downloading Tarab {r.version}… {done * 100 // r.size}%")
    except Exception as e:
        _rm(new)
        raise UpdateError(f"Download failed: {e}") from e
    if h.hexdigest() != expected or not re.fullmatch(r"[0-9a-f]{64}", expected):
        _rm(new)
        raise UpdateError("The downloaded file didn't match its checksum, so it was thrown away. Try again later.")
    with open(new, "rb") as f:
        if f.read(2) != b"MZ":
            _rm(new)
            raise UpdateError("The downloaded file isn't a Windows program, so it was thrown away.")
    say("Installing…")
    # A Tarab window opened before an earlier update still runs from Tarab.old.exe, which Windows won't
    # let us overwrite: then this copy gets another name.
    for p in _old_exes(folder):
        _rm(p)
    n = 1
    while os.path.exists(old):
        n += 1
        old = os.path.join(folder, f"Tarab.old-{n}.exe")
    try:
        os.replace(cur, old)
    except OSError as e:
        _rm(new)
        raise UpdateError(f"Couldn't replace Tarab.exe ({e}). Is the folder read-only?") from e
    try:
        os.replace(new, os.path.join(folder, EXE_NAME))
    except OSError as e:
        os.replace(old, cur)   # put the old one back
        raise UpdateError(f"Couldn't install the new version ({e}).") from e
    return os.path.join(folder, EXE_NAME)


def _rm(p: str):
    try:
        os.remove(p)
    except OSError:
        pass


def clean_env() -> dict:
    """Environment for starting another copy of Tarab.exe.

    The built exe unpacks itself into a temporary _MEI folder and tells its own child processes where
    that is. A second Tarab started from this one would otherwise reuse this copy's folder, which
    Windows deletes when this copy closes, leaving the new one without its files (seen as "No such file
    or directory: ...\\_MEI...\\base_library.zip"). This makes the new copy unpack its own folder."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEIPASS"))}
    env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
    return env


def launch(args: list[str]) -> None:
    """Start the (new) Tarab.exe detached, as an independent copy."""
    exe = os.path.join(os.path.dirname(exe_path()), EXE_NAME)
    flags = 0x00000008 | 0x00000200   # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([exe, *args], creationflags=flags, close_fds=True,
                     cwd=os.path.dirname(exe), env=clean_env())
