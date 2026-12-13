"""Ask Jellyfin to scan its libraries (all of them, or one), and follow the scan's progress.

Uses Jellyfin's own API with an API key the user creates in Jellyfin (Dashboard -> API Keys) and
pastes into Tarab; the key is stored encrypted (botconfig secret "jellyfin_key"). Tarab only reads the
list of libraries and starts scans; it never changes Jellyfin's settings.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import botconfig, net

KEY_NAME = "jellyfin_key"


class JellyfinError(Exception):
    pass


@dataclass
class Library:
    id: str
    name: str
    kind: str              # music | movies | tvshows | ... ("" = mixed)
    paths: list[str]
    progress: float | None  # 0-100 while this library is being refreshed
    status: str             # Idle | Active | ...


@dataclass
class ScanState:
    running: bool
    percent: float | None
    libraries: list[Library]


def configured() -> bool:
    return bool(botconfig.load().get("jellyfin_url")) and botconfig.has_secret(KEY_NAME)


class Jellyfin:
    def __init__(self, url: str | None = None, key: str | None = None):
        self.url = (url or botconfig.load().get("jellyfin_url") or "").rstrip("/")
        self.key = key if key is not None else botconfig.load_secret(KEY_NAME)
        if not self.url:
            raise JellyfinError("Set the Jellyfin server address in Tarab (Settings → Jellyfin).")
        if not self.key:
            raise JellyfinError("Paste a Jellyfin API key in Tarab (Settings → Jellyfin).")

    def _call(self, method: str, path: str, timeout: float = 20):
        req = urllib.request.Request(self.url + path, method=method, data=b"" if method == "POST" else None,
                                     headers={"Authorization": f'MediaBrowser Token="{self.key}"',
                                              "Accept": "application/json", "User-Agent": "Tarab"})
        try:
            with net.urlopen(req, timeout=timeout) as r:
                body = r.read()
        except urllib.error.HTTPError as e:
            e.close()
            if e.code in (401, 403):
                raise JellyfinError("Jellyfin refused the API key (it may have been deleted). Create a new one in "
                                    "Jellyfin: Dashboard → API Keys.") from e
            raise JellyfinError(f"Jellyfin answered with an error ({e.code}).") from e
        except Exception as e:
            raise JellyfinError(f"Can't reach Jellyfin at {self.url} ({getattr(e, 'reason', e)}).") from e
        return json.loads(body) if body.strip() else None

    # ------------------------------------------------------------------ reading
    def server_name(self) -> str:
        info = self._call("GET", "/System/Info")
        return f"{info.get('ServerName', 'Jellyfin')} (Jellyfin {info.get('Version', '?')})"

    def libraries(self) -> list[Library]:
        out = []
        for f in self._call("GET", "/Library/VirtualFolders") or []:
            prog = f.get("RefreshProgress")
            out.append(Library(f.get("ItemId", ""), f.get("Name", "?"), (f.get("CollectionType") or "").lower(),
                               list(f.get("Locations") or []), float(prog) if prog is not None else None,
                               f.get("RefreshStatus") or ""))
        return out

    def state(self) -> ScanState:
        libs = self.libraries()
        running, pct = False, None
        try:
            for t in self._call("GET", "/ScheduledTasks?isHidden=false") or []:
                if t.get("Key") == "RefreshLibrary" and t.get("State") == "Running":
                    running, pct = True, t.get("CurrentProgressPercentage")
        except JellyfinError:
            pass
        active = [l for l in libs if (l.status or "").lower() == "active"]
        if active:
            running = True
            if pct is None:
                pct = sum(l.progress or 0 for l in active) / len(active)
        return ScanState(running, pct, libs)

    def find_library(self, name_or_kind: str) -> Library | None:
        key = (name_or_kind or "").strip().casefold()
        libs = self.libraries()
        for l in libs:
            if l.id == name_or_kind or l.name.casefold() == key:
                return l
        for l in libs:
            if l.kind == key or (key in ("music", "songs") and l.kind == "music"):
                return l
        return None

    def music_library(self, music_root: str | None = None) -> Library | None:
        """The library that holds Tarab's music folder (or the first music library)."""
        libs = self.libraries()
        if music_root:
            r = os.path.normcase(os.path.normpath(music_root))
            for l in libs:
                for p in l.paths:
                    p = os.path.normcase(os.path.normpath(p))
                    if r == p or r.startswith(p + os.sep) or p.startswith(r + os.sep):
                        return l
        return next((l for l in libs if l.kind == "music"), None)

    # ------------------------------------------------------------------ scanning
    def scan_all(self) -> None:
        """Same as 'Scan All Libraries' in the Jellyfin dashboard."""
        self._call("POST", "/Library/Refresh")

    def scan(self, lib: Library) -> None:
        """Scan one library for new, changed and removed files (keeps existing metadata)."""
        self._call("POST", f"/Items/{lib.id}/Refresh?Recursive=true&MetadataRefreshMode=Default"
                           "&ImageRefreshMode=Default&ReplaceAllMetadata=false&ReplaceAllImages=false")


