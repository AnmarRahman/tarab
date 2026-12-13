"""Settings shared by the desktop app and the Discord bot, in %APPDATA%\\MusicLibraryTidy\\.

The bot token is stored encrypted with Windows DPAPI (only this Windows user on this PC can
decrypt it). The app never shows it again after it is saved.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os

APP = "MusicLibraryTidy"


def config_dir() -> str:
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, APP)
    os.makedirs(d, exist_ok=True)
    return d


def _cfg_path() -> str:
    return os.path.join(config_dir(), "bot.json")


DEFAULTS = {
    "library_root": "",      # the music folder the bot works on
    "channel_id": None,      # Discord channel set with /link
    "owner_id": None,        # the only Discord user the bot obeys
    "ytdlp_path": "",        # optional: full path of yt-dlp.exe
    "jellyfin_url": "http://localhost:8096",   # the Jellyfin server (localhost when Tarab runs on it)
    "jellyfin_autoscan": True,                 # ask Jellyfin to scan the music library after each change
    "bot_with_app": True,                      # start the Discord bot whenever the Tarab app opens
}


def load() -> dict:
    d = dict(DEFAULTS)
    try:
        with open(_cfg_path(), encoding="utf-8") as f:
            d.update(json.load(f))
    except (OSError, ValueError):
        pass
    return d


def save(cfg: dict) -> None:
    tmp = _cfg_path() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, _cfg_path())


def update(**kw) -> dict:
    cfg = load()
    cfg.update(kw)
    save(cfg)
    return cfg


# ---------------------------------------------------------------- token (DPAPI)
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", wt.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(b: bytes) -> _Blob:
    buf = ctypes.create_string_buffer(b, len(b))
    blob = _Blob(len(b), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char)))
    blob._keep = buf          # keep the buffer alive as long as the struct
    return blob


def _dpapi(data: bytes, protect: bool) -> bytes:
    crypt = ctypes.windll.crypt32
    src, out = _blob(data), _Blob()
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    ok = fn(ctypes.byref(src), None, None, None, None, 0x1, ctypes.byref(out))  # UI_FORBIDDEN
    if not ok:
        raise OSError("Windows could not " + ("encrypt" if protect else "decrypt") + " the token")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(out.pbData)


def _token_path() -> str:
    return os.path.join(config_dir(), "discord_token.bin")


def save_token(token: str) -> None:
    token = token.strip()
    if not token:
        raise ValueError("empty token")
    with open(_token_path(), "wb") as f:
        f.write(_dpapi(token.encode("utf-8"), True))


def load_token() -> str | None:
    try:
        with open(_token_path(), "rb") as f:
            return _dpapi(f.read(), False).decode("utf-8")
    except OSError:
        return None


def has_token() -> bool:
    return os.path.exists(_token_path())


def forget_token() -> None:
    try:
        os.remove(_token_path())
    except OSError:
        pass


# ---------------------------------------------------------------- other secrets (same DPAPI encryption)
def _secret_path(name: str) -> str:
    return os.path.join(config_dir(), f"{name}.bin")


def save_secret(name: str, value: str) -> None:
    value = value.strip()
    if not value:
        raise ValueError("empty value")
    with open(_secret_path(name), "wb") as f:
        f.write(_dpapi(value.encode("utf-8"), True))


def load_secret(name: str) -> str | None:
    try:
        with open(_secret_path(name), "rb") as f:
            return _dpapi(f.read(), False).decode("utf-8")
    except OSError:
        return None


def has_secret(name: str) -> bool:
    return os.path.exists(_secret_path(name))


def forget_secret(name: str) -> None:
    try:
        os.remove(_secret_path(name))
    except OSError:
        pass


def log_path() -> str:
    return os.path.join(config_dir(), "bot.log")
