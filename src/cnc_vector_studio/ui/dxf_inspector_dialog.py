"""Read-Only DXF Inspector & Active Project Comparison Window.

Inspects any exported `.dxf` file in a separate read-only window without modifying
the active project, its selection, undo/redo history, or saved files.
"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Any

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFileDialog,
    QGraphicsPathItem,
    QGraphicsScene,
    QGraphicsView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from cnc_vector_studio.geometry.dxf_parser import load_dxf_file

_INSUNITS_LABELS = {
    0: "Unitless ($INSUNITS = 0)",
    1: "Inches ($INSUNITS = 1)",
    2: "Feet ($INSUNITS = 2)",
    4: "Millimeters ($INSUNITS = 4)",
    5: "Centimeters ($INSUNITS = 5)",
    6: "Meters ($INSUNITS = 6)",
}


class _DxfGraphicsView(QGraphicsView):
    """Interactive zoom/pan read-only vector view."""

    def __init__(self, scene: QGraphicsScene, parent: QWidget | None = None) -> None:
        super().__init__(scene, parent)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setBackgroundBrush(QBrush(QColor("#0f172a")))

    def wheelEvent(self, event: Any) -> None:
        factor = 1.18 if event.angleDelta().y() > 0 else (1.0 / 1.18)
        self.scale(factor, factor)


def _subpath_to_qpainter_path(sp: Any, mm_per_px: float) -> tuple[QPainterPath, bool, QRectF]:
    path = QPainterPath()
    segs = getattr(sp, "segments", None) or ()
    if not segs:
        return path, False, QRectF()
    x0 = float(segs[0].start[0]) * mm_per_px
    y0 = float(segs[0].start[1]) * mm_per_px
    path.moveTo(x0, y0)
    for seg in segs:
        kind = getattr(seg, "kind", "line")
        ex, ey = float(seg.end[0]) * mm_per_px, float(seg.end[1]) * mm_per_px
        if kind == "quadratic" and getattr(seg, "ctrl1", None) is not None:
            cx, cy = float(seg.ctrl1[0]) * mm_per_px, float(seg.ctrl1[1]) * mm_per_px
            path.quadTo(cx, cy, ex, ey)
        elif kind == "cubic" and getattr(seg, "ctrl1", None) is not None and getattr(seg, "ctrl2", None) is not None:
            c1x, c1y = float(seg.ctrl1[0]) * mm_per_px, float(seg.ctrl1[1]) * mm_per_px
            c2x, c2y = float(seg.ctrl2[0]) * mm_per_px, float(seg.ctrl2[1]) * mm_per_px
            path.cubicTo(c1x, c1y, c2x, c2y, ex, ey)
        else:
            path.lineTo(ex, ey)
    gap_mm = math.hypot(
        float(segs[0].start[0]) - float(segs[-1].end[0]),
        float(segs[0].start[1]) - float(segs[-1].end[1]),
    ) * mm_per_px
    is_closed = bool(getattr(sp, "closed", getattr(sp, "is_closed", False))) or (gap_mm <= 0.05)
    if is_closed:
        path.closeSubpath()
    return path, is_closed, path.boundingRect()


class DxfInspectorDialog(QDialog):
    """Separate read-only DXF inspection & active-project comparison window."""

    def __init__(
        self,
        dxf_path: Path,
        *,
        active_doc: Any = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._dxf_path = Path(dxf_path)
        self._active_doc = active_doc
        self.setWindowTitle(f"DXF Inspector (Read-Only) — {self._dxf_path.name}")
        self.resize(1040, 700)

        self._dxf_items: list[QGraphicsPathItem] = []
        self._overlay_items: list[QGraphicsPathItem] = []
        self._contour_rects: list[QRectF] = []

        vl = QVBoxLayout(self)
        vl.setSpacing(8)

        # Top toolbar
        top = QHBoxLayout()
        self.btn_open_other = QPushButton("Open Another DXF…")
        self.btn_open_other.clicked.connect(self._on_open_other)
        self.btn_fit = QPushButton("Fit")
        self.btn_zin = QPushButton("Zoom +")
        self.btn_zout = QPushButton("Zoom −")
        self.chk_overlay = QCheckBox("Overlay Active Project (Gold Dashed)")
        self.chk_overlay.setChecked(active_doc is not None)
        self.chk_overlay.setEnabled(active_doc is not None)
        self.chk_overlay.toggled.connect(self._on_toggle_overlay)
        top.addWidget(self.btn_open_other)
        top.addWidget(self.btn_fit)
        top.addWidget(self.btn_zin)
        top.addWidget(self.btn_zout)
        top.addWidget(self.chk_overlay)
        top.addStretch(1)
        vl.addLayout(top)

        # Summary & Comparison banner
        self.lbl_summary = QLabel("")
        self.lbl_summary.setWordWrap(True)
        self.lbl_summary.setStyleSheet(
            "font-size: 11px; color: #0f172a; background: #f8fafc; "
            "border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px;"
        )
        vl.addWidget(self.lbl_summary)

        # Main splitter: Left contour list, Right interactive zoom/pan graphics view
        split = QSplitter(Qt.Orientation.Horizontal)
        self.list_contours = QListWidget()
        self.list_contours.setMaximumWidth(300)
        self.list_contours.currentRowChanged.connect(self._on_select_contour)
        split.addWidget(self.list_contours)

        self.scene = QGraphicsScene(self)
        self.view = _DxfGraphicsView(self.scene, self)
        split.addWidget(self.view)
        split.setStretchFactor(1, 1)
        vl.addWidget(split, 1)

        self.btn_fit.clicked.connect(self.fit_all)
        self.btn_zin.clicked.connect(lambda: self.view.scale(1.25, 1.25))
        self.btn_zout.clicked.connect(lambda: self.view.scale(0.8, 0.8))

        bot = QHBoxLayout()
        lbl_ro = QLabel("Read-only inspection window: closing does not modify your open project, undo stack, or saved files.")
        lbl_ro.setStyleSheet("font-size: 11px; color: #475569;")
        btn_close = QPushButton("Close")
        btn_close.clicked.connect(self.accept)
        bot.addWidget(lbl_ro, 1)
        bot.addWidget(btn_close)
        vl.addLayout(bot)

        self._load_dxf(self._dxf_path)

    def _on_open_other(self) -> None:
        fp, _ = QFileDialog.getOpenFileName(self, "Inspect DXF (Read-Only)", str(self._dxf_path.parent), "DXF Files (*.dxf)")
        if fp:
            self._load_dxf(Path(fp))

    def _load_dxf(self, path: Path) -> None:
        import ezdxf

        self._dxf_path = path
        self.setWindowTitle(f"DXF Inspector (Read-Only) — {path.name}")
        self.scene.clear()
        self._dxf_items.clear()
        self._overlay_items.clear()
        self._contour_rects.clear()
        self.list_contours.clear()

        # Read raw DXF entities directly via ezdxf in exact CAD coordinates (no import origin shifting!)
        raw_insunits = None
        ez_doc = None
        try:
            ez_doc = ezdxf.readfile(str(path))
            raw_insunits = ez_doc.header.get("$INSUNITS", None)
        except Exception:
            raw_insunits = None

        if raw_insunits is None or int(raw_insunits) == 0:
            units_warn = True
            units_str = "MISSING / UNITLESS ($INSUNITS unset or 0) — verify units manually!"
            unit_scale = 1.0
        elif int(raw_insunits) != 4:
            units_warn = True
            units_str = f"{_INSUNITS_LABELS.get(int(raw_insunits), f'Code {raw_insunits}')} — NOT millimeters!"
            unit_scale = {1: 25.4, 2: 304.8, 5: 10.0, 6: 1000.0}.get(int(raw_insunits), 1.0)
        else:
            units_warn = False
            units_str = "Millimeters ($INSUNITS = 4)"
            unit_scale = 1.0

        # Active project canvas height for Y-up <-> Y-down alignment
        canvas_h_mm = 0.0
        if self._active_doc is not None:
            a_mpp = float(getattr(self._active_doc, "mm_per_px", 1.0) or 1.0)
            canvas_h_mm = a_mpp * float(getattr(self._active_doc, "canvas_height_px", 0) or 0)

        # Draw active project overlay first (if available) in exact CAD Y-up coordinates (mapped to Y-down scene via -y)
        active_contours = 0
        active_closed = 0
        active_rect = QRectF()
        proj_loops_yup: list[list[tuple[float, float]]] = []
        if self._active_doc is not None:
            a_mpp = float(getattr(self._active_doc, "mm_per_px", 1.0) or 1.0)
            pen_ov = QPen(QColor("#f59e0b"), 1.0, Qt.PenStyle.DashLine)
            pen_ov.setCosmetic(True)
            for pr in getattr(self._active_doc, "paths", []) or []:
                for sp in getattr(pr, "subpaths", []) or []:
                    segs = getattr(sp, "segments", None) or ()
                    if not segs:
                        continue
                    pts_yup = [(float(s.start[0]) * a_mpp, canvas_h_mm - float(s.start[1]) * a_mpp) for s in segs]
                    proj_loops_yup.append(pts_yup)
                    qp = QPainterPath()
                    qp.moveTo(pts_yup[0][0], -pts_yup[0][1])
                    for px, py in pts_yup[1:]:
                        qp.lineTo(px, -py)
                    gap_mm = math.hypot(
                        float(segs[0].start[0]) - float(segs[-1].end[0]),
                        float(segs[0].start[1]) - float(segs[-1].end[1]),
                    ) * a_mpp
                    is_c = bool(getattr(sp, "closed", getattr(sp, "is_closed", False))) or (gap_mm <= 0.05)
                    if is_c:
                        qp.closeSubpath()
                        active_closed += 1
                    active_contours += 1
                    rc = qp.boundingRect()
                    active_rect = active_rect.united(rc) if not active_rect.isNull() else rc
                    it = self.scene.addPath(qp, pen_ov)
                    it.setVisible(self.chk_overlay.isChecked())
                    self._overlay_items.append(it)

        # Draw raw DXF contours in the exact same CAD Y-up coordinates (no shifting/rescaling)
        dxf_rect = QRectF()
        closed_cnt = 0
        open_cnt = 0
        areas: list[float] = []
        raw_entries: list[tuple[QPainterPath, bool, QRectF]] = []
        dxf_loops_yup: list[list[tuple[float, float]]] = []
        unsupported: list[str] = []

        if ez_doc is not None:
            for ent in ez_doc.modelspace():
                etype = ent.dxftype()
                pts_xy: list[tuple[float, float]] = []
                is_c = False
                if etype == "LWPOLYLINE":
                    pts_xy = [(float(x) * unit_scale, float(y) * unit_scale) for x, y in ent.get_points("xy")]
                    is_c = bool(ent.closed) or (len(pts_xy) >= 2 and math.hypot(pts_xy[0][0] - pts_xy[-1][0], pts_xy[0][1] - pts_xy[-1][1]) <= 0.05)
                elif etype == "POLYLINE":
                    pts_xy = [(float(v.dxf.location.x) * unit_scale, float(v.dxf.location.y) * unit_scale) for v in ent.vertices]
                    is_c = bool(ent.is_closed) or (len(pts_xy) >= 2 and math.hypot(pts_xy[0][0] - pts_xy[-1][0], pts_xy[0][1] - pts_xy[-1][1]) <= 0.05)
                elif etype == "CIRCLE":
                    cx, cy = float(ent.dxf.center.x) * unit_scale, float(ent.dxf.center.y) * unit_scale
                    r = float(ent.dxf.radius) * unit_scale
                    pts_xy = [(cx + r * math.cos(a), cy + r * math.sin(a)) for a in [i * 2.0 * math.pi / 64.0 for i in range(64)]]
                    is_c = True
                elif etype == "LINE":
                    pts_xy = [
                        (float(ent.dxf.start.x) * unit_scale, float(ent.dxf.start.y) * unit_scale),
                        (float(ent.dxf.end.x) * unit_scale, float(ent.dxf.end.y) * unit_scale),
                    ]
                    is_c = False
                else:
                    unsupported.append(etype)
                    continue
                if len(pts_xy) < 2:
                    continue
                dxf_loops_yup.append(pts_xy)
                qp = QPainterPath()
                qp.moveTo(pts_xy[0][0], -pts_xy[0][1])
                for px, py in pts_xy[1:]:
                    qp.lineTo(px, -py)
                if is_c:
                    qp.closeSubpath()
                    closed_cnt += 1
                else:
                    open_cnt += 1
                rc = qp.boundingRect()
                dxf_rect = dxf_rect.united(rc) if not dxf_rect.isNull() else rc
                areas.append(rc.width() * rc.height())
                raw_entries.append((qp, is_c, rc))
        else:
            dxf_doc, unsupported = load_dxf_file(path)
            mpp = float(getattr(dxf_doc, "mm_per_px", 1.0) or 1.0)
            for pr in getattr(dxf_doc, "paths", []) or []:
                for sp in getattr(pr, "subpaths", []) or []:
                    qp, is_c, rc = _subpath_to_qpainter_path(sp, mpp)
                    if qp.isEmpty():
                        continue
                    if is_c:
                        closed_cnt += 1
                    else:
                        open_cnt += 1
                    dxf_rect = dxf_rect.united(rc) if not dxf_rect.isNull() else rc
                    areas.append(rc.width() * rc.height())
                    raw_entries.append((qp, is_c, rc))

        max_area_idx = max(range(len(areas)), key=lambda i: areas[i]) if areas else -1
        for idx, (qp, is_c, rc) in enumerate(raw_entries):
            is_outer = idx == max_area_idx
            col = QColor("#38bdf8") if is_outer else (QColor("#4ade80") if is_c else QColor("#f87171"))
            pen = QPen(col, 1.8 if is_outer else 1.4)
            pen.setCosmetic(True)
            item = self.scene.addPath(qp, pen)
            self._dxf_items.append(item)
            self._contour_rects.append(rc)
            role = "Outer" if is_outer else ("Opening" if is_c else "OPEN!")
            st_lbl = "Closed" if is_c else "OPEN"
            self.list_contours.addItem(
                QListWidgetItem(f"#{idx + 1} [{role}] {rc.width():.1f} × {rc.height():.1f} mm · {st_lbl}")
            )

        total_cnt = closed_cnt + open_cnt
        dw = round(dxf_rect.width(), 2) if not dxf_rect.isNull() else 0.0
        dh = round(dxf_rect.height(), 2) if not dxf_rect.isNull() else 0.0

        cmp_txt = ""
        if self._active_doc is not None and not active_rect.isNull():
            aw = round(active_rect.width(), 2)
            ah = round(active_rect.height(), 2)
            cnt_match = "MATCH" if total_cnt == active_contours else f"DIFF ({total_cnt} vs {active_contours})"
            size_match = "MATCH" if (abs(dw - aw) <= 0.2 and abs(dh - ah) <= 0.2) else f"DIFF (ΔW={dw - aw:+.2f}, ΔH={dh - ah:+.2f} mm)"
            max_dev_mm = 0.0
            if len(dxf_loops_yup) == len(proj_loops_yup) and dxf_loops_yup:
                for dl, pl in zip(dxf_loops_yup, proj_loops_yup):
                    for dx, dy in dl[::max(1, len(dl) // 60)]:
                        d_pt = min(math.hypot(dx - px, dy - py) for px, py in pl)
                        if d_pt > max_dev_mm:
                            max_dev_mm = d_pt
            dev_lbl = f"Max Deviation: <b>{max_dev_mm:.3f} mm</b>" if dxf_loops_yup and proj_loops_yup else ""
            cmp_txt = (
                f"<br><b>Comparison vs. Active Project:</b> Contours: <b>{cnt_match}</b> ({active_contours} active) · "
                f"Bounds: <b>{size_match}</b> (Active: {aw:.2f} × {ah:.2f} mm) · {dev_lbl}"
            )

        warn_html = (
            f"<span style='color:#b45309; font-weight:700;'>⚠ {units_str}</span>"
            if units_warn
            else f"<span style='color:#047857; font-weight:700;'>✓ {units_str}</span>"
        )
        open_html = (
            f"<span style='color:#b91c1c; font-weight:700;'>{open_cnt} OPEN</span>"
            if open_cnt > 0
            else f"<span style='color:#047857; font-weight:700;'>0 open</span>"
        )
        unsupp_txt = f" · Unsupported entities: {len(unsupported)}" if unsupported else ""
        self.lbl_summary.setText(
            f"<b>DXF:</b> {path.name} · Units: {warn_html}<br>"
            f"<b>Contours:</b> {total_cnt} total ({closed_cnt} closed, {open_html}) · "
            f"<b>DXF Bounds:</b> {dw:.2f} × {dh:.2f} mm{unsupp_txt}{cmp_txt}"
        )
        self.fit_all()

    def _on_toggle_overlay(self, checked: bool) -> None:
        for it in self._overlay_items:
            it.setVisible(checked)

    def _on_select_contour(self, row: int) -> None:
        if 0 <= row < len(self._contour_rects):
            rc = self._contour_rects[row].adjusted(-15.0, -15.0, 15.0, 15.0)
            self.view.fitInView(rc, Qt.AspectRatioMode.KeepAspectRatio)

    def fit_all(self) -> None:
        br = self.scene.itemsBoundingRect()
        if not br.isNull():
            self.view.fitInView(br.adjusted(-20.0, -20.0, 20.0, 20.0), Qt.AspectRatioMode.KeepAspectRatio)
