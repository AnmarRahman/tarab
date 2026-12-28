"""Desktop side of YouTube downloads and the Discord bot: the 'Phone (Discord)' tab and the
'Download from YouTube…' dialog of the Playlists tab."""
from __future__ import annotations

import base64
import os
import subprocess
import sys

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
    QMessageBox, QPlainTextEdit, QPushButton, QRadioButton, QVBoxLayout, QWidget,
)

from . import botconfig
from .flowlayout import FlowLayout
from . import downloader as dl
from . import toolsetup
from .ops import _pid_alive
from .service import MusicService

# View Channels, Send Messages, Embed Links, Read Message History
INVITE_PERMISSIONS = 1024 + 2048 + 16384 + 65536
STARTUP_LNK = "Tarab - Discord bot.lnk"


def bot_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--bot"]
    app = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "app.py")
    return [sys.executable, app, "--bot"]


def bot_pid() -> int | None:
    try:
        with open(os.path.join(botconfig.config_dir(), "bot.pid")) as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    return pid if _pid_alive(pid) else None


def startup_folder() -> str:
    return os.path.join(os.environ.get("APPDATA", ""), "Microsoft", "Windows", "Start Menu", "Programs", "Startup")


def app_id_from_token(token: str) -> str | None:
    """The first part of a bot token is the bot's user id (= application id), base64-encoded."""
    try:
        part = token.split(".")[0]
        s = base64.b64decode(part + "=" * (-len(part) % 4)).decode("ascii")
        return s if s.isdigit() else None
    except Exception:
        return None


def _ps(cmd: str, new_console: bool = False, wait: bool = True) -> int:
    flags = subprocess.CREATE_NEW_CONSOLE if new_console else 0x08000000
    p = subprocess.Popen(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", cmd],
                         creationflags=flags)
    return p.wait() if wait else 0


class PhoneTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        lay = QVBoxLayout(self)
        intro = QLabel("Add songs from your phone: send a YouTube or YouTube Music link in a Discord channel, "
                       "pick the playlist, press Add. Set this up on the PC that holds your music (the one "
                       "Jellyfin runs on); the bot runs there in the background.")
        intro.setWordWrap(True)
        lay.addWidget(intro)

        # 1. tools
        g = QGroupBox("1. Download tools (free, from their official GitHub pages)")
        v = QVBoxLayout(g)
        self.tools_lbl = QLabel(); self.tools_lbl.setTextFormat(Qt.RichText); self.tools_lbl.setWordWrap(True)
        v.addWidget(self.tools_lbl)
        row = FlowLayout()
        self.install_btn = QPushButton("Install missing tools…"); self.install_btn.clicked.connect(self._install)
        row.addWidget(self.install_btn)
        b = QPushButton("Check again"); b.clicked.connect(self.refresh_tools); row.addWidget(b)
        b = QPushButton("Update yt-dlp"); b.clicked.connect(self._update_ytdlp); row.addWidget(b)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(g)

        # 2. folder
        g = QGroupBox("2. Music folder the bot works on")
        v = QVBoxLayout(g)
        self.folder_lbl = QLabel(); self.folder_lbl.setWordWrap(True); v.addWidget(self.folder_lbl)
        row = FlowLayout()
        b = QPushButton("Use the folder that's open in this app"); b.clicked.connect(self._use_folder)
        row.addWidget(b); row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(g)

        # 3. token
        g = QGroupBox("3. Discord bot")
        v = QVBoxLayout(g)
        how = QLabel(
            "Make a bot for music (separate from your clip bot, so the two never clash): "
            "<a href='https://discord.com/developers/applications'>discord.com/developers/applications</a> → "
            "<b>New Application</b> (e.g. “Music”) → <b>Bot</b> → <b>Reset Token</b> → copy it and paste it "
            "below. On the same Bot page, turn on <b>Message Content Intent</b> so you can paste links "
            "without typing a command.")
        how.setWordWrap(True); how.setOpenExternalLinks(True); how.setTextFormat(Qt.RichText)
        v.addWidget(how)
        row = QHBoxLayout()
        self.token_edit = QLineEdit(); self.token_edit.setEchoMode(QLineEdit.Password)
        self.token_edit.setMinimumWidth(120)
        self.token_edit.setPlaceholderText("Paste the bot token here (stored encrypted on this PC)")
        row.addWidget(self.token_edit, 1)
        b = QPushButton("Save token"); b.clicked.connect(self._save_token); row.addWidget(b)
        b = QPushButton("Forget token"); b.clicked.connect(self._forget_token); row.addWidget(b)
        v.addLayout(row)
        self.token_lbl = QLabel(); self.token_lbl.setWordWrap(True); v.addWidget(self.token_lbl)
        row = FlowLayout()
        self.invite_btn = QPushButton("Invite the bot to your server…"); self.invite_btn.clicked.connect(self._invite)
        row.addWidget(self.invite_btn)
        row.addStretch(1)
        v.addLayout(row)
        lay.addWidget(g)

        # 4. run
        g = QGroupBox("4. Run the bot")
        v = QVBoxLayout(g)
        row = FlowLayout()
        self.run_lbl = QLabel(); row.addWidget(self.run_lbl, 1)
        self.start_btn = QPushButton("Start"); self.start_btn.clicked.connect(self._start); row.addWidget(self.start_btn)
        self.stop_btn = QPushButton("Stop"); self.stop_btn.clicked.connect(self._stop); row.addWidget(self.stop_btn)
        b = QPushButton("Restart"); b.clicked.connect(self._restart); row.addWidget(b)
        v.addLayout(row)
        self.with_app = QCheckBox("Start the bot when Tarab opens")
        self.with_app.setChecked(bool(botconfig.load().get("bot_with_app", True)))
        self.with_app.toggled.connect(lambda on: botconfig.update(bot_with_app=bool(on)))
        v.addWidget(self.with_app)
        self.autostart = QCheckBox("Start the bot when Windows starts (adds a shortcut to your Startup folder)")
        self.autostart.toggled.connect(self._autostart)
        v.addWidget(self.autostart)
        last = QLabel("Then in Discord, in the channel you want for music (e.g. #music), type <b>/link</b>. "
                      "After that: paste a link there, optionally followed by a playlist name, or use "
                      "<b>/add</b>. Also: /playlists, /show, /undo, /status, /update.")
        last.setWordWrap(True); last.setTextFormat(Qt.RichText)
        v.addWidget(last)
        lay.addWidget(g)

        lay.addWidget(QLabel("Bot log:"))
        self.log = QPlainTextEdit(); self.log.setReadOnly(True); self.log.setMaximumBlockCount(400)
        lay.addWidget(self.log, 1)
        self.timer = QTimer(self); self.timer.timeout.connect(self._tick); self.timer.start(3000)
        self.refresh_all()

    # ---------------------------------------------------------------- state
    def refresh_all(self):
        self.refresh_tools()
        cfg = botconfig.load()
        root = cfg.get("library_root") or ""
        self.folder_lbl.setText(root if root else "Not set yet: choose your music folder above, then press the button.")
        tok = botconfig.has_token()
        self.token_lbl.setText("✔ A token is saved (encrypted for this Windows user)." if tok else "No token saved yet.")
        self.invite_btn.setEnabled(tok)
        self.autostart.blockSignals(True)
        self.autostart.setChecked(os.path.exists(os.path.join(startup_folder(), STARTUP_LNK)))
        self.autostart.blockSignals(False)
        self._tick()

    def refresh_tools(self):
        t = dl.find_tools(botconfig.load().get("ytdlp_path") or None)
        rows = []
        for name, path in (("yt-dlp", t.ytdlp), ("ffmpeg", t.ffmpeg), ("Deno / Node.js", t.js_path)):
            short = ("…\\" + "\\".join(path.replace("/", "\\").split("\\")[-2:])) if path else "not found"
            rows.append(f"{'✔' if path else '✖'} <b>{name}</b>: {short}")
        self.tools_lbl.setText("<br>".join(rows))
        self.install_btn.setEnabled(not t.ok)
        self._tools = t

    def _tick(self):
        pid = bot_pid()
        self.run_lbl.setText(f"● Running (process {pid})" if pid else "○ Not running")
        self.start_btn.setEnabled(not pid)
        self.stop_btn.setEnabled(bool(pid))
        try:
            with open(botconfig.log_path(), encoding="utf-8", errors="replace") as f:
                lines = f.read().splitlines()[-60:]
            text = "\n".join(lines)
            if text != self.log.toPlainText():
                self.log.setPlainText(text)
                self.log.verticalScrollBar().setValue(self.log.verticalScrollBar().maximum())
        except OSError:
            pass

    # ---------------------------------------------------------------- actions
    def _install(self):
        missing = self._tools.missing()
        if not missing:
            return
        if QMessageBox.question(self, "Install tools",
                                "Download these free programs from their official GitHub pages?\n\n"
                                + "\n".join(missing) +
                                "\n\nEach download is checked against its published checksum and saved in "
                                f"{toolsetup.tools_dir()}. No admin rights needed. ffmpeg is about 200 MB.") \
                != QMessageBox.Yes:
            return
        tools = self._tools

        def work(progress=None):
            return toolsetup.install_missing(tools, (lambda m: progress(0, 0, m)) if progress else None)

        def done(lines):
            self.refresh_tools()
            QMessageBox.information(self, "Install tools", "\n".join(lines) or "Nothing to install.")
        self.main.run_bg(work, on_done=done)

    def _update_ytdlp(self):
        t = dl.find_tools(botconfig.load().get("ytdlp_path") or None)
        self.main.run_bg(lambda progress=None: dl.self_update(t),
                         on_done=lambda out: QMessageBox.information(self, "Update yt-dlp", out or "Done."))

    def _use_folder(self):
        if not self.main.lib:
            QMessageBox.information(self, "No folder", "Choose your music folder first (Settings → Choose music folder…).")
            return
        botconfig.update(library_root=self.main.lib.root)
        self.refresh_all()
        if bot_pid():
            self._ask_restart()

    def _save_token(self):
        tok = self.token_edit.text().strip()
        self.token_edit.clear()
        if not tok:
            return
        if tok.count(".") != 2 or not app_id_from_token(tok):
            QMessageBox.warning(self, "Token", "That doesn't look like a bot token (three parts separated by dots). "
                                               "Copy it again from the Bot page.")
            return
        botconfig.save_token(tok)
        self.refresh_all()
        if bot_pid():
            self._ask_restart()

    def _forget_token(self):
        if botconfig.has_token() and QMessageBox.question(self, "Forget token", "Remove the saved bot token?") \
                == QMessageBox.Yes:
            botconfig.forget_token()
            self.refresh_all()

    def _invite(self):
        tok = botconfig.load_token() or ""
        app_id = app_id_from_token(tok)
        if not app_id:
            return
        url = (f"https://discord.com/oauth2/authorize?client_id={app_id}"
               f"&scope=bot%20applications.commands&permissions={INVITE_PERMISSIONS}")
        QGuiApplication.clipboard().setText(url)
        QDesktopServices.openUrl(QUrl(url))
        QMessageBox.information(self, "Invite", "Your browser opens Discord's invite page (the link is also copied). "
                                                "Pick the server you use for your clip bot and authorise.")

    def _ready(self) -> str | None:
        cfg = botconfig.load()
        if not cfg.get("library_root") or not os.path.isdir(cfg["library_root"]):
            return "Set the music folder first (step 2)."
        if not botconfig.has_token():
            return "Save the bot token first (step 3)."
        return None

    def start_with_app(self) -> bool:
        """Called when the app opens: start the bot if that's switched on, it's set up, and it isn't running."""
        if not botconfig.load().get("bot_with_app", True) or self._ready() or bot_pid():
            return False
        self._start()
        return True

    def _start(self):
        why = self._ready()
        if why:
            QMessageBox.information(self, "Not ready", why)
            return
        from .updater import clean_env
        subprocess.Popen(bot_command(), creationflags=0x00000008 | 0x00000200,   # DETACHED, NEW_PROCESS_GROUP
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         close_fds=True, env=clean_env())   # the bot must not share the app's temp folder
        QTimer.singleShot(2500, self._tick)

    def _stop(self):
        pid = bot_pid()
        if pid:
            subprocess.run(["taskkill", "/PID", str(pid), "/F"], creationflags=0x08000000,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        QTimer.singleShot(1000, self._tick)

    def _restart(self):
        self._stop()
        QTimer.singleShot(2000, self._start)

    def _ask_restart(self):
        if QMessageBox.question(self, "Restart bot", "Restart the bot so it uses the new settings?") == QMessageBox.Yes:
            self._restart()

    def _autostart(self, on: bool):
        lnk = os.path.join(startup_folder(), STARTUP_LNK)
        if on:
            cmd = bot_command()
            target, args = cmd[0], " ".join(f'"{a}"' for a in cmd[1:])
            esc = lambda s: s.replace("'", "''")  # noqa: E731
            _ps(f"$s=(New-Object -ComObject WScript.Shell).CreateShortcut('{esc(lnk)}');"
                f"$s.TargetPath='{esc(target)}';$s.Arguments='{esc(args)}';"
                f"$s.WorkingDirectory='{esc(os.path.dirname(target))}';$s.WindowStyle=7;$s.Save()")
        else:
            try:
                os.remove(lnk)
            except OSError:
                pass
        self.refresh_all()


# ====================================================================== download dialog (desktop)
class YouTubeDialog(QDialog):
    """Step 1: paste a link. The playlist is chosen after the download (WhereDialog)."""

    def __init__(self, main):
        super().__init__(main)
        self.setWindowTitle("Download songs")
        self.resize(640, 160)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("A song name to search for (add the artist for a better match), or a YouTube, "
                             "YouTube Music or SoundCloud link (a song, an album or a whole playlist):"))
        self.link = QLineEdit(); lay.addWidget(self.link)
        cb = QGuiApplication.clipboard().text()
        if dl.parse_link(cb):
            self.link.setText(cb.strip())
        note = QLabel(f"Everything is downloaded first (playlists: up to {dl.MAX_PLAYLIST_ITEMS} songs) and "
                      "checked against your library. Then you choose where the songs go; nothing is added "
                      "until you confirm in the preview.")
        note.setWordWrap(True); note.setStyleSheet("color:#666")
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Search / Download")
        bb.accepted.connect(self._ok); bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _ok(self):
        t = self.link.text().strip()
        if not t:
            return
        if "http" in t and not dl.parse_link(t):
            QMessageBox.warning(self, "Link", "That isn't a YouTube, YouTube Music or SoundCloud link.")
            return
        self.accept()


