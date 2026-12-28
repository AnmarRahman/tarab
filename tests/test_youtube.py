"""YouTube links, the add-from-link service and the Discord bot's wiring (no network: yt-dlp is faked)."""
import asyncio
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
SAMPLE = os.path.join(os.path.dirname(HERE), "sample", "MUSIC")

from musiclib import downloader as dl  # noqa: E402
from musiclib import ops  # noqa: E402
from musiclib.m3u import read_playlist  # noqa: E402
from musiclib.matcher import find_duplicates  # noqa: E402
from musiclib.planner import ConsolidateOptions, build_consolidation_plan  # noqa: E402
from musiclib.playlists import load_editable, plan_playlist_changes  # noqa: E402
from musiclib.scanner import scan  # noqa: E402
from musiclib.service import MusicService  # noqa: E402
from test_core import snapshot  # noqa: E402

OPEN_ROAD = os.path.join(SAMPLE, "MUSIC PLAYLISTS FULL", "Road Trip", "The Example Band - Open Road.m4a")


class LinkTests(unittest.TestCase):
    def test_parse_link(self):
        L = dl.parse_link("https://youtu.be/jNQXAC9IVRw?si=xyz")
        self.assertEqual((L.kind, L.video_id, L.url), ("video", "jNQXAC9IVRw",
                                                        "https://www.youtube.com/watch?v=jNQXAC9IVRw"))
        L = dl.parse_link("https://music.youtube.com/watch?v=jNQXAC9IVRw&list=RDAMVMx Gym Mix")
        self.assertEqual((L.kind, L.url, L.rest), ("video", "https://music.youtube.com/watch?v=jNQXAC9IVRw", "Gym Mix"))
        L = dl.parse_link("<https://www.youtube.com/playlist?list=PLabc>")
        self.assertEqual((L.kind, L.url), ("playlist", "https://www.youtube.com/playlist?list=PLabc"))
        self.assertEqual(dl.parse_link("https://m.youtube.com/shorts/jNQXAC9IVRw").video_id, "jNQXAC9IVRw")
        self.assertEqual(dl.parse_link("https://music.youtube.com/browse/MPREb_abc").kind, "playlist")
        for bad in ["https://open.spotify.com/track/1A2b3C4d5E6f7G8h9I0jK1", "https://evil.com/watch?v=jNQXAC9IVRw",
                    "https://youtube.com.evil.com/watch?v=jNQXAC9IVRw", "no link here", "https://www.youtube.com/@chan"]:
            self.assertIsNone(dl.parse_link(bad), bad)

    def test_clean_metadata(self):
        m = dl.clean_metadata({"id": "abcdefghijk", "title": "Nour", "track": "نور", "artists": ["عقد الجلاد", "X"],
                               "album": "حنين", "track_number": 3, "release_year": 2001})
        self.assertEqual((m["title"], m["artist"], m["albumartist"], m["album"], m["track_no"], m["year"]),
                         ("نور", "عقد الجلاد, X", "عقد الجلاد", "حنين", 3, "2001"))
        m = dl.clean_metadata({"id": "abcdefghijk", "title": "Nova Lights - Midnight Drive (Official Music Video)",
                               "channel": "NovaLightsVEVO", "upload_date": "20240102"})
        self.assertEqual((m["artist"], m["title"], m["album"], m["track_no"], m["year"]),
                         ("Nova Lights", "Midnight Drive", "Midnight Drive", 0, "2024"))
        m = dl.clean_metadata({"id": "abcdefghijk", "title": "الود", "channel": "محمد وردي - Topic"})
        self.assertEqual((m["artist"], m["title"]), ("محمد وردي", "الود"))
        self.assertEqual(m["url"], "https://www.youtube.com/watch?v=abcdefghijk")


@unittest.skipUnless(os.path.isfile(OPEN_ROAD), "run tools/make_sample.py sample first")
class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="musiclib-yt-")
        self.root = os.path.join(self.tmp, "MUSIC")
        shutil.copytree(SAMPLE, self.root)
        lib = scan(self.root)
        gs = find_duplicates(lib.tracks)
        for g in gs:
            g.keep = g.suggested
        ops.apply_plan(build_consolidation_plan(lib, gs, ConsolidateOptions()))
        self.fake_videos = {}   # video id -> metadata dict for the fake download

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    # fakes for yt-dlp ----------------------------------------------------------
    def _probe(self, link, tools, timeout=120):
        if link.kind == "playlist":
            return dl.Probe("My playlist", "playlist", [dl.Entry(i, m["title"], m.get("artist", ""), 6, f"https://www.youtube.com/watch?v={i}")
                                                         for i, m in self.fake_videos.items()])
        m = self.fake_videos[link.video_id]
        return dl.Probe(m["title"], "video", [dl.Entry(link.video_id, m["title"], m.get("artist", ""), 6, link.url)])

    def _download(self, urls, out_dir, tools, progress=None, timeout=3600):
        os.makedirs(out_dir, exist_ok=True)
        files = []
        for u in urls:
            vid = u.rsplit("=", 1)[1]
            p = os.path.join(out_dir, vid + ".m4a")
            shutil.copy2(OPEN_ROAD, p)
            from mutagen.mp4 import MP4
            f = MP4(p)
            for k in ("----:com.apple.iTunes:ISRC", "\xa9cmt", "aART", "trkn"):
                f.pop(k, None)
            f.save()
            meta = dl.clean_metadata(dict(self.fake_videos[vid], id=vid))
            dl.tag_file(p, meta)
            files.append(dl.Downloaded(p, vid, meta))
            if progress:
                progress(f"Downloaded {len(files)} of {len(urls)}")
        return files, []

    def _svc(self):
        svc = MusicService(self.root)
        tools = dl.Tools("yt-dlp.exe", "ffmpeg.exe", "deno", "deno.exe")
        p = [mock.patch.object(dl, "probe", self._probe), mock.patch.object(dl, "download", self._download),
             mock.patch.object(MusicService, "tools", lambda s: tools)]
        for x in p:
            x.start(); self.addCleanup(x.stop)
        return svc

    # ---------------------------------------------------------------------------
    def test_add_new_song_to_playlist_then_undo(self):
        self.fake_videos = {"AAAAAAAAAAA": {"title": "نور", "track": "نور", "artists": ["عقد الجلاد"], "album": "حنين"}}
        svc = self._svc()
        before = snapshot(self.tmp)
        ref, _ = svc.find_playlist("gym mix")            # case-insensitive
        self.assertEqual(ref.name, "Gym Mix")
        prop = svc.prepare("https://music.youtube.com/watch?v=AAAAAAAAAAA", ref)
        self.assertEqual(prop.n_new, 1)
        self.assertTrue(os.path.isdir(prop.staging))
        self.assertIn(os.sep + ".musiclib" + os.sep + "incoming" + os.sep, prop.staging)
        text = "\n".join(svc.describe(prop))
        self.assertIn("نور", text)
        self.assertIn("added to the end of **Gym Mix**", svc.playlist_effect(prop))
        n0 = len(read_playlist(ref.path).entries)
        jid, plan = svc.apply(prop.id)
        self.assertTrue(jid)
        self.assertEqual(plan.source, "discord")
        dst = os.path.join(self.root, "Library", "عقد الجلاد", "حنين", "نور.m4a")
        self.assertTrue(os.path.exists(dst))
        self.assertFalse(os.path.exists(prop.staging))
        pf = read_playlist(os.path.join(self.root, "Playlists", "Gym Mix.m3u8"))
        self.assertEqual(len(pf.entries), n0 + 1)
        self.assertEqual(os.path.normcase(pf.entries[-1].path), os.path.normcase(dst))
        self.assertEqual(pf.missing, [])
        # the bot can see its own batch and undo it
        self.assertEqual(svc.last_batch()["id"], jid)
        self.assertEqual(svc.undo(jid), [])
        after = {k: v for k, v in snapshot(self.tmp).items() if ".musiclib" not in k}
        self.assertEqual(after, {k: v for k, v in before.items() if ".musiclib" not in k})

    def test_song_already_in_library(self):
        self.fake_videos = {"BBBBBBBBBBB": {"title": "Open Road", "artist": "The Example Band"}}
        svc = self._svc()
        ref, _ = svc.find_playlist("سحر السودان")
        prop = svc.prepare("https://youtu.be/BBBBBBBBBBB", ref)
        self.assertEqual(prop.n_new, 0)
        self.assertEqual(prop.items[0].action, "existing")
        existing = prop.items[0].existing
        self.assertTrue(existing.startswith(os.path.join(self.root, "Library")))
        jid, plan = svc.apply(prop.id)
        self.assertEqual(plan.counts().get("import", 0), 0)
        pf = read_playlist(ref.path.replace(".m3u", ".m3u8") if ref.path.endswith(".m3u") else ref.path)
        self.assertEqual(os.path.normcase(pf.entries[-1].path), os.path.normcase(existing))
        self.assertEqual(find_duplicates(scan(self.root).tracks), [])

    def test_same_video_not_downloaded_twice_and_new_playlist(self):
        self.fake_videos = {"CCCCCCCCCCC": {"title": "Brand New", "artist": "Somebody"}}
        svc = self._svc()
        prop = svc.prepare("https://www.youtube.com/watch?v=CCCCCCCCCCC", None)   # library only
        svc.apply(prop.id)
        # second time: recognised by the YouTube id in the comment tag, nothing downloaded
        with mock.patch.object(dl, "download", side_effect=AssertionError("must not download")):
            prop2 = svc.prepare("https://youtu.be/CCCCCCCCCCC", svc.new_playlist_ref("Fresh Finds"))
        self.assertEqual(len(prop2.have), 1)
        self.assertIn("new playlist", svc.playlist_effect(prop2).lower())
        jid, plan = svc.apply(prop2.id)
        pf = read_playlist(os.path.join(self.root, "Playlists", "Fresh Finds.m3u8"))
        self.assertEqual(len(pf.entries), 1)

    def test_cancel_throws_download_away(self):
        self.fake_videos = {"DDDDDDDDDDD": {"title": "Nope", "artist": "Nobody"}}
        svc = self._svc()
        before = snapshot(self.root)
        prop = svc.prepare("https://youtu.be/DDDDDDDDDDD", None)
        svc.cancel(prop.id)
        self.assertFalse(os.path.exists(prop.staging))
        self.assertEqual(snapshot(self.root), before)
        with self.assertRaises(dl.DownloadError):
            svc.apply(prop.id)

    def test_lock_and_stale_playlist(self):
        with ops.library_lock(self.root, "the Discord bot"):
            with self.assertRaises(ops.LibraryBusy):
                with ops.library_lock(self.root):
                    pass
        # the desktop app opened Gym Mix, then the bot changed it: saving must be refused
        path = os.path.join(self.root, "Playlists", "Gym Mix.m3u8")
        pl = load_editable(path)
        self.fake_videos = {"EEEEEEEEEEE": {"title": "Other", "artist": "Band"}}
        svc = self._svc()
        ref, _ = svc.find_playlist("Gym Mix")
        svc.apply(svc.prepare("https://youtu.be/EEEEEEEEEEE", ref).id)
        pl.entries.pop()
        plan = plan_playlist_changes(self.root, [pl], os.path.join(self.root, "Playlists"))
        self.assertTrue(plan.validate())
        self.assertIn("changed by another program", plan.validate()[0])


