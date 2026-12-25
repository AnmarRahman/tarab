"""The built-in player: a 'now playing' bar at the bottom of the window (Qt Multimedia).

Playing never changes a file. Before Tarab moves files (apply, undo, quarantine), release() lets go
of the current file, because Windows won't move a file another program has open.
"""
from __future__ import annotations

import json
import os

from PySide6.QtCore import Qt, QUrl, Signal
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QSlider, QVBoxLayout, QWidget

from PySide6.QtCore import QPointF, QRectF, QSize, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap, QPolygonF

from .playqueue import PlayQueue
from .util import norm_path


def _session_file() -> str:
    from .botconfig import config_dir
    return os.path.join(config_dir(), "player.json")


def _mmss(ms: int) -> str:
    s = max(0, int(ms // 1000))
    return f"{s // 60}:{s % 60:02d}"


def _icon(kind: str, color: str = "#b3b3b3", size: int = 64) -> QIcon:
    """Simple media icons drawn in code (emoji glyphs look different on every PC)."""
    pm = QPixmap(size, size); pm.fill(QColor(0, 0, 0, 0))
    p = QPainter(pm); p.setRenderHint(QPainter.Antialiasing)
    p.setPen(QColor(0, 0, 0, 0)); p.setBrush(QColor(color))
    u = size / 64

    def tri(x0, x1, y0=14, y1=50, left=False):
        a, b = (x1, x0) if left else (x0, x1)
        p.drawPolygon(QPolygonF([QPointF(a * u, y0 * u), QPointF(b * u, 32 * u), QPointF(a * u, y1 * u)]))
    if kind == "play":
        tri(20, 50)
    elif kind == "pause":
        p.drawRoundedRect(18 * u, 14 * u, 10 * u, 36 * u, 2 * u, 2 * u)
        p.drawRoundedRect(36 * u, 14 * u, 10 * u, 36 * u, 2 * u, 2 * u)
    elif kind == "next":
        tri(16, 44); p.drawRect(44 * u, 14 * u, 6 * u, 36 * u)
    elif kind == "prev":
        tri(20, 48, left=True); p.drawRect(14 * u, 14 * u, 6 * u, 36 * u)
    elif kind == "shuffle":
        from PySide6.QtGui import QPen
        p.setPen(QPen(QColor(color), 5 * u)); p.setBrush(QColor(0, 0, 0, 0))
        path = QPainterPath(); path.moveTo(12 * u, 20 * u); path.cubicTo(30 * u, 20 * u, 32 * u, 44 * u, 50 * u, 44 * u)
        p.drawPath(path)
        path = QPainterPath(); path.moveTo(12 * u, 44 * u); path.cubicTo(30 * u, 44 * u, 32 * u, 20 * u, 50 * u, 20 * u)
        p.drawPath(path)
        p.setPen(QColor(0, 0, 0, 0)); p.setBrush(QColor(color))
        for y in (20, 44):
            p.drawPolygon(QPolygonF([QPointF(48 * u, (y - 7) * u), QPointF(56 * u, y * u), QPointF(48 * u, (y + 7) * u)]))
    elif kind in ("repeat", "repeat1"):
        from PySide6.QtGui import QPen
        p.setPen(QPen(QColor(color), 5 * u)); p.setBrush(Qt.NoBrush)
        path = QPainterPath(); path.moveTo(10 * u, 34 * u); path.lineTo(10 * u, 28 * u)
        path.quadTo(10 * u, 18 * u, 20 * u, 18 * u); path.lineTo(46 * u, 18 * u); p.drawPath(path)
        path = QPainterPath(); path.moveTo(54 * u, 30 * u); path.lineTo(54 * u, 36 * u)
        path.quadTo(54 * u, 46 * u, 44 * u, 46 * u); path.lineTo(18 * u, 46 * u); p.drawPath(path)
        p.setPen(Qt.NoPen); p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(44 * u, 9 * u), QPointF(54 * u, 18 * u), QPointF(44 * u, 27 * u)]))
        p.drawPolygon(QPolygonF([QPointF(20 * u, 37 * u), QPointF(10 * u, 46 * u), QPointF(20 * u, 55 * u)]))
        if kind == "repeat1":
            p.drawPolygon(QPolygonF([QPointF(x * u, y * u) for x, y in
                                     ((31, 24), (35, 24), (35, 40), (30.5, 40), (30.5, 29.5), (27, 31), (27, 27))]))
    elif kind == "queue":
        p.drawRoundedRect(QRectF(10 * u, 12 * u, 44 * u, 16 * u), 3 * u, 3 * u)
        p.drawRoundedRect(QRectF(10 * u, 36 * u, 44 * u, 5 * u), 2 * u, 2 * u)
        p.drawRoundedRect(QRectF(10 * u, 48 * u, 44 * u, 5 * u), 2 * u, 2 * u)
    elif kind in ("back", "plus", "down", "mini", "full"):
        from PySide6.QtGui import QPen
        p.setPen(QPen(QColor(color), 6 * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)); p.setBrush(Qt.NoBrush)

        def line(*pts):
            p.drawPolyline(QPolygonF([QPointF(x * u, y * u) for x, y in pts]))
        if kind == "back":
            line((40, 14), (22, 32), (40, 50))
        elif kind == "plus":
            line((32, 12), (32, 52)); line((12, 32), (52, 32))
        elif kind == "down":
            line((32, 12), (32, 50)); line((16, 35), (32, 51), (48, 35))
        else:       # a window, with a small one in its corner (mini) or an arrow out of it (full)
            p.setPen(QPen(QColor(color), 5 * u, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin))
            if kind == "mini":
                line((26, 48), (10, 48), (10, 14), (54, 14), (54, 26))
                p.setBrush(QColor(color)); p.drawRoundedRect(QRectF(36 * u, 36 * u, 18 * u, 12 * u), u, u)
            else:
                line((36, 12), (52, 12), (52, 28)); line((52, 12), (36, 28))
                line((28, 52), (12, 52), (12, 36)); line((12, 52), (28, 36))
    p.end()
    return QIcon(pm)