QUIET_SECONDS = 60          # wait this long after the last change before asking for a scan
POLL_SECONDS = 20           # while Jellyfin is busy scanning, check again this often
MAX_WAIT_SECONDS = 45 * 60  # give up waiting for a running scan after this long, and ask anyway

log = logging.getLogger("tarab.jellyfin")


class _MusicScanScheduler:
    """One music scan after things go quiet, and never while Jellyfin is already scanning.

    Every change calls request(); the scan is asked for QUIET_SECONDS after the *last* request, so a
    burst of edits (or several /add) leads to a single scan. If Jellyfin is busy, it waits for that scan
    to finish first, so scans never stack up."""

    def __init__(self):
        self._lock = threading.Lock()
        self._due: float | None = None
        self._root: str | None = None
        self._thread: threading.Thread | None = None
        self.last_note = ""
        self.on_started = None      # callable(jf, library_name) run (in the scan thread) when a scan starts

    @property
    def pending(self) -> bool:
        with self._lock:
            return self._due is not None

    def request(self, music_root: str | None) -> None:
        with self._lock:
            self._due = time.monotonic() + QUIET_SECONDS
            self._root = music_root
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="jellyfin-music-scan", daemon=True)
            self._thread.start()

    def cancel(self) -> bool:
        """Drop a scan that is still waiting (e.g. the user started one by hand). True if one was waiting."""
        with self._lock:
            had = self._due is not None
            self._due = None
            return had

    def flush(self) -> None:
        """Ask now (e.g. the app is closing) if a scan is still waiting for its quiet moment."""
        with self._lock:
            if self._due is None:
                return
            self._due = time.monotonic()
        if self._thread:
            self._thread.join(timeout=8)

    def _run(self) -> None:
        waited = 0.0
        while True:
            with self._lock:
                due, root = self._due, self._root
            if due is None:
                return
            now = time.monotonic()
            if now < due:
                time.sleep(min(due - now, 1.0))
                continue
            try:
                jf = Jellyfin()
                if jf.state().running and waited < MAX_WAIT_SECONDS:
                    time.sleep(POLL_SECONDS)
                    waited += POLL_SECONDS
                    continue
                lib = jf.music_library(root)
                started = time.monotonic()
                if lib:
                    jf.scan(lib)
                    self.last_note = f"asked Jellyfin to scan “{lib.name}”"
                else:
                    jf.scan_all()
                    self.last_note = "asked Jellyfin to scan all libraries (no music library found)"
                log.info(self.last_note)
                cb = self.on_started
                if cb:
                    try:
                        cb(jf, lib.name if lib else "all libraries")
                    except Exception:
                        log.exception("scan-started callback failed")
            except JellyfinError as e:
                log.warning("couldn't ask Jellyfin to scan: %s", e)
                with self._lock:
                    self._due = None
                return
            waited = 0.0
            with self._lock:
                if self._due is not None and self._due <= started:   # no new change meanwhile: done
                    self._due = None
                    return


SCHEDULER = _MusicScanScheduler()


def autoscan_music(music_root: str | None = None) -> str:
    """After Tarab changed the music folder: schedule one Jellyfin music scan (see _MusicScanScheduler).
    Returns a short note for the user (empty when auto-scan is off or not set up). Never raises."""
    cfg = botconfig.load()
    if not cfg.get("jellyfin_autoscan", True) or not configured():
        return ""
    SCHEDULER.request(music_root)
    return "Jellyfin will scan your music about a minute after your last change."
