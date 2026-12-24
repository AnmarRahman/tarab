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

from .art import art_key, file_jpeg, song_art, to_jpeg
from .flowlayout import FlowLayout
from .smooth import SmoothScroll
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
QLabel#logo {{ font-family: 'Segoe UI'; font-size: 18pt; font-weight: 700; }}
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
QWidget#mini {{ background: #181818; border: 1px solid #3a3a3a; }}
QWidget#player {{ background: #000000; border-top: 1px solid #1f1f1f; }}
QPushButton#bigplay {{ background: {ACCENT}; border: none; border-radius: 28px; }}
QPushButton#bigplay:hover {{ background: #3be477; }}
QPushButton#iconbtn {{ background: transparent; border: none; color: {SUBTLE}; font-size: 18pt; padding: 0; }}
QPushButton#iconbtn:hover {{ color: {TEXT}; }}
QPushButton#iconbtn::menu-indicator {{ image: none; width: 0; }}
QPushButton#pill {{ background: transparent; border: 1px solid #727272; border-radius: 14px; padding: 6px 16px;
    font-weight: 700; }}
QPushButton#pill:hover {{ border-color: {TEXT}; }}
QPushButton#pill::menu-indicator {{ image: none; width: 0; }}
QPushButton#roundbtn {{ background: rgba(0,0,0,0.45); border: none; border-radius: 15px; padding: 0; }}
QPushButton#roundbtn:hover {{ background: #2a2a2a; }}
QTreeWidget#tracks {{ background: transparent; border: none; outline: 0; }}
QTreeWidget#tracks::item {{ border: none; }}
QTreeWidget#tracks QHeaderView {{ background: transparent; border: none; }}
QTreeWidget#tracks QHeaderView::section {{ background: transparent; color: {SUBTLE}; border: none;
    border-bottom: 1px solid #2a2a2a; padding: 6px 8px; font-weight: 500; }}
QListWidget#library {{ background: transparent; border: none; outline: 0; }}
QListWidget#library::item {{ padding: 5px 4px; border-radius: 6px; color: {TEXT}; }}
QListWidget#library::item:hover {{ background: #1a1a1a; }}
QListWidget#library::item:selected {{ background: #232323; }}
QPushButton#undo {{ background: transparent; border: none; color: {TEXT}; font-weight: 700; padding: 2px 10px; }}
QPushButton#undo:hover {{ color: {ACCENT}; }}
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


