"""End-to-end tests of the core against the generated sample library.

    python tools/make_sample.py sample      (once; needs ffmpeg)
    python -m unittest discover -s tests -v
"""
import hashlib
import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
SAMPLE = os.path.join(os.path.dirname(HERE), "sample", "MUSIC")

from musiclib import ops  # noqa: E402
from musiclib.m3u import read_playlist  # noqa: E402
from musiclib.matcher import find_duplicates, load_decisions, save_decisions  # noqa: E402
from musiclib.planner import ConsolidateOptions, build_consolidation_plan  # noqa: E402
from musiclib.playlists import EditablePlaylist, cover_files_for, load_editable, plan_playlist_changes  # noqa: E402
from musiclib.scanner import scan  # noqa: E402
from musiclib.util import APP_DIR_NAME, AUDIO_EXTS, norm_text  # noqa: E402


def snapshot(root):
    """relative path -> sha1 for every file outside the app folder."""
    out = {}
    for dp, dns, fns in os.walk(root):
        dns[:] = [d for d in dns if d != APP_DIR_NAME]
        for fn in fns:
            p = os.path.join(dp, fn)
            with open(p, "rb") as f:
                out[os.path.relpath(p, root)] = hashlib.sha1(f.read()).hexdigest()
    return out


def audio_hashes(root, include_app=True):
    out = []
    for dp, dns, fns in os.walk(root):
        if not include_app:
            dns[:] = [d for d in dns if d != APP_DIR_NAME]
        for fn in fns:
            if os.path.splitext(fn)[1].lower() in AUDIO_EXTS:
                with open(os.path.join(dp, fn), "rb") as f:
                    out.append(hashlib.sha1(f.read()).hexdigest())
    return sorted(out)


