"""The track list used on playlist pages, the Songs page and Home: # · Title (art, song, artist) · Album · length.

Rows highlight on hover, the song that is playing shows in green, double-click plays, right-click opens
a menu, and (on playlist pages) songs can be dragged into a new order.
"""
from __future__ import annotations

import os

from PySide6.QtCore import QModelIndex, QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView, QHeaderView, QStyle, QStyledItemDelegate, QTreeWidget, QTreeWidgetItem,
)

from .art import LOADER, thumb
from .smooth import SmoothScroll
from .util import norm_path

GREEN = QColor("#1ed760")
WHITE = QColor("#ffffff")
GREY = QColor("#a7a7a7")
ROW_H = 56
ART = 40
PATH, TITLE, ARTIST, MISSING, NEW = (Qt.UserRole + i for i in range(5))


def fmt_len(sec: float) -> str:
    s = int(sec or 0)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


class _Delegate(QStyledItemDelegate):
    def __init__(self, table: "TrackTable"):
        super().__init__(table)
        self.t = table

    def sizeHint(self, option, index):                      # noqa: N802
        return QSize(option.rect.width(), ROW_H)

    def paint(self, p: QPainter, option, index: QModelIndex):
        p.save()
        p.setRenderHint(QPainter.Antialiasing)
        r = option.rect
        sel = bool(option.state & QStyle.State_Selected)
        hover = bool(option.state & QStyle.State_MouseOver)
        if sel:
            p.fillRect(r, QColor("#3a3a3a"))
        elif hover:
            p.fillRect(r, QColor("#2a2a2a"))
        item = self.t.itemFromIndex(index.siblingAtColumn(0))
        path = item.data(0, PATH) if item else ""
        playing = bool(path) and norm_path(path) == self.t.playing
        missing = bool(item and item.data(0, MISSING))
        col = index.column()
        f = QFont("Segoe UI")
        if col == 0:   # number, or a speaker for the playing song, or a play triangle on hover
            p.setPen(GREEN if playing else GREY)
            text = "♫" if playing else ("▶" if hover else str(index.row() + 1))
            f.setPointSizeF(10.5)
            p.setFont(f)
            p.drawText(r, Qt.AlignCenter, text)
        elif col == 1:
            x = r.x() + 6
            art = self.t.art_for(path) if path else None
            box = QRect(x, r.y() + (ROW_H - ART) // 2, ART, ART)
            clip = QPainterPath(); clip.addRoundedRect(box, 4, 4)
            p.setClipPath(clip)
            if art is not None:
                p.drawPixmap(box, art)
            else:
                p.fillRect(box, QColor("#333333"))
                p.setPen(GREY); p.drawText(box, Qt.AlignCenter, "♪")
            p.setClipping(False)
            tx = x + ART + 12
            w = r.right() - tx - 6
            title = item.data(0, TITLE) or ""
            artist = item.data(0, ARTIST) or ""
            if item.data(0, NEW):
                artist = "＋ new · " + artist
            f.setPointSizeF(10.5)
            p.setFont(f)
            fm = QFontMetrics(f)
            p.setPen(QColor("#ff8a80") if missing else (GREEN if playing else WHITE))
            p.drawText(QRect(tx, r.y() + 9, w, 20), Qt.AlignLeft | Qt.AlignVCenter,
                       fm.elidedText(title, Qt.ElideRight, w))
            f2 = QFont(f); f2.setPointSizeF(9.2)
            p.setFont(f2)
            p.setPen(GREY)
            p.drawText(QRect(tx, r.y() + 29, w, 18), Qt.AlignLeft | Qt.AlignVCenter,
                       QFontMetrics(f2).elidedText(artist, Qt.ElideRight, w))
        else:
            f.setPointSizeF(9.6)
            p.setFont(f)
            p.setPen(GREY)
            text = index.data(Qt.DisplayRole) or ""
            align = (Qt.AlignRight if col == 3 else Qt.AlignLeft) | Qt.AlignVCenter
            rr = r.adjusted(8, 0, -14 if col == 3 else -8, 0)
            p.drawText(rr, align, QFontMetrics(f).elidedText(text, Qt.ElideRight, rr.width()))
        p.restore()


class TrackTable(QTreeWidget):
    play_requested = Signal(int)          # row that was double-clicked (or Enter)
    menu_requested = Signal(object)       # global position of a right-click
    reordered = Signal(list)              # new order of paths after a drag

    def __init__(self, main, reorderable: bool = False, show_album: bool = True,
                 embedded: bool = False):
        super().__init__()
        self.main = main
        self.playing = ""
        self.setObjectName("tracks")
        self.setColumnCount(4)
        self.setHeaderLabels(["#", "Title", "Album", "Time"])
        self.setRootIsDecorated(False)
        self.setIndentation(0)
        self.setUniformRowHeights(True)
        self.setMouseTracking(True)
        self.setAllColumnsShowFocus(True)
        self.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.NoEditTriggers)
        SmoothScroll(self, through=embedded)
        LOADER.ready.connect(self._art_ready)
        self.setItemDelegate(_Delegate(self))
        self.setFrameShape(QTreeWidget.NoFrame)
        h = self.header()
        h.setStretchLastSection(False)
        h.setSectionResizeMode(0, QHeaderView.Fixed); self.setColumnWidth(0, 48)
        h.setSectionResizeMode(1, QHeaderView.Stretch)
        h.setSectionResizeMode(2, QHeaderView.Interactive); self.setColumnWidth(2, 260)
        h.setSectionResizeMode(3, QHeaderView.Fixed); self.setColumnWidth(3, 70)
        h.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        h.setFont(QFont("Segoe UI", 9))
        h.setMinimumHeight(34)
        if not show_album:
            self.setColumnHidden(2, True)
        self.reorderable = reorderable
        if reorderable:
            self.setDragEnabled(True)
            self.setAcceptDrops(True)
            self.setDropIndicatorShown(True)
            self.setDragDropMode(QAbstractItemView.InternalMove)
            self.setDefaultDropAction(Qt.MoveAction)
        self.itemDoubleClicked.connect(lambda it, _c: self.play_requested.emit(self.indexOfTopLevelItem(it)))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: self.menu_requested.emit(self.viewport().mapToGlobal(pos)))

    # ------------------------------------------------------------------ data
    def art_for(self, path: str) -> QPixmap | None:
        return thumb(path, ART * 2)       # never waits for a file: _art_ready repaints when it's loaded

    def _art_ready(self, key: str):
        if not self.isVisible():
            return
        it = self.itemAt(0, 0)
        while it is not None:
            r = self.visualItemRect(it)
            if r.top() > self.viewport().height():
                break
            if norm_path(it.data(0, PATH)) == key:
                self.viewport().update(0, r.top(), self.viewport().width(), r.height())
            it = self.itemBelow(it)

    def fill(self, rows: list[dict]):
        """rows: {path, title, artist, album, duration, missing?, new?}"""
        self.setUpdatesEnabled(False)
        self.clear()
        items = []
        for r in rows:
            it = QTreeWidgetItem(["", r.get("title", ""), r.get("album", ""), fmt_len(r.get("duration", 0))
                                  if r.get("duration") else ""])
            it.setData(0, PATH, r["path"])
            it.setData(0, TITLE, r.get("title", ""))
            it.setData(0, ARTIST, r.get("artist", ""))
            it.setData(0, MISSING, bool(r.get("missing")))
            it.setData(0, NEW, bool(r.get("new")))
            it.setData(1, Qt.UserRole, (r.get("title") or "").casefold())
            it.setData(3, Qt.UserRole, float(r.get("duration") or 0))
            it.setToolTip(1, r["path"])
            flags = Qt.ItemIsSelectable | Qt.ItemIsEnabled | (Qt.ItemIsDragEnabled if self.reorderable else Qt.NoItemFlags)
            it.setFlags(flags)
            items.append(it)
        self.addTopLevelItems(items)
        self.setUpdatesEnabled(True)

    def path_at(self, row: int) -> str:
        it = self.topLevelItem(row)
        return it.data(0, PATH) if it else ""

    def paths(self, visible_only: bool = False) -> list[str]:
        out = []
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            if visible_only and it.isHidden():
                continue
            out.append(it.data(0, PATH))
        return out

    def selected_rows(self) -> list[int]:
        return sorted(self.indexOfTopLevelItem(it) for it in self.selectedItems())

    def selected_paths(self) -> list[str]:
        return [self.path_at(r) for r in self.selected_rows()]

    def set_playing(self, path: str | None):
        self.playing = norm_path(path) if path else ""
        self.viewport().update()

    def filter(self, text: str):
        key = (text or "").casefold().strip()
        for i in range(self.topLevelItemCount()):
            it = self.topLevelItem(i)
            hay = f"{it.data(0, TITLE)} {it.data(0, ARTIST)} {it.text(2)}".casefold()
            it.setHidden(bool(key) and key not in hay)

    # ------------------------------------------------------------------ drag to reorder
    def dropEvent(self, e):                                         # noqa: N802
        if not self.reorderable:
            return super().dropEvent(e)
        moving = self.selectedItems()
        target = self.itemAt(e.position().toPoint())
        if not moving:
            return
        order = [self.topLevelItem(i) for i in range(self.topLevelItemCount())]
        rest = [it for it in order if it not in moving]
        if target is None:
            pos = len(rest)
        elif target in moving:
            e.ignore(); return
        else:
            rect = self.visualItemRect(target)
            pos = rest.index(target) + (1 if e.position().y() > rect.center().y() else 0)
        new = rest[:pos] + moving + rest[pos:]
        e.setDropAction(Qt.IgnoreAction)
        e.accept()
        self.reordered.emit([it.data(0, PATH) for it in new])
