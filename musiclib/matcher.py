"""Group likely-duplicate tracks.

Rules (any one links two files, then groups are the connected components):
  1. identical bytes (SHA-1)                          -> "identical"
  2. same Spotify track ID, durations within tolerance -> "spotify-id"
     same YouTube video ID (songs this app downloaded)   -> "youtube-id"
  3. same ISRC, durations within tolerance             -> "isrc"
  4. same normalised (primary artist, title), durations within tolerance -> "tags"
  5. no usable title tag: same normalised file name (minus track number), durations within tolerance -> "filename"
The weakest rule used inside a group is the group's confidence.
"""
from __future__ import annotations

import json
import os
from collections import defaultdict
from dataclasses import dataclass, field

from .tags import Track
from .util import norm_path, norm_text, primary_artist, title_from_filename

STRENGTH = {"identical": 4, "spotify-id": 3, "youtube-id": 3, "isrc": 3, "tags": 2, "filename": 1}
LABEL = {
    "identical": "Identical files (same bytes)",
    "spotify-id": "Same Spotify track ID",
    "youtube-id": "Same YouTube video or SoundCloud track",
    "isrc": "Same ISRC",
    "tags": "Same artist + title, similar length",
    "filename": "Same file name, similar length (no tags)",
}


@dataclass
class DupGroup:
    id: str
    paths: list[str]
    reason: str                       # weakest rule that linked the group
    reasons: set[str] = field(default_factory=set)
    keep: str | None = None           # path chosen by the user (None = undecided)
    suggested: str | None = None
    ignored: bool = False             # user says "not duplicates"

    @property
    def decided(self) -> bool:
        return self.ignored or self.keep is not None

    def removed(self) -> list[str]:
        if self.ignored or self.keep is None:
            return []
        k = norm_path(self.keep)
        return [p for p in self.paths if norm_path(p) != k]


class _UF:
    def __init__(self):
        self.parent: dict[str, str] = {}
        self.how: dict[tuple[str, str], set[str]] = {}     # every rule that matched a pair
        self.merges: list[tuple[str, str, str]] = []        # unions that joined two components

    def find(self, x):
        self.parent.setdefault(x, x)
        while self.parent[x] != x:
            self.parent[x] = self.parent[self.parent[x]]
            x = self.parent[x]
        return x

    def union(self, a, b, reason):
        ra, rb = self.find(a), self.find(b)
        self.how.setdefault((a, b), set()).add(reason)
        if ra != rb:
            self.parent[ra] = rb
            self.merges.append((a, b, reason))


def _key_tags(t: Track) -> str | None:
    if not t.title:
        return None
    a = norm_text(primary_artist(t.artist or t.albumartist))
    ti = norm_text(t.title)
    return f"{a}\x1f{ti}" if ti else None


def _key_filename(t: Track) -> str | None:
    stem = os.path.splitext(t.name)[0]
    a, ti = title_from_filename(stem)
    k = norm_text(f"{a} {ti}")
    return k or None


def _link_by_duration(uf: _UF, tracks: list[Track], tol: float, reason: str):
    ts = sorted(tracks, key=lambda t: t.duration or 0)
    for i in range(len(ts)):
        for j in range(i + 1, len(ts)):
            a, b = ts[i], ts[j]
            if not a.duration or not b.duration:
                # unknown length: only link if everything else matched strongly
                if reason in ("spotify-id", "youtube-id", "isrc"):
                    uf.union(norm_path(a.path), norm_path(b.path), reason)
                continue
            if b.duration - a.duration > tol:
                break
            uf.union(norm_path(a.path), norm_path(b.path), reason)


def suggest_keep(tracks: list[Track]) -> Track:
    """Best copy: highest bitrate, then has cover, then more tags, then larger, then shortest path."""
    def score(t: Track):
        tag_count = sum(bool(x) for x in (t.artist, t.title, t.album, t.isrc, t.track_no))
        # equal quality: prefer the copy already in Library\ (it is in playlists already), then shorter paths
        in_library = (os.sep + "library" + os.sep) in t.path.casefold()
        return (-(t.bitrate or 0), not t.has_cover, -tag_count, -t.size, not in_library, len(t.path),
                t.path.casefold())
    return sorted(tracks, key=score)[0]