class RemoveTests(unittest.TestCase):
    """Removing songs from a playlist / from the library (shared by the app and the Discord bot)."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown

    def _song_in_most_playlists(self, svc):
        lib = svc.rescan()
        best, n = None, 0
        for t in lib.tracks.values():
            c = len(svc.playlists_containing(t.path))
            if c > n:
                best, n = t.path, c
        self.assertIsNotNone(best)
        return best, svc.playlists_containing(best)

    def test_remove_from_playlist_only_then_undo(self):
        svc = MusicService(self.root)
        song, pls = self._song_in_most_playlists(svc)
        before = snapshot(self.root)
        ref = pls[0]
        rem = svc.prepare_removal([song], ref, from_library=False)
        self.assertIn("stays in your library", svc.removal_effect(rem))
        jid, plan = svc.apply_removal(rem.id)
        self.assertTrue(jid)
        self.assertTrue(os.path.exists(song))                       # the file is untouched
        self.assertNotIn(os.path.normcase(song), [os.path.normcase(e.path) for e in read_playlist(ref.path).entries])
        for other in pls[1:]:                                       # other playlists keep it
            self.assertIn(os.path.normcase(song), [os.path.normcase(e.path) for e in read_playlist(other.path).entries])
        with self.assertRaises(dl.DownloadError):                   # a card can't be used twice
            svc.apply_removal(rem.id)
        self.assertEqual(svc.undo(jid), [])
        self.assertEqual(snapshot(self.root), before)

    def test_remove_from_library_everywhere_then_undo(self):
        svc = MusicService(self.root)
        song, pls = self._song_in_most_playlists(svc)
        before = snapshot(self.root)
        rem = svc.prepare_removal([song], pls[0], from_library=True)
        if len(pls) > 1:
            self.assertEqual(sorted(next(iter(rem.also_in.values()))), sorted(p.name for p in pls[1:]))
        jid, plan = svc.apply_removal(rem.id)
        self.assertFalse(os.path.exists(song))
        self.assertEqual(plan.counts().get("quarantine", 0) >= 1, True)
        q = [o for o in plan.ops if o.category == "quarantine" and o.note == "removed from the library"]
        self.assertEqual(len(q), 1)
        self.assertTrue(os.path.exists(q[0].dst))                   # in quarantine, not deleted
        self.assertEqual(svc.playlists_containing(song), [])
        self.assertEqual(svc.undo(jid), [])
        self.assertEqual(snapshot(self.root), before)

    def test_library_only_and_song_lookup(self):
        svc = MusicService(self.root)
        song, _ = self._song_in_most_playlists(svc)
        from musiclib.service import song_key
        self.assertEqual(svc.resolve_song(song_key(song), None), (song, []))
        label = svc.song_label(song)
        path, _ = svc.resolve_song(label, None)
        self.assertEqual(path, song)
        self.assertEqual(svc.resolve_song("no such song at all zzz", None), (None, []))
        with self.assertRaises(dl.DownloadError):
            svc.prepare_removal([song], None, from_library=False)  # nothing to do
        rem = svc.prepare_removal([song], None, from_library=True)
        jid, _ = svc.apply_removal(rem.id)
        self.assertFalse(os.path.exists(song))
        self.assertEqual(svc.undo(jid), [])
        self.assertTrue(os.path.exists(song))

    def test_still_listed_song_is_not_quarantined(self):
        lib = scan(self.root)
        pf = next(p for p in lib.playlist_files if p.entries)
        pl = load_editable(pf.path)
        plan = plan_playlist_changes(self.root, [pl], os.path.join(self.root, "Playlists"),
                                     removals=[pl.entries[0]])
        self.assertFalse(any(o.category == "quarantine" for o in plan.ops))
        self.assertTrue(plan.warnings)


class TidyAndMergeTests(unittest.TestCase):
    """Second consolidation: stray .m3u files in old folders, and folders whose playlist already exists."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown

    def _consolidate(self):
        lib = scan(self.root)
        gs = find_duplicates(lib.tracks)
        for g in gs:
            g.keep = g.suggested
        plan = build_consolidation_plan(lib, gs, ConsolidateOptions())
        self.assertEqual(plan.validate(), [])
        return plan, ops.apply_plan(plan)

    def _entries(self, path):
        return [os.path.normcase(e.path) for e in read_playlist(path).entries]

    def test_stray_playlist_folder_is_tidied_and_undoable(self):
        lib = scan(self.root)
        songs = sorted(t.path for t in lib.tracks.values())[:4]
        folder = os.path.join(self.root, "MUSIC PLAYLISTS FULL", "عربي Arabi")
        os.makedirs(folder)
        with open(os.path.join(folder, "Arabi.m3u"), "w", encoding="utf-8") as f:
            f.write("#EXTM3U\n" + "".join(os.path.relpath(p, folder) + "\n" for p in songs))
        before = snapshot(self.root)
        plan, jid = self._consolidate()
        target = os.path.join(self.root, "Playlists", "Arabi.m3u8")
        self.assertEqual(self._entries(target), [os.path.normcase(p) for p in songs])
        self.assertFalse(os.path.exists(folder))                    # empty folder removed
        self.assertTrue(any(o.kind == "rmdir" and o.dst == folder for o in plan.ops))
        self.assertEqual(ops.undo_journal(self.root, jid), [])
        self.assertEqual(snapshot(self.root), before)

    def test_existing_playlist_is_merged_not_replaced(self):
        lib = scan(self.root)
        chill = next(p for p in lib.playlist_files if p.name == "Chill")
        old = self._entries(chill.path)
        self.assertTrue(old)
        # a folder called Chill reappears with one song (a copy of a song from another playlist)
        folder = os.path.join(self.root, "MUSIC PLAYLISTS FULL", "Chill")
        os.makedirs(folder, exist_ok=True)
        shutil.copy2(OPEN_ROAD, os.path.join(folder, "new song.m4a"))
        # and a stray Chill.m3u somewhere else that lists one song already in Chill
        other = os.path.join(self.root, "MUSIC PLAYLISTS FULL", "Old lists")
        os.makedirs(other)
        with open(os.path.join(other, "Chill.m3u"), "w", encoding="utf-8") as f:
            f.write(os.path.relpath(read_playlist(chill.path).entries[0].path, other) + "\n")
        plan, jid = self._consolidate()
        new = self._entries(chill.path)
        self.assertEqual(new[:len(old)], old)                       # nothing lost, order kept
        self.assertEqual(len(new), len(set(new)))                   # no song twice
        self.assertGreaterEqual(len(new), len(old))
        self.assertFalse(os.path.exists(folder))
        self.assertFalse(os.path.exists(other))
        self.assertEqual(ops.undo_journal(self.root, jid), [])


class DiscordCardTests(unittest.TestCase):
    """After Add, the card says what happened (not 'what happens when you press Add')."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc

    def test_card_after_add_shows_result_and_no_backup_counted(self):
        from musiclib.bot import MusicBot, ProposalView
        self.fake_videos = {"AAAAAAAAAAA": {"title": "Brand New", "artist": "New Band"}}
        root = self.root

        class Resp:
            async def defer(self):
                pass

        class Inter:
            def __init__(self):
                self.response, self.edits = Resp(), []

            async def edit_original_response(self, **k):
                self.edits.append(k)

        async def go():
            b = MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = self._svc()
            b.jellyfin_after_change = lambda playlists=None: asyncio.sleep(0, result="")
            prop = b.service.prepare("https://www.youtube.com/watch?v=AAAAAAAAAAA", None)
            prop.playlist, _ = b.service.find_playlist("Chill")
            v = ProposalView(b, prop)
            before = v.embed().fields[-1].name
            it = Inter()
            await v._add(it)
            await b.close()
            return before, it.edits[-1]
        before, last = asyncio.run(go())
        self.assertEqual(before, "What happens when you press Add")
        self.assertNotIn("quarantine", last["content"])                 # the playlist backup isn't reported
        result = last["embed"].fields[-1]
        self.assertEqual(result.name, "Result")
        self.assertRegex(result.value, r"Added to \*\*Chill\*\* \(now \d+ songs\)")
        self.assertEqual(last["embed"].footer.text, "Done · /undo reverses it")


class SeveralPlaylistsTests(unittest.TestCase):
    """One download can go into several playlists at once: one Add, one undo."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc

    def _names(self, playlist):
        return [os.path.basename(e.path) for e in
                read_playlist(os.path.join(self.root, "Playlists", playlist + ".m3u8")).entries]

    def test_card_picks_several_playlists_and_undo_reverts_all(self):
        from musiclib.bot import MusicBot, ProposalView
        self.fake_videos = {"AAAAAAAAAAA": {"title": "Brand New", "artist": "New Band"}}
        before = snapshot(self.root)
        root = self.root

        class Resp:
            async def defer(self):
                pass

            async def edit_message(self, **k):
                pass

            async def send_modal(self, modal):
                self.modal = modal

        class Inter:
            def __init__(self):
                self.response, self.edits = Resp(), []

            async def edit_original_response(self, **k):
                self.edits.append(k)

        async def go():
            b = MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = self._svc()
            changed = []

            async def after(playlists=None):
                changed.append(sorted(playlists)); return ""
            b.jellyfin_after_change = after
            prop = b.service.prepare("https://www.youtube.com/watch?v=AAAAAAAAAAA", None)
            v = ProposalView(b, prop)
            self.assertFalse(v.add_btn.disabled)                         # library only is still possible
            self.assertTrue(v.clear_btn.disabled)
            sel, refs = v.menus[0]
            self.assertEqual((sel.min_values, sel.max_values), (0, len(refs)))
            idx = {r.name: str(i) for i, r in enumerate(refs)}
            sel._values = [idx["Chill"], idx["Gym Mix"]]
            await sel.callback(Inter())
            self.assertEqual([r.name for r in prop.playlists], ["Chill", "Gym Mix"])
            self.assertEqual(sum(o.default for o in sel.options), 2)     # both stay ticked in the menu
            it = Inter()
            await v.new_btn.callback(it)                                 # …and a new one on top
            it.response.modal.name._value = "Chi"                        # similar to Chill, but not Chill
            await it.response.modal.on_submit(Inter())
            self.assertEqual(v.embed().fields[0].value, "Chill, Gym Mix, Chi (new)")
            it = Inter()
            await v._add(it)
            await b.close()
            return b.service, it.edits[-1], changed
        svc, last, changed = asyncio.run(go())
        for pl in ("Chill", "Gym Mix", "Chi"):
            self.assertEqual(self._names(pl).count("Brand New.m4a"), 1, pl)
        self.assertEqual(self._names("Chi"), ["Brand New.m4a"])
        self.assertIn("3 playlists updated", last["content"])
        self.assertEqual(last["embed"].fields[-1].value.count("✅ Added to"), 3)
        self.assertEqual(changed, [["Chi", "Chill", "Gym Mix"]])         # Jellyfin re-reads all three
        self.assertEqual(svc.undo(svc.last_batch()["id"]), [])           # one undo for everything
        self.assertEqual(snapshot(self.root), before)

    def test_only_playlists_missing_the_song_change(self):
        svc = self._svc()
        self.fake_videos = {"AAAAAAAAAAA": {"title": "Brand New", "artist": "New Band"}}
        url = "https://www.youtube.com/watch?v=AAAAAAAAAAA"
        svc.apply(svc.prepare(url, svc.find_playlist("Chill")[0]).id)
        chill = self._names("Chill")
        prop = svc.prepare(url, [svc.find_playlist("Chill")[0], svc.find_playlist("Gym Mix")[0]])
        self.assertIn("Everything is already in **Chill**", svc.playlist_effect(prop))
        svc.apply(prop.id)
        self.assertEqual(self._names("Chill"), chill)
        self.assertIn("Brand New.m4a", self._names("Gym Mix"))

    def test_typed_names_separated_by_commas(self):
        svc = MusicService(self.root)
        refs, close, notes = svc.resolve_playlists("chill, Gym Mix,Brand New List, CHILL")
        self.assertEqual([(r.name, r.path is None) for r in refs],
                         [("Chill", False), ("Gym Mix", False), ("Brand New List", True)])
        self.assertEqual((close, len(notes)), ([], 1))
        svc.create_playlist("Rock, Paper")                                # a comma in the name itself
        self.assertEqual([r.name for r in svc.resolve_playlists("rock, paper")[0]], ["Rock, Paper"])
        self.assertEqual(svc.resolve_playlists(""), ([], [], []))


