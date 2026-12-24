"""The mini player: a small window with just the song and its controls, while the big window is put away."""
from __future__ import annotations

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QColor, QGuiApplication, QKeySequence, QPainter, QPainterPath, QPixmap, QShortcut
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QPushButton, QVBoxLayout, QWidget

from .art import song_art
from .player import REPEAT, _icon, _Seek

ART = 76


class _Line(QLabel):
    """One line of text, shortened to fit."""

    def __init__(self, style: str):
        super().__init__()
        self.setStyleSheet(style + "; background:transparent")
        self.setMinimumWidth(10)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter | Qt.AlignAbsolute)
        self.full = ""

    def set(self, text: str):
        self.full = text
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.full, Qt.ElideRight, self.width()))

    def resizeEvent(self, e):                                       # noqa: N802
        super().resizeEvent(e)
        self._fit()


class MiniPlayer(QWidget):
    def __init__(self, main):
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint)
        self.main, self.bar = main, main.player_bar
        self.setObjectName("mini")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setWindowTitle(main.windowTitle())
        self.setFixedSize(380, 100)
        self.on_top = main.settings.value("mini_on_top", True, type=bool)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, self.on_top)
        self._seeking = False

        lay = QHBoxLayout(self); lay.setContentsMargins(12, 12, 10, 12); lay.setSpacing(12)
        self.art = QLabel(); self.art.setFixedSize(ART, ART)
        lay.addWidget(self.art)
        col = QVBoxLayout(); col.setSpacing(0); col.setContentsMargins(0, 0, 0, 0)
        top = QHBoxLayout(); top.setSpacing(4)
        names = QVBoxLayout(); names.setSpacing(0)
        self.title = _Line("font-weight:600; font-size:10pt")
        self.artist = _Line("color:#a7a7a7; font-size:9pt")
        names.addWidget(self.title); names.addWidget(self.artist)
        top.addLayout(names, 1)
        self.full_btn = self._btn("full", "Back to the full window", main.leave_mini, 26)
        top.addWidget(self.full_btn, 0, Qt.AlignTop)
        col.addLayout(top)
        ctr = QHBoxLayout(); ctr.setSpacing(4)
        self.prev_btn = self._btn("prev", "Previous", self.bar.prev, 28)
        self.play_btn = self._btn("play", "Play / pause (space)", self.bar.toggle, 30)
        self.next_btn = self._btn("next", "Next", self.bar.next, 28)
        for b in (self.prev_btn, self.play_btn, self.next_btn):
            ctr.addWidget(b)
        self.seek = _Seek(Qt.Horizontal); self.seek.setRange(0, 0); self.seek.setFocusPolicy(Qt.NoFocus)
        self.seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek.sliderReleased.connect(self._seek_done)
        ctr.addSpacing(4); ctr.addWidget(self.seek, 1)
        col.addLayout(ctr)
        lay.addLayout(col, 1)

        self.bar.changed.connect(self._sync)
        if self.bar.player:
            self.bar.player.positionChanged.connect(self._pos)
            self.bar.player.durationChanged.connect(lambda ms: self.seek.setRange(0, ms))
        for key, fn in ((Qt.Key_Space, self.bar.toggle), (Qt.Key_MediaTogglePlayPause, self.bar.toggle),
                        (Qt.Key_MediaPlay, self.bar.toggle), (Qt.Key_MediaNext, self.bar.next),
                        (Qt.Key_MediaPrevious, self.bar.prev), (Qt.Key_Escape, main.leave_mini),
                        ("Ctrl+M", main.leave_mini)):
            QShortcut(QKeySequence(key), self).activated.connect(fn)
        self._shown = None

    def _btn(self, kind, tip, fn, size):
        b = QPushButton(); b.setObjectName("pbtn"); b.setToolTip(tip); b.setFixedSize(size, size)
        b.setIcon(_icon(kind, "#ffffff" if kind == "play" else "#b3b3b3"))
        b.setIconSize(QSize(int(size * .62), int(size * .62)))
        b.setFocusPolicy(Qt.NoFocus); b.clicked.connect(lambda: fn())
        return b

    # ------------------------------------------------------------------ what's playing
    def _sync(self):
        if not self.isVisible():
            return
        self.play_btn.setIcon(_icon("pause" if self.bar.is_playing else "play", "#ffffff"))
        path = self.bar.current
        if (path, self.bar.title.text()) == self._shown:
            return
        self._shown = (path, self.bar.title.text())
        self.title.set(self.bar.title.text()); self.artist.set(self.bar.artist.text())
        self.setWindowTitle(" · ".join(x for x in (self.title.full, self.artist.full) if x) if path
                            else self.main.windowTitle())
        self.art.setPixmap(self._cover(path))

    def _cover(self, path) -> QPixmap:
        r = self.devicePixelRatioF()
        px = round(ART * r)
        pm = QPixmap(px, px); pm.fill(Qt.transparent)
        p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
        clip = QPainterPath(); clip.addRoundedRect(0, 0, px, px, 6 * r, 6 * r); p.setClipPath(clip)
        img = song_art(path) if path else None
        if img is not None:
            img = img.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            p.drawImage((px - img.width()) // 2, (px - img.height()) // 2, img)
        else:
            p.fillRect(0, 0, px, px, QColor("#333333"))
        p.end()
        pm.setDevicePixelRatio(r)
        return pm

    def _pos(self, ms):
        if self.isVisible() and not self._seeking:
            self.seek.setValue(ms)

    def _seek_done(self):
        self._seeking = False
        if self.bar.player:
            self.bar.player.setPosition(self.seek.value())

    # ------------------------------------------------------------------ the window
    def open(self):
        size = self.size()
        pos = self.main.settings.value("mini_pos", None)
        scr = QGuiApplication.screenAt(pos + QPoint(size.width() // 2, size.height() // 2)) \
            if isinstance(pos, QPoint) else None
        if scr is None:                 # first time, or that screen is gone: bottom right
            g = (self.main.screen() or QGuiApplication.primaryScreen()).availableGeometry()
            pos = QPoint(g.right() - size.width() - 20, g.bottom() - size.height() - 20)
        self.move(pos)
        self._shown = None
        self.show()
        if self.bar.player:
            self.seek.setRange(0, self.bar.player.duration()); self.seek.setValue(self.bar.player.position())
        self._sync()
        self.raise_(); self.activateWindow()

    def set_on_top(self, on: bool):
        self.on_top = on
        self.main.settings.setValue("mini_on_top", on)
        self.setWindowFlag(Qt.WindowStaysOnTopHint, on)
        self.show()                     # changing the flag hides the window

    def mousePressEvent(self, e):                                   # noqa: N802
        if e.button() == Qt.LeftButton and self.windowHandle():
            self.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, e):                             # noqa: N802
        self.main.leave_mini()

    def contextMenuEvent(self, e):                                  # noqa: N802
        m = QMenu(self)
        a = m.addAction("Shuffle"); a.setCheckable(True); a.setChecked(self.bar.shuffle)
        a.triggered.connect(self.bar._toggle_shuffle)
        for mode, text in REPEAT.items():
            a = m.addAction(text); a.setCheckable(True); a.setChecked(self.bar.repeat == mode)
            a.triggered.connect(lambda _=False, x=mode: self.bar.set_repeat(x))
        m.addSeparator()
        a = m.addAction("Keep on top of other windows"); a.setCheckable(True); a.setChecked(self.on_top)
        a.toggled.connect(self.set_on_top)
        m.addAction("Back to the full window", self.main.leave_mini)
        m.addSeparator()
        m.addAction("Close Tarab", self.main.close_from_mini)
        m.exec(e.globalPos())

    def hideEvent(self, e):                                         # noqa: N802
        self.main.settings.setValue("mini_pos", self.pos())
        super().hideEvent(e)

    def closeEvent(self, e):                                        # noqa: N802
        """Closed from the taskbar or with Alt+F4: that brings the full window back."""
        self.main.leave_mini()
        super().closeEvent(e)
