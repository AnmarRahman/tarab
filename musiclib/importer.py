"""Adding newly downloaded songs: put each in Library\\ once, reuse the copy already there if any.

An import is only a proposal until the playlist changes are saved; the moves are part of the same
previewed, undoable plan as the playlist edits.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from .matcher import LABEL, find_duplicates
from .planner import library_relpath
from .scanner import Library
from .tags import Track, read_track
from .util import AUDIO_EXTS, long_path, norm_path

# what to do with a downloaded file
ADD = "add"                 # move it into Library\Artist\Album\
USE_EXISTING = "existing"   # the library already has this song: use that copy, quarantine the download
USE_EXISTING_KEEP = "existing-keep"  # use the library copy, leave the download where it is
SKIP = "skip"               # do nothing with this file


@dataclass
class ImportItem:
    src: str                       # the downloaded file
    track: Track
    dst: str                       # proposed location in Library\ (for ADD)
    existing: str | None = None    # library copy of the same song, if found
    reason: str = ""               # how the existing copy was matched
    action: str = ADD
    in_library: bool = False       # the file is already inside Library\ (nothing to move)

    @property
    def final_path(self) -> str | None:
        """The path the playlist should point at."""
        if self.action == SKIP:
            return None
        if self.action in (USE_EXISTING, USE_EXISTING_KEEP):
            return self.existing
        return self.src if self.in_library else self.dst


def collect_audio(paths: list[str]) -> list[str]:
    """Expand folders into the audio files they contain."""
    out = []
    for p in paths:
        if os.path.isdir(p):
            for dp, dns, fns in os.walk(p):
                dns[:] = [d for d in dns if not d.startswith(".")]
                for fn in sorted(fns, key=str.casefold):
                    if os.path.splitext(fn)[1].lower() in AUDIO_EXTS:
                        out.append(os.path.join(dp, fn))
        elif os.path.splitext(p)[1].lower() in AUDIO_EXTS:
            out.append(p)
    return out


def analyse_imports(lib: Library, paths: list[str], pending: dict[str, str] | None = None,
                    reserved: set[str] | None = None, library_dir: str = "Library") -> list[ImportItem]:
    """Read the new files and match them against the library (and each other).

    pending: src -> dst of imports already proposed but not saved yet (reused, never planned twice).
    reserved: destination paths already taken by pending imports.
    """
    pending = {norm_path(k): v for k, v in (pending or {}).items()}
    taken = {norm_path(p) for p in (reserved or set())}
    lib_dir = os.path.join(lib.root, library_dir)
    lib_dir_k = norm_path(lib_dir)
    files, seen = [], set()
    for p in collect_audio(paths):
        if norm_path(p) not in seen:
            seen.add(norm_path(p)); files.append(os.path.abspath(p))

    new_tracks: dict[str, Track] = {}
    for p in files:
        t = lib.track(p) or read_track(p)
        new_tracks[norm_path(p)] = t

    # candidates for "already in the library": files in Library\ plus every other scanned file
    combined = dict(lib.tracks)
    combined.update(new_tracks)
    groups = find_duplicates(combined)
    group_of = {}
    for g in groups:
        for p in g.paths:
            group_of[norm_path(p)] = g

    items: list[ImportItem] = []
    chosen_in_batch: dict[str, str] = {}   # group id -> path of the new file that will be added
    for p in files:
        k = norm_path(p)
        t = new_tracks[k]
        in_lib = k.startswith(lib_dir_k + os.sep)
        it = ImportItem(src=p, track=t, dst=p, in_library=in_lib)
        if k in pending:                        # already proposed in this session
            it.dst = pending[k]
            items.append(it)
            continue
        g = group_of.get(k)
        if g:
            others = [q for q in g.paths if norm_path(q) != k and norm_path(q) not in new_tracks]
            # prefer a copy inside Library\, then any other existing copy
            others.sort(key=lambda q: (not norm_path(q).startswith(lib_dir_k + os.sep), q.casefold()))
            if others and not in_lib:
                it.existing, it.reason, it.action = others[0], LABEL.get(g.reason, g.reason), USE_EXISTING
            elif g.id in chosen_in_batch and not in_lib:
                it.existing = chosen_in_batch[g.id]
                it.reason = "same song as another selected file"
                it.action = USE_EXISTING
        if it.action == ADD and not in_lib:
            dst = os.path.join(lib_dir, library_relpath(t))
            base, ext = os.path.splitext(dst)
            n = 1
            while norm_path(dst) in taken or os.path.lexists(long_path(dst)):
                n += 1
                dst = f"{base} ({n}){ext}"
            taken.add(norm_path(dst))
            it.dst = dst
            if g:
                chosen_in_batch.setdefault(g.id, dst)
        items.append(it)
    # a duplicate inside the batch points at the dst of the file that is being added
    return items
