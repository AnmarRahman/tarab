"""The app's look: a dark theme, a sidebar, and the Home / Songs / Playlists / Clean up / Settings pages.

The working parts (playlist editor, duplicates, consolidate, quarantine, Discord bot) are the widgets
from gui.py and gui_phone.py, placed inside these pages.
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import os
import subprocess

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QBrush, QColor, QFont, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QFrame, QGridLayout, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QListView, QListWidget, QListWidgetItem, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QStackedWidget, QTableWidget, QTableWidgetItem, QTabWidget, QVBoxLayout, QWidget,
)

from .flowlayout import FlowLayout
from .util import fmt_duration, human_size, long_path, norm_path

ACCENT = "#1DB954"
BG = "#121212"
SURFACE = "#181818"
CARD = "#202020"
CARD_HOVER = "#2a2a2a"
TEXT = "#ffffff"
SUBTLE = "#a7a7a7"

THEME = f"""
* {{ font-family: 'Segoe UI', 'Segoe UI Variable', Arial; font-size: 10pt; color: {TEXT}; }}
QMainWindow, QDialog, QWidget#page, QScrollArea, QScrollArea > QWidget > QWidget#page {{ background: {BG}; }}
QStackedWidget {{ background: {BG}; }}
QDialog, QMessageBox {{ background: {SURFACE}; }}
QWidget#sidebar {{ background: #000000; }}
QLabel#logo {{ font-size: 18pt; font-weight: 700; }}
QLabel {{ font-family: 'Segoe UI'; }}
QLabel#h1 {{ font-size: 22pt; font-weight: 700; }}
QLabel#h2 {{ font-size: 14pt; font-weight: 700; }}
QLabel#subtle, QLabel[subtle="true"] {{ color: {SUBTLE}; }}
QListWidget#nav {{ background: transparent; border: none; font-size: 11pt; outline: 0; }}
QListWidget#nav::item {{ padding: 9px 12px; border-radius: 6px; color: {SUBTLE}; }}
QListWidget#nav::item:hover {{ color: {TEXT}; background: #1a1a1a; }}
QListWidget#nav::item:selected {{ color: {TEXT}; background: #282828; }}
QFrame#card, QGroupBox {{ background: {SURFACE}; border: 1px solid #262626; border-radius: 10px; }}
QGroupBox {{ margin-top: 18px; padding: 14px 10px 10px 10px; font-weight: 600; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 12px; padding: 0 4px; color: {TEXT}; }}
QFrame#stat {{ background: {CARD}; border-radius: 10px; }}
QLabel#statnum {{ font-size: 20pt; font-weight: 700; }}
QPushButton {{ background: #2a2a2a; border: 1px solid #3a3a3a; border-radius: 6px; padding: 6px 16px; }}
QPushButton:hover {{ background: #333333; border-color: #555; }}
QPushButton:pressed {{ background: #222; }}
QPushButton:disabled {{ color: #666; background: #1c1c1c; border-color: #262626; }}
QPushButton[primary="true"] {{ background: {ACCENT}; color: #000; border: none; font-weight: 700; }}
QPushButton[primary="true"]:hover {{ background: #1ed760; }}
QPushButton[danger="true"] {{ border-color: #6b2b2b; color: #ff8a80; }}
QPushButton#side {{ background: transparent; border: none; text-align: left; padding: 8px 12px;
                    color: {SUBTLE}; font-weight: 600; border-radius: 6px; }}
QPushButton#side:hover {{ color: {TEXT}; background: #1a1a1a; }}
QPushButton::menu-indicator {{ subcontrol-position: right center; right: 8px; }}
QLineEdit, QComboBox, QPlainTextEdit, QTextEdit {{ background: #242424; border: 1px solid #333;
    border-radius: 6px; padding: 5px 8px; selection-background-color: {ACCENT}; selection-color: #000; }}
QLineEdit:focus, QComboBox:focus {{ border-color: {ACCENT}; }}
QLineEdit#search {{ border-radius: 16px; padding: 7px 14px; background: #242424; }}
QComboBox QAbstractItemView {{ background: #242424; border: 1px solid #333; selection-background-color: #333; }}
QTableWidget, QListWidget, QTreeWidget {{ background: {SURFACE}; border: 1px solid #242424; border-radius: 8px;
    gridline-color: #242424; alternate-background-color: #1c1c1c; outline: 0; }}
QTableWidget::item, QListWidget::item {{ padding: 4px; }}
QTableWidget::item:selected, QListWidget::item:selected {{ background: #2f3b33; color: {TEXT}; }}
QListWidget#grid {{ background: transparent; border: none; }}
QListWidget#grid::item {{ background: {CARD}; border-radius: 10px; padding: 10px; margin: 6px; color: {TEXT}; }}
QListWidget#grid::item:hover {{ background: {CARD_HOVER}; }}
QListWidget#grid::item:selected {{ background: #2f3b33; }}
QHeaderView::section {{ background: {SURFACE}; color: {SUBTLE}; border: none; border-bottom: 1px solid #2a2a2a;
    padding: 6px; font-weight: 600; }}
QTableCornerButton::section {{ background: {SURFACE}; border: none; }}
QTabWidget::pane {{ border: none; }}
QTabBar::tab {{ background: transparent; color: {SUBTLE}; padding: 8px 16px; border: none; font-weight: 600; }}
QTabBar::tab:selected {{ color: {TEXT}; border-bottom: 2px solid {ACCENT}; }}
QTabBar::tab:hover {{ color: {TEXT}; }}
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background: #3a3a3a; border-radius: 5px; min-height: 30px; }}
QScrollBar::handle:vertical:hover {{ background: #555; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; }}
QScrollBar::handle:horizontal {{ background: #3a3a3a; border-radius: 5px; min-width: 30px; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0; height: 0; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
QProgressBar {{ background: #2a2a2a; border: none; border-radius: 4px; height: 8px; text-align: center;
    color: transparent; }}
QProgressBar::chunk {{ background: {ACCENT}; border-radius: 4px; }}
QCheckBox, QRadioButton {{ spacing: 8px; }}
QCheckBox::indicator, QRadioButton::indicator {{ width: 16px; height: 16px; }}
QCheckBox::indicator {{ border: 1px solid #666; border-radius: 4px; background: #242424; }}
QCheckBox::indicator:checked {{ background: {ACCENT}; border-color: {ACCENT}; }}
QRadioButton::indicator {{ border: 1px solid #666; border-radius: 8px; background: #242424; }}
QRadioButton::indicator:checked {{ background: {ACCENT}; border: 3px solid #242424; }}
QMenu {{ background: #282828; border: 1px solid #3a3a3a; padding: 4px; }}
QMenu::item {{ padding: 6px 18px; border-radius: 4px; }}
QMenu::item:selected {{ background: #3a3a3a; }}
QToolTip {{ background: #282828; color: {TEXT}; border: 1px solid #3a3a3a; padding: 4px; }}
QStatusBar {{ background: #000; color: {SUBTLE}; }}
QWidget#player {{ background: #000000; border-top: 1px solid #1f1f1f; }}
QPushButton#pbtn {{ background: transparent; border: none; font-size: 15pt; color: {SUBTLE}; padding: 0; }}
QPushButton#pbtn:hover {{ color: {TEXT}; }}
QPushButton#playbtn {{ background: #ffffff; color: #000000; border: none; border-radius: 20px; font-size: 14pt;
    padding: 0; }}
QPushButton#playbtn:hover {{ background: #f0f0f0; }}
QSlider::groove:horizontal {{ height: 4px; background: #4d4d4d; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background: #ffffff; border-radius: 2px; }}
QSlider::sub-page:horizontal:hover {{ background: {ACCENT}; }}
QSlider::handle:horizontal {{ background: #ffffff; width: 12px; height: 12px; margin: -4px 0; border-radius: 6px; }}
QSplitter::handle {{ background: #1f1f1f; }}
"""

_PALETTES = [("#1DB954", "#0b3d20"), ("#E8115B", "#4a0820"), ("#1E3264", "#0a1430"), ("#8D67AB", "#2d1d3a"),
             ("#E1118C", "#3d0628"), ("#148A08", "#06300a"), ("#BC5900", "#3a1b00"), ("#0D73EC", "#042550"),
             ("#509BF5", "#123a66"), ("#AF2896", "#3a0d32"), ("#27856A", "#0c2e25"), ("#E91429", "#4a060d")]


def primary(btn: QPushButton) -> QPushButton:
    btn.setProperty("primary", True)
    return btn


def danger(btn: QPushButton) -> QPushButton:
    btn.setProperty("danger", True)
    return btn


def label(text: str, obj: str | None = None, wrap: bool = False) -> QLabel:
    lab = QLabel(text)
    if obj:
        lab.setObjectName(obj)
    lab.setWordWrap(wrap)
    return lab


def cover_pixmap(name: str, size: int, image: QImage | None = None, radius: int = 8) -> QPixmap:
    """A playlist tile: the cover image, or a coloured gradient with the playlist's first letter."""
    pm = QPixmap(size, size)
    pm.fill(Qt.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.Antialiasing)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    clip = QPainterPath(); clip.addRoundedRect(0, 0, size, size, radius, radius)
    p.setClipPath(clip)
    if image is not None and not image.isNull():
        img = image.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        p.drawImage((size - img.width()) // 2, (size - img.height()) // 2, img)
    else:
        i = int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16) % len(_PALETTES)
        a, b = _PALETTES[i]
        g = QLinearGradient(0, 0, size, size)
        g.setColorAt(0, QColor(a)); g.setColorAt(1, QColor(b))
        p.fillRect(0, 0, size, size, QBrush(g))
        p.setPen(QColor(255, 255, 255, 235))
        f = QFont("Segoe UI", max(8, size // 3)); f.setBold(True)
        p.setFont(f)
        letter = (name.strip()[:1] or "♪").upper()
        p.drawText(pm.rect(), Qt.AlignCenter, letter)
    p.end()
    return pm


_ART: dict[str, QImage | None] = {}   # song path -> its embedded album art (small), read once


def song_art(path: str, size: int = 300) -> QImage | None:
    """The album art embedded in a song file (cached)."""
    k = norm_path(path)
    if k not in _ART:
        img = None
        try:
            from .tags import read_cover
            data = read_cover(path)
            if data:
                q = QImage.fromData(data)
                if not q.isNull():
                    img = q.scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        except Exception:
            img = None
        _ART[k] = img
    return _ART[k]


def mosaic(paths: list[str], size: int = 300, scan_limit: int = 60) -> QImage | None:
    """Spotify-style playlist cover from its songs' album art: 4 different covers in a 2x2 grid,
    or the first cover when there are fewer."""
    arts, seen = [], set()
    for p in paths[:scan_limit]:
        img = song_art(p)
        if img is None:
            continue
        key = bytes(img.scaled(8, 8).constBits())
        if key in seen:
            continue
        seen.add(key)
        arts.append(img)
        if len(arts) == 4:
            break
    if not arts:
        return None
    out = QImage(size, size, QImage.Format_ARGB32)
    out.fill(QColor("#282828"))
    p = QPainter(out)
    p.setRenderHint(QPainter.SmoothPixmapTransform)
    if len(arts) < 4:
        a = arts[0].scaled(size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        p.drawImage(0, 0, a)
    else:
        h = size // 2
        for i, a in enumerate(arts):
            a = a.scaled(h, h, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawImage((i % 2) * h, (i // 2) * h, a)
    p.end()
    return out


def playlist_image(pl) -> QImage | None:
    """The playlist's own cover picture if it has one, else a mosaic of its songs' album art."""
    if getattr(pl, "new_cover", None):
        return QImage.fromData(pl.new_cover[0])
    if not getattr(pl, "remove_cover", False):
        c = pl.cover_path()
        if c:
            img = QImage(long_path(c))
            if not img.isNull():
                return img
    return mosaic(list(pl.entries))


def card(title: str | None = None) -> tuple[QFrame, QVBoxLayout]:
    f = QFrame(); f.setObjectName("card")
    v = QVBoxLayout(f); v.setContentsMargins(18, 14, 18, 16); v.setSpacing(8)
    if title:
        v.addWidget(label(title, "h2"))
    return f, v


def styled_page(w: QWidget) -> QWidget:
    """Plain QWidgets only paint a style-sheet background with WA_StyledBackground."""
    w.setObjectName("page")
    w.setAttribute(Qt.WA_StyledBackground, True)
    return w


def page_scroll(inner: QWidget) -> QScrollArea:
    styled_page(inner)
    sa = QScrollArea(); sa.setWidgetResizable(True); sa.setFrameShape(QFrame.NoFrame)
    sa.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    sa.setWidget(inner)
    return sa


def reveal(path: str):
    subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])


def play(path: str):
    try:
        os.startfile(path)  # noqa: S606 - opens in the user's default player
    except OSError as e:
        QMessageBox.warning(None, "Play", str(e))


# ====================================================================== sidebar
class Sidebar(QWidget):
    PAGES = [("home", "Home"), ("songs", "Songs"), ("playlists", "Playlists"),
             ("cleanup", "Clean up"), ("settings", "Settings")]

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("sidebar")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedWidth(204)
        v = QVBoxLayout(self); v.setContentsMargins(14, 18, 14, 14); v.setSpacing(6)
        head = QHBoxLayout()
        from .gui import ICON_PATH
        if os.path.isfile(ICON_PATH):
            ic = QLabel(); ic.setPixmap(QPixmap(ICON_PATH).scaled(34, 34, Qt.KeepAspectRatio, Qt.SmoothTransformation))
            head.addWidget(ic)
        head.addWidget(label("Tarab", "logo")); head.addStretch(1)
        v.addLayout(head)
        v.addSpacing(14)
        self.nav = QListWidget(); self.nav.setObjectName("nav")
        f = QFont("Segoe UI", 11); f.setBold(True); self.nav.setFont(f)
        self.nav.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        for key, text in self.PAGES:
            it = QListWidgetItem(text); it.setData(Qt.UserRole, key)
            self.nav.addItem(it)
        self.nav.setFixedHeight(len(self.PAGES) * 42 + 6)
        v.addWidget(self.nav)
        v.addSpacing(10)
        line = QFrame(); line.setFixedHeight(1); line.setStyleSheet("background:#242424"); v.addWidget(line)
        v.addSpacing(6)
        b = QPushButton("＋   Create playlist"); b.setObjectName("side"); b.clicked.connect(main.new_playlist)
        v.addWidget(b)
        b = QPushButton("↓   YouTube download"); b.setObjectName("side")
        b.setToolTip("Download a song, album or playlist from YouTube / YouTube Music"); b.clicked.connect(main.download)
        v.addWidget(b)
        v.addStretch(1)
        self.folder = label("No music folder yet", "subtle", wrap=True)
        self.folder.setStyleSheet(f"color:{SUBTLE}; font-size:9pt")
        v.addWidget(self.folder)


# ====================================================================== playlist grid
class PlaylistGrid(QListWidget):
    def __init__(self, on_open, tile: int = 168):
        super().__init__()
        self.setObjectName("grid")
        self.on_open = on_open
        self.setViewMode(QListView.IconMode)
        self.setMovement(QListView.Static)
        self.setResizeMode(QListView.Adjust)
        self.setWrapping(True)
        self.setWordWrap(True)
        self.setUniformItemSizes(True)
        self.setSpacing(4)
        self.tile = tile
        self.setIconSize(QSize(tile, tile))
        self.setGridSize(QSize(tile + 32, tile + 74))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.itemClicked.connect(lambda it: self.on_open(it.data(Qt.UserRole)))

    def fill(self, playlists, limit: int | None = None):
        self.clear()
        shown = [p for p in playlists if not p.deleted][:limit] if limit else [p for p in playlists if not p.deleted]
        for pl in shown:
            n = len(pl.entries)
            it = QListWidgetItem(QIcon(cover_pixmap(pl.name, self.tile, playlist_image(pl))),
                                 f"{pl.name}\n{n} song{'s' if n != 1 else ''}")
            it.setData(Qt.UserRole, pl.name)
            it.setToolTip(pl.name)
            it.setTextAlignment(Qt.AlignLeft | Qt.AlignTop)
            self.addItem(it)


# ====================================================================== home
class HomePage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        inner = QWidget()
        v = QVBoxLayout(inner); v.setContentsMargins(32, 28, 32, 28); v.setSpacing(16)
        self.hello = label("", "h1"); v.addWidget(self.hello)
        self.sub = label("", "subtle"); v.addWidget(self.sub)
        actions = FlowLayout()
        b = primary(QPushButton("↓  Download from YouTube")); b.clicked.connect(main.download); actions.addWidget(b)
        b = QPushButton("＋  New playlist"); b.clicked.connect(main.new_playlist); actions.addWidget(b)
        b = QPushButton("📂  Add songs from your PC"); b.clicked.connect(main.import_songs); actions.addWidget(b)
        actions.addStretch(1)
        v.addLayout(actions)
        self.stats = QHBoxLayout(); self.stats.setSpacing(12)
        self.stat_labels = {}
        for key, title in (("songs", "Songs"), ("playlists", "Playlists"), ("artists", "Artists"),
                           ("size", "Library size")):
            f = QFrame(); f.setObjectName("stat")
            fv = QVBoxLayout(f); fv.setContentsMargins(16, 12, 16, 12)
            num = label("–", "statnum"); fv.addWidget(num)
            fv.addWidget(label(title, "subtle"))
            self.stat_labels[key] = num
            self.stats.addWidget(f, 1)
        v.addLayout(self.stats)
        self.notice = label("", wrap=True); self.notice.setTextFormat(Qt.RichText)
        self.notice.setOpenExternalLinks(False)
        self.notice.linkActivated.connect(lambda _: main.go("cleanup"))
        v.addWidget(self.notice)
        row = QHBoxLayout()
        row.addWidget(label("Your playlists", "h2")); row.addStretch(1)
        b = QPushButton("Show all"); b.clicked.connect(lambda: main.go("playlists")); row.addWidget(b)
        v.addLayout(row)
        self.grid = PlaylistGrid(main.open_playlist, tile=140)
        self.grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.grid.setFixedHeight(2 * (140 + 74) + 16)
        v.addWidget(self.grid)
        v.addWidget(label("Recently added", "h2"))
        self.recent = QTableWidget(); _song_table(self.recent)
        self.recent.setFixedHeight(10 * 34 + 40)
        self.recent.itemDoubleClicked.connect(self._play_recent)
        v.addWidget(self.recent)
        v.addStretch(1)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_scroll(inner))

    def _play_recent(self, it):
        paths = [self.recent.item(r, 0).data(Qt.UserRole) for r in range(self.recent.rowCount())]
        self.main.player_bar.play_queue(paths, it.row(), context="Recently added")

    def refresh(self):
        lib = self.main.lib
        h = _dt.datetime.now().hour
        self.hello.setText("Good morning" if 5 <= h < 12 else "Good afternoon" if h < 18 else "Good evening")
        if not lib:
            self.sub.setText("Open your music folder in Settings to get started.")
            for k in self.stat_labels.values():
                k.setText("–")
            self.grid.clear(); self.recent.setRowCount(0); self.notice.setText("")
            return
        self.sub.setText(lib.root)
        tracks = list(lib.tracks.values())
        pls = [p for p in self.main.playlists.playlists if not p.deleted]
        artists = {(t.albumartist or t.artist or "").casefold() for t in tracks} - {""}
        self.stat_labels["songs"].setText(f"{len(tracks):,}")
        self.stat_labels["playlists"].setText(f"{len(pls):,}")
        self.stat_labels["artists"].setText(f"{len(artists):,}")
        self.stat_labels["size"].setText(human_size(sum(t.size for t in tracks)))
        dups = sum(len(g.paths) - 1 for g in self.main.groups if not g.ignored)
        folders = len(lib.folder_playlists)
        bits = []
        if dups:
            bits.append(f"{dups} possible duplicate copies")
        if folders:
            bits.append(f"{folders} playlist folder(s) not converted yet")
        self.notice.setText(f"<span style='color:#f0a64a'>⚠ {', '.join(bits)}.</span> "
                            f"<a href='#' style='color:{ACCENT}'>Open Clean up</a>" if bits else "")
        self.grid.fill(pls, limit=12)
        recent = sorted(tracks, key=lambda t: -t.mtime)[:10]
        _fill_songs(self.recent, recent)


# ====================================================================== songs
def _song_table(t: QTableWidget):
    t.setColumnCount(5)
    t.setHorizontalHeaderLabels(["Title", "Artist", "Album", "Time", "Format"])
    t.verticalHeader().setVisible(False)
    t.verticalHeader().setDefaultSectionSize(34)
    t.setShowGrid(False)
    t.setAlternatingRowColors(True)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setWordWrap(False)
    hh = t.horizontalHeader()
    hh.setSectionResizeMode(0, QHeaderView.Stretch)
    for c in (1, 2):
        hh.setSectionResizeMode(c, QHeaderView.Interactive)
        t.setColumnWidth(c, 220)
    for c in (3, 4):
        hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)


class _SortItem(QTableWidgetItem):
    def __lt__(self, other):
        a, b = self.data(Qt.UserRole + 1), other.data(Qt.UserRole + 1)
        if a is not None and b is not None:
            return a < b
        return super().__lt__(other)


def _fill_songs(t: QTableWidget, tracks):
    t.setSortingEnabled(False)
    t.setRowCount(len(tracks))
    for r, tr in enumerate(tracks):
        title = tr.title or os.path.splitext(tr.name)[0]
        vals = [title, tr.display_artist or "", tr.album or "", fmt_duration(tr.duration), tr.ext.lstrip(".").upper()]
        for c, val in enumerate(vals):
            it = _SortItem(val)
            if c == 0:
                it.setData(Qt.UserRole, tr.path)
                it.setToolTip(tr.path)
            if c == 3:
                it.setData(Qt.UserRole + 1, tr.duration or 0)
            else:
                it.setData(Qt.UserRole + 1, val.casefold())
            if c in (1, 2, 4):
                it.setForeground(QBrush(QColor(SUBTLE)))
            t.setItem(r, c, it)


class SongsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        styled_page(self)
        v = QVBoxLayout(self); v.setContentsMargins(32, 28, 32, 20); v.setSpacing(12)
        head = QHBoxLayout()
        head.addWidget(label("Songs", "h1"))
        self.count = label("", "subtle"); head.addWidget(self.count, 0, Qt.AlignBottom)
        head.addStretch(1)
        self.search = QLineEdit(); self.search.setObjectName("search")
        self.search.setPlaceholderText("🔍  Search title, artist or album")
        self.search.setMinimumWidth(160); self.search.setMaximumWidth(340)
        self.search.textChanged.connect(self._filter)
        head.addWidget(self.search)
        v.addLayout(head)
        self.table = QTableWidget(); _song_table(self.table)
        self.table.setSortingEnabled(True)
        self.table.itemDoubleClicked.connect(lambda it: self._play_row(it.row()))
        v.addWidget(self.table, 1)
        row = FlowLayout()
        for text, fn in (("▶  Play", self._play), ("Show in folder", self._reveal),
                         ("＋  Add to playlist…", self._add_to_playlist)):
            b = QPushButton(text); b.clicked.connect(fn); row.addWidget(b)
        row.addStretch(1)
        b = danger(QPushButton("Remove from library…")); b.clicked.connect(self._remove); row.addWidget(b)
        v.addLayout(row)

    def refresh(self):
        lib = self.main.lib
        tracks = sorted(lib.tracks.values(), key=lambda t: ((t.display_artist or "").casefold(),
                                                           (t.album or "").casefold(), t.track_no,
                                                           (t.title or t.name).casefold())) if lib else []
        _fill_songs(self.table, tracks)
        self.count.setText(f"   {len(tracks):,} songs")
        self._filter(self.search.text())

    def _filter(self, text):
        key = text.casefold().strip()
        for r in range(self.table.rowCount()):
            hay = " ".join(self.table.item(r, c).text().casefold() for c in (0, 1, 2))
            self.table.setRowHidden(r, bool(key) and key not in hay)

    def _path(self, row) -> str:
        return self.table.item(row, 0).data(Qt.UserRole)

    def _selected(self) -> list[str]:
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        return [self._path(r) for r in rows if not self.table.isRowHidden(r)]

    def _play_row(self, row: int):
        rows = [r for r in range(self.table.rowCount()) if not self.table.isRowHidden(r)]
        # (sorting re-orders the table's rows, so row order is what's on screen)
        paths = [self._path(r) for r in rows]
        idx = rows.index(row) if row in rows else 0
        q = self.search.text().strip()
        self.main.player_bar.play_queue(paths, idx, context="Songs" + (f" matching “{q}”" if q else ""))

    def _play(self):
        rows = sorted({i.row() for i in self.table.selectedIndexes()})
        rows = [r for r in rows if not self.table.isRowHidden(r)]
        self._play_row(rows[0] if rows else next((r for r in range(self.table.rowCount())
                                                  if not self.table.isRowHidden(r)), -1))

    def _reveal(self):
        s = self._selected()
        if s:
            reveal(s[0])

    def _add_to_playlist(self):
        paths = self._selected()
        if not paths:
            QMessageBox.information(self, "Add to playlist", "Select one or more songs first.")
            return
        pt = self.main.playlists
        names = [p.name for p in pt.playlists if not p.deleted]
        new = "＋ New playlist…"
        name, ok = QInputDialog.getItem(self, "Add to playlist", f"Add {len(paths)} song(s) to:", [new] + names,
                                        1 if names else 0, False)
        if not ok:
            return
        if name == new:
            name, ok = QInputDialog.getText(self, "New playlist", "Name:")
            if not ok or not name.strip():
                return
            from .playlists import EditablePlaylist
            pt.playlists.append(EditablePlaylist(name=name.strip(), path=None))
            pl = pt.playlists[-1]
        else:
            pl = next(p for p in pt.playlists if p.name == name and not p.deleted)
        have = {norm_path(p) for p in pl.entries}
        added = [p for p in paths if norm_path(p) not in have]
        pl.entries.extend(added)
        pt._fill_list(pt.playlists.index(pl))
        if not added:
            QMessageBox.information(self, "Add to playlist", f"They're all in “{pl.name}” already.")
            return
        pt._save()

    def _remove(self):
        paths = self._selected()
        if not paths:
            QMessageBox.information(self, "Remove from library", "Select one or more songs first.")
            return
        if self.main.playlists.remove_from_library(paths):
            self.main.playlists._save()


# ====================================================================== playlists
class PlaylistsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        self.stack = QStackedWidget()
        # grid
        g = styled_page(QWidget())
        gv = QVBoxLayout(g); gv.setContentsMargins(32, 28, 32, 20); gv.setSpacing(12)
        head = FlowLayout()
        head.addWidget(label("Your playlists", "h1"))
        self.count = label("", "subtle"); head.addWidget(self.count, 0, Qt.AlignBottom)
        head.addStretch(1)
        self.search = QLineEdit(); self.search.setObjectName("search")
        self.search.setPlaceholderText("🔍  Find a playlist")
        self.search.setMinimumWidth(140); self.search.setMaximumWidth(260)
        self.search.textChanged.connect(lambda _: self.refresh())
        head.addWidget(self.search)
        b = primary(QPushButton("＋  New playlist")); b.clicked.connect(main.new_playlist); head.addWidget(b)
        gv.addLayout(head)
        self.grid = PlaylistGrid(self.open)
        gv.addWidget(self.grid, 1)
        self.stack.addWidget(g)
        # detail: the playlist editor
        d = styled_page(QWidget())
        dv = QVBoxLayout(d); dv.setContentsMargins(20, 14, 20, 10)
        top = QHBoxLayout()
        b = QPushButton("←  All playlists"); b.clicked.connect(self.show_grid); top.addWidget(b)
        top.addStretch(1)
        dv.addLayout(top)
        main.playlists.left_panel.hide()   # the grid is the way to pick a playlist here
        dv.addWidget(main.playlists, 1)
        self.stack.addWidget(d)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.stack)

    def refresh(self):
        pls = [p for p in self.main.playlists.playlists if not p.deleted]
        key = self.search.text().casefold().strip()
        shown = [p for p in pls if not key or key in p.name.casefold()]
        self.grid.fill(shown)
        self.count.setText(f"   {len(pls)} playlists")

    def show_grid(self):
        self.refresh()
        self.stack.setCurrentIndex(0)

    def open(self, name: str | None = None):
        pt = self.main.playlists
        if name is not None:
            for i, p in enumerate(pt.playlists):
                if p.name == name and not p.deleted:
                    pt.list.setCurrentRow(i)
                    break
        self.stack.setCurrentIndex(1)


# ====================================================================== clean up
class CleanUpPage(QWidget):
    def __init__(self, main):
        super().__init__()
        styled_page(self)
        v = QVBoxLayout(self); v.setContentsMargins(32, 28, 32, 16); v.setSpacing(8)
        v.addWidget(label("Clean up", "h1"))
        v.addWidget(label("Find duplicate songs, turn playlist folders into playlists, and get back anything "
                          "Tarab set aside. Nothing changes without a preview, and everything can be undone.",
                          "subtle", wrap=True))
        self.tabs = QTabWidget()
        self.tabs.addTab(main.overview, "Overview")
        self.tabs.addTab(main.dups, "Duplicates")
        main.consolidate.folders.setMinimumHeight(150)
        self.tabs.addTab(page_scroll(main.consolidate), "Organise folders")
        self.tabs.addTab(main.quarantine, "Quarantine && Undo")
        v.addWidget(self.tabs, 1)


# ====================================================================== settings
class SettingsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        self.main = main
        inner = QWidget()
        v = QVBoxLayout(inner); v.setContentsMargins(32, 28, 32, 28); v.setSpacing(14)
        v.addWidget(label("Settings", "h1"))

        f, c = card("Music folder")
        c.addWidget(label("The folder Jellyfin uses for music. Tarab keeps songs in Library\\ and playlists in "
                          "Playlists\\ inside it.", "subtle", wrap=True))
        self.root = label("No folder chosen yet", wrap=True); self.root.setStyleSheet("font-weight:600")
        c.addWidget(self.root)
        row = FlowLayout()
        b = primary(QPushButton("Choose music folder…")); b.clicked.connect(main.choose_folder); row.addWidget(b)
        b = QPushButton("Rescan"); b.clicked.connect(main.rescan); row.addWidget(b)
        b = QPushButton("Open in Explorer")
        b.clicked.connect(lambda: main.lib and os.startfile(main.lib.root)); row.addWidget(b)
        row.addStretch(1)
        c.addLayout(row)
        v.addWidget(f)

        f, c = card("Add music")
        grid = QGridLayout(); grid.setHorizontalSpacing(12); grid.setVerticalSpacing(8)
        items = [("↓  Download from YouTube…", main.download,
                  "A song, an album or a whole playlist from YouTube or YouTube Music."),
                 ("📂  Add songs from your PC…", main.import_songs,
                  "Songs you downloaded some other way (files or a whole folder). Songs you already have "
                  "aren't stored twice."),
                 ("＋  Create playlist…", main.new_playlist, "An empty playlist you can fill later.")]
        for r, (text, fn, tip) in enumerate(items):
            b = QPushButton(text); b.clicked.connect(fn); b.setMinimumWidth(200)
            grid.addWidget(b, r, 0)
            grid.addWidget(label(tip, "subtle", wrap=True), r, 1)
        grid.setColumnStretch(1, 1)
        c.addLayout(grid)
        v.addWidget(f)

        f, c = card("Updates")
        from . import __version__
        self.version = label(f"Tarab {__version__}", wrap=True); c.addWidget(self.version)
        c.addWidget(label("Tarab checks for a new version when it starts. You can also update from Discord "
                          "with /update.", "subtle", wrap=True))
        row = FlowLayout()
        b = QPushButton("Check for updates…"); b.clicked.connect(lambda: main.check_updates(quiet=False))
        row.addWidget(b)
        b = QPushButton("What's new (GitHub)")
        b.clicked.connect(lambda: os.startfile("https://github.com/AnmarRahman/tarab/releases"))
        row.addWidget(b); row.addStretch(1)
        c.addLayout(row)
        v.addWidget(f)

        v.addWidget(JellyfinCard(main))

        v.addWidget(label("Discord bot: control Tarab from your phone", "h2"))
        v.addWidget(main.phone)
        v.addStretch(1)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_scroll(inner))

    def refresh(self):
        lib = self.main.lib
        self.root.setText(lib.root if lib else "No folder chosen yet")


# ====================================================================== jellyfin card
class JellyfinCard(QFrame):
    """Settings → Jellyfin: server address, API key, and 'scan now'."""

    def __init__(self, main):
        super().__init__()
        from PySide6.QtWidgets import QCheckBox, QComboBox
        from . import botconfig
        self.main = main
        self.setObjectName("card")
        c = QVBoxLayout(self); c.setContentsMargins(18, 14, 18, 16); c.setSpacing(8)
        c.addWidget(label("Jellyfin", "h2"))
        c.addWidget(label("Lets Tarab (and /scan in Discord) tell Jellyfin to scan your libraries. Create a key in "
                          "Jellyfin: Dashboard → API Keys → +, name it “Tarab”, then paste it here. Tarab only "
                          "starts scans; it doesn't change Jellyfin's settings.", "subtle", wrap=True))
        row = FlowLayout()
        row.addWidget(QLabel("Server address:"))
        self.url = QLineEdit(botconfig.load().get("jellyfin_url") or "http://localhost:8096")
        self.url.setMinimumWidth(240)
        self.url.setToolTip("On the PC that runs Jellyfin: http://localhost:8096. Elsewhere: http://<its IP>:8096")
        row.addWidget(self.url)
        c.addLayout(row)
        row = FlowLayout()
        self.key = QLineEdit(); self.key.setEchoMode(QLineEdit.Password); self.key.setMinimumWidth(240)
        self.key.setPlaceholderText("Paste the Jellyfin API key (stored encrypted on this PC)")
        row.addWidget(self.key)
        b = primary(QPushButton("Save")); b.clicked.connect(self._save); row.addWidget(b)
        b = QPushButton("Forget key"); b.clicked.connect(self._forget); row.addWidget(b)
        c.addLayout(row)
        self.state = label("", wrap=True); c.addWidget(self.state)
        self.auto = QCheckBox("After Tarab or the Discord bot changes your music, ask Jellyfin to scan it")
        self.auto.setChecked(bool(botconfig.load().get("jellyfin_autoscan", True)))
        self.auto.toggled.connect(lambda on: botconfig.update(jellyfin_autoscan=bool(on)))
        c.addWidget(self.auto)
        row = FlowLayout()
        b = QPushButton("Test connection"); b.clicked.connect(self._test); row.addWidget(b)
        b = primary(QPushButton("Scan all libraries now")); b.clicked.connect(lambda: self._scan(None)); row.addWidget(b)
        self.libs = QComboBox(); self.libs.setMinimumWidth(160); self.libs.setToolTip("Test connection fills this list")
        row.addWidget(self.libs)
        b = QPushButton("Scan this library"); b.clicked.connect(lambda: self._scan(self.libs.currentData()))
        row.addWidget(b)
        c.addLayout(row)
        self._show_state()

    def _show_state(self, extra: str = ""):
        from . import botconfig
        has = botconfig.has_secret("jellyfin_key")
        self.state.setText(("✔ An API key is saved (encrypted for this Windows user)." if has else
                            "No API key saved yet.") + (f"  {extra}" if extra else ""))

    def _save(self):
        from . import botconfig
        botconfig.update(jellyfin_url=self.url.text().strip().rstrip("/"))
        if self.key.text().strip():
            botconfig.save_secret("jellyfin_key", self.key.text())
            self.key.clear()
        self._show_state()
        self._test()
        from .gui_phone import bot_pid
        if bot_pid():
            QMessageBox.information(self, "Jellyfin", "Saved. Restart the Discord bot (Discord bot section → "
                                                      "Restart) so /scan uses it.")

    def _forget(self):
        from . import botconfig
        botconfig.forget_secret("jellyfin_key")
        self._show_state()

    def _test(self):
        from . import botconfig
        from .jellyfin import Jellyfin
        botconfig.update(jellyfin_url=self.url.text().strip().rstrip("/"))

        def work(progress=None):
            jf = Jellyfin()
            return jf.server_name(), jf.libraries()

        def done(res):
            name, libs = res
            self.libs.clear()
            for l in libs:
                self.libs.addItem(f"{l.name} ({l.kind or 'mixed'})", l.id)
            self._show_state(f"Connected to {name}: {len(libs)} libraries ({', '.join(l.name for l in libs)}).")
        self.main.run_bg(work, on_done=done)

    def _scan(self, lib_id):
        from .jellyfin import Jellyfin

        def work(progress=None):
            jf = Jellyfin()
            if lib_id:
                lib = next((l for l in jf.libraries() if l.id == lib_id), None)
                if lib:
                    jf.scan(lib)
                    return f"Jellyfin is scanning “{lib.name}”."
            jf.scan_all()
            return "Jellyfin is scanning all libraries."
        self.main.run_bg(work, on_done=lambda msg: self._show_state(msg + " Progress shows in Jellyfin's "
                                                                          "dashboard and with /scan in Discord."))
