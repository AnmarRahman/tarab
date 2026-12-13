"""Editable playlists (.m3u8 files) and their Jellyfin-visible cover images.

Jellyfin treats a playlist file as an item "in a mixed folder" and looks for a cover image in the
same folder named after the playlist file: '<name>.ext', '<name>-poster.ext', '<name>-folder.ext',
'<name>-cover.ext' or '<name>-default.ext' (png/jpg/jpeg/webp/tbn/gif/svg). This app writes
'<name>-poster.<ext>', the same name Jellyfin itself uses.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .m3u import read_playlist, render_playlist
from .ops import Plan
from .util import long_path, norm_path, safe_name

COVER_SUFFIXES = ("", "-poster", "-folder", "-cover", "-default")
COVER_EXTS = (".png", ".jpg", ".jpeg", ".webp", ".tbn", ".gif", ".svg")


def poster_path_for(playlist_path: str, ext: str = ".jpg") -> str:
    return os.path.splitext(playlist_path)[0] + "-poster" + ext


def cover_files_for(playlist_path: str) -> list[str]:
    """Existing image files Jellyfin would use as this playlist's cover, best first."""
    stem = os.path.splitext(os.path.basename(playlist_path))[0].casefold()
    d = os.path.dirname(playlist_path)
    try:
        names = os.listdir(long_path(d))
    except OSError:
        return []
    found = []
    lower = {n.casefold(): n for n in names}
    for suf in COVER_SUFFIXES:
        for ext in COVER_EXTS:
            n = lower.get(stem + suf + ext)
            if n:
                found.append(os.path.join(d, n))
    return found


@dataclass
class EditablePlaylist:
    name: str
    path: str | None                     # None for a new playlist not saved yet
    entries: list[str] = field(default_factory=list)   # absolute paths
    titles: dict[str, str] = field(default_factory=dict)
    durations: dict[str, float] = field(default_factory=dict)
    original_entries: list[str] = field(default_factory=list)
    original_name: str = ""
    new_cover: tuple[bytes, str] | None = None   # (image bytes, ext) chosen by the user
    remove_cover: bool = False
    deleted: bool = False
    loaded_sig: tuple | None = None      # (size, mtime_ns) of the file when it was read

    @property
    def is_new(self) -> bool:
        return self.path is None

    @property
    def renamed(self) -> bool:
        return not self.is_new and self.name != self.original_name

    @property
    def content_changed(self) -> bool:
        return [norm_path(p) for p in self.entries] != [norm_path(p) for p in self.original_entries]

    @property
    def dirty(self) -> bool:
        return (self.is_new or self.deleted or self.renamed or self.content_changed
                or self.new_cover is not None or self.remove_cover)

    def cover_path(self) -> str | None:
        if self.path:
            c = cover_files_for(self.path)
            return c[0] if c else None
        return None


def load_editable(path: str) -> EditablePlaylist:
    pf = read_playlist(path)
    pl = EditablePlaylist(name=pf.name, path=path, original_name=pf.name)
    for e in pf.entries:
        pl.entries.append(e.path)
        if e.title:
            pl.titles[norm_path(e.path)] = e.title
        if e.duration and e.duration > 0:
            pl.durations[norm_path(e.path)] = e.duration
    pl.original_entries = list(pl.entries)
    pl.loaded_sig = file_sig(path)
    return pl


def file_sig(path: str) -> tuple | None:
    try:
        st = os.stat(long_path(path))
        return st.st_size, st.st_mtime_ns
    except OSError:
        return None


