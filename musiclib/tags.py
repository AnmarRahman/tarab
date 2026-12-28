"""Read-only access to audio metadata via mutagen. This module never writes tags."""
from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, asdict

import mutagen
from mutagen.mp4 import MP4
from mutagen.id3 import ID3

from .util import long_path

SPOTIFY_RE = re.compile(r"(?:open\.spotify\.com/track/|spotify:track:)([A-Za-z0-9]{22})")
# written into the comment tag of songs this app downloads from YouTube
SOUNDCLOUD_RE = re.compile(r"soundcloud\.com/\S* SoundCloud:(\d+)")      # written by downloader.clean_metadata
YOUTUBE_RE = re.compile(r"(?:youtube\.com/watch\?(?:[^\s]*&)?v=|youtu\.be/)([A-Za-z0-9_-]{11})")
ISRC_RE = re.compile(r"\b([A-Z]{2}[A-Z0-9]{3}\d{7})\b")


@dataclass
class Track:
    path: str
    size: int = 0
    mtime: float = 0.0
    ext: str = ""
    duration: float = 0.0
    bitrate: int = 0          # kbps
    sample_rate: int = 0
    codec: str = ""
    artist: str = ""
    albumartist: str = ""
    title: str = ""
    album: str = ""
    track_no: int = 0
    disc_no: int = 0
    year: str = ""
    isrc: str = ""
    spotify_id: str = ""
    youtube_id: str = ""
    has_cover: bool = False
    error: str = ""
    sha1: str = ""            # filled lazily
    playlists: list[str] = field(default_factory=list)  # filled by scanner

    def to_json(self) -> dict:
        d = asdict(self)
        d.pop("playlists", None)
        return d

    @classmethod
    def from_json(cls, d: dict) -> "Track":
        known = {k: v for k, v in d.items() if k in cls.__dataclass_fields__}
        return cls(**known)

    @property
    def display_artist(self) -> str:
        return self.artist or self.albumartist

    @property
    def name(self) -> str:
        return os.path.basename(self.path)


def _first(v) -> str:
    if v is None:
        return ""
    if isinstance(v, (list, tuple)):
        v = v[0] if v else ""
    if isinstance(v, bytes):
        try:
            return v.decode("utf-8")
        except UnicodeDecodeError:
            return v.decode("latin-1")
    return str(v)


def _int_prefix(s) -> int:
    m = re.match(r"\s*(\d+)", _first(s))
    return int(m.group(1)) if m else 0


def _all_text(values) -> str:
    out = []
    for v in values:
        try:
            if isinstance(v, (list, tuple)):
                out.extend(_first([x]) for x in v)
            else:
                out.append(_first(v))
        except Exception:
            pass
    return "\n".join(out)


def read_track(path: str) -> Track:
    st = os.stat(long_path(path))
    t = Track(path=path, size=st.st_size, mtime=st.st_mtime, ext=os.path.splitext(path)[1].lower())
    try:
        f = mutagen.File(long_path(path))
    except Exception as e:  # corrupt file etc.
        t.error = f"{type(e).__name__}: {e}"
        return t
    if f is None:
        t.error = "unrecognised format"
        return t
    info = getattr(f, "info", None)
    if info is not None:
        t.duration = float(getattr(info, "length", 0) or 0)
        t.bitrate = int((getattr(info, "bitrate", 0) or 0) / 1000)
        t.sample_rate = int(getattr(info, "sample_rate", 0) or 0)
        t.codec = getattr(info, "codec", "") or type(info).__name__.replace("Info", "")
    tags = f.tags
    if tags is None:
        return t
    try:
        if isinstance(f, MP4):
            g = tags.get
            t.artist = _first(g("\xa9ART"))
            t.albumartist = _first(g("aART"))
            t.title = _first(g("\xa9nam"))
            t.album = _first(g("\xa9alb"))
            t.year = _first(g("\xa9day"))[:4]
            trkn = g("trkn")
            if trkn:
                t.track_no = int(trkn[0][0] or 0)
            disk = g("disk")
            if disk:
                t.disc_no = int(disk[0][0] or 0)
            t.has_cover = bool(g("covr"))
            for k, v in tags.items():
                if "ISRC" in k.upper():
                    t.isrc = _first(v).strip().upper()
            blob = _all_text(v for k, v in tags.items() if k != "covr")
        elif isinstance(tags, ID3):
            def tx(key):
                fr = tags.get(key)
                return _first(fr.text) if fr is not None and hasattr(fr, "text") else ""
            t.artist = tx("TPE1")
            t.albumartist = tx("TPE2")
            t.title = tx("TIT2")
            t.album = tx("TALB")
            t.year = (tx("TDRC") or tx("TYER"))[:4]
            t.track_no = _int_prefix(tx("TRCK"))
            t.disc_no = _int_prefix(tx("TPOS"))
            t.isrc = tx("TSRC").strip().upper()
            t.has_cover = any(k.startswith("APIC") for k in tags.keys())
            parts = []
            for k, fr in tags.items():
                if k.startswith("APIC"):
                    continue
                if hasattr(fr, "url"):
                    parts.append(str(fr.url))
                if hasattr(fr, "text"):
                    parts.append(_all_text([fr.text]))
            blob = "\n".join(parts)
        else:  # Vorbis comments (FLAC/OGG/Opus) and others with dict-like tags
            def vc(*keys):
                for k in keys:
                    try:
                        v = tags.get(k)
                    except Exception:
                        v = None
                    if v:
                        return _first(v)
                return ""
            t.artist = vc("artist", "ARTIST")
            t.albumartist = vc("albumartist", "ALBUMARTIST")
            t.title = vc("title", "TITLE")
            t.album = vc("album", "ALBUM")
            t.year = vc("date", "DATE")[:4]
            t.track_no = _int_prefix(vc("tracknumber", "TRACKNUMBER"))
            t.isrc = vc("isrc", "ISRC").strip().upper()
            t.has_cover = bool(getattr(f, "pictures", None)) or bool(vc("metadata_block_picture"))
            try:
                blob = _all_text(v for _, v in tags.items())
            except Exception:
                blob = ""
        m = SPOTIFY_RE.search(blob or "")
        if m:
            t.spotify_id = m.group(1)
        m = YOUTUBE_RE.search(blob or "")
        if m:
            t.youtube_id = m.group(1)
        elif m := SOUNDCLOUD_RE.search(blob or ""):
            t.youtube_id = "sc:" + m.group(1)
        if not t.isrc:
            m = re.search(r"ISRC[:=\s]+([A-Z]{2}[A-Z0-9]{3}\d{7})", blob or "", re.I)
            if m:
                t.isrc = m.group(1).upper()
    except Exception as e:
        t.error = f"tag read: {type(e).__name__}: {e}"
    return t


def read_cover(path: str) -> bytes | None:
    """Return embedded cover-art bytes (JPEG/PNG) or None."""
    try:
        f = mutagen.File(long_path(path))
    except Exception:
        return None
    if f is None or f.tags is None:
        pics = getattr(f, "pictures", None) if f is not None else None
        return pics[0].data if pics else None
    tags = f.tags
    if isinstance(f, MP4):
        covr = tags.get("covr")
        return bytes(covr[0]) if covr else None
    if isinstance(tags, ID3):
        for k, fr in tags.items():
            if k.startswith("APIC"):
                return fr.data
        return None
    pics = getattr(f, "pictures", None)
    if pics:
        return pics[0].data
    return None
