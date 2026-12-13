"""Draws the app logo with Qt and writes musiclib/assets/icon.png and icon.ico.

Run once after changing the design:  python tools/make_icon.py
The .ico holds PNG images at 16-256 px (Windows Vista and later read PNG-in-ICO).
"""
import os
import struct
import sys

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QGuiApplication, QImage, QLinearGradient, QPainter, QPainterPath, QPen

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "musiclib", "assets")
SIZES = [16, 24, 32, 48, 64, 128, 256]


def draw(size: int) -> QImage:
    img = QImage(size, size, QImage.Format_ARGB32)
    img.fill(Qt.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.Antialiasing)
    p.scale(size / 256, size / 256)

    # rounded tile, deep teal to indigo
    g = QLinearGradient(0, 0, 256, 256)
    g.setColorAt(0, QColor("#12b3a8"))
    g.setColorAt(1, QColor("#3b2a8f"))
    p.setPen(Qt.NoPen)
    p.setBrush(QBrush(g))
    p.drawRoundedRect(QRectF(8, 8, 240, 240), 54, 54)

    # beamed pair of notes in white
    white = QColor("#ffffff")
    p.setBrush(white)
    for cx, cy in ((86, 184), (170, 164)):
        p.save()
        p.translate(cx, cy)
        p.rotate(-22)
        p.drawEllipse(QRectF(-30, -21, 60, 42))
        p.restore()
    stem = 15
    p.drawRect(QRectF(101, 66, stem, 116))
    p.drawRect(QRectF(185, 46, stem, 116))
    beam = QPainterPath()
    beam.moveTo(101, 66); beam.lineTo(200, 46); beam.lineTo(200, 80); beam.lineTo(101, 100)
    beam.closeSubpath()
    p.drawPath(beam)

    # small gold sparkle: "tidy"
    if size >= 24:
        gold = QColor("#ffd166")
        p.setBrush(gold)
        sp = QPainterPath()
        cx, cy, r, w = 58, 70, 30, 7
        sp.moveTo(cx, cy - r)
        sp.quadTo(cx + w, cy - w, cx + r, cy)
        sp.quadTo(cx + w, cy + w, cx, cy + r)
        sp.quadTo(cx - w, cy + w, cx - r, cy)
        sp.quadTo(cx - w, cy - w, cx, cy - r)
        p.drawPath(sp)
    p.end()
    return img


def png_bytes(img: QImage) -> bytes:
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QIODevice.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def main():
    QGuiApplication(sys.argv)
    os.makedirs(OUT, exist_ok=True)
    pngs = [(s, png_bytes(draw(s))) for s in SIZES]
    draw(256).save(os.path.join(OUT, "icon.png"))
    header = struct.pack("<HHH", 0, 1, len(pngs))
    offset = 6 + 16 * len(pngs)
    entries, data = b"", b""
    for s, b in pngs:
        dim = 0 if s >= 256 else s
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(b), offset + len(data))
        data += b
    with open(os.path.join(OUT, "icon.ico"), "wb") as f:
        f.write(header + entries + data)
    print("wrote", os.path.normpath(OUT))


if __name__ == "__main__":
    main()