def round_button(kind: str, size: int) -> QPushButton:
    """A round button with a drawn icon (text characters like ‹ don't sit in the middle)."""
    from .player import _icon
    b = QPushButton(); b.setObjectName("roundbtn"); b.setFixedSize(size, size)
    b.setIcon(_icon(kind, TEXT)); b.setIconSize(QSize(size // 2, size // 2))
    b.setStyleSheet(f"border-radius: {size // 2}px")
    return b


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


def mosaic(paths: list[str], size: int = 300, scan_limit: int = 60) -> QImage | None:
    """Spotify-style playlist cover from its songs' album art: 4 different covers in a 2x2 grid,
    or the first cover when there are fewer."""
    arts, seen, covers = [], set(), set()
    for p in paths[:scan_limit]:
        cover = art_key(p)
        if cover is None or cover in covers:
            continue
        covers.add(cover)
        img = song_art(p)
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


def playlist_jpeg(pl) -> bytes | None:
    """The playlist's own cover picture if it has one, else a mosaic of its songs' album art. Worked out once
    per playlist: looking for covers on another PC takes a while."""
    state = (pl.new_cover, pl.remove_cover, pl.entries[:60])
    kept = getattr(pl, "_picture", None)
    if kept and kept[0] == state:
        return kept[1]
    data = None
    if pl.new_cover:
        data = to_jpeg(QImage.fromData(pl.new_cover[0])) or None
    elif not pl.remove_cover:
        c = pl.cover_path()
        data = file_jpeg(c) if c else None
    if data is None:
        img = mosaic(pl.entries)
        data = to_jpeg(img) if img is not None else None
    pl._picture = (state, data)
    return data


def playlist_image(pl) -> QImage | None:
    data = playlist_jpeg(pl)
    return QImage.fromData(data) if data else None


def _tiles_sig(playlists) -> list:
    return [(p.name, len(p.entries), playlist_jpeg(p)) for p in playlists]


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
    SmoothScroll(sa)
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
    def fill_library(self, playlists):
        playlists = [p for p in playlists if not p.deleted]
        sig = _tiles_sig(playlists)
        if sig == getattr(self, "_shown", None):
            return              # nothing changed
        self._shown = sig
        self.library.clear()
        for pl in playlists:
            n = len(pl.entries)
            it = QListWidgetItem(QIcon(cover_pixmap(pl.name, 84, playlist_image(pl), radius=8)),
                                 f"{pl.name}\nPlaylist · {n} song{'s' if n != 1 else ''}")
            it.setData(Qt.UserRole, pl.name)
            it.setToolTip(pl.name)
            self.library.addItem(it)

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
        lib_head = QHBoxLayout()
        t = label("Your Library"); t.setStyleSheet(f"color:{SUBTLE}; font-weight:700; font-size:10.5pt")
        lib_head.addWidget(t); lib_head.addStretch(1)
        b = round_button("plus", 30); b.setToolTip("Create playlist")
        b.clicked.connect(main.new_playlist); lib_head.addWidget(b)
        b = round_button("down", 30)
        b.setToolTip("Search or download from YouTube / YouTube Music"); b.clicked.connect(main.download)
        lib_head.addWidget(b)
        v.addLayout(lib_head)
        self.library = QListWidget(); self.library.setObjectName("library")
        self.library.setIconSize(QSize(42, 42))
        self.library.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        SmoothScroll(self.library)
        self.library.itemClicked.connect(lambda it: main.open_playlist(it.data(Qt.UserRole)))
        v.addWidget(self.library, 1)
        self.folder = label("No music folder yet", "subtle", wrap=True)
        self.folder.setStyleSheet(f"color:{SUBTLE}; font-size:9pt")
        v.addWidget(self.folder)


# ====================================================================== playlist grid
class PlaylistGrid(QListWidget):
    def __init__(self, on_open, tile: int = 168, embedded: bool = False):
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
        SmoothScroll(self, through=embedded)
        self.itemClicked.connect(lambda it: self.on_open(it.data(Qt.UserRole)))

    def fill(self, playlists, limit: int | None = None):
        shown = [p for p in playlists if not p.deleted][:limit]
        sig = _tiles_sig(shown)
        if sig == getattr(self, "_shown", None):
            return              # nothing changed: keep the tiles (and where you scrolled to)
        self._shown = sig
        self.clear()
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
        self.grid = PlaylistGrid(main.open_playlist, tile=140, embedded=True)
        self.grid.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.grid.setFixedHeight(2 * (140 + 74) + 16)
        v.addWidget(self.grid)
        v.addWidget(label("Recently added", "h2"))
        from .gui_tracks import TrackTable
        self.recent = TrackTable(main, embedded=True)
        self.recent.setFixedHeight(10 * 56 + 36)
        self.recent.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.recent.play_requested.connect(self._play_recent)
        self.recent.menu_requested.connect(lambda pos: self.recent.selected_rows() and track_menu(
            main, self.recent.selected_paths(), lambda: self._play_recent(self.recent.selected_rows()[0]),
            self).exec(pos))
        v.addWidget(self.recent)
        v.addStretch(1)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_scroll(inner))

    def _play_recent(self, row: int):
        self.main.player_bar.play_queue(self.recent.paths(), row, context="Recently added")

    def refresh(self):
        lib = self.main.lib
        h = _dt.datetime.now().hour
        self.hello.setText("Good morning" if 5 <= h < 12 else "Good afternoon" if h < 18 else "Good evening")
        if not lib:
            self.sub.setText("Open your music folder in Settings to get started.")
            for k in self.stat_labels.values():
                k.setText("–")
            self.grid.fill([]); self.recent.clear(); self.notice.setText("")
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
        self.recent.fill(track_rows(lib, recent))
        self.recent.set_playing(self.main.player_bar.current)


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


def track_rows(lib, paths_or_tracks) -> list[dict]:
    rows = []
    for t in paths_or_tracks:
        if isinstance(t, str):
            tr = lib.track(t) if lib else None
            if tr is None:
                rows.append({"path": t, "title": os.path.basename(t), "artist": "missing file", "missing": True})
                continue
            t = tr
        rows.append({"path": t.path, "title": t.title or os.path.splitext(t.name)[0], "artist": t.display_artist or "",
                     "album": t.album or "", "duration": t.duration})
    return rows


def track_menu(main, paths: list[str], play_cb, parent=None):
    """Right-click menu for songs (Songs page, Home): play, add to playlist, show, remove."""
    from PySide6.QtWidgets import QMenu
    pt = main.playlists
    m = QMenu(parent)
    m.addAction("▶  Play", play_cb)
    m.addAction("Play next", lambda: main.queue_songs(paths, True))
    m.addAction("Add to queue", lambda: main.queue_songs(paths, False))
    sub = m.addMenu("Add to playlist")
    sub.addAction("＋ New playlist…", lambda: pt.add_paths_to(None, paths))
    sub.addSeparator()
    for pl in pt.playlists:
        if not pl.deleted:
            sub.addAction(pl.name, lambda pl=pl: pt.add_paths_to(pl, paths))
    m.addSeparator()
    m.addAction("Show in folder", lambda: reveal(paths[0]))
    m.addAction("Remove from library…", lambda: pt.remove_from_library(paths))
    return m


class QueuePage(QWidget):
    """What's playing, the songs you queued, and what follows in the list."""
    SHOW = 50

    def __init__(self, main):
        super().__init__()
        from .gui_tracks import TrackTable
        self.main, self.bar = main, main.player_bar
        inner = QWidget()
        v = QVBoxLayout(inner); v.setContentsMargins(32, 28, 32, 28); v.setSpacing(12)
        head = FlowLayout()
        head.addWidget(label("Queue", "h1"))
        self.clear_btn = QPushButton("Clear queue"); self.clear_btn.clicked.connect(self._clear)
        head.addWidget(self.clear_btn)
        v.addLayout(head)
        self.empty = label("Nothing is playing. Start a song, or right-click one and choose “Add to queue”.", "subtle",
                           wrap=True)
        v.addWidget(self.empty)
        self.parts = []
        for reorder in (False, True, False):
            title = label("", "h2"); v.addWidget(title)
            t = TrackTable(main, reorderable=reorder, embedded=True)
            t.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            v.addWidget(t)
            self.parts.append((title, t))
        self.more = label("", "subtle"); v.addWidget(self.more)
        v.addStretch(1)
        lay = QVBoxLayout(self); lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(page_scroll(inner))
        now, mine, rest = (t for _, t in self.parts)
        now.play_requested.connect(lambda _: self.bar.toggle())
        mine.play_requested.connect(self.bar.play_from_upnext)
        mine.reordered.connect(self._reordered)
        mine.menu_requested.connect(self._menu)
        rest.play_requested.connect(lambda row: self.bar.play_from_list(self._coming[row]))
        rest.menu_requested.connect(lambda pos: rest.selected_rows() and track_menu(
            main, rest.selected_paths(), lambda: self.bar.play_from_list(self._coming[rest.selected_rows()[0]]),
            self).exec(pos))
        self._coming, self._shown = [], None
        self.bar.changed.connect(lambda: self.isVisible() and self.refresh())

    def showEvent(self, e):                                         # noqa: N802
        super().showEvent(e)
        self.refresh()

    def refresh(self):
        q = self.bar.q
        cur, coming = self.bar.current, q.coming()
        state = (cur, list(q.upnext), coming[:self.SHOW], len(coming), q.context, id(self.main.lib))
        if state == self._shown:
            return
        self._shown = state
        self._coming = coming[:self.SHOW]
        lists = ([cur] if cur else [], q.upnext, [q.items[i] for i in self._coming])
        where = q.context.removeprefix("Playlist: ").removesuffix(" (shuffle)")
        titles = ("Now playing", "Next in queue", f"Next from: {where}" if where else "Next")
        for (title, t), paths, text in zip(self.parts, lists, titles):
            title.setText(text); title.setVisible(bool(paths)); t.setVisible(bool(paths))
            t.fill(track_rows(self.main.lib, paths))
            t.setFixedHeight(len(paths) * 56 + 40)
        self.parts[0][1].set_playing(cur)
        left = len(coming) - len(self._coming)
        self.more.setText(f"and {left:,} more"); self.more.setVisible(left > 0)
        self.empty.setVisible(not cur)
        self.clear_btn.setVisible(bool(q.upnext))

    def _clear(self):
        self.bar.q.upnext.clear()
        self.bar.queue_changed()

    def _reordered(self, paths: list[str]):
        self.bar.q.upnext[:] = paths
        self.bar.queue_changed()

    def _menu(self, pos):
        from PySide6.QtWidgets import QMenu
        rows = self.parts[1][1].selected_rows()
        if not rows:
            return
        m = QMenu(self)
        m.addAction("▶  Play", lambda: self.bar.play_from_upnext(rows[0]))
        m.addAction("Remove from queue", lambda: self._drop(rows))
        m.exec(pos)

    def _drop(self, rows):
        self.bar.q.upnext[:] = [p for i, p in enumerate(self.bar.q.upnext) if i not in rows]
        self.bar.queue_changed()


class SongsPage(QWidget):
    def __init__(self, main):
        super().__init__()
        from .gui_tracks import TrackTable
        self.main = main
        styled_page(self)
        v = QVBoxLayout(self); v.setContentsMargins(24, 24, 24, 8); v.setSpacing(12)
        head = FlowLayout()
        head.addWidget(label("Songs", "h1"))
        self.count = label("", "subtle"); head.addWidget(self.count)
        v.addLayout(head)
        row = QHBoxLayout()
        self.play_btn = QPushButton(); self.play_btn.setObjectName("bigplay"); self.play_btn.setFixedSize(56, 56)
        from .player import _icon
        self.play_btn.setIcon(_icon("play", "#000000")); self.play_btn.setIconSize(QSize(22, 22))
        self.play_btn.setToolTip("Play all"); self.play_btn.clicked.connect(lambda: self._play_row(0))
        row.addWidget(self.play_btn)
        row.addStretch(1)
        self.search = QLineEdit(); self.search.setObjectName("search")
        self.search.setPlaceholderText("🔍  Search title, artist or album")
        self.search.setMinimumWidth(160); self.search.setMaximumWidth(340)
        row.addWidget(self.search)
        v.addLayout(row)
        self.table = TrackTable(main)
        self.table.setSortingEnabled(True)
        self.table.sortByColumn(-1, Qt.AscendingOrder)
        self.table.play_requested.connect(self._play_row)
        self.table.menu_requested.connect(self._menu)
        self.search.textChanged.connect(self.table.filter)
        v.addWidget(self.table, 1)

    def refresh(self):
        lib = self.main.lib
        tracks = sorted(lib.tracks.values(), key=lambda t: ((t.display_artist or "").casefold(),
                                                           (t.album or "").casefold(), t.track_no,
                                                           (t.title or t.name).casefold())) if lib else []
        self.table.fill(track_rows(lib, tracks))
        self.table.filter(self.search.text())
        self.table.set_playing(self.main.player_bar.current)
        self.count.setText(f"{len(tracks):,} songs")

    def _play_row(self, row: int):
        visible = self.table.paths(visible_only=True)
        if not visible:
            return
        target = self.table.path_at(row)
        idx = visible.index(target) if target in visible else 0
        q = self.search.text().strip()
        self.main.player_bar.play_queue(visible, idx, context="Songs" + (f" matching “{q}”" if q else ""))

    def _menu(self, pos):
        rows = self.table.selected_rows()
        if rows:
            track_menu(self.main, [self.table.path_at(r) for r in rows], lambda: self._play_row(rows[0]),
                       self).exec(pos)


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
        dv = QVBoxLayout(d); dv.setContentsMargins(0, 0, 0, 0)
        main.playlists.left_panel.hide()   # the grid / sidebar is the way to pick a playlist here
        main.playlists.on_back = self.show_grid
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
            st = jf.state()
            if st.running:
                pct = f" ({st.percent:.0f}% done)" if st.percent is not None else ""
                return f"Jellyfin is already scanning{pct}, so no new scan was started."
            if lib_id:
                lib = next((l for l in jf.libraries() if l.id == lib_id), None)
                if lib:
                    jf.scan(lib)
                    return f"Jellyfin is scanning “{lib.name}”."
            jf.scan_all()
            return "Jellyfin is scanning all libraries."
        self.main.run_bg(work, on_done=lambda msg: self._show_state(msg + " Progress shows in Jellyfin's "
                                                                          "dashboard and with /scan in Discord."))
