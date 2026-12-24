"""Qt (PySide6) user interface."""
from __future__ import annotations

import os
import sys
import traceback

from PySide6.QtCore import QEvent, QObject, QSettings, QSize, Qt, QThread, QUrl, Signal
from PySide6.QtGui import QAction, QBrush, QColor, QDesktopServices, QFont, QIcon, QImage, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QProgressBar, QPushButton,
    QRadioButton, QSplitter, QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QToolBar,
    QVBoxLayout, QWidget,
)

from . import __version__, art, ops
from .matcher import LABEL, DupGroup, find_duplicates, load_decisions, save_decisions
from .planner import ConsolidateOptions, build_consolidation_plan
from .importer import ADD, SKIP, USE_EXISTING, USE_EXISTING_KEEP, ImportItem, analyse_imports
from .playlists import EditablePlaylist, load_editable, plan_playlist_changes
from .scanner import Library, scan
from .tags import read_cover
from .flowlayout import FlowLayout
from .util import fmt_duration, human_size, long_path, norm_path

APP_NAME = "Tarab"
ICON_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets", "icon.png")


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
                      "<i>Clean up → Quarantine &amp; Undo</i>.")
        head.setWordWrap(True)
        lay.addWidget(head)
        self.problems = plan.validate()
        for w in plan.warnings:
            lab = QLabel("⚠ " + w); lab.setWordWrap(True); lab.setStyleSheet("color:#f0a64a")
            lay.addWidget(lab)
        if self.problems:
            lab = QLabel("✖ This plan cannot be applied:\n" + "\n".join(self.problems[:10]))
            lab.setStyleSheet("color:#ff8a80"); lab.setWordWrap(True)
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
        msg += "\n\nYou can undo this batch later in Clean up → Quarantine & Undo."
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
        top = FlowLayout()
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
        tip = QLabel("Double-click a copy to play it. Double-click another copy while it plays: it continues at "
                     "the same moment, so you can hear the difference (e.g. a censored version).")
        tip.setWordWrap(True); tip.setStyleSheet("color:#a7a7a7")
        rl.addWidget(tip)
        self.table = QTableWidget()
        setup_table(self.table, self.COLS, None)
        self.table.itemSelectionChanged.connect(self._show_cover)
        self.table.doubleClicked.connect(lambda _: self._play())
        rl.addWidget(self.table, 1)
        bottom = QHBoxLayout()
        self.cover = QLabel(); self.cover.setFixedSize(160, 160); self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setStyleSheet("border:none; border-radius:8px; background:#282828")
        bottom.addWidget(self.cover)
        btns = QVBoxLayout()
        for text, fn, tip in [
            ("Keep the selected file, remove the others", self._keep_selected, "Others go to quarantine when you consolidate."),
            ("These are NOT duplicates (keep all)", self._ignore, "The group is left alone."),
            ("Undecide", self._undecide, ""),
            ("▶  Play selected copy", self._play, "Plays it in Tarab. Switch to another copy while it plays and "
                                                   "it continues at the same moment, so you can compare them."),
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
                it.setForeground(QBrush(QColor("#f0a64a")))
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
        if not p:
            return
        bar = self.main.player_bar
        same_group = bool(self.current and bar.current and
                          any(norm_path(x) == norm_path(bar.current) for x in self.current.paths))
        n = next((i for i, x in enumerate(self.current.paths) if norm_path(x) == norm_path(p)), 0) + 1 \
            if self.current else 1
        bar.play_file(p, context=f"Comparing duplicates: copy {n}", keep_position=same_group)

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
        self.move = QRadioButton("Move them into Library\\Artist\\Album\\ (recommended)")
        self.move.setToolTip("Library\\Artist\\Album\\NN - Title.ext")
        self.keep = QRadioButton("Leave them where they are")
        self.keep.setToolTip("Only remove duplicates and write playlists")
        self.move.setChecked(True)
        bl.addWidget(self.move); bl.addWidget(self.keep)
        lay.addWidget(box)
        self.retire = QCheckBox("Quarantine each converted folder's old .m3u")
        self.retire.setToolTip("Avoids the same playlist showing twice in Jellyfin")
        self.retire.setChecked(True)
        self.rmdirs = QCheckBox("Remove playlist folders that end up empty")
        self.rmdirs.setChecked(True)
        self.cover = QCheckBox("Use a folder's cover image as the playlist cover")
        self.cover.setToolTip("cover.jpg, folder.jpg… found in a playlist folder")
        self.cover.setChecked(True)
        self.tidy = QCheckBox("Move stray playlist files into Playlists\\")
        self.tidy.setToolTip("Playlist files outside Playlists\\ are moved in; one with the same name is merged, "
                             "never replaced")
        self.tidy.setChecked(True)
        for w in (self.retire, self.rmdirs, self.cover, self.tidy):
            lay.addWidget(w)
        lay.addWidget(QLabel("Folders to convert into playlists:"))
        self.folders = QListWidget()
        lay.addWidget(self.folders, 1)
        row = FlowLayout()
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
                            + (f"<span style='color:#f0a64a'>{und} group(s) undecided: all their copies will be kept.</span>" if und else ""))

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


def jellyfin_playlists_in(plan):
    from .jellyfin import playlist_names_in
    return playlist_names_in(plan)


