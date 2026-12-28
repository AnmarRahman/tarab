# Setting up Tarab on the Jellyfin VM

Do all of this **on the Windows VM where your music and Jellyfin live**, signed in as your normal
user. It takes about 15 minutes. Nothing here changes Jellyfin's own settings.

## 1. Copy the app to the VM

1. Copy `Tarab.exe` to the VM, for example by RDP copy-and-paste, a shared folder, or a
   USB stick.
2. Put it in a folder where it can stay, for example `C:\Users\<you>\Apps\Tarab\`.
   The "start with Windows" shortcut points at this spot, so don't move the exe later.
3. Double-click it. Windows may say *"Windows protected your PC"*, because the app isn't signed.
   Click **More info → Run anyway**.

## 2. Open your music folder

1. Open **Settings** (left sidebar) and click **Choose music folder…**.
2. Choose the folder your Jellyfin music library points at. For example, that might be
   `C:\Users\<you>\Desktop\MUSIC\MUSIC PLAYLISTS FULL` or its parent `MUSIC` folder: use
   whichever one Jellyfin uses.
3. The app scans it. This only reads your files and writes a hidden `.musiclib` folder for its cache.

Recommended, but optional: sort out duplicates first in tabs **2. Duplicates** and **3. Consolidate**.
Every step shows a preview before anything moves. The bot also works on your current folder layout.

## 3. Install the download tools

1. Open **Settings** and scroll down to **Discord bot**.
2. Under step 1, click **Install missing tools…** and answer Yes. Tarab downloads three free
   programs from their official GitHub pages (about 250 MB in all), checks each against its
   published checksum, and keeps them in `%LOCALAPPDATA%\Tarab\tools\`. No admin rights needed.
   - **yt-dlp** downloads from YouTube.
   - **ffmpeg** converts the audio to .m4a and adds the cover.
   - **Deno** is needed by yt-dlp for YouTube.
3. When it's done, all three lines show ✔.

## 4. Create the music bot in Discord

If you already have another bot, keep this one separate but let it join **the same server**. Two programs can't
share one bot login: each one's slash commands would erase the other's.

1. Go to <https://discord.com/developers/applications> and click **New Application**. Name it, for
   example, `Tarab`. You can upload `icon.png` (next to the exe) as its picture.
2. Click **Bot** on the left, then **Reset Token**, then **Copy**.
3. On the same Bot page, scroll to **Privileged Gateway Intents** and turn on
   **Message Content Intent**. Click **Save Changes**. This lets you paste links without typing a
   command.
4. Back in the app (step 3 of the Discord bot section in Settings), paste the token into the box and click **Save token**.
   It's stored encrypted for your Windows user, and nowhere else.
5. Click **Invite the bot to your server…**. Your browser opens Discord's invite page. Choose the
   server you want to use, and click **Authorise**.
6. In Discord, create a text channel for it, for example `#music`.

## 5. Point the bot at your music and start it

1. Under step 2 of the Discord bot section, click **Use the folder that's open in this app**.
2. Under step 4, click **Start**. The status changes to "● Running", and the log shows
   `online as Music#1234`.
3. Tick **Start the bot when Windows starts**. The bot then runs in the background whenever you're
   signed in to the VM, even with the app closed.
4. In Discord, go to `#music` and type **/link**. That channel is now the music channel, and you are
   the only person the bot listens to.

## Using it from your phone

In `#music`:

- **Type a song name** (add the artist for a better match), e.g. `tems higher`, or use
  `/search query:… playlist:…`. The bot lists the best YouTube Music match first (🎵, clean tags), then
  more YouTube results (▶) and SoundCloud (☁, often remixes and edits). Pick one from the menu and it continues like a pasted link.

- **Several songs in one message** (up to 20): one per line, names or links. To send a song to its own
  playlists, add them after a `>`:

  ```
  tems higher > Chill, Gym Mix
  bailando bachata > Español
  amr diab tamally maak
  ```

  The bot shows what it found for each song, so you can swap a wrong match or leave a song out, and
  downloads nothing until you press **Download**. The card then covers all songs: tick playlists for
  *all songs*, or pick one song in the first menu to choose just for that one. One **Add**, one `/undo`.
- **Paste a link**, optionally with a playlist name after it:
  `https://music.youtube.com/watch?v=… gym mix`
  The bot downloads the song, checks it against your library, and replies with what will happen.
  The reply has a menu to change the playlist, plus **Add** and **Cancel** buttons. Nothing changes
  until you press **Add**.
