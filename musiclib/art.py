"""Album art for the window: small, shared, and loaded in the background.

Each different cover is kept once as a small JPEG (about 25 KB instead of 350 KB as a bitmap), however many
songs have it. Track lists never read files while drawing: they ask for a cover, draw a placeholder, and are
told when it's there. Reading can be slow when the music is on another PC.
"""
from __future__ import annotations

import gc
import hashlib
import os
import sys
import threading
import time
from collections import OrderedDict

from PySide6.QtCore import QBuffer, QCoreApplication, QObject, Qt, Signal
from PySide6.QtGui import QImage, QPixmap, QPixmapCache

from .util import long_path, norm_path

SIZE = 300
MAX_THUMBS = 300        # row-sized pictures ready to draw
MAX_WAITING = 80        # rows that scrolled past long ago aren't worth loading any more

_KEY: dict[str, str | None] = {}         # song -> which cover it has (None: no cover)
_JPEG: dict[str, bytes] = {}             # cover -> small JPEG
_THUMBS: OrderedDict[tuple[str, int], QPixmap] = OrderedDict()


def art_key(path: str) -> str | None:
    """Which cover a song has (songs with the same cover share a key). Reads the file the first time."""
    k = norm_path(path)
    if k not in _KEY:
        key = None
        try:
            from .tags import read_cover
            data = read_cover(path)
            if data:
                key = hashlib.md5(data).hexdigest()
                if key not in _JPEG:
                    small = _shrink(data)
                    if small:
                        _JPEG[key] = small
                    else:
                        key = None
        except Exception:
            key = None
        _KEY[k] = key
    return _KEY[k]


def _shrink(data: bytes) -> bytes | None:
    img = QImage.fromData(data)
    if img.isNull():
        return None
    if min(img.width(), img.height()) > SIZE:
        img = img.scaled(SIZE, SIZE, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
    return to_jpeg(img) or None


_FILES: dict[str, tuple[tuple, bytes | None]] = {}      # cover picture file -> (size and date, small JPEG)


def file_jpeg(path: str) -> bytes | None:
    """A cover picture file as a small JPEG; only read again when the file changed."""
    try:
        st = os.stat(long_path(path))
        sig = (st.st_size, st.st_mtime_ns)
        old = _FILES.get(path)
        if old is None or old[0] != sig:
            with open(long_path(path), "rb") as f:
                old = _FILES[path] = (sig, _shrink(f.read()))
        return old[1]
    except OSError:
        return None


def to_jpeg(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QBuffer.WriteOnly)
    img.save(buf, "JPG", 90)
    return bytes(buf.data())


def song_art(path: str) -> QImage | None:
    """The album art embedded in a song file (reads the file the first time)."""
    key = art_key(path)
    return QImage.fromData(_JPEG[key]) if key else None


def thumb(path: str, size: int) -> QPixmap | None:
    """A row-sized cover if it's loaded; otherwise None, and LOADER.ready fires when it is."""
    k = norm_path(path)
    if k not in _KEY:
        LOADER.want(path)
        return None
    key = _KEY[k]
    if key is None:
        return None
    pm = _THUMBS.get((key, size))
    if pm is None:
        pm = QPixmap.fromImage(QImage.fromData(_JPEG[key]).scaled(
            size, size, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation))
        _THUMBS[(key, size)] = pm
        while len(_THUMBS) > MAX_THUMBS:
            _THUMBS.popitem(last=False)
    else:
        _THUMBS.move_to_end((key, size))
    return pm


class _Loader(QObject):
    ready = Signal(str)             # normalised path of a song whose cover is now known

    def __init__(self):
        super().__init__()
        self._cond = threading.Condition()
        self._waiting: OrderedDict[str, str] = OrderedDict()
        self._busy: set[str] = set()
        self._held = 0
        self._stop = False
        self._threads: list[threading.Thread] = []

    def want(self, path: str):
        k = norm_path(path)
        with self._cond:
            if self._stop or k in self._busy:
                return
            self._waiting[k] = path
            self._waiting.move_to_end(k)            # newest first: what's on screen now
            while len(self._waiting) > MAX_WAITING:
                self._waiting.popitem(last=False)
            if not self._threads:
                app = QCoreApplication.instance()
                if app:
                    app.aboutToQuit.connect(self.stop)
                for _ in range(3):
                    t = threading.Thread(target=self._run, daemon=True)
                    self._threads.append(t)
                    t.start()
            self._cond.notify()

    def _run(self):
        while True:
            with self._cond:
                while not self._stop and (self._held or not self._waiting):
                    self._cond.wait()
                if self._stop:
                    return
                k, path = self._waiting.popitem(last=True)
                self._busy.add(k)
            try:
                art_key(path)
            finally:
                with self._cond:
                    self._busy.discard(k)
                    self._cond.notify_all()
            if not self._stop:
                self.ready.emit(k)

    def hold(self, timeout: float = 5.0):
        """Before files are moved: Windows won't move a file that's being read. Pair with resume()."""
        end = time.monotonic() + timeout
        with self._cond:
            self._held += 1
            while self._busy and time.monotonic() < end:
                self._cond.wait(max(0.01, end - time.monotonic()))

    def resume(self):
        with self._cond:
            self._held = max(0, self._held - 1)
            self._cond.notify_all()

    def stop(self):
        with self._cond:
            self._stop = True
            self._cond.notify_all()
        for t in self._threads:
            t.join(2)


LOADER = _Loader()


def free_memory():
    """Drop what can be redrawn, and hand memory that isn't in use back to Windows."""
    _THUMBS.clear()
    QPixmapCache.clear()
    gc.collect()
    if sys.platform == "win32":
        import ctypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.GetCurrentProcess.restype = ctypes.c_void_p
        k.SetProcessWorkingSetSize.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_size_t]
        k.SetProcessWorkingSetSize(k.GetCurrentProcess(), ctypes.c_size_t(-1).value, ctypes.c_size_t(-1).value)
