"""Playlist covers: turn a picture the user picked (file or Discord attachment) into one Jellyfin can show,
and work out which cover each playlist should have there."""
from __future__ import annotations

import logging
import os
import re

from .util import APP_DIR_NAME, long_path, norm_path, norm_text

log = logging.getLogger("tarab.covers")

MAX_SIDE = 2000
KEEP_FORMATS = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}      # stored exactly as given


def prepare_cover(data: bytes) -> tuple[bytes, str]:
    """(image bytes, extension). JPG, PNG and WebP up to 2000 px are kept as they are; anything bigger, in
    another format or stored sideways (phone photos) is converted. ValueError when it isn't a picture."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImageIOHandler, QImageReader
    src = QByteArray(data)
    buf = QBuffer(src)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    fmt = bytes(reader.format()).decode("ascii", "replace").lower()
    turned = reader.transformation() != QImageIOHandler.TransformationNone
    img = reader.read()
    if img.isNull():
        raise ValueError("That file could not be read as an image.")
    big = max(img.width(), img.height()) > MAX_SIDE
    if fmt in KEEP_FORMATS and not big and not turned:
        return data, KEEP_FORMATS[fmt]
    if big:
        img = img.scaled(MAX_SIDE, MAX_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    kind, ext = ("PNG", ".png") if img.hasAlphaChannel() else ("JPG", ".jpg")
    out = QByteArray()
    obuf = QBuffer(out)
    obuf.open(QIODevice.WriteOnly)
    if not img.save(obuf, kind, 90 if kind == "JPG" else -1):
        raise ValueError("That image could not be converted.")
    return bytes(out), ext


# ------------------------------------------------------------------ which cover a playlist should have
ALBUM_SHARE = 0.85      # this much of a playlist's art is the same picture: it's an album
ALBUM_MIN_SONGS = 3
NAMED_SHARE = 1 / 3      # enough when the playlist is named after that album
MAX_ALBUMS = 3          # more different covers than this: a mix
_ART: dict[str, tuple[tuple, tuple | None]] = {}     # song -> (size and date, small version of its art)


def _thumb(path: str) -> tuple | None:
    """A tiny version of a song's embedded art, to compare pictures with (None: no art). Cached."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    from .playlists import file_sig
    from .tags import read_cover
    sig, k = file_sig(path), norm_path(path)
    if sig is None:
        return None
    if k in _ART and _ART[k][0] == sig:
        return _ART[k][1]
    small, data = None, read_cover(path)
    img = QImage.fromData(data) if data else QImage()
    if not img.isNull():
        img = img.scaled(64, 64, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).scaled(
            4, 4, Qt.IgnoreAspectRatio, Qt.SmoothTransformation).convertToFormat(QImage.Format_RGB32)
        small = tuple((img.pixel(x, y) >> s) & 255 for y in range(4) for x in range(4) for s in (16, 8, 0))
    _ART[k] = (sig, small)
    return small


def _named_after(path: str, playlist: str) -> bool:
    """Is the playlist called after this song's album ("Lana Del Rey - Born To Die", "Born To Die (Deluxe)")?"""
    from .tags import read_track
    album = norm_text(re.split(r"[(\[–]| - ", read_track(path).album or "")[0])
    return len(album) > 2 and f" {album} " in f" {norm_text(playlist)} "


def album_art(songs: list[str], name: str = "") -> tuple[bytes, str] | None:
    """The cover for a playlist that is really an album: the art (nearly) all its songs share, or that of the
    album it is named after. None for a mix."""
    from .tags import read_cover
    groups: list[list] = []        # [small picture, number of songs, first song]
    seen = 0
    for p in songs:
        t = _thumb(p)
        if t is None:
            continue
        seen += 1
        for g in groups:
            if sum(abs(a - b) for a, b in zip(t, g[0])) <= 6 * len(t):
                g[1] += 1
                break
        else:
            groups.append([t, 1, p])
        if len(groups) > MAX_ALBUMS and seen - max(g[1] for g in groups) > (1 - ALBUM_SHARE) * len(songs):
            return None            # too many different covers already: no need to read the rest
    if not groups:
        return None
    groups.sort(key=lambda g: -g[1])
    best = groups[0]
    if best[1] < ALBUM_SHARE * seen:
        best = next((g for g in groups if len(groups) <= MAX_ALBUMS and g[1] >= NAMED_SHARE * seen
                     and _named_after(g[2], name)), None)
    if not best or best[1] < ALBUM_MIN_SONGS:
        return None
    try:
        return prepare_cover(read_cover(best[2]) or b"")
    except ValueError:
        return None


def wanted_covers(root: str) -> dict[str, tuple[bytes, str, bool]]:
    """{playlist file name without extension: (image, extension, chosen)}: the cover the user gave each
    playlist (chosen=True), or the album's art when the playlist is an album. Others are left out."""
    from .m3u import read_playlist
    from .playlists import cover_files_for
    out = {}
    for folder, dirs, files in os.walk(long_path(root)):
        dirs[:] = [d for d in dirs if d != APP_DIR_NAME]
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in (".m3u", ".m3u8"):
                continue
            path = os.path.join(folder, f)
            try:
                own = cover_files_for(path)
                if own:
                    with open(long_path(own[0]), "rb") as fh:
                        out[stem] = (*prepare_cover(fh.read()), True)
                    continue
                art = album_art([e.path for e in read_playlist(path).entries], stem)
            except (OSError, ValueError) as e:
                log.warning("cover of %s: %s", stem, e)
                continue
            if art:
                out[stem] = (*art, False)
    return out
