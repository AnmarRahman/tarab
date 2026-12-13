"""Install yt-dlp, ffmpeg and Deno without winget or admin rights.

Each tool comes from its project's official GitHub release, is checked against the SHA-256 the
project publishes next to it, and is put in %LOCALAPPDATA%\\Tarab\\tools\\ (downloader.find_tool
looks there first). yt-dlp keeps itself current with `yt-dlp -U` (the /update command).
"""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
import urllib.request
import zipfile
from dataclasses import dataclass
from typing import Callable

UA = {"User-Agent": "Tarab-tools"}


@dataclass(frozen=True)
class ToolSource:
    name: str           # yt-dlp | ffmpeg | deno
    url: str
    sums_url: str
    asset: str          # file name as listed in the checksum file
    members: tuple      # exe names to take out of a zip (empty: the download is the exe)


SOURCES = {
    "yt-dlp": ToolSource("yt-dlp", "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe",
                         "https://github.com/yt-dlp/yt-dlp/releases/latest/download/SHA2-256SUMS",
                         "yt-dlp.exe", ()),
    "ffmpeg": ToolSource("ffmpeg", "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
                                   "ffmpeg-master-latest-win64-gpl.zip",
                         "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/checksums.sha256",
                         "ffmpeg-master-latest-win64-gpl.zip", ("ffmpeg.exe", "ffprobe.exe")),
    "deno": ToolSource("deno", "https://github.com/denoland/deno/releases/latest/download/"
                               "deno-x86_64-pc-windows-msvc.zip",
                       "https://github.com/denoland/deno/releases/latest/download/"
                       "deno-x86_64-pc-windows-msvc.zip.sha256sum",
                       "deno-x86_64-pc-windows-msvc.zip", ("deno.exe",)),
}


class ToolInstallError(Exception):
    pass


def tools_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Tarab", "tools")


def expected_hash(sums_text: str, asset: str) -> str:
    """Find the SHA-256 for `asset` in a checksum file (sha256sum lines, or a single hash)."""
    for line in sums_text.splitlines():
        if asset in line:
            m = re.search(r"\b[0-9a-fA-F]{64}\b", line)
            if m:
                return m.group(0).lower()
    found = re.findall(r"\b[0-9a-fA-F]{64}\b", sums_text)
    if len(found) == 1:
        return found[0].lower()
    raise ToolInstallError(f"No checksum for {asset} was published, so it wasn't installed.")


def _get(url: str, timeout: float = 60) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return r.read()


def _download(url: str, dst: str, say: Callable[[str], None], label: str) -> str:
    h = hashlib.sha256()
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r, open(dst, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            f.write(chunk); h.update(chunk); done += len(chunk)
            if total:
                say(f"Downloading {label}… {done * 100 // total}%")
    return h.hexdigest()


def install(name: str, progress: Callable[[str], None] | None = None) -> str:
    """Download one tool into tools_dir(). Returns the path of its exe."""
    say = progress or (lambda m: None)
    src = SOURCES[name]
    out_dir = tools_dir()
    os.makedirs(out_dir, exist_ok=True)
    try:
        want = expected_hash(_get(src.sums_url).decode("utf-8", "replace"), src.asset)
    except ToolInstallError:
        raise
    except Exception as e:
        raise ToolInstallError(f"Couldn't reach GitHub for {name} ({e}).") from e
    with tempfile.TemporaryDirectory(dir=out_dir) as tmp:
        dl_path = os.path.join(tmp, src.asset)
        try:
            got = _download(src.url, dl_path, say, name)
        except Exception as e:
            raise ToolInstallError(f"Downloading {name} failed ({e}).") from e
        if got != want:
            raise ToolInstallError(f"The {name} download didn't match its published checksum, so it was "
                                   "thrown away. Try again later.")
        if not src.members:
            final = os.path.join(out_dir, src.asset)
            os.replace(dl_path, final)
            return final
        say(f"Unpacking {name}…")
        wanted = {m.lower(): m for m in src.members}
        taken = {}
        with zipfile.ZipFile(dl_path) as z:
            for info in z.infolist():
                base = os.path.basename(info.filename)
                if base.lower() in wanted and not info.is_dir():
                    target = os.path.join(out_dir, wanted[base.lower()])
                    with z.open(info) as zi, open(target + ".part", "wb") as fo:
                        shutil.copyfileobj(zi, fo)
                    os.replace(target + ".part", target)
                    taken[base.lower()] = target
        missing = [m for m in src.members if m.lower() not in taken]
        if missing:
            raise ToolInstallError(f"The {name} download didn't contain {', '.join(missing)}.")
        return taken[src.members[0].lower()]


def install_missing(tools, progress: Callable[[str], None] | None = None) -> list[str]:
    """Install whatever `tools` (a downloader.Tools) lacks. Returns one line per tool."""
    todo = []
    if not tools.ytdlp:
        todo.append("yt-dlp")
    if not tools.ffmpeg:
        todo.append("ffmpeg")
    if not tools.js_path:
        todo.append("deno")
    out = []
    for name in todo:
        try:
            p = install(name, progress)
            out.append(f"✔ {name}: installed ({p})")
        except ToolInstallError as e:
            out.append(f"✖ {name}: {e}")
    return out
