"""Qt (PySide6) user interface."""
from __future__ import annotations

import os
import sys
import traceback

from PySide6.QtCore import QObject, QSettings, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QRadioButton, QSplitter, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar, QVBoxLayout, QWidget,
)

from . import __version__, ops
from .matcher import LABEL, DupGroup, find_duplicates, load_decisions, save_decisions
from .planner import ConsolidateOptions, build_consolidation_plan
from .importer import ADD, SKIP, USE_EXISTING, USE_EXISTING_KEEP, ImportItem, analyse_imports
from .playlists import EditablePlaylist, load_editable, plan_playlist_changes
from .scanner import Library, scan
from .tags import read_cover
from .util import fmt_duration, human_size, long_path, norm_path

APP_NAME = "Tarab"
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")
SUPPORTED_COVER_EXTS = (".png", ".jpg", ".jpeg", ".webp")


# ====================================================================== background work
class _Worker(QObject):
    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)

    def __init__(self, fn, *args):
        super().__init__()
        self.fn, self.args = fn, args

    def run(self):
        try:
            res = self.fn(*self.args, progress=lambda i, n, m: self.progress.emit(i, n, m))
            self.done.emit(res)
        except Exception as e:  # report, never crash the UI
            self.failed.emit(f"{e}\n\n{traceback.format_exc()}")


class _UpdateRelay(QObject):
    result = Signal(object)


class _Relay(QObject):
    """Lives in the GUI thread: worker signals connected to it are queued back to the GUI thread."""
    progress = Signal(int, int, str)
    done = Signal(object)
    failed = Signal(str)


def dp(path: str) -> str:
    """Display form of a path: bidi isolates keep mixed Arabic/Latin
    folder names in on-disk order instead of being reordered by the bidi algorithm."""
    if not path:
        return ""
    # left-to-right isolates (LRI ... PDI) around the path and each folder/file name
    return "\u2066" + "\\".join(f"\u2066{seg}\u2069" for seg in path.split("\\")) + "\u2069"


def iso(text: str) -> str:
    """First-strong isolate: an Arabic title keeps its own direction without dragging the
    surrounding '(3:45)' or counters across it."""
    return f"\u2068{text}\u2069"


def ro_item(text, data=None, tip=None) -> QTableWidgetItem:
    it = QTableWidgetItem("" if text is None else str(text))
    it.setFlags(it.flags() & ~Qt.ItemIsEditable)
    if data is not None:
        it.setData(Qt.UserRole, data)
    if tip:
        it.setToolTip(tip)
    return it


def setup_table(t: QTableWidget, headers: list[str], stretch_col: int | None = None):
    t.setColumnCount(len(headers))
    t.setHorizontalHeaderLabels(headers)
    t.verticalHeader().setVisible(False)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setAlternatingRowColors(True)
    t.setWordWrap(False)
    h = t.horizontalHeader()
    h.setSectionResizeMode(QHeaderView.Interactive)
    if stretch_col is not None:
        h.setSectionResizeMode(stretch_col, QHeaderView.Stretch)


# ====================================================================== plan preview
class PlanDialog(QDialog):
    """Dry-run preview of a plan. Nothing is touched unless the user presses Apply and confirms."""

    def __init__(self, plan: ops.Plan, parent=None, apply_label="Apply these changes"):
        super().__init__(parent)
        self.plan = plan
        self.setWindowTitle(f"Preview: {plan.title}")
        self.resize(1100, 650)
        lay = QVBoxLayout(self)
        counts = ", ".join(f"{k}: {v}" for k, v in sorted(plan.counts().items())) or "nothing to do"
        head = QLabel(f"<b>{plan.title}</b> — {len(plan.ops)} operation(s) ({counts}).<br>"
                      "This is a dry run: nothing has been changed yet. Files marked <i>quarantine</i> are "
                      "moved to the quarantine folder, not deleted. Every applied change can be undone from "
                      "the <i>Quarantine &amp; Undo</i> tab.")
        head.setWordWrap(True)
        lay.addWidget(head)
        self.problems = plan.validate()
        for w in plan.warnings:
            lab = QLabel("⚠ " + w); lab.setWordWrap(True); lab.setStyleSheet("color:#a15c00")
            lay.addWidget(lab)
        if self.problems:
            lab = QLabel("✖ This plan cannot be applied:\n" + "\n".join(self.problems[:10]))
            lab.setStyleSheet("color:#b00020"); lab.setWordWrap(True)
            lay.addWidget(lab)
        row = QHBoxLayout()
        row.addWidget(QLabel("Show:"))
        self.filter = QComboBox()
        self.filter.addItems(["all"] + sorted(plan.counts()))
        self.filter.currentTextChanged.connect(self._fill)
        row.addWidget(self.filter)
        row.addStretch(1)
        exp = QPushButton("Save preview as text…")
        exp.clicked.connect(self._export)
        row.addWidget(exp)
        lay.addLayout(row)
        self.table = QTableWidget()
        setup_table(self.table, ["#", "Type", "Action", "From", "To", "Note"], 4)
        lay.addWidget(self.table, 1)
        bb = QDialogButtonBox()
        self.apply_btn = bb.addButton(apply_label, QDialogButtonBox.AcceptRole)
        bb.addButton("Cancel", QDialogButtonBox.RejectRole)
        self.apply_btn.setEnabled(bool(plan.ops) and not self.problems)
        bb.accepted.connect(self._confirm)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self._fill("all")

    def _rel(self, p):
        if not p:
            return ""
        try:
            r = os.path.relpath(p, self.plan.root)
            return dp(p if r.startswith("..") else r)
        except ValueError:
            return dp(p)

    def _fill(self, cat):
        rows = [(i, o) for i, o in enumerate(self.plan.ops, 1) if cat == "all" or o.category == cat]
        self.table.setRowCount(len(rows))
        for r, (i, o) in enumerate(rows):
            action = {"move": "move", "write": "create file", "rmdir": "remove empty folder", "mkdir": "create folder"}[o.kind]
            if o.category == "quarantine":
                action = "move to quarantine"
            vals = [i, o.category, action, self._rel(o.src), self._rel(o.dst), o.note]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, ro_item(v, tip=str(v)))
        self.table.resizeColumnsToContents()
        for c in (3, 4):
            self.table.setColumnWidth(c, min(self.table.columnWidth(c), 420))

    def _export(self):
        path, _ = QFileDialog.getSaveFileName(self, "Save preview", "plan-preview.txt", "Text (*.txt)")
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(self.plan.preview_text())

    def _confirm(self):
        n_q = self.plan.counts().get("quarantine", 0)
        msg = f"Apply {len(self.plan.ops)} change(s) to\n{self.plan.root}?"
        if n_q:
            msg += f"\n\n{n_q} file(s) will be moved to the quarantine folder (not deleted)."
        msg += "\n\nYou can undo this batch later from the Quarantine & Undo tab."
        if QMessageBox.question(self, "Apply changes?", msg) == QMessageBox.Yes:
            self.accept()


