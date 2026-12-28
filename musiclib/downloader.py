"""Download songs from YouTube / YouTube Music links with yt-dlp (an external, free program).

Only youtube.com, music.youtube.com and youtu.be links are accepted. Downloads go into a staging
folder inside .musiclib\\ (hidden from Jellyfin); nothing reaches the library until the user
confirms, and then it goes through the normal import (duplicate check, Library\\Artist\\Album).

Tools, found in Tarab's own tools folder (see toolsetup.py, "Install missing tools"), on PATH, or in
the usual winget / Chocolatey / Scoop places:
  yt-dlp
  ffmpeg   converts the audio to .m4a and embeds the cover
  deno     yt-dlp needs a JavaScript runtime for YouTube; Node.js is used instead if that is installed
"""
from __future__ import annotations

import glob
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Callable
from urllib.parse import parse_qs, urlparse

from .util import primary_artist

YT_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be",
            "www.youtu.be"}
SC_HOSTS = {"soundcloud.com", "www.soundcloud.com", "m.soundcloud.com"}
SC_SHORT = "on.soundcloud.com"          # the app's Share links: they lead to the real one
_SC_PAGES = {"discover", "search", "you", "stream", "charts", "upload", "settings", "pages", "library", "messages"}
MARKS = {"YouTube Music": "🎵", "SoundCloud": "☁️"}      # anything else: ▶️
URL_RE = re.compile(r"https?://[^\s<>]+", re.I)
MAX_PLAYLIST_ITEMS = 500

_NO_WINDOW = 0x08000000 if os.name == "nt" else 0   # CREATE_NO_WINDOW: no console pop-ups


class DownloadError(Exception):
    pass


# ---------------------------------------------------------------- links
@dataclass
class Link:
    url: str              # cleaned URL handed to yt-dlp
    kind: str             # "video" or "playlist"
    video_id: str = ""
    rest: str = ""        # text typed after the link (e.g. a playlist name)
    name: str = ""        # the song's name as far as the link itself tells (SoundCloud)


def _soundcloud_link(u, rest: str) -> Link | None:
    if (u.hostname or "").lower() == SC_SHORT:
        return Link(f"https://{SC_SHORT}/{u.path.strip('/')}", "video", "", rest) if u.path.strip("/") else None
    p = [x for x in u.path.split("/") if x]
    if len(p) < 2 or p[0].lower() in _SC_PAGES:
        return None
    if p[1] == "sets":
        return Link("https://soundcloud.com/" + "/".join(p[:4]), "playlist", "", rest) if len(p) > 2 else None
    if p[1] in ("tracks", "albums", "likes", "reposts", "popular-tracks", "followers", "following", "comments"):
        return None
    secret = [x for x in p[2:3] if x.startswith("s-")]          # a private track shared by link
    return Link("https://soundcloud.com/" + "/".join(p[:2] + secret), "video", "", rest,
                " ".join(re.split(r"[-_]+", p[1])))


def _follow_short(link: Link) -> None:
    """on.soundcloud.com/abc -> the track or playlist it leads to."""
    from .net import urlopen
    try:
        with urlopen(link.url, timeout=20) as r:
            real = parse_link(r.geturl())
    except OSError:
        real = None
    if not real or "://soundcloud.com/" not in real.url:
        raise DownloadError("That SoundCloud link doesn't lead to a track or playlist.")
    link.url, link.kind, link.name = real.url, real.kind, real.name


def track_id(d: dict) -> str:
    """YouTube's video id, or sc:<number> for SoundCloud."""
    where = str(d.get("extractor_key") or d.get("ie_key") or d.get("extractor") or "").lower()
    return ("sc:" if where.startswith("soundcloud") else "") + str(d.get("id") or "")


