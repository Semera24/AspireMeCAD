"""Additional vector/preview exports: PNG, PDF, and EPS."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtCore import QMarginsF, QSizeF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPageLayout, QPageSize, QPainter, QPainterPath, QPdfWriter, QPen

from cnc_vector_studio.domain.models import PathRecord, VectorDocument
from cnc_vector_studio.exporting.svg_exporter import ExportError


def _draw_document(painter: QPainter, doc: VectorDocument) -> None:
    layer_map = {ly.layer_id: ly for ly in doc.layers}
    for rec in doc.paths:
        layer = layer_map.get(rec.layer_id)
        if layer is not None and not layer.export_enabled:
            continue
        qpath = QPainterPath()
        qpath.setFillRule(
            Qt.FillRule.OddEvenFill if rec.fill_rule == "evenodd" else Qt.FillRule.WindingFill
        )
        for sp in rec.subpaths:
            if not sp.segments:
                continue
            sx, sy = sp.segments[0].start
            qpath.moveTo(sx, sy)
            for seg in sp.segments:
                ex, ey = seg.end
                if seg.kind == "line":
                    qpath.lineTo(ex, ey)
                elif seg.kind == "quad" and seg.ctrl1 is not None:
                    qpath.quadTo(seg.ctrl1[0], seg.ctrl1[1], ex, ey)
                elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                    qpath.cubicTo(seg.ctrl1[0], seg.ctrl1[1], seg.ctrl2[0], seg.ctrl2[1], ex, ey)
            if sp.closed_explicitly:
                qpath.closeSubpath()

        has_fill = rec.fill and rec.fill != "none"
        has_stroke = rec.stroke and rec.stroke != "none"

        if has_fill:
            painter.setBrush(QBrush(QColor(rec.fill)))
        elif not has_stroke:
            painter.setBrush(QBrush(Qt.GlobalColor.black))
        else:
            painter.setBrush(QBrush(Qt.BrushStyle.NoBrush))

        if has_stroke:
            pen_color = QColor(rec.stroke)
            painter.setPen(QPen(pen_color, 1.2))
        else:
            painter.setPen(QPen(Qt.PenStyle.NoPen))
        painter.drawPath(qpath)


def export_png_atomic(doc: VectorDocument, dest_path: Path, max_edge_px: int = 2048) -> Path:
    """Export a clean white-backed PNG preview."""
    w, h = doc.canvas_width_px, doc.canvas_height_px
    if w <= 0 or h <= 0:
        raise ExportError("Invalid canvas dimensions.")
    scale = min(1.0, max_edge_px / max(w, h))
    out_w = max(1, int(round(w * scale)))
    out_h = max(1, int(round(h * scale)))

    img = QImage(out_w, out_h, QImage.Format.Format_RGBA8888)
    img.fill(Qt.GlobalColor.white)
    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    _draw_document(painter, doc)
    painter.end()

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.png")
    if not img.save(str(tmp_path), "PNG"):
        raise ExportError(f"Could not write PNG to '{dest_path}'.")
    os.replace(tmp_path, dest_path)
    return dest_path


def export_pdf_atomic(doc: VectorDocument, dest_path: Path) -> Path:
    """Export a physical-scale vector PDF using QPdfWriter."""
    w_mm = doc.physical_width_mm
    h_mm = doc.physical_height_mm
    if w_mm <= 0 or h_mm <= 0:
        raise ExportError("Invalid physical dimensions.")

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    writer = QPdfWriter(str(tmp_path))
    page_size = QPageSize(QSizeF(w_mm, h_mm), QPageSize.Unit.Millimeter)
    writer.setPageLayout(
        QPageLayout(page_size, QPageLayout.Orientation.Portrait, QMarginsF(0, 0, 0, 0))
    )
    writer.setResolution(300)

    painter = QPainter(writer)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    sx = writer.width() / float(doc.canvas_width_px)
    sy = writer.height() / float(doc.canvas_height_px)
    painter.scale(sx, sy)
    _draw_document(painter, doc)
    painter.end()

    os.replace(tmp_path, dest_path)
    return dest_path


def export_eps_atomic(doc: VectorDocument, dest_path: Path) -> Path:
    """Export a pure-PostScript vector EPS with exact physical BoundingBox in points."""
    pt_per_mm = 72.0 / 25.4
    w_pt = doc.physical_width_mm * pt_per_mm
    h_pt = doc.physical_height_mm * pt_per_mm
    scale_x = w_pt / float(doc.canvas_width_px)
    scale_y = h_pt / float(doc.canvas_height_px)
    ch = float(doc.canvas_height_px)

    lines = [
        "%!PS-Adobe-3.0 EPSF-3.0",
        f"%%BoundingBox: 0 0 {int(round(w_pt))} {int(round(h_pt))}",
        f"%%HiResBoundingBox: 0.000 0.000 {w_pt:.3f} {h_pt:.3f}",
        "%%Creator: CNC Vector Studio",
        "%%EndComments",
        "gsave",
    ]

    layer_map = {ly.layer_id: ly for ly in doc.layers}
    for rec in doc.paths:
        layer = layer_map.get(rec.layer_id)
        if layer is not None and not layer.export_enabled:
            continue
        color = QColor(rec.fill) if rec.fill and rec.fill != "none" else QColor("#000000")
        lines.append(f"{color.redF():.3f} {color.greenF():.3f} {color.blueF():.3f} setrgbcolor")
        lines.append("newpath")
        for sp in rec.subpaths:
            if not sp.segments:
                continue
            sx, sy = sp.segments[0].start
            lines.append(f"{sx * scale_x:.3f} {(ch - sy) * scale_y:.3f} moveto")
            for seg in sp.segments:
                ex, ey = seg.end
                px, py = ex * scale_x, (ch - ey) * scale_y
                if seg.kind == "line":
                    lines.append(f"{px:.3f} {py:.3f} lineto")
                elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                    c1x, c1y = seg.ctrl1[0] * scale_x, (ch - seg.ctrl1[1]) * scale_y
                    c2x, c2y = seg.ctrl2[0] * scale_x, (ch - seg.ctrl2[1]) * scale_y
                    lines.append(f"{c1x:.3f} {c1y:.3f} {c2x:.3f} {c2y:.3f} {px:.3f} {py:.3f} curveto")
                elif seg.kind == "quad" and seg.ctrl1 is not None:
                    # Promote quadratic to cubic
                    p0x, p0y = seg.start[0] * scale_x, (ch - seg.start[1]) * scale_y
                    qx, qy = seg.ctrl1[0] * scale_x, (ch - seg.ctrl1[1]) * scale_y
                    c1x = p0x + (2.0 / 3.0) * (qx - p0x)
                    c1y = p0y + (2.0 / 3.0) * (qy - p0y)
                    c2x = px + (2.0 / 3.0) * (qx - px)
                    c2y = py + (2.0 / 3.0) * (qy - py)
                    lines.append(f"{c1x:.3f} {c1y:.3f} {c2x:.3f} {c2y:.3f} {px:.3f} {py:.3f} curveto")
            if sp.closed_explicitly:
                lines.append("closepath")
        lines.append("eofill" if rec.fill_rule == "evenodd" else "fill")

    lines.extend(["grestore", "%%EOF"])
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    tmp_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp_path, dest_path)
    return dest_path