class _PlaylistHeader(QWidget):
    """Big playlist header: a colour gradient taken from the cover, the cover, 'Playlist', the title, stats."""

    def __init__(self, tab):
        super().__init__()
        from PySide6.QtWidgets import QGraphicsDropShadowEffect
        self.tab = tab
        self.color = QColor("#3a3a3a")
        self.setMinimumHeight(250)
        lay = QVBoxLayout(self); lay.setContentsMargins(24, 14, 24, 20); lay.setSpacing(6)
        top = QHBoxLayout()
        from .gui_shell import round_button
        self.back = round_button("back", 34)
        self.back.setToolTip("All playlists")
        top.addWidget(self.back); top.addStretch(1)
        lay.addLayout(top)
        row = QHBoxLayout(); row.setSpacing(24)
        self.cover = QLabel(); self.cover.setFixedSize(190, 190)
        sh = QGraphicsDropShadowEffect(self.cover); sh.setBlurRadius(40); sh.setOffset(0, 8)
        sh.setColor(QColor(0, 0, 0, 160)); self.cover.setGraphicsEffect(sh)
        row.addWidget(self.cover, 0, Qt.AlignBottom)
        col = QVBoxLayout(); col.setSpacing(4); col.addStretch(1)
        kind = QLabel("Playlist"); kind.setStyleSheet("font-size:10pt; font-weight:600; background:transparent")
        col.addWidget(kind)
        self.title = QLabel()
        self.title.setStyleSheet("font-family:'Segoe UI'; font-size:40pt; font-weight:bold; background:transparent")
        self.title.setMinimumWidth(80)
        self.title.setAlignment(Qt.AlignLeft | Qt.AlignVCenter | Qt.AlignAbsolute)    # Arabic names too
        col.addWidget(self.title)
        self.meta = QLabel(); self.meta.setStyleSheet("font-size:10pt; background:transparent")
        col.addWidget(self.meta)
        row.addLayout(col, 1)
        lay.addLayout(row)
        self._full_title = ""
        self._pix = None
        self.compact = False

    def set_compact(self, on: bool):
        if on == self.compact:
            return
        self.compact = on
        size = 120 if on else 190
        self.cover.setFixedSize(size, size)
        self.setMinimumHeight(180 if on else 250)
        if self._pix is not None and not self._pix.isNull():
            self.cover.setPixmap(self._pix.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        self._fit_title()

    def set(self, name: str, pixmap, meta: str, color: QColor):
        self._full_title = name
        self._pix = pixmap
        size = self.cover.width()
        self.cover.setPixmap(pixmap.scaled(size, size, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                             if not pixmap.isNull() else pixmap)
        self.meta.setText(meta)
        self.color = color
        self._fit_title()
        self.update()

    def _fit_title(self):
        from PySide6.QtGui import QFontMetrics
        w = max(80, self.width() - self.cover.width() - 24 - 60)
        f = QFont(self.title.font())
        sizes = (26, 22, 18) if self.compact else (40, 32, 26, 20)
        size = sizes[0]
        for size in sizes:
            f.setPointSize(size); f.setBold(True)
            if QFontMetrics(f).horizontalAdvance(self._full_title) <= w:
                break
        self.title.setStyleSheet(f"font-family:'Segoe UI'; font-size:{size}pt; font-weight:bold; background:transparent")
        self.title.setText(QFontMetrics(f).elidedText(self._full_title, Qt.ElideRight, w))

    def resizeEvent(self, e):                                     # noqa: N802
        super().resizeEvent(e)
        self._fit_title()

    def paintEvent(self, e):                                      # noqa: N802
        from PySide6.QtGui import QLinearGradient, QPainter
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        c = QColor(self.color)
        g.setColorAt(0, c.lighter(110))
        g.setColorAt(1, c.darker(160))
        p.fillRect(self.rect(), g)
        p.end()


class _ActionBar(QWidget):
    """The strip under the header: it continues the header colour into the page background."""

    def __init__(self):
        super().__init__()
        self.color = QColor("#3a3a3a")

    def paintEvent(self, e):                                      # noqa: N802
        from PySide6.QtGui import QLinearGradient, QPainter
        p = QPainter(self)
        g = QLinearGradient(0, 0, 0, self.height())
        c = QColor(self.color).darker(220)
        g.setColorAt(0, c)
        g.setColorAt(1, QColor("#121212"))
        p.fillRect(self.rect(), g)
        p.end()


def _dominant_color(pixmap) -> QColor:
    if pixmap is None or pixmap.isNull():
        return QColor("#3a3a3a")
    img = pixmap.toImage().scaled(1, 1, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    c = QColor(img.pixel(0, 0))
    h, s_, v, _ = c.getHsv()
    return QColor.fromHsv(max(h, 0), min(255, max(s_, 60)), min(max(v, 70), 150))


class PlaylistsTab(QWidget):
    def __init__(self, main):
        super().__init__()
        from .gui_tracks import TrackTable
        from .player import _icon
        self.main = main
        self.playlists: list[EditablePlaylist] = []
        self.cur: EditablePlaylist | None = None
        self.imports: list[ImportItem] = []
        self.pending_tracks: dict = {}
        self.removals: list[str] = []
        self.on_back = lambda: None
        lay = QHBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0); lay.setSpacing(0)
        left = QVBoxLayout()
        self.list = QListWidget()
        self.list.currentRowChanged.connect(self._select)
        left.addWidget(self.list, 1)
        for text, fn in [("New playlist…", self._new), ("Rename…", self._rename), ("Delete", self._delete)]:
            b = QPushButton(text); b.clicked.connect(fn); left.addWidget(b)
        self.left_panel = QWidget(); self.left_panel.setLayout(left); self.left_panel.setMaximumWidth(280)
        lay.addWidget(self.left_panel)

        right = QVBoxLayout(); right.setSpacing(0); right.setContentsMargins(0, 0, 0, 0)
        self.header = _PlaylistHeader(self)
        self.header.back.clicked.connect(lambda: self.on_back())
        right.addWidget(self.header)

        self.bar = _ActionBar()
        bl = QHBoxLayout(self.bar); bl.setContentsMargins(24, 16, 24, 12); bl.setSpacing(18)
        self.play_btn = QPushButton(); self.play_btn.setObjectName("bigplay"); self.play_btn.setFixedSize(56, 56)
        self.play_btn.setIcon(_icon("play", "#000000")); self.play_btn.setIconSize(QSize(24, 24))
        self.play_btn.setToolTip("Play"); self.play_btn.clicked.connect(lambda: self._play_from(0))
        bl.addWidget(self.play_btn)
        self.shuffle_btn = QPushButton(); self.shuffle_btn.setObjectName("iconbtn")
        self.shuffle_btn.setFixedSize(40, 40)
        self.shuffle_btn.setIcon(_icon("shuffle", "#b3b3b3")); self.shuffle_btn.setIconSize(QSize(26, 26))
        self.shuffle_btn.setToolTip("Shuffle play"); self.shuffle_btn.clicked.connect(self._shuffle_play)
        bl.addWidget(self.shuffle_btn)
        add = QPushButton("+  Add songs"); add.setObjectName("pill")
        m = QMenu(add)
        m.addAction("Search or paste a YouTube link…", self._youtube)
        m.addAction("From your library…", self._add)
        m.addSeparator()
        m.addAction("Song files from your PC…", self._import_files)
        m.addAction("A folder from your PC…", self._import_folder)
        add.setMenu(m)
        bl.addWidget(add)
        more = QPushButton("•••"); more.setObjectName("iconbtn"); more.setFixedSize(44, 40)
        more.setStyleSheet("font-size:11pt; letter-spacing:1px")
        mm = QMenu(more)
        mm.addAction("Rename…", self._rename)
        mm.addAction("Change cover image…", self._set_cover)
        mm.addAction("Remove cover image", self._remove_cover)
        mm.addSeparator()
        mm.addAction("Delete playlist…", self._delete)
        more.setMenu(mm)
        more.setToolTip("More options")
        bl.addWidget(more)
        bl.addStretch(1)
        self.dirty = QLabel(); self.dirty.setStyleSheet("color:#f0a64a; background:transparent")
        bl.addWidget(self.dirty)
        self.discard_btn = QPushButton("Discard"); self.discard_btn.clicked.connect(self._discard)
        self.save_btn = QPushButton("Save"); self.save_btn.setProperty("primary", True)
        self.save_btn.clicked.connect(self._commit)
        bl.addWidget(self.discard_btn); bl.addWidget(self.save_btn)
        self.find = QLineEdit(); self.find.setObjectName("search"); self.find.setPlaceholderText("🔍  Find in playlist")
        self.find.setMaximumWidth(220); self.find.setMinimumWidth(120)
        bl.addWidget(self.find)
        right.addWidget(self.bar)

        self.songs = TrackTable(main, reorderable=True)
        self.songs.play_requested.connect(self._play_from)
        self.songs.menu_requested.connect(self._song_menu)
        self.songs.reordered.connect(self._reordered)
        self.find.textChanged.connect(lambda t: self.songs.filter(t))
        tw = QWidget(); tl = QVBoxLayout(tw); tl.setContentsMargins(16, 0, 16, 0); tl.addWidget(self.songs)
        right.addWidget(tw, 1)
        rw = QWidget(); rw.setLayout(right)
        lay.addWidget(rw, 1)
        self._show_dirty()

    def refresh(self, lib, groups):
        keep = self.cur.name if self.cur else None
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
        row = next((i for i, p in enumerate(self.playlists) if p.name == keep), None)
        self._fill_list(row)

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
        self._show_dirty()
        if self.playlists:
            self.list.setCurrentRow(keep_row if keep_row is not None and keep_row < len(self.playlists) else 0)
        else:
            self._select(-1)

    def _select(self, row):
        self.cur = self.playlists[row] if 0 <= row < len(self.playlists) else None
        self._show()

    def resizeEvent(self, e):                                     # noqa: N802
        super().resizeEvent(e)
        self.header.set_compact(self.height() < 640)

    def _show_dirty(self):
        n = sum(pl.dirty for pl in self.playlists)
        bits = [f"{n} playlist(s) not saved"] if n else []
        if self.removals:
            bits.append(f"{len(self.removals)} song(s) to remove")
        self.dirty.setText(" · ".join(bits))
        for w in (self.dirty, self.discard_btn, self.save_btn):
            w.setVisible(bool(bits))

    def _show(self):
        from .gui_shell import cover_pixmap, playlist_image
        pl = self.cur
        self.songs.clear()
        if not pl:
            self.header.set("", QPixmap(), "", QColor("#3a3a3a"))
            return
        lib = self.main.lib
        rows, total = [], 0.0
        for p in pl.entries:
            t = lib.track(p)
            new = t is None and norm_path(p) in self.pending_tracks
            if new:
                t = self.pending_tracks[norm_path(p)]
            if t:
                rows.append({"path": p, "title": t.title or os.path.splitext(os.path.basename(p))[0],
                             "artist": t.display_artist or "", "album": t.album or "", "duration": t.duration,
                             "new": new})
                total += t.duration or 0
            else:
                rows.append({"path": p, "title": os.path.basename(p), "artist": "missing file", "missing": True})
        self.songs.fill(rows)
        self.songs.filter(self.find.text())
        bar = getattr(self.main, "player_bar", None)
        self.songs.set_playing(bar.current if bar else None)
        mins = int(round(total / 60))
        dur = f"{mins // 60} hr {mins % 60} min" if mins >= 60 else (f"{mins} min" if mins else f"{int(total)} sec")
        n = len(pl.entries)
        meta = f"{n} song{'s' if n != 1 else ''}" + (f", about {dur}" if n else "")
        pm = cover_pixmap(pl.name, 190, playlist_image(pl), radius=6)
        self.header.set(pl.name, pm, meta, _dominant_color(pm))
        self.bar.color = self.header.color
        self.bar.update()

    def _changed(self, commit: bool = True):
        self._fill_list(self.list.currentRow())
        if commit:
            self._commit()

    def _reordered(self, paths):
        if self.cur:
            self.cur.entries = list(paths)
            self._changed()

    def _shuffle_play(self):
        if not self.cur or not self.cur.entries:
            return
        import random
        bar = self.main.player_bar
        bar.shuffle = True
        bar._sync_buttons()
        paths = [p for p in self.cur.entries if os.path.exists(long_path(p))]
        if paths:
            bar.play_queue(paths, random.randrange(len(paths)), context=f"Playlist: {self.cur.name} (shuffle)")

    def _song_menu(self, pos):
        rows = self.songs.selected_rows()
        if not rows or not self.cur:
            return
        paths = [self.songs.path_at(r) for r in rows]
        m = QMenu(self)
        m.addAction("▶  Play", lambda: self._play_from(rows[0]))
        m.addAction("Play next", lambda: self.main.queue_songs(paths, True))
        m.addAction("Add to queue", lambda: self.main.queue_songs(paths, False))
        sub = m.addMenu("Add to playlist")
        sub.addAction("＋ New playlist…", lambda: self.add_paths_to(None, paths))
        sub.addSeparator()
        for pl in self.playlists:
            if not pl.deleted and pl is not self.cur:
                sub.addAction(pl.name, lambda pl=pl: self.add_paths_to(pl, paths))
        m.addSeparator()
        m.addAction("Remove from this playlist", self._remove_songs)
        m.addAction("Remove from library…", self._remove_from_library)
        m.addSeparator()
        m.addAction("Show in folder", lambda: self._reveal(paths[0]))
        m.exec(pos)

    def _reveal(self, path):
        import subprocess
        subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])

    def add_paths_to(self, pl, paths: list[str]):
        """Add songs to a playlist (None = a new one) and save right away."""
        if pl is None:
            name, ok = QInputDialog.getText(self, "New playlist", "Name:")
            if not ok or not name.strip():
                return
            pl = EditablePlaylist(name=name.strip(), path=None)
            self.playlists.append(pl)
        have = {norm_path(p) for p in pl.entries}
        added = [p for p in paths if norm_path(p) not in have]
        if not added:
            self.main.statusBar().showMessage(f"Already in “{pl.name}”.", 5000)
            return
        pl.entries.extend(added)
        self._changed()

    # -------------------------------------------------------------- saving (right away, with undo)
    def _commit(self):
        """Save every change now. Playlist-only edits save instantly; adding or removing song files runs
        in the background. Every save is one undoable batch (Undo button at the bottom)."""
        lib = self.main.lib
        if not lib or not (any(pl.dirty for pl in self.playlists) or self.imports or self.removals):
            self._show_dirty()
            return

        def info(p):
            t = lib.track(p) or self.pending_tracks.get(norm_path(p))
            if not t:
                return None
            return t.duration, (f"{t.display_artist} - {t.title}" if t.display_artist else t.title)

        def make():
            return plan_playlist_changes(lib.root, self.playlists, self.playlists_dir, info, imports=self.imports,
                                         removals=self.removals)
        plan = make()
        if plan.blockers or plan.warnings:
            QMessageBox.warning(self, "Not saved", "\n\n".join(plan.blockers + plan.warnings))
            if plan.blockers:
                self._show_dirty()
                return
            for pl in self.playlists:          # a name that's taken: go back to the old name
                if pl.renamed:
                    pl.name = pl.original_name
            self._fill_list(self.list.currentRow())
            plan = make()
            if plan.blockers or plan.warnings:
                return
        if not plan.ops:
            self._show_dirty()
            return
        n_pl = sum(1 for o in plan.ops if o.category == "playlist")
        what = "Saved" + (f" {n_pl} playlists" if n_pl > 1 else "")
        if self.imports or self.removals:
            moved = {norm_path(o.src): o.dst for o in plan.ops if o.kind == "move" and o.category != "quarantine"}

            names = jellyfin_playlists_in(plan)

            def done(jid):
                self.main.show_undo(jid, "Done")
                self.main.rescan()
                self.main.jellyfin_autoscan(names)
            self.main.run_bg(ops.apply_plan, plan, moves_files=True, moved=moved, on_done=done)
            return
        try:
            jid = ops.apply_plan(plan)
        except Exception as e:
            QMessageBox.warning(self, "Not saved", str(e))
            return
        self._reload_saved()
        self.main.note_own_change()
        self.main.show_undo(jid, what)
        self.main.jellyfin_autoscan(jellyfin_playlists_in(plan))

    def _reload_saved(self):
        """After an instant save: read the saved playlists back from disk (no full rescan needed)."""
        from .util import safe_name
        keep = self.cur.name if self.cur else None
        out = []
        for pl in self.playlists:
            if pl.deleted:
                continue
            folder = os.path.dirname(pl.path) if pl.path else self.playlists_dir
            ext = os.path.splitext(pl.path)[1] if pl.path else ".m3u8"
            if ext.lower() == ".m3u":
                ext = ".m3u8"
            target = os.path.join(folder, safe_name(pl.name, 100, "Playlist") + ext)
            for cand in (target, pl.path):
                if cand and os.path.exists(long_path(cand)):
                    try:
                        out.append(load_editable(cand))
                        break
                    except OSError:
                        pass
        out.sort(key=lambda p: p.name.casefold())
        self.playlists = out
        row = next((i for i, p in enumerate(out) if p.name == keep), 0)
        self._fill_list(row)
        self.main.playlists_changed()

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
        if QMessageBox.question(self, "Delete playlist", f"Delete the playlist “{self.cur.name}”?\n\nThe songs stay "
                                "in your library. You can undo this.") != QMessageBox.Yes:
            return
        self.cur.deleted = True
        self._changed()
        self.on_back()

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
        for r in sorted(self.songs.selected_rows(), reverse=True):
            if 0 <= r < len(self.cur.entries):
                del self.cur.entries[r]
        self._changed()

    def _play_from(self, row: int):
        if not self.cur or not self.cur.entries:
            return
        paths = [p for p in self.cur.entries if os.path.exists(long_path(p))]
        target = self.cur.entries[row] if 0 <= row < len(self.cur.entries) else None
        idx = next((i for i, p in enumerate(paths) if target and norm_path(p) == norm_path(target)), 0)
        self.main.player_bar.play_queue(paths, idx, context=f"Playlist: {self.cur.name}")

    def _remove_from_library(self):
        if not self.cur or not self.main.lib:
            return
        self.remove_from_library(self.songs.selected_paths())

    def remove_from_library(self, candidates: list[str]) -> bool:
        """Take songs out of every playlist and mark the files for quarantine (applied on save)."""
        lib = self.main.lib
        if not lib:
            return False
        paths, seen = [], set()
        for p in candidates:
            if lib.track(p) and norm_path(p) not in seen:
                seen.add(norm_path(p)); paths.append(p)
        if not paths:
            QMessageBox.information(self, "Remove from library",
                                    "Select one or more songs from your library first. (New songs that aren't "
                                    "saved yet, and missing ones, can only be removed from the playlist.)")
            return False
        others = sorted({pl.name for pl in self.playlists if not pl.deleted
                         and any(norm_path(e) in seen for e in pl.entries)}, key=str.casefold)
        names = []
        for p in paths[:12]:
            t = lib.track(p)
            names.append("• " + iso(f"{t.display_artist} – {t.title}" if t.title else os.path.basename(p)))
        if len(paths) > 12:
            names.append(f"…and {len(paths) - 12} more")
        msg = f"Remove {len(paths)} song(s) from your library?\n\n" + "\n".join(names)
        msg += ("\n\nThey are also taken out of these playlists: " + ", ".join(others) + ".") if others else ""
        msg += ("\nThe files go to the quarantine folder (not deleted; you can restore them or undo)."
                "\n\nYou can undo this afterwards.")
        if QMessageBox.question(self, "Remove from library", msg) != QMessageBox.Yes:
            return False
        for pl in self.playlists:
            pl.entries = [e for e in pl.entries if norm_path(e) not in seen]
        self.removals.extend(paths)
        self._changed()
        return True

    def _set_cover(self):
        if not self.cur:
            return
        path, _ = QFileDialog.getOpenFileName(self, "Choose a cover image", "",
                                              "Images (*.jpg *.jpeg *.png *.webp *.bmp *.gif)")
        if not path:
            return
        from .covers import prepare_cover
        try:
            with open(path, "rb") as f:
                data, ext = prepare_cover(f.read())
        except (OSError, ValueError) as e:
            QMessageBox.warning(self, "Not an image", str(e))
            return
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
        row = FlowLayout()
        self.qinfo = QLabel(); row.addWidget(self.qinfo, 1)
        for text, fn in [("Restore selected…", self._restore), ("Send selected to Recycle Bin…", self._recycle),
                         ("Delete selected permanently…", self._delete), ("Open quarantine folder", self._open)]:
            b = QPushButton(text); b.clicked.connect(fn); row.addWidget(b)
        lay.addLayout(row)
        lay.addWidget(QLabel("<b>Undo log</b> — every batch of changes this app applied, newest first."))
        self.h = QTableWidget(); setup_table(self.h, ["Batch", "When", "What", "Changes", "Status"], 2)
        lay.addWidget(self.h, 1)
        row = FlowLayout(); row.addStretch(1)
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
            self.main.run_bg(ops.undo_journal, self.main.lib.root, j["id"], moves_files=True,
                             on_done=lambda probs: self.main.after_apply(
                                 "Undo finished." + ("\n\nSkipped:\n" + "\n".join(probs[:20]) if probs else ""),
                                 playlists="all"))