def parse_link(text: str) -> Link | None:
    """First YouTube, YouTube Music or SoundCloud link in the text, or None."""
    m = URL_RE.search(text or "")
    while m:
        raw = m.group(0).rstrip(".,;)>]")
        u = urlparse(raw)
        host = (u.hostname or "").lower()
        if host in SC_HOSTS or host == SC_SHORT:
            return _soundcloud_link(u, text[m.end():].strip())
        if host in YT_HOSTS:
            rest = text[m.end():].strip()
            q = parse_qs(u.query)
            vid = ""
            if host.endswith("youtu.be"):
                vid = u.path.strip("/").split("/")[0]
            elif u.path == "/watch":
                vid = (q.get("v") or [""])[0]
            elif u.path.startswith(("/shorts/", "/live/")):
                vid = u.path.split("/")[2] if len(u.path.split("/")) > 2 else ""
            if vid and re.fullmatch(r"[A-Za-z0-9_-]{11}", vid):
                base = "https://music.youtube.com" if host == "music.youtube.com" else "https://www.youtube.com"
                return Link(f"{base}/watch?v={vid}", "video", vid, rest)
            lid = (q.get("list") or [""])[0]
            if u.path in ("/playlist",) and lid:
                base = "https://music.youtube.com" if host == "music.youtube.com" else "https://www.youtube.com"
                return Link(f"{base}/playlist?list={lid}", "playlist", "", rest)
            if u.path.startswith("/browse/"):          # YouTube Music album / single page
                return Link(raw, "playlist", "", rest)
            return None
        m = URL_RE.search(text, m.end())
    return None


# ---------------------------------------------------------------- tools
def _candidates(name: str) -> list[str]:
    exe = name + (".exe" if os.name == "nt" else "")
    from .toolsetup import tools_dir
    out = [os.path.join(tools_dir(), exe)]   # installed by Tarab itself (Install missing tools)
    w = shutil.which(name)
    if w:
        out.append(w)
    la = os.environ.get("LOCALAPPDATA", "")
    if la:
        out.append(os.path.join(la, "Microsoft", "WinGet", "Links", exe))
        out += glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*", exe))
        out += glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*", "*", "bin", exe))
        out += glob.glob(os.path.join(la, "Microsoft", "WinGet", "Packages", "*", "*", exe))
    out.append(os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "chocolatey", "bin", exe))
    out.append(os.path.join(os.path.expanduser("~"), "scoop", "shims", exe))
    if name == "node":
        out.append(os.path.join(os.environ.get("ProgramFiles", r"C:\Program Files"), "nodejs", exe))
    if name == "deno":
        out.append(os.path.join(os.path.expanduser("~"), ".deno", "bin", exe))
    return out


def find_tool(name: str, configured: str | None = None) -> str | None:
    if configured and os.path.isfile(configured):
        return configured
    for c in _candidates(name):
        if c and os.path.isfile(c):
            return c
    return None


@dataclass
class Tools:
    ytdlp: str | None
    ffmpeg: str | None
    js_name: str | None      # "deno" or "node"
    js_path: str | None

    @property
    def ok(self) -> bool:
        return bool(self.ytdlp and self.ffmpeg and self.js_path)

    def missing(self) -> list[str]:
        out = []
        if not self.ytdlp:
            out.append("yt-dlp")
        if not self.ffmpeg:
            out.append("ffmpeg")
        if not self.js_path:
            out.append("Deno")
        return out


def find_tools(ytdlp_path: str | None = None) -> Tools:
    deno = find_tool("deno")
    node = None if deno else find_tool("node")
    return Tools(find_tool("yt-dlp", ytdlp_path), find_tool("ffmpeg"),
                 "deno" if deno else ("node" if node else None), deno or node)


def _run(args: list[str], timeout: float | None = None, on_line: Callable[[str], None] | None = None
         ) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("_PYI", "_MEIPASS"))}
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYINSTALLER_RESET_ENVIRONMENT="1")
    if on_line is None:
        p = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=_NO_WINDOW, env=env,
                           stdin=subprocess.DEVNULL)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=_NO_WINDOW,
                         env=env, stdin=subprocess.DEVNULL)
    err_chunks: list[bytes] = []
    import threading
    t = threading.Thread(target=lambda: err_chunks.append(p.stderr.read()), daemon=True)
    t.start()
    out_lines = []
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip("\r\n")
        out_lines.append(line)
        try:
            on_line(line)
        except Exception:
            pass
    p.wait(timeout=timeout)
    t.join(5)
    return p.returncode, "\n".join(out_lines), b"".join(err_chunks).decode("utf-8", "replace")


def tool_version(path: str) -> str:
    try:
        code, out, err = _run([path, "--version"], timeout=30)
        return (out or err).strip().splitlines()[0] if (out or err).strip() else "?"
    except Exception as e:
        return f"error: {e}"


def _base_args(tools: Tools) -> list[str]:
    a = [tools.ytdlp, "--ignore-config", "--no-warnings", "--encoding", "utf-8"]
    if tools.js_name and tools.js_path:
        a += ["--js-runtimes", f"{tools.js_name}:{tools.js_path}"]
    if tools.ffmpeg:
        a += ["--ffmpeg-location", os.path.dirname(tools.ffmpeg)]
    return a


