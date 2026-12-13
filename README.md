# Tarab

A Windows desktop app that turns a "one folder per playlist" music collection, such as the one
Spotify Downloader creates, into a library with **one copy of each song** and **playlists stored as
`.m3u8` files**. It was written for a Jellyfin music library, but it works with any player that reads `.m3u8` files.

```
MUSIC\                                  MUSIC\
  MUSIC PLAYLISTS FULL\                   Library\
    Road Trip\  (song A, B, C)    ──►        Artist\Album\01 - Song.m4a   (each song once)
    Gym Mix\    (song A, D)               Playlists\
    Road Trip.m3u                            Road Trip.m3u8   Road Trip-poster.jpg
                                             Gym Mix.m3u8
                                          .musiclib\   (quarantine, undo log, cache – hidden from Jellyfin)
```

**Safety first**
- Nothing changes until you have seen a full **preview** of every operation and clicked **Apply**.
- Nothing is overwritten, ever. A plan that would overwrite a file is refused.
- Duplicates you remove are **moved to a quarantine folder**, not deleted. You can restore them,
  send them to the Recycle Bin, or permanently delete them, and the app asks you first.
- Every applied batch is written to an **undo log** as it runs, one step at a time. You can undo it later, even after a crash.
- Audio files already in your library are never modified: their tags are only read. The only files
  the app writes tags into are songs it has just downloaded from YouTube itself.
- Arabic and other non-Latin file names and tags are fully supported.

---

## Running it

**Portable exe:** copy `dist\Tarab.exe` anywhere, for example to the Desktop, and double-click it.
There is no installer and nothing to configure. It needs Windows 10 or 11, 64-bit.

**From source** (Python 3.12 or newer):

```powershell
py -3 -m venv $env:LOCALAPPDATA\mlt-venv
```
```powershell
& "$env:LOCALAPPDATA\mlt-venv\Scripts\python.exe" -m pip install -r requirements.txt
```
```powershell
& "$env:LOCALAPPDATA\mlt-venv\Scripts\python.exe" app.py
```

**Build the exe yourself:**

```powershell
powershell -ExecutionPolicy Bypass -File build.ps1
```

> Keep the virtual environment in a short folder, as shown above. Qt cannot load its plugin DLLs when
> the full path to them is longer than 260 characters, and the app then closes without an error message.

All dependencies are free and open source: PySide6/Qt (LGPL), mutagen (GPL-2), Send2Trash (BSD),
and PyInstaller for building. Nothing is sent over the network, and no account is needed.

---

## How to use it

The window has a sidebar: **Home** (your stats, playlists and recently added songs), **Songs** (every song,
with search; play, add to a playlist, remove), **Playlists** (your playlists as cards; click one to edit it),
**Clean up** (Overview, Duplicates, Organise folders, Quarantine & Undo) and **Settings** (music folder, adding
music, updates, Discord bot). Tarab reopens your music folder by itself the next time it starts.

**Playlists** look and work like a music streaming app: a big header coloured from the cover, a round
Play button, Shuffle, **+ Add songs** (search/YouTube, your library, files or a folder from your PC) and
**•••** (rename, cover, delete). The track list shows # · title with art and artist · album · time; drag
songs to reorder, right-click for Play / Add to playlist / Remove / Show in folder. Changes save straight
away; an **Undo** button appears at the bottom after each one. The sidebar's **Your Library** lists all
playlists.