@unittest.skipUnless(os.path.isdir(SAMPLE), "run tools/make_sample.py sample first")
class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="musiclib-test-")
        self.root = os.path.join(self.tmp, "MUSIC")
        shutil.copytree(SAMPLE, self.root)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def _groups(self, lib):
        gs = find_duplicates(lib.tracks)
        by = {}
        for g in gs:
            names = sorted({os.path.basename(os.path.dirname(p)) + "/" + os.path.basename(p) for p in g.paths})
            by[tuple(names)] = g
        return gs, by

    # ------------------------------------------------------------------ detection
    def test_scan_layout(self):
        lib = scan(self.root)
        self.assertEqual(len(lib.tracks), 17)
        names = sorted(fp.name for fp in lib.folder_playlists)
        self.assertEqual(names, sorted(["Chill", "Gym Mix", "Road Trip", "Untagged", "سحر السودان"]))
        self.assertEqual(len(lib.playlist_files), 4)
        arabic = next(fp for fp in lib.folder_playlists if fp.name == "سحر السودان")
        self.assertTrue(arabic.m3u and arabic.m3u.endswith("سحر السودان.m3u"))
        pf = next(p for p in lib.playlist_files if p.name == "سحر السودان")
        self.assertEqual(pf.encoding, "cp1256")
        self.assertEqual(pf.missing, [])
        t = next(t for t in lib.tracks.values() if t.title == "الود")
        self.assertEqual(t.artist, "محمد وردي")
        self.assertEqual(t.isrc, "SDXXX2400003")
        self.assertEqual(lib.errors, [])

    def test_duplicate_groups(self):
        lib = scan(self.root)
        gs, by = self._groups(lib)
        self.assertEqual(len(gs), 7, [g.paths for g in gs])
        open_road = next(g for g in gs if any("Open Road" in p for p in g.paths))
        self.assertEqual(len(open_road.paths), 3)               # 2 identical m4a + re-encoded mp3 via ISRC
        self.assertIn("identical", open_road.reasons)
        self.assertIn(open_road.reason, ("isrc", "spotify-id"))  # the re-encoded mp3 joins via its IDs
        slow = next(g for g in gs if any("Slow Morning" in p for p in g.paths))
        self.assertEqual(len(slow.paths), 2)                     # live version (21 s) stays out
        self.assertEqual(slow.reason, "tags")
        self.assertTrue(all(norm_text("Live") not in lib.track(p).album.lower() for p in slow.paths))
        mambo = next(g for g in gs if any("المامبو" in p for p in g.paths))
        self.assertEqual({os.path.splitext(p)[1] for p in mambo.paths}, {".m4a", ".mp3"})
        field = next(g for g in gs if any("Field Recording" in p for p in g.paths))
        self.assertEqual(field.reason, "filename")
        # suggestion prefers the 256k file with cover art
        best = lib.track(open_road.suggested)
        self.assertEqual(best.ext, ".m4a")
        self.assertTrue(best.has_cover)

    def test_arabic_normalisation(self):
        self.assertEqual(norm_text("أَغَانِي"), norm_text("اغاني"))
        self.assertEqual(norm_text("Song (feat. X) - Remastered 2011"), norm_text("song"))

    def test_decisions_persist(self):
        lib = scan(self.root)
        gs = find_duplicates(lib.tracks)
        gs[0].keep = gs[0].paths[-1]
        gs[1].ignored = True
        save_decisions(self.root, gs)
        lib2 = scan(self.root)
        gs2 = find_duplicates(lib2.tracks)
        self.assertEqual(load_decisions(self.root, gs2), 2)
        self.assertEqual(gs2[0].keep, gs[0].paths[-1])
        self.assertTrue(gs2[1].ignored)

    # ------------------------------------------------------------------ consolidation
    def _consolidate(self, move=True):
        lib = scan(self.root)
        gs = find_duplicates(lib.tracks)
        for g in gs:
            g.keep = g.suggested
        plan = build_consolidation_plan(lib, gs, ConsolidateOptions(move_to_library=move))
        self.assertEqual(plan.validate(), [])
        return lib, gs, plan

    def test_dry_run_changes_nothing(self):
        before = snapshot(self.root)
        _, _, plan = self._consolidate()
        text = plan.preview_text()
        self.assertIn("quarantine", text)
        self.assertEqual(snapshot(self.root), before)

    def test_consolidate_apply_and_undo(self):
        before = snapshot(self.root)
        audio_before = audio_hashes(self.root)
        lib, gs, plan = self._consolidate()
        folder_counts = {fp.name: len(fp.tracks) for fp in lib.folder_playlists}
        jid = ops.apply_plan(plan)

        # no audio lost: everything is either in Library or in quarantine
        self.assertEqual(audio_hashes(self.root), audio_before)
        removed = sum(len(g.removed()) for g in gs)
        self.assertEqual(len(audio_hashes(self.root, include_app=False)), 17 - removed)
        self.assertFalse(os.path.exists(os.path.join(self.root, "MUSIC PLAYLISTS FULL")))
        # one playlist per folder, nothing missing, same number of songs as the folder had
        pl_dir = os.path.join(self.root, "Playlists")
        for name, n in folder_counts.items():
            p = os.path.join(pl_dir, name + ".m3u8")
            self.assertTrue(os.path.exists(p), p)
            with open(p, "rb") as f:
                raw = f.read()
            self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
            self.assertNotIn(b"#EXT-X", raw)
            pf = read_playlist(p)
            self.assertEqual(len(pf.entries), n, name)
            self.assertEqual(pf.missing, [], name)
            for e in pf.entries:
                self.assertTrue(os.path.normcase(e.path).startswith(os.path.normcase(os.path.join(self.root, "Library"))))
                self.assertFalse(e.raw.startswith("\\"))
        # order taken from the old m3u (written reversed by the sample generator)
        rt = read_playlist(os.path.join(pl_dir, "Road Trip.m3u8"))
        self.assertIn("Percent Crew", rt.entries[0].path)
        # the '%' playlist has no #EXTM3U header (Jellyfin would URL-decode it)
        def text(n):
            with open(os.path.join(pl_dir, n), encoding="utf-8-sig") as f:
                return f.read()
        self.assertFalse(text("Road Trip.m3u8").startswith("#EXTM3U"))
        self.assertTrue(text("Chill.m3u8").startswith("#EXTM3U"))
        # folder cover became the playlist poster
        self.assertTrue(os.path.exists(os.path.join(pl_dir, "Road Trip-poster.jpg")))
        # Arabic paths survived
        self.assertTrue(os.path.isdir(os.path.join(self.root, "Library", "سيد خليفة", "سحر السودان")))
        # quarantine is visible and ignored by Jellyfin
        q = ops.list_quarantine(self.root)
        self.assertEqual(len([i for i in q if os.path.splitext(i.qpath)[1] in AUDIO_EXTS]), removed)
        ign = os.path.join(self.root, APP_DIR_NAME, ".ignore")
        self.assertTrue(os.path.exists(ign) and os.path.getsize(ign) == 0)
        # rescan: no duplicates any more
        lib2 = scan(self.root)
        self.assertEqual([g for g in find_duplicates(lib2.tracks) if g.reason != "filename"], [])

        problems = ops.undo_journal(self.root, jid)
        self.assertEqual(problems, [])
        self.assertEqual(snapshot(self.root), before)

    def test_keep_in_place_mode(self):
        lib, gs, plan = self._consolidate(move=False)
        self.assertNotIn("consolidate", plan.counts())
        ops.apply_plan(plan)
        for fp in lib.folder_playlists:
            pf = read_playlist(os.path.join(self.root, "Playlists", fp.name + ".m3u8"))
            self.assertEqual(len(pf.entries), len(fp.tracks))
            self.assertEqual(pf.missing, [])

    def test_restore_and_empty_quarantine(self):
        _, gs, plan = self._consolidate()
        ops.apply_plan(plan)
        items = [i for i in ops.list_quarantine(self.root) if i.qpath.endswith(".mp3")]
        self.assertTrue(items)
        rp = ops.restore_plan(self.root, items[:1])
        self.assertEqual(rp.validate(), [])
        ops.apply_plan(rp)
        self.assertTrue(os.path.exists(rp.ops[0].dst))
        rest = ops.list_quarantine(self.root)
        self.assertEqual(ops.empty_quarantine(self.root, rest[:1], to_recycle_bin=False), [])
        self.assertEqual(len(ops.list_quarantine(self.root)), len(rest) - 1)

    def test_never_overwrites(self):
        p = ops.Plan("t", self.root)
        a = os.path.join(self.root, "MUSIC PLAYLISTS FULL", "Chill.m3u")
        b = os.path.join(self.root, "MUSIC PLAYLISTS FULL", "Road Trip.m3u")
        p.move(a, b, "test")
        self.assertTrue(p.validate())
        with self.assertRaises(ops.ApplyError):
            ops.apply_plan(p)
        p2 = ops.Plan("t", self.root)
        p2.write(b, b"x", "test")
        self.assertTrue(p2.validate())

    # ------------------------------------------------------------------ playlist editing
    def test_playlist_editing(self):
        _, _, plan = self._consolidate()
        ops.apply_plan(plan)
        before = snapshot(self.root)
        pl_dir = os.path.join(self.root, "Playlists")
        lib = scan(self.root)
        chill = load_editable(os.path.join(pl_dir, "Chill.m3u8"))
        chill.entries.reverse()                     # reorder
        chill.entries.pop()                         # remove one
        chill.name = "Chill Out"                    # rename
        chill.new_cover = (b"\xff\xd8fakejpeg", ".jpg")
        gym = load_editable(os.path.join(pl_dir, "Gym Mix.m3u8"))
        gym.deleted = True
        road = load_editable(os.path.join(pl_dir, "Road Trip.m3u8"))
        road.name = "Road Trip 2026"                # rename only: cover must follow
        new = EditablePlaylist(name="ليلة سودانية", path=None, original_name="")
        new.entries = [t.path for t in lib.tracks.values() if t.album == "سحر السودان"]
        info = lambda p: (lib.track(p).duration, lib.track(p).title) if lib.track(p) else None
        plan2 = plan_playlist_changes(self.root, [chill, gym, road, new], pl_dir, info)
        self.assertEqual(plan2.validate(), [])
        jid = ops.apply_plan(plan2)
        self.assertFalse(os.path.exists(os.path.join(pl_dir, "Chill.m3u8")))
        co = read_playlist(os.path.join(pl_dir, "Chill Out.m3u8"))
        self.assertEqual(len(co.entries), len(chill.original_entries) - 1)
        self.assertEqual(co.entries[0].path, chill.original_entries[-1])
        self.assertEqual(cover_files_for(os.path.join(pl_dir, "Chill Out.m3u8")),
                         [os.path.join(pl_dir, "Chill Out-poster.jpg")])
        self.assertFalse(os.path.exists(os.path.join(pl_dir, "Gym Mix.m3u8")))
        self.assertTrue(os.path.exists(os.path.join(pl_dir, "Road Trip 2026-poster.jpg")))
        self.assertTrue(os.path.exists(os.path.join(pl_dir, "Road Trip 2026.m3u8")))
        nn = read_playlist(os.path.join(pl_dir, "ليلة سودانية.m3u8"))
        self.assertEqual(len(nn.entries), 2)
        self.assertEqual(nn.missing, [])
        self.assertEqual(ops.undo_journal(self.root, jid), [])
        self.assertEqual(snapshot(self.root), before)

    # ------------------------------------------------------------------ adding new downloads
    def _downloads(self):
        """A Downloads folder outside the library: one brand-new song (twice) and one re-download."""
        from mutagen.mp4 import MP4
        dl = os.path.join(self.tmp, "Downloads", "Spotify")
        os.makedirs(dl)
        src = os.path.join(SAMPLE, "MUSIC PLAYLISTS FULL", "Road Trip", "The Example Band - Open Road.m4a")
        fresh = os.path.join(dl, "عقد الجلاد - نور.m4a")
        shutil.copy2(src, fresh)
        f = MP4(fresh)
        f["\xa9ART"] = "عقد الجلاد"; f["aART"] = "عقد الجلاد"; f["\xa9nam"] = "نور"; f["\xa9alb"] = "حنين"
        f.pop("----:com.apple.iTunes:ISRC", None); f.pop("\xa9cmt", None)
        f.save()
        again = os.path.join(self.tmp, "Downloads", "عقد الجلاد - نور.m4a")      # same new song, other folder
        shutil.copy2(fresh, again)
        redl = os.path.join(dl, "The Example Band - Open Road.m4a")              # already in the library
        shutil.copy2(src, redl)
        return dl, fresh, again, redl

    def test_import_new_downloads(self):
        from musiclib.importer import ADD, USE_EXISTING, analyse_imports
        _, _, plan = self._consolidate()
        ops.apply_plan(plan)
        dl, fresh, again, redl = self._downloads()
        before = snapshot(self.tmp)
        lib = scan(self.root)
        items = {os.path.normcase(i.src): i for i in analyse_imports(lib, [dl, again])}
        self.assertEqual(len(items), 3)
        new = items[os.path.normcase(fresh)]
        self.assertEqual(new.action, ADD)
        self.assertEqual(os.path.relpath(new.dst, self.root), os.path.join("Library", "عقد الجلاد", "حنين", "01 - نور.m4a"))
        dup = items[os.path.normcase(redl)]
        self.assertEqual(dup.action, USE_EXISTING)
        self.assertTrue(dup.existing.startswith(os.path.join(self.root, "Library")))
        twin = items[os.path.normcase(again)]
        self.assertEqual(twin.action, USE_EXISTING)
        self.assertEqual(twin.existing, new.dst)

        chill = load_editable(os.path.join(self.root, "Playlists", "Chill.m3u8"))
        n0 = len(chill.entries)
        for it in items.values():
            if it.final_path not in chill.entries:
                chill.entries.append(it.final_path)
        tracks = {os.path.normcase(new.dst): new.track}
        info = lambda p: ((lambda t: (t.duration, t.title) if t else None)(lib.track(p) or tracks.get(os.path.normcase(p))))
        plan2 = plan_playlist_changes(self.root, [chill], os.path.join(self.root, "Playlists"), info,
                                      imports=list(items.values()))
        self.assertEqual(plan2.validate(), [])
        self.assertEqual(plan2.counts().get("import"), 1)
        self.assertEqual(plan2.counts().get("quarantine"), 3)   # 2 duplicate downloads + old playlist backup
        jid = ops.apply_plan(plan2)
        self.assertTrue(os.path.exists(new.dst))
        self.assertFalse(os.path.exists(fresh) or os.path.exists(redl) or os.path.exists(again))
        pf = read_playlist(os.path.join(self.root, "Playlists", "Chill.m3u8"))
        self.assertEqual(pf.missing, [])
        self.assertEqual(len(pf.entries), n0 + 1)                # new song once; Open Road was already in Chill
        with open(os.path.join(self.root, "Playlists", "Chill.m3u8"), encoding="utf-8-sig") as f:
            self.assertIn("نور", f.read())
        lib2 = scan(self.root)
        self.assertEqual(find_duplicates(lib2.tracks), [])
        self.assertEqual(ops.undo_journal(self.root, jid), [])
        self.assertEqual(snapshot(self.tmp), before)
        self.assertFalse(os.path.exists(os.path.join(self.root, "Library", "عقد الجلاد")))

    def test_import_dropped_if_removed_before_save(self):
        from musiclib.importer import analyse_imports
        _, _, plan = self._consolidate()
        ops.apply_plan(plan)
        dl, fresh, *_ = self._downloads()
        lib = scan(self.root)
        items = analyse_imports(lib, [fresh])
        # proposing the same file again reuses the pending destination
        again = analyse_imports(lib, [fresh], pending={fresh: items[0].dst}, reserved={items[0].dst})
        self.assertEqual(again[0].dst, items[0].dst)
        chill = load_editable(os.path.join(self.root, "Playlists", "Chill.m3u8"))
        chill.entries.append(items[0].final_path)
        chill.entries.pop()                                       # user removed it again
        chill.entries.reverse()
        p = plan_playlist_changes(self.root, [chill], os.path.join(self.root, "Playlists"), None, imports=items)
        self.assertNotIn("import", p.counts())
        ops.apply_plan(p)
        self.assertTrue(os.path.exists(fresh))


if __name__ == "__main__":
    unittest.main()
