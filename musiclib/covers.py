"""Turn a picture the user picked (file or Discord attachment) into a cover Jellyfin can show."""
from __future__ import annotations

MAX_SIDE = 2000
KEEP_FORMATS = {"jpeg": ".jpg", "png": ".png", "webp": ".webp"}      # stored exactly as given


def prepare_cover(data: bytes) -> tuple[bytes, str]:
    """(image bytes, extension). JPG, PNG and WebP up to 2000 px are kept as they are; anything bigger, in
    another format or stored sideways (phone photos) is converted. ValueError when it isn't a picture."""
    from PySide6.QtCore import QBuffer, QByteArray, QIODevice, Qt
    from PySide6.QtGui import QImageIOHandler, QImageReader
    src = QByteArray(data)
    buf = QBuffer(src)
    buf.open(QIODevice.ReadOnly)
    reader = QImageReader(buf)
    reader.setDecideFormatFromContent(True)
    reader.setAutoTransform(True)
    fmt = bytes(reader.format()).decode("ascii", "replace").lower()
    turned = reader.transformation() != QImageIOHandler.TransformationNone
    img = reader.read()
    if img.isNull():
        raise ValueError("That file could not be read as an image.")
    big = max(img.width(), img.height()) > MAX_SIDE
    if fmt in KEEP_FORMATS and not big and not turned:
        return data, KEEP_FORMATS[fmt]
    if big:
        img = img.scaled(MAX_SIDE, MAX_SIDE, Qt.KeepAspectRatio, Qt.SmoothTransformation)
    kind, ext = ("PNG", ".png") if img.hasAlphaChannel() else ("JPG", ".jpg")
    out = QByteArray()
    obuf = QBuffer(out)
    obuf.open(QIODevice.WriteOnly)
    if not img.save(obuf, kind, 90 if kind == "JPG" else -1):
        raise ValueError("That image could not be converted.")
    return bytes(out), ext