- `/add link:… playlist:…` does the same thing, and offers your playlist names as you type.
- Typing a playlist name that doesn't exist creates that playlist when you press Add.
- **Several playlists at once:** tick as many as you like in the menus (and add new ones with
  **➕ New playlist**), or type them separated by commas: `playlist: Gym Mix, Road Trip`. One **Add**
  puts the song in all of them, and one `/undo` takes it out again.
- **Wrong or messy name?** Press **✏️ Rename song** on the card before **Add** to correct the title, artist
  and album (with several songs, pick which one first).
- **SoundCloud links** work like YouTube links: a track, a playlist (`/sets/…`) or the app's Share link.
  Copy-protected tracks and 30-second previews are refused, and the bot offers other versions.
- **Links to YouTube playlists and albums** work too (up to 500 songs; songs you already have are
  not downloaded again). Everything is downloaded first; then the bot asks where the songs go: pick
  an existing playlist from the menu, press **➕ New playlist** (it suggests the YouTube playlist's
  name), or leave it as library only. Then press **Add**.
- `/newplaylist name:…` creates an empty playlist.

What happens to the song:

- **A new song** is saved as `Library\Artist\Album\Title.m4a` with its cover, and added to the end
  of the playlist's `.m3u8` file.
- **A song you already have** (same YouTube video, or same artist and title) isn't stored twice.
  The playlist points at your existing copy.

Other commands:

- `/playlists` lists your playlists.
- `/show` lists the songs in a playlist.
- `/addto` puts a song you already have into playlists: start typing its name and pick it, choose the
  playlists, press **Add**. You can also paste the file's path as a message: `C:\…\Song.mp3 > Gym Mix`.
- `/remove` takes a song out of a playlist. Pick the playlist, start typing the song's name and pick
  it from the list. Set `from_library` to True to take it out of the whole library instead: out of
  every playlist, and the file goes to the quarantine folder (not deleted). The bot shows what will
  happen and waits for you to press **Remove**.
- `/scan` asks Jellyfin to scan for new and changed files: all libraries, or pick one (Music, Movies,
  TV Shows) from the list. The bot shows the progress and tells you when it's done. Needs a Jellyfin
  API key in Tarab: **Settings → Jellyfin** (create it in Jellyfin: Dashboard → API Keys → +). With the
  key saved, the bot also asks Jellyfin to scan your music by itself after every change it makes.
- **Change a playlist's cover:** send a picture in the channel with the playlist's name as its text, or
  use `/cover playlist:… picture:…`. Without a name (or when it doesn't match exactly) the bot asks which
  playlist it is for. The old cover goes to the quarantine folder, and `/undo` brings it back.
  `/cover playlist:… remove:True` takes the cover away. Square pictures look best.
- **Covers in Jellyfin:** with a Jellyfin API key saved, Tarab sends the covers to Jellyfin after each scan it
  starts and when the bot starts. A playlist that is really an album (nearly all songs have the same art)
  gets that art as one picture instead of Jellyfin's four tiles, unless you gave it a cover.
- `/move playlist:… song:… position:…` changes a playlist's order: position 1 is the first song, a big
  number puts it last. `/show` lists the songs with their numbers.
- `/rename playlist:… new_name:…` renames a playlist everywhere: its file, its cover, Tarab and, after the next
  scan, Jellyfin. (A name changed in Jellyfin itself stays in Jellyfin only.) Jellyfin sees a renamed
  playlist as a new one, so download it or mark it as a favourite again in your music app.
- `/undo` reverses the bot's last change.
- `/status` shows whether everything is set up.
- `/update` updates Tarab itself (from GitHub) and yt-dlp, then restarts the bot. Try this first
  when downloads start failing: YouTube changes often.

Jellyfin shows new songs and changed playlists after its next library scan. With real-time
monitoring on, that happens within a minute or so. Otherwise, run *Scan Media Library* in Jellyfin.

## Good to know

- **Undo:** every change is also listed in the app's **Clean up → Quarantine & Undo**, where you can undo it
  too. If you press Cancel in Discord, the download is thrown away and nothing changes.
- **The VM must be on and you must be signed in** for the bot to answer. It starts at sign-in, not at
  boot.
- **The desktop app and the bot can both be open.** They take turns changing files. If you were
  editing a playlist in the app while the bot changed it, the app asks you to rescan instead of
  overwriting the bot's change.
- **The bot log** is shown in Settings, under Discord bot. The file is
  `%APPDATA%\MusicLibraryTidy\bot.log`.
- **Error "YouTube asked for a sign-in check":** YouTube's bot protection. Wait a while and try
  again.
- **Downloading from YouTube is against YouTube's terms of service.** It's for your personal library;
  whether it's allowed for copyrighted music depends on where you live.