class FakeMessage:
    def __init__(self, **k):
        self.last = k

    async def edit(self, **k):
        self.last = {**self.last, **k}


class FakeChannel:
    def __init__(self):
        self.sent = []

    async def send(self, content=None, **k):
        self.sent.append(FakeMessage(content=content, **k))
        return self.sent[-1]


class FakeInteraction:
    """Stands in for a Discord interaction: collects edits and modals."""
    def __init__(self, channel=None):
        self.channel, self.response, self.edits, self.modal = channel, self, [], None

    async def defer(self):
        pass

    async def edit_message(self, **k):
        self.edits.append(k)

    async def edit_original_response(self, **k):
        self.edits.append(k)

    async def send_modal(self, modal):
        self.modal = modal


class SongListTests(unittest.TestCase):
    """Several songs in one message, each with its own playlists."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc
    _names = SeveralPlaylistsTests._names

    def test_parse(self):
        from musiclib.service import parse_song_list as parse
        self.assertEqual(parse("tems higher > Chill, Gym Mix\n\n  bailando   bachata>Español\namr diab"),
                         [("tems higher", "Chill, Gym Mix"), ("bailando bachata", "Español"), ("amr diab", "")])
        self.assertEqual(parse("1. one\n2) two\n- three\n99 problems\n7 rings"),
                         [("one", ""), ("two", ""), ("three", ""), ("99 problems", ""), ("7 rings", "")])
        self.assertEqual(parse("https://youtu.be/a https://youtu.be/b > X"),
                         [("https://youtu.be/a", ""), ("https://youtu.be/b", "X")])
        self.assertEqual(parse("<https://youtu.be/a> > X"), [("https://youtu.be/a", "X")])
        self.assertEqual(parse("https://youtu.be/a Gym Mix"), [("https://youtu.be/a Gym Mix", "")])
        self.assertEqual(parse("\n > Chill\n"), [])

    def test_message_to_undo(self):
        from musiclib import bot as botmod
        self.fake_videos = {v * 11: {"title": f"Song {v}", "artist": f"Band {v}"} for v in "ABCDX"}

        def search(query, tools, limit=5, timeout=90):
            v = query[-1].upper()
            if v == "Q":
                raise dl.DownloadError("Nothing found")
            ids = ["X" * 11, "B" * 11] if v == "B" else [v * 11]       # song b: the first match is wrong
            return [dl.SearchResult(i, self.fake_videos[i]["title"], self.fake_videos[i]["artist"], 6,
                                    f"https://music.youtube.com/watch?v={i}", source="YouTube Music") for i in ids]
        before = snapshot(self.root)
        root = self.root

        async def go():
            b = botmod.MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = self._svc()

            async def after(playlists=None):
                return ""
            b.jellyfin_after_change = after
            ch = FakeChannel()
            msg = mock.Mock(content="song a > Chill, Fresh List\nsong b\nsong q\nsong c\nsong d", channel=ch)
            msg.author.bot, msg.author.id, ch.id = False, 1, 2
            with mock.patch.object(dl, "search", search):
                msg.attachments = []
                await b.on_message(msg)
                listing = ch.sent[0].last["view"]
                self.assertEqual([s.pick for s in listing.songs], [0, 0, None, 0, 0])
                self.assertIn("❌ **3.** song q: Nothing found", listing.embed().description)
                self.assertIn("→ **Chill, Fresh List (new)**", listing.embed().description)
                listing.song_sel._values = ["1"]
                await listing._pick_song(FakeInteraction())
                listing.result_sel._values = ["1"]                     # song b: take the second result
                await listing._pick_result(FakeInteraction())
                listing.song_sel._values = ["2"]                       # song q: search again, now for d
                await listing._pick_song(FakeInteraction())
                it = FakeInteraction()
                await listing._search_again(it)
                it.modal.query._value = "song d"
                await it.modal.on_submit(FakeInteraction())
                self.assertEqual(listing.go.label, "Download 5 songs")
                await listing._download(FakeInteraction(ch))
            card = ch.sent[-1].last["view"]
            prop = card.prop
            self.assertEqual([s.entry.title for s in prop.songs], ["Song A", "Song B", "Song D", "Song C"])
            menu, refs = card.menus[0]
            idx = {r.name: str(i) for i, r in enumerate(refs)}

            async def scope(v):
                card.scope_sel._values = [v]
                await card._pick_scope(FakeInteraction())

            async def tick(*names):
                menu._values = [idx[n] for n in names]
                await menu.callback(FakeInteraction())
            ticked = lambda: [o.label for o in menu.options if o.default]  # noqa: E731
            self.assertEqual(ticked(), [])
            await tick("Gym Mix")                                      # all songs
            self.assertEqual(ticked(), ["Gym Mix"])
            await scope("0")
            self.assertEqual(ticked(), ["Chill", "Gym Mix"])           # song a kept what was typed for it
            await tick("Chill")                                        # …and leaves Gym Mix
            await scope("1")
            await card._clear(FakeInteraction())                       # song b: library only
            await scope("all")
            text = card.embed().description
            self.assertIn("Song A – Band A → **Chill, Fresh List (new)**", text)
            self.assertIn("Song B – Band B → *library only*", text)
            self.assertIn("Song C – Band C → **Gym Mix**", text)
            it = FakeInteraction()
            await card._add(it)
            await b.close()
            return b.service, it.edits[-1]
        svc, last = asyncio.run(go())
        self.assertIn("4 new song(s)", last["content"])
        self.assertEqual(self._names("Fresh List"), ["Song A.m4a"])
        self.assertEqual(self._names("Chill")[-1], "Song A.m4a")
        self.assertEqual(self._names("Gym Mix")[-2:], ["Song D.m4a", "Song C.m4a"])
        self.assertNotIn("Song A.m4a", self._names("Gym Mix"))
        files = [f for _, _, fs in os.walk(os.path.join(root, "Library")) for f in fs]
        self.assertIn("Song B.m4a", files)                             # library only, but it is there
        self.assertNotIn("Song X.m4a", files)
        self.assertEqual(svc.undo(svc.last_batch()["id"]), [])
        self.assertEqual(snapshot(self.root), before)

    def test_fits_discords_limits(self):
        from musiclib import bot as botmod
        from musiclib.service import PlaylistRef, Proposal, SongPick
        pls = [PlaylistRef("p" * 95 + str(i), f"C:\\{i}.m3u8", 3) for i in range(60)]
        long = "[Title] " + "x" * 190

        async def go():
            b = botmod.MusicBot({"library_root": self.root, "owner_id": 1, "channel_id": 2}, True)
            b.service.playlists = lambda fresh=False: pls
            res = [dl.SearchResult(c * 11, long, long, 100, "https://music.youtube.com/watch?v=" + c * 11)
                   for c in "ABCDE"]
            listing = botmod.SongListView(b, [botmod.ListedSong(long, pls[:9], res, 0) for _ in range(20)], [])
            listing.current = 3
            listing._build()
            songs = [SongPick(dl.Entry(chr(65 + i) * 11, long, long), pls[:30]) for i in range(20)]
            prop = Proposal("x", dl.Link("", "songs"), "20 songs", "", songs=songs,
                            have_ids={s.entry.id: f"C:\\{i}.m4a" for i, s in enumerate(songs)})
            card = botmod.ProposalView(b, prop)
            await b.close()
            self.assertEqual(sum(len(r) for _, r in card.menus), 60)
            for v in (listing, card):
                rows = v.to_components()
                self.assertLessEqual(len(rows), 5)
                for c in [c for row in rows for c in row["components"]]:
                    self.assertLessEqual(len(c.get("placeholder") or ""), 150)
                    self.assertLessEqual(len(c.get("options", [])), 25)
                    self.assertLessEqual(len(c.get("label") or ""), 80)
                    for o in c.get("options", []):
                        self.assertTrue(1 <= len(o["label"]) <= 100 and len(o.get("description") or "") <= 100)
                    if c["type"] == 3:
                        self.assertLessEqual(sum(bool(o.get("default")) for o in c["options"]), c["max_values"])
                e = v.embed()
                self.assertLessEqual(len(e.description), 4096)
                self.assertLessEqual(len(e), 6000)
                self.assertTrue(all(len(f.value) <= 1024 for f in e.fields))
        asyncio.run(go())


def picture(w, h, fmt="PNG", alpha=False):
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice
    from PySide6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format_ARGB32 if alpha else QImage.Format_RGB32)
    img.fill(QColor(200, 30, 30, 120 if alpha else 255))
    ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.WriteOnly)
    assert img.save(buf, fmt)
    return bytes(ba)


class FakeAttachment:
    def __init__(self, data, filename="IMG_1.png", content_type="image/png"):
        self.data, self.filename, self.content_type, self.size = data, filename, content_type, len(data)

    async def read(self):
        return self.data


class CoverTests(unittest.TestCase):
    """Changing a playlist's cover from Discord."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown

    def test_prepare_cover(self):
        from PySide6.QtGui import QImage
        from musiclib.covers import prepare_cover
        for fmt, ext in (("PNG", ".png"), ("JPG", ".jpg"), ("WEBP", ".webp")):
            data = picture(300, 300, fmt)
            self.assertEqual(prepare_cover(data), (data, ext))          # kept byte for byte
        data, ext = prepare_cover(picture(3000, 1500, "JPG"))
        img = QImage.fromData(data)
        self.assertEqual((ext, img.width(), img.height()), (".jpg", 2000, 1000))
        self.assertEqual(prepare_cover(picture(2100, 2100, alpha=True))[1], ".png")
        self.assertEqual(prepare_cover(picture(50, 50, "BMP"))[1], ".jpg")
        # a phone photo stored sideways (EXIF orientation 6) is turned upright
        jpg = picture(200, 100, "JPG")
        tiff = b"MM\x00*\x00\x00\x00\x08\x00\x01\x01\x12\x00\x03\x00\x00\x00\x01\x00\x06\x00\x00\x00\x00\x00\x00"
        exif = b"Exif\x00\x00" + tiff
        side = jpg[:2] + b"\xff\xe1" + (len(exif) + 2).to_bytes(2, "big") + exif + jpg[2:]
        img = QImage.fromData(prepare_cover(side)[0])
        self.assertEqual((img.width(), img.height()), (100, 200))
        for bad in (b"", b"not a picture"):
            with self.assertRaises(ValueError):
                prepare_cover(bad)

    def test_picture_message_menu_command_and_undo(self):
        from types import SimpleNamespace as NS
        from musiclib import bot as botmod
        root = self.root
        folder = os.path.join(root, "Playlists")
        with open(os.path.join(folder, "Gym Mix.png"), "wb") as f:       # a cover with another name Jellyfin accepts
            f.write(picture(10, 10))
        before = snapshot(root)
        new, other = picture(400, 400), picture(500, 500, "JPG")

        def covers(name):
            from musiclib.playlists import cover_files_for
            return [os.path.basename(p) for p in cover_files_for(os.path.join(folder, name + ".m3u8"))]

        async def go():
            b = botmod.MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = MusicService(root)
            changed, searched = [], []

            async def after(playlists=None):
                changed.append(playlists)
                return ""

            async def search(*a):
                searched.append(a)
            b.jellyfin_after_change, b.run_search = after, search

            async def say(text, *files, user=1):
                ch = FakeChannel()
                ch.id = 2
                await b.on_message(NS(author=NS(bot=False, id=user), channel=ch, content=text, attachments=list(files)))
                return ch.sent[-1].last if ch.sent else None

            # exact name: done at once, the old cover goes to quarantine
            m = await say("gym mix", FakeAttachment(new))
            self.assertIn("**Gym Mix** has a new cover", m["content"])
            self.assertEqual(covers("Gym Mix"), ["Gym Mix-poster.png"])
            self.assertEqual(changed, [["Gym Mix"]])
            self.assertEqual(b.service.undo(b.service.last_batch()["id"]), [])
            self.assertEqual(snapshot(root), before)

            # "cover for X", and replacing a cover Tarab wrote itself with the same file name
            await say("Cover for Gym Mix", FakeAttachment(new))
            m = await say("Gym Mix", FakeAttachment(picture(20, 20)))
            self.assertIn("new cover", m["content"])
            for _ in range(2):
                self.assertEqual(b.service.undo(b.service.last_batch()["id"]), [])
            self.assertEqual(snapshot(root), before)

            # no name / only part of a name: a menu, nothing changed until one is picked
            for text in ("", "gym"):
                m = await say(text, FakeAttachment(other, "a.jpg", "image/jpeg"))
                self.assertIn("Which playlist", m["content"])
                self.assertEqual(snapshot(root), before)
            sel = m["view"].children[0]
            self.assertEqual(sel.options[0].label, "Gym Mix")
            it = FakeInteraction()
            with mock.patch.object(type(sel), "values", ["0"]):
                await sel.callback(it)
            self.assertIn("new cover", it.edits[-1]["content"])
            self.assertEqual(covers("Gym Mix"), ["Gym Mix-poster.jpg"])

            # /cover remove, then nothing left to remove, then undo everything
            cmd = b.tree.get_command("cover").callback
            said = []

            async def send(content=None, **k):
                said.append(FakeMessage(content=content, **k))
                return said[-1]
            inter = NS(user=NS(id=1), channel_id=2, response=NS(defer=FakeInteraction().defer, send_message=send),
                       followup=NS(send=send))
            await cmd(inter, "Gym Mix", None, True)
            self.assertEqual(covers("Gym Mix"), [])
            await cmd(inter, "Gym Mix", None, True)
            self.assertIn("no cover of its own", said[-1].last["content"])
            await cmd(inter, "Gym Mix", None, False)
            self.assertIn("Attach a picture", said[-1].last["content"])
            await cmd(inter, "Gym Mix", FakeAttachment(new), False)
            self.assertIn("new cover", said[-1].last["content"])
            self.assertEqual(said[-1].last["file"].filename, "cover.png")
            for _ in range(3):
                self.assertEqual(b.service.undo(b.service.last_batch()["id"]), [])
            self.assertEqual(snapshot(root), before)

            # not a picture, a stranger, and a plain song name still behave
            m = await say("Gym Mix", FakeAttachment(b"junk"))
            self.assertIn("can't read that picture", m["content"])
            self.assertIsNone(await say("Gym Mix", FakeAttachment(new), user=9))
            self.assertIsNone(await say("some song"))
            self.assertEqual(searched[0][0], "some song")
            self.assertEqual(snapshot(root), before)
            await b.close()
        asyncio.run(go())


