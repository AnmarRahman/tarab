"""Reading and writing .m3u / .m3u8 playlists."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from urllib.parse import unquote, urlparse

from .util import long_path


@dataclass
class PlaylistEntry:
    path: str                 # absolute path (resolved) or the raw location if it is a URL
    raw: str = ""             # the line as written in the file
    duration: float = 0.0
    title: str = ""           # from #EXTINF


@dataclass
class PlaylistFile:
    path: str
    name: str
    entries: list[PlaylistEntry] = field(default_factory=list)
    encoding: str = "utf-8"
    missing: list[str] = field(default_factory=list)


def _decode(data: bytes, ext: str) -> tuple[str, str]:
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace"), "utf-8-sig"
    try:
        return data.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        pass
    # Legacy .m3u files written by Windows tools: try Arabic, then Western code page.
    for enc in ("cp1256", "cp1252"):
        try:
            return data.decode(enc), enc
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1"), "latin-1"


def resolve_entry(raw: str, base_dir: str) -> str:
    loc = raw.strip()
    if loc.lower().startswith("file:"):
        u = urlparse(loc)
        p = unquote(u.path)
        if os.name == "nt" and len(p) > 2 and p[0] == "/" and p[2] == ":":
            p = p[1:]
        if u.netloc:
            p = "\\\\" + u.netloc + p.replace("/", "\\")
        loc = p
    elif "://" in loc:
        return loc  # stream URL, keep as is
    loc = loc.replace("/", os.sep) if os.name == "nt" else loc.replace("\\", "/")
    if not os.path.isabs(loc):
        loc = os.path.join(base_dir, loc)
    return os.path.normpath(loc)


def read_playlist(path: str) -> PlaylistFile:
    with open(long_path(path), "rb") as f:
        data = f.read()
    text, enc = _decode(data, os.path.splitext(path)[1].lower())
    base = os.path.dirname(path)
    pl = PlaylistFile(path=path, name=os.path.splitext(os.path.basename(path))[0], encoding=enc)
    pending_dur, pending_title = 0.0, ""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            if s.upper().startswith("#EXTINF:"):
                body = s[8:]
                dur, _, title = body.partition(",")
                try:
                    pending_dur = float(dur.split()[0]) if dur.strip() else 0.0
                except ValueError:
                    pending_dur = 0.0
                pending_title = title.strip()
            elif s.upper().startswith("#PLAYLIST:"):
                pass  # display name; Jellyfin uses the file name, so do we
            continue
        full = resolve_entry(s, base)
        pl.entries.append(PlaylistEntry(path=full, raw=s, duration=pending_dur, title=pending_title))
        if "://" not in full and not os.path.exists(long_path(full)):
            pl.missing.append(full)
        pending_dur, pending_title = 0.0, ""
    return pl


def relpath_for_playlist(target: str, playlist_path: str) -> str:
    base = os.path.dirname(os.path.abspath(playlist_path))
    try:
        rel = os.path.relpath(target, base)
    except ValueError:  # different drive
        return os.path.abspath(target)
    return rel


def render_playlist(playlist_path: str, items: list[tuple[str, float, str]],
                    absolute: bool = False, use_bom: bool = True) -> bytes:
    """items: (absolute_path, duration_seconds, display_title). Returns file bytes.

    Format chosen for Jellyfin (checked against the v12.4 source):
      * UTF-8 with BOM, CRLF line endings, no #EXT-X-* lines;
      * paths relative to the playlist's folder (e.g. ..\\Library\\Artist\\Album\\01 Song.m4a);
      * '#EXTM3U' + '#EXTINF' headers, EXCEPT when a path contains '%': in #EXTM3U mode Jellyfin
        URL-decodes paths, so such playlists are written as plain path lists instead.
    """
    locs = [os.path.abspath(p) if absolute else relpath_for_playlist(p, playlist_path) for p, _, _ in items]
    extended = not any("%" in l for l in locs)
    lines = ["#EXTM3U"] if extended else []
    for (path, dur, title), loc in zip(items, locs):
        if extended:
            title = (title or os.path.splitext(os.path.basename(path))[0]).replace("\r", " ").replace("\n", " ")
            lines.append(f"#EXTINF:{int(round(dur)) if dur else -1},{title}")
        lines.append(loc)
    text = "\r\n".join(lines) + "\r\n"
    data = text.encode("utf-8")
    return (b"\xef\xbb\xbf" + data) if use_bom else data