# ====================================================================== main window
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle(f"{APP_NAME} {__version__}")
        scr = QApplication.primaryScreen().availableGeometry() if QApplication.primaryScreen() else None
        self.setMinimumSize(760, 520)
        if scr is not None:
            self.resize(min(1300, int(scr.width() * 0.92)), min(840, int(scr.height() * 0.9)))
        else:
            self.resize(1300, 820)
        self.settings = QSettings("MusicLibraryTidy", "MusicLibraryTidy")
        self.lib: Library | None = None
        self.groups: list[DupGroup] = []
        self._threads = []
        self.mini = None
        self.in_mini = False

        self.root_label = QLabel()   # kept for older code paths; the folder shows in the sidebar/settings
        self.overview = OverviewTab(self)
        self.dups = DuplicatesTab(self)
        self.consolidate = ConsolidateTab(self)
        self.playlists = PlaylistsTab(self)
        self.quarantine = QuarantineTab(self)
        from .gui_phone import PhoneTab
        self.phone = PhoneTab(self)
        from . import gui_shell as shell
        self.sidebar = shell.Sidebar(self)
        self.pages = {"home": shell.HomePage(self), "songs": shell.SongsPage(self),
                      "playlists": shell.PlaylistsPage(self), "cleanup": shell.CleanUpPage(self),
                      "settings": shell.SettingsPage(self)}
        self.stack = QStackedWidget()
        for key, _ in shell.Sidebar.PAGES:
            self.stack.addWidget(self.pages[key])
        self.sidebar.nav.currentRowChanged.connect(self._nav)
        self.sidebar.nav.itemClicked.connect(
            lambda _: self.stack.currentWidget() is self.queue_page and self._nav(self.sidebar.nav.currentRow()))
        self.body = QWidget(); hl = QHBoxLayout(self.body); hl.setContentsMargins(0, 0, 0, 0); hl.setSpacing(0)
        hl.addWidget(self.sidebar); hl.addWidget(self.stack, 1)
        from .player import NowPlayingBar
        self.player_bar = NowPlayingBar(self)
        self.player_bar.track_changed.connect(self._now_playing)
        self.queue_page = shell.QueuePage(self)
        self.stack.addWidget(self.queue_page)
        self._before_queue = 0
        central = QWidget(); cv = QVBoxLayout(central); cv.setContentsMargins(0, 0, 0, 0); cv.setSpacing(0)
        cv.addWidget(self.body, 1); cv.addWidget(self.player_bar)
        self.setCentralWidget(central)
        from PySide6.QtGui import QKeySequence, QShortcut
        QShortcut(QKeySequence(Qt.Key_Space), self).activated.connect(self.player_bar.toggle)
        self._media_keys(QShortcut, QKeySequence)
        QShortcut(QKeySequence("Ctrl+M"), self).activated.connect(self.enter_mini)
        self.sidebar.nav.setCurrentRow(0)
        self.progress = QProgressBar(); self.progress.setMaximumWidth(300); self.progress.hide()
        self.statusBar().addPermanentWidget(self.progress)
        self.undo_lbl = QLabel(); self.undo_lbl.hide()
        self.undo_btn = QPushButton("Undo"); self.undo_btn.setObjectName("undo"); self.undo_btn.hide()
        self.undo_btn.clicked.connect(self._undo_last)
        self.statusBar().addPermanentWidget(self.undo_lbl)
        self.statusBar().addPermanentWidget(self.undo_btn)
        self._undo_jid = None
        self.update_btn = QPushButton(); self.update_btn.hide()
        self.update_btn.setProperty("primary", True)
        self.statusBar().addPermanentWidget(self.update_btn)
        self._release = None
        self.update_btn.clicked.connect(lambda: self.install_update(self._release))
        self._upd = _UpdateRelay(self)
        self._upd.result.connect(self._update_result)
        from PySide6.QtCore import QTimer
        self._watch = QTimer(self); self._watch.timeout.connect(self._check_outside_changes)
        self._watch.start(30000)
        QTimer.singleShot(1500, lambda: self.phone.start_with_app() and
                          self.statusBar().showMessage("Started the Discord bot.", 6000))
        from . import updater
        updater.cleanup_old()
        if updater.is_frozen():
            self.check_updates(quiet=True)

    # saves: undo toast, refresh what shows playlists -------------------------
    def show_undo(self, jid: str, text: str):
        from PySide6.QtCore import QTimer
        if not jid:
            return
        self._undo_jid = jid
        self.undo_lbl.setText(f"✔ {text}")
        self.undo_lbl.show(); self.undo_btn.show()
        t = getattr(self, "_undo_timer", None)
        if t is None:
            t = self._undo_timer = QTimer(self); t.setSingleShot(True)
            t.timeout.connect(lambda: (self.undo_lbl.hide(), self.undo_btn.hide()))
        t.start(12000)

    def _undo_last(self):
        if not self._undo_jid or not self.lib:
            return
        jid, self._undo_jid = self._undo_jid, None
        self.undo_lbl.hide(); self.undo_btn.hide()
        self.run_bg(ops.undo_journal, self.lib.root, jid, moves_files=True,
                    on_done=lambda probs: (probs and QMessageBox.warning(self, "Undo", "\n".join(probs[:20])),
                                           self.rescan(), self.jellyfin_autoscan("all")))

    def playlists_changed(self):
        pls = self.playlists.playlists
        self.sidebar.fill_library(pls)
        page = self.stack.currentWidget()
        if page is self.pages["home"]:
            page.refresh()
        elif page is self.pages["playlists"] and page.stack.currentIndex() == 0:
            page.refresh()

    def _now_playing(self, path):
        for t in (self.playlists.songs, self.pages["songs"].table, self.pages["home"].recent):
            t.set_playing(path)

    # queue and media keys -----------------------------------------------------
    def toggle_queue(self):
        """Show what plays next, or go back to the page you were on."""
        if self.stack.currentWidget() is self.queue_page:
            self.stack.setCurrentIndex(self._before_queue)
        else:
            self._before_queue = self.stack.currentIndex()
            self.stack.setCurrentWidget(self.queue_page)

    def _media_keys(self, shortcut, keyseq):
        bar = self.player_bar
        try:
            from . import mediakeys as mk
            self.keys = mk.MediaKeys(int(self.winId()), self)
        except Exception:           # no Windows media controls: at least while Tarab is in front
            self.keys = None
            for key, fn in ((Qt.Key_MediaTogglePlayPause, bar.toggle), (Qt.Key_MediaPlay, bar.toggle),
                            (Qt.Key_MediaNext, bar.next), (Qt.Key_MediaPrevious, bar.prev)):
                shortcut(keyseq(key), self).activated.connect(fn)
            return

        def pressed(button):
            if not self.body.isEnabled():
                return              # files are being moved
            if button in (mk.PLAY, mk.PAUSE):
                if (button == mk.PLAY) != bar.is_playing:
                    bar.toggle()
            elif button == mk.NEXT:
                bar.next()
            elif button == mk.PREVIOUS:
                bar.prev()

        def show():
            now = (bar.title.text() if bar.current else "", bar.artist.text(),
                   mk.PLAYING if bar.is_playing else mk.PAUSED)
            if now != getattr(self, "_keys_shown", None):
                self._keys_shown = now
                try:
                    self.keys.show(*now)
                except OSError:
                    pass
        self.keys.pressed.connect(pressed)
        bar.changed.connect(show)

    # mini player --------------------------------------------------------------
    def enter_mini(self):
        """Put the big window away and show the small player. The lists stay built, so coming back is instant."""
        from PySide6.QtCore import QTimer
        from .miniplayer import MiniPlayer
        if self.in_mini or QApplication.activeModalWidget():
            return
        self.in_mini = True
        if self.mini is None:
            self.mini = MiniPlayer(self)
        self.mini.open()            # before hiding this one: Qt quits when no window is left
        self.hide()
        QTimer.singleShot(1000, self._slim)

    def leave_mini(self):
        if not self.in_mini:
            return
        self.in_mini = False
        self.show(); self.raise_(); self.activateWindow()
        self.mini.hide()
        from PySide6.QtCore import QTimer
        QTimer.singleShot(1000, self._check_outside_changes)

    def close_from_mini(self):
        self.close()
        self.mini.hide()
        QApplication.quit()

    def _slim(self):
        if self.in_mini or self.isMinimized():
            art.free_memory()

    def changeEvent(self, e):                                       # noqa: N802
        super().changeEvent(e)
        if e.type() == QEvent.WindowStateChange and self.isMinimized():
            from PySide6.QtCore import QTimer
            QTimer.singleShot(1000, self._slim)

    # navigation ---------------------------------------------------------------
    def _nav(self, row: int):
        from .gui_shell import Sidebar
        key = Sidebar.PAGES[row][0]
        self.stack.setCurrentIndex(row)
        page = self.pages[key]
        if key == "playlists":
            page.show_grid()
        elif hasattr(page, "refresh"):
            page.refresh()

    def go(self, key: str):
        from .gui_shell import Sidebar
        row = [k for k, _ in Sidebar.PAGES].index(key)
        if self.sidebar.nav.currentRow() == row:
            self._nav(row)
        else:
            self.sidebar.nav.setCurrentRow(row)

    def open_playlist(self, name: str):
        self.go("playlists")
        self.pages["playlists"].open(name)

    def queue_songs(self, paths: list[str], first: bool):
        paths = [p for p in paths if os.path.exists(long_path(p))]
        (self.player_bar.add_next if first else self.player_bar.add_last)(paths)
        n = len(paths)
        self.statusBar().showMessage(f"{n} song{'s' if n != 1 else ''} " +
                                     ("will play next." if first else "added to the queue."), 4000)

    def _need_folder(self) -> bool:
        if self.lib:
            return True
        QMessageBox.information(self, APP_NAME, "Choose your music folder first (Settings → Choose music folder).")
        self.go("settings")
        return False

    def new_playlist(self):
        if not self._need_folder():
            return
        pt = self.playlists
        n = len(pt.playlists)
        pt._new()
        if len(pt.playlists) > n:
            self.open_playlist(pt.playlists[-1].name)

    def download(self):
        if self._need_folder():
            self.playlists._youtube()

    def import_songs(self):
        if not self._need_folder():
            return
        pt = self.playlists
        names = [p.name for p in pt.playlists if not p.deleted]
        new = "＋ New playlist…"
        name, ok = QInputDialog.getItem(self, "Add songs from your PC", "Add the songs to this playlist:",
                                        [new] + names, 1 if names else 0, False)
        if not ok:
            return
        if name == new:
            n = len(pt.playlists)
            pt._new()
            if len(pt.playlists) == n:
                return
            name = pt.playlists[-1].name
        self.open_playlist(name)
        box = QMessageBox(self)
        box.setWindowTitle("Add songs from your PC")
        box.setText("Pick song files, or a whole folder of songs?")
        files = box.addButton("Choose files…", QMessageBox.AcceptRole)
        folder = box.addButton("Choose a folder…", QMessageBox.AcceptRole)
        box.addButton(QMessageBox.Cancel)
        box.exec()
        if box.clickedButton() is files:
            pt._import_files()
        elif box.clickedButton() is folder:
            pt._import_folder()

    # background runner ------------------------------------------------------
    def run_bg(self, fn, *args, on_done=None, moves_files: bool = False, moved: dict | None = None,
               quiet: bool = False):
        """Run fn in the background. moves_files: let the player release the song it has open first.
        quiet: don't lock the window or show progress (automatic refresh)."""
        if moves_files:
            self.player_bar.release()
            art.LOADER.hold()
        if not quiet:
            self.body.setEnabled(False)
            self.progress.show(); self.progress.setRange(0, 0)
        th = QThread(self)
        w = _Worker(fn, *args)
        w.moveToThread(th)
        th.started.connect(w.run)

        def prog(i, n, msg):
            if quiet:
                return
            self.progress.setRange(0, max(n, 1)); self.progress.setValue(i)
            self.statusBar().showMessage(msg)

        def finish():
            th.quit(); th.wait()
            self._threads.remove((th, w, relay))
            relay.deleteLater()
            if not quiet:
                self.body.setEnabled(True); self.progress.hide()
            if moves_files:
                art.LOADER.resume()
                self.player_bar.resume_after_release(moved)

        def ok(res):
            finish()
            if not quiet:
                self.statusBar().showMessage("Ready", 4000)
            if on_done:
                on_done(res)

        def bad(msg):
            finish()
            if quiet:
                return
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

    # changes made elsewhere (the Discord bot, Tarab on another PC) ----------------
    def _journal_sig(self):
        """A fingerprint of the undo log: every applied change (from any Tarab or the bot) adds to it."""
        if not self.lib:
            return None
        d = ops.journal_dir(self.lib.root)
        try:
            names = sorted(e.name for e in os.scandir(d) if e.name.endswith(".meta.json"))
        except OSError:
            return None
        if not names:
            return (0, "", 0)
        try:
            mt = os.stat(os.path.join(d, names[-1])).st_mtime_ns
        except OSError:
            mt = 0
        return (len(names), names[-1], mt)

    def note_own_change(self):
        """This window just changed the library itself: don't treat it as an outside change."""
        self._seen_sig = self._journal_sig()

    def _check_outside_changes(self):
        if self.in_mini:
            return          # checked when the full window comes back
        if not self.lib or not self.body.isEnabled() or getattr(self, "_quiet_scan", False):
            return
        sig = self._journal_sig()
        if sig is None or sig == getattr(self, "_seen_sig", None):
            return
        pt = self.playlists
        if any(pl.dirty for pl in pt.playlists) or pt.imports or pt.removals:
            return          # you're in the middle of an edit: refresh later
        self._seen_sig = sig
        self._quiet_scan = True

        def done(lib):
            self._quiet_scan = False
            self._scanned(lib)
            self.statusBar().showMessage("Updated: your music changed elsewhere (e.g. from Discord).", 6000)

        def work(progress=None):
            return scan(self.lib.root)
        self.run_bg(work, on_done=done, quiet=True)
        from PySide6.QtCore import QTimer
        QTimer.singleShot(120000, lambda: setattr(self, "_quiet_scan", False))   # never stay stuck

    def _scanned(self, lib: Library):
        self.lib = lib
        self._seen_sig = self._journal_sig()
        self.player_bar.restore_session()
        self.groups = find_duplicates(lib.tracks)
        load_decisions(lib.root, self.groups)
        self.overview.refresh(lib, self.groups)
        self.dups.set_groups(self.groups)
        self.consolidate.refresh(lib, self.groups)
        self.playlists.refresh(lib, self.groups)
        self.quarantine.refresh(lib, self.groups)
        self.sidebar.fill_library(self.playlists.playlists)
        self.sidebar.folder.setText("Music folder: " + (os.path.basename(lib.root.rstrip("\\")) or lib.root))
        self.sidebar.folder.setToolTip(lib.root)
        page = self.stack.currentWidget()
        if hasattr(page, "refresh"):
            page.refresh()   # (the playlists page stays on the playlist you were editing)
        self.statusBar().showMessage(f"Scanned {len(lib.tracks)} files, {len(self.groups)} duplicate groups", 8000)

    # plans --------------------------------------------------------------------
    def preview_and_apply(self, plan: ops.Plan):
        d = PlanDialog(plan, self)
        if d.exec() != QDialog.Accepted:
            return
        moved = {norm_path(o.src): o.dst for o in plan.ops if o.kind == "move" and o.category != "quarantine"}
        names = jellyfin_playlists_in(plan)
        self.run_bg(ops.apply_plan, plan, moves_files=True, moved=moved, on_done=lambda jid: self.after_apply(
            f"Done. {len(plan.ops)} change(s) applied.\nUndo log entry: {jid}", playlists=names))

    def after_apply(self, message, playlists=None):
        QMessageBox.information(self, APP_NAME, message)
        self.rescan()
        self.jellyfin_autoscan(playlists)

    def jellyfin_autoscan(self, playlists=None):
        """Ask Jellyfin to scan the music library (if set up in Settings → Jellyfin), in the background."""
        from . import jellyfin
        if not jellyfin.configured() or not self.lib:
            return
        root = self.lib.root
        note = jellyfin.autoscan_music(root, playlists)
        if note:
            self.statusBar().showMessage(note, 6000)

    def closeEvent(self, e):                                        # noqa: N802
        self.player_bar.save_session()
        self.settings.sync()
        if self.keys:
            self.keys.close()
        from . import jellyfin
        jellyfin.SCHEDULER.flush()      # a scan still waiting for its quiet minute: ask for it now
        super().closeEvent(e)