**Listening:** double-click any song (Songs, a playlist, Recently added) to play it in the bar at the bottom:
play/pause (also the space bar and your keyboard's media keys), previous/next, shuffle, seek and volume. A
playlist's **Play** button plays it from the top. In **Clean up → Duplicates**, double-click one copy, then
another: the second continues at the same moment, so you can hear which one is censored or worse. Playlists
without their own cover picture show a mosaic of their songs' album art.


1. **Settings → Choose music folder…** and choose your music root, for example `C:\Users\<you>\Desktop\MUSIC`.
   The app scans every subfolder. Each folder that contains audio files counts as a playlist, and
   existing `.m3u`/`.m3u8` files are read too. The **Overview** tab shows what was found.
   The first scan creates the hidden `.musiclib` folder in the music root, which holds the tag cache
   and your decisions. Nothing else is written.

2. **Duplicates** tab: work through the groups. Each group shows path, playlist(s), format, size,
   bitrate, length, tags, ISRC or Spotify ID, and cover art; select a row to see its art. Then:
   - pick the copy to **keep** with the radio button. The other copies will be quarantined.
   - or click **These are NOT duplicates** to leave every copy alone.
   - **Play selected file** opens a copy in your normal player so you can compare.
   - **Use suggested copy for all undecided…** keeps the copy with the highest bitrate. Ties go to the
     copy with cover art, then the one with more tags. Groups matched only by file name are skipped,
     so check those yourself.
   Decisions are saved as you go, in `.musiclib\decisions.json`, and survive a rescan.

3. **Consolidate** tab: choose one of two options:
   - **Move into `Library\Artist\Album\NN - Title.ext`** (recommended), or
   - **leave the kept files where they are** and only quarantine duplicates and write playlists.
   Tick the folders to convert and click **Preview changes…**. The preview lists every move,
   quarantine, playlist write and folder removal, and you can save it as a text file. **Apply** asks once more.

   For each converted folder you get `Playlists\<folder name>.m3u8`. It lists **every** song that was in the
   folder, including songs whose copy in that folder was a duplicate, which now point to the kept copy.
   Song order comes from the folder's old `.m3u` if there is one, otherwise from the file names.
   The old `.m3u` is quarantined so that Jellyfin doesn't show the playlist twice. An image found in a
   playlist folder (`cover.jpg`, `folder.jpg`…) becomes that playlist's cover. Folders left empty are removed.

4. **Playlists** tab: create, rename and delete playlists. Add songs (with search), remove songs, and
   reorder them by drag & drop or with Move up/down. Set or remove a **cover image**. Changes stay
   pending (marked `*`) until **Preview & save…**.

   **Adding newly downloaded songs.** Select a playlist (or create one with *New playlist…*), then
   click **Add new downloaded songs… → Choose files… / Choose a folder…**. The files can be anywhere,
   for example the folder Spotify Downloader just wrote to. You can pick a whole re-downloaded playlist folder:
   the app works out which songs are new. Every file is checked against your library with the same
   rules as the Duplicates tab:
   - **new song**: it will be moved into `Library\Artist\Album\NN - Title.ext` and added to the playlist;
   - **already in your library**: the playlist points at the copy you already have, and the download
     goes to quarantine. You can choose *leave this download alone* instead, or *Add to library*
     to keep it as a separate song;
   - the same new song picked twice is stored only once;
   - songs already in the playlist are not added again (you can untick that).
   New entries show as `＋ new:` until you click **Preview & save…**. The preview then lists the moves,
   the quarantined duplicates and the updated `.m3u8`, all as one batch that can be undone. If you
   remove a new song from the playlist before saving, its file is left untouched.

5. **Quarantine & Undo** tab: restore quarantined files, send them to the Recycle Bin, or delete them
   permanently (you must type `DELETE` to confirm). You can also undo any applied batch here.

---

## How duplicates are matched

Two files are linked if **any** of these rules matches. A group is made of all files linked together, directly or through other files.

| Rule (strongest first) | Condition |
|---|---|
| Identical files | same size **and** same SHA-1 hash (only files of equal size are hashed) |
| Same Spotify track ID | `open.spotify.com/track/…` or `spotify:track:…` found in any tag, and lengths within ±2 s |
| Same ISRC | ISRC tag (`TSRC` for MP3, iTunes `ISRC` atom for M4A) equal, and lengths within ±2 s |
| Same artist + title | normalised **first artist + title** equal, and lengths within ±2 s |
| Same file name (no tags) | only for files with no title tag: normalised file name (minus track number) equal, and lengths within ±2 s |

Before titles and artists are compared, they are normalised:
- case and accents are ignored
- `(feat. …)`, `ft.`, "Remastered", "Official Audio", "Radio Edit" and similar suffixes are removed
- punctuation is removed
- Arabic diacritics (tashkeel) and tatweel are removed
- Arabic letter variants are folded together: أ/إ/آ → ا, ى/ئ → ي, ة → ه, ؤ → و

The ±2 s length check keeps live versions, remixes and extended edits **out** of a group even when they share the title.

Each group shows the rule that was needed to form it ("Matched by"). Groups that were joined only by file
name are shown in orange: check them before deciding. Audio fingerprinting (Chromaprint) is not used. The
rules above, together with your review, were enough for files that all came from one downloader.

---

## Jellyfin notes

These were checked against the Jellyfin **v12.4** source code, but not on a running server.

- **Playlist files.** Jellyfin imports `.m3u`/`.m3u8` files that are inside a Music library, so `Playlists\` must be inside the library folder.
  - The playlist name is the file name.
  - Entries are resolved relative to the playlist file, so `..\Library\...` works.
  - Songs must be inside a library folder.
  - The app writes UTF-8 **with BOM**, CRLF line endings, `#EXTM3U` with `#EXTINF` lines, and relative paths.
  - If any path contains `%`, the playlist is written as a plain list of paths without `#EXTM3U`. In `#EXTM3U` mode Jellyfin URL-decodes paths, which would break such names.
- **Playlist covers.** The app saves the image as `<playlist name>-poster.jpg` (or `.png`/`.webp`) **next to the `.m3u8`**.
  - Jellyfin looks for exactly that name for playlists. A plain `folder.jpg` is ignored for playlists.
  - The cover appears after the next library scan, or after *Refresh metadata* on the playlist.
  - It takes priority over Jellyfin's automatic collage.
- **Read-only access is enough.** Jellyfin (running as NETWORK SERVICE) only needs to read these files. It may log harmless "access denied" messages when it tries to save its own playlist `.xml` or poster files.
- **Quarantine is hidden from Jellyfin.**
  - The `.musiclib` folder starts with a dot, which Jellyfin skips.
  - It also contains an empty `.ignore` file, which Jellyfin 10.11+ honours for both scans and its file watcher.
  - Quarantined songs therefore never show up in Jellyfin.
- **Rescan after consolidating.**
  - Run *Scan Library* in Jellyfin.
  - Converted playlists are new files, so Jellyfin creates them as new playlist items. Play counts per song are kept only for files Jellyfin can still match.
  - Old folder-based entries disappear once their files have moved.

---

## Recovering quarantined files

Quarantined files are kept in

```
<music root>\.musiclib\quarantine\<batch id>\<original relative path>
```

The batch id is a timestamp such as `20261212-114741-981`. Inside a batch, the folder structure mirrors
the original one, so you can see where every file came from.

You have three ways to get files back:
1. **In the app:** go to *Quarantine & Undo*, select files, click **Restore selected…**, preview, and apply.
   If something new now occupies the original path, the file comes back as `name (restored 2).ext`.
2. **Undo a whole batch:** select it under *Undo log* and click **Undo selected batch…**. This moves every
   file back to where it was, deletes playlists the batch created (only if you haven't edited them since),
   and recreates removed folders.
3. **By hand, without the app:** in Explorer, enable *Show hidden items*, open `.musiclib\quarantine\<batch>\`
   and move the files back. The complete record of each batch is in `.musiclib\journal\<batch>.jsonl`.
   It has one JSON line per operation, with `src` (where the file was) and `dst` (where it went),
   relative to the music root.

To free up space, select the files in *Quarantine & Undo* and click **Send selected to Recycle Bin…**.
This is recommended because the files can still be recovered from the Recycle Bin. Use
**Delete selected permanently…** only if you are sure.

---

## Downloading from YouTube, and the Discord bot (phone control)

- **Search by name:** type a song name instead of a link (in the app's download box, or in Discord as a message or `/search`). The best YouTube Music match comes first, then more YouTube results; pick one.
- **On the PC:** in the sidebar (or on a playlist's page), click **Download from YouTube…** and paste a YouTube or YouTube
  Music link (a song, an album or a whole playlist). After the download, choose where the songs go:
  a new playlist (named after the YouTube playlist by default), an existing one, or just the library.
  **New playlist…** in the same tab makes an empty playlist.
- **From your phone:** paste the link into a Discord channel. The bot replies with what will happen,
  a playlist menu, and **Add** / **Cancel** buttons.

Either way, the song is downloaded into a hidden staging folder (`.musiclib\incoming\`) and checked
against your library:
- A new song goes into `Library\Artist\Album\`.
- If you already have it, the playlist points at your existing copy.

The playlist's `.m3u8` gets the song appended, and the whole change is one undoable batch.
Songs downloaded once are recognised by their YouTube video ID (kept in the file's comment tag), so
they are never downloaded twice.

The bot runs on the PC that holds the music (`Tarab.exe --bot`, started at sign-in) and
only obeys one user in one channel. Setup, step by step, is in **[SETUP-SERVER.md](SETUP-SERVER.md)**.
It needs three free tools, which the app downloads itself from their official GitHub pages (checksum-checked): yt-dlp, ffmpeg and Deno.

## Removing songs

- **In the app (a playlist's page, or Songs):** select songs and click **Remove from playlist** (the files stay in
  your library), or **Remove from library…**, which takes them out of *every* playlist and moves the
  files to the quarantine folder. Then **Preview & save**.
- **From Discord:** `/remove`, see [SETUP-SERVER.md](SETUP-SERVER.md).

Either way it is one undoable batch, and nothing is deleted.

## Jellyfin scans

**Settings → Jellyfin:** the server address (`http://localhost:8096` on the PC that runs Jellyfin) and an
API key (Jellyfin: Dashboard → API Keys → +; stored encrypted). Then **Scan all libraries now**, or one
library, from the app, and `/scan` in Discord (all libraries or one, with progress). With the key saved,
Tarab and the bot ask Jellyfin to scan the music library after every change they make (can be switched off).
Tarab only starts scans; it never changes Jellyfin's settings.

## Updates

Tarab updates itself from this repository's GitHub releases: click **Check for updates…** in the
app (it also checks quietly at start and shows an *Update* button), or send `/update` in Discord.
The new `Tarab.exe` is downloaded, checked against its SHA-256, and swapped in; the app and the bot
restart. Your music folder and settings are not touched.

To publish a new version: raise `__version__` in `musiclib/__init__.py`, commit, and push a tag
`vX.Y.Z`. The *release* workflow runs the tests, builds `Tarab.exe` and attaches it (with its
`.sha256`) to a GitHub release.

## Before running it on the real library

- Try it on a copy first, or at least read the whole preview.
- Let Jellyfin finish any running scan, and don't edit the music folder in another program while applying.
- Undo works best on the most recent batch first. If you undo an older batch, files that a later batch
  touched are skipped and reported, never overwritten.

## For developers

- `musiclib\scanner.py` walks the folder, reads tags (cached by size and modification time), and pairs folders with old `.m3u` files.
- `musiclib\matcher.py` groups duplicates and saves decisions.
- `musiclib\planner.py` builds the consolidation plan.
- `musiclib\playlists.py` handles playlist edits and covers.
- `musiclib\importer.py` matches newly downloaded files against the library and proposes where to store them.
- `musiclib\ops.py` holds plans, validation, apply, the journal, undo and quarantine. It is the only module that changes files.
- `musiclib\m3u.py` reads and writes playlists. It reads UTF-8, UTF-8 with BOM, cp1256 and cp1252.
- `musiclib\downloader.py` handles YouTube links, finds the tools, and runs yt-dlp (probe and download to .m4a with a square cover), then tags the new file.
- `musiclib\service.py` turns a link into a staged download and a proposal, then applies or cancels it. The bot and the desktop dialog both use it.
- `musiclib\updater.py` checks GitHub for a newer release and swaps in the new exe.
- `musiclib\bot.py` is the Discord bot (discord.py, slash commands plus pasted links, buttons and menus).
- `musiclib\botconfig.py` holds the bot settings in `%APPDATA%\MusicLibraryTidy\`, with the token encrypted by Windows DPAPI.
- `musiclib\gui.py` is the PySide6 user interface, and `musiclib\gui_shell.py` is the dark theme, sidebar and pages, and `musiclib\gui_phone.py` is the Discord bot section and the YouTube dialogs.
- The desktop app and the bot never change the library at the same time (`ops.library_lock`). A playlist that was changed on disk after the app opened it can't be saved over.

Tests use a generated sample library. It has overlapping playlists, mixed `.m4a`/`.mp3`, Arabic folder,
file and tag names, a cp1256 `.m3u`, a live version that must not match, untagged duplicates, a `%`
in a file name, and a folder cover image. You need `ffmpeg` on PATH to generate it.

```powershell
python tools\make_sample.py sample
```
```powershell
python -m unittest discover -s tests -v
```

The tests check grouping, Arabic normalisation, that a dry run changes nothing, apply, that every
playlist keeps all its songs with no missing entries, that no audio is lost, and that undo restores the
exact original tree (byte for byte). They also cover keep-in-place mode, restoring and emptying the
quarantine, refusing to overwrite, and playlist create, rename, reorder, cover, delete and undo.
They also cover adding downloads from a folder outside the library: a new Arabic-titled song, a
re-download of an existing song, the same song twice, and undo putting the downloads back exactly.
`tests\test_youtube.py` covers link parsing, metadata cleanup, and the add-from-link service with yt-dlp
faked: new song, song already owned, not downloading a known video again, new playlist, cancel, undo,
the lock, a stale playlist, the encrypted token, and the bot's commands.
