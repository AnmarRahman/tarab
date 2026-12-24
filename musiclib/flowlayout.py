"""A layout that puts widgets in a row and wraps them onto the next line when the window is narrow.

Drop-in for a QHBoxLayout row of buttons: addStretch()/addSpacing() are accepted (and ignored), and
widgets added with a stretch factor simply take their normal size.
"""
from __future__ import annotations

from PySide6.QtCore import QPoint, QRect, QSize, Qt
from PySide6.QtWidgets import QLayout, QSizePolicy, QWidgetItem


class FlowLayout(QLayout):
    def __init__(self, parent=None, spacing: int = 8):
        super().__init__(parent)
        self._items: list = []
        self._spacing = spacing
        self.setContentsMargins(0, 0, 0, 0)

    # QHBoxLayout-compatible helpers ------------------------------------------
    def addWidget(self, w, stretch: int = 0, alignment=None):   # noqa: N802 (Qt naming)
        super().addWidget(w)

    def addStretch(self, stretch: int = 0):                       # noqa: N802
        pass

    def addSpacing(self, size: int):                              # noqa: N802
        pass

    def setSpacing(self, s: int):                                  # noqa: N802
        self._spacing = s

    def spacing(self) -> int:
        return self._spacing

    # QLayout -------------------------------------------------------------------
    def addItem(self, item):                                       # noqa: N802
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, i):                                           # noqa: N802
        return self._items[i] if 0 <= i < len(self._items) else None

    def takeAt(self, i):                                           # noqa: N802
        return self._items.pop(i) if 0 <= i < len(self._items) else None

    def expandingDirections(self):                                 # noqa: N802
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:                           # noqa: N802
        return True

    def heightForWidth(self, width: int) -> int:                   # noqa: N802
        return self._do_layout(QRect(0, 0, width, 0), test=True)

    def setGeometry(self, rect):                                   # noqa: N802
        super().setGeometry(rect)
        self._do_layout(rect, test=False)

    def sizeHint(self) -> QSize:                                   # noqa: N802
        w = sum(i.sizeHint().width() for i in self._visible()) + self._spacing * max(0, len(self._visible()) - 1)
        h = max((i.sizeHint().height() for i in self._visible()), default=0)
        m = self.contentsMargins()
        return QSize(w + m.left() + m.right(), h + m.top() + m.bottom())

    def minimumSize(self) -> QSize:                                # noqa: N802
        size = QSize()
        for i in self._visible():
            size = size.expandedTo(i.minimumSize())
        m = self.contentsMargins()
        return size + QSize(m.left() + m.right(), m.top() + m.bottom())

    def _visible(self):
        return [i for i in self._items if not (i.widget() and i.widget().isHidden())]

    def _do_layout(self, rect: QRect, test: bool) -> int:
        m = self.contentsMargins()
        r = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x, y, line_h = r.x(), r.y(), 0
        line = []

        def place():                    # the things in a row share its middle, whatever their height
            for it, ix, w_, h_ in line:
                if not test:
                    it.setGeometry(QRect(QPoint(ix, y + (line_h - h_) // 2), QSize(w_, h_)))
            line.clear()
        for item in self._visible():
            hint = item.sizeHint()
            w = min(hint.width(), max(r.width(), 1))
            nx = x + w + self._spacing
            if nx - self._spacing > r.right() + 1 and line_h > 0:
                place()
                x = r.x()
                y = y + line_h + self._spacing
                nx = x + w + self._spacing
                line_h = 0
            line.append((item, x, w, hint.height()))
            x = nx
            line_h = max(line_h, hint.height())
        place()
        return y + line_h - rect.y() + m.bottom()