def find_duplicates(tracks: dict[str, Track], tolerance: float = 2.0) -> list[DupGroup]:
    uf = _UF()
    for k in tracks:
        uf.find(k)
    buckets: dict[str, dict[str, list[Track]]] = defaultdict(lambda: defaultdict(list))
    for t in tracks.values():
        if t.sha1:
            buckets["identical"][f"{t.size}:{t.sha1}"].append(t)
        if t.spotify_id:
            buckets["spotify-id"][t.spotify_id].append(t)
        if t.youtube_id:
            buckets["youtube-id"][t.youtube_id].append(t)
        if t.isrc:
            buckets["isrc"][t.isrc].append(t)
        kt = _key_tags(t)
        if kt:
            buckets["tags"][kt].append(t)
        elif (kf := _key_filename(t)):
            buckets["filename"][kf].append(t)
    # strongest evidence first, so a group's confidence reflects the links it really needs
    for reason in sorted(buckets, key=lambda r: -STRENGTH[r]):
        for ts in buckets[reason].values():
            if len(ts) < 2:
                continue
            if reason == "identical":
                for t in ts[1:]:
                    uf.union(norm_path(ts[0].path), norm_path(t.path), reason)
            else:
                _link_by_duration(uf, ts, tolerance, reason)

    comps: dict[str, list[str]] = defaultdict(list)
    for k in tracks:
        comps[uf.find(k)].append(k)
    out: list[DupGroup] = []
    for members in comps.values():
        if len(members) < 2:
            continue
        mset = set(members)
        reasons = {r for (a, b), rs in uf.how.items() if a in mset for r in rs}
        needed = {r for a, b, r in uf.merges if a in mset}
        weakest = min(needed, key=lambda r: STRENGTH[r]) if needed else "tags"
        ts = [tracks[m] for m in members]
        ts.sort(key=lambda t: t.path.casefold())
        best = suggest_keep(ts)
        gid = norm_path(ts[0].path)
        out.append(DupGroup(id=gid, paths=[t.path for t in ts], reason=weakest,
                            reasons=reasons, suggested=best.path))
    def sort_key(g: DupGroup):
        t = tracks[norm_path(g.paths[0])]
        return (norm_text(t.display_artist), norm_text(t.title or t.name))
    out.sort(key=sort_key)
    return out


# ---------------------------------------------------------------- decisions persistence
def decisions_path(root: str) -> str:
    from .util import APP_DIR_NAME
    return os.path.join(root, APP_DIR_NAME, "decisions.json")


def save_decisions(root: str, groups: list[DupGroup]) -> None:
    from .ops import ensure_app_dir
    ensure_app_dir(root)
    data = {}
    for g in groups:
        if g.decided:
            data[g.id] = {
                "keep": os.path.relpath(g.keep, root) if g.keep else None,
                "ignored": g.ignored,
                "members": sorted(os.path.relpath(p, root) for p in g.paths),
            }
    tmp = decisions_path(root) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, decisions_path(root))


def load_decisions(root: str, groups: list[DupGroup]) -> int:
    """Re-apply saved decisions to groups whose keep-file still exists in the group. Returns count."""
    try:
        with open(decisions_path(root), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return 0
    n = 0
    by_member: dict[str, dict] = {}
    for d in data.values():
        for m in d.get("members", []):
            by_member[norm_path(os.path.join(root, m))] = d
    for g in groups:
        d = data.get(g.id) or next((by_member[norm_path(p)] for p in g.paths if norm_path(p) in by_member), None)
        if not d:
            continue
        if d.get("ignored"):
            g.ignored = True
            n += 1
        elif d.get("keep"):
            kp = norm_path(os.path.join(root, d["keep"]))
            for p in g.paths:
                if norm_path(p) == kp:
                    g.keep = p
                    n += 1
                    break
    return n