# ====================================================================== overview tab
class OverviewTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        lay = QVBoxLayout(self)
        self.info = QLabel("Choose your music folder with <b>Open library folder…</b> to start.")
        self.info.setWordWrap(True)
        self.info.setTextFormat(Qt.RichText)
        lay.addWidget(self.info)
        self.table = QTableWidget()
        setup_table(self.table, ["Playlist folder", "Songs", "Old playlist file", "Folder"], 3)
        lay.addWidget(self.table, 1)
        self.errors = QPlainTextEdit(); self.errors.setReadOnly(True); self.errors.setMaximumHeight(110)
        self.errors.setPlaceholderText("Problems found while scanning appear here.")
        lay.addWidget(self.errors)

    def refresh(self, lib: Library | None, groups: list[DupGroup]):
        if not lib:
            return
        s = lib.summary()
        exts = ", ".join(f"{v} {k}" for k, v in s["by_ext"].items())
        extra = sum(len(g.paths) - 1 for g in groups)
        self.info.setText(
            f"<b>{lib.root}</b><br>{s['audio_files']} audio files ({exts}), {human_size(s['total_bytes'])}. "
            f"{s['folder_playlists']} folders used as playlists, {s['playlist_files']} playlist files (.m3u/.m3u8).<br>"
            f"<b>{len(groups)}</b> groups of likely duplicates, about <b>{extra}</b> extra copies.")
        self.table.setRowCount(len(lib.folder_playlists))
        for r, fp in enumerate(lib.folder_playlists):
            self.table.setItem(r, 0, ro_item(fp.name))
            self.table.setItem(r, 1, ro_item(len(fp.tracks)))
            self.table.setItem(r, 2, ro_item(dp(os.path.relpath(fp.m3u, lib.root)) if fp.m3u else "—"))
            self.table.setItem(r, 3, ro_item(dp(os.path.relpath(fp.folder, lib.root))))
        self.table.resizeColumnsToContents()
        self.errors.setPlainText("\n".join(lib.errors))