try:
    from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
    AVAILABLE = True
except Exception:   # Qt add-ons missing: fall back to the default Windows player
    AVAILABLE = False


class _Seek(QSlider):
    """A slider that jumps to where you click."""

    def mousePressEvent(self, e):
        if e.button() == Qt.LeftButton and self.maximum() > 0:
            v = self.minimum() + (self.maximum() - self.minimum()) * e.position().x() / max(1, self.width())
            self.setValue(int(v))
            self.sliderMoved.emit(int(v))
        super().mousePressEvent(e)


class Line(QLabel):
    """One line of text, shortened to fit. Its size never depends on the text, so nothing around it moves."""

    def __init__(self, style: str):
        super().__init__()
        self.setStyleSheet(style + "; background:transparent")
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter | Qt.AlignAbsolute)      # Arabic titles too
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.full = ""

    def sizeHint(self):                                             # noqa: N802
        return QSize(0, self.fontMetrics().height() + 2)

    minimumSizeHint = sizeHint

    def set(self, text: str):
        self.full = text or ""
        self._fit()

    def _fit(self):
        self.setText(self.fontMetrics().elidedText(self.full, Qt.ElideRight, self.width()))

    def resizeEvent(self, e):                                       # noqa: N802
        super().resizeEvent(e)
        self._fit()


REPEAT = {"off": "Repeat: off", "all": "Repeat: the whole list", "one": "Repeat: this song"}


