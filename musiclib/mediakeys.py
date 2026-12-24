"""Media keys and Windows' own media controls (the volume pop-up, lock screen, headset buttons).

Windows sends the keys to whichever app played last, so Tarab doesn't take them away from other players.
Spoken to directly (Windows.Media.SystemMediaTransportControls) so no extra packages are needed.
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import POINTER, byref, c_int, c_int64, c_uint32, c_ulong, c_void_p, c_wchar_p

from PySide6.QtCore import QObject, Signal

PLAY, PAUSE, STOP, NEXT, PREVIOUS = 0, 1, 2, 6, 7
STOPPED, PLAYING, PAUSED = 2, 3, 4


class _GUID(ctypes.Structure):
    _fields_ = [("raw", ctypes.c_ubyte * 16)]

    def __init__(self, text: str):
        import uuid
        super().__init__((ctypes.c_ubyte * 16)(*uuid.UUID(text).bytes_le))


def _call(obj: c_void_p, slot: int, *args):
    """Call method number `slot` of a COM object. args: (type, value) pairs."""
    table = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
    fn = ctypes.WINFUNCTYPE(ctypes.c_long, c_void_p, *[t for t, _ in args])(table[slot])
    hr = fn(obj, *[v for _, v in args])
    if hr < 0:
        raise OSError(f"media controls: 0x{hr & 0xffffffff:08x} (method {slot})")


def _get(obj, slot) -> c_void_p:
    out = c_void_p()
    _call(obj, slot, (c_void_p, byref(out)))
    return out


def _query(obj, iid: str) -> c_void_p:
    out = c_void_p()
    _call(obj, 0, (c_void_p, byref(_GUID(iid))), (c_void_p, byref(out)))
    return out


def _release(obj):
    if obj:
        table = ctypes.cast(obj, POINTER(POINTER(c_void_p)))[0]
        ctypes.WINFUNCTYPE(c_ulong, c_void_p)(table[2])(obj)


_HANDLER = "0557e996-7b23-5bae-aa81-ea0d671143a4"      # TypedEventHandler<controls, ButtonPressedEventArgs>
_KNOWN = {bytes(_GUID(i).raw) for i in ("00000000-0000-0000-c000-000000000046",      # IUnknown
                                        "94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90",      # IAgileObject
                                        _HANDLER)}


class MediaKeys(QObject):
    pressed = Signal(int)

    def __init__(self, window_id: int, parent=None):
        """Raises OSError where Windows doesn't offer this."""
        super().__init__(parent)
        if sys.platform != "win32":
            raise OSError("Windows only")
        self._ro = ctypes.WinDLL("combase")
        self._ro.WindowsCreateString.argtypes = [c_wchar_p, c_uint32, POINTER(c_void_p)]
        self._ro.WindowsDeleteString.argtypes = [c_void_p]
        self._ro.RoGetActivationFactory.argtypes = [c_void_p, c_void_p, POINTER(c_void_p)]
        name = self._string("Windows.Media.SystemMediaTransportControls")
        factory = c_void_p()
        try:
            hr = self._ro.RoGetActivationFactory(name, byref(_GUID("ddb0472d-c911-4a1f-86d9-dc3d71a95f5a")),
                                                 byref(factory))
        finally:
            self._ro.WindowsDeleteString(name)
        if hr < 0:
            raise OSError(f"media controls: 0x{hr & 0xffffffff:08x}")
        self._ctl = c_void_p()
        try:
            _call(factory, 6, (c_void_p, window_id), (c_void_p, byref(_GUID("99fa3ff4-1742-42a6-902e-087d41f965ec"))),
                  (c_void_p, byref(self._ctl)))
        finally:
            _release(factory)
        self._handler = self._make_handler()
        token = c_int64()
        _call(self._ctl, 32, (c_void_p, ctypes.addressof(self._handler)), (c_void_p, byref(token)))
        for slot in (13, 17, 25, 27):               # play, pause, previous, next
            _call(self._ctl, slot, (ctypes.c_ubyte, 1))
        _call(self._ctl, 11, (ctypes.c_ubyte, 0))   # off until there's a song

    def _string(self, text: str) -> c_void_p:
        h = c_void_p()
        self._ro.WindowsCreateString(text, len(text.encode("utf-16-le")) // 2, byref(h))
        return h

    def _make_handler(self):
        """A tiny COM object Windows calls (on its own thread) when a button is pressed."""
        def query(this, iid, out):
            if ctypes.string_at(iid, 16) in _KNOWN:
                ctypes.cast(out, POINTER(c_void_p))[0] = this
                return 0
            ctypes.cast(out, POINTER(c_void_p))[0] = None
            return -2147467262                      # E_NOINTERFACE

        def invoke(_this, _sender, args):
            try:
                button = c_int()
                _call(c_void_p(args), 6, (c_void_p, byref(button)))
                self.pressed.emit(button.value)     # queued to the window's thread by Qt
            except Exception:
                pass
            return 0
        F = ctypes.WINFUNCTYPE
        self._fns = (F(ctypes.c_long, c_void_p, c_void_p, c_void_p)(query),
                     F(c_ulong, c_void_p)(lambda _t: 1), F(c_ulong, c_void_p)(lambda _t: 1),    # lives as long as Tarab
                     F(ctypes.c_long, c_void_p, c_void_p, c_void_p)(invoke))
        self._table = (c_void_p * 4)(*[ctypes.cast(f, c_void_p) for f in self._fns])
        return c_void_p(ctypes.addressof(self._table))

    def show(self, title: str, artist: str, status: int):
        """What Windows shows, and whether it's playing. An empty title: nothing is loaded."""
        _call(self._ctl, 11, (ctypes.c_ubyte, 1 if title else 0))
        _call(self._ctl, 7, (c_int, status))
        upd = _get(self._ctl, 8)
        music = c_void_p()
        try:
            _call(upd, 7, (c_int, 1))               # music
            music = _get(upd, 12)
            for slot, text in ((7, title), (11, artist)):
                h = self._string(text)
                try:
                    _call(music, slot, (c_void_p, h))
                finally:
                    self._ro.WindowsDeleteString(h)
            _call(upd, 17)
        finally:
            _release(music); _release(upd)

    def close(self):
        try:
            _call(self._ctl, 11, (ctypes.c_ubyte, 0))
        except OSError:
            pass
