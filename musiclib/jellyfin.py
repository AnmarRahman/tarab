"""Ask Jellyfin to scan its libraries (all of them, or one), and follow the scan's progress.

Uses Jellyfin's own API with an API key the user creates in Jellyfin (Dashboard -> API Keys) and
pastes into Tarab; the key is stored encrypted (botconfig secret "jellyfin_key"). Tarab only reads the
list of libraries and starts scans; it never changes Jellyfin's settings.
"""
from __future__ import annotations

import json
import os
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


def autoscan_music(music_root: str | None = None) -> str:
    """After Tarab changed the music folder: ask Jellyfin to scan the music library, if set up.
    Returns a short note (empty when nothing was done). Never raises."""
    cfg = botconfig.load()
    if not cfg.get("jellyfin_autoscan", True) or not configured():
        return ""
    try:
        jf = Jellyfin()
        lib = jf.music_library(music_root)
        if lib:
            jf.scan(lib)
            return f"Jellyfin is scanning “{lib.name}”."
        jf.scan_all()
        return "Jellyfin is scanning all libraries."
    except JellyfinError as e:
        return f"(Couldn't ask Jellyfin to scan: {e})"