class MoveTests(unittest.TestCase):
    """/move: one song changes position, everything else keeps its order, /undo restores the file."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown

    def test_move_command_and_undo(self):
        from types import SimpleNamespace as NS
        from musiclib import bot as botmod
        from musiclib.service import song_key
        root = self.root
        folder = os.path.join(root, "Playlists")

        def order(name):
            return [e.path for e in read_playlist(os.path.join(folder, name + ".m3u8")).entries]
        name = max((f[:-5] for f in os.listdir(folder) if f.endswith(".m3u8")), key=lambda n: len(order(n)))
        old = order(name)
        self.assertGreaterEqual(len(old), 3)
        before = snapshot(root)

        async def go():
            b = botmod.MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = MusicService(root)
            changed, said = [], []

            async def after(playlists=None):
                changed.append(playlists)
                return ""

            async def send(content=None, **k):
                said.append(content)

            async def defer():
                pass
            b.jellyfin_after_change = after
            inter = NS(user=NS(id=1), channel_id=2, response=NS(defer=defer, send_message=send), followup=NS(send=send))
            cmd = b.tree.get_command("move").callback
            for args, text in ((("nope", song_key(old[0]), 1), "No playlist called"),
                               ((name, "zzz no such song", 1), "can't find"),
                               ((name, song_key(old[0]), 1), "already number 1"),
                               ((name, song_key(old[-1]), 9999), f"already number {len(old)}")):
                await cmd(inter, *args)
                self.assertIn(text, said[-1])
            self.assertEqual((snapshot(root), changed), (before, []))
            for start, pos, want in ((-1, 1, [old[-1]] + old[:-1]), (0, 2, [old[1], old[0]] + old[2:]),
                                     (0, 9999, old[1:] + [old[0]])):
                await cmd(inter, name, song_key(old[start]), pos)
                self.assertEqual(order(name), want)
                self.assertIn(f"**{min(pos, len(old))}. ", said[-1])
                self.assertEqual(changed.pop(), [name])
                self.assertEqual(b.service.undo(b.service.last_batch()["id"]), [])
                self.assertEqual(snapshot(root), before)
            await b.close()
        asyncio.run(go())


class RenameTests(unittest.TestCase):
    """/rename: the file and its cover get the new name, the songs stay, /undo brings the old name back."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown

    def test_rename_command_and_undo(self):
        from types import SimpleNamespace as NS
        from musiclib import bot as botmod
        root, folder = self.root, os.path.join(self.root, "Playlists")
        with open(os.path.join(folder, "Gym Mix-poster.png"), "wb") as f:
            f.write(picture(10, 10))
        before = snapshot(root)
        old = [e.path for e in read_playlist(os.path.join(folder, "Gym Mix.m3u8")).entries]
        taken = next(f[:-5] for f in os.listdir(folder) if f.endswith(".m3u8") and f != "Gym Mix.m3u8")

        async def go():
            b = botmod.MusicBot({"library_root": root, "owner_id": 1, "channel_id": 2}, True)
            b.service = MusicService(root)
            changed, said = [], []

            async def after(playlists=None):
                changed.append(playlists)
                return ""

            async def send(content=None, **k):
                said.append(content)

            async def defer():
                pass
            b.jellyfin_after_change = after
            inter = NS(user=NS(id=1), channel_id=2, response=NS(defer=defer, send_message=send), followup=NS(send=send))
            cmd = b.tree.get_command("rename").callback
            for who, name, text in (("Gym", "X", "No playlist called"), ("Gym Mix", "  ", "Give the playlist a name"),
                                    ("Gym Mix", "Gym Mix", "already called"), ("Gym Mix", "GYM mix", "capital letters"),
                                    ("Gym Mix", taken.upper(), "already have")):
                await cmd(inter, who, name)
                self.assertIn(text, said[-1])
            self.assertEqual(snapshot(root), before)
            await cmd(inter, "gym mix", "تمرين: Gym?")
            new = b.service.playlists()
            names = {p.name for p in new}
            self.assertNotIn("Gym Mix", names)
            name = next(n for n in names if n.startswith("تمرين"))
            self.assertIn(f"to **{name}**", said[-1])
            self.assertEqual(changed, [[name]])
            self.assertTrue(os.path.exists(os.path.join(folder, name + "-poster.png")))
            self.assertFalse(os.path.exists(os.path.join(folder, "Gym Mix-poster.png")))
            self.assertEqual([e.path for e in read_playlist(os.path.join(folder, name + ".m3u8")).entries], old)
            self.assertEqual(b.service.undo(b.service.last_batch()["id"]), [])
            self.assertEqual(snapshot(root), before)
            self.assertIsNotNone(b.service.exact_playlist("Gym Mix"))
            await b.close()
        asyncio.run(go())


class JellyfinCoverTests(unittest.TestCase):
    """Covers are sent to Jellyfin, after it has re-read the playlists (which makes it draw a collage)."""

    def test_album_and_chosen_covers_reach_jellyfin(self):
        import base64
        import http.server
        import json
        import threading
        import time as _t
        from musiclib import jellyfin
        from musiclib.covers import wanted_covers
        from musiclib.ops import APP_DIR_NAME
        tmp = tempfile.mkdtemp(prefix="tarab-jf-")
        self.addCleanup(shutil.rmtree, tmp, True)
        red, chosen, mine = picture(500, 500, "JPG"), picture(300, 300), picture(640, 640, "JPG")
        from PySide6.QtCore import QBuffer, QByteArray, QIODevice
        from PySide6.QtGui import QColor, QImage

        def colour(n):
            img = QImage(100, 100, QImage.Format_RGB32); img.fill(QColor.fromHsv(n * 40 % 360, 255, 220))
            ba = QByteArray(); b = QBuffer(ba); b.open(QIODevice.WriteOnly); img.save(b, "PNG")
            return bytes(ba)

        def song(name, art):
            from mutagen.mp4 import MP4, MP4Cover
            p = os.path.join(tmp, name + ".m4a")
            shutil.copy2(OPEN_ROAD, p)
            f = MP4(p)
            f.pop("covr", None)
            if art:
                f["covr"] = [MP4Cover(art)]
            f.save()
            return name + ".m4a"
        album = [song(f"a{i}", red) for i in range(8)]
        mixed = [song(f"m{i}", colour(i)) for i in range(6)]
        bare = [song(f"n{i}", None) for i in range(3)]
        lists = {"Álbum ألبوم": album + mixed[:1] + bare, "Mixed": album[:5] + mixed, "Bare": bare, "Two": album[:2],
                 "Chosen": mixed, "ByHand": album}
        for n, songs in lists.items():
            with open(os.path.join(tmp, n + ".m3u8"), "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n" + "\n".join(songs) + "\n")
        with open(os.path.join(tmp, "Chosen-poster.png"), "wb") as f:
            f.write(chosen)
        os.makedirs(os.path.join(tmp, APP_DIR_NAME, "quarantine"))
        shutil.copy2(os.path.join(tmp, "Mixed.m3u8"), os.path.join(tmp, APP_DIR_NAME, "quarantine", "Old.m3u8"))
        want = wanted_covers(tmp)
        self.assertEqual(want, {"Álbum ألبوم": (red, ".jpg", False), "ByHand": (red, ".jpg", False),
                                "Chosen": (chosen, ".png", True)})

        # two albums in one playlist: the one it is named after gives the cover, no name means a mix
        from musiclib.covers import album_art
        from mutagen.mp4 import MP4
        two = [os.path.join(tmp, s) for s in album[:4]] + [os.path.join(tmp, song(f"o{i}", colour(3))) for i in range(3)]
        for i, p in enumerate(two):
            f = MP4(p)
            f["\xa9alb"] = ["The Other One" if i < 4 else "1989 (Deluxe) [X]"]
            f.save()
        self.assertEqual(album_art(two, "Some Singer - 1989"), (colour(3), ".png"))
        self.assertEqual(album_art(two, "The Other One"), (red, ".jpg"))
        self.assertIsNone(album_art(two, "My favourites"))

        collage = {"ImageType": "Primary", "Path": "C:\\data\\metadata\\poster.png", "Width": 600, "Height": 600,
                   "Size": 7}
        ids = {str(i): n for i, n in enumerate(lists)}
        shown = {i: dict(collage) for i in ids}
        hand = next(i for i, n in ids.items() if n == "ByHand")
        shown[hand].update(Path="C:\\data\\metadata\\poster.jpg", Width=640, Height=640, Size=len(mine))
        posts = []

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def answer(self, obj=None):
                b = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(200 if b else 204)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)

            def do_GET(self):
                if "/Images" in self.path:
                    return self.answer([shown[self.path.split("/")[2]]])
                if "Playlist" in self.path:
                    return self.answer({"Items": [{"Id": i, "Name": n, "Path": f"C:\\Music\\{n}.m3u8"}
                                                  for i, n in ids.items()] +
                                        [{"Id": "x", "Name": "Chosen", "Path": "C:\\data\\playlists\\Chosen"}]})
                if "ScheduledTasks" in self.path:
                    return self.answer([])
                self.answer([{"Name": "Music", "ItemId": "m", "CollectionType": "music", "Locations": [tmp]}])

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                i = self.path.split("/")[2]
                if self.path.endswith("/Images/Primary"):
                    data = base64.b64decode(body, validate=True)
                    posts.append((ids[i], self.headers["Content-Type"], data))
                    shown[i] = dict(collage, Path="C:\\data\\metadata\\poster.x", Width=1, Size=len(data))
                elif i in ids:      # re-read: a moment later Jellyfin draws its collage over the cover
                    threading.Timer(0.25, lambda: shown.__setitem__(i, dict(collage))).start()
                self.answer()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close); self.addCleanup(srv.shutdown)
        jf = jellyfin.Jellyfin(f"http://127.0.0.1:{srv.server_port}", "k")
        with mock.patch.object(jellyfin, "PLAYLIST_SETTLE_SECONDS", 0.2):
            self.assertEqual(sorted(jellyfin.sync_covers(tmp, jf)), ["Chosen", "Álbum ألبوم"])
            self.assertEqual(sorted(posts), [("Chosen", "image/png", chosen), ("Álbum ألبوم", "image/jpeg", red)])
            self.assertEqual(jellyfin.sync_covers(tmp, jf), [])         # nothing to do the second time
            posts.clear()
            # a scan with a changed playlist: the cover is back in the end
            sched = jellyfin._MusicScanScheduler()
            with mock.patch.object(jellyfin, "Jellyfin", lambda *a: jf), mock.patch.object(jellyfin, "QUIET_SECONDS", 0):
                sched.request(tmp, ["Chosen"])
                sched._thread.join(15)
            _t.sleep(0.3)
            self.assertEqual({p[0] for p in posts}, {"Chosen"})
            self.assertEqual({ids[i]: s["Size"] for i, s in shown.items()},
                             {"Álbum ألبوم": len(red), "Chosen": len(chosen), "ByHand": len(mine), "Mixed": 7,
                              "Bare": 7, "Two": 7})


