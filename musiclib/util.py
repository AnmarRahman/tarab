"""Small helpers: Windows-safe names, text normalisation, long paths, hashing."""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata

AUDIO_EXTS = {".m4a", ".mp3", ".flac", ".ogg", ".opus", ".wav", ".aac", ".wma", ".alac"}
PLAYLIST_EXTS = {".m3u", ".m3u8"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp"}

# Folder (inside the library root) where the app keeps its own state, quarantine and journals.
APP_DIR_NAME = ".musiclib"

_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}
_INVALID_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str, max_len: int = 80, fallback: str = "Unknown") -> str:
    """Make one path component safe for Windows while keeping Unicode (Arabic etc.)."""
    name = unicodedata.normalize("NFC", name or "")
    name = _INVALID_CHARS.sub("_", name)
    name = re.sub(r"\s+", " ", name).strip().rstrip(". ")
    if not name:
        name = fallback
    if name.upper().split(".")[0] in _WIN_RESERVED:
        name = "_" + name
    if len(name) > max_len:
        name = name[:max_len].rstrip(". ")
    return name


def long_path(path: str) -> str:
    """Return a path usable by Win32 APIs even when longer than MAX_PATH."""
    if os.name != "nt":
        return path
    p = os.path.abspath(path)
    if len(p) < 240 or p.startswith("\\\\?\\"):
        return p
    if p.startswith("\\\\"):
        return "\\\\?\\UNC\\" + p[2:]
    return "\\\\?\\" + p


def norm_path(path: str) -> str:
    """Canonical key for comparing paths (case-insensitive on Windows, NFC)."""
    p = os.path.normcase(os.path.abspath(path))
    return unicodedata.normalize("NFC", p)


# ---------------------------------------------------------------- text normalisation
_ARABIC_DIACRITICS = re.compile(r"[ؐ-ًؚ-ٰٟۖ-ۭـ]")  # tashkeel + tatweel
_ARABIC_MAP = str.maketrans({
    "أ": "ا", "إ": "ا", "آ": "ا", "ٱ": "ا",
    "ى": "ي", "ئ": "ي", "ؤ": "و", "ة": "ه",
    "ک": "ك", "ی": "ي",
})
_FEAT = re.compile(r"[\(\[]\s*(feat\.?|ft\.?|featuring|with)\b[^\)\]]*[\)\]]", re.I)
_TRAILING_FEAT = re.compile(r"\s+(feat\.?|ft\.?|featuring)\s+.*$", re.I)
_VERSION_NOISE = re.compile(
    r"[\(\[\-–—]\s*(\d{4}\s*)?(remaster(ed)?|official\s+(audio|video)|lyrics?|audio|explicit|clean|"
    r"radio\s+edit|single\s+version|album\s+version|mono|stereo)(\s*\d{4})?\s*[\)\]]?",
    re.I,
)
_PUNCT = re.compile(r"[^\w\s]", re.UNICODE)


def norm_text(s: str | None) -> str:
    """Loose comparison key for titles/artists, Latin and Arabic alike."""
    if not s:
        return ""
    s = unicodedata.normalize("NFKC", s)
    s = _FEAT.sub(" ", s)
    s = _TRAILING_FEAT.sub(" ", s)
    s = _VERSION_NOISE.sub(" ", s)
    s = _ARABIC_DIACRITICS.sub("", s)
    s = s.translate(_ARABIC_MAP)
    s = s.casefold()
    # strip accents from Latin letters
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = s.replace("&", " and ").replace("_", " ")
    s = _PUNCT.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()


def primary_artist(s: str | None) -> str:
    """First artist of a list such as 'A, B & C' or 'A; B' or 'A feat. B'."""
    if not s:
        return ""
    s = _TRAILING_FEAT.sub("", s)
    parts = re.split(r"\s*(?:;|,|/|&|\bx\b|،|\band\b)\s*", s, maxsplit=1, flags=re.I)
    return parts[0].strip()


_LEADING_TRACKNO = re.compile(r"^\s*\d{1,3}\s*[\.\-_ ]\s*")


def title_from_filename(stem: str) -> tuple[str, str]:
    """Guess (artist, title) from a file name like '01 - Artist - Title'."""
    stem = _LEADING_TRACKNO.sub("", stem)
    if " - " in stem:
        a, t = stem.split(" - ", 1)
        return a.strip(), t.strip()
    return "", stem.strip()


def file_hash(path: str, chunk: int = 1 << 20) -> str:
    h = hashlib.sha1()
    with open(long_path(path), "rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def human_size(n: int | float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} GB"


def fmt_duration(sec: float | None) -> str:
    if not sec:
        return "?"
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"