AGE, BOT, LOCKED = "age", "bot", "locked"      # why one version of a song was refused: another may work


class Problem(str):
    """What went wrong, in plain words. kind: AGE, BOT, LOCKED or "" (anything else)."""
    kind = ""
    video_id = ""

    @classmethod
    def make(cls, text: str, kind: str = "", video_id: str = "") -> "Problem":
        p = cls(text)
        p.kind, p.video_id = kind, video_id
        return p


def problems_of(e: Exception) -> list[Problem]:
    """The songs that were refused (age limit, bot check, copy protection), from a DownloadError."""
    found = getattr(e, "problems", None) or [a for a in e.args if isinstance(a, Problem)]
    return [p for p in found if p.kind]


def other_versions(results: list[SearchResult], problem: Problem) -> list[SearchResult]:
    """The search results without the refused one. After a bot check it stays, last: that is often random."""
    rest = [r for r in results if r.id != problem.video_id]
    return rest + [r for r in results if r.id == problem.video_id] if problem.kind == BOT and rest else rest


def _explain(err: str) -> Problem:
    low = err.lower()
    vid = re.search(r"\[youtube[^\]]*\] ([\w-]{11}):", err)
    if not vid:
        vid = re.search(r"\[(?:soundcloud[^\]]*)\] (\d+):", err)
        if vid:
            locked = "drm" in low or "requested format is not available" in low
            return Problem.make(_explain_text(err, LOCKED if locked else ""), LOCKED if locked else "",
                                "sc:" + vid.group(1))
    kind = ""
    if "confirm your age" in low or "age-restricted" in low or "inappropriate for some users" in low:
        kind = AGE
    elif "not a bot" in low or "sign in to confirm" in low:
        kind = BOT
    return Problem.make(_explain_text(err, kind), kind, vid.group(1) if vid else "")


def _explain_text(err: str, kind: str) -> str:
    e = err.strip()
    low = e.lower()
    if kind == AGE:
        return ("That version is age-restricted: YouTube only gives it to signed-in adults, so trying again "
                "won't help. Another version of the song often works.")
    if kind == BOT:
        return ("YouTube's bot check blocked that one. It's often random: another version may work right away, "
                "or try the same one again in a few minutes.")
    if kind == LOCKED:
        if "drm" in low:
            return ("That SoundCloud track is copy-protected, so it can't be downloaded. Another version of the "
                    "song often works.")
        return ("SoundCloud only gives a short preview of that track (the full one needs a subscription). Another "
                "version of the song often works.")
    if "private video" in low:
        return "That video is private."
    if "video unavailable" in low or "is not available" in low:
        return "That video is unavailable (removed, or blocked in your country)."
    if "unsupported url" in low:
        return "That link isn't a song or playlist."
    lines = [l for l in e.splitlines() if l.startswith("ERROR")] or e.splitlines()[-3:]
    return ("yt-dlp: " + " ".join(lines)[:400] +
            "\nIf this keeps happening, update yt-dlp (/update in Discord, or Update yt-dlp in the app).")


# ---------------------------------------------------------------- probe
@dataclass
class Entry:
    id: str
    title: str
    artist: str = ""
    duration: float = 0.0
    url: str = ""


@dataclass
class Probe:
    title: str
    kind: str                      # "video" or "playlist"
    entries: list[Entry] = field(default_factory=list)
    truncated: bool = False


def _entry_artist(d: dict) -> str:
    a = d.get("artist") or ", ".join(d.get("artists") or []) or ""
    if not a:
        a = d.get("channel") or d.get("uploader") or ""
        a = re.sub(r"\s*-\s*Topic$", "", a)
    return a