class PlaylistOrderTests(unittest.TestCase):
    """A YouTube playlist becomes a Tarab playlist in the same order, songs you already had included."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc

    def test_order_follows_the_youtube_playlist(self):
        svc = self._svc()
        self.fake_videos = {"BBBBBBBBBBB": {"title": "Second", "artist": "Band B"}}
        first = svc.prepare("https://www.youtube.com/watch?v=BBBBBBBBBBB", None)   # already in the library…
        svc.apply(first.id)
        self.fake_videos = {"AAAAAAAAAAA": {"title": "First", "artist": "Band A"},
                            "BBBBBBBBBBB": {"title": "Second", "artist": "Band B"},
                            "CCCCCCCCCCC": {"title": "Third", "artist": "Band C"}}
        prop = svc.prepare("https://www.youtube.com/playlist?list=PLabc", None)     # …now in the middle
        self.assertEqual(len(prop.have), 1)
        names = [os.path.basename(p) for p in prop.final_paths()]
        self.assertEqual(names, ["First.m4a", "Second.m4a", "Third.m4a"])
        prop.playlist = svc.new_playlist_ref("Ordered")
        svc.apply(prop.id)
        pl = os.path.join(self.root, "Playlists", "Ordered.m3u8")
        self.assertEqual([os.path.basename(e.path) for e in read_playlist(pl).entries],
                         ["First.m4a", "Second.m4a", "Third.m4a"])


class PlaylistCreationTests(unittest.TestCase):
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc

    def test_create_playlist_and_playlist_link_into_new_playlist(self):
        svc = self._svc()
        jid, ref = svc.create_playlist("Road Songs")
        self.assertTrue(os.path.exists(ref.path))
        self.assertEqual(read_playlist(ref.path).entries, [])
        with self.assertRaises(dl.DownloadError):
            svc.create_playlist("road songs")                       # same name, any case
        # a YouTube playlist, downloaded first; the playlist is chosen afterwards
        self.fake_videos = {"AAAAAAAAAAA": {"title": "First Song", "artist": "Band A"},
                            "BBBBBBBBBBB": {"title": "Second Song", "artist": "Band B"}}
        prop = svc.prepare("https://www.youtube.com/playlist?list=PLabc", None)
        self.assertEqual(svc.suggested_playlist_name(prop), "My playlist")
        self.assertEqual([os.path.basename(p) for p in prop.final_paths()][:2] and len(prop.final_paths()), 2)
        prop.playlist = svc.new_playlist_ref(svc.suggested_playlist_name(prop))
        jid2, plan = svc.apply(prop.id)
        target = os.path.join(self.root, "Playlists", "My playlist.m3u8")
        self.assertEqual(len(read_playlist(target).entries), 2)
        self.assertEqual(svc.undo(jid2), [])
        self.assertFalse(os.path.exists(target))
        self.assertEqual(svc.undo(jid), [])
        self.assertFalse(os.path.exists(ref.path))


class UpdaterTests(unittest.TestCase):
    def test_versions(self):
        from musiclib import updater
        self.assertGreater(updater.parse_version("v1.10.0"), updater.parse_version("1.9.3"))
        self.assertEqual(updater.parse_version("1.1.0"), (1, 1, 0))

    def test_install_swaps_exe_and_checks_hash(self):
        import hashlib
        import io
        from musiclib import updater

        def read(p):
            with open(p, "rb") as f:
                return f.read()
        tmp = tempfile.mkdtemp(prefix="tarab-upd-")
        try:
            cur = os.path.join(tmp, "Tarab.exe")
            with open(cur, "wb") as f:
                f.write(b"MZ old")
            new_bytes = b"MZ new version" * 1000
            good = hashlib.sha256(new_bytes).hexdigest()
            rel = updater.Release("9.9.9", "notes", "https://x/Tarab.exe", "https://x/Tarab.exe.sha256",
                                  len(new_bytes), "")

            def fake_open(sha):
                class R(io.BytesIO):
                    def __enter__(self): return self
                    def __exit__(self, *a): self.close()
                return lambda req, timeout=0, **kw: R(new_bytes)

            with mock.patch.object(updater, "is_frozen", lambda: True), \
                    mock.patch.object(updater, "exe_path", lambda: cur), \
                    mock.patch.object(updater.urllib.request, "urlopen", fake_open(good)):
                with mock.patch.object(updater, "_get", lambda url, timeout=20: b"0" * 64 + b"  Tarab.exe"):
                    with self.assertRaises(updater.UpdateError):     # wrong checksum: nothing changes
                        updater.install(rel)
                self.assertEqual(read(cur), b"MZ old")
                self.assertEqual(sorted(os.listdir(tmp)), ["Tarab.exe"])
                with mock.patch.object(updater, "_get", lambda url, timeout=20: (good + "  Tarab.exe").encode()):
                    updater.install(rel)
                self.assertEqual(read(cur), new_bytes)
                self.assertEqual(read(os.path.join(tmp, "Tarab.old.exe")), b"MZ old")
                # an app window still running from the last update's Tarab.old.exe must not block the next
                real_rm = updater._rm
                with mock.patch.object(updater, "_rm", lambda p: None if p.endswith("old.exe") else real_rm(p)), \
                        mock.patch.object(updater, "_get", lambda url, timeout=20: (good + "  Tarab.exe").encode()):
                    updater.install(rel)
                self.assertEqual(sorted(os.listdir(tmp)), ["Tarab.exe", "Tarab.old-2.exe", "Tarab.old.exe"])
                updater.cleanup_old()
                self.assertEqual(sorted(os.listdir(tmp)), ["Tarab.exe"])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ToolSetupTests(unittest.TestCase):
    def test_checksum_files(self):
        from musiclib import toolsetup
        h = "a" * 64
        self.assertEqual(toolsetup.expected_hash(f"{'b' * 64}  yt-dlp_linux\n{h}  yt-dlp.exe\n", "yt-dlp.exe"), h)
        self.assertEqual(toolsetup.expected_hash(f"Algorithm : SHA256\nHash      : {h.upper()}\nPath : x.zip",
                                                 "deno.zip"), h)
        with self.assertRaises(toolsetup.ToolInstallError):
            toolsetup.expected_hash("nothing here", "x.exe")


class JellyfinTests(unittest.TestCase):
    """Tarab's Jellyfin client against a small stand-in server that answers like Jellyfin."""

    def test_scan_all_one_and_progress(self):
        import http.server
        import json
        import threading
        from musiclib import jellyfin
        calls, state = [], {"running": False}

        class H(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code, obj=None):
                body = json.dumps(obj).encode() if obj is not None else b""
                self.send_response(code); self.send_header("Content-Length", str(len(body))); self.end_headers()
                self.wfile.write(body)

            def _auth(self):
                if self.headers.get("Authorization") != 'MediaBrowser Token="good-key"':
                    self._send(401); return False
                return True

            def do_GET(self):
                if not self._auth():
                    return
                if self.path == "/System/Info":
                    return self._send(200, {"ServerName": "Test-Server", "Version": "12.4.0"})
                if self.path == "/Library/VirtualFolders":
                    return self._send(200, [
                        {"Name": "Music", "CollectionType": "music", "ItemId": "m1",
                         "Locations": [r"C:\\Music\\MUSIC PLAYLISTS FULL"], "RefreshStatus": "Idle"},
                        {"Name": "Movies", "CollectionType": "movies", "ItemId": "v1", "Locations": [r"D:\\Movies"],
                         "RefreshStatus": "Active" if state["running"] else "Idle",
                         "RefreshProgress": 40.0 if state["running"] else None},
                        {"Name": "TV Shows", "CollectionType": "tvshows", "ItemId": "t1", "Locations": [r"D:\\TV"]}])
                if self.path.startswith("/Items?IncludeItemTypes=Playlist"):
                    return self._send(200, {"Items": [
                        {"Id": "p1", "Name": "ESPAÑOL", "Path": r"C:\\Music\\Playlists\\ESPAÑOL.m3u8"},
                        {"Id": "p2", "Name": "Chill", "Path": r"C:\\Music\\Playlists\\Chill.m3u8"}]})
                if self.path.startswith("/ScheduledTasks"):
                    return self._send(200, [{"Key": "RefreshLibrary", "State": "Running" if state["running"] else "Idle",
                                             "CurrentProgressPercentage": 40.0 if state["running"] else None}])
                self._send(404)

            def do_POST(self):
                if not self._auth():
                    return
                calls.append(self.path)
                state["running"] = True
                self._send(204)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{srv.server_address[1]}"
        try:
            with self.assertRaises(jellyfin.JellyfinError):
                jellyfin.Jellyfin(url, "bad-key").libraries()
            jf = jellyfin.Jellyfin(url, "good-key")
            self.assertIn("Test-Server", jf.server_name())
            libs = jf.libraries()
            self.assertEqual([l.kind for l in libs], ["music", "movies", "tvshows"])
            self.assertEqual(jf.find_library("movies").name, "Movies")
            self.assertEqual(jf.find_library("TV Shows").id, "t1")
            self.assertEqual(jf.music_library(r"C:\\Music\\MUSIC PLAYLISTS FULL").id, "m1")
            self.assertEqual(jf.music_library(r"M:\\MUSIC PLAYLISTS FULL").id, "m1")   # other PC: first music library
            self.assertFalse(jf.state().running)
            jf.scan(jf.find_library("movies"))
            self.assertTrue(calls[-1].startswith("/Items/v1/Refresh?Recursive=true"))
            self.assertIn("ReplaceAllMetadata=false", calls[-1])
            st = jf.state()
            self.assertTrue(st.running); self.assertEqual(st.percent, 40.0)
            jf.scan_all()
            self.assertEqual(calls[-1], "/Library/Refresh")
            self.assertEqual(jf.refresh_playlists(["español"]), ["ESPAÑOL"])
            self.assertTrue(calls[-1].startswith("/Items/p1/Refresh?Recursive=false&MetadataRefreshMode=FullRefresh"))
            self.assertIn("ReplaceAllImages=false", calls[-1])
            self.assertEqual(sorted(jf.refresh_playlists("all")), ["Chill", "ESPAÑOL"])
        finally:
            srv.shutdown(); srv.server_close()
        with self.assertRaises(jellyfin.JellyfinError):
            jellyfin.Jellyfin("http://127.0.0.1:9", "good-key").libraries()     # nothing listening

    def test_key_is_stored_encrypted(self):
        tmp = tempfile.mkdtemp(prefix="tarab-jf-")
        try:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                from musiclib import botconfig, jellyfin
                self.assertFalse(jellyfin.configured())
                botconfig.save_secret("jellyfin_key", "abc123secret")
                with open(os.path.join(tmp, "MusicLibraryTidy", "jellyfin_key.bin"), "rb") as f:
                    self.assertNotIn(b"abc123secret", f.read())
                self.assertEqual(botconfig.load_secret("jellyfin_key"), "abc123secret")
                self.assertTrue(jellyfin.configured())
                with mock.patch.object(jellyfin.SCHEDULER, "request") as req:
                    self.assertIn("about a minute", jellyfin.autoscan_music(None))
                    req.assert_called_once()
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class SearchTests(unittest.TestCase):
    def test_best_music_match_first_then_videos_without_duplicates(self):
        import json as _json
        tools = dl.Tools("yt-dlp.exe", "ffmpeg.exe", "deno", "deno.exe")

        def fake_run(args, timeout=None, on_line=None):
            url = args[-1]
            if url.startswith("https://music.youtube.com/search"):
                self.assertIn("q=tems+higher", url)
                return 0, _json.dumps({"entries": [{"id": "RDAMVMAAAAAAAAAAA", "title": None},
                                                   {"id": "AAAAAAAAAAA", "title": "Higher"},
                                                   {"id": "BBBBBBBBBBB", "title": "Higher (remix)"}]}), ""
            self.assertEqual(url, "ytsearch5:tems higher")
            return 0, _json.dumps({"entries": [
                {"id": "AAAAAAAAAAA", "title": "Tems - Higher", "channel": "Tems", "duration": 196},
                {"id": "CCCCCCCCCCC", "title": "Tems - Higher (Lyrics)", "channel": "lyrics", "duration": 197}]}), ""

        def fake_probe(link, t, timeout=120):
            return dl.Probe("Higher", "video", [dl.Entry(link.video_id, "Higher", "Tems", 196.0, link.url)])
        with mock.patch.object(dl, "_run", fake_run), mock.patch.object(dl, "probe", fake_probe):
            res = dl.search("  tems   higher ", tools)
        self.assertEqual([r.id for r in res], ["AAAAAAAAAAA", "CCCCCCCCCCC"])     # same video not listed twice
        self.assertEqual(res[0].source, "YouTube Music")
        self.assertEqual(res[0].url, "https://music.youtube.com/watch?v=AAAAAAAAAAA")
        self.assertEqual(res[0].label(), "Higher — Tems  (3:16)")
        self.assertEqual(dl.parse_link(res[0].url).video_id, "AAAAAAAAAAA")       # feeds the normal download
        with self.assertRaises(dl.DownloadError):
            dl.search("   ", tools)


