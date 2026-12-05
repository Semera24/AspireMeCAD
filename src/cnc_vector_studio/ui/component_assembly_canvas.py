"""Interactive Aspire-Style Two-Sided Multi-Component 3D Assembly Canvas.

Supports:
- Live raking-light 3D Clay (FRONT or BACK face) OR Front-to-Back Remaining Wood X-Ray heatmap
- Active project outer cut boundary (cyan) and openings (green), when defined, overlaid at exact mm scale
- Click any component to select; drag inside to Move; drag 8 bounding-box handles to Resize
  (proportional corners by default; hold Shift for free); drag top circular handle to Rotate
- Safe Zoom (scroll/pinch) & Pan (Shift+Drag / Middle-drag / empty background) never moves components
- Live physical cursor readout (X, Y mm | Relief Z | Remaining Wood mm).
"""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QMouseEvent,
    QNativeGestureEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QWidget

from cnc_vector_studio.relief.component_assembly import ReliefComponentItem


class ComponentAssemblyCanvas(QWidget):
    """Interactive canvas for placing, resizing, rotating, and joining 3D components on Front & Back."""

    component_selected = Signal(str)          # component_id
    component_transform_started = Signal(str) # component_id
    component_changed_live = Signal(str)      # component_id (emitted during drag move/resize/rotate)
    component_transform_finished = Signal(str)
    cursor_mm_moved = Signal(float, float)    # (x_mm, y_mm)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(260, 260)

        self._pm: QPixmap | None = None
        self._canvas_w_mm: float = 600.0
        self._canvas_h_mm: float = 950.0
        self._outer_polys_mm: list[list[tuple[float, float]]] = []
        self._hole_polys_mm: list[list[tuple[float, float]]] = []

        self._components: list[ReliefComponentItem] = []
        self._selected_id: str = ""
        self.active_view: str = "front"  # "front" | "back" | "xray"
        self._flip_axis: str = "x"
        self._cursor_text: str = ""
        self._status_banner: str = ""
        self._empty_state_title: str = ""
        self._empty_state_body: str = ""
        self.snap_enabled: bool = True
        self._active_snap_x_mm: float | None = None
        self._active_snap_y_mm: float | None = None

        # Zoom / Pan
        self.zoom_factor: float = 1.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0

        # Interaction state
        self._is_panning: bool = False
        self._pan_last: QPointF | None = None
        self._drag_kind: str = ""  # "" | "move" | "resize" | "rotate"
        self._drag_handle: str = ""
        self._drag_start_mm: tuple[float, float] = (0.0, 0.0)
        self._drag_orig_state: dict[str, float] = {}

    def set_rendered_image(
        self,
        rgb: np.ndarray | None,
        *,
        canvas_w_mm: float,
        canvas_h_mm: float,
        outer_polys_mm: list[list[tuple[float, float]]],
        hole_polys_mm: list[list[tuple[float, float]]],
        active_view: str,
        flip_axis: str = "x",
        status_banner: str = "",
        empty_state_title: str = "",
        empty_state_body: str = "",
    ) -> None:
        self._canvas_w_mm = max(1.0, float(canvas_w_mm))
        self._canvas_h_mm = max(1.0, float(canvas_h_mm))
        self._outer_polys_mm = outer_polys_mm
        self._hole_polys_mm = hole_polys_mm
        self.active_view = active_view
        self._flip_axis = flip_axis
        self._status_banner = status_banner
        self._empty_state_title = empty_state_title
        self._empty_state_body = empty_state_body
        if rgb is None:
            self._pm = None
        else:
            arr = np.ascontiguousarray(rgb, dtype=np.uint8)
            h, w, ch = arr.shape
            qimg = QImage(arr.data, w, h, ch * w, QImage.Format.Format_RGB888).copy()
            self._pm = QPixmap.fromImage(qimg)
        self.update()

    def set_components(self, components: list[ReliefComponentItem], selected_id: str) -> None:
        self._components = list(components)
        self._selected_id = selected_id
        self.update()

    def set_cursor_text(self, text: str) -> None:
        self._cursor_text = text
        self.update()

    def zoom_in(self) -> None:
        self.zoom_factor = min(14.0, self.zoom_factor * 1.25)
        self.update()

    def zoom_out(self) -> None:
        self.zoom_factor = max(0.35, self.zoom_factor / 1.25)
        self.update()

    def fit_content(self) -> None:
        self.zoom_factor = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.update()

    def zoom_to_selection(self) -> None:
        """Aspire-style Zoom to Selection: centers and zooms cleanly onto the selected 3D component."""
        sel = self._selected_comp()
        if sel is None or not sel.visible or sel.face != self.active_view:
            self.fit_content()
            return
        span_ratio = max(0.06, max(sel.width_mm / max(1.0, self._canvas_w_mm), sel.height_mm / max(1.0, self._canvas_h_mm)))
        self.zoom_factor = max(1.0, min(10.0, 0.62 / span_ratio))
        self.pan_x = 0.0
        self.pan_y = 0.0
        pt = self.mm_to_widget(sel.center_x_mm, sel.center_y_mm)
        self.pan_x = self.width() * 0.5 - pt.x()
        self.pan_y = (self.height() * 0.5 + 4.0) - pt.y()
        self.update()

    # =========================================================================
    # EXACT SCREEN <-> MM COORDINATE MAPPING
    # =========================================================================

    def _image_rect(self) -> QRectF:
        pw = float(self._pm.width()) if (self._pm and not self._pm.isNull()) else max(100.0, self._canvas_w_mm)
        ph = float(self._pm.height()) if (self._pm and not self._pm.isNull()) else max(100.0, self._canvas_h_mm)
        base_fit = min(
            float(max(40, self.width() - 28)) / max(1.0, pw),
            float(max(40, self.height() - 78)) / max(1.0, ph),
        )
        sc = max(0.05, base_fit * float(self.zoom_factor))
        dw, dh = pw * sc, ph * sc
        cx = self.width() * 0.5 + float(self.pan_x)
        cy = self.height() * 0.5 + 4.0 + float(self.pan_y)
        return QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)

    def mm_to_widget(self, x_mm: float, y_mm: float) -> QPointF:
        r = self._image_rect()
        return QPointF(
            r.left() + (float(x_mm) / self._canvas_w_mm) * r.width(),
            r.top() + (float(y_mm) / self._canvas_h_mm) * r.height(),
        )

    def widget_to_mm(self, pos: QPointF) -> tuple[float, float] | None:
        r = self._image_rect()
        if r.width() < 2 or r.height() < 2:
            return None
        xm = ((pos.x() - r.left()) / r.width()) * self._canvas_w_mm
        ym = ((pos.y() - r.top()) / r.height()) * self._canvas_h_mm
        return (float(xm), float(ym))

    def _visible_face_components(self) -> list[ReliefComponentItem]:
        if self.active_view == "xray":
            return []
        return [c for c in self._components if c.visible and c.face == self.active_view]

    def _selected_comp(self) -> ReliefComponentItem | None:
        for c in self._components:
            if c.component_id == self._selected_id:
                return c
        return None

    @staticmethod
    def _comp_corners_mm(c: ReliefComponentItem) -> list[tuple[float, float]]:
        hw, hh = c.width_mm * 0.5, c.height_mm * 0.5
        rad = math.radians(c.rotation_deg)
        cr, sr = math.cos(rad), math.sin(rad)
        pts = []
        for lx, ly in [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]:
            rx = c.center_x_mm + lx * cr - ly * sr
            ry = c.center_y_mm + lx * sr + ly * cr
            pts.append((rx, ry))
        return pts

    def _comp_handles_widget(self, c: ReliefComponentItem) -> dict[str, QPointF]:
        hw, hh = c.width_mm * 0.5, c.height_mm * 0.5
        rad = math.radians(c.rotation_deg)
        cr, sr = math.cos(rad), math.sin(rad)

        def _pt(lx: float, ly: float) -> QPointF:
            return self.mm_to_widget(c.center_x_mm + lx * cr - ly * sr, c.center_y_mm + lx * sr + ly * cr)

        handles = {
            "nw": _pt(-hw, -hh),
            "n": _pt(0.0, -hh),
            "ne": _pt(hw, -hh),
            "e": _pt(hw, 0.0),
            "se": _pt(hw, hh),
            "s": _pt(0.0, hh),
            "sw": _pt(-hw, hh),
            "w": _pt(-hw, 0.0),
        }
        # Rotation handle 22 px above top-center in widget space
        n_pt = handles["n"]
        c_pt = self.mm_to_widget(c.center_x_mm, c.center_y_mm)
        vx, vy = n_pt.x() - c_pt.x(), n_pt.y() - c_pt.y()
        vlen = max(1.0, math.hypot(vx, vy))
        handles["rot"] = QPointF(n_pt.x() + (vx / vlen) * 22.0, n_pt.y() + (vy / vlen) * 22.0)
        return handles

    def get_selected_handle_widget_pos(self, hname: str) -> QPointF | None:
        c = self._selected_comp()
        if c is None or not c.visible or c.locked or c.face != self.active_view:
            return None
        return self._comp_handles_widget(c).get(hname)

    def _hit_comp_poly(self, c: ReliefComponentItem, pos: QPointF) -> bool:
        poly = QPolygonF([self.mm_to_widget(x, y) for x, y in self._comp_corners_mm(c)])
        return poly.containsPoint(pos, Qt.FillRule.OddEvenFill)

    # =========================================================================
    # PAINTING
    # =========================================================================

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor("#1e293b"))

        r = self._image_rect()
        if self._pm and not self._pm.isNull() and not self._empty_state_title:
            p.drawPixmap(r.toRect(), self._pm)
        else:
            # Clean empty-state canvas frame (never a featureless brown square!)
            p.setBrush(QColor("#0f172a"))
            p.setPen(QPen(QColor("#475569"), 1.5, Qt.PenStyle.DashLine))
            p.drawRect(r)

        # Draw project outer cut boundary & openings (if defined), mirrored along active flip axis on BACK
        flip_x = self.active_view == "back" and not str(self._flip_axis).lower().startswith("y")
        flip_y = self.active_view == "back" and str(self._flip_axis).lower().startswith("y")
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor("#38bdf8"), 1.5))
        for poly in self._outer_polys_mm:
            qpoly = QPolygonF([
                self.mm_to_widget((self._canvas_w_mm - x) if flip_x else x, (self._canvas_h_mm - y) if flip_y else y)
                for x, y in poly
            ])
            p.drawPolygon(qpoly)

        p.setPen(QPen(QColor("#4ade80"), 1.3, Qt.PenStyle.DashLine))
        for poly in self._hole_polys_mm:
            qpoly = QPolygonF([
                self.mm_to_widget((self._canvas_w_mm - x) if flip_x else x, (self._canvas_h_mm - y) if flip_y else y)
                for x, y in poly
            ])
            p.drawPolygon(qpoly)

        # Centered informative empty-state card when no assembly components are loaded
        if self._empty_state_title:
            cw_card = min(self.width() - 36, 420)
            ch_card = 152
            cx_card = (self.width() - cw_card) * 0.5
            cy_card = (self.height() - ch_card) * 0.5
            card = QRectF(cx_card, cy_card, cw_card, ch_card)
            p.setBrush(QColor(15, 23, 42, 238))
            p.setPen(QPen(QColor("#38bdf8"), 1.5))
            p.drawRoundedRect(card, 10, 10)
            p.setFont(QFont("Helvetica Neue", 11, QFont.Weight.Bold))
            p.setPen(QColor("#f8fafc"))
            p.drawText(QRectF(cx_card + 14, cy_card + 14, cw_card - 28, 24), Qt.AlignmentFlag.AlignCenter, self._empty_state_title)
            p.setFont(QFont("Helvetica Neue", 9))
            p.setPen(QColor("#cbd5e1"))
            p.drawText(
                QRectF(cx_card + 16, cy_card + 44, cw_card - 32, ch_card - 56),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._empty_state_body,
            )

        # Draw component outlines & Aspire-style transform handles on active face
        for c in self._visible_face_components():
            is_sel = c.component_id == self._selected_id
            qpoly = QPolygonF([self.mm_to_widget(x, y) for x, y in self._comp_corners_mm(c)])
            if is_sel:
                col = QColor("#f59e0b") if c.locked else QColor("#facc15")
                p.setBrush(QColor(col.red(), col.green(), col.blue(), 22))
                p.setPen(QPen(col, 2.0, Qt.PenStyle.DashLine if c.locked else Qt.PenStyle.SolidLine))
                p.drawPolygon(qpoly)
                if not c.locked:
                    handles = self._comp_handles_widget(c)
                    # Stem to rotation handle
                    p.setPen(QPen(QColor("#facc15"), 1.4))
                    p.drawLine(handles["n"], handles["rot"])
                    for hname, hpt in handles.items():
                        if hname == "rot":
                            p.setPen(QPen(QColor("#0f172a"), 1.4))
                            p.setBrush(QColor("#4ade80"))
                            p.drawEllipse(hpt, 5.2, 5.2)
                        else:
                            hs = 4.6 if len(hname) == 2 else 3.8
                            p.setPen(QPen(QColor("#ffffff"), 1.3))
                            p.setBrush(QColor("#0284c7") if len(hname) == 2 else QColor("#0ea5e9"))
                            p.drawRect(QRectF(hpt.x() - hs, hpt.y() - hs, hs * 2, hs * 2))
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(226, 232, 240, 130), 1.1, Qt.PenStyle.DashLine))
                p.drawPolygon(qpoly)

        # Smart Snapping magenta alignment guide lines
        if self._active_snap_x_mm is not None:
            sx = self.mm_to_widget(self._active_snap_x_mm, 0.0).x()
            p.setPen(QPen(QColor("#e879f9"), 1.6, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(sx, r.top()), QPointF(sx, r.bottom()))
        if self._active_snap_y_mm is not None:
            sy = self.mm_to_widget(0.0, self._active_snap_y_mm).y()
            p.setPen(QPen(QColor("#e879f9"), 1.6, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(r.left(), sy), QPointF(r.right(), sy))

        # Top banner
        banner = self._status_banner or f"3D ASSEMBLY ({self.active_view.upper()} FACE) · Drag to move · Blue boxes resize · Green dot rotates"
        bf = QFont("Helvetica Neue", 9, QFont.Weight.Bold)
        p.setFont(bf)
        bw = min(self.width() - 20, max(260, p.fontMetrics().horizontalAdvance(banner) + 22))
        bx = (self.width() - bw) // 2
        bcol = QColor("#f59e0b") if self.active_view == "xray" else QColor("#38bdf8")
        p.setPen(QPen(bcol, 1.4))
        p.setBrush(QColor(15, 23, 42, 235))
        p.drawRoundedRect(QRectF(bx, 8, bw, 25), 6, 6)
        p.setPen(QColor("#f8fafc"))
        p.drawText(QRectF(bx, 8, bw, 25), Qt.AlignmentFlag.AlignCenter, banner)

        # Bottom readout
        lf = QFont("Helvetica Neue", 8)
        p.setFont(lf)
        leg = f"Zoom: {self.zoom_factor:.2f}x (Scroll/Pinch · Shift+Drag Pan) · {self._cursor_text or 'Move cursor for X, Y, Z & Remaining Wood (mm)'}"
        lw = min(self.width() - 24, p.fontMetrics().horizontalAdvance(leg) + 20)
        p.setPen(QPen(QColor("#475569"), 1.0))
        p.setBrush(QColor(15, 23, 42, 230))
        p.drawRoundedRect(QRectF(12, self.height() - 29, lw, 21), 5, 5)
        p.setPen(QColor("#e2e8f0"))
        p.drawText(QRectF(12, self.height() - 29, lw, 21), Qt.AlignmentFlag.AlignCenter, leg)

    # =========================================================================
    # INTERACTIVE INPUT
    # =========================================================================

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                factor = max(0.6, min(1.8, 1.0 + float(ev.value())))
                self._zoom_at(factor, ev.position())
                ev.accept()
                return True
        return super().event(ev)

    def _zoom_at(self, factor: float, pos: QPointF) -> None:
        old_z = self.zoom_factor
        new_z = max(0.35, min(14.0, old_z * factor))
        if abs(new_z - old_z) < 1e-5:
            return
        cx, cy = self.width() * 0.5, self.height() * 0.5 + 4.0
        ratio = new_z / old_z
        self.pan_x = (pos.x() - cx) - (pos.x() - cx - self.pan_x) * ratio
        self.pan_y = (pos.y() - cy) - (pos.y() - cy - self.pan_y) * ratio
        self.zoom_factor = new_z
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        px, ang = event.pixelDelta(), event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.pan_x += px.x() if not px.isNull() else ang.x() * 0.25
            self.pan_y += px.y() if not px.isNull() else ang.y() * 0.25
            self.update()
            event.accept()
            return
        if not px.isNull() and px.y() != 0:
            self._zoom_at(math.exp(max(-120.0, min(120.0, float(px.y()))) * 0.0045), event.position())
            event.accept()
            return
        if ang.y() != 0:
            self._zoom_at(1.15 if ang.y() > 0 else 1.0 / 1.15, event.position())
            event.accept()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        self.setFocus()
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        ):
            self._is_panning = True
            self._pan_last = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return

        mm = self.widget_to_mm(pos)
        sel = self._selected_comp()
        if sel is not None and sel.visible and not sel.locked and sel.face == self.active_view and mm is not None:
            handles = self._comp_handles_widget(sel)
            for hname, hpt in handles.items():
                if math.hypot(pos.x() - hpt.x(), pos.y() - hpt.y()) <= 10.0:
                    self._drag_kind = "rotate" if hname == "rot" else "resize"
                    self._drag_handle = hname
                    self._drag_start_mm = mm
                    self._drag_orig_state = {
                        "cx": sel.center_x_mm,
                        "cy": sel.center_y_mm,
                        "w": sel.width_mm,
                        "h": sel.height_mm,
                        "rot": sel.rotation_deg,
                    }
                    self.component_transform_started.emit(sel.component_id)
                    event.accept()
                    return

            if self._hit_comp_poly(sel, pos):
                self._drag_kind = "move"
                self._drag_start_mm = mm
                self._drag_orig_state = {"cx": sel.center_x_mm, "cy": sel.center_y_mm}
                self.component_transform_started.emit(sel.component_id)
                self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return

        # Hit any other visible component on active face (prefer smallest area)
        hits = [c for c in self._visible_face_components() if self._hit_comp_poly(c, pos)]
        if hits:
            hits.sort(key=lambda c: c.width_mm * c.height_mm)
            self._selected_id = hits[0].component_id
            self.component_selected.emit(hits[0].component_id)
            self.update()
            event.accept()
            return

        # Empty space -> Pan
        self._is_panning = True
        self._pan_last = pos
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        event.accept()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        mm = self.widget_to_mm(pos)
        if mm is not None:
            self.cursor_mm_moved.emit(mm[0], mm[1])

        if self._is_panning and self._pan_last is not None:
            self.pan_x += pos.x() - self._pan_last.x()
            self.pan_y += pos.y() - self._pan_last.y()
            self._pan_last = pos
            self.update()
            return

        if self._drag_kind and mm is not None:
            sel = self._selected_comp()
            if sel is not None and not sel.locked:
                if self._drag_kind == "move":
                    dx = mm[0] - self._drag_start_mm[0]
                    dy = mm[1] - self._drag_start_mm[1]
                    nx = max(0.0, min(self._canvas_w_mm, self._drag_orig_state["cx"] + dx))
                    ny = max(0.0, min(self._canvas_h_mm, self._drag_orig_state["cy"] + dy))
                    self._active_snap_x_mm = None
                    self._active_snap_y_mm = None
                    if self.snap_enabled:
                        tol_mm = max(2.5, self._canvas_w_mm * 0.012)
                        cx_job, cy_job = self._canvas_w_mm * 0.5, self._canvas_h_mm * 0.5
                        if abs(nx - cx_job) <= tol_mm:
                            nx = cx_job
                            self._active_snap_x_mm = cx_job
                        if abs(ny - cy_job) <= tol_mm:
                            ny = cy_job
                            self._active_snap_y_mm = cy_job
                    sel.center_x_mm = round(nx, 2)
                    sel.center_y_mm = round(ny, 2)
                    self.component_changed_live.emit(sel.component_id)
                elif self._drag_kind == "rotate":
                    ang = math.degrees(math.atan2(mm[1] - self._drag_orig_state["cy"], mm[0] - self._drag_orig_state["cx"])) + 90.0
                    sel.rotation_deg = round(((ang + 180.0) % 360.0) - 180.0, 1)
                    self.component_changed_live.emit(sel.component_id)
                elif self._drag_kind == "resize":
                    # Transform pointer delta into component local frame
                    dx = mm[0] - self._drag_orig_state["cx"]
                    dy = mm[1] - self._drag_orig_state["cy"]
                    rad = -math.radians(self._drag_orig_state["rot"])
                    lx = dx * math.cos(rad) - dy * math.sin(rad)
                    ly = dx * math.sin(rad) + dy * math.cos(rad)
                    ow = max(5.0, self._drag_orig_state["w"])
                    oh = max(5.0, self._drag_orig_state["h"])
                    h = self._drag_handle
                    nw, nh = ow, oh
                    if "e" in h or "w" in h:
                        nw = max(10.0, abs(lx) * 2.0)
                    if "n" in h or "s" in h:
                        nh = max(10.0, abs(ly) * 2.0)
                    # Proportional corners by default; Shift = free
                    if len(h) == 2 and not (event.modifiers() & Qt.KeyboardModifier.ShiftModifier):
                        sc = max(nw / ow, nh / oh)
                        nw, nh = max(10.0, ow * sc), max(10.0, oh * sc)
                    sel.width_mm = round(nw, 2)
                    sel.height_mm = round(nh, 2)
                    self.component_changed_live.emit(sel.component_id)
                self.update()
            return

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._is_panning:
            self._is_panning = False
            self._pan_last = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
        if self._drag_kind:
            cid = self._selected_id
            self._drag_kind = ""
            self._drag_handle = ""
            self._active_snap_x_mm = None
            self._active_snap_y_mm = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.component_transform_finished.emit(cid)
            self.update()
        super().mouseReleaseEvent(event)