def probe(link: Link, tools: Tools, timeout: float = 120) -> Probe:
    """What the link contains (titles, ids), without downloading."""
    if not tools.ytdlp:
        raise DownloadError("yt-dlp is not installed.")
    if SC_SHORT in link.url:
        _follow_short(link)
    args = _base_args(tools) + ["-J", "--flat-playlist", "--playlist-items", f"1:{MAX_PLAYLIST_ITEMS + 1}"]
    if link.kind == "video":
        args.append("--no-playlist")
    code, out, err = _run(args + ["--", link.url], timeout=timeout)
    if code != 0 or not out.strip():
        raise DownloadError(_explain(err))
    d = json.loads(out)
    if d.get("_type") in ("playlist", "multi_video"):
        ents = []
        for e in d.get("entries") or []:
            if not e or not e.get("id"):
                continue
            title = e.get("title")
            if not title and track_id(e).startswith("sc:"):     # SoundCloud leaves most names out: use the link's
                page = parse_link(e.get("url") or "")
                title = page.name if page and page.name else "a SoundCloud track"
            ents.append(Entry(track_id(e), title or e["id"], _entry_artist(e),
                              float(e.get("duration") or 0), e.get("url") or f"https://www.youtube.com/watch?v={e['id']}"))
        trunc = len(ents) > MAX_PLAYLIST_ITEMS
        return Probe(d.get("title") or "playlist", "playlist", ents[:MAX_PLAYLIST_ITEMS], trunc)
    e = Entry(track_id(d), d.get("track") or d.get("title") or d["id"], _entry_artist(d), float(d.get("duration") or 0),
              d.get("webpage_url") or link.url)
    return Probe(e.title, "video", [e])


# ---------------------------------------------------------------- search
@dataclass
class SearchResult:
    id: str
    title: str
    artist: str
    duration: float
    url: str
    album: str = ""
    source: str = "YouTube"       # "YouTube Music" (proper track, clean tags), "YouTube" (a video) or "SoundCloud"

    @property
    def mark(self) -> str:
        return MARKS.get(self.source, "▶️")

    def label(self) -> str:
        bits = [self.title]
        if self.artist:
            bits.append(self.artist)
        if self.album and self.album != self.title:
            bits.append(self.album)
        return " — ".join(bits) + (f"  ({fmt_secs(self.duration)})" if self.duration else "")


SC_RESULTS = 4


