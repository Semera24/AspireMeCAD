"""Original QPainter Vector Icon Generator for CNC Vector Studio Design & Toolpaths Palettes.

Draws crisp, clean, high-DPI geometric icons on demand (zero copied third-party artwork).
"""
from __future__ import annotations

import math
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap


def make_studio_icon(kind: str, size: int = 28, dark_fg: bool = True) -> QIcon:
    """Return a crisp, original QIcon for a Design or Toolpaths studio tool."""
    pm = QPixmap(size, size)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    fg = QColor("#1e293b") if dark_fg else QColor("#e2e8f0")
    accent = QColor("#0284c7")
    warm = QColor("#b45309")
    teal = QColor("#0f766e")
    fill_soft = QColor(2, 132, 199, 38)
    warm_soft = QColor(180, 83, 9, 45)

    pen = QPen(fg, 1.7)
    pen_acc = QPen(accent, 1.8)
    pen_warm = QPen(warm, 1.8)
    s = float(size)
    m = 4.5

    # ---- DESIGN: CREATE VECTORS ----
    if kind == "vec_circle":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawEllipse(QRectF(m, m, s - 2 * m, s - 2 * m))
    elif kind == "vec_ellipse":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawEllipse(QRectF(3.5, 7.0, s - 7.0, s - 14.0))
    elif kind == "vec_rect":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRect(QRectF(m, m + 2, s - 2 * m, s - 2 * m - 4))
    elif kind == "vec_round_rect":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRoundedRect(QRectF(m, m + 2, s - 2 * m, s - 2 * m - 4), 5.0, 5.0)
    elif kind == "vec_diamond":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        cx, cy = s * 0.5, s * 0.5
        path = QPainterPath()
        path.moveTo(cx, m)
        path.lineTo(s - m, cy)
        path.lineTo(cx, s - m)
        path.lineTo(m, cy)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "vec_slot":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRoundedRect(QRectF(3.5, 8.5, s - 7.0, s - 17.0), 5.5, 5.5)

    # ---- DESIGN: EDIT & TRANSFORM ----
    elif kind == "edit_nodes":
        p.setPen(pen)
        path = QPainterPath()
        path.moveTo(4, s - 6)
        path.cubicTo(8, 5, s - 8, 5, s - 4, s - 6)
        p.drawPath(path)
        p.setPen(QPen(QColor("#ffffff"), 1.0))
        p.setBrush(accent)
        for pt in [(4, s - 6), (s * 0.5, 9), (s - 4, s - 6)]:
            p.drawRect(QRectF(pt[0] - 2.5, pt[1] - 2.5, 5, 5))
    elif kind == "edit_sculpt":
        p.setPen(pen_warm)
        p.setBrush(warm_soft)
        p.drawEllipse(QRectF(5, 5, s - 10, s - 10))
        p.setPen(pen)
        p.drawLine(QPointF(s * 0.5, 3), QPointF(s * 0.5, s - 3))
        p.drawLine(QPointF(3, s * 0.5), QPointF(s - 3, s * 0.5))
    elif kind == "edit_simplify":
        p.setPen(pen_acc)
        p.drawLine(QPointF(4, s - 6), QPointF(s * 0.5, 6))
        p.drawLine(QPointF(s * 0.5, 6), QPointF(s - 4, s - 6))
        p.setBrush(accent)
        p.drawEllipse(QPointF(s * 0.5, 6), 2.5, 2.5)
    elif kind == "edit_fit_canvas":
        p.setPen(QPen(fg, 1.3, Qt.PenStyle.DashLine))
        p.drawRect(QRectF(3.5, 3.5, s - 7, s - 7))
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRect(QRectF(7.5, 7.5, s - 15, s - 15))
    elif kind == "edit_trace":
        p.setPen(pen)
        p.drawRect(QRectF(4, 4, s - 8, s - 8))
        p.setPen(pen_acc)
        p.drawEllipse(QPointF(10, 10), 2.5, 2.5)
        p.drawLine(QPointF(6, s - 7), QPointF(13, 14))
        p.drawLine(QPointF(13, 14), QPointF(s - 6, s - 7))
    elif kind == "edit_review":
        p.setPen(pen_acc)
        p.drawEllipse(QRectF(4.5, 4.5, 13, 13))
        p.drawLine(QPointF(15.5, 15.5), QPointF(s - 4, s - 4))

    # ---- DESIGN: 3D MODELING ----
    elif kind == "mod_round_shape":
        p.setPen(QPen(teal, 1.8))
        p.setBrush(QColor(15, 118, 110, 55))
        p.drawChord(QRectF(4, 7, s - 8, s - 6), 0, 180 * 16)
        p.drawLine(QPointF(4, s - 7), QPointF(s - 4, s - 7))
    elif kind == "mod_3d_sculpt":
        p.setPen(pen_warm)
        p.setBrush(warm_soft)
        path = QPainterPath()
        path.moveTo(4, s - 6)
        path.quadTo(s * 0.5, 4, s - 4, s - 6)
        p.drawPath(path)
        p.setPen(pen_acc)
        p.drawLine(QPointF(s * 0.5, 4), QPointF(s * 0.5 + 5, 10))
    elif kind == "mod_depth_map":
        for i, col in enumerate([QColor("#94a3b8"), QColor("#64748b"), QColor("#0284c7")]):
            p.setPen(QPen(col, 1.6))
            inset = 4.0 + i * 3.2
            p.drawRoundedRect(QRectF(inset, inset, s - 2 * inset, s - 2 * inset), 3, 3)
    elif kind == "mod_two_sided":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRect(QRectF(4, 6, s - 8, 6))
        p.setPen(pen_warm)
        p.setBrush(warm_soft)
        p.drawRect(QRectF(4, s - 12, s - 8, 6))

    # ---- TOOLPATHS OPERATIONS ----
    elif kind == "op_dowel_drill":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        for px, py in [(8, 8), (s - 8, 8), (8, s - 8), (s - 8, s - 8)]:
            p.drawEllipse(QPointF(px, py), 3.0, 3.0)
    elif kind == "op_3d_roughing":
        p.setPen(pen_warm)
        for y in (7, 13, 19, 23):
            p.drawLine(QPointF(4, y), QPointF(s - 4, y))
        p.setPen(QPen(fg, 1.5))
        p.drawRect(QRectF(4, 4, s - 8, s - 8))
    elif kind == "op_3d_finishing":
        p.setPen(pen_acc)
        for i in range(5):
            y = 6.0 + i * 4.0
            path = QPainterPath()
            path.moveTo(4, y)
            path.quadTo(s * 0.5, y - 3.0, s - 4, y)
            p.drawPath(path)
    elif kind == "op_3d_rest_machining":
        p.setPen(QPen(teal, 1.8))
        p.drawLine(QPointF(5, s - 6), QPointF(s * 0.5, 6))
        p.drawLine(QPointF(s * 0.5, 6), QPointF(s - 5, s - 6))
        p.setBrush(teal)
        p.drawEllipse(QPointF(s * 0.5, 16), 3.0, 3.0)
    elif kind == "op_2d_inside_cut":
        p.setPen(pen)
        p.drawRect(QRectF(4, 4, s - 8, s - 8))
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawEllipse(QRectF(8.5, 8.5, s - 17, s - 17))
    elif kind == "op_2d_outside_tabs":
        p.setPen(pen_acc)
        p.drawRect(QRectF(5, 5, s - 10, s - 10))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(warm)
        for tx, ty in [(s * 0.5 - 2.5, 3.5), (s * 0.5 - 2.5, s - 6.5), (3.5, s * 0.5 - 2.5), (s - 6.5, s * 0.5 - 2.5)]:
            p.drawRect(QRectF(tx, ty, 5.0, 3.0))
    elif kind == "op_2d_pocket":
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRect(QRectF(4.5, 4.5, s - 9, s - 9))
        p.setPen(QPen(accent, 1.2))
        p.drawRect(QRectF(8.5, 8.5, s - 17, s - 17))
    elif kind == "op_2d_engrave":
        p.setPen(pen_warm)
        p.drawLine(QPointF(5, 6), QPointF(s * 0.5, s - 5))
        p.drawLine(QPointF(s - 5, 6), QPointF(s * 0.5, s - 5))
    elif kind == "op_prism_carving":
        p.setPen(pen_warm)
        p.setBrush(warm_soft)
        path = QPainterPath()
        path.moveTo(4, s - 6)
        path.lineTo(s * 0.5, 5)
        path.lineTo(s - 4, s - 6)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "tool_db":
        p.setPen(pen)
        p.setBrush(QColor("#94a3b8"))
        p.drawRect(QRectF(s * 0.5 - 3.5, 3.5, 7.0, 8.0))
        p.setPen(pen_acc)
        p.setBrush(fill_soft)
        p.drawRect(QRectF(s * 0.5 - 3.5, 11.5, 7.0, 12.0))
    elif kind == "sim_volumetric":
        p.setPen(QPen(teal, 1.8))
        p.setBrush(QColor(15, 118, 110, 48))
        path = QPainterPath()
        path.moveTo(8, 5)
        path.lineTo(s - 5, s * 0.5)
        path.lineTo(8, s - 5)
        path.closeSubpath()
        p.drawPath(path)
    elif kind == "export_tap":
        p.setPen(pen_acc)
        p.drawRect(QRectF(5, 4, s - 10, s - 8))
        p.drawLine(QPointF(s * 0.5, 8), QPointF(s * 0.5, s - 8))
        p.drawLine(QPointF(s * 0.5 - 4, s - 12), QPointF(s * 0.5, s - 8))
        p.drawLine(QPointF(s * 0.5 + 4, s - 12), QPointF(s * 0.5, s - 8))
    else:
        p.setPen(pen_acc)
        p.drawRect(QRectF(m, m, s - 2 * m, s - 2 * m))

    p.end()
    return QIcon(pm)