def _dark_palette(app: QApplication):
    from PySide6.QtGui import QPalette
    app.setStyle("Fusion")
    pal = QPalette()
    for role, col in ((QPalette.Window, "#121212"), (QPalette.WindowText, "#ffffff"), (QPalette.Base, "#181818"),
                      (QPalette.AlternateBase, "#1c1c1c"), (QPalette.Text, "#ffffff"), (QPalette.Button, "#2a2a2a"),
                      (QPalette.ButtonText, "#ffffff"), (QPalette.Highlight, "#1DB954"),
                      (QPalette.HighlightedText, "#000000"), (QPalette.ToolTipBase, "#282828"),
                      (QPalette.ToolTipText, "#ffffff"), (QPalette.PlaceholderText, "#8a8a8a"),
                      (QPalette.Link, "#1DB954")):
        pal.setColor(role, QColor(col))
    pal.setColor(QPalette.Disabled, QPalette.Text, QColor("#666"))
    pal.setColor(QPalette.Disabled, QPalette.ButtonText, QColor("#666"))
    app.setPalette(pal)
    from .gui_shell import THEME
    app.setStyleSheet(THEME)


def main(argv=None):
    app = QApplication(argv or sys.argv)
    app.setApplicationName(APP_NAME)
    _dark_palette(app)
    if os.path.isfile(ICON_PATH):
        app.setWindowIcon(QIcon(ICON_PATH))
    w = MainWindow()
    w.show()
    args = (argv or sys.argv)[1:]
    if args and os.path.isdir(args[0]):
        w.open_root(args[0])
    else:   # reopen the music folder from last time, so the dashboard shows your music at once
        last = w.settings.value("last_root", "")
        if last and os.path.isdir(last):
            w.open_root(last)
    return app.exec()