class ResultsDialog(QDialog):
    """Search results: pick the song to download."""

    def __init__(self, main, query: str, results: list):
        super().__init__(main)
        from PySide6.QtWidgets import QListWidget, QListWidgetItem
        self.setWindowTitle(f"Search: {query}")
        self.resize(720, 380)
        self.results = results
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("Pick the song to download. 🎵 YouTube Music results get clean title, artist and "
                             "album tags; ▶ YouTube results are videos; ☁ SoundCloud is often remixes and edits."))
        self.list = QListWidget()
        for i, r in enumerate(results):
            mark = r.mark
            best = "   ★ best match" if i == 0 and r.source == "YouTube Music" else ""
            it = QListWidgetItem(f"{mark}  {r.label()}{best}")
            it.setToolTip(r.url)
            self.list.addItem(it)
        self.list.setCurrentRow(0)
        self.list.itemDoubleClicked.connect(lambda _: self.accept())
        lay.addWidget(self.list, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Download this one")
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def chosen(self):
        i = self.list.currentRow()
        return self.results[i] if 0 <= i < len(self.results) else None


class WhereDialog(QDialog):
    """Step 2, after the download: which playlist the songs go into."""

    def __init__(self, main, summary: str, playlist_names: list[str], current: str | None, suggested_new: str):
        super().__init__(main)
        self.setWindowTitle("Where should these songs go?")
        self.resize(720, 520)
        lay = QVBoxLayout(self)
        txt = QPlainTextEdit(summary); txt.setReadOnly(True)
        lay.addWidget(txt, 1)
        g = QGroupBox("Put them in")
        gl = QVBoxLayout(g)
        self.r_new = QRadioButton("A new playlist called:")
        self.new_name = QLineEdit(suggested_new)
        self.r_existing = QRadioButton("An existing playlist:")
        self.existing = QComboBox(); self.existing.addItems(playlist_names)
        self.r_lib = QRadioButton("No playlist, just the library")
        for w in (self.r_new, self.new_name, self.r_existing, self.existing, self.r_lib):
            gl.addWidget(w)
        self.new_name.textEdited.connect(lambda _: self.r_new.setChecked(True))
        self.existing.activated.connect(lambda _: self.r_existing.setChecked(True))
        if current and current in playlist_names:
            self.existing.setCurrentText(current)
            self.r_existing.setChecked(True)
        elif suggested_new:
            self.r_new.setChecked(True)
        elif playlist_names:
            self.r_existing.setChecked(True)
        else:
            self.r_new.setChecked(True)
        if not playlist_names:
            self.r_existing.setEnabled(False); self.existing.setEnabled(False)
        lay.addWidget(g)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Preview…")
        bb.button(QDialogButtonBox.Cancel).setText("Throw the download away")
        bb.accepted.connect(self._ok); bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _ok(self):
        if self.r_new.isChecked() and not self.new_name.text().strip():
            QMessageBox.warning(self, "Name", "Type a name for the new playlist.")
            return
        self.accept()

    def choice(self) -> tuple[str, str | None]:
        """("new", name) | ("existing", name) | ("library", None)"""
        if self.r_new.isChecked():
            return "new", self.new_name.text().strip()
        if self.r_existing.isChecked():
            return "existing", self.existing.currentText()
        return "library", None


def download_from_youtube(main, current_playlist: str | None, has_unsaved: bool):
    if not main.lib:
        return
    if has_unsaved:
        QMessageBox.information(main, "Unsaved changes", "Save or discard your playlist changes first.")
        return
    svc = MusicService(main.lib.root, botconfig.load().get("ytdlp_path") or None, who="app")
    tools = svc.tools()
    if not tools.ok:
        QMessageBox.information(main, "Tools missing", "Install the download tools first (Settings → Discord bot, "
                                                        "step 1):\n\n" + "\n".join(tools.missing()))
        return
    d = YouTubeDialog(main)
    if d.exec() != QDialog.Accepted:
        return
    text = d.link.text().strip()
    if not dl.parse_link(text):   # a song name: search, let the user pick, then continue with its link
        query = text

        def find(progress=None):
            if progress:
                progress(0, 0, f"Searching for “{query}”…")
            return dl.search(query, tools)

        def found(results):
            r = ResultsDialog(main, query, results)
            if r.exec() == QDialog.Accepted and r.chosen():
                _download(main, svc, r.chosen().url, current_playlist, query, results)
        main.run_bg(find, on_done=found)
        return
    _download(main, svc, text, current_playlist)


def _playlist_names(plan):
    from .jellyfin import playlist_names_in
    return playlist_names_in(plan)


def _download(main, svc, text: str, current_playlist: str | None, query: str = "", results: list | None = None):

    def work(progress=None):
        try:
            return svc.prepare(text, None, (lambda m: progress(0, 0, m)) if progress else None)
        except dl.DownloadError as e:
            link, song = dl.parse_link(text), query or getattr(e, "song", "") or getattr(dl.parse_link(text), "name", "")
            if not dl.problems_of(e) or not link or link.kind != "video" or not song:
                raise
            problem = dl.problems_of(e)[0]              # refused by YouTube: look for other versions
            rest = dl.other_versions(results or [], problem)
            if not rest:
                rest = dl.other_versions(dl.search(song, svc.tools()), problem)
            if not rest:
                raise
            return problem, song, rest

    def prepared(prop):
        if isinstance(prop, tuple):
            problem, song, rest = prop
            QMessageBox.information(main, "Pick another version", str(problem))
            r = ResultsDialog(main, song, rest)
            if r.exec() == QDialog.Accepted and r.chosen():
                _download(main, svc, r.chosen().url, current_playlist, song, rest)
            return
        names = [p.name for p in svc.playlists()]
        summary = "\n".join(l.replace("**", "").replace("`", "") for l in svc.describe(prop, limit=500))
        suggested = svc.suggested_playlist_name(prop)
        w = WhereDialog(main, f"{prop.title}\n\n{summary}", names, current_playlist, suggested)
        if w.exec() != QDialog.Accepted:
            svc.cancel(prop.id)
            return
        kind, name = w.choice()
        if kind == "library":
            prop.playlist = None
        else:
            ref, _ = svc.find_playlist(name) if kind == "existing" else (None, [])
            if kind == "new":
                exact = [p for p in svc.playlists() if p.name.casefold() == name.casefold()]
                if exact and QMessageBox.question(
                        main, "Playlist exists", f"You already have a playlist called “{exact[0].name}”. "
                        "Add the songs to it?") != QMessageBox.Yes:
                    svc.cancel(prop.id)
                    return
                ref = exact[0] if exact else None
            prop.playlist = ref or svc.new_playlist_ref(name)
        plan = svc.build_plan(prop)
        plan.title = f"Download: {prop.title[:60]}"
        if not plan.ops:
            svc.cancel(prop.id)
            QMessageBox.information(main, "Nothing to do", svc.playlist_effect(prop).replace("**", ""))
            return
        from .gui import PlanDialog
        dlg = PlanDialog(plan, main)
        if dlg.exec() != QDialog.Accepted:
            svc.cancel(prop.id)
            return
        main.run_bg(lambda progress=None: svc.apply(prop.id), moves_files=True,
                    on_done=lambda res: main.after_apply(f"Done. Undo log entry: {res[0]}",
                                                         playlists=_playlist_names(res[1])))

    main.run_bg(work, on_done=prepared)
