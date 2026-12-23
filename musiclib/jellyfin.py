"""Ask Jellyfin to scan its libraries (all of them, or one), and follow the scan's progress.

Uses Jellyfin's own API with an API key the user creates in Jellyfin (Dashboard -> API Keys) and
pastes into Tarab; the key is stored encrypted (botconfig secret "jellyfin_key"). Tarab only reads the
list of libraries, starts scans and sends playlist covers; it never changes Jellyfin's settings.

Covers are sent because Jellyfin doesn't reliably pick up the picture next to a playlist file: when it
re-reads a playlist it makes its own collage of four songs' art (four times the same one for an album).
"""
from __future__ import annotations

import base64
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

    def _call(self, method: str, path: str, timeout: float = 20, data: bytes | None = None,
              content_type: str = ""):
        headers = {"Authorization": f'MediaBrowser Token="{self.key}"', "Accept": "application/json",
                   "User-Agent": "Tarab"}
        if content_type:
            headers["Content-Type"] = content_type
        if data is None and method == "POST":
            data = b""
        req = urllib.request.Request(self.url + path, method=method, data=data, headers=headers)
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

    def playlists(self) -> list[tuple[str, str, str]]:
        """[(id, name, path)] of every playlist Jellyfin knows."""
        d = self._call("GET", "/Items?IncludeItemTypes=Playlist&Recursive=true&Fields=Path") or {}
        return [(i.get("Id", ""), i.get("Name", ""), i.get("Path") or "") for i in d.get("Items") or []]

    def refresh_playlist(self, item_id: str) -> None:
        """Re-read one playlist file, so songs added to it are linked (Jellyfin otherwise keeps its old copy)."""
        self._call("POST", f"/Items/{item_id}/Refresh?Recursive=false&MetadataRefreshMode=FullRefresh"
                           "&ImageRefreshMode=Default&ReplaceAllMetadata=true&ReplaceAllImages=false")

    def refresh_playlists(self, names) -> list[str]:
        """Re-read the playlists with these names (or all of them for names == "all"). Returns the names done."""
        want = None if names == "all" else {n.casefold() for n in names}
        done = []
        for pid, name, path in self.playlists():
            stem = os.path.splitext(os.path.basename(path.replace("\\", "/")))[0] if path else name
            if want is None or name.casefold() in want or stem.casefold() in want:
                self.refresh_playlist(pid)
                done.append(name)
        return done

    # ------------------------------------------------------------------ covers
    def send_covers(self, wanted: dict[str, tuple[bytes, str, bool]]) -> list[str]:
        """Give playlists their covers (see covers.wanted_covers) where Jellyfin shows something else.
        Returns the names of the playlists that got one. An album's art only replaces Jellyfin's own
        collage, never a picture the user picked in Jellyfin."""
        want = {k.casefold(): v for k, v in wanted.items()}
        sent = []
        for pid, name, path in self.playlists():
            stem, ext = os.path.splitext(path.replace("\\", "/").rsplit("/", 1)[-1])
            cover = want.get(stem.casefold()) if ext.lower() in (".m3u", ".m3u8") else None
            if not cover:
                continue
            data, kind, chosen = cover
            now = next((i for i in self._call("GET", f"/Items/{pid}/Images") or []
                        if i.get("ImageType") == "Primary"), None)
            if now:
                folder = path.replace("\\", "/").rsplit("/", 1)[0].casefold()
                where = (now.get("Path") or "").replace("\\", "/").rsplit("/", 1)[0].casefold()
                if now.get("Size") == len(data) or (chosen and where == folder):
                    continue        # it already shows this cover
                collage = (now.get("Width"), now.get("Height")) == (600, 600) and \
                    (now.get("Path") or "").lower().endswith(".png")
                if not chosen and not collage:
                    continue
            mime = {".jpg": "image/jpeg", ".png": "image/png", ".webp": "image/webp"}[kind]
            self._call("POST", f"/Items/{pid}/Images/Primary", timeout=60, data=base64.b64encode(data),
                       content_type=mime)
            sent.append(name or stem)
        return sent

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
PLAYLIST_SETTLE_SECONDS = 10  # pause before/after the scan before re-reading changed playlists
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
        self.on_started = None      # callable(jf, library_name, playlist_names) run when a scan starts
        self._playlists: set[str] = set()
        self._all_playlists = False

    @property
    def pending(self) -> bool:
        with self._lock:
            return self._due is not None

    def request(self, music_root: str | None, playlists=None) -> None:
        """playlists: names of playlists that changed ("all" when unknown, e.g. after an undo)."""
        with self._lock:
            self._due = time.monotonic() + QUIET_SECONDS
            self._root = music_root
            if playlists == "all":
                self._all_playlists = True
            elif playlists:
                self._playlists.update(playlists)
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
                with self._lock:
                    pls = "all" if self._all_playlists else sorted(self._playlists)
                    self._playlists, self._all_playlists = set(), False
                cb = self.on_started
                if cb:
                    try:
                        cb(jf, lib.name if lib else "all libraries", pls)
                    except Exception:
                        log.exception("scan-started callback failed")
                self._after_scan(jf, root, pls)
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


    def _after_scan(self, jf, root, pls) -> None:
        """Wait until the scan has registered the new songs, then re-read the changed playlists, so their
        new lines link to those songs (re-read during the scan itself, they could still be missing). Last,
        send the playlists' covers: re-reading a playlist makes Jellyfin draw its own again."""
        time.sleep(PLAYLIST_SETTLE_SECONDS)
        waited = 0.0
        try:
            while jf.state().running and waited < MAX_WAIT_SECONDS:
                time.sleep(POLL_SECONDS)
                waited += POLL_SECONDS
            time.sleep(PLAYLIST_SETTLE_SECONDS)
            if pls:
                done = jf.refresh_playlists(pls)
                log.info("re-read playlists after the scan: %s", ", ".join(done) or "(none matched)")
            if root:
                sync_covers(root, jf)
        except JellyfinError as e:
            log.warning("couldn't update playlists: %s", e)
        except Exception:
            log.exception("updating playlists failed")