# ====================================================================== duplicates tab
class DuplicatesTab(QWidget):
    COLS = ["Keep", "Playlists", "File", "Format", "Size", "Bitrate", "Length", "Artist", "Title", "Album",
            "ISRC / Spotify", "Cover"]

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.groups: list[DupGroup] = []
        self.current: DupGroup | None = None
        lay = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(QLabel("Show:"))
        self.filter = QComboBox(); self.filter.addItems(["Undecided", "All", "Decided"])
        self.filter.currentTextChanged.connect(self.refresh_list)
        top.addWidget(self.filter)
        self.search = QLineEdit(); self.search.setPlaceholderText("Search artist / title / file…")
        self.search.textChanged.connect(self.refresh_list)
        top.addWidget(self.search, 1)
        self.count = QLabel()
        top.addWidget(self.count)
        accept_all = QPushButton("Use suggested copy for all undecided…")
        accept_all.setToolTip("Suggestion = highest bitrate, then has cover art, then most tags.")
        accept_all.clicked.connect(self.accept_all)
        top.addWidget(accept_all)
        lay.addLayout(top)

        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.currentItemChanged.connect(self._select)
        split.addWidget(self.list)
        right = QWidget(); rl = QVBoxLayout(right); rl.setContentsMargins(0, 0, 0, 0)
        self.reason = QLabel(); self.reason.setWordWrap(True)
        rl.addWidget(self.reason)
        self.table = QTableWidget()
        setup_table(self.table, self.COLS, None)
        self.table.itemSelectionChanged.connect(self._show_cover)
        self.table.doubleClicked.connect(lambda _: self._play())
        rl.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        self.cover = QLabel(); self.cover.setFixedSize(160, 160); self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet("border:1px solid #bbb; background:#f4f4f4")
        bottom.addWidget(self.cover)
        btns = QVBoxLayout()
        for text, fn, tip in [
            ("Keep the selected file, remove the others", self._keep_selected, "Others go to quarantine when you consolidate."),
            ("These are NOT duplicates (keep all)", self._ignore, "The group is left alone."),
            ("Undecide", self._undecide, ""),
            ("Play selected file", self._play, "Opens it in your default player."),
            ("Show in folder", self._reveal, ""),
        ]:
            b = QPushButton(text); b.setToolTip(tip); b.clicked.connect(fn); btns.addWidget(b)
        btns.addStretch(1)
        bottom.addLayout(btns)
        bottom.addStretch(1)
        rl.addLayout(bottom)
        split.addWidget(right)
        split.setSizes([330, 900])
        lay.addWidget(split, 1)
        self.button_group = QButtonGroup(self)
        self.button_group.idClicked.connect(self._radio)

    # data -------------------------------------------------------------------
    def set_groups(self, groups):
        self.groups = groups
        self.refresh_list()

    def _group_title(self, g: DupGroup) -> str:
        t = self.main.lib.track(g.paths[0])
        name = f"{t.display_artist} – {t.title}" if t and t.title else os.path.basename(g.paths[0])
        state = "✓" if g.keep else ("≠" if g.ignored else "•")
        return f"{state} {iso(name)}  ({len(g.paths)})"

    def refresh_list(self, *_):
        mode = self.filter.currentText()
        q = self.search.text().strip().casefold()
        self.list.blockSignals(True)
        self.list.clear()
        shown = 0
        for i, g in enumerate(self.groups):
            if mode == "Undecided" and g.decided or mode == "Decided" and not g.decided:
                continue
            title = self._group_title(g)
            if q and q not in title.casefold() and not any(q in p.casefold() for p in g.paths):
                continue
            it = QListWidgetItem(title)
            it.setData(Qt.UserRole, i)
            it.setToolTip(LABEL.get(g.reason, g.reason))
            if g.reason == "filename":
                it.setForeground(QBrush(QColor("#a15c00")))
            self.list.addItem(it)
            shown += 1
        self.list.blockSignals(False)
        decided = sum(g.decided for g in self.groups)
        self.count.setText(f"{decided} of {len(self.groups)} decided")
        if shown:
            self.list.setCurrentRow(0)
        else:
            self._select(None, None)

    def _select(self, cur, _prev):
        self.current = self.groups[cur.data(Qt.UserRole)] if cur else None
        self._fill_table()

    def _fill_table(self):
        g = self.current
        for b in self.button_group.buttons():
            self.button_group.removeButton(b)
        if not g:
            self.table.setRowCount(0); self.reason.setText(""); self.cover.clear()
            return
        lib = self.main.lib
        why = LABEL.get(g.reason, g.reason)
        also = sorted(LABEL[r] for r in g.reasons if r != g.reason)
        state = ("Decision: keep the checked file." if g.keep else
                 "Decision: not duplicates, all copies stay." if g.ignored else
                 "Undecided — nothing will happen to these files until you choose.")
        self.reason.setText(f"<b>Matched by:</b> {why}" + (f" (also: {', '.join(also)})" if also else "") +
                            f"<br>{state}")
        self.table.clearContents()
        self.table.setRowCount(0)
        self.table.setRowCount(len(g.paths))
        for r, p in enumerate(g.paths):
            t = lib.track(p)
            rb = QRadioButton()
            rb.setChecked(bool(g.keep) and norm_path(g.keep) == norm_path(p))
            if not g.keep and g.suggested == p:
                rb.setToolTip("Suggested")
            self.button_group.addButton(rb, r)
            w = QWidget(); hl = QHBoxLayout(w); hl.setContentsMargins(6, 0, 0, 0); hl.addWidget(rb)
            if g.suggested == p:
                hl.addWidget(QLabel("suggested"))
            self.table.setCellWidget(r, 0, w)
            ids = " / ".join(x for x in (t.isrc, t.spotify_id) if x)
            vals = [", ".join(t.playlists), dp(os.path.relpath(p, lib.root)), t.ext.lstrip(".") + (f" {t.codec}" if t.codec else ""),
                    human_size(t.size), f"{t.bitrate} kbps" if t.bitrate else "?", fmt_duration(t.duration),
                    t.display_artist, t.title, t.album, ids, "yes" if t.has_cover else "no"]
            for c, v in enumerate(vals, 1):
                self.table.setItem(r, c, ro_item(v, data=p, tip=str(v)))
        self.table.resizeColumnsToContents()
        self.table.setColumnWidth(2, min(self.table.columnWidth(2), 380))
        self.table.selectRow(0)

    def _show_cover(self):
        p = self._selected_path()
        self.cover.clear()
        if not p:
            return
        data = read_cover(p)
        if data:
            img = QImage.fromData(data)
            if not img.isNull():
                self.cover.setPixmap(QPixmap.fromImage(img).scaled(156, 156, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                return
        self.cover.setText("no cover art")

    def _selected_path(self) -> str | None:
        rows = self.table.selectionModel().selectedRows() if self.table.selectionModel() else []
        if not rows or not self.current:
            return None
        return self.current.paths[rows[0].row()]

    # decisions ----------------------------------------------------------------
    def _changed(self):
        save_decisions(self.main.lib.root, self.groups)
        row = self.list.currentRow()
        self.refresh_list()
        if self.list.count():
            self.list.setCurrentRow(min(row, self.list.count() - 1))

    def _radio(self, idx):
        if self.current:
            self.current.keep = self.current.paths[idx]
            self.current.ignored = False
            self._changed()

    def _keep_selected(self):
        p = self._selected_path()
        if p:
            self.current.keep, self.current.ignored = p, False
            self._changed()

    def _ignore(self):
        if self.current:
            self.current.keep, self.current.ignored = None, True
            self._changed()

    def _undecide(self):
        if self.current:
            self.current.keep, self.current.ignored = None, False
            self._changed()

    def accept_all(self):
        und = [g for g in self.groups if not g.decided]
        if not und:
            return
        weak = sum(g.reason == "filename" for g in und)
        msg = (f"Choose the suggested copy for {len(und)} undecided group(s)?\n\n"
               "Nothing is moved yet: you will still see a full preview before anything changes.")
        if weak:
            msg += f"\n\n{weak} of them were matched only by file name (no tags) and will be skipped; check those by hand."
        if QMessageBox.question(self, "Use suggestions", msg) != QMessageBox.Yes:
            return
        for g in und:
            if g.reason != "filename":
                g.keep = g.suggested
        self._changed()

    def _play(self):
        p = self._selected_path()
        if p:
            QDesktopServices.openUrl(QUrl.fromLocalFile(p))

    def _reveal(self):
        p = self._selected_path()
        if p:
            import subprocess
            subprocess.Popen(["explorer", "/select,", os.path.normpath(p)])


# ====================================================================== consolidate tab
class ConsolidateTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        lay = QVBoxLayout(self)
        intro = QLabel(
            "Turns every playlist folder into a <b>.m3u8 playlist file</b> in <i>Playlists\\</i> and keeps one copy of "
            "each song. Duplicates you marked for removal go to the quarantine folder; every playlist still lists "
            "all of its songs, pointing at the kept copy. You will see a full preview first.")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        box = QGroupBox("Where should the kept songs live?")
        bl = QVBoxLayout(box)
        self.move = QRadioButton("Move them into Library\\Artist\\Album\\NN - Title.ext (recommended)")
        self.keep = QRadioButton("Leave them where they are (only remove duplicates and write playlists)")
        self.move.setChecked(True)
        bl.addWidget(self.move); bl.addWidget(self.keep)
        lay.addWidget(box)
        self.retire = QCheckBox("Move the old .m3u file of each converted folder to quarantine (avoids duplicate playlists in Jellyfin)")
        self.retire.setChecked(True)
        self.rmdirs = QCheckBox("Remove playlist folders that end up empty")
        self.rmdirs.setChecked(True)
        self.cover = QCheckBox("Use an image found in a playlist folder (cover.jpg, folder.jpg…) as that playlist's cover")
        self.cover.setChecked(True)
        self.tidy = QCheckBox("Move playlist files that sit outside Playlists\\ into it (a playlist with the same "
                              "name is merged, never replaced)")
        self.tidy.setChecked(True)
        for w in (self.retire, self.rmdirs, self.cover, self.tidy):
            lay.addWidget(w)
        lay.addWidget(QLabel("Folders to convert into playlists:"))
        self.folders = QListWidget()
        lay.addWidget(self.folders, 1)
        row = QHBoxLayout()
        self.status = QLabel()
        row.addWidget(self.status, 1)
        b = QPushButton("Preview changes…")
        b.clicked.connect(self.preview)
        row.addWidget(b)
        lay.addLayout(row)

    def refresh(self, lib, groups):
        self.folders.clear()
        if not lib:
            return
        for fp in lib.folder_playlists:
            it = QListWidgetItem(f"{fp.name}   ({len(fp.tracks)} songs)   —   {dp(os.path.relpath(fp.folder, lib.root))}")
            it.setData(Qt.UserRole, fp.folder)
            it.setFlags(it.flags() | Qt.ItemIsUserCheckable)
            it.setCheckState(Qt.Checked)
            self.folders.addItem(it)
        und = sum(not g.decided for g in groups)
        rem = sum(len(g.removed()) for g in groups)
        self.status.setText(f"{rem} duplicate file(s) marked for quarantine. "
                            + (f"<span style='color:#a15c00'>{und} group(s) undecided: all their copies will be kept.</span>" if und else ""))

    def preview(self):
        lib = self.main.lib
        if not lib:
            return
        sel = [self.folders.item(i).data(Qt.UserRole) for i in range(self.folders.count())
               if self.folders.item(i).checkState() == Qt.Checked]
        opt = ConsolidateOptions(move_to_library=self.move.isChecked(), folders=sel,
                                 retire_old_m3u=self.retire.isChecked(), remove_empty_folders=self.rmdirs.isChecked(),
                                 copy_folder_cover=self.cover.isChecked(),
                                 tidy_stray_playlists=self.tidy.isChecked())
        try:
            plan = build_consolidation_plan(lib, self.main.groups, opt)
        except Exception as e:
            QMessageBox.critical(self, "Could not build the plan", str(e))
            return
        self.main.preview_and_apply(plan)


# ====================================================================== playlists tab
class SongPicker(QDialog):
    def __init__(self, lib: Library, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Add songs")
        self.resize(800, 560)
        lay = QVBoxLayout(self)
        self.q = QLineEdit(); self.q.setPlaceholderText("Search…")
        self.q.textChanged.connect(self._fill)
        lay.addWidget(self.q)
        self.table = QTableWidget(); setup_table(self.table, ["Artist", "Title", "Album", "Length", "File"], 4)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        lay.addWidget(self.table, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept); bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.lib = lib
        self.tracks = sorted(lib.tracks.values(), key=lambda t: (t.display_artist.casefold(), t.title.casefold()))
        self._fill()

    def _fill(self, *_):
        q = self.q.text().casefold()
        rows = [t for t in self.tracks if not q or q in f"{t.display_artist} {t.title} {t.album} {t.path}".casefold()]
        self.table.setRowCount(len(rows))
        for r, t in enumerate(rows):
            for c, v in enumerate([t.display_artist, t.title, t.album, fmt_duration(t.duration),
                                   dp(os.path.relpath(t.path, self.lib.root))]):
                self.table.setItem(r, c, ro_item(v, data=t.path))
        self.table.resizeColumnsToContents()

    def selected(self) -> list[str]:
        return [self.table.item(i.row(), 0).data(Qt.UserRole) for i in self.table.selectionModel().selectedRows()]


class ImportDialog(QDialog):
    """Review newly downloaded files before they are added to a playlist (and to Library\\)."""
    ACTIONS = [
        (ADD, "Add to library"),
        (USE_EXISTING, "Use the library copy, quarantine this download"),
        (USE_EXISTING_KEEP, "Use the library copy, leave this download alone"),
        (SKIP, "Skip"),
    ]

    def __init__(self, lib: Library, items: list[ImportItem], playlist: EditablePlaylist, parent=None):
        super().__init__(parent)
        self.lib, self.items, self.playlist = lib, items, playlist
        self.setWindowTitle(f"Add new songs to “{playlist.name}”")
        self.resize(1250, 560)
        lay = QVBoxLayout(self)
        n_dup = sum(1 for i in items if i.existing)
        head = QLabel(
            f"<b>{len(items)}</b> file(s). New songs are moved into <i>Library\\Artist\\Album\\</i>; "
            f"<b>{n_dup}</b> are already in your library, so the playlist will point at that copy instead. "
            "Nothing happens until you save the playlist and confirm the preview.")
        head.setWordWrap(True)
        lay.addWidget(head)
        self.skip_present = QCheckBox("Don't add songs that are already in this playlist")
        self.skip_present.setChecked(True)
        lay.addWidget(self.skip_present)
        self.table = QTableWidget()
        setup_table(self.table, ["File", "Artist – Title", "Length", "Bitrate", "Found in library", "Action", "Will be stored at"], 6)
        lay.addWidget(self.table, 1)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.button(QDialogButtonBox.Ok).setText("Add to playlist")
        bb.accepted.connect(self._accept); bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.table.setRowCount(len(items))
        self.combos = []
        for r, it in enumerate(items):
            t = it.track
            name = f"{t.display_artist} – {t.title}" if t.title else os.path.splitext(os.path.basename(it.src))[0]
            found = ""
            if it.existing:
                found = f"{self._rel(it.existing)}  ({it.reason})"
            elif it.in_library:
                found = "this file is already in Library\\"
            vals = [dp(it.src), name, fmt_duration(t.duration), f"{t.bitrate} kbps" if t.bitrate else "?", found]
            for c, v in enumerate(vals):
                self.table.setItem(r, c, ro_item(v, tip=str(v)))
            cb = QComboBox()
            for key, label in self.ACTIONS:
                if key in (USE_EXISTING, USE_EXISTING_KEEP) and not it.existing:
                    continue
                cb.addItem(label, key)
            cb.setCurrentIndex(max(0, cb.findData(it.action)))
            cb.currentIndexChanged.connect(lambda _i, r=r: self._changed(r))
            self.table.setCellWidget(r, 5, cb)
            self.combos.append(cb)
            self._changed(r)
        self.table.resizeColumnsToContents()
        for c in (0, 4):
            self.table.setColumnWidth(c, min(self.table.columnWidth(c), 320))

    def _rel(self, p):
        try:
            r = os.path.relpath(p, self.lib.root)
            return dp(p if r.startswith("..") else r)
        except ValueError:
            return dp(p)

    def _changed(self, r):
        it = self.items[r]
        it.action = self.combos[r].currentData()
        fp = it.final_path
        self.table.setItem(r, 6, ro_item(self._rel(fp) if fp else "—"))

    def _accept(self):
        adds = {norm_path(i.dst) for i in self.items if i.action == ADD}
        dangling = [i for i in self.items if i.action in (USE_EXISTING, USE_EXISTING_KEEP) and i.existing
                    and self.lib.track(i.existing) is None and norm_path(i.existing) not in adds]
        if dangling:
            QMessageBox.warning(self, "Check the actions",
                                "Some files are marked as duplicates of another selected file that you set to Skip:\n"
                                + "\n".join(os.path.basename(i.src) for i in dangling[:10]))
            return
        self.accept()


class PlaylistsTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.playlists: list[EditablePlaylist] = []
        self.cur: EditablePlaylist | None = None
        lay = QHBoxLayout(self)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        for text, fn in [("New playlist…", self._new), ("Rename…", self._rename), ("Delete", self._delete)]:
            b = QPushButton(text); b.clicked.connect(fn); left.addWidget(b)
        lw = QWidget(); lw.setLayout(left); lw.setMaximumWidth(320)
        lay.addWidget(lw)

        right = QVBoxLayout()
        head = QHBoxLayout()
        self.cover = QLabel(); self.cover.setFixedSize(180, 180); self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet("border:1px solid #bbb; background:#f4f4f4")
        head.addWidget(self.cover)
        cv = QVBoxLayout()
        self.title = QLabel(); self.title.setStyleSheet("font-size:16px; font-weight:600")
        cv.addWidget(self.title)
        self.path = QLabel(); self.path.setWordWrap(True); self.path.setStyleSheet("color:#666")
        cv.addWidget(self.path)
        b = QPushButton("Set cover image…"); b.clicked.connect(self._set_cover); cv.addWidget(b)
        b = QPushButton("Remove cover image"); b.clicked.connect(self._remove_cover); cv.addWidget(b)
        note = QLabel("Saved as “&lt;playlist name&gt;-poster.jpg” next to the playlist file, which Jellyfin "
                      "shows as the playlist's picture after its next library scan.")
        note.setWordWrap(True); note.setStyleSheet("color:#666")
        cv.addWidget(note)
        cv.addStretch(1)
        head.addLayout(cv, 1)
        right.addLayout(head)
        self.songs = QListWidget()
        self.songs.setDragDropMode(QAbstractItemView.InternalMove)
        self.songs.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.songs.model().rowsMoved.connect(self._sync_order)
        right.addWidget(self.songs, 1)
        row = QHBoxLayout()
        new_btn = QPushButton("Add new downloaded songs…")
        new_btn.setToolTip("Pick newly downloaded files (or a folder). New songs go into Library\\, "
                           "songs you already have are matched to your existing copy.")
        menu = QMenu(new_btn)
        menu.addAction("Choose files…", self._import_files)
        menu.addAction("Choose a folder…", self._import_folder)
        new_btn.setMenu(menu)
        row.addWidget(new_btn)
        yt = QPushButton("Download from YouTube…")
        yt.setToolTip("Paste a YouTube / YouTube Music link: the song is downloaded into Library\\ and added "
                      "to this playlist (after a preview).")
        yt.clicked.connect(self._youtube)
        row.addWidget(yt)
        for text, fn, tip in [
                ("Add songs from library…", self._add, ""),
                ("Remove from playlist", self._remove_songs, "Takes the selected songs out of this playlist. "
                                                             "The files stay in your library."),
                ("Remove from library…", self._remove_from_library,
                 "Takes the selected songs out of the library: out of every playlist, and the files go to the "
                 "quarantine folder (not deleted, undoable)."),
                ("Move up", lambda: self._move(-1), ""), ("Move down", lambda: self._move(1), "")]:
            b = QPushButton(text); b.clicked.connect(fn); b.setToolTip(tip); row.addWidget(b)
        row.addStretch(1)
        self.dirty = QLabel()
        row.addWidget(self.dirty)
        b = QPushButton("Discard changes"); b.clicked.connect(self._discard); row.addWidget(b)
        b = QPushButton("Preview && save…"); b.clicked.connect(self._save); row.addWidget(b)
        right.addLayout(row)
        rw = QWidget(); rw.setLayout(right)
        lay.addWidget(rw, 1)

    def refresh(self, lib, groups):
        self.playlists = []
        self.imports: list[ImportItem] = []        # proposed, not saved yet
        self.pending_tracks: dict = {}              # norm(final path) -> Track, for display/#EXTINF
        self.removals: list[str] = []               # songs to take out of the library on save
        if lib:
            for pf in sorted(lib.playlist_files, key=lambda p: p.name.casefold()):
                try:
                    self.playlists.append(load_editable(pf.path))
                except OSError:
                    pass
        self._fill_list()

    @property
    def playlists_dir(self):
        return os.path.join(self.main.lib.root, "Playlists")

    def _fill_list(self, keep_row=None):
        self.list.blockSignals(True)
        self.list.clear()
        for pl in self.playlists:
            label = pl.name + ("  *" if pl.dirty else "")
            if pl.deleted:
                label = "✖ " + pl.original_name + "  (will be deleted)"
            it = QListWidgetItem(label)
            if pl.path:
                it.setToolTip(os.path.relpath(pl.path, self.main.lib.root))
            self.list.addItem(it)
        self.list.blockSignals(False)
        n = sum(pl.dirty for pl in self.playlists)
        bits = [f"{n} playlist(s) with unsaved changes"] if n else []
        if self.removals:
            bits.append(f"{len(self.removals)} song(s) to remove from the library")
        self.dirty.setText("; ".join(bits))
        if self.playlists:
            self.list.setCurrentRow(keep_row if keep_row is not None and keep_row < len(self.playlists) else 0)
        else:
            self._select(-1)

    def _select(self, row):
        self.cur = self.playlists[row] if 0 <= row < len(self.playlists) else None
        self._show()

    def _show(self):
        pl = self.cur
        self.songs.clear()
        self.cover.clear()
        if not pl:
            self.title.setText(""); self.path.setText("")
            return
        self.title.setText(pl.name)
        self.path.setText(dp(os.path.relpath(pl.path, self.main.lib.root)) if pl.path else
                          f"new — will be saved in {os.path.relpath(self.playlists_dir, self.main.lib.root)}\\")
        lib = self.main.lib
        for p in pl.entries:
            t = lib.track(p)
            new = t is None and norm_path(p) in self.pending_tracks
            if new:
                t = self.pending_tracks[norm_path(p)]
            if t:
                name = f"{t.display_artist} – {t.title}" if t.title else os.path.basename(p)
                text = ("＋ new: " if new else "") + iso(name) + f"   ({fmt_duration(t.duration)})"
            else:
                text = f"⚠ missing: {os.path.basename(p)}"
            it = QListWidgetItem(text)
            it.setData(Qt.UserRole, p)
            it.setToolTip(dp(os.path.relpath(p, lib.root) if t else p))
            if not t:
                it.setForeground(QBrush(QColor("#b00020")))
            self.songs.addItem(it)
        img = None
        if pl.new_cover:
            img = QImage.fromData(pl.new_cover[0])
        elif not pl.remove_cover and pl.cover_path():
            img = QImage(long_path(pl.cover_path()))
        if img is not None and not img.isNull():
            self.cover.setPixmap(QPixmap.fromImage(img).scaled(176, 176, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            self.cover.setText("no cover")

    def _changed(self):
        self._fill_list(self.list.currentRow())

    def _sync_order(self, *_):
        if self.cur:
            self.cur.entries = [self.songs.item(i).data(Qt.UserRole) for i in range(self.songs.count())]
            self._changed()

    def _new(self):
        if not self.main.lib:
            return
        name, ok = QInputDialog.getText(self, "New playlist", "Name:")
        if ok and name.strip():
            self.playlists.append(EditablePlaylist(name=name.strip(), path=None))
            self._fill_list(len(self.playlists) - 1)

    def _rename(self):
        if not self.cur or self.cur.deleted:
            return
        name, ok = QInputDialog.getText(self, "Rename playlist", "New name:", text=self.cur.name)
        if ok and name.strip():
            self.cur.name = name.strip()
            self._changed()

    def _delete(self):
        if not self.cur:
            return
        if self.cur.is_new:
            self.playlists.remove(self.cur)
            self._fill_list()
            return
        self.cur.deleted = not self.cur.deleted
        self._changed()

    def _import_files(self):
        if not self.cur or self.cur.deleted:
            QMessageBox.information(self, "Add new songs", "Select (or create) a playlist first.")
            return
        start = self.main.settings.value("last_import", os.path.expanduser("~\\Downloads"))
        paths, _ = QFileDialog.getOpenFileNames(self, "Choose new songs", start,
                                                "Audio (*.m4a *.mp3 *.flac *.ogg *.opus *.wav *.aac *.wma)")
        if paths:
            self.main.settings.setValue("last_import", os.path.dirname(paths[0]))
            self._import(paths)

    def _import_folder(self):
        if not self.cur or self.cur.deleted:
            QMessageBox.information(self, "Add new songs", "Select (or create) a playlist first.")
            return
        start = self.main.settings.value("last_import", os.path.expanduser("~\\Downloads"))
        d = QFileDialog.getExistingDirectory(self, "Choose a folder of new songs", start)
        if d:
            self.main.settings.setValue("last_import", d)
            self._import([d])

    def _import(self, paths):
        lib = self.main.lib
        pending = {i.src: i.dst for i in self.imports if i.action == ADD}
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            items = analyse_imports(lib, paths, pending=pending, reserved=set(pending.values()))
        finally:
            QApplication.restoreOverrideCursor()
        if not items:
            QMessageBox.information(self, "Add new songs", "No audio files found there.")
            return
        d = ImportDialog(lib, items, self.cur, self)
        if not d.exec():
            return
        present = {norm_path(p) for p in self.cur.entries}
        added = 0
        for it in items:
            fp = it.final_path
            if not fp:
                continue
            # remember the file action even when the song is already in the playlist
            # (e.g. a re-download: its duplicate still goes to quarantine if that was chosen)
            if not any(norm_path(x.src) == norm_path(it.src) for x in self.imports):
                self.imports.append(it)
            if it.action == ADD:
                self.pending_tracks[norm_path(fp)] = it.track
            if d.skip_present.isChecked() and norm_path(fp) in present:
                continue
            self.cur.entries.append(fp)
            present.add(norm_path(fp))
            added += 1
        self._changed()
        self.main.statusBar().showMessage(f"{added} song(s) added to “{self.cur.name}”. Click Preview & save to apply.", 8000)

    def _add(self):
        if not self.cur:
            return
        d = SongPicker(self.main.lib, self)
        if d.exec():
            self.cur.entries.extend(d.selected())
            self._changed()

    def _remove_songs(self):
        if not self.cur:
            return
        rows = sorted({i.row() for i in self.songs.selectedIndexes()}, reverse=True)
        for r in rows:
            del self.cur.entries[r]
        self._changed()

    def _remove_from_library(self):
        if not self.cur or not self.main.lib:
            return
        lib = self.main.lib
        rows = sorted({i.row() for i in self.songs.selectedIndexes()})
        paths, seen = [], set()
        for r in rows:
            p = self.songs.item(r).data(Qt.UserRole)
            if lib.track(p) and norm_path(p) not in seen:
                seen.add(norm_path(p)); paths.append(p)
        if not paths:
            QMessageBox.information(self, "Remove from library",
                                    "Select one or more songs from your library first. (New songs that aren't "
                                    "saved yet, and missing ones, can only be removed from the playlist.)")
            return
        others = sorted({pl.name for pl in self.playlists if pl is not self.cur and not pl.deleted
                         and any(norm_path(e) in seen for e in pl.entries)}, key=str.casefold)
        names = []
        for p in paths[:12]:
            t = lib.track(p)
            names.append("• " + iso(f"{t.display_artist} – {t.title}" if t.title else os.path.basename(p)))
        if len(paths) > 12:
            names.append(f"…and {len(paths) - 12} more")
        msg = (f"Remove {len(paths)} song(s) from your library?\n\n" + "\n".join(names) +
               f"\n\nThey are taken out of “{self.cur.name}”")
        msg += (" and also out of: " + ", ".join(others) + ".") if others else "."
        msg += ("\nThe files go to the quarantine folder (not deleted; you can restore them or undo)."
                "\n\nNothing changes until you press Preview & save.")
        if QMessageBox.question(self, "Remove from library", msg) != QMessageBox.Yes:
            return
        for pl in self.playlists:
            pl.entries = [e for e in pl.entries if norm_path(e) not in seen]
        self.removals.extend(paths)
        self._changed()

    def _move(self, delta):
        if not self.cur:
            return
        rows = sorted({i.row() for i in self.songs.selectedIndexes()})
        if not rows:
            return
        e = self.cur.entries
        if delta < 0 and rows[0] == 0 or delta > 0 and rows[-1] == len(e) - 1:
            return
        for r in (rows if delta < 0 else reversed(rows)):
            e[r], e[r + delta] = e[r + delta], e[r]
        self._changed()
        for r in rows:
            self.songs.item(r + delta).setSelected(True)

    def _set_cover(self):
        if not self.cur:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose a cover image", "",
                                              "Images (*.jpg *.jpeg *.png *.webp *.bmp *.gif)")
        if not path:
            return
        ext = os.path.splitext(path)[1].lower()
        with open(path, "rb") as f:
            data = f.read()
        img = QImage.fromData(data)
        if img.isNull():
            QMessageBox.warning(self, "Not an image", "That file could not be read as an image.")
            return
        if ext not in SUPPORTED_COVER_EXTS or max(img.width(), img.height()) > 2000:
            # convert to a reasonably sized JPEG Jellyfin can show
            from PySide6.QtCore import QBuffer, QByteArray, QIODevice
            if max(img.width(), img.height()) > 2000:
                img = img.scaled(2000, 2000, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            ba = QByteArray(); buf = QBuffer(ba); buf.open(QIODevice.WriteOnly)
            img.save(buf, "JPG", 90)
            data, ext = bytes(ba), ".jpg"
        if ext == ".jpeg":
            ext = ".jpg"
        self.cur.new_cover = (data, ext)
        self.cur.remove_cover = False
        self._changed()

    def _remove_cover(self):
        if self.cur:
            self.cur.new_cover = None
            self.cur.remove_cover = True
            self._changed()

    def _youtube(self):
        from .gui_phone import download_from_youtube
        cur = self.cur.name if self.cur and self.cur.path else None
        unsaved = any(pl.dirty for pl in self.playlists) or bool(self.imports) or bool(self.removals)
        download_from_youtube(self.main, cur, unsaved)

    def _discard(self):
        if QMessageBox.question(self, "Discard", "Forget all unsaved playlist changes?") == QMessageBox.Yes:
            self.refresh(self.main.lib, self.main.groups)

    def _save(self):
        if not self.main.lib:
            return
        lib = self.main.lib

        def info(p):
            t = lib.track(p) or self.pending_tracks.get(norm_path(p))
            if not t:
                return None
            return t.duration, (f"{t.display_artist} - {t.title}" if t.display_artist else t.title)
        plan = plan_playlist_changes(lib.root, self.playlists, self.playlists_dir, info, imports=self.imports,
                                     removals=self.removals)
        if not plan.ops and not plan.warnings and not plan.blockers:
            QMessageBox.information(self, "Nothing to save", "There are no unsaved playlist changes.")
            return
        self.main.preview_and_apply(plan)


# ====================================================================== quarantine & undo tab
class QuarantineTab(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel("<b>Quarantine</b> — files removed by this app. Nothing here is deleted until you say so."))
        self.q = QTableWidget(); setup_table(self.q, ["Batch", "Original location", "Size", "Now at"], 1)
        self.q.setSelectionMode(QAbstractItemView.ExtendedSelection)
        lay.addWidget(self.q, 2)
        row = QHBoxLayout()
        self.qinfo = QLabel(); row.addWidget(self.qinfo, 1)
        for text, fn in [("Restore selected…", self._restore), ("Send selected to Recycle Bin…", self._recycle),
                         ("Delete selected permanently…", self._delete), ("Open quarantine folder", self._open)]:
            b = QPushButton(text); b.clicked.connect(fn); row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(QLabel("<b>Undo log</b> — every batch of changes this app applied, newest first."))
        self.h = QTableWidget(); setup_table(self.h, ["Batch", "When", "What", "Changes", "Status"], 2)
        lay.addWidget(self.h, 1)
        row = QHBoxLayout(); row.addStretch(1)
        b = QPushButton("Undo selected batch…"); b.clicked.connect(self._undo); row.addWidget(b)
        lay.addLayout(row)
        self.items: list[ops.QuarantineItem] = []
        self.journals: list[dict] = []

    def refresh(self, lib, groups):
        if not lib:
            return
        self.items = ops.list_quarantine(lib.root)
        self.q.setRowCount(len(self.items))
        for r, it in enumerate(self.items):
            vals = [it.session, dp(os.path.relpath(it.original, lib.root)), human_size(it.size), dp(os.path.relpath(it.qpath, lib.root))]
            for c, v in enumerate(vals):
                self.q.setItem(r, c, ro_item(v, tip=str(v)))
        self.q.resizeColumnsToContents()
        self.qinfo.setText(f"{len(self.items)} file(s), {human_size(sum(i.size for i in self.items))}")
        self.journals = ops.list_journals(lib.root)
        self.h.setRowCount(len(self.journals))
        for r, j in enumerate(self.journals):
            counts = ", ".join(f"{k}: {v}" for k, v in sorted(j.get("counts", {}).items()))
            vals = [j.get("id"), j.get("created", "").replace("T", " "), j.get("title"),
                    f"{j.get('applied_ops', '?')} ({counts})", j.get("status")]
            for c, v in enumerate(vals):
                self.h.setItem(r, c, ro_item(v, tip=str(v)))
        self.h.resizeColumnsToContents()

    def _sel(self):
        return [self.items[i.row()] for i in self.q.selectionModel().selectedRows()]

    def _restore(self):
        items = self._sel()
        if not items:
            QMessageBox.information(self, "Restore", "Select the files to restore first.")
            return
        self.main.preview_and_apply(ops.restore_plan(self.main.lib.root, items))

    def _recycle(self):
        items = self._sel()
        if items and QMessageBox.question(
                self, "Send to Recycle Bin",
                f"Send {len(items)} quarantined file(s) to the Windows Recycle Bin?\n\n"
                "You can still get them back from the Recycle Bin until it is emptied.") == QMessageBox.Yes:
            self._finish(ops.empty_quarantine(self.main.lib.root, items, to_recycle_bin=True))

    def _delete(self):
        items = self._sel()
        if not items:
            return
        if QMessageBox.warning(self, "Delete permanently",
                               f"PERMANENTLY delete {len(items)} file(s) ({human_size(sum(i.size for i in items))})?\n\n"
                               "This cannot be undone.", QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        text, ok = QInputDialog.getText(self, "Confirm", 'Type DELETE to confirm permanent deletion:')
        if ok and text.strip() == "DELETE":
            self._finish(ops.empty_quarantine(self.main.lib.root, items, to_recycle_bin=False))

    def _finish(self, problems):
        if problems:
            QMessageBox.warning(self, "Some files could not be removed", "\n".join(problems[:20]))
        self.refresh(self.main.lib, self.main.groups)

    def _open(self):
        d = ops.quarantine_root(self.main.lib.root)
        os.makedirs(d, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(d))

    def _undo(self):
        rows = self.h.selectionModel().selectedRows()
        if not rows:
            return
        j = self.journals[rows[0].row()]
        if j.get("status") == "undone":
            QMessageBox.information(self, "Undo", "That batch has already been undone.")
            return
        newer = [x for x in self.journals if x.get("id", "") > j.get("id", "") and x.get("status") not in ("undone",)]
        msg = f"Undo “{j.get('title')}” ({j.get('applied_ops')} changes)?\n\nFiles are moved back to where they were."
        if newer:
            msg += (f"\n\nNote: {len(newer)} newer batch(es) exist. Undo those first if they touched the same files; "
                    "anything that cannot be moved back safely is skipped and reported.")
        if QMessageBox.question(self, "Undo", msg) == QMessageBox.Yes:
            self.main.run_bg(ops.undo_journal, self.main.lib.root, j["id"],
                             on_done=lambda probs: self.main.after_apply(
                                 "Undo finished." + ("\n\nSkipped:\n" + "\n".join(probs[:20]) if probs else "")))


# ====================================================================== main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        self.resize(1300, 820)
        self.settings = QSettings("MusicLibraryTidy", "MusicLibraryTidy")
        self.lib: Library | None = None
        self.groups: list[DupGroup] = []
        self._threads = []

        tb = QToolBar(); tb.setMovable(False); self.addToolBar(tb)
        a = QAction("Open library folder…", self); a.triggered.connect(self.choose_folder); tb.addAction(a)
        a = QAction("Rescan", self); a.triggered.connect(self.rescan); tb.addAction(a)
        a = QAction("Check for updates…", self); a.triggered.connect(lambda: self.check_updates(quiet=False))
        tb.addAction(a)
        tb.addSeparator()
        self.root_label = QLabel("  No folder chosen"); tb.addWidget(self.root_label)

        self.tabs = QTabWidget()
        self.overview = OverviewTab(self)
        self.dups = DuplicatesTab(self)
        self.consolidate = ConsolidateTab(self)
        self.playlists = PlaylistsTab(self)
        self.quarantine = QuarantineTab(self)
        from .gui_phone import PhoneTab
        self.phone = PhoneTab(self)
        self.tabs.addTab(self.overview, "1. Overview")
        self.tabs.addTab(self.dups, "2. Duplicates")
        self.tabs.addTab(self.consolidate, "3. Consolidate")
        self.tabs.addTab(self.playlists, "Playlists")
        self.tabs.addTab(self.quarantine, "Quarantine && Undo")
        self.tabs.addTab(self.phone, "Phone (Discord)")
        self.setCentralWidget(self.tabs)
        self.progress = QProgressBar(); self.progress.setMaximumWidth(300); self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.update_btn = QPushButton(); self.update_btn.hide()
        self.update_btn.setStyleSheet("font-weight:bold")
        self.statusBar().addPermanentWidget(self.update_btn)
        self._release = None
        self.update_btn.clicked.connect(lambda: self.install_update(self._release))
        self._upd = _UpdateRelay(self)
        self._upd.result.connect(self._update_result)
        from . import updater
        updater.cleanup_old()
        if updater.is_frozen():
            self.check_updates(quiet=True)

    # background runner ------------------------------------------------------
    def run_bg(self, fn, *args, on_done=None):
        self.setEnabled(False)
        self.progress.show(); self.progress.setRange(0, 0)
        th = QThread(self)
        w = _Worker(fn, *args)
        w.moveToThread(th)
        th.started.connect(w.run)

        def prog(i, n, msg):
            self.progress.setRange(0, max(n, 1)); self.progress.setValue(i)
            self.statusBar().showMessage(msg)

        def finish():
            th.quit(); th.wait()
            self._threads.remove((th, w, relay))
            relay.deleteLater()
            self.setEnabled(True); self.progress.hide()

        def ok(res):
            finish()
            self.statusBar().showMessage("Ready", 4000)
            if on_done:
                on_done(res)

        def bad(msg):
            finish()
            QMessageBox.critical(self, "Something went wrong", msg[:3000])
            if self.lib:
                self.rescan()

        relay = _Relay(self)
        w.progress.connect(relay.progress); w.done.connect(relay.done); w.failed.connect(relay.failed)
        relay.progress.connect(prog); relay.done.connect(ok); relay.failed.connect(bad)
        self._threads.append((th, w, relay))
        th.start()

    # updates ----------------------------------------------------------------
    def check_updates(self, quiet: bool):
        import threading
        from . import updater

        def work():
            try:
                newer, rel = updater.check()
                self._upd.result.emit((quiet, newer, rel, None))
            except Exception as e:
                self._upd.result.emit((quiet, False, None, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def _update_result(self, res):
        quiet, newer, rel, err = res
        if err:
            if not quiet:
                QMessageBox.warning(self, "Updates", err)
            return
        if newer:
            self._release = rel
            self.update_btn.setText(f"⬆ Update to Tarab {rel.version}")
            self.update_btn.show()
            if not quiet:
                self.install_update(rel)
        elif not quiet:
            QMessageBox.information(self, "Updates", f"You have the newest version ({__version__}).")

    def install_update(self, rel):
        from . import updater
        from .gui_phone import bot_pid
        if rel is None:
            return
        if not updater.is_frozen():
            QMessageBox.information(self, "Updates", "This copy runs from source code: update it with git.")
            return
        msg = f"Update Tarab {__version__} → {rel.version}?\n\n"
        if rel.notes:
            msg += rel.notes[:1500] + "\n\n"
        msg += "Tarab restarts after the update"
        msg += ", and so does the Discord bot." if bot_pid() else "."
        msg += " Your music and settings are not touched."
        if QMessageBox.question(self, "Update Tarab", msg) != QMessageBox.Yes:
            return
        pt = self.playlists
        if any(pl.dirty for pl in getattr(pt, "playlists", [])) or getattr(pt, "imports", None) \
                or getattr(pt, "removals", None):
            if QMessageBox.question(self, "Unsaved changes", "You have unsaved playlist changes, which an update "
                                    "throws away. Update anyway?") != QMessageBox.Yes:
                return

        def work(progress=None):
            return updater.install(rel, lambda m: progress(0, 0, m) if progress else None)

        def done(_path):
            import subprocess
            pid = bot_pid()
            if pid:   # the bot runs the old code: restart it on the new exe
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], creationflags=0x08000000,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                updater.launch(["--bot", "--after-update"])
            args = [self.lib.root] if self.lib else []
            updater.launch(args)
            QApplication.quit()
        self.run_bg(work, on_done=done)

    # library ----------------------------------------------------------------
    def choose_folder(self):
        start = self.settings.value("last_root", os.path.expanduser("~"))
        d = QFileDialog.getExistingDirectory(self, "Choose your music folder", start)
        if d:
            self.open_root(d)

    def open_root(self, root):
        root = os.path.normpath(root)
        self.settings.setValue("last_root", root)
        self.root_label.setText("  " + root)
        self.run_bg(scan, root, on_done=self._scanned)

    def rescan(self):
        if self.lib:
            self.run_bg(scan, self.lib.root, on_done=self._scanned)

    def _scanned(self, lib: Library):
        self.lib = lib
        self.groups = find_duplicates(lib.tracks)
        load_decisions(lib.root, self.groups)
        self.overview.refresh(lib, self.groups)
        self.dups.set_groups(self.groups)
        self.consolidate.refresh(lib, self.groups)
        self.playlists.refresh(lib, self.groups)
        self.quarantine.refresh(lib, self.groups)
        self.statusBar().showMessage(f"Scanned {len(lib.tracks)} files, {len(self.groups)} duplicate groups", 8000)

    # plans --------------------------------------------------------------------
    def preview_and_apply(self, plan: ops.Plan):
        d = PlanDialog(plan, self)
        if d.exec() != QDialog.Accepted:
            return
        self.run_bg(ops.apply_plan, plan, on_done=lambda jid: self.after_apply(
            f"Done. {len(plan.ops)} change(s) applied.\nUndo log entry: {jid}"))

    def after_apply(self, message):
        QMessageBox.information(self, APP_NAME, message)
        self.rescan()


def main(argv=None):
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    if os.path.isfile(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))
    w = MainWindow()
    w.show()
    args = (argv or sys.argv)[1:]
    if args and os.path.isdir(args[0]):
        w.open_root(args[0])
    return app.exec()