class CleanEnvTests(unittest.TestCase):
    def test_new_copies_get_their_own_temp_folder(self):
        from musiclib import updater
        with mock.patch.dict(os.environ, {"_PYI_APPLICATION_HOME_DIR": r"C:\\x\\_MEI1", "_PYI_ARCHIVE_FILE": "a",
                                          "_PYI_PARENT_PROCESS_LEVEL": "1", "_MEIPASS2": "b"}):
            env = updater.clean_env()
        self.assertFalse([k for k in env if k.upper().startswith(("_PYI", "_MEIPASS"))])
        self.assertEqual(env["PYINSTALLER_RESET_ENVIRONMENT"], "1")


class ScanSchedulerTests(unittest.TestCase):
    """Several changes in a row lead to one music scan, and never while Jellyfin is already scanning."""

    def test_one_scan_after_quiet_and_waits_for_running_scan(self):
        import time as _t
        from musiclib import jellyfin
        calls, state = [], {"running": False, "polls": 0}

        class FakeJF:
            def __init__(self, *a, **k):
                pass

            def state(self):
                state["polls"] += 1
                return jellyfin.ScanState(state["running"], 50.0 if state["running"] else None, [])

            def music_library(self, root):
                return jellyfin.Library("m1", "Music", "music", [], None, "Idle")

            def scan(self, lib):
                calls.append(lib.id)

            def scan_all(self):
                calls.append("all")

            def send_covers(self, wanted):
                return []

            def refresh_playlists(self, names):
                refreshed.append(names)
                return list(names) if names != "all" else ["*"]

        refreshed = []
        sched = jellyfin._MusicScanScheduler()
        with mock.patch.object(jellyfin, "Jellyfin", FakeJF), \
                mock.patch.object(jellyfin, "QUIET_SECONDS", 0.3), mock.patch.object(jellyfin, "POLL_SECONDS", 0.2), \
                mock.patch.object(jellyfin, "PLAYLIST_SETTLE_SECONDS", 0.05):
            for _ in range(5):                       # a burst of edits
                sched.request("root"); _t.sleep(0.05)
            _t.sleep(1.0)
            self.assertEqual(calls, ["m1"])          # one scan, not five
            self.assertFalse(sched.pending)
            state["running"] = True                  # Jellyfin busy: the next request waits
            sched.request("root"); _t.sleep(1.0)
            self.assertEqual(calls, ["m1"])
            state["running"] = False
            _t.sleep(0.8)
            self.assertEqual(calls, ["m1", "m1"])     # asked once it finished
            sched.request("root"); sched.flush()      # closing the app: ask now
            self.assertEqual(calls, ["m1", "m1", "m1"])
            started = []
            sched.on_started = lambda jf, name, pls: started.append((name, pls))
            sched.request("root"); self.assertTrue(sched.cancel())   # /scan replaces a waiting scan
            _t.sleep(0.6)
            self.assertEqual(len(calls), 3)
            sched.request("root", ["ESPAÑOL"]); sched.request("root", ["Chill"]); _t.sleep(1.0)
            self.assertEqual(started, [("Music", ["Chill", "ESPAÑOL"])])   # the bot is told when it starts
            self.assertEqual(refreshed, [["Chill", "ESPAÑOL"]])            # changed playlists re-read after it

    def test_bot_posts_when_automatic_scan_starts_and_ends(self):
        import threading as _th
        from musiclib import jellyfin
        from musiclib.bot import MusicBot
        sent = []

        class Msg:
            def __init__(self, text):
                self.text = [text]

            async def edit(self, content=None, **k):
                self.text.append(content)

        class Chan:
            async def send(self, text, **k):
                m = Msg(text); sent.append(m); return m

        class JF:
            def state(self):
                return jellyfin.ScanState(False, None, [])

        async def go():
            b = MusicBot({"library_root": tempfile.gettempdir(), "owner_id": 1, "channel_id": 2}, True)
            b.get_channel = lambda cid: Chan() if cid == 2 else None
            b._scan_loop = asyncio.get_running_loop()
            real_sleep = asyncio.sleep
            with mock.patch("musiclib.bot.asyncio.sleep", lambda s: real_sleep(0)):
                t = _th.Thread(target=b._auto_scan_started, args=(JF(), "Music")); t.start(); t.join()
                for _ in range(50):
                    await real_sleep(0.02)
                    if sent and sent[0].text[-1].startswith("✅"):
                        break
            await b.close()
        asyncio.run(go())
        self.assertTrue(sent[0].text[0].startswith("🔄 Jellyfin started scanning **Music**"))
        self.assertTrue(sent[0].text[-1].startswith("✅ Jellyfin finished scanning **Music**"))


class BotWiringTests(unittest.TestCase):
    def test_token_roundtrip_and_commands(self):
        tmp = tempfile.mkdtemp(prefix="musiclib-cfg-")
        try:
            with mock.patch.dict(os.environ, {"APPDATA": tmp}):
                from musiclib import botconfig
                botconfig.save_token("MTIzNDU2Nzg5MDEyMzQ1Njc4.abc.def")
                with open(os.path.join(tmp, "MusicLibraryTidy", "discord_token.bin"), "rb") as f:
                    self.assertNotIn(b"MTIz", f.read())          # encrypted on disk
                self.assertEqual(botconfig.load_token(), "MTIzNDU2Nzg5MDEyMzQ1Njc4.abc.def")
                from musiclib.gui_phone import app_id_from_token
                self.assertEqual(app_id_from_token(botconfig.load_token()), "123456789012345678")
                botconfig.update(library_root=tmp, channel_id=5)
                self.assertEqual(botconfig.load()["channel_id"], 5)

                from musiclib.bot import MusicBot

                async def build():
                    b = MusicBot(botconfig.load(), True)
                    names = sorted(c.name for c in b.tree.get_commands())
                    why = [b.allowed(1, 5), ]
                    await b.close()
                    return names, why
                names, why = asyncio.run(build())
                self.assertEqual(names, ["add", "addto", "cover", "link", "move", "newplaylist", "playlists", "remove", "rename", "scan", "search", "show", "status", "undo", "update"])
                self.assertIn("owner", why[0])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class ArtTests(unittest.TestCase):
    """Album art for the window: shared between songs, loaded in the background, let go before files move."""

    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from musiclib import art, tags
        from PySide6.QtCore import QBuffer
        from PySide6.QtGui import QColor, QImage
        self.art = art
        img = QImage(900, 900, QImage.Format_RGB32); img.fill(QColor("#336699"))
        b = QBuffer(); b.open(QBuffer.WriteOnly); img.save(b, "PNG")
        self.pic, self.reads = bytes(b.data()), []
        self.gate = threading.Event(); self.gate.set()
        art._KEY.clear(); art._JPEG.clear(); art._THUMBS.clear()

        def read(path):
            self.reads.append(path)
            self.gate.wait(5)
            return None if "none" in path else self.pic
        p = mock.patch.object(tags, "read_cover", read); p.start(); self.addCleanup(p.stop)

    def spin(self, until):
        end = time.time() + 5
        while not until() and time.time() < end:
            self.app.processEvents(); time.sleep(.005)
        self.assertTrue(until())

    def test_same_cover_is_kept_once_and_small(self):
        a, b = self.art.song_art("x/أغنية.mp3"), self.art.song_art("x/b.mp3")
        self.assertEqual((a.width(), b.width()), (300, 300))
        self.assertEqual(len(self.art._JPEG), 1)
        self.assertIsNone(self.art.song_art("x/none.mp3"))
        self.art.song_art("x/none.mp3")
        self.assertEqual(len(self.reads), 3)

    def test_lists_never_wait_for_a_file(self):
        self.gate.clear()
        self.assertIsNone(self.art.thumb("y/a.mp3", 80))        # comes back at once, though the file is slow
        self.gate.set()
        self.spin(lambda: self.art.thumb("y/a.mp3", 80) is not None)
        self.assertEqual(self.art.thumb("y/a.mp3", 80).width(), 80)

    def test_hold_waits_for_the_open_file_and_stops_new_ones(self):
        self.gate.clear()
        self.art.thumb("z/a.mp3", 80)
        self.spin(lambda: self.reads)
        threading.Timer(.1, self.gate.set).start()
        self.art.LOADER.hold()
        try:
            self.assertFalse(self.art.LOADER._busy)
            self.art.thumb("z/b.mp3", 80); time.sleep(.1)
            self.assertEqual(self.reads, ["z/a.mp3"])
        finally:
            self.art.LOADER.resume()
        self.spin(lambda: len(self.reads) == 2)

    def test_playlist_cover_is_read_once_until_it_changes(self):
        from musiclib import gui_shell
        from musiclib.playlists import EditablePlaylist
        tmp = tempfile.mkdtemp(); self.addCleanup(shutil.rmtree, tmp, True)
        cover = os.path.join(tmp, "عربي-poster.png")
        with open(cover, "wb") as f:
            f.write(self.pic)

        def playlist():
            return EditablePlaylist(name="عربي", path=os.path.join(tmp, "عربي.m3u8"), entries=["x/none.mp3"])
        pl = playlist()
        first = gui_shell.playlist_jpeg(pl)
        self.assertTrue(first)
        with mock.patch.object(EditablePlaylist, "cover_path", side_effect=AssertionError("looked again")):
            self.assertIs(gui_shell.playlist_jpeg(pl), first)
        with mock.patch.object(self.art, "_shrink", side_effect=AssertionError("read again")):
            self.assertIs(gui_shell.playlist_jpeg(playlist()), first)      # after a rescan: same file
        from PySide6.QtGui import QColor, QImage
        img = QImage(400, 400, QImage.Format_RGB32); img.fill(QColor("#ff0000")); img.save(cover)
        self.assertNotEqual(gui_shell.playlist_jpeg(playlist()), first)    # a new picture (e.g. from Discord)
        pl.remove_cover = True
        self.assertIsNone(gui_shell.playlist_jpeg(pl))


