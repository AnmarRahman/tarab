"""Add songs from a YouTube link to the library and a playlist, without the GUI.

Used by the Discord bot (and the desktop app's "Download from YouTube" button). The flow is always:
  prepare()  look the link up, skip songs the library already has (same YouTube video), download
             the rest into .musiclib\\incoming\\<id>\\ and match them against the library;
  describe   a proposal the user reads;
  apply()    only after the user confirms: one journaled, undoable batch (new songs into
             Library\\Artist\\Album\\, the playlist .m3u8 rewritten with the songs appended);
  cancel()   delete the staged downloads (they never reached the library).

Removing songs works the same way: prepare_removal() -> describe_removal() -> apply_removal().
A song removed "from the library" goes to the quarantine folder and out of every playlist.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import re
import shutil
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Callable

from . import downloader as dl
from .importer import ADD, USE_EXISTING, ImportItem, analyse_imports
from .m3u import read_playlist
from .ops import Plan, apply_plan, ensure_app_dir, list_journals, undo_journal
from .playlists import EditablePlaylist, load_editable, plan_playlist_changes
from .scanner import Library, scan
from .util import APP_DIR_NAME, fmt_duration, long_path, norm_path, norm_text, safe_name

Progress = Callable[[str], None]
STAGING_MAX_AGE = 24 * 3600


@dataclass
class PlaylistRef:
    name: str
    path: str | None       # None: a new playlist, created on apply
    count: int = 0

    @property
    def key(self) -> str:
        """Identifies the playlist: its file, or the name of one that doesn't exist yet."""
        return norm_path(self.path) if self.path else "new:" + self.name.casefold()


@dataclass
class SongPick:
    """One song of a list sent in one message, with its own playlists."""
    entry: dl.Entry
    playlists: list[PlaylistRef] = field(default_factory=list)


def is_file_path(text: str) -> bool:
    """A pasted Windows path (C:\\…, \\\\server\\…, "…" from Copy as path) instead of a song name."""
    return bool(re.match(r"""["'\s]*(?:file:///)?(?:[A-Za-z]:[\\/]|\\\\)""", text or ""))


def parse_song_list(text: str) -> list[tuple[str, str]]:
    """[(song name or link, playlist names)] from a message with one song per line.

    "song > Playlist A, Playlist B" gives that song its own playlists. Several links on one line are
    several songs. List markers ("1. ", "- ") are ignored."""
    text = re.sub(r"<(https?://[^>\s]+)>", r"\1", text or "")     # <link> = Discord's "no preview" form
    out = []
    for line in text.splitlines():
        line = re.sub(r"^\s*(?:[-*•]|\d{1,3}[.)])\s+", "", line).strip()
        parts = re.split(r"\s+(?=https?://)", line)
        if sum(p.startswith("http") for p in parts) < 2:
            parts = [line]
        for part in parts:
            song, _, playlists = part.partition(">")
            song = " ".join(song.split())
            if song:
                out.append((song, playlists.strip()))
    return out


@dataclass
class Proposal:
    id: str
    link: dl.Link
    title: str
    staging: str
    playlists: list[PlaylistRef] = field(default_factory=list)   # where the songs go (empty: library only)
    items: list[ImportItem] = field(default_factory=list)     # downloaded files and what to do
    have: list[tuple[str, str]] = field(default_factory=list)  # (video title, library path) not downloaded
    failed: list[str] = field(default_factory=list)
    skipped_over_limit: bool = False
    order: list[str] = field(default_factory=list)              # video ids in the YouTube playlist's order
    have_ids: dict[str, str] = field(default_factory=dict)      # video id -> library path (not downloaded)
    item_ids: dict[str, str] = field(default_factory=dict)      # norm(downloaded file) -> video id
    songs: list[SongPick] = field(default_factory=list)         # a song list: each song has its own playlists
    created: float = field(default_factory=time.time)
    done: bool = False

    @property
    def playlist(self) -> PlaylistRef | None:
        """The (first) chosen playlist; setting it replaces the whole choice."""
        return self.playlists[0] if self.playlists else None

    @playlist.setter
    def playlist(self, ref: PlaylistRef | None) -> None:
        self.playlists = [ref] if ref else []

    def paths_by_video(self) -> dict[str, str]:
        """video id -> where that song ends up (missing: it couldn't be downloaded)."""
        by_vid = dict(self.have_ids)
        for it in self.items:
            vid = self.item_ids.get(norm_path(it.src))
            if vid and it.final_path:
                by_vid.setdefault(vid, it.final_path)
        return by_vid

    def targets(self) -> list[tuple[PlaylistRef, list[str]]]:
        """[(playlist, songs that go into it)]."""
        if not self.songs:
            return [(r, self.final_paths()) for r in self.playlists]
        paths = self.paths_by_video()
        out: dict[str, tuple[PlaylistRef, list[str]]] = {}
        for s in self.songs:
            p = paths.get(s.entry.id)
            if p:
                for r in s.playlists:
                    songs = out.setdefault(r.key, (r, []))[1]
                    if norm_path(p) not in {norm_path(x) for x in songs}:
                        songs.append(p)
        return list(out.values())

    def final_paths(self) -> list[str]:
        """Where each song ends up, in the order of the YouTube playlist (songs you already had included)."""
        by_vid = self.paths_by_video()
        ordered = [by_vid[v] for v in self.order if v in by_vid]
        rest = [it.final_path for it in self.items] + [p for _, p in self.have]   # anything not matched above
        out, seen = [], set()
        for p in ordered + rest:
            if p and norm_path(p) not in seen:
                seen.add(norm_path(p)); out.append(p)
        return out

    @property
    def n_new(self) -> int:
        return sum(1 for it in self.items if it.action == ADD and not it.in_library)


