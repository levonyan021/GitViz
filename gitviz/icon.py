"""Application icon, drawn in code (no image assets needed)."""
from __future__ import annotations

import struct

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush, QColor, QIcon, QImage, QLinearGradient, QPainter, QPainterPath, QPen, QPixmap,
)

SIZES = (16, 24, 32, 48, 64, 128, 256)


def render(size: int) -> QImage:
    img = QImage(size, size, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    S = float(size)

    # background tile with diagonal gradient
    pad = S * 0.04
    tile = QRectF(pad, pad, S - 2 * pad, S - 2 * pad)
    grad = QLinearGradient(tile.topLeft(), tile.bottomRight())
    grad.setColorAt(0.0, QColor("#16233f"))
    grad.setColorAt(1.0, QColor("#47307f"))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QBrush(grad))
    p.drawRoundedRect(tile, S * 0.22, S * 0.22)

    # soft highlight on the upper edge
    hl = QLinearGradient(tile.topLeft(), QPointF(tile.left(), tile.top() + tile.height() * 0.5))
    hl.setColorAt(0.0, QColor(255, 255, 255, 38))
    hl.setColorAt(1.0, QColor(255, 255, 255, 0))
    p.setBrush(QBrush(hl))
    p.drawRoundedRect(tile, S * 0.22, S * 0.22)

    def pt(x: float, y: float) -> QPointF:
        return QPointF(S * x, S * y)

    line_w = S * 0.075
    # main trunk
    pen = QPen(QColor("#4fc3f7"), line_w)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawLine(pt(0.34, 0.24), pt(0.34, 0.76))

    # side branch: leaves the trunk at the bottom and merges back at the top
    path = QPainterPath(pt(0.34, 0.76))
    path.cubicTo(pt(0.34, 0.62), pt(0.68, 0.66), pt(0.68, 0.52))
    path.lineTo(pt(0.68, 0.46))
    path.cubicTo(pt(0.68, 0.30), pt(0.34, 0.40), pt(0.34, 0.24))
    pen2 = QPen(QColor("#81c784"), line_w)
    pen2.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(pen2)
    p.drawPath(path)

    # commit nodes
    ring = QPen(QColor("#0f1730"), S * 0.03)
    r = S * 0.082
    for (x, y, color) in ((0.34, 0.24, "#4fc3f7"), (0.34, 0.50, "#4fc3f7"),
                          (0.34, 0.76, "#4fc3f7"), (0.68, 0.49, "#ffb74d")):
        p.setPen(ring)
        p.setBrush(QColor(color))
        p.drawEllipse(pt(x, y), r, r)
    # white core on the HEAD (top) commit
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ffffff"))
    p.drawEllipse(pt(0.34, 0.24), r * 0.42, r * 0.42)
    p.end()
    return img


def app_icon() -> QIcon:
    icon = QIcon()
    for s in SIZES:
        icon.addPixmap(QPixmap.fromImage(render(s)))
    return icon


def write_ico(path: str) -> None:
    """Write a multi-size .ico (PNG-compressed entries, supported since Windows Vista)."""
    entries = []
    for s in SIZES:
        ba = QByteArray()
        buf = QBuffer(ba)
        buf.open(QIODevice.OpenModeFlag.WriteOnly)
        render(s).save(buf, "PNG")
        entries.append((s, bytes(ba)))
    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    directory, blobs = b"", b""
    for s, data in entries:
        dim = 0 if s >= 256 else s
        directory += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(data), offset + len(blobs))
        blobs += data
    with open(path, "wb") as fh:
        fh.write(header + directory + blobs)