def plan_playlist_changes(root: str, playlists: list[EditablePlaylist], playlists_dir: str,
                          track_info=None, imports=None, removals=None) -> Plan:
    """track_info(path) -> (duration, title) or None, used for #EXTINF lines.

    imports: ImportItem list (see importer.py). New songs are moved into Library\\ first; a download
    that duplicates a song already in the library is quarantined (or left alone, if chosen). Imports
    no playlist refers to any more are dropped: nothing happens to those files.

    removals: songs to take out of the library (moved to quarantine, so undoable). The caller must
    also have taken them out of every playlist; a playlist still listing one gets a warning.
    """
    from .importer import ADD, USE_EXISTING
    plan = Plan(title="Save playlist changes", root=root)
    taken: set[str] = set()
    referenced = {norm_path(p) for pl in playlists if not pl.deleted for p in pl.entries}
    done_src: set[str] = set()
    n_new = 0
    for it in imports or []:
        k = norm_path(it.src)
        if k in done_src or it.final_path is None or norm_path(it.final_path) not in referenced:
            continue
        done_src.add(k)
        if it.action == ADD and not it.in_library:
            plan.move(it.src, it.dst, "import", note="new song added to the library")
            n_new += 1
        elif it.action == USE_EXISTING:
            plan.quarantine(it.src, note=f"already in the library as {os.path.relpath(it.existing, root)}")
    if n_new:
        plan.title = f"Add {n_new} new song(s) and save playlist changes"
    gone: set[str] = set()
    for p in removals or []:
        k = norm_path(p)
        if k in gone:
            continue
        gone.add(k)
        if k in referenced:
            plan.warnings.append(f"{os.path.basename(p)} is still in a playlist, so it was not removed "
                                 "from the library.")
            continue
        plan.quarantine(p, note="removed from the library")
    if gone:
        plan.title = f"Remove {len(gone)} song(s) from the library and save playlist changes"
    for pl in playlists:
        if not pl.dirty:
            continue
        if pl.path and pl.loaded_sig is not None and file_sig(pl.path) != pl.loaded_sig:
            plan.blockers.append(f"'{pl.original_name}' was changed by another program (the Discord bot?) "
                                 "after it was opened here. Rescan, then make your change again.")
            continue
        if pl.deleted:
            if pl.path:
                plan.quarantine(pl.path, note=f"delete playlist '{pl.original_name}'")
                for c in cover_files_for(pl.path):
                    plan.quarantine(c, note="cover of deleted playlist")
            continue
        folder = os.path.dirname(pl.path) if pl.path else playlists_dir
        ext = os.path.splitext(pl.path)[1] if pl.path else ".m3u8"
        if ext.lower() == ".m3u":
            ext = ".m3u8"   # we always write UTF-8
        target = os.path.join(folder, safe_name(pl.name, 100, "Playlist") + ext)
        same_file = pl.path is not None and norm_path(target) == norm_path(pl.path)
        if norm_path(target) in taken or (not same_file and os.path.lexists(long_path(target))):
            plan.warnings.append(f"A playlist named '{pl.name}' already exists; choose another name.")
            continue
        taken.add(norm_path(target))

        old_covers = cover_files_for(pl.path) if pl.path else []
        if pl.content_changed or pl.is_new or not same_file and ext != os.path.splitext(pl.path)[1]:
            if pl.path:
                plan.quarantine(pl.path, note="previous version (backup)")
            items = []
            for p in pl.entries:
                info = track_info(p) if track_info else None
                dur = pl.durations.get(norm_path(p)) or (info[0] if info else 0)
                title = (info[1] if info else "") or pl.titles.get(norm_path(p), "")
                items.append((p, dur, title))
            plan.write(target, render_playlist(target, items), "playlist",
                       note=("new playlist" if pl.is_new else "updated") + f", {len(items)} songs")
        elif not same_file:
            plan.move(pl.path, target, "playlist", note=f"rename '{pl.original_name}' -> '{pl.name}'")

        # covers
        if pl.new_cover is not None or pl.remove_cover:
            for c in old_covers:
                plan.quarantine(c, note="previous cover")
            if pl.new_cover is not None:
                data, iext = pl.new_cover
                plan.write(poster_path_for(target, iext), data, "cover", note="playlist cover")
        elif not same_file:
            for c in old_covers:   # keep the cover with the renamed playlist
                stem_old = os.path.splitext(os.path.basename(pl.path))[0]
                base = os.path.basename(c)
                suffix = base[len(stem_old):]
                plan.move(c, os.path.join(folder, os.path.splitext(os.path.basename(target))[0] + suffix),
                          "cover", note="follows renamed playlist")
    return plan
