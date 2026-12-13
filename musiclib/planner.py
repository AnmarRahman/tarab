"""Build the consolidation plan: one copy per song, playlists as .m3u8 files."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

from .m3u import read_playlist, render_playlist
from .matcher import DupGroup
from .ops import Plan
from .playlists import cover_files_for, poster_path_for
from .scanner import FolderPlaylist, Library
from .tags import Track
from .util import IMAGE_EXTS, long_path, norm_path, safe_name


@dataclass
class ConsolidateOptions:
    move_to_library: bool = True               # False = keep chosen files where they are
    library_dir: str = "Library"               # relative to root
    playlists_dir: str = "Playlists"           # relative to root
    folders: list[str] | None = None           # folder playlists to convert (None = all)
    retire_old_m3u: bool = True                # quarantine the old .m3u that described a converted folder
    remove_empty_folders: bool = True
    copy_folder_cover: bool = True             # cover.jpg/folder.jpg in a playlist folder -> playlist poster
    tidy_stray_playlists: bool = True          # move playlist files found outside Playlists\ into it


def library_relpath(t: Track) -> str:
    artist = t.albumartist or t.artist or "Unknown Artist"
    album = t.album or "Unknown Album"
    stem = os.path.splitext(t.name)[0]
    title = t.title or stem
    fname = f"{t.track_no:02d} - {title}" if t.track_no else title
    if t.disc_no and t.disc_no > 1 and t.track_no:
        fname = f"{t.disc_no}-{fname}"
    return os.path.join(safe_name(artist, 60, "Unknown Artist"), safe_name(album, 60, "Unknown Album"),
                        safe_name(fname, 90, stem) + t.ext)


def _entry_title(t: Track | None, path: str) -> str:
    if t and t.title:
        return f"{t.display_artist} - {t.title}" if t.display_artist else t.title
    return os.path.splitext(os.path.basename(path))[0]


def _unique(path: str, taken: set[str]) -> str:
    base, ext = os.path.splitext(path)
    n, cand = 1, path
    while norm_path(cand) in taken or os.path.lexists(long_path(cand)):
        n += 1
        cand = f"{base} ({n}){ext}"
    return cand


def folder_playlist_order(lib: Library, fp: FolderPlaylist) -> list[str]:
    """Songs of a folder playlist, in the order of its old .m3u if there is one."""
    order: list[str] = []
    seen: set[str] = set()
    if fp.m3u:
        try:
            for e in read_playlist(fp.m3u).entries:
                t = lib.track(e.path)
                if t and norm_path(t.path) not in seen:
                    order.append(t.path); seen.add(norm_path(t.path))
        except OSError:
            pass
    for p in fp.tracks:
        if norm_path(p) not in seen:
            order.append(p); seen.add(norm_path(p))
    return order


def build_consolidation_plan(lib: Library, groups: list[DupGroup], opt: ConsolidateOptions) -> Plan:
    root = lib.root
    plan = Plan(title="Consolidate library", root=root)
    lib_dir = os.path.join(root, opt.library_dir)
    pl_dir = os.path.join(root, opt.playlists_dir)

    selected = [fp for fp in lib.folder_playlists
                if opt.folders is None or fp.folder in opt.folders or fp.name in opt.folders]
    undecided = [g for g in groups if not g.decided]
    if undecided:
        plan.warnings.append(f"{len(undecided)} duplicate group(s) are undecided: all their copies are kept.")

    # 1. duplicates -> kept copy
    canonical: dict[str, str] = {}
    for g in groups:
        for p in g.removed():
            canonical[norm_path(p)] = g.keep
    for g in groups:
        for p in g.removed():
            plan.quarantine(p, note=f"duplicate of {os.path.relpath(g.keep, root)}")

    # 2. final location of each kept file
    final: dict[str, str] = {}
    taken: set[str] = set()
    moving_out: set[str] = set()
    if opt.move_to_library:
        for fp in selected:
            for p in fp.tracks:
                k = norm_path(p)
                if k in canonical or k in final:
                    continue
                t = lib.track(p)
                dst = _unique(os.path.join(lib_dir, library_relpath(t)), taken)
                taken.add(norm_path(dst))
                final[k] = dst
                plan.move(p, dst, "consolidate", note=f"from playlist folder '{fp.name}'")
                moving_out.add(k)
        # kept copies of duplicates that live outside the selected folders stay where they are

    def where(path: str) -> str:
        k = norm_path(path)
        if k in canonical:
            k = norm_path(canonical[k])
            path = canonical[norm_path(path)]
        return final.get(k, path)

    # 3-4. playlist files. Every playlist ends up as Playlists\<name>.m3u8. A playlist that is already
    # there is never replaced: new songs are added to it (and its old version is kept in quarantine).
    outputs: dict[str, dict] = {}
    retired: set[str] = set()
    stray_folders: set[str] = set()

    def out_for(target: str) -> dict:
        k = norm_path(target)
        if k not in outputs:
            o = {"path": target, "items": [], "keys": set(), "existed": os.path.lexists(long_path(target)),
                 "added": 0, "sources": []}
            outputs[k] = o
            if o["existed"]:
                try:
                    for e in read_playlist(target).entries:
                        t = lib.track(e.path)
                        _add(o, where(e.path), e.duration or (t.duration if t else 0),
                             e.title or _entry_title(t, e.path), count=False)
                except OSError as e:
                    plan.warnings.append(f"Couldn't read {target}: {e}")
        return outputs[k]

    def _add(o: dict, path: str, dur: float, title: str, count: bool = True):
        fk = norm_path(path)
        if fk in o["keys"]:
            return
        o["keys"].add(fk)
        o["items"].append((path, dur, title))
        if count:
            o["added"] += 1

    # 3. the converted folders
    for fp in selected:
        target = os.path.join(pl_dir, safe_name(fp.name, 100, "Playlist") + ".m3u8")
        o = out_for(target)
        o["sources"].append(f"folder '{fp.name}'")
        for p in folder_playlist_order(lib, fp):
            t = lib.track(where(p)) or lib.track(p)
            _add(o, where(p), t.duration if t else 0, _entry_title(t, p))
        if opt.copy_folder_cover:
            img = _folder_cover(fp.folder)
            if img and os.path.getsize(long_path(img)) > 0 and not cover_files_for(target):
                poster = poster_path_for(target, os.path.splitext(img)[1].lower())
                if not os.path.lexists(long_path(poster)) and not any(
                        norm_path(x.dst) == norm_path(poster) for x in plan.ops):
                    plan.move(img, poster, "cover", note=f"cover image found in folder '{fp.name}'")
        if opt.retire_old_m3u and fp.m3u and norm_path(fp.m3u) != norm_path(target):
            retired.add(norm_path(fp.m3u))
            plan.quarantine(fp.m3u, note=f"replaced by {os.path.relpath(target, root)}")
            m3u_dir = os.path.dirname(fp.m3u)
            if norm_path(m3u_dir) not in (norm_path(root), norm_path(pl_dir)):
                stray_folders.add(m3u_dir)

    # 4. the other playlist files: those outside Playlists\ are moved in (merged with a playlist of the
    #    same name); those inside that point at moved/removed songs are rewritten
    changed = set(canonical) | set(final)
    for pf in lib.playlist_files:
        k = norm_path(pf.path)
        if k in retired or k in outputs:
            continue
        outside = norm_path(os.path.dirname(pf.path)) != norm_path(pl_dir)
        if outside and opt.tidy_stray_playlists:
            target = os.path.join(pl_dir, safe_name(pf.name, 100, "Playlist") + ".m3u8")
            note = f"moved into {os.path.relpath(target, root)}"
            if os.path.dirname(pf.path) != root:
                stray_folders.add(os.path.dirname(pf.path))
        elif any(norm_path(e.path) in changed for e in pf.entries):
            target = os.path.splitext(pf.path)[0] + ".m3u8"
            note = "backup before rewriting with new song locations"
        else:
            continue
        o = out_for(target)
        o["sources"].append(f"playlist file {os.path.relpath(pf.path, root)}")
        for e in pf.entries:
            t = lib.track(e.path)
            _add(o, where(e.path), e.duration or (t.duration if t else 0), e.title or _entry_title(t, e.path))
        if norm_path(target) != k:
            plan.quarantine(pf.path, note=note)
            for c in cover_files_for(pf.path):
                poster = poster_path_for(target, os.path.splitext(c)[1].lower())
                if not cover_files_for(target) and not os.path.lexists(long_path(poster)) and not any(
                        norm_path(x.dst) == norm_path(poster) for x in plan.ops):
                    plan.move(c, poster, "cover", note="playlist cover follows its playlist")
                else:
                    plan.quarantine(c, note="cover of a merged playlist")

    for o in outputs.values():
        target = o["path"]
        if o["existed"]:
            plan.quarantine(target, note="previous version (backup)")
        src = ", ".join(o["sources"])
        if o["existed"]:
            note = f"existing playlist kept, {o['added']} song(s) added from {src}; {len(o['items'])} songs"
        else:
            note = f"{len(o['items'])} songs from {src}"
        plan.write(target, render_playlist(target, o["items"]), "playlist", note=note)

    # 5. empty folders left behind
    if opt.remove_empty_folders:
        leaving = {norm_path(o.src) for o in plan.ops if o.kind == "move"}
        writing = {norm_path(o.dst) for o in plan.ops if o.kind == "write"}
        candidates = sorted({fp.folder for fp in selected} | stray_folders, key=lambda d: -len(d))
        parents = set()
        for d in candidates:
            parents.add(os.path.dirname(d))
        emptied: set[str] = set()
        for d in sorted(set(candidates) | parents, key=lambda d: -len(d)):
            nd = norm_path(d)
            if nd == norm_path(root) or not nd.startswith(norm_path(root)) or not os.path.isdir(d) \
                    or nd == norm_path(pl_dir) or nd == norm_path(lib_dir):
                continue
            remaining = []
            for e in os.scandir(long_path(d)):
                full = os.path.join(d, e.name)
                if norm_path(full) in leaving or norm_path(full) in emptied:
                    continue
                remaining.append(e.name)
            if any(norm_path(w).startswith(nd + os.sep) for w in writing):
                continue
            if remaining:
                if d in candidates:
                    plan.warnings.append(f"Folder kept because it still holds other files: {d} "
                                         f"({', '.join(remaining[:3])}{'...' if len(remaining) > 3 else ''})")
                continue
            plan.ops.append(_rmdir(d))
            emptied.add(nd)
    return plan


def _rmdir(d: str):
    from .ops import Op
    return Op("rmdir", dst=d, category="cleanup", note="empty after consolidation")


def _folder_cover(folder: str) -> str | None:
    try:
        names = os.listdir(long_path(folder))
    except OSError:
        return None
    prefs = ["cover", "folder", "front", "poster", "playlist"]
    imgs = [n for n in names if os.path.splitext(n)[1].lower() in IMAGE_EXTS]
    for p in prefs:
        for n in imgs:
            if os.path.splitext(n)[0].lower() == p:
                return os.path.join(folder, n)
    return os.path.join(folder, imgs[0]) if len(imgs) == 1 else None