class PlayQueueTests(unittest.TestCase):
    def queue(self, n=6, at=0, shuffle=False):
        from musiclib.playqueue import PlayQueue
        q = PlayQueue(); q.set_shuffle(shuffle)
        q.start([f"C:/m/أغنية {i}.mp3" for i in range(n)], at, "Playlist: عربي")
        return q

    def test_shuffle_plays_every_song_once(self):
        for _ in range(20):
            q = self.queue(shuffle=True, at=2)
            seen = [q.index]
            while q.advance():
                seen.append(q.index)
            self.assertEqual(sorted(seen), list(range(6)))
            self.assertTrue(q.advance())                    # Next after the end: another round

    def test_shuffle_with_repeat_never_plays_one_twice_in_a_row(self):
        for _ in range(30):
            q = self.queue(3, shuffle=True)
            for _ in range(12):
                last = q.index
                self.assertTrue(q.advance(repeat=True))
                self.assertNotEqual(q.index, last)

    def test_previous_goes_back_through_a_shuffle_and_next_forward_again(self):
        q = self.queue(shuffle=True)
        order = [q.index]
        for _ in range(4):
            q.advance(); order.append(q.index)
        back = [order[-1]]
        while q.back():
            back.append(q.index)
        self.assertEqual(back, order[::-1])
        again = [q.index]
        for _ in range(4):
            q.advance(); again.append(q.index)
        self.assertEqual(again, order)

    def test_queued_songs_come_first_then_the_list_goes_on(self):
        q = self.queue(at=1)
        q.upnext = ["a", "b"]
        got = []
        for _ in range(4):
            q.advance(); got.append(q.current)
        self.assertEqual(got, ["a", "b", q.items[2], q.items[3]])
        q.upnext = ["a"]; q.advance(); q.back()
        self.assertEqual(q.current, q.items[3])

    def test_saved_and_moved(self):
        import json
        from musiclib.playqueue import PlayQueue
        from musiclib.util import norm_path
        q = self.queue(shuffle=True); q.upnext = [q.items[5]]; q.advance()
        r = PlayQueue.from_dict(json.loads(json.dumps(q.to_dict())))
        self.assertEqual(r.to_dict(), q.to_dict())
        r.moved({norm_path(q.items[5]): "D:/new.mp3"})
        self.assertEqual((r.current, r.items[5]), ("D:/new.mp3", "D:/new.mp3"))
        with self.assertRaises(ValueError):
            PlayQueue.from_dict({**q.to_dict(), "index": 99})