def fmt_secs(sec: float) -> str:
    s = int(sec or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def search(query: str, tools: Tools, limit: int = 5, timeout: float = 90) -> list[SearchResult]:
    """Find songs by name: the best YouTube Music match (with artist, album and length), then more
    YouTube results, then SoundCloud. Only the first match is looked up in detail: asking YouTube for
    many full details at once triggers its 'sign in to confirm you're not a bot' check."""
    query = " ".join((query or "").split())
    if not query:
        raise DownloadError("Type the name of a song (and the artist, for a better match).")
    if not tools.ytdlp:
        raise DownloadError("yt-dlp is not installed.")
    import threading
    import urllib.parse
    out_music: list[SearchResult] = []
    out_video: list[SearchResult] = []
    out_cloud: list[SearchResult] = []
    errors: list[str] = []

    def music():
        url = "https://music.youtube.com/search?q=" + urllib.parse.quote_plus(query) + "#songs"
        code, out, err = _run(_base_args(tools) + ["-J", "--flat-playlist", "--playlist-items", "1:5", "--", url],
                              timeout=timeout)
        if code != 0 or not out.strip():
            errors.append(_explain(err)); return
        # songs only: now and then YouTube Music lists a song's radio (id RDAMVM…) first
        ents = [e for e in (json.loads(out).get("entries") or [])
                if e and re.fullmatch(r"[\w-]{11}", e.get("id") or "")]
        if not ents:
            return
        top = ents[0]
        try:   # one detailed lookup: artist, album, length
            pr = probe(Link(f"https://music.youtube.com/watch?v={top['id']}", "video", top["id"]), tools, timeout)
            e = pr.entries[0]
            out_music.append(SearchResult(top["id"], e.title, e.artist, e.duration,
                                          f"https://music.youtube.com/watch?v={top['id']}", "", "YouTube Music"))
        except DownloadError:
            out_music.append(SearchResult(top["id"], top.get("title") or top["id"], "", 0,
                                          f"https://music.youtube.com/watch?v={top['id']}", "", "YouTube Music"))

    def videos():
        code, out, err = _run(_base_args(tools) + ["-J", "--flat-playlist", "--", f"ytsearch{limit}:{query}"],
                              timeout=timeout)
        if code != 0 or not out.strip():
            errors.append(_explain(err)); return
        for e in json.loads(out).get("entries") or []:
            if e and e.get("id"):
                out_video.append(SearchResult(e["id"], e.get("title") or e["id"],
                                              e.get("channel") or e.get("uploader") or "", float(e.get("duration") or 0),
                                              f"https://www.youtube.com/watch?v={e['id']}"))

    def cloud():        # an extra: without it, the search still works
        try:
            _code, out, _err = _run(_base_args(tools) + ["-J", "--flat-playlist", "--",
                                                         f"scsearch{SC_RESULTS}:{query}"], timeout=min(timeout, 30))
            ents = json.loads(out).get("entries") or []
        except (ValueError, OSError, subprocess.SubprocessError):
            return
        for e in ents:
            if e and e.get("id") and e.get("webpage_url"):
                out_cloud.append(SearchResult("sc:" + str(e["id"]), e.get("title") or str(e["id"]),
                                              e.get("uploader") or "", float(e.get("duration") or 0),
                                              e["webpage_url"], source="SoundCloud"))

    ts = [threading.Thread(target=f, daemon=True) for f in (music, videos, cloud)]
    for t in ts:
        t.start()
    for t in ts:
        t.join(timeout + 30)
    results, seen = [], set()
    for r in out_music + out_video:
        if r.id not in seen:
            seen.add(r.id); results.append(r)
    results = results[:limit] + out_cloud
    if not results:
        raise DownloadError(errors[0] if errors else f"Nothing found for “{query}”.")
    return results


# ---------------------------------------------------------------- download
_CLUTTER = re.compile(
    r"\s*[\(\[](?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?\s*video|visuali[sz]er)|"
    r"lyrics?(?:\s*video)?|audio|hd|hq|4k|music\s*video|video\s*clip|official|"
    r"فيديو\s*كليب|كليب|official\s*clip)[\)\]]", re.I)


def clean_metadata(info: dict) -> dict:
    """Artist / title / album for a downloaded song, from yt-dlp's info.

    YouTube Music songs carry real metadata (track, artists, album). Ordinary videos only have a
    title like 'Artist - Song (Official Video)' and a channel name, so those are parsed."""
    cloud = track_id(info).startswith("sc:")
    title = "" if cloud else info.get("track") or ""        # SoundCloud: the same as the upload's title
    artists = [] if cloud else list(info.get("artists") or ([info["artist"]] if info.get("artist") else []))
    album = info.get("album") or ""
    if not title:
        t = _CLUTTER.sub("", info.get("title") or info.get("id") or "").strip()
        if " - " in t and not artists:
            a, t = t.split(" - ", 1)
            artists = [a.strip()]
        elif " – " in t and not artists:
            a, t = t.split(" – ", 1)
            artists = [a.strip()]
        title = t.strip()
    if not artists and cloud:
        artists = list(info.get("artists") or [])
    if not artists:
        ch = info.get("channel") or info.get("uploader") or ""
        ch = re.sub(r"\s*-\s*Topic$", "", ch)
        ch = re.sub(r"VEVO$", "", ch).strip()
        if ch:
            artists = [ch]
    artist = ", ".join(a for a in artists if a)
    year = str(info.get("release_year") or (info.get("release_date") or info.get("upload_date") or "")[:4] or "")
    return {
        "title": title or info.get("id", "Unknown"),
        "artist": artist,
        "albumartist": primary_artist(artist) or artist,
        "album": album or title,           # a single: album named after the song
        "year": year,
        "track_no": int(info.get("track_number") or 0) if album else 0,
        "url": f"{info.get('webpage_url') or 'https://soundcloud.com'} SoundCloud:{info.get('id')}" if cloud
               else f"https://www.youtube.com/watch?v={info.get('id')}",
    }


def tag_file(path: str, meta: dict) -> None:
    """Write tags into a file this app just downloaded (never used on existing library files)."""
    from mutagen.mp4 import MP4
    if not path.lower().endswith(".m4a"):
        return
    f = MP4(path)
    if f.tags is None:
        f.add_tags()
    t = f.tags
    t["\xa9nam"] = [meta["title"]]
    if meta["artist"]:
        t["\xa9ART"] = [meta["artist"]]
    if meta["albumartist"]:
        t["aART"] = [meta["albumartist"]]
    t["\xa9alb"] = [meta["album"]]
    if meta["year"]:
        t["\xa9day"] = [meta["year"]]
    if meta["track_no"]:
        t["trkn"] = [(meta["track_no"], 0)]
    elif "trkn" in t:
        del t["trkn"]
    t["\xa9cmt"] = [meta["url"]]          # lets the app recognise this video later
    for k in ("desc", "ldes", "\xa9too", "purl"):   # long YouTube descriptions etc.
        if k in t:
            del t[k]
    f.save()


def rename_file(path: str, title: str, artist: str, album: str) -> None:
    """New title, artist and album for a file this app just downloaded (its cover and the rest stay)."""
    from mutagen.mp4 import MP4
    f = MP4(path)
    if f.tags is None:
        f.add_tags()
    for key, value in (("\xa9nam", title), ("\xa9ART", artist), ("aART", primary_artist(artist) or artist),
                       ("\xa9alb", album)):
        if value:
            f.tags[key] = [value]
        else:
            f.tags.pop(key, None)
    f.save()


@dataclass
class Downloaded:
    path: str
    video_id: str
    meta: dict


ProgressFn = Callable[[str], None]


def download(urls: list[str], out_dir: str, tools: Tools, progress: ProgressFn | None = None,
             timeout: float = 3600) -> tuple[list[Downloaded], list[str]]:
    """Download each URL's audio as .m4a with cover art into out_dir. Returns (files, errors)."""
    if not tools.ok:
        raise DownloadError("Missing programs: " + "; ".join(tools.missing()))
    os.makedirs(out_dir, exist_ok=True)
    args = _base_args(tools) + [
        "--no-playlist", "--ignore-errors", "--no-overwrites", "--no-mtime", "--newline", "--progress",
        # never SoundCloud's 30-second previews
        "-f", "bestaudio[ext=m4a][format_id!*=preview]/bestaudio[format_id!*=preview]/best[format_id!*=preview]",
        "-x", "--audio-format", "m4a", "--audio-quality", "0",
        "--embed-thumbnail", "--convert-thumbnails", "jpg",
        # square cover: centre crop of the (usually 16:9) video thumbnail
        "--ppa", "ThumbnailsConvertor+FFmpeg_o:-c:v mjpeg -vf crop=\"'if(gt(ih,iw),iw,ih)':'if(gt(iw,ih),ih,iw)'\"",
        "--write-info-json", "--no-write-playlist-metafiles", "--no-clean-info-json",
        "-o", os.path.join(out_dir, "%(id)s.%(ext)s"),
        "--progress-template", "download:[progress] %(info.id)s %(progress._percent_str)s",
        "--print", "after_move:[done] %(id)s %(filepath)s",
    ]
    total = len(urls)
    state = {"n": 0}

    def on_line(line: str):
        if not progress:
            return
        if line.startswith("[done]"):
            state["n"] += 1
            progress(f"Downloaded {state['n']} of {total}")
        elif line.startswith("[progress]"):
            parts = line.split()
            if len(parts) >= 3:
                progress(f"Downloading {state['n'] + 1} of {total}: {parts[2].strip()}")

    code, out, err = _run(args + ["--"] + urls, timeout=timeout, on_line=on_line)
    files: list[Downloaded] = []
    for line in out.splitlines():
        if not line.startswith("[done] "):
            continue
        _, vid, path = line.split(" ", 2)
        path = path.strip()
        if not os.path.isfile(path):
            continue
        info_path = os.path.join(out_dir, f"{vid}.info.json")
        try:
            with open(info_path, encoding="utf-8") as f:
                info = json.load(f)
        except (OSError, ValueError):
            info = {"id": vid, "title": os.path.splitext(os.path.basename(path))[0]}
        meta = clean_metadata(info)
        try:
            tag_file(path, meta)
        except Exception as e:  # keep the file; tags are a nicety
            if progress:
                progress(f"Couldn't tag {os.path.basename(path)}: {e}")
        try:
            os.remove(info_path)
        except OSError:
            pass
        files.append(Downloaded(path, track_id(info), meta))
    errors = []
    if len(files) < total:
        msgs = [l for l in err.splitlines() if l.startswith("ERROR")]
        if msgs:
            errors = [_explain(m) for m in msgs[:10]]
        elif code != 0:
            errors = [_explain(err)]
    return files, errors


def self_update(tools: Tools) -> str:
    """yt-dlp -U (YouTube changes often; a fresh yt-dlp usually fixes download errors)."""
    if not tools.ytdlp:
        return "yt-dlp is not installed."
    code, out, err = _run([tools.ytdlp, "-U"], timeout=300)
    text = (out + "\n" + err).strip()
    if "winget" in text.lower() or "package manager" in text.lower() or code != 0:
        # installed by a package manager: let it update
        wg = shutil.which("winget")
        if wg and "winget" in (tools.ytdlp or "").lower():
            code, out, err = _run([wg, "upgrade", "--id", "yt-dlp.yt-dlp", "-e", "--disable-interactivity"],
                                  timeout=600)
            text = (out + "\n" + err).strip()
    return "\n".join(text.splitlines()[-4:])
