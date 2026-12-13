"""Walk a library root, read tags (with a cache) and detect the playlist layout."""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Callable

from .m3u import PlaylistFile, read_playlist
from .tags import Track, read_track
from .util import APP_DIR_NAME, AUDIO_EXTS, PLAYLIST_EXTS, file_hash, long_path, norm_path

ProgressFn = Callable[[int, int, str], None]


@dataclass
class FolderPlaylist:
    """A folder whose audio files form a playlist (the Spotify Downloader layout)."""
    name: str
    folder: str
    tracks: list[str] = field(default_factory=list)   # absolute paths, sorted by name
    m3u: str | None = None                             # matching .m3u/.m3u8 file, if any


@dataclass
class Library:
    root: str
    tracks: dict[str, Track] = field(default_factory=dict)          # norm_path -> Track
    folder_playlists: list[FolderPlaylist] = field(default_factory=list)
    playlist_files: list[PlaylistFile] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def app_dir(self) -> str:
        return os.path.join(self.root, APP_DIR_NAME)

    def track(self, path: str) -> Track | None:
        return self.tracks.get(norm_path(path))

    def summary(self) -> dict:
        exts = defaultdict(int)
        for t in self.tracks.values():
            exts[t.ext] += 1
        return {
            "audio_files": len(self.tracks),
            "by_ext": dict(sorted(exts.items())),
            "folder_playlists": len(self.folder_playlists),
            "playlist_files": len(self.playlist_files),
            "total_bytes": sum(t.size for t in self.tracks.values()),
            "errors": len(self.errors),
        }


def _cache_path(root: str) -> str:
    return os.path.join(root, APP_DIR_NAME, "scan_cache.json")


def _load_cache(root: str) -> dict:
    try:
        with open(_cache_path(root), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_cache(root: str, cache: dict) -> None:
    from .ops import ensure_app_dir
    ensure_app_dir(root)
    tmp = _cache_path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False)
    os.replace(tmp, _cache_path(root))


def walk_library(root: str):
    """Yield (dirpath, filenames) skipping the app folder and hidden/system folders."""
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != APP_DIR_NAME and not d.startswith(".")]
        dirnames.sort(key=str.casefold)
        yield dirpath, sorted(filenames, key=str.casefold)


def scan(root: str, progress: ProgressFn | None = None, hash_same_size: bool = True) -> Library:
    root = os.path.abspath(root)
    lib = Library(root=root)
    audio_paths: list[str] = []
    playlist_paths: list[str] = []
    for dirpath, files in walk_library(root):
        for fn in files:
            ext = os.path.splitext(fn)[1].lower()
            if ext in AUDIO_EXTS:
                audio_paths.append(os.path.join(dirpath, fn))
            elif ext in PLAYLIST_EXTS:
                playlist_paths.append(os.path.join(dirpath, fn))

    cache = _load_cache(root)
    new_cache: dict = {}
    total = len(audio_paths)
    for i, p in enumerate(audio_paths):
        if progress and (i % 10 == 0 or i == total - 1):
            progress(i + 1, total, f"Reading tags: {os.path.basename(p)}")
        rel = os.path.relpath(p, root)
        try:
            st = os.stat(long_path(p))
        except OSError as e:
            lib.errors.append(f"{p}: {e}")
            continue
        c = cache.get(rel)
        if c and c.get("size") == st.st_size and abs(c.get("mtime", 0) - st.st_mtime) < 1:
            t = Track.from_json(c)
            t.path = p
        else:
            t = read_track(p)
        if t.error:
            lib.errors.append(f"{p}: {t.error}")
        lib.tracks[norm_path(p)] = t
        d = t.to_json()
        d["path"] = rel
        new_cache[rel] = d

    if hash_same_size:
        by_size = defaultdict(list)
        for t in lib.tracks.values():
            by_size[t.size].append(t)
        todo = [t for ts in by_size.values() if len(ts) > 1 for t in ts if not t.sha1]
        for i, t in enumerate(todo):
            if progress:
                progress(i + 1, len(todo), f"Hashing same-size files: {t.name}")
            try:
                t.sha1 = file_hash(t.path)
                new_cache[os.path.relpath(t.path, root)]["sha1"] = t.sha1
            except OSError as e:
                lib.errors.append(f"{t.path}: {e}")
    try:
        _save_cache(root, new_cache)
    except OSError as e:
        lib.errors.append(f"could not save scan cache: {e}")

    # playlist files
    for p in playlist_paths:
        try:
            lib.playlist_files.append(read_playlist(p))
        except OSError as e:
            lib.errors.append(f"{p}: {e}")

    # folder playlists: any folder that directly contains audio files, except the managed Library tree
    by_dir = defaultdict(list)
    for t in lib.tracks.values():
        by_dir[os.path.dirname(t.path)].append(t.path)
    library_dir = norm_path(os.path.join(root, "Library"))
    pl_by_name = defaultdict(list)
    for pf in lib.playlist_files:
        pl_by_name[pf.name.casefold()].append(pf)
    for d, paths in sorted(by_dir.items(), key=lambda kv: kv[0].casefold()):
        nd = norm_path(d)
        if nd == library_dir or nd.startswith(library_dir + os.sep):
            continue
        if nd == norm_path(root):
            name = os.path.basename(root) or "Root"
        else:
            name = os.path.basename(d)
        fp = FolderPlaylist(name=name, folder=d, tracks=sorted(paths, key=lambda s: os.path.basename(s).casefold()))
        # pair with an existing m3u: same name, or most entries live in this folder
        cands = pl_by_name.get(name.casefold(), [])
        if not cands:
            for pf in lib.playlist_files:
                inside = [e for e in pf.entries if norm_path(os.path.dirname(e.path)) == nd]
                if pf.entries and len(inside) >= 0.8 * len(pf.entries):
                    cands.append(pf)
        if cands:
            fp.m3u = cands[0].path
        lib.folder_playlists.append(fp)

    # remember which playlists every track belongs to
    for fp in lib.folder_playlists:
        for p in fp.tracks:
            t = lib.track(p)
            if t and fp.name not in t.playlists:
                t.playlists.append(fp.name)
    for pf in lib.playlist_files:
        for e in pf.entries:
            t = lib.track(e.path)
            if t and pf.name not in t.playlists:
                t.playlists.append(pf.name)
    return lib
