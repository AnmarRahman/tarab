"""Smooth mouse-wheel scrolling: the list glides to where the wheel sent it instead of jumping."""
from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QAbstractItemView, QAbstractScrollArea, QApplication

LINE = 36          # pixels per wheel "line" (Windows' own setting is 3 lines a notch)
GLIDE = 0.055      # seconds: smaller is snappier


class SmoothScroll(QObject):
    """through=True: the area never scrolls itself, the page around it does."""

    def __init__(self, area: QAbstractScrollArea, through: bool = False):
        super().__init__(area)
        self.area, self.through = area, through
        area.smooth = self
        if isinstance(area, QAbstractItemView):
            area.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.pos = self.target = 0.0
        self._last = 0.0
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.PreciseTimer)
        self.timer.setInterval(8)
        self.timer.timeout.connect(self._step)
        area.viewport().installEventFilter(self)

    def eventFilter(self, obj, e):                                  # noqa: N802
        if e.type() != QEvent.Wheel:
            return False
        if self.through:
            return self._pass_on(e)
        dy = e.angleDelta().y()
        if not dy or not e.pixelDelta().isNull() or e.modifiers() != Qt.NoModifier:
            return False
        bar = self.area.verticalScrollBar()
        if not self.timer.isActive() or abs(bar.value() - self.pos) > 1:      # at rest, or the bar was dragged
            self.pos = self.target = float(bar.value())
        new = self.target - dy / 120 * QApplication.wheelScrollLines() * LINE
        new = min(max(new, bar.minimum()), bar.maximum())
        if new == self.target == bar.value():
            return self._pass_on(e)     # already at the end: let the page around it scroll
        self.target = new
        if not self.timer.isActive():
            self._last = time.perf_counter()
            self.timer.start()
        e.accept()
        return True

    def _pass_on(self, e) -> bool:
        w = self.area.parentWidget()
        while w is not None:
            outer = getattr(w, "smooth", None)
            if isinstance(outer, SmoothScroll):
                return outer.eventFilter(w.viewport(), e)
            w = w.parentWidget()
        e.accept()
        return True

    def _step(self):
        bar = self.area.verticalScrollBar()
        if abs(bar.value() - self.pos) > 1:         # moved by something else meanwhile: leave it there
            self.timer.stop()
            return
        now = time.perf_counter()
        self.pos += (self.target - self.pos) * (1 - math.exp(-(now - self._last) / GLIDE))
        self._last = now
        if abs(self.target - self.pos) < 0.5:
            self.pos = self.target
            self.timer.stop()
        bar.setValue(round(self.pos))
        self.pos = min(max(self.pos, bar.minimum()), bar.maximum())     # the list may have got shorter