_covers_lock = threading.Lock()


def sync_covers(root: str, jf: "Jellyfin | None" = None) -> list[str]:
    """Send Jellyfin the covers it doesn't show yet; returns the playlists that got one. Checks again after a
    pause, because a playlist still being re-read replaces its cover with a collage."""
    from .covers import wanted_covers
    with _covers_lock:
        jf = jf or Jellyfin()
        wanted = wanted_covers(root)
        if not wanted:
            return []
        done: list[str] = []
        for i in range(5):
            time.sleep(PLAYLIST_SETTLE_SECONDS)
            sent = jf.send_covers(wanted)
            done += [n for n in sent if n not in done]
            if not sent and i:
                break
        log.info("sent playlist covers to Jellyfin: %s", ", ".join(done) or "(all up to date)")
        return done


SCHEDULER = _MusicScanScheduler()


def playlist_names_in(plan) -> list[str]:
    """Names of the playlists a plan writes, or gives a cover (to be re-read in Jellyfin after the scan)."""
    out = []
    for o in getattr(plan, "ops", []):
        if o.kind == "write" and o.category == "playlist":
            out.append(os.path.splitext(os.path.basename(o.dst))[0])
    for o in getattr(plan, "ops", []):
        if o.kind == "write" and o.category == "cover":
            name = os.path.splitext(os.path.basename(o.dst))[0].removesuffix("-poster")
        elif o.category == "quarantine" and o.note == "previous cover":      # replaced or removed
            name = os.path.splitext(os.path.basename(o.src))[0]
            for suffix in ("-poster", "-folder", "-cover", "-default"):
                name = name.removesuffix(suffix)
        else:
            continue
        if name not in out:
            out.append(name)
    return out


def autoscan_music(music_root: str | None = None, playlists=None) -> str:
    """After Tarab changed the music folder: schedule one Jellyfin music scan (see _MusicScanScheduler).
    Returns a short note for the user (empty when auto-scan is off or not set up). Never raises."""
    cfg = botconfig.load()
    if not cfg.get("jellyfin_autoscan", True) or not configured():
        return ""
    SCHEDULER.request(music_root, playlists)
    return "Jellyfin will scan your music about a minute after your last change."