class NowPlayingBar(QWidget):
    track_changed = Signal(str)
    changed = Signal()              # another song, or playing/paused

    def __init__(self, main):
        super().__init__()
        self.main = main
        self.setObjectName("player")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(84)
        self.q = PlayQueue()
        self._restored = self._dirty = False     # the session from last time: read yet? anything new to save?
        self._released_at: tuple[str, int, bool] | None = None
        self._seeking = False

        lay = QHBoxLayout(self); lay.setContentsMargins(14, 8, 18, 8); lay.setSpacing(14)
        # left: what's playing
        left = QHBoxLayout(); left.setSpacing(12)
        self.art = QLabel(); self.art.setFixedSize(58, 58)
        self.art.setStyleSheet("background:#282828; border-radius:4px")
        left.addWidget(self.art)
        tv = QVBoxLayout(); tv.setSpacing(2); tv.addStretch(1)
        self.title = Line("font-weight:600"); self.title.set("Nothing playing")
        self.artist = Line("color:#a7a7a7; font-size:9pt")
        self.where = Line("color:#7a7a7a; font-size:8pt")
        for w in (self.title, self.artist, self.where):
            tv.addWidget(w)
        tv.addStretch(1)
        left.addLayout(tv, 1); left.setContentsMargins(0, 0, 0, 0)
        self._left = QWidget(); self._left.setLayout(left)
        lay.addWidget(self._left)
        # centre: controls and position
        mid = QVBoxLayout(); mid.setSpacing(4)
        ctr = QHBoxLayout(); ctr.setSpacing(10); ctr.addStretch(1)
        self.shuffle_btn = self._btn("shuffle", "Shuffle", self._toggle_shuffle, 34)
        self.prev_btn = self._btn("prev", "Previous", self.prev, 34)
        self.play_btn = self._btn("play", "Play / pause (space)", self.toggle, 40)
        self.play_btn.setObjectName("playbtn")
        self.next_btn = self._btn("next", "Next", self.next, 34)
        self.repeat = main.settings.value("repeat", "off")
        if self.repeat not in REPEAT:
            self.repeat = "off"
        self.repeat_btn = self._btn("repeat", "", self._next_repeat, 34)
        for b in (self.shuffle_btn, self.prev_btn, self.play_btn, self.next_btn, self.repeat_btn):
            ctr.addWidget(b)
        ctr.addStretch(1)
        mid.addLayout(ctr)
        pos = QHBoxLayout()
        self.t_now = QLabel("0:00"); self.t_now.setStyleSheet("color:#a7a7a7; font-size:8.5pt")
        self.t_all = QLabel("0:00"); self.t_all.setStyleSheet("color:#a7a7a7; font-size:8.5pt")
        for t, side in ((self.t_now, Qt.AlignRight), (self.t_all, Qt.AlignLeft)):
            t.ensurePolished()
            t.setFixedWidth(t.fontMetrics().horizontalAdvance("0:00:00") + 4)     # room for an hour-long mix
            t.setAlignment(side | Qt.AlignVCenter)
        self.seek = _Seek(Qt.Horizontal); self.seek.setRange(0, 0)
        self.seek.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.seek.sliderReleased.connect(self._seek_done)
        self.seek.sliderMoved.connect(self._seek_to)
        pos.addWidget(self.t_now); pos.addWidget(self.seek, 1); pos.addWidget(self.t_all)
        mid.addLayout(pos)
        lay.addLayout(mid, 1)
        # right: volume
        right = QHBoxLayout()
        right.setContentsMargins(0, 0, 0, 0); right.addStretch(1)
        right.addWidget(QLabel("🔈"))
        self.vol = QSlider(Qt.Horizontal); self.vol.setRange(0, 100); self.vol.setFixedWidth(80)
        right.addWidget(self.vol)
        self._right = QWidget(); self._right.setLayout(right); right.setSpacing(4)
        self.queue_btn = self._btn("queue", "Queue: what plays next", main.toggle_queue, 32)
        self.mini_btn = self._btn("mini", "Mini player: a small window that uses less memory (Ctrl+M)",
                                  main.enter_mini, 32)
        right.addWidget(self.queue_btn); right.addWidget(self.mini_btn)
        lay.addWidget(self._right)

        self.player = None
        if AVAILABLE:
            self.player = QMediaPlayer(self)
            self.audio = QAudioOutput(self)
            self.player.setAudioOutput(self.audio)
            vol = int(main.settings.value("volume", 70))
            self.vol.setValue(vol)
            self.audio.setVolume(vol / 100)
            self.vol.valueChanged.connect(self._volume)
            self.player.positionChanged.connect(self._pos)
            self.player.durationChanged.connect(self._dur)
            self.player.playbackStateChanged.connect(self._state)
            self.player.mediaStatusChanged.connect(self._status)
            self.player.errorOccurred.connect(self._error)
            t = self._saver = QTimer(self); t.setInterval(5000)
            t.timeout.connect(lambda: self.is_playing and self.save_session())
            t.start()
        else:
            self.vol.setEnabled(False)
        self._sync_buttons()

    def resizeEvent(self, e):                                       # noqa: N802
        """Both sides are equally wide and only follow the window, so the buttons stay in the middle."""
        super().resizeEvent(e)
        side = max(190, min(360, int(self.width() * .27)))
        self._left.setFixedWidth(side); self._right.setFixedWidth(side)

    def _btn(self, kind, tip, fn, size):
        b = QPushButton(); b.setToolTip(tip); b.clicked.connect(fn)
        b.setIcon(_icon(kind, "#000000" if kind == "play" else "#b3b3b3"))
        b.setIconSize(QSize(int(size * 0.55), int(size * 0.55)))
        b.setFixedSize(size, size); b.setObjectName("pbtn")
        return b

    # ------------------------------------------------------------------ public
    @property
    def is_playing(self) -> bool:
        return bool(self.player) and self.player.playbackState() == QMediaPlayer.PlayingState

    @property
    def current(self) -> str | None:
        return self.q.current

    @property
    def shuffle(self) -> bool:
        return self.q.shuffle

    @shuffle.setter
    def shuffle(self, on: bool):
        self.q.set_shuffle(on)

    def play_queue(self, paths: list[str], index: int = 0, context: str = "", start_ms: int = 0):
        paths = [p for p in paths if p]
        if not paths:
            return
        if not AVAILABLE:
            try:
                os.startfile(paths[index])  # noqa: S606
            except OSError:
                pass
            return
        self.q.start(paths, index, context)
        self._load(start_ms)

    def play_file(self, path: str, context: str = "", keep_position: bool = False):
        """Play one file. keep_position: start where the current song is (to compare duplicates)."""
        start = self.player.position() if (AVAILABLE and keep_position and self.current) else 0
        self.play_queue([path], 0, context, start_ms=start)

    def toggle(self):
        if not self.player:
            return
        if self.player.playbackState() == QMediaPlayer.PlayingState:
            self.player.pause()
        elif self.current:
            if self._released_at:
                self._restore()
            self.player.play()

    def next(self):
        if not self.current:
            return
        if self.q.advance(self.repeat != "off"):
            self._load()
        else:
            self.player.stop()

    def prev(self):
        if not self.current:
            return
        if self.position > 3000 or not self.q.back():
            self.seek_to(0)
            return
        self._load()

    # songs queued by hand
    def add_next(self, paths: list[str]):
        self._enqueue(paths, front=True)

    def add_last(self, paths: list[str]):
        self._enqueue(paths, front=False)

    def _enqueue(self, paths, front: bool):
        paths = [p for p in paths if p]
        if not paths:
            return
        if not self.current:            # nothing to wait for
            self.play_queue(paths[:1], 0, "Queue")
            paths = paths[1:]
        at = 0 if front else len(self.q.upnext)
        self.q.upnext[at:at] = paths
        self.queue_changed()

    def queue_changed(self):
        self._dirty = True
        self.save_session()
        self.changed.emit()

    def play_from_list(self, index: int):
        self.q.jump(index)
        self._load()

    def play_from_upnext(self, i: int):
        self.q.jump_upnext(i)
        self._load()

    # position (also while the file isn't open)
    @property
    def position(self) -> int:
        if self._released_at:
            return self._released_at[1]
        return (getattr(self, "_pending_start", 0) or self.player.position()) if self.player else 0

    def seek_to(self, ms: int):
        if self._released_at:
            self._released_at = (self._released_at[0], ms, self._released_at[2])
            self._pos(ms)
        elif self.player:
            self.player.setPosition(ms)

    # carry on where you left off
    def save_session(self):
        """The queue goes in a file (only when it changed), the position in the settings."""
        if not self.player or not self._restored:
            return
        s = self.main.settings
        s.setValue("resume_path", self.current or ""); s.setValue("resume_ms", self.position)
        if not self._dirty:
            return
        self._dirty = False
        f = _session_file()
        try:
            with open(f + ".tmp", "w", encoding="utf-8") as h:
                json.dump(self.q.to_dict(), h, ensure_ascii=False)
            os.replace(f + ".tmp", f)
        except OSError:
            pass

    def restore_session(self):
        """Once, when the library has been read: the song from last time, paused where it was."""
        if self._restored or not self.player:
            return
        self._restored = True
        if self.current:
            return                      # you were quicker
        try:
            with open(_session_file(), encoding="utf-8") as h:
                q = PlayQueue.from_dict(json.load(h))
        except (OSError, ValueError, KeyError, TypeError):
            return
        self.q.set_shuffle(q.shuffle)
        self._sync_buttons()
        path = q.current
        if not path or not self.main.lib or not self.main.lib.track(path):
            return
        self.q = q
        s = self.main.settings
        ms = int(s.value("resume_ms", 0) or 0) if s.value("resume_path", "") == path else 0
        if ms > (self.main.lib.track(path).duration or 0) * 1000 - 3000:
            ms = 0                      # it had finished
        self._released_at = (path, ms, False)       # opened when you press play
        self._dur(int((self.main.lib.track(path).duration or 0) * 1000))
        self._pos(ms)
        self._show_info(path)
        self.track_changed.emit(path)

    def release(self):
        """Let go of the open file so Tarab (or the bot) can move it; remembers where it was."""
        if not self.player or not self.current or self._released_at:
            return
        playing = self.player.playbackState() == QMediaPlayer.PlayingState
        self._released_at = (self.current, self.player.position(), playing)
        self.player.stop()
        self.player.setSource(QUrl())

    def resume_after_release(self, moved: dict[str, str] | None = None):
        """After files moved: pick up the same song (at its new place) if it still exists."""
        if not self._released_at:
            return
        path, pos, playing = self._released_at
        if moved:
            path = moved.get(norm_path(path), path)
            self.q.moved(moved)
            self._dirty = True
        if not os.path.exists(path):
            self._released_at = None
            self.q.start([]); self.q.index = -1; self._dirty = True
            self.title.set("Nothing playing"); self.artist.set(""); self.where.set("")
            self.art.clear(); self.seek.setRange(0, 0); self.t_now.setText("0:00"); self.t_all.setText("0:00")
            self.changed.emit()
            return
        self._restore(path, pos, playing)

    # ------------------------------------------------------------------ internals
    def _restore(self, path=None, pos=None, playing=False):
        rp, rpos, rplaying = self._released_at or (self.current, 0, False)
        path = path or rp
        pos = rpos if pos is None else pos
        self._released_at = None
        self._pending_start = pos
        self.player.setSource(QUrl.fromLocalFile(path))
        if playing or rplaying:
            self.player.play()

    def _load(self, start_ms: int = 0):
        path = self.current
        if not path:
            return
        self._released_at = None
        self._pending_start = start_ms
        self.player.setSource(QUrl.fromLocalFile(path))
        self.player.play()
        self._show_info(path)
        self.track_changed.emit(path)
        self._dirty = True
        self.save_session()

    def _show_info(self, path: str):
        lib = self.main.lib
        t = lib.track(path) if lib else None
        title = (t.title if t and t.title else os.path.splitext(os.path.basename(path))[0])
        self.title.set(title); self.title.setToolTip(path)
        self.artist.set(t.display_artist if t else "")
        self.where.set("Queue" if self.q.extra else self.q.context)
        from .art import song_art
        art = song_art(path)
        if art is not None:
            self.art.setPixmap(QPixmap.fromImage(art).scaled(58, 58, Qt.KeepAspectRatioByExpanding,
                                                             Qt.SmoothTransformation))
        else:
            self.art.clear()
        self.changed.emit()

    def _status(self, st):
        if st == QMediaPlayer.LoadedMedia and getattr(self, "_pending_start", 0):
            self.player.setPosition(self._pending_start)
            self._pending_start = 0
        if st == QMediaPlayer.EndOfMedia:
            if self.repeat == "one":
                self._load()
            else:
                self.next()

    def _error(self, *_):
        if self.player.error() != QMediaPlayer.NoError:
            self.where.set("Can't play this file: " + self.player.errorString())

    def _pos(self, ms):
        if not self._seeking:
            self.seek.setValue(ms)
        self.t_now.setText(_mmss(ms))

    def _dur(self, ms):
        self.seek.setRange(0, ms)
        self.t_all.setText(_mmss(ms))

    def _seek_to(self, v):
        self.t_now.setText(_mmss(v))

    def _seek_done(self):
        self._seeking = False
        if self.player:
            self.seek_to(self.seek.value())

    def _state(self, _st):
        self._sync_buttons()
        self.changed.emit()
        if not self.is_playing and not self._released_at:
            self.save_session()

    def _volume(self, v):
        self.audio.setVolume(v / 100)
        self.main.settings.setValue("volume", v)

    def _toggle_shuffle(self):
        self.shuffle = not self.shuffle
        self._sync_buttons()
        self.queue_changed()

    def _next_repeat(self):
        """off -> the whole list -> this song -> off"""
        order = list(REPEAT)
        self.set_repeat(order[(order.index(self.repeat) + 1) % len(order)])

    def set_repeat(self, mode: str):
        self.repeat = mode
        self.main.settings.setValue("repeat", mode)
        self._sync_buttons()
        self.changed.emit()

    def _sync_buttons(self):
        playing = bool(self.player) and self.player.playbackState() == QMediaPlayer.PlayingState
        self.play_btn.setIcon(_icon("pause" if playing else "play", "#000000"))
        self.shuffle_btn.setIcon(_icon("shuffle", "#1DB954" if self.shuffle else "#b3b3b3"))
        self.repeat_btn.setIcon(_icon("repeat1" if self.repeat == "one" else "repeat",
                                      "#b3b3b3" if self.repeat == "off" else "#1DB954"))
        self.repeat_btn.setToolTip(REPEAT[self.repeat])
        for b in (self.prev_btn, self.next_btn, self.play_btn, self.shuffle_btn, self.repeat_btn):
            b.setEnabled(bool(self.player))