class RefusedVersionTests(unittest.TestCase):
    """YouTube refuses one version of a song (age limit, bot check): say why and offer the others."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _svc = ServiceTests._svc
    AGE = "ERROR: [youtube] %s: Sign in to confirm your age. This video may be inappropriate for some users."
    BOT = "ERROR: [youtube] %s: Sign in to confirm you’re not a bot. Use --cookies"

    def _download(self, urls, out_dir, tools, progress=None, timeout=3600):
        ok = [u for u in urls if u.rsplit("=", 1)[1] not in self.refuse]
        files, _ = ServiceTests._download(self, ok, out_dir, tools, progress)
        return files, [dl._explain(self.refuse[v] % v) for v in (u.rsplit("=", 1)[1] for u in urls) if v in self.refuse]

    def _results(self, *ids):
        return [dl.SearchResult(i, self.fake_videos[i]["title"], "Toño Rosario", 6,
                                f"https://www.youtube.com/watch?v={i}") for i in ids]

    def _run(self, go, search=None):
        from musiclib import bot as botmod
        A, B, C = "A" * 11, "B" * 11, "C" * 11
        self.fake_videos = {i: {"title": f"Kulikitaka {i[0]}", "artist": "Toño Rosario"} for i in (A, B, C)}
        self.searched = []

        def fake_search(query, tools, limit=5, timeout=90):
            self.searched.append(query)
            return self._results(A, B, C)

        async def outer():
            b = botmod.MusicBot({"library_root": self.root, "owner_id": 1, "channel_id": 2}, True)
            b.service = self._svc()
            ch = FakeChannel()
            send = ch.send

            async def with_channel(content=None, **k):
                m = await send(content, **k)
                m.channel = ch
                return m
            ch.send = with_channel
            with mock.patch.object(dl, "search", fake_search):
                await go(b, ch, botmod, A, B, C)
            await b.close()
        asyncio.run(outer())

    def _pick(self, view, i, ch):
        view.pick._values = [str(i)]
        return view._picked(FakeInteraction(ch))

    def test_reasons(self):
        for text, kind in ((self.AGE % ("x" * 11), dl.AGE), (self.BOT % ("x" * 11), dl.BOT),
                           ("ERROR: [youtube] xxxxxxxxxxx: The page is restricted in your country", "")):
            p = dl._explain(text)
            self.assertEqual((p.kind, p.video_id), (kind, "x" * 11))
        self.assertIn("age-restricted", dl._explain(self.AGE % ("x" * 11)))
        self.assertNotIn("few minutes", dl._explain(self.AGE % ("x" * 11)))
        self.assertIn("bot check", dl._explain(self.BOT % ("x" * 11)))

    def test_age_limit_offers_the_other_results_without_a_new_search(self):
        async def go(b, ch, botmod, A, B, C):
            self.refuse = {A: self.AGE}
            await self._pick(botmod.SearchView(b, "kulikitaka", self._results(A, B, C), "Gym Mix"), 0, ch)
            self.assertIn("age-restricted", ch.sent[0].last["content"])
            offer = ch.sent[1].last["view"]
            self.assertIn("age-restricted", ch.sent[1].last["content"])
            self.assertEqual([r.id for r in offer.results], [B, C])
            self.assertEqual((offer.playlist, self.searched), ("Gym Mix", []))
            await self._pick(offer, 0, ch)                          # the next one works: the normal card
            card = ch.sent[-1].last["view"]
            self.assertIsInstance(card, botmod.ProposalView)
            self.assertEqual([p.name for p in card.prop.playlists], ["Gym Mix"])
        self._run(go)

    def test_bot_check_keeps_the_same_one_last(self):
        async def go(b, ch, botmod, A, B, C):
            self.refuse = {A: self.BOT}
            await self._pick(botmod.SearchView(b, "kulikitaka", self._results(A, B, C), ""), 0, ch)
            self.assertEqual([r.id for r in ch.sent[1].last["view"].results], [B, C, A])
            self.assertIn("same version again", ch.sent[1].last["content"])
        self._run(go)

    def test_a_pasted_link_searches_by_its_title(self):
        async def go(b, ch, botmod, A, B, C):
            self.refuse = {A: self.AGE}
            await b.run_add(f"https://www.youtube.com/watch?v={A}", "", await ch.send("…"))
            self.assertEqual(self.searched, ["Toño Rosario Kulikitaka A"])
            self.assertEqual([r.id for r in ch.sent[1].last["view"].results], [B, C])
        self._run(go)

    def test_song_list_adds_the_rest_and_offers_versions_for_the_refused_one(self):
        async def go(b, ch, botmod, A, B, C):
            self.refuse = {A: self.AGE}
            gym = b.service.exact_playlist("Gym Mix")
            songs = [botmod.ListedSong("kuli", [gym], self._results(A, C), 0),
                     botmod.ListedSong("other", [], self._results(B), 0)]
            await botmod.SongListView(b, songs, [])._download(FakeInteraction(ch))
            card, offer = ch.sent[0].last["view"], ch.sent[1].last["view"]
            self.assertIn("that version is age-restricted", card.embed().description)
            self.assertEqual(len(card.prop.items), 1)
            self.assertEqual(([r.id for r in offer.results], offer.playlist), ([C], "Gym Mix"))
        self._run(go)


class RenameSongTests(unittest.TestCase):
    """The Rename song button on the card, before anything is added."""
    setUp = ServiceTests.setUp
    tearDown = ServiceTests.tearDown
    _probe = ServiceTests._probe
    _download = ServiceTests._download
    _svc = ServiceTests._svc
    _names = SeveralPlaylistsTests._names

    def _card(self, go):
        from musiclib import bot as botmod
        self.fake_videos = {"A" * 11: {"title": "TOÑO ROSARIO KULIKITAKA (2003) L.R.E.", "channel": "LARADIO"},
                            "B" * 11: {"title": "Song B", "artist": "Band B"}}

        async def outer():
            b = botmod.MusicBot({"library_root": self.root, "owner_id": 1, "channel_id": 2}, True)
            b.service = self._svc()

            async def after(playlists=None):
                return ""
            b.jellyfin_after_change = after
            await go(b, FakeChannel())
            await b.close()
        asyncio.run(outer())

    async def _fill(self, modal, title, artist, album=None):
        modal.song._value, modal.artist._value = title, artist
        modal.album._value = modal.album.default if album is None else album
        it = FakeInteraction()
        await modal.on_submit(it)
        return it.edits[-1]

    def test_one_song_renamed_then_added(self):
        async def go(b, ch):
            status = await ch.send("…")
            await b.run_add("https://www.youtube.com/watch?v=" + "A" * 11, "Gym Mix", status)
            card = status.last["view"]
            it = FakeInteraction()
            await card._rename(it)
            self.assertEqual(it.modal.song.default, "TOÑO ROSARIO KULIKITAKA (2003) L.R.E.")
            shown = await self._fill(it.modal, "  كوليكيتاكا /  Kulikitaka ", "Toño Rosario")
            self.assertIs(shown["view"], card)
            self.assertIn("Renamed to **كوليكيتاكا / Kulikitaka** — Toño Rosario", shown["content"])
            self.assertIn("Toño Rosario – كوليكيتاكا / Kulikitaka", shown["embed"].description)
            bad = await self._fill(it.modal, "   ", "x")
            self.assertIn("needs a title", bad["content"])
            await card._add(FakeInteraction())
        self._card(go)
        lib = scan(self.root)
        t = next(t for t in lib.tracks.values() if "Kulikitaka" in (t.title or ""))
        self.assertEqual((t.title, t.artist, t.album), ("كوليكيتاكا / Kulikitaka", "Toño Rosario",
                                                        "كوليكيتاكا / Kulikitaka"))
        self.assertEqual(t.youtube_id, "A" * 11)            # still recognised as the same video
        self.assertIn("Kulikitaka", self._names("Gym Mix")[-1])

    def test_several_songs_pick_which(self):
        async def go(b, ch):
            status = await ch.send("…")
            await b.run_add("https://www.youtube.com/playlist?list=PL1234567890", "", status)
            card = status.last["view"]
            it = FakeInteraction()
            await card._rename(it)
            picker = it.edits[-1]["view"]
            sel = picker.children[0]
            n = next(o.value for o in sel.options if "Song B" in o.label)
            sel._values = [n]
            it = FakeInteraction()
            await sel.callback(it)
            shown = await self._fill(it.modal, "Better Name", "Band B", "The Album")
            self.assertIn("Band B – Better Name", shown["embed"].description)
            self.assertIn("TOÑO ROSARIO KULIKITAKA", shown["embed"].description)
            self.assertEqual({i.track.album for i in card.prop.items if i.track.title == "Better Name"}, {"The Album"})
            b.service.cancel(card.prop.id)
            late = await self._fill(it.modal, "Too Late", "x")
            self.assertIn("no longer waiting", late["content"])
        self._card(go)


class SoundCloudTests(unittest.TestCase):
    TOOLS = dl.Tools("yt-dlp.exe", "ffmpeg.exe", "deno", "deno.exe")

    def test_links(self):
        l = dl.parse_link("https://m.soundcloud.com/some-one/my_great-song?si=abc&utm_source=x Gym Mix")
        self.assertEqual((l.url, l.kind, l.rest, l.name),
                         ("https://soundcloud.com/some-one/my_great-song", "video", "Gym Mix", "my great song"))
        self.assertEqual(dl.parse_link("https://soundcloud.com/a/b/s-XyZ").url, "https://soundcloud.com/a/b/s-XyZ")
        self.assertEqual(dl.parse_link("https://soundcloud.com/a/sets/mix?si=1").kind, "playlist")
        for no in ("https://soundcloud.com/a", "https://soundcloud.com/a/likes", "https://soundcloud.com/discover/x",
                   "https://soundcloud.com/a/sets", "https://evil.example/soundcloud.com/a/b"):
            self.assertIsNone(dl.parse_link(no), no)

    def test_share_link_only_leads_to_soundcloud(self):
        for real, ok in (("https://soundcloud.com/a/sets/mix?x=1", True), ("https://evil.example/a/b", False),
                         ("https://www.youtube.com/watch?v=AAAAAAAAAAA", False)):
            r = mock.MagicMock()
            r.__enter__.return_value.geturl.return_value = real
            link = dl.parse_link("https://on.soundcloud.com/AbC12")
            with mock.patch("musiclib.net.urlopen", return_value=r):
                if ok:
                    dl._follow_short(link)
                    self.assertEqual((link.url, link.kind), ("https://soundcloud.com/a/sets/mix", "playlist"))
                else:
                    self.assertRaises(dl.DownloadError, dl._follow_short, link)

    def _search(self, cloud, youtube_ok=True):
        import json as _json

        def run(args, timeout=None, on_line=None):
            if args[-1].startswith("scsearch"):
                if isinstance(cloud, Exception):
                    raise cloud
                return 0, _json.dumps({"entries": cloud}), ""
            if args[-1].startswith("ytsearch") and youtube_ok:
                return 0, _json.dumps({"entries": [{"id": "AAAAAAAAAAA", "title": "Song"}]}), ""
            return 1, "", "ERROR: nope"
        with mock.patch.object(dl, "_run", run):
            return dl.search("song", self.TOOLS)

    def test_search_lists_soundcloud_last_and_survives_without_it(self):
        sc = [{"id": "123", "title": "Song (Remix)", "uploader": "DJ", "duration": 61.5,
               "webpage_url": "https://soundcloud.com/dj/song-remix"}]
        res = self._search(sc)
        self.assertEqual([(r.id, r.source, r.mark) for r in res],
                         [("AAAAAAAAAAA", "YouTube", "▶️"), ("sc:123", "SoundCloud", "☁️")])
        self.assertEqual(dl.parse_link(res[1].url).kind, "video")
        self.assertEqual([r.id for r in self._search([])], ["AAAAAAAAAAA"])
        import subprocess
        slow = subprocess.TimeoutExpired("yt-dlp", 30)
        self.assertEqual([r.id for r in self._search(slow)], ["AAAAAAAAAAA"])
        self.assertEqual([r.id for r in self._search(sc, youtube_ok=False)], ["sc:123"])

    def test_refusals(self):
        p = dl._explain("ERROR: [soundcloud] 1449081418: This video is DRM protected")
        self.assertEqual((p.kind, p.video_id), (dl.LOCKED, "sc:1449081418"))
        self.assertIn("copy-protected", p)
        p = dl._explain("ERROR: [soundcloud] 5: Requested format is not available. Use --list-formats")
        self.assertEqual(p.kind, dl.LOCKED)
        self.assertIn("preview", p)
        keep = [dl.SearchResult("sc:5", "x", "", 0, ""), dl.SearchResult("AAAAAAAAAAA", "y", "", 0, "")]
        self.assertEqual([r.id for r in dl.other_versions(keep, p)], ["AAAAAAAAAAA"])

    def test_playlist_names_and_metadata(self):
        import json as _json
        d = {"_type": "playlist", "title": "Mix", "entries": [
            {"id": "1", "ie_key": "Soundcloud", "url": "https://soundcloud.com/a/first-song"},
            {"id": "2", "ie_key": "Soundcloud", "url": "https://api-v2.soundcloud.com/tracks/2"}]}
        with mock.patch.object(dl, "_run", return_value=(0, _json.dumps(d), "")):
            pr = dl.probe(dl.parse_link("https://soundcloud.com/a/sets/mix"), self.TOOLS)
        self.assertEqual([(e.id, e.title) for e in pr.entries], [("sc:1", "first song"), ("sc:2", "a SoundCloud track")])
        m = dl.clean_metadata({"id": "9", "extractor_key": "Soundcloud", "title": "فيروز - نسّم علينا", "uploader": "x",
                               "track": "فيروز - نسّم علينا", "webpage_url": "https://soundcloud.com/x/y"})
        self.assertEqual((m["artist"], m["title"]), ("فيروز", "نسّم علينا"))
        from musiclib.tags import SOUNDCLOUD_RE, YOUTUBE_RE
        self.assertEqual(SOUNDCLOUD_RE.search(m["url"]).group(1), "9")      # recognised when sent again
        self.assertIsNone(YOUTUBE_RE.search(m["url"]))


class AddExistingSongTests(unittest.TestCase):
    """/addto and pasted file paths: a song from the library goes into playlists, nothing is downloaded."""
    tearDown = ServiceTests.tearDown
    _names = SeveralPlaylistsTests._names

    def setUp(self):
        ServiceTests.setUp(self)
        from mutagen.mp4 import MP4
        d = os.path.join(self.root, "Library", "Frank Ocean", "Summer Remains")
        os.makedirs(d)
        self.song = os.path.join(d, "Frank Ocean -  Summer Remains.m4a")
        shutil.copy2(OPEN_ROAD, self.song)
        f = MP4(self.song)                      # tags that don't look like the file's name
        f.tags.clear()
        f["\xa9nam"], f["\xa9ART"] = ["Frank Ocean - Summer Remains (Mastered) 2018"], ["HackTM"]
        f.save()

    def test_paths_from_another_pc(self):
        svc = MusicService(self.root)
        tail = r"Library\Frank Ocean\Summer Remains"
        for p in (self.song, f'"{self.song}"', "M:\\MUSIC\\" + tail + r"\Frank Ocean -  Summer Remains.m4a",
                  r"\\10.0.0.9\share\x" + "\\" + tail + r"\Frank Ocean - Summer Remains.m4a",
                  "M:/MUSIC/Library/frank ocean/Summer Remains/Frank Ocean -  Summer Remains.m4a",
                  "M:\\MUSIC\\" + tail, "M:\\MUSIC\\" + tail + "\\"):
            self.assertEqual(svc.resolve_song(p, None), (self.song, []), p)
        for p in (r"C:\Windows\notepad.exe", r"M:\MUSIC\Library\Frank Ocean\Other.m4a", "C:\\"):
            self.assertEqual(svc.resolve_song(p, None), (None, []), p)
        self.assertEqual(svc.resolve_song("summer remains frank", None)[0], self.song)   # words in any order

    def _run(self, go):
        from musiclib import botconfig  # noqa: F401
        from musiclib.bot import MusicBot

        async def outer():
            b = MusicBot({"library_root": self.root, "owner_id": 1, "channel_id": 2}, True)

            async def after(playlists=None):
                return ""
            b.jellyfin_after_change = after
            await go(b, FakeChannel())
            await b.close()
        asyncio.run(outer())

    def test_message_with_a_path(self):
        before = snapshot(self.root)

        async def go(b, ch):
            msg = mock.Mock(content=f'"{self.song}" > Summer Mix', attachments=[], channel=ch)
            msg.author.bot, msg.author.id, ch.id = False, 1, 2
            await b.on_message(msg)
            card = ch.sent[-1].last["view"]
            self.assertIn("HackTM - Frank Ocean - Summer Remains", card.embed().title)
            self.assertNotIn("Rename song", [getattr(c, "label", None) for c in card.children])
            self.assertEqual(snapshot(self.root), before)           # nothing until Add
            await card._add(FakeInteraction())
            self.assertIn("Added to **Summer Mix**", card.result)
        self._run(go)
        self.assertEqual(self._names("Summer Mix"), [os.path.basename(self.song)])
        self.assertTrue(os.path.isfile(self.song))
        svc = MusicService(self.root)
        self.assertEqual(svc.undo(svc.last_batch()["id"]), [])
        self.assertFalse(os.path.exists(os.path.join(self.root, "Playlists", "Summer Mix.m3u8")))

    def test_card_needs_a_playlist_and_unknown_or_unclear_songs_are_explained(self):
        async def go(b, ch):
            before = snapshot(self.root)
            await b.run_add_existing("summer remains", "", ch)
            card = ch.sent[-1].last["view"]
            self.assertTrue(card.add_btn.disabled)
            card._change(add=[b.service.playlists()[0]])
            self.assertFalse(card.add_btn.disabled)
            it = FakeInteraction()
            await card._cancel(it)
            self.assertNotIn("download", it.edits[-1]["content"])
            await b.run_add_existing("no such song at all", "", ch)
            self.assertIn("can't find", ch.sent[-1].last["content"])
            await b.run_add_existing("a", "", ch)
            self.assertIn("Several songs match", ch.sent[-1].last["content"])
            self.assertEqual(snapshot(self.root), before)
        self._run(go)

    def test_command_is_registered(self):
        async def go(b, ch):
            from musiclib.bot import register_commands
            if not b.tree.get_command("addto"):
                register_commands(b)
            cmd = b.tree.get_command("addto")
            self.assertEqual([p.name for p in cmd.parameters], ["song", "playlist"])
            self.assertLessEqual(len(b.tree.get_commands()), 100)
        self._run(go)


if __name__ == "__main__":
    unittest.main()
