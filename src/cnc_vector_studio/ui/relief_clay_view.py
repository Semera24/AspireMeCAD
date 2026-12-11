"""Interactive Offline Matte Clay Relief Viewport for Desktop Qt.

Provides MacBook trackpad pinch & wheel zoom directly into features (petals, faces, bird eyes),
interactive draft-LOD orbit drag + full-res release refine, pan (Shift+drag / Right-drag),
Blender-style clickable 3D orientation gizmo (+X/-X, +Y/-Y, +Z/-Z + Front/Back/Top/Fit),
always-visible Physical Specs HUD, and model-geometry measurement / hole highlight overlays.
"""
from __future__ import annotations

import math
import time
from typing import Any

from PySide6.QtCore import QEvent, QPoint, QPointF, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QKeyEvent, QMouseEvent, QNativeGestureEvent, QPainter, QPen, QPixmap, QPolygonF, QResizeEvent, QWheelEvent
from PySide6.QtWidgets import QWidget


class ReliefClayViewWidget(QWidget):
    """Offline Matte Clay Relief inspection & editing viewport with orbit, zoom, pan, gizmo, HUD, and measure tools."""

    view_changed = Signal()
    part_clicked = Signal(float, float)
    part_dragged = Signal(float, float, float, float)
    lasso_completed = Signal(object)
    section_interacted = Signal(str, float, float)
    orientation_preset_clicked = Signal(str)
    measure_clicked = Signal(float, float)
    toolpath_sim_double_clicked = Signal(float, float)
    toolpath_sim_hovered = Signal(float, float)
    escape_pressed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self._bg_hex: str = "#475569"
        self._active_face: str = "front"
        self._raw_pixmap: QPixmap | None = None
        self._static_preview_banner: str = ""
        self.setStyleSheet(f"background-color: {self._bg_hex}; border: none;")
        self.setMinimumSize(240, 240)
        self._pixmap: QPixmap | None = None
        self.azimuth_deg: float = -26.0
        self.elevation_deg: float = 46.0
        self.zoom_factor: float = 1.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0
        # Track the zoom/pan baked into the latest rendered pixmap
        self._rendered_zoom: float = 1.0
        self._rendered_pan_x: float = 0.0
        self._rendered_pan_y: float = 0.0

        # Interactive draft-LOD state: True while orbiting/scrolling, False when settled
        self._interactive_lod_active: bool = False
        self._last_draft_emit_t: float = 0.0
        self._draft_timer = QTimer(self)
        self._draft_timer.setSingleShot(True)
        self._draft_timer.setInterval(24)
        self._draft_timer.timeout.connect(self._emit_draft_update)

        self._rerender_timer = QTimer(self)
        self._rerender_timer.setSingleShot(True)
        self._rerender_timer.setInterval(130)
        self._rerender_timer.timeout.connect(self._emit_full_refine)

        self.interaction_mode: str = "orbit"  # orbit|select|brush|brush_erase|lasso|move|section|measure_point|measure_span|measure_hole
        self._layout_meta: dict[str, Any] = {}
        self._hover_pos: QPoint | None = None
        self._brush_radius_mm: float = 4.5
        self._is_dragging: bool = False
        self._last_mouse_pos: QPoint | None = None
        self._drag_start_part_mm: tuple[float, float] | None = None
        self._drag_curr_part_mm: tuple[float, float] | None = None
        self._lasso_pts_mm: list[tuple[float, float]] = []
        self._lasso_pts_px: list[QPoint] = []
        self._pan_mode: bool = False

        # Gizmo & quick-view pill hit targets populated during paintEvent
        self._gizmo_hits: list[tuple[str, float, float, float]] = []
        self._pill_hits: list[tuple[str, QRectF]] = []

        # Always-visible Physical Specs HUD info
        self._physical_hud: dict[str, Any] = {}

        # Model-geometry measurement & 25-hole highlight overlays
        self._measure_point_mm: tuple[float, float] | None = None
        self._measure_point_label: str = ""
        self._measure_span_mm: tuple[tuple[float, float], tuple[float, float]] | None = None
        self._measure_span_label: str = ""
        self._highlight_hole_pts_mm: list[tuple[float, float]] = []
        self._highlight_hole_label: str = ""
        self._highlight_hole_center_mm: tuple[float, float] | None = None

    @property
    def is_interactive_lod(self) -> bool:
        return bool(self._interactive_lod_active)

    def _request_draft_update(self) -> None:
        self._interactive_lod_active = True
        now = time.perf_counter()
        if (now - self._last_draft_emit_t) >= 0.028:
            self._last_draft_emit_t = now
            self.view_changed.emit()
        elif not self._draft_timer.isActive():
            self._draft_timer.start()
        self._rerender_timer.start(130)

    def _emit_draft_update(self) -> None:
        self._last_draft_emit_t = time.perf_counter()
        self.view_changed.emit()

    def _emit_full_refine(self) -> None:
        self._draft_timer.stop()
        self._interactive_lod_active = False
        if self._layout_meta.get("mode") in ("toolpath_sim", "pro_depth_triptych"):
            self.update()
            return
        self.view_changed.emit()

    def set_physical_hud_info(self, info: dict[str, Any] | None) -> None:
        self._physical_hud = dict(info or {})
        self.update()

    def set_measure_point_overlay(self, pt_mm: tuple[float, float] | None, label: str = "") -> None:
        self._measure_point_mm = pt_mm
        self._measure_point_label = str(label or "")
        self.update()

    def set_measure_span_overlay(
        self,
        p0_mm: tuple[float, float] | None,
        p1_mm: tuple[float, float] | None,
        label: str = "",
    ) -> None:
        if p0_mm is not None and p1_mm is not None:
            self._measure_span_mm = (p0_mm, p1_mm)
            self._measure_span_label = str(label or "")
        else:
            self._measure_span_mm = None
            self._measure_span_label = ""
        self.update()

    def set_highlight_hole_overlay(
        self,
        pts_mm: list[tuple[float, float]] | None,
        center_mm: tuple[float, float] | None = None,
        label: str = "",
    ) -> None:
        self._highlight_hole_pts_mm = list(pts_mm or [])
        self._highlight_hole_center_mm = center_mm
        self._highlight_hole_label = str(label or "")
        self.update()

    def clear_measure_overlays(self) -> None:
        self._measure_point_mm = None
        self._measure_point_label = ""
        self._measure_span_mm = None
        self._measure_span_label = ""
        self.update()

    def set_interaction_mode(self, mode: str) -> None:
        valid = (
            "orbit",
            "select",
            "brush",
            "brush_erase",
            "lasso",
            "move",
            "section",
            "measure_point",
            "measure_span",
            "measure_hole",
        )
        self.interaction_mode = mode if mode in valid else "orbit"
        if self.interaction_mode in ("select", "brush", "brush_erase", "lasso", "section", "measure_point", "measure_span", "measure_hole"):
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif self.interaction_mode == "move":
            self.setCursor(Qt.CursorShape.SizeAllCursor)
        else:
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.update()

    def set_brush_radius_mm(self, radius_mm: float) -> None:
        self._brush_radius_mm = max(1.0, float(radius_mm))
        self.update()

    def set_layout_meta(self, meta: dict[str, Any] | None) -> None:
        self._layout_meta = dict(meta or {})

    def set_active_face(self, face: str) -> None:
        """Synchronize the viewport's canonical active face ('front' | 'back') with the app state."""
        f = "back" if str(face).lower() == "back" else "front"
        self._active_face = f
        self._physical_hud["active_face"] = f
        self.update()

    def set_canvas_background(self, bg_hex: str) -> None:
        """Change 3D viewport canvas background independently of model material, preserving readable contrast."""
        col = QColor(bg_hex)
        if not col.isValid():
            return
        self._bg_hex = col.name()
        self.setStyleSheet(f"background-color: {self._bg_hex}; border: none;")
        if self._raw_pixmap is not None:
            self._pixmap = self._recolor_pixmap_bg(self._raw_pixmap, col)
        self.update()

    def set_static_preview_banner(self, text: str = "") -> None:
        self._static_preview_banner = str(text or "")
        self.update()

    def _recolor_pixmap_bg(self, pm: QPixmap, target_col: QColor) -> QPixmap:
        """Replace uniform dark render-canvas background pixels with `target_col` without touching the 3D model."""
        if pm.isNull() or self._layout_meta.get("mode") in ("pro_depth_triptych", "section", "toolpath_sim"):
            return pm
        try:
            import numpy as np
            from PySide6.QtGui import QImage
            qimg = pm.toImage().convertToFormat(QImage.Format.Format_RGBA8888)
            w, h = qimg.width(), qimg.height()
            if w < 4 or h < 4:
                return pm
            ptr = qimg.constBits()
            arr = np.frombuffer(ptr, dtype=np.uint8).reshape((h, w, 4)).copy()
            # Sample top-left corner pixel as the uniform render background color
            bg_rgb = arr[2, 2, :3].astype(np.int16)
            diff = np.abs(arr[:, :, :3].astype(np.int16) - bg_rgb).max(axis=2)
            bg_mask = diff <= 12
            # Also clear baked-in top/bottom HUD text strips so crisp vector HUD pills render cleanly with zero overlap!
            top_strip = max(0, int(h * 0.085))
            bot_strip = max(0, int(h * 0.045))
            if top_strip > 0:
                bg_mask[:top_strip, :] = True
            if bot_strip > 0:
                bg_mask[h - bot_strip:, :] = True
            arr[bg_mask, 0] = target_col.red()
            arr[bg_mask, 1] = target_col.green()
            arr[bg_mask, 2] = target_col.blue()
            out_img = QImage(arr.data, w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
            return QPixmap.fromImage(out_img)
        except Exception:
            return pm

    def set_pixmap(
        self,
        pm: QPixmap,
        *,
        rendered_zoom: float = 1.0,
        rendered_pan_x: float = 0.0,
        rendered_pan_y: float = 0.0,
    ) -> None:
        self._raw_pixmap = pm
        self._pixmap = self._recolor_pixmap_bg(pm, QColor(self._bg_hex))
        self._rendered_zoom = max(1e-4, float(rendered_zoom))
        self._rendered_pan_x = float(rendered_pan_x)
        self._rendered_pan_y = float(rendered_pan_y)
        self.update()

    def widget_pos_to_part_mm(self, pos: QPoint) -> tuple[float, float] | None:
        """Convert widget pixel coordinates (accounting for zoom & pan) into exact part-local (x_mm, y_mm)."""
        if not self._pixmap or self._pixmap.isNull() or not self._layout_meta:
            return None
        rw = float(self._layout_meta.get("rw_px", 0.0))
        rh = float(self._layout_meta.get("rh_px", 0.0))
        if rw <= 1.0 or rh <= 1.0:
            return None
        rel_zoom = self.zoom_factor / max(1e-4, self._rendered_zoom)
        rel_pan_x = self.pan_x - self._rendered_pan_x * rel_zoom
        rel_pan_y = self.pan_y - self._rendered_pan_y * rel_zoom
        base_fit = min(
            float(self.width()) / max(1.0, float(self._pixmap.width())),
            float(self.height()) / max(1.0, float(self._pixmap.height())),
        )
        eff_scale = max(1e-4, base_fit * rel_zoom)
        pm_x = (pos.x() - (self.width() / 2.0 + rel_pan_x)) / eff_scale + self._pixmap.width() / 2.0
        pm_y = (pos.y() - (self.height() / 2.0 + rel_pan_y)) / eff_scale + self._pixmap.height() / 2.0
        x0 = float(self._layout_meta.get("x0_px", 0.0))
        y0 = float(self._layout_meta.get("y0_px", 0.0))
        ux = (pm_x - x0) / rw
        uy = 1.0 - (pm_y - y0) / rh
        part_w = float(self._layout_meta.get("part_w_mm", 100.0))
        part_h = float(self._layout_meta.get("part_h_mm", 100.0))
        x_cad = float(self._layout_meta.get("x_cad_min", 0.0)) + ux * float(self._layout_meta.get("span_x_mm", part_w))
        y_cad = float(self._layout_meta.get("y_cad_min", 0.0)) + uy * float(self._layout_meta.get("span_y_mm", part_h))
        if self._layout_meta.get("flip_x"):
            x_cad = part_w - x_cad
        return (float(x_cad), float(y_cad))

    def part_mm_to_widget_pos(self, x_mm: float, y_mm: float) -> QPointF | None:
        """Inverse of widget_pos_to_part_mm: project model-space (x_mm, y_mm) onto widget pixels."""
        if not self._pixmap or self._pixmap.isNull() or not self._layout_meta:
            return None
        rw = float(self._layout_meta.get("rw_px", 0.0))
        rh = float(self._layout_meta.get("rh_px", 0.0))
        if rw <= 1.0 or rh <= 1.0:
            return None
        part_w = float(self._layout_meta.get("part_w_mm", 100.0))
        part_h = float(self._layout_meta.get("part_h_mm", 100.0))
        x_cad = (part_w - float(x_mm)) if self._layout_meta.get("flip_x") else float(x_mm)
        y_cad = float(y_mm)
        span_x = max(1e-6, float(self._layout_meta.get("span_x_mm", part_w)))
        span_y = max(1e-6, float(self._layout_meta.get("span_y_mm", part_h)))
        ux = (x_cad - float(self._layout_meta.get("x_cad_min", 0.0))) / span_x
        uy = (y_cad - float(self._layout_meta.get("y_cad_min", 0.0))) / span_y
        x0 = float(self._layout_meta.get("x0_px", 0.0))
        y0 = float(self._layout_meta.get("y0_px", 0.0))
        pm_x = x0 + ux * rw
        pm_y = y0 + (1.0 - uy) * rh
        rel_zoom = self.zoom_factor / max(1e-4, self._rendered_zoom)
        rel_pan_x = self.pan_x - self._rendered_pan_x * rel_zoom
        rel_pan_y = self.pan_y - self._rendered_pan_y * rel_zoom
        base_fit = min(
            float(self.width()) / max(1.0, float(self._pixmap.width())),
            float(self.height()) / max(1.0, float(self._pixmap.height())),
        )
        eff_scale = base_fit * rel_zoom
        wx = (pm_x - self._pixmap.width() / 2.0) * eff_scale + (self.width() / 2.0 + rel_pan_x)
        wy = (pm_y - self._pixmap.height() / 2.0) * eff_scale + (self.height() / 2.0 + rel_pan_y)
        return QPointF(wx, wy)

    def _project_gizmo_vec(self, vx: float, vy: float, vz: float) -> tuple[float, float, float]:
        """Project 3D unit axis vector into 2D screen (sx, sy, depth) using current azimuth & elevation."""
        az = math.radians(float(self.azimuth_deg))
        el = math.radians(float(self.elevation_deg))
        # Rotate around Z by azimuth
        x1 = vx * math.cos(az) - vy * math.sin(az)
        y1 = vx * math.sin(az) + vy * math.cos(az)
        z1 = vz
        # Pitch by elevation
        sx = x1
        sy = -(y1 * math.sin(el) + z1 * math.cos(el))
        depth = -y1 * math.cos(el) + z1 * math.sin(el)
        return (sx, sy, depth)

    def _draw_orientation_gizmo(self, painter: QPainter) -> None:
        """Draw Blender-style 3D orientation gizmo (+X/-X, +Y/-Y, +Z/-Z) + Front/Back/Top/Fit pills in top-right."""
        self._gizmo_hits = []
        self._pill_hits = []
        w = self.width()
        if w < 220 or self.height() < 180:
            return

        cx = float(w - 72)
        cy = 68.0
        radius = 34.0

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        # Subtle circular backdrop
        painter.setPen(QPen(QColor(71, 85, 105, 150), 1.0))
        painter.setBrush(QColor(15, 23, 42, 185))
        painter.drawEllipse(QPointF(cx, cy), radius + 14.0, radius + 14.0)

        axes = [
            ("+X", "X", (1.0, 0.0, 0.0), QColor("#ef4444"), True),
            ("-X", "-X", (-1.0, 0.0, 0.0), QColor("#991b1b"), False),
            ("+Y", "Y", (0.0, 1.0, 0.0), QColor("#22c55e"), True),
            ("-Y", "-Y", (0.0, -1.0, 0.0), QColor("#166534"), False),
            ("+Z", "Z", (0.0, 0.0, 1.0), QColor("#3b82f6"), True),
            ("-Z", "-Z", (0.0, 0.0, -1.0), QColor("#1e40af"), False),
        ]
        projected = []
        for preset, lbl, (vx, vy, vz), col, is_pos in axes:
            sx, sy, depth = self._project_gizmo_vec(vx, vy, vz)
            px = cx + sx * radius
            py = cy + sy * radius
            projected.append((depth, preset, lbl, px, py, col, is_pos))

        # Sort back-to-front by depth
        projected.sort(key=lambda item: item[0])

        font = QFont("Helvetica Neue", 8)
        font.setBold(True)
        painter.setFont(font)

        for depth, preset, lbl, px, py, col, is_pos in projected:
            if is_pos:
                painter.setPen(QPen(col, 2.2))
                painter.drawLine(QPointF(cx, cy), QPointF(px, py))
            dot_r = 10.5 if is_pos else 8.0
            fill_col = col if is_pos else QColor(col.red(), col.green(), col.blue(), 175)
            painter.setPen(QPen(QColor("#f8fafc") if is_pos else QColor("#94a3b8"), 1.0))
            painter.setBrush(fill_col)
            painter.drawEllipse(QPointF(px, py), dot_r, dot_r)
            painter.setPen(QColor("#ffffff"))
            painter.drawText(QRectF(px - dot_r, py - dot_r, dot_r * 2.0, dot_r * 2.0), Qt.AlignmentFlag.AlignCenter, lbl)
            self._gizmo_hits.append((preset, px, py, dot_r + 3.0))

        # High-contrast Face & Camera pill directly under the gizmo (NO duplicate Front/Back/Fit buttons!)
        cap_font = QFont("Helvetica Neue", 8)
        cap_font.setBold(True)
        painter.setFont(cap_font)
        flip_lbl = str(self._physical_hud.get("flip_label", "Flip: X-Center"))
        face_lbl = str(self._active_face or self._physical_hud.get("active_face", "front")).upper()
        cap_text = f"{face_lbl} · {flip_lbl} · Az {self.azimuth_deg:.0f}° El {self.elevation_deg:.0f}°"
        fm = painter.fontMetrics()
        cap_w = fm.horizontalAdvance(cap_text) + 16.0
        cap_h = 20.0
        cap_x = float(w) - cap_w - 10.0
        cap_y = cy + radius + 16.0
        bg_c = QColor(self._bg_hex)
        is_light_bg = (0.299 * bg_c.red() + 0.587 * bg_c.green() + 0.114 * bg_c.blue()) > 145
        painter.setPen(QPen(QColor("#cbd5e1") if is_light_bg else QColor("#475569"), 1.0))
        painter.setBrush(QColor(255, 255, 255, 232) if is_light_bg else QColor(15, 23, 42, 224))
        painter.drawRoundedRect(QRectF(cap_x, cap_y, cap_w, cap_h), 5.0, 5.0)
        painter.setPen(QColor("#0f172a") if is_light_bg else QColor("#f8fafc"))
        painter.drawText(QRectF(cap_x, cap_y, cap_w, cap_h), Qt.AlignmentFlag.AlignCenter, cap_text)
        painter.restore()

    def _draw_physical_hud(self, painter: QPainter) -> None:
        """Draw high-contrast, always-visible Physical Specs HUD in bottom-left."""
        if not self._physical_hud or self.width() < 260 or self.height() < 160:
            return
        lines: list[tuple[str, QColor]] = [("DIMENSIONS & STOCK (LIVE MODEL)", QColor("#38bdf8"))]
        fin_str = self._physical_hud.get("finished_str")
        if fin_str:
            lines.append((fin_str, QColor("#f8fafc")))
        stock_str = self._physical_hud.get("stock_str")
        if stock_str:
            is_prov = bool(self._physical_hud.get("stock_provisional", True))
            lines.append((stock_str, QColor("#fbbf24") if is_prov else QColor("#34d399")))
        depth_str = self._physical_hud.get("depth_str")
        if depth_str:
            lines.append((depth_str, QColor("#e2e8f0")))
        web_str = self._physical_hud.get("web_str")
        if web_str:
            min_w = float(self._physical_hud.get("min_web_mm", 99.0))
            col = QColor("#f87171") if min_w < 3.0 else (QColor("#fbbf24") if min_w < 6.0 else QColor("#34d399"))
            lines.append((web_str, col))
        if len(lines) <= 1:
            return

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Menlo", 9)
        painter.setFont(font)
        fm = painter.fontMetrics()
        max_tw = max(fm.horizontalAdvance(t) for t, _ in lines)
        line_h = fm.height() + 3
        pad_x = 12
        pad_y = 8
        box_w = max_tw + pad_x * 2
        box_h = len(lines) * line_h + pad_y * 2
        bx = 12.0
        by = float(self.height()) - box_h - 12.0

        painter.setPen(QPen(QColor("#38bdf8"), 1.4))
        painter.setBrush(QColor(15, 23, 42, 232))
        painter.drawRoundedRect(QRectF(bx, by, box_w, box_h), 8.0, 8.0)

        for i, (txt, col) in enumerate(lines):
            if i == 0:
                hdr_font = QFont("Helvetica Neue", 8)
                hdr_font.setBold(True)
                painter.setFont(hdr_font)
            else:
                painter.setFont(font)
            painter.setPen(col)
            painter.drawText(int(bx + pad_x), int(by + pad_y + (i + 1) * line_h - 4), txt)
        painter.restore()

    def _draw_measure_and_hole_overlays(self, painter: QPainter) -> None:
        """Draw model-geometry hole highlight polygon, single-point probe, and 2-point span line."""
        if self._layout_meta.get("mode") in ("section", "pro_depth_triptych", "toolpath_sim"):
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        font = QFont("Helvetica Neue", 8)
        font.setBold(True)
        painter.setFont(font)

        # 1. Highlighted hole polygon (from #1..#25 selector or hole click)
        if len(self._highlight_hole_pts_mm) >= 3:
            poly = QPolygonF()
            for x_mm, y_mm in self._highlight_hole_pts_mm:
                pt = self.part_mm_to_widget_pos(x_mm, y_mm)
                if pt is not None:
                    poly.append(pt)
            if len(poly) >= 3:
                painter.setPen(QPen(QColor("#f59e0b"), 2.4))
                painter.setBrush(QColor(245, 158, 11, 55))
                painter.drawPolygon(poly)
            if self._highlight_hole_center_mm is not None:
                cpt = self.part_mm_to_widget_pos(*self._highlight_hole_center_mm)
                if cpt is not None:
                    painter.setPen(QPen(QColor("#fde047"), 1.6))
                    painter.drawLine(QPointF(cpt.x() - 7, cpt.y()), QPointF(cpt.x() + 7, cpt.y()))
                    painter.drawLine(QPointF(cpt.x(), cpt.y() - 7), QPointF(cpt.x(), cpt.y() + 7))
                    if self._highlight_hole_label:
                        fm = painter.fontMetrics()
                        tw = fm.horizontalAdvance(self._highlight_hole_label) + 12
                        th = fm.height() + 6
                        rect = QRectF(cpt.x() + 10, cpt.y() - th - 4, tw, th)
                        painter.setPen(QPen(QColor("#f59e0b"), 1.2))
                        painter.setBrush(QColor(15, 23, 42, 225))
                        painter.drawRoundedRect(rect, 4.0, 4.0)
                        painter.setPen(QColor("#fef08a"))
                        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._highlight_hole_label)

        # 2. Single-point measurement marker
        if self._measure_point_mm is not None:
            pt = self.part_mm_to_widget_pos(*self._measure_point_mm)
            if pt is not None:
                painter.setPen(QPen(QColor("#38bdf8"), 2.0))
                painter.drawEllipse(pt, 5.5, 5.5)
                painter.drawLine(QPointF(pt.x() - 9, pt.y()), QPointF(pt.x() + 9, pt.y()))
                painter.drawLine(QPointF(pt.x(), pt.y() - 9), QPointF(pt.x(), pt.y() + 9))
                if self._measure_point_label:
                    fm = painter.fontMetrics()
                    tw = fm.horizontalAdvance(self._measure_point_label) + 12
                    th = fm.height() + 6
                    rect = QRectF(pt.x() + 10, pt.y() + 6, tw, th)
                    painter.setPen(QPen(QColor("#38bdf8"), 1.2))
                    painter.setBrush(QColor(15, 23, 42, 225))
                    painter.drawRoundedRect(rect, 4.0, 4.0)
                    painter.setPen(QColor("#e0f2fe"))
                    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._measure_point_label)

        # 3. Two-point distance span line
        if self._measure_span_mm is not None:
            p0 = self.part_mm_to_widget_pos(*self._measure_span_mm[0])
            p1 = self.part_mm_to_widget_pos(*self._measure_span_mm[1])
            if p0 is not None and p1 is not None:
                painter.setPen(QPen(QColor("#22d3ee"), 2.2))
                painter.drawLine(p0, p1)
                painter.setBrush(QColor("#22d3ee"))
                painter.drawEllipse(p0, 4.0, 4.0)
                painter.drawEllipse(p1, 4.0, 4.0)
                if self._measure_span_label:
                    mid = QPointF((p0.x() + p1.x()) / 2.0, (p0.y() + p1.y()) / 2.0)
                    fm = painter.fontMetrics()
                    tw = fm.horizontalAdvance(self._measure_span_label) + 12
                    th = fm.height() + 6
                    rect = QRectF(mid.x() - tw / 2.0, mid.y() - th - 6, tw, th)
                    painter.setPen(QPen(QColor("#22d3ee"), 1.2))
                    painter.setBrush(QColor(15, 23, 42, 230))
                    painter.drawRoundedRect(rect, 4.0, 4.0)
                    painter.setPen(QColor("#cffafe"))
                    painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, self._measure_span_label)

        painter.restore()

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.fillRect(self.rect(), QColor(self._bg_hex))
        if not self._pixmap or self._pixmap.isNull():
            self._draw_physical_hud(painter)
            return
        painter.save()
        if self._layout_meta.get("mode") == "toolpath_sim":
            # Draw Toolpath & Material-Removal Preview ONCE with interactive zoom + pan and clean HUD only
            base_fit = min(
                float(self.width() - 24) / max(1.0, float(self._pixmap.width())),
                float(self.height() - 78) / max(1.0, float(self._pixmap.height())),
            )
            eff_scale = max(0.05, base_fit * float(self.zoom_factor))
            painter.translate(self.width() / 2.0 + float(self.pan_x), self.height() / 2.0 + 4.0 + float(self.pan_y))
            painter.scale(eff_scale, eff_scale)
            painter.drawPixmap(-self._pixmap.width() / 2.0, -self._pixmap.height() / 2.0, self._pixmap)
            painter.restore()
            if self._static_preview_banner:
                b_font = QFont("Helvetica Neue", 9)
                b_font.setBold(True)
                painter.setFont(b_font)
                bw = min(self.width() - 24, max(320, painter.fontMetrics().horizontalAdvance(self._static_preview_banner) + 28))
                bx = (self.width() - bw) // 2
                painter.setPen(QPen(QColor("#38bdf8"), 1.5))
                painter.setBrush(QBrush(QColor(15, 23, 42, 235)))
                painter.drawRoundedRect(QRectF(bx, 8, bw, 26), 6, 6)
                painter.setPen(QPen(QColor("#e0f2fe")))
                painter.drawText(QRectF(bx, 8, bw, 26), Qt.AlignmentFlag.AlignCenter, self._static_preview_banner)
            # Clean legend pill at bottom-left
            l_font = QFont("Helvetica Neue", 8)
            painter.setFont(l_font)
            leg = f"Zoom: {self.zoom_factor:.2f}x (Scroll/Pinch to Zoom · Drag to Pan) · Green: Cut (G1) · Cyan: Rapid (G0) · Red: Gouge"
            lw = min(self.width() - 24, painter.fontMetrics().horizontalAdvance(leg) + 20)
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.setBrush(QBrush(QColor(15, 23, 42, 228)))
            painter.drawRoundedRect(QRectF(12, self.height() - 30, lw, 22), 5, 5)
            painter.setPen(QPen(QColor("#e2e8f0")))
            painter.drawText(QRectF(12, self.height() - 30, lw, 22), Qt.AlignmentFlag.AlignCenter, leg)
            return

        if self._layout_meta.get("mode") == "pro_depth_triptych":
            # Interactive zoom + pan on Pro Depth 3-Panel Preview so user can inspect eyes/hands up close!
            base_fit = min(
                float(self.width() - 16) / max(1.0, float(self._pixmap.width())),
                float(self.height() - 40) / max(1.0, float(self._pixmap.height())),
            )
            eff_scale = max(0.05, base_fit * float(self.zoom_factor))
            painter.translate(self.width() / 2.0 + float(self.pan_x), self.height() / 2.0 - 8.0 + float(self.pan_y))
            painter.scale(eff_scale, eff_scale)
            painter.drawPixmap(-self._pixmap.width() / 2.0, -self._pixmap.height() / 2.0, self._pixmap)
            painter.restore()
            l_font = QFont("Helvetica Neue", 8)
            painter.setFont(l_font)
            leg = f"Zoom: {self.zoom_factor:.2f}x (Scroll/Pinch or +/- to Zoom · Drag to Pan · Fit View to Reset)"
            lw = min(self.width() - 24, painter.fontMetrics().horizontalAdvance(leg) + 20)
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.setBrush(QBrush(QColor(15, 23, 42, 228)))
            painter.drawRoundedRect(QRectF(12, self.height() - 30, lw, 22), 5, 5)
            painter.setPen(QPen(QColor("#e2e8f0")))
            painter.drawText(QRectF(12, self.height() - 30, lw, 22), Qt.AlignmentFlag.AlignCenter, leg)
            return

        is_section = self._layout_meta.get("mode") == "section"
        if is_section:
            fit_sc = min(
                1.0,
                (self.width() - 8.0) / max(1.0, float(self._pixmap.width())),
                (self.height() - 8.0) / max(1.0, float(self._pixmap.height())),
            )
            painter.translate(self.width() / 2.0, self.height() / 2.0)
            painter.scale(fit_sc, fit_sc)
            painter.drawPixmap(-self._pixmap.width() / 2.0, -self._pixmap.height() / 2.0, self._pixmap)
            painter.restore()
            self._draw_physical_hud(painter)
            if self._static_preview_banner:
                bw = min(self.width() - 24, 520)
                bx = (self.width() - bw) // 2
                painter.setPen(QPen(QColor("#f59e0b"), 1.5))
                painter.setBrush(QBrush(QColor(15, 23, 42, 230)))
                painter.drawRoundedRect(QRectF(bx, 10, bw, 28), 6, 6)
                painter.setPen(QPen(QColor("#fef3c7")))
                painter.drawText(QRectF(bx, 10, bw, 28), Qt.AlignmentFlag.AlignCenter, self._static_preview_banner)
            return
        rel_zoom = self.zoom_factor / max(1e-4, self._rendered_zoom)
        rel_pan_x = self.pan_x - self._rendered_pan_x * rel_zoom
        rel_pan_y = self.pan_y - self._rendered_pan_y * rel_zoom
        # Fit rendered pixmap cleanly to widget dimensions (prevents draft-LOD shrinking or resize clipping)
        base_fit = min(
            float(self.width()) / max(1.0, float(self._pixmap.width())),
            float(self.height()) / max(1.0, float(self._pixmap.height())),
        )
        eff_scale = base_fit * rel_zoom
        painter.translate(self.width() / 2.0 + rel_pan_x, self.height() / 2.0 + rel_pan_y)
        painter.scale(eff_scale, eff_scale)
        painter.drawPixmap(-self._pixmap.width() / 2.0, -self._pixmap.height() / 2.0, self._pixmap)
        painter.restore()

        # Overlays in screen space
        self._draw_measure_and_hole_overlays(painter)
        self._draw_orientation_gizmo(painter)
        self._draw_physical_hud(painter)

        # Clean, safe-margin Active Face badge in top-left (synced with self._active_face!)
        face_u = str(self._active_face or "front").upper()
        f_txt = f"{face_u} FACE"
        f_font = QFont("Helvetica Neue", 9)
        f_font.setBold(True)
        painter.setFont(f_font)
        fw = painter.fontMetrics().horizontalAdvance(f_txt) + 18.0
        painter.setPen(QPen(QColor("#38bdf8") if face_u == "FRONT" else QColor("#f59e0b"), 1.2))
        painter.setBrush(QColor(15, 23, 42, 230))
        painter.drawRoundedRect(QRectF(12.0, 10.0, fw, 22.0), 5.0, 5.0)
        painter.setPen(QColor("#f8fafc"))
        painter.drawText(QRectF(12.0, 10.0, fw, 22.0), Qt.AlignmentFlag.AlignCenter, f_txt)

        # Show top-left interaction badge ONLY when an active tool (Measure / Sculpt / Select) is enabled
        mode_labels = {
            "select": "Click Select Contour / Feature",
            "brush": "Brush Select Region",
            "move": "Drag to Move Selected Feature",
            "section": "Drag Section Line",
            "measure_point": "Measure: Click 3D Surface for X/Y/Z/Web",
            "measure_span": "Measure: Click 2 Points for Distance (mm)",
            "measure_hole": "Measure: Click Outer Contour or Hole",
        }
        badge = mode_labels.get(self.interaction_mode, "")
        if badge:
            bg_c = QColor(self._bg_hex)
            is_light_bg = (0.299 * bg_c.red() + 0.587 * bg_c.green() + 0.114 * bg_c.blue()) > 145
            fm = painter.fontMetrics()
            bw = fm.horizontalAdvance(badge) + 18.0
            painter.setPen(QPen(QColor("#cbd5e1") if is_light_bg else QColor("#475569"), 1.0))
            painter.setBrush(QColor(255, 255, 255, 232) if is_light_bg else QColor(15, 23, 42, 224))
            painter.drawRoundedRect(QRectF(12.0, 10.0, bw, 22.0), 5.0, 5.0)
            painter.setPen(QPen(QColor("#0f172a") if is_light_bg else QColor("#f8fafc")))
            painter.drawText(QRectF(12.0, 10.0, bw, 22.0), Qt.AlignmentFlag.AlignCenter, badge)

        # Draw visible physical-scale brush cursor circle when painting/sculpting on clay
        if self.interaction_mode in ("brush", "brush_erase") and self._hover_pos is not None:
            pw_mm = max(10.0, float(self._layout_meta.get("part_w_mm", 190.0) or 190.0))
            img_w_px = float(self._pixmap.width()) if (self._pixmap and not self._pixmap.isNull()) else float(max(1, self.width()))
            px_per_mm = (img_w_px / pw_mm) * float(self.zoom_factor)
            rad_px = max(8.0, min(140.0, float(self._brush_radius_mm) * px_per_mm))
            col = QColor("#a855f7") if self.interaction_mode == "brush" else QColor("#ef4444")
            painter.setPen(QPen(col, 2.0, Qt.PenStyle.SolidLine))
            painter.setBrush(QColor(col.red(), col.green(), col.blue(), 32))
            painter.drawEllipse(QPointF(self._hover_pos), rad_px, rad_px)
            painter.setPen(QPen(QColor("#ffffff"), 1.0, Qt.PenStyle.DashLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QPointF(self._hover_pos), max(4.0, rad_px - 2.0), max(4.0, rad_px - 2.0))

    def _toolpath_sim_uv_at_pos(self, pos: QPointF) -> tuple[float, float] | None:
        if self._layout_meta.get("mode") != "toolpath_sim" or not self._pixmap or self._pixmap.isNull():
            return None
        base_fit = min(
            float(self.width() - 24) / max(1.0, float(self._pixmap.width())),
            float(self.height() - 78) / max(1.0, float(self._pixmap.height())),
        )
        eff_scale = max(0.05, base_fit * float(self.zoom_factor))
        cx = self.width() / 2.0 + float(self.pan_x)
        cy = self.height() / 2.0 + 4.0 + float(self.pan_y)
        px = (pos.x() - cx) / eff_scale + self._pixmap.width() / 2.0
        py = (pos.y() - cy) / eff_scale + self._pixmap.height() / 2.0
        u = px / max(1.0, float(self._pixmap.width()))
        v = py / max(1.0, float(self._pixmap.height()))
        if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
            return u, v
        return None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        uv = self._toolpath_sim_uv_at_pos(event.position())
        if uv is not None:
            self.toolpath_sim_double_clicked.emit(uv[0], uv[1])
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def _hit_test_gizmo(self, pos: QPoint) -> str | None:
        """Return preset name if user clicked a Blender gizmo axis or Front/Back/Top/Fit pill."""
        if self._layout_meta.get("mode") in ("section", "pro_depth_triptych", "toolpath_sim"):
            return None
        px, py = float(pos.x()), float(pos.y())
        # Check frontmost gizmo spheres first (reverse of back-to-front draw order)
        for preset, cx, cy, rad in reversed(self._gizmo_hits):
            if (px - cx) ** 2 + (py - cy) ** 2 <= rad ** 2:
                return preset
        for pid, rect in self._pill_hits:
            if rect.contains(px, py):
                return pid
        return None

    def _apply_zoom_at_point(self, factor: float, pos: QPointF) -> None:
        """Smoothly zoom toward pointer `pos` with safe limits [0.35x .. 12.0x] and debounced full-res refine."""
        factor = max(0.5, min(2.0, float(factor)))
        new_zoom = max(0.35, min(12.0, self.zoom_factor * factor))
        if abs(new_zoom - self.zoom_factor) < 1e-4:
            return
        scale_ratio = new_zoom / max(1e-4, self.zoom_factor)
        cx = pos.x() - self.width() / 2.0 - self.pan_x
        cy = pos.y() - self.height() / 2.0 - self.pan_y
        self.pan_x -= cx * (scale_ratio - 1.0)
        self.pan_y -= cy * (scale_ratio - 1.0)
        self.zoom_factor = new_zoom
        self.update()
        if self._layout_meta.get("mode") not in ("toolpath_sim", "pro_depth_triptych"):
            self._rerender_timer.start(130)

    def event(self, ev: QEvent) -> bool:  # noqa: N802
        """Handle native macOS trackpad pinch-to-zoom (QNativeGestureEvent) reliably toward the pointer."""
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                val = float(ev.value())
                if abs(val) > 1e-5:
                    factor = max(0.70, min(1.45, 1.0 + val))
                    self._apply_zoom_at_point(factor, ev.position())
                    ev.accept()
                    return True
        return super().event(ev)

    def resizeEvent(self, event: QResizeEvent) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._pixmap is not None and not self._pixmap.isNull():
            self._rerender_timer.start(110)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        px_delta = event.pixelDelta()
        ang_delta = event.angleDelta()
        has_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)

        # Shift + two-finger scroll pans smoothly
        if has_shift:
            dx = px_delta.x() if not px_delta.isNull() else (ang_delta.x() * 0.25)
            dy = px_delta.y() if not px_delta.isNull() else (ang_delta.y() * 0.25)
            self.pan_x += dx
            self.pan_y += dy
            self.update()
            self._rerender_timer.start(130)
            event.accept()
            return

        # Native macOS two-finger vertical trackpad scroll zooms smoothly toward the pointer
        if not px_delta.isNull() and px_delta.y() != 0:
            dy = float(px_delta.y())
            factor = math.exp(max(-120.0, min(120.0, dy)) * 0.0045)
            self._apply_zoom_at_point(factor, event.position())
            event.accept()
            return

        # Mouse wheel / discrete scroll notches zoom toward the pointer
        delta = ang_delta.y()
        if delta == 0:
            return
        steps = float(delta) / 120.0
        factor = 1.15 ** max(-4.0, min(4.0, steps))
        self._apply_zoom_at_point(factor, event.position())
        event.accept()

    def _hit_test_section(self, pos: QPoint) -> tuple[str, float, float] | None:
        """Hit-test interactive Section view panels: graph probe, Front thumbnail slice drag, or Back thumbnail slice drag."""
        if not self._pixmap or self._pixmap.isNull() or self._layout_meta.get("mode") != "section":
            return None
        fit_sc = min(
            1.0,
            (self.width() - 8.0) / max(1.0, float(self._pixmap.width())),
            (self.height() - 8.0) / max(1.0, float(self._pixmap.height())),
        )
        pm_x = (pos.x() - self.width() / 2.0) / max(1e-4, fit_sc) + self._pixmap.width() / 2.0
        pm_y = (pos.y() - self.height() / 2.0) / max(1e-4, fit_sc) + self._pixmap.height() / 2.0
        for kind, key in (("probe", "graph_rect"), ("slice_front", "front_thumb_rect"), ("slice_back", "back_thumb_rect")):
            r = self._layout_meta.get(key)
            if isinstance(r, (list, tuple)) and len(r) == 4:
                x0, y0, rw, rh = [float(v) for v in r]
                if rw > 4 and rh > 4 and (x0 <= pm_x <= x0 + rw) and (y0 <= pm_y <= y0 + rh):
                    u = max(0.0, min(1.0, (pm_x - x0) / rw))
                    v = max(0.0, min(1.0, 1.0 - (pm_y - y0) / rh))
                    return (kind, u, v)
        return None

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            gizmo_hit = self._hit_test_gizmo(event.pos())
            if gizmo_hit is not None:
                self._is_dragging = False
                self._interactive_lod_active = False
                self.orientation_preset_clicked.emit(gizmo_hit)
                return

        self._is_dragging = True
        self._last_mouse_pos = event.pos()
        is_pan_btn = (event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton)) or bool(
            event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        )
        self._pan_mode = is_pan_btn
        if not is_pan_btn and event.button() == Qt.MouseButton.LeftButton:
            sec_hit = self._hit_test_section(event.pos())
            if sec_hit is not None:
                self._section_drag_kind = sec_hit[0]
                self.section_interacted.emit(sec_hit[0], sec_hit[1], sec_hit[2])
                return
            self._section_drag_kind = None
            if self.interaction_mode in ("measure_point", "measure_span", "measure_hole"):
                pt_mm = self.widget_pos_to_part_mm(event.pos())
                if pt_mm is not None:
                    self.measure_clicked.emit(pt_mm[0], pt_mm[1])
                self._is_dragging = False
                return
            if self.interaction_mode == "select":
                pt_mm = self.widget_pos_to_part_mm(event.pos())
                if pt_mm is not None:
                    self.part_clicked.emit(pt_mm[0], pt_mm[1])
                self._is_dragging = False
                return
            if self.interaction_mode in ("brush", "brush_erase"):
                pt_mm = self.widget_pos_to_part_mm(event.pos())
                if pt_mm is not None:
                    self._last_brush_dab_pos = event.pos()
                    self.part_clicked.emit(pt_mm[0], pt_mm[1])
                return
            elif self.interaction_mode == "lasso":
                pt_mm = self.widget_pos_to_part_mm(event.pos())
                self._lasso_pts_mm = [pt_mm] if pt_mm is not None else []
                self._lasso_pts_px = [event.pos()]
                return
            elif self.interaction_mode in ("move", "section"):
                self._drag_start_part_mm = self.widget_pos_to_part_mm(event.pos())
                self._drag_curr_part_mm = self._drag_start_part_mm
                return

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self._hover_pos = event.pos()
        if self.interaction_mode in ("brush", "brush_erase"):
            self.update()
        if not self._is_dragging or not self._last_mouse_pos:
            uv = self._toolpath_sim_uv_at_pos(event.position())
            if uv is not None:
                self.toolpath_sim_hovered.emit(uv[0], uv[1])
            return
        dx = event.pos().x() - self._last_mouse_pos.x()
        dy = event.pos().y() - self._last_mouse_pos.y()
        self._last_mouse_pos = event.pos()

        if self._pan_mode or self._layout_meta.get("mode") in ("toolpath_sim", "pro_depth_triptych"):
            self.pan_x += dx
            self.pan_y += dy
            self.update()
            if self._layout_meta.get("mode") not in ("toolpath_sim", "pro_depth_triptych"):
                self._rerender_timer.start(130)
        elif getattr(self, "_section_drag_kind", None):
            sec_hit = self._hit_test_section(event.pos())
            if sec_hit is not None:
                self.section_interacted.emit(sec_hit[0], sec_hit[1], sec_hit[2])
        elif self.interaction_mode in ("brush", "brush_erase"):
            last_p = getattr(self, "_last_brush_dab_pos", None)
            if last_p is None or (abs(event.pos().x() - last_p.x()) + abs(event.pos().y() - last_p.y())) >= 14:
                pt_mm = self.widget_pos_to_part_mm(event.pos())
                if pt_mm is not None:
                    self._last_brush_dab_pos = event.pos()
                    self.part_clicked.emit(pt_mm[0], pt_mm[1])
            self.update()
        elif self.interaction_mode == "lasso":
            pt_mm = self.widget_pos_to_part_mm(event.pos())
            if pt_mm is not None:
                self._lasso_pts_mm.append(pt_mm)
                self._lasso_pts_px.append(event.pos())
            self.update()
        elif self.interaction_mode in ("move", "section"):
            self._drag_curr_part_mm = self.widget_pos_to_part_mm(event.pos())
            self.update()
        else:
            self.azimuth_deg = (self.azimuth_deg + dx * 0.45) % 360.0
            self.elevation_deg = max(5.0, min(89.5, self.elevation_deg + dy * 0.38))
            self._request_draft_update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        was_orbiting = bool(self._interactive_lod_active)
        if self._is_dragging and not self._pan_mode:
            if self.interaction_mode == "lasso" and len(self._lasso_pts_mm) >= 3:
                self.lasso_completed.emit(list(self._lasso_pts_mm))
                self._lasso_pts_mm = []
                self._lasso_pts_px = []
            elif self.interaction_mode in ("move", "section"):
                end_mm = self.widget_pos_to_part_mm(event.pos()) or self._drag_curr_part_mm
                if self._drag_start_part_mm is not None and end_mm is not None:
                    self.part_dragged.emit(
                        self._drag_start_part_mm[0],
                        self._drag_start_part_mm[1],
                        end_mm[0],
                        end_mm[1],
                    )
        self._is_dragging = False
        self._last_mouse_pos = None
        self._drag_start_part_mm = None
        self._drag_curr_part_mm = None
        self._pan_mode = False
        if was_orbiting:
            # Trigger crisp full-detail refine right after drag release
            self._rerender_timer.start(80)

    def zoom_in(self) -> None:
        self.zoom_factor = min(16.0, self.zoom_factor * 1.25)
        self.update()
        self._rerender_timer.start(130)

    def zoom_out(self) -> None:
        self.zoom_factor = max(0.35, self.zoom_factor / 1.25)
        self.update()
        self._rerender_timer.start(130)

    def fit_content(self) -> None:
        self._draft_timer.stop()
        self._rerender_timer.stop()
        self._interactive_lod_active = False
        self.zoom_factor = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.azimuth_deg = -26.0
        self.elevation_deg = 46.0
        self.view_changed.emit()
        self.update()