@dataclass
class Removal:
    id: str
    songs: list[str]                    # absolute paths
    playlist: PlaylistRef | None        # take them out of this playlist (None: library only)
    from_library: bool                  # also move the files to quarantine (and out of every playlist)
    also_in: dict[str, list[str]] = field(default_factory=dict)   # norm path -> other playlist names
    created: float = field(default_factory=time.time)
    done: bool = False


def song_key(path: str) -> str:
    """Short, stable id for a song file (Discord choice values are limited to 100 characters)."""
    return "s:" + hashlib.sha1(norm_path(path).encode("utf-8")).hexdigest()[:16]


class MusicService:
    def __init__(self, root: str, ytdlp_path: str | None = None, library_dir: str = "Library",
                 playlists_dir: str = "Playlists", who: str = "discord"):
        self.root = os.path.normpath(root)
        self.ytdlp_path = ytdlp_path
        self.library_dir = library_dir
        self.playlists_dir = os.path.join(self.root, playlists_dir)
        self.who = who
        self.lib: Library | None = None
        self.proposals: dict[str, Proposal | Removal] = {}
        self._lock = threading.RLock()

    # ------------------------------------------------------------- library
    def tools(self) -> dl.Tools:
        return dl.find_tools(self.ytdlp_path)

    def rescan(self, progress: Progress | None = None) -> Library:
        with self._lock:
            def p(i, n, msg):
                if progress and n and i % 200 == 0:
                    progress(f"Reading the library… {i}/{n}")
            self.lib = scan(self.root, p)
            return self.lib

    def library(self) -> Library:
        return self.lib or self.rescan()

    def playlists(self, fresh: bool = False) -> list[PlaylistRef]:
        lib = self.rescan() if fresh or not self.lib else self.lib
        out = []
        for pf in sorted(lib.playlist_files, key=lambda p: p.name.casefold()):
            out.append(PlaylistRef(pf.name, pf.path, len(pf.entries)))
        return out

    def find_playlist(self, name: str) -> tuple[PlaylistRef | None, list[PlaylistRef]]:
        """(exact match, close matches). Matching ignores case, accents and punctuation."""
        name = (name or "").strip()
        if not name:
            return None, []
        pls = self.playlists()
        key = norm_text(name)
        exact = [p for p in pls if p.name.casefold() == name.casefold()] or \
                [p for p in pls if norm_text(p.name) == key]
        if exact:
            return exact[0], []
        close = [p for p in pls if key and (norm_text(p.name).startswith(key) or key in norm_text(p.name))]
        if len(close) == 1:
            return close[0], []
        return None, close

    def resolve_playlists(self, text: str) -> tuple[list[PlaylistRef], list[PlaylistRef], list[str]]:
        """Playlists typed as text, several separated by commas: (chosen, close matches to pick from, notes).
        A name that contains a comma itself still works when a playlist is called exactly that."""
        text = (text or "").strip()
        if not text:
            return [], [], []
        whole = [p for p in self.playlists() if p.name.casefold() == text.casefold()]
        names = [text] if whole else [n.strip() for n in text.split(",") if n.strip()]
        refs, close, notes = [], [], []
        for name in names:
            ref, near = self.find_playlist(name)
            if not ref and near:
                close += [p for p in near if p.key not in {c.key for c in close}]
                notes.append(f"Several playlists match “{name}”: pick below.")
                continue
            if not ref:
                ref = self.new_playlist_ref(name)
                notes.append(f"No playlist called “{ref.name}” yet: pressing Add creates it.")
            if ref.key not in {r.key for r in refs}:
                refs.append(ref)
        return refs, close, notes

    def new_playlist_ref(self, name: str) -> PlaylistRef:
        return PlaylistRef(safe_name(name.strip(), 100, "Playlist"), None, 0)

    def playlist_songs(self, ref: PlaylistRef) -> list[str]:
        if not ref.path:
            return []
        lib = self.library()
        out = []
        for e in read_playlist(ref.path).entries:
            t = lib.track(e.path)
            if t and t.title:
                out.append(f"{t.display_artist} - {t.title}" if t.display_artist else t.title)
            else:
                out.append(e.title or os.path.splitext(os.path.basename(e.path))[0])
        return out

    # ------------------------------------------------------------- staging
    def staging_root(self) -> str:
        return os.path.join(self.root, APP_DIR_NAME, "incoming")

    def clean_old_staging(self, max_age: float = STAGING_MAX_AGE) -> int:
        """Remove download folders of proposals nobody confirmed (they never reached the library)."""
        sr = self.staging_root()
        n = 0
        if not os.path.isdir(sr):
            return 0
        live = {norm_path(p.staging) for p in self.proposals.values() if isinstance(p, Proposal) and not p.done}
        for d in os.listdir(sr):
            full = os.path.join(sr, d)
            if norm_path(full) in live or not os.path.isdir(full):
                continue
            if time.time() - os.path.getmtime(full) > max_age:
                shutil.rmtree(long_path(full), ignore_errors=True)
                n += 1
        return n

    # ------------------------------------------------------------- prepare
    def prepare(self, text: str, playlist: PlaylistRef | list[PlaylistRef] | None,
                progress: Progress | None = None) -> Proposal:
        link = dl.parse_link(text)
        if not link:
            raise dl.DownloadError("That isn't a YouTube, YouTube Music or SoundCloud link.")
        tools = self.tools()
        if not tools.ok:
            raise dl.DownloadError("This PC is missing: " + "; ".join(tools.missing()))
        say = progress or (lambda m: None)
        say("Looking the link up…")
        pr = dl.probe(link, tools)
        if not pr.entries:
            raise dl.DownloadError("That playlist is empty (or all its videos are unavailable).")
        chosen = list(playlist) if isinstance(playlist, list) else [playlist] if playlist else []
        return self._prepare(link, pr, tools, say, progress, playlists=chosen)

    def find_song(self, query: str) -> list[dl.SearchResult]:
        """Search results for a song name, or the one song a link points to."""
        tools = self.tools()
        if not tools.ok:
            raise dl.DownloadError("This PC is missing: " + "; ".join(tools.missing()))
        link = dl.parse_link(query)
        if not link:
            if is_file_path(query):
                raise dl.DownloadError("that's a file, not a song name: send its path in a message of its own")
            if "http" in query:
                raise dl.DownloadError("not a YouTube, YouTube Music or SoundCloud link")
            return dl.search(query, tools)
        if link.kind != "video":
            raise dl.DownloadError("that's a whole playlist: send its link in a message of its own")
        e = dl.probe(link, tools).entries[0]
        return [dl.SearchResult(e.id, e.title, e.artist, e.duration, link.url, source="Link")]

    def prepare_songs(self, songs: list[SongPick], progress: Progress | None = None) -> Proposal:
        """Download a list of songs that each have their own playlists."""
        merged: dict[str, SongPick] = {}
        for s in songs:      # the same video twice: one download, both lines' playlists
            m = merged.setdefault(s.entry.id, SongPick(s.entry))
            m.playlists += [r for r in s.playlists if r.key not in {x.key for x in m.playlists}]
        picks = list(merged.values())
        tools = self.tools()
        if not tools.ok:
            raise dl.DownloadError("This PC is missing: " + "; ".join(tools.missing()))
        pr = dl.Probe(f"{len(picks)} songs", "songs", [s.entry for s in picks])
        return self._prepare(dl.Link("", "songs"), pr, tools, progress or (lambda m: None), progress, songs=picks)

    def _prepare(self, link: dl.Link, pr: dl.Probe, tools: dl.Tools, say: Progress, progress: Progress | None,
                 playlists: list[PlaylistRef] | None = None, songs: list[SongPick] | None = None) -> Proposal:
        say("Checking your library…")
        lib = self.rescan(progress)
        by_vid = {}
        for t in lib.tracks.values():
            if t.youtube_id:
                by_vid.setdefault(t.youtube_id, t.path)
        pid = _dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        staging = os.path.join(self.staging_root(), pid)
        ensure_app_dir(self.root)
        prop = Proposal(pid, link, pr.title, staging, playlists or [], skipped_over_limit=pr.truncated,
                        songs=songs or [])
        prop.order = [e.id for e in pr.entries]
        todo = []
        for e in pr.entries:
            if e.id in by_vid:
                known = lib.track(by_vid[e.id])
                prop.have.append(((known and known.title) or e.title, by_vid[e.id]))
                prop.have_ids[e.id] = by_vid[e.id]
            else:
                todo.append(e)
        if todo:
            files, errors = dl.download([e.url for e in todo], staging, tools, progress=say)
            titles = {e.id: e.title for e in todo}
            prop.failed = [dl.Problem.make(f"“{titles[p.video_id]}”: {p}", p.kind, p.video_id)
                           if len(todo) > 1 and getattr(p, "video_id", "") in titles else p for p in errors]
            prop.item_ids = {norm_path(f.path): f.video_id for f in files}
            if files:
                say("Checking for songs you already have…")
                prop.items = analyse_imports(lib, [f.path for f in files], library_dir=self.library_dir)
        if not prop.items and not prop.have:
            shutil.rmtree(long_path(staging), ignore_errors=True)
            err = dl.DownloadError("Nothing could be downloaded.\n" + "\n".join(prop.failed[:3]))
            err.problems = [p for p in prop.failed if isinstance(p, dl.Problem)]
            if len(todo) == 1:
                err.song = f"{todo[0].artist} {todo[0].title}".strip()      # to look for other versions
            raise err
        with self._lock:
            self.proposals[pid] = prop
        return prop

    # ------------------------------------------------------------- describe
    def describe(self, prop: Proposal, limit: int = 15) -> list[str]:
        """Human-readable lines: what will happen when the user confirms."""
        lines = []
        rel = lambda p: os.path.relpath(p, self.root)  # noqa: E731
        shown = 0
        for it in prop.items:
            t = it.track
            name = f"{t.display_artist} – {t.title}" if t.display_artist else (t.title or os.path.basename(it.src))
            dur = fmt_duration(t.duration)
            if shown < limit:
                if it.action == ADD:
                    lines.append(f"➕ **{name}** ({dur}) → new in `{rel(it.dst)}`")
                elif it.action == USE_EXISTING:
                    lines.append(f"♻️ **{name}** — you already have it (`{rel(it.existing)}`, {it.reason.lower()}); "
                                 "the download is set aside")
            shown += 1
        for title, path in prop.have:
            if prop.link.kind == "library":
                inside = [r.name for r in self.playlists_containing(path)]
                lines.append(f"🎵 In your library: `{rel(path)}`")
                lines.append("Playlists it's in now: " + (", ".join(inside[:15]) or "none"))
            elif shown < limit:
                lines.append(f"✅ **{title}** — already in your library (`{rel(path)}`), not downloaded again")
            shown += 1
        if shown > limit:
            lines.append(f"…and {shown - limit} more")
        for e in prop.failed[:5]:
            lines.append(f"⚠️ {e}")
        if prop.skipped_over_limit:
            lines.append(f"⚠️ Only the first {dl.MAX_PLAYLIST_ITEMS} videos of that playlist were taken.")
        return lines

    def describe_songs(self, prop: Proposal) -> list[str]:
        """A song list: one line per song with the playlists it goes to."""
        paths = prop.paths_by_video()
        owned = set(prop.have_ids) | {prop.item_ids.get(norm_path(it.src)) for it in prop.items
                                      if it.action == USE_EXISTING}
        lines = []
        for i, s in enumerate(prop.songs, 1):
            name = f"**{i}.** {s.entry.title[:60]}" + (f" – {s.entry.artist[:40]}" if s.entry.artist else "")
            if s.entry.id not in paths:
                why = next((p.kind for p in prop.failed if getattr(p, "video_id", "") == s.entry.id), "")
                lines.append(f"⚠️ {name}: " + {dl.AGE: "that version is age-restricted",
                                               dl.BOT: "blocked by YouTube's bot check",
                                               dl.LOCKED: "copy-protected or only a preview on SoundCloud"}.get(
                                                   why, "couldn't be downloaded"))
                continue
            to = ", ".join(r.name + (" (new)" if r.path is None else "") for r in s.playlists)
            to = f"**{to[:90]}{'…' if len(to) > 90 else ''}**" if to else "*library only*"
            lines.append(f"{'✅' if s.entry.id in owned else '➕'} {name} → {to}")
        return lines

    def suggested_playlist_name(self, prop: Proposal) -> str:
        """For a YouTube playlist or album: its title, as the name of a new playlist."""
        if prop.link.kind != "playlist":
            return ""
        name = (prop.title or "").strip()
        for junk in ("Album - ", "Playlist - "):
            if name.startswith(junk):
                name = name[len(junk):]
        return safe_name(name, 100, "") if name else ""

    def create_playlist(self, name: str) -> tuple[str, PlaylistRef]:
        """Create an empty playlist (one undoable batch). Returns (journal id, ref)."""
        name = (name or "").strip()
        if not name:
            raise dl.DownloadError("Give the playlist a name.")
        with self._lock:
            existing = [p for p in self.playlists(fresh=True) if p.name.casefold() == name.casefold()]
            if existing:
                raise dl.DownloadError(f"You already have a playlist called “{existing[0].name}”.")
            pl = EditablePlaylist(name=safe_name(name, 100, "Playlist"), path=None,
                                  original_name=safe_name(name, 100, "Playlist"))
            plan = plan_playlist_changes(self.root, [pl], self.playlists_dir)
            if plan.warnings or not plan.ops:
                raise dl.DownloadError(" ".join(plan.warnings) or "Couldn't create that playlist.")
            plan.title = f"{'Discord' if self.who == 'discord' else 'App'}: new playlist {pl.name}"
            plan.source = self.who
            jid = apply_plan(plan)
            self.rescan()
            ref, _ = self.find_playlist(pl.name)
            return jid, ref or PlaylistRef(pl.name, None, 0)

    def exact_playlist(self, name: str) -> PlaylistRef | None:
        """The playlist with this name (ignoring case, accents and punctuation); never a partial match."""
        ref, _ = self.find_playlist(name)
        return ref if ref and (ref.name.casefold() == name.strip().casefold()
                               or norm_text(ref.name) == norm_text(name)) else None

    def move_song(self, ref: PlaylistRef, song: str, position: int) -> tuple[int, int, list[str]]:
        """Put a song of a playlist at this position (1 = first; past the end = last). One undoable batch.
        Returns (old position, new position, the playlist's songs in their new order)."""
        with self._lock:
            if not ref.path or not os.path.isfile(long_path(ref.path)):
                raise dl.DownloadError(f"The playlist “{ref.name}” isn't there any more.")
            pl = load_editable(ref.path)
            old = next((i for i, p in enumerate(pl.entries) if norm_path(p) == norm_path(song)), None)
            if old is None:
                raise dl.DownloadError(f"That song isn't in **{ref.name}** any more.")
            new = max(1, min(position, len(pl.entries))) - 1
            if new == old:
                raise dl.DownloadError(f"**{self.song_label(song)}** is already number {old + 1}.")
            pl.entries.insert(new, pl.entries.pop(old))
            lib = self.library()

            def info(p):
                t = lib.track(p)
                return (t.duration, f"{t.display_artist} - {t.title}" if t.display_artist else t.title) \
                    if t and t.title else None
            plan = plan_playlist_changes(self.root, [pl], self.playlists_dir, track_info=info)
            problems = plan.warnings + plan.validate()
            if problems or not plan.ops:
                raise dl.DownloadError("Not moved: " + ("; ".join(problems[:3]) or "nothing to change"))
            plan.title = f"{'Discord' if self.who == 'discord' else 'App'}: move {self.song_label(song)} " \
                         f"to number {new + 1} in {ref.name}"
            plan.source = self.who
            apply_plan(plan)
            return old + 1, new + 1, [self.song_label(p) for p in pl.entries]

    def rename_playlist(self, ref: PlaylistRef, name: str) -> tuple[str, PlaylistRef]:
        """Rename a playlist's file; its cover follows. One undoable batch. Returns (journal id, new ref)."""
        with self._lock:
            if not ref.path or not os.path.isfile(long_path(ref.path)):
                raise dl.DownloadError(f"The playlist “{ref.name}” isn't there any more.")
            new = safe_name((name or "").strip(), 100, "")
            if not new:
                raise dl.DownloadError("Give the playlist a name.")
            if new == ref.name:
                raise dl.DownloadError(f"It's already called “{new}”.")
            if new.casefold() == ref.name.casefold():
                raise dl.DownloadError("Only capital letters differ, and Windows treats that as the same name. "
                                       "Rename it to something else first, then to this.")
            taken = [p for p in self.playlists(fresh=True) if p.name.casefold() == new.casefold()]
            if taken:
                raise dl.DownloadError(f"You already have a playlist called “{taken[0].name}”.")
            pl = load_editable(ref.path)
            pl.name = new
            plan = plan_playlist_changes(self.root, [pl], self.playlists_dir)
            problems = plan.warnings + plan.validate()
            if problems or not plan.ops:
                raise dl.DownloadError("Not renamed: " + ("; ".join(problems[:3]) or "nothing to change"))
            plan.title = f"{'Discord' if self.who == 'discord' else 'App'}: rename {ref.name} to {new}"
            plan.source = self.who
            jid = apply_plan(plan)
            self.rescan()
            return jid, self.exact_playlist(new) or PlaylistRef(new, None, ref.count)

    def set_cover(self, ref: PlaylistRef, cover: tuple[bytes, str] | None) -> str:
        """Give a playlist this cover (see covers.prepare_cover), or take its cover away (None).
        One undoable batch; a previous cover goes to the quarantine folder. Returns the journal id."""
        with self._lock:
            if not ref.path or not os.path.isfile(long_path(ref.path)):
                raise dl.DownloadError(f"The playlist “{ref.name}” isn't there any more.")
            pl = load_editable(ref.path)
            if cover is None and not pl.cover_path():
                raise dl.DownloadError(f"**{ref.name}** has no cover of its own to remove.")
            pl.new_cover, pl.remove_cover = cover, cover is None
            plan = plan_playlist_changes(self.root, [pl], self.playlists_dir)
            problems = plan.warnings + plan.validate()
            if problems:
                raise dl.DownloadError("Cover not changed: " + "; ".join(problems[:3]))
            plan.title = f"{'Discord' if self.who == 'discord' else 'App'}: " + \
                         f"{'new cover for' if cover else 'remove the cover of'} {ref.name}"
            plan.source = self.who
            return apply_plan(plan)

    def playlist_effect(self, prop: Proposal, limit: int = 12) -> str:
        targets = prop.targets()
        if not targets and prop.link.kind == "library":
            return "Nothing yet: choose a playlist first."
        if not targets:
            return "No playlist chosen: the songs only go into the library."
        lines = []
        for pl, paths in targets[:limit]:
            new = len(self._new_entries(paths, pl))
            if pl.path is None:
                lines.append(f"A **new playlist “{pl.name}”** is created with {new} song(s).")
            elif not new:
                lines.append(f"Everything is already in **{pl.name}**; that playlist doesn't change.")
            else:
                lines.append(f"**{new}** song(s) are added to the end of **{pl.name}** ({pl.count} songs now).")
        if len(targets) > limit:
            lines.append(f"…and {len(targets) - limit} more playlist(s).")
        return "\n".join(lines)

    def _new_entries(self, paths: list[str], pl: PlaylistRef) -> list[str]:
        have = set()
        if pl.path and os.path.exists(long_path(pl.path)):
            have = {norm_path(e.path) for e in read_playlist(pl.path).entries}
        return [p for p in paths if norm_path(p) not in have]

    # ------------------------------------------------------------- apply / cancel
    def build_plan(self, prop: Proposal) -> Plan:
        lib = self.rescan()
        info_tracks = {norm_path(it.final_path): it.track for it in prop.items if it.final_path}

        def info(p):
            t = lib.track(p) or info_tracks.get(norm_path(p))
            if not t:
                return None
            return t.duration, (f"{t.display_artist} - {t.title}" if t.display_artist else t.title)

        def into_library(plan: Plan, it: ImportItem):
            if it.action == ADD and not it.in_library:
                plan.move(it.src, it.dst, "import", note="new song added to the library")
            elif it.action == USE_EXISTING:
                plan.quarantine(it.src, note=f"already in the library as {os.path.relpath(it.existing, self.root)}")

        targets = prop.targets()
        if targets:
            edited: dict[str, EditablePlaylist] = {}
            chosen: list[PlaylistRef] = []
            for ref, paths in targets:
                if ref.path is None:   # created meanwhile? then add to it (same name only, not a similar one)
                    ref = next((p for p in self.playlists() if p.name.casefold() == ref.name.casefold()), ref)
                if ref.key in edited:
                    pl = edited[ref.key]
                elif ref.path is None:
                    pl = EditablePlaylist(name=ref.name, path=None, original_name=ref.name)
                elif os.path.exists(long_path(ref.path)):
                    pl = load_editable(ref.path)
                else:
                    raise dl.DownloadError(f"The playlist “{ref.name}” no longer exists.")
                have = {norm_path(p) for p in pl.entries}
                for p in paths:
                    if norm_path(p) not in have:
                        pl.entries.append(p); have.add(norm_path(p))
                if ref.key not in edited:
                    edited[ref.key] = pl
                    chosen.append(ref)
            if not prop.songs:
                prop.playlists = chosen
            plan = plan_playlist_changes(self.root, list(edited.values()), self.playlists_dir, info,
                                         imports=prop.items)
            if plan.warnings:   # one of the playlists would be left out: don't do half of it
                raise dl.DownloadError(" ".join(plan.warnings))
            listed = {norm_path(p) for pl in edited.values() for p in pl.entries}
            for it in prop.items:       # songs of a list that go into no playlist: library only
                if it.final_path and norm_path(it.final_path) not in listed:
                    into_library(plan, it)
            names = ", ".join(pl.name for pl in edited.values())
            plan.title = f"Discord: add {prop.title[:60]} to {names[:120]}"
        else:   # library only
            plan = Plan(title=f"Discord: add {prop.title[:60]} to the library", root=self.root)
            for it in prop.items:
                into_library(plan, it)
        plan.source = self.who
        return plan

    def apply(self, pid: str) -> tuple[str, Plan]:
        with self._lock:
            prop = self.proposals.get(pid)
            if not isinstance(prop, Proposal) or prop.done:
                raise dl.DownloadError("That request has expired or was already handled.")
            plan = self.build_plan(prop)
            if not plan.ops:
                prop.done = True
                self._drop_staging(prop)
                return "", plan
            jid = apply_plan(plan)
            prop.done = True
            self._drop_staging(prop)
            self.rescan()
            return jid, plan

    def rename_download(self, prop: Proposal, src: str, title: str, artist: str, album: str) -> ImportItem:
        """Correct a downloaded song's name before it is added, then check again whether you already have it."""
        title, artist, album = (" ".join(x.split()) for x in (title, artist, album))
        if not title:
            raise dl.DownloadError("The song needs a title.")
        with self._lock:
            old = next((it for it in prop.items if norm_path(it.src) == norm_path(src)), None)
            if prop.done or not old or not os.path.exists(long_path(src)):
                raise dl.DownloadError("That download is no longer waiting to be added.")
            if album == (old.track.album or "") == (old.track.title or ""):
                album = title           # a single: its album is named after the song
            dl.rename_file(src, title, artist, album or title)
            prop.items = analyse_imports(self.library(), [it.src for it in prop.items], library_dir=self.library_dir)
            vid = prop.item_ids.get(norm_path(src))
            for s in prop.songs:
                if s.entry.id == vid:
                    s.entry.title, s.entry.artist = title, artist
            if prop.link.kind == "video":
                prop.title = title
            return next(it for it in prop.items if norm_path(it.src) == norm_path(src))

    def cancel(self, pid: str) -> None:
        with self._lock:
            prop = self.proposals.get(pid)
            if prop and not prop.done:
                prop.done = True
                if isinstance(prop, Proposal):
                    self._drop_staging(prop)

    def _drop_staging(self, prop: Proposal):
        if not prop.staging:        # nothing was downloaded
            return
        sr = norm_path(self.staging_root())
        if norm_path(prop.staging).startswith(sr + os.sep):
            shutil.rmtree(long_path(prop.staging), ignore_errors=True)

    # ------------------------------------------------------------- remove
    def song_label(self, path: str) -> str:
        t = self.library().track(path)
        if t and t.title:
            return f"{t.display_artist} - {t.title}" if t.display_artist else t.title
        return os.path.splitext(os.path.basename(path))[0]

    def _candidates(self, ref: PlaylistRef | None) -> list[str]:
        if ref and ref.path:
            seen, out = set(), []
            for e in read_playlist(ref.path).entries:
                if norm_path(e.path) not in seen:
                    seen.add(norm_path(e.path)); out.append(e.path)
            return out
        return sorted((t.path for t in self.library().tracks.values()), key=lambda p: self.song_label(p).casefold())

    def search_songs(self, query: str, ref: PlaylistRef | None = None, limit: int = 25) -> list[tuple[str, str]]:
        """[(label, path)] of songs in the playlist (or the whole library) matching the text."""
        if is_file_path(query):
            return [(self.song_label(p), p) for p in self.songs_at(query, ref)[:limit]]
        key = norm_text(query or "")
        words = key.split()
        out = []
        for p in self._candidates(ref):
            label = self.song_label(p)
            text = norm_text(label) + " " + norm_text(os.path.basename(p))
            if all(w in text for w in words):
                out.append((label, p))
                if len(out) >= limit:
                    break
        return out

    def songs_at(self, pasted: str, ref: PlaylistRef | None = None) -> list[str]:
        """Library songs a pasted path means: that file, or the songs in that folder. The path may be another
        PC's (a mapped drive or share), so its last folders are compared with the library's own."""
        text = re.sub(r"^file:///", "", (pasted or "").strip().strip("\"'").strip())

        def parts(p: str) -> list[str]:         # a Discord message can lose double spaces
            return [" ".join(x.split()) for x in norm_path(p).split(os.sep) if x.strip()]
        want, top = parts(text), len(parts(self.root))
        files, inside = [], []
        for p in self._candidates(ref):
            have = parts(p)[top:]
            if want[-len(have):] == have:
                files.append(p)
            elif any(want[-n:] == have[:n] for n in range(len(have) - 1, 1, -1)):
                inside.append(p)
        return files or inside

    def prepare_existing(self, path: str, playlists: list[PlaylistRef]) -> Proposal:
        """A song that is already in the library, to be put into playlists. Nothing is downloaded or moved."""
        self.rescan()
        if not self.library().track(path) or not os.path.exists(long_path(path)):
            raise dl.DownloadError("That song isn't in your library any more.")
        label = self.song_label(path)
        pid = "a" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        prop = Proposal(pid, dl.Link("", "library"), label, "", list(playlists), have=[(label, path)])
        with self._lock:
            self.proposals[pid] = prop
        return prop

    def resolve_song(self, value: str, ref: PlaylistRef | None) -> tuple[str | None, list[tuple[str, str]]]:
        """(path, close matches). value is a song_key() from autocomplete, or typed text."""
        cands = self._candidates(ref)
        if value.startswith("s:"):
            for p in cands:
                if song_key(p) == value:
                    return p, []
            return None, []
        hits = self.search_songs(value, ref, limit=10)
        exact = [h for h in hits if norm_text(h[0]) == norm_text(value)]
        if len(exact) == 1 or len(hits) == 1:
            return (exact or hits)[0][1], []
        return None, hits

    def playlists_containing(self, path: str) -> list[PlaylistRef]:
        k = norm_path(path)
        return [PlaylistRef(pf.name, pf.path, len(pf.entries)) for pf in self.library().playlist_files
                if any(norm_path(e.path) == k for e in pf.entries)]

    def prepare_removal(self, songs: list[str], playlist: PlaylistRef | None, from_library: bool) -> Removal:
        if not playlist and not from_library:
            raise dl.DownloadError("Choose a playlist, or choose to remove the song from the library.")
        self.rescan()
        if from_library:
            missing = [p for p in songs if not os.path.exists(long_path(p))]
            if missing:
                raise dl.DownloadError(f"“{self.song_label(missing[0])}” isn't in the library any more "
                                       "(the file is missing). Remove it from the playlist only.")
        rid = "r" + _dt.datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
        rem = Removal(rid, list(songs), playlist, from_library)
        for p in songs:
            others = [r.name for r in self.playlists_containing(p)
                      if not (playlist and playlist.path and norm_path(r.path) == norm_path(playlist.path))]
            rem.also_in[norm_path(p)] = others
        with self._lock:
            self.proposals[rid] = rem
        return rem

    def describe_removal(self, rem: Removal) -> list[str]:
        lines = []
        for p in rem.songs:
            lines.append(f"🎵 **{self.song_label(p)}**  `{os.path.relpath(p, self.root)}`")
            others = rem.also_in.get(norm_path(p), [])
            if rem.from_library and others:
                lines.append(f"   also in: {', '.join(others[:10])}" + (" …" if len(others) > 10 else ""))
        return lines

    def removal_effect(self, rem: Removal) -> str:
        bits = []
        if rem.playlist:
            bits.append(f"taken out of **{rem.playlist.name}**")
        if rem.from_library:
            n_other = len({n for p in rem.songs for n in rem.also_in.get(norm_path(p), [])})
            if n_other:
                bits.append(f"taken out of {n_other} other playlist(s)")
            bits.append("the file is moved to the quarantine folder (not deleted; `/undo` brings it back)")
        else:
            bits.append("the song stays in your library")
        return "The song is " + ", ".join(bits) + "."

    def build_removal_plan(self, rem: Removal) -> Plan:
        lib = self.rescan()
        gone = {norm_path(p) for p in rem.songs}
        targets: dict[str, str] = {}   # norm path of playlist file -> path
        if rem.playlist and rem.playlist.path:
            if not os.path.exists(rem.playlist.path):
                raise dl.DownloadError(f"The playlist “{rem.playlist.name}” no longer exists.")
            targets[norm_path(rem.playlist.path)] = rem.playlist.path
        if rem.from_library:
            for p in rem.songs:
                for r in self.playlists_containing(p):
                    targets[norm_path(r.path)] = r.path
        edited = []
        for path in targets.values():
            pl = load_editable(path)
            pl.entries = [e for e in pl.entries if norm_path(e) not in gone]
            edited.append(pl)

        def info(p):
            t = lib.track(p)
            return (t.duration, f"{t.display_artist} - {t.title}" if t.display_artist else t.title) if t else None

        plan = plan_playlist_changes(self.root, edited, self.playlists_dir, info,
                                     removals=rem.songs if rem.from_library else None)
        names = ", ".join(self.song_label(p) for p in rem.songs)[:80]
        where = []
        if rem.playlist:
            where.append(rem.playlist.name)
        if rem.from_library:
            where.append("the library")
        plan.title = f"{'Discord' if self.who == 'discord' else 'App'}: remove {names} from {' and '.join(where)}"
        plan.source = self.who
        return plan

    def apply_removal(self, rid: str) -> tuple[str, Plan]:
        with self._lock:
            rem = self.proposals.get(rid)
            if not isinstance(rem, Removal) or rem.done:
                raise dl.DownloadError("That request has expired or was already handled.")
            plan = self.build_removal_plan(rem)
            problems = plan.validate()
            if problems:
                raise dl.DownloadError("Not removed: " + "; ".join(problems[:3]))
            rem.done = True
            if not plan.ops:
                return "", plan
            jid = apply_plan(plan)
            self.rescan()
            return jid, plan

    # ------------------------------------------------------------- undo
    def last_batch(self, source: str | None = "discord") -> dict | None:
        for m in list_journals(self.root):
            if m.get("status") in ("applied", "partial") and (source is None or m.get("source") == source):
                return m
        return None

    def undo(self, jid: str) -> list[str]:
        with self._lock:
            problems = undo_journal(self.root, jid, who="the Discord bot" if self.who == "discord" else "the desktop app")
            self.rescan()
            return problems
