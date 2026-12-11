"""Interactive Synchronized Sculpt & Region Editing Canvas for Relief Regions Studio.

Aspire-inspired component selection & editing for non-destructive relief masks:
- Clear Select/Edit Region mode: click outline/interior to select, drag inside mask to move,
  drag 8 bounding-box handles to resize (proportional corners by default; Shift = free),
  drag vertices to reshape, Double-Click edge to add vertex, Right-Click / Alt+Click vertex to remove
- Shows only the selected region's editable handles by default, with a toggle to show all outlines
- Clear Locked & Hidden visual feedback (never allows accidental movement of locked/hidden masks)
- Synchronized live 3D raking-light relief + aligned approved source overlay (0..100% opacity)
- Draw Region & Subtract Area: click-to-place polygon points OR drag/freehand lasso,
  Double-Click / Enter to close (rejects empty/<3 pts), Escape to cancel
- Local Sculpt Brushes (Raise, Lower, Smooth, Flatten, Restore) with exact mm-scaled hover cursor
- Safe Zoom & Pan (scroll/pinch zoom toward cursor, Shift+Drag / Middle-Drag / empty-area Drag pan)
  never accidentally moves a region.
"""
from __future__ import annotations

import copy
import math
from typing import Any

import numpy as np
from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QKeyEvent,
    QMouseEvent,
    QNativeGestureEvent,
    QPainter,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QWidget

from cnc_vector_studio.relief.region_layers import ReliefRegionLayer

_BBOX_HANDLES = ("nw", "n", "ne", "e", "se", "s", "sw", "w")


def _point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> tuple[float, float]:
    """Return (distance_px, t_clamped_0_1) from point (px, py) to segment (x1,y1)-(x2,y2)."""
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 < 1e-9:
        return math.hypot(px - x1, py - y1), 0.0
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    qx, qy = x1 + t * dx, y1 + t * dy
    return math.hypot(px - qx, py - qy), t


class ReliefRegionSculptCanvas(QWidget):
    """Dedicated interactive canvas for Relief Regions selection, transform, vertex editing, and local brush sculpting."""

    region_selected = Signal(str)                         # region_id
    region_transform_started = Signal(str)                # region_id (emitted when interactive edit begins)
    region_geometry_changed = Signal(str)                 # region_id (emitted live during move/resize/vertex drag)
    region_transform_apply_requested = Signal()           # Enter while transform pending
    region_transform_cancel_requested = Signal()          # Escape while transform pending
    region_vertex_added = Signal(str, int, float, float)  # (region_id, insert_idx, u, v)
    region_vertex_removed = Signal(str, int)              # (region_id, vertex_idx)
    wand_clicked = Signal(float, float)                   # (u, v) for Magic-Wand color select
    context_menu_requested = Signal(object, object)       # (global_pos: QPoint, hit_info: dict)
    copy_requested = Signal()
    paste_requested = Signal()
    duplicate_requested = Signal()

    polygon_completed = Signal(str, object)               # (mode: "draw_new"|"add_area"|"subtract", poly_uv: list[list[float]])
    polygon_cancelled = Signal()
    draft_state_changed = Signal(bool, str, int)          # (is_unfinished, mode, point_count)
    orbit_angles_changed = Signal(float, float)           # (yaw_deg, pitch_deg)
    brush_stroke_started = Signal()
    brush_dab_requested = Signal(float, float)            # (u, v)
    brush_stroke_finished = Signal()
    cursor_uv_moved = Signal(float, float)                # (u, v)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(260, 260)

        self._relief_pm: QPixmap | None = None
        self._source_pm: QPixmap | None = None
        self._before_after_pm: QPixmap | None = None
        self._orbit_pm: QPixmap | None = None
        self._overlay_opacity: float = 0.30
        self._width_mm: float = 260.0
        self._height_mm: float = 260.0

        self._regions: list[ReliefRegionLayer] = []
        self._selected_region_id: str = ""
        self._section_uv: tuple[float, float, float, float] | None = None
        self.view_mode: str = "overlay"       # "source" | "clay" | "overlay" | "before_after" | "orbit_3d"
        self.show_mask_outline: bool = True
        self.show_section_line: bool = False
        self.show_all_outlines: bool = False
        self.snap_enabled: bool = True
        self._active_snap_u: float | None = None
        self._active_snap_v: float | None = None
        self.transform_pending: bool = False
        self._is_updating_preview: bool = False
        self._before_mode_active: bool = False

        # 3D Orbit camera state
        self.orbit_yaw_deg: float = -30.0
        self.orbit_pitch_deg: float = 36.0
        self._is_orbiting: bool = False
        self._orbit_last: QPointF | None = None

        # Mode: "select" | "draw_new" | "add_area" | "subtract" | "wand" | "wand_add" | "wand_subtract" | "brush_*" | "pan"
        self.mode: str = "select"
        self.brush_diameter_mm: float = 6.0
        self.viewer_z_exag: float = 1.0
        self.max_z_mm: float = 4.0
        self._cursor_z_text: str = ""

        # Zoom / Pan state
        self.zoom_factor: float = 1.0
        self.pan_x: float = 0.0
        self.pan_y: float = 0.0

        # Active drawing / editing state
        self._draft_uv: list[list[float]] = []
        self._mouse_pos: QPointF | None = None
        self._is_panning: bool = False
        self._pan_last: QPointF | None = None
        self._is_brushing: bool = False
        self._is_lasso_dragging: bool = False

        # Active Select/Edit transform state
        self._drag_kind: str = ""  # "" | "vertex" | "move" | "resize"
        self._drag_vertex_idx: int = -1
        self._selected_vertex_idx: int = -1
        self._hover_edge_hit: tuple[int, tuple[float, float]] | None = None
        self._drag_handle: str = ""
        self._drag_start_uv: tuple[float, float] = (0.0, 0.0)
        self._drag_orig_poly: list[list[float]] = []
        self._drag_orig_subs: list[list[list[float]]] = []
        self._drag_orig_bbox: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)

        # Unmistakable floating Unfinished Drawing bar (Finish / Cancel)
        self._draft_bar = QWidget(self)
        self._draft_bar.setStyleSheet(
            "background: rgba(120, 53, 15, 240); border: 1.5px solid #fbbf24; border-radius: 7px;"
        )
        db_lay = QHBoxLayout(self._draft_bar)
        db_lay.setContentsMargins(10, 4, 8, 4)
        db_lay.setSpacing(6)
        self._lbl_draft_bar = QLabel("UNFINISHED DRAWING (0 pts)")
        self._lbl_draft_bar.setStyleSheet("color: #fef3c7; font-size: 11px; font-weight: 700; border: none; background: transparent;")
        self._btn_finish_draft = QPushButton("✓ Finish")
        self._btn_finish_draft.setStyleSheet("background: #15803d; color: white; font-weight: 700; padding: 3px 10px; border-radius: 4px; border: none;")
        self._btn_finish_draft.clicked.connect(self.finish_draft_polygon)
        self._btn_cancel_draft = QPushButton("✕ Cancel")
        self._btn_cancel_draft.setStyleSheet("background: #b91c1c; color: white; font-weight: 700; padding: 3px 10px; border-radius: 4px; border: none;")
        self._btn_cancel_draft.clicked.connect(self.cancel_draft_polygon)
        db_lay.addWidget(self._lbl_draft_bar)
        db_lay.addWidget(self._btn_finish_draft)
        db_lay.addWidget(self._btn_cancel_draft)
        self._draft_bar.hide()

    # =========================================================================
    # DATA & VIEW STATE SETTERS
    # =========================================================================

    def set_images(
        self,
        relief_rgb: np.ndarray,
        source_rgb: np.ndarray | None,
        *,
        width_mm: float,
        height_mm: float,
        max_z_mm: float,
        viewer_z_exag: float = 1.0,
    ) -> None:
        self._width_mm = max(1.0, float(width_mm))
        self._height_mm = max(1.0, float(height_mm))
        self.max_z_mm = max(0.1, float(max_z_mm))
        self.viewer_z_exag = float(viewer_z_exag)
        self._relief_pm = self._rgb_to_pixmap(relief_rgb)
        if source_rgb is not None:
            self._source_pm = self._rgb_to_pixmap(source_rgb[:, :, :3])
        self.update()

    @staticmethod
    def _rgb_to_pixmap(rgb: np.ndarray) -> QPixmap:
        arr = np.ascontiguousarray(rgb, dtype=np.uint8)
        h, w, ch = arr.shape
        fmt = QImage.Format.Format_RGBA8888 if ch == 4 else QImage.Format.Format_RGB888
        qimg = QImage(arr.data, w, h, ch * w, fmt).copy()
        return QPixmap.fromImage(qimg)

    def set_regions(
        self,
        regions: list[ReliefRegionLayer],
        selected_id: str,
        section_uv: tuple[float, float, float, float] | None = None,
    ) -> None:
        self._regions = list(regions)
        if selected_id != self._selected_region_id:
            self._selected_vertex_idx = -1
        self._selected_region_id = selected_id
        self._section_uv = section_uv
        self.update()

    def set_before_after_image(self, rgb: np.ndarray | None) -> None:
        self._before_after_pm = self._rgb_to_pixmap(rgb) if rgb is not None else None
        self.update()

    def set_orbit_image(self, rgb: np.ndarray | None) -> None:
        self._orbit_pm = self._rgb_to_pixmap(rgb) if rgb is not None else None
        self.update()

    def set_view_mode(self, mode: str) -> None:
        new_mode = mode if mode in ("source", "clay", "overlay", "before_after", "orbit_3d") else "overlay"
        # Never leave stray unfinished drawing lines when switching to clean preview modes
        if new_mode in ("before_after", "orbit_3d") and (self._draft_uv or self.mode in ("draw_new", "add_area", "subtract")):
            self.cancel_draft_polygon()
        self.view_mode = new_mode
        if self.view_mode == "orbit_3d":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif self.mode == "select":
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self.update()

    def set_show_mask_outline(self, show: bool) -> None:
        self.show_mask_outline = bool(show)
        self.update()

    def set_show_section_line(self, show: bool) -> None:
        self.show_section_line = bool(show)
        self.update()

    def set_updating_preview(self, updating: bool) -> None:
        self._is_updating_preview = bool(updating)
        self.update()

    def set_before_mode_active(self, active: bool) -> None:
        self._before_mode_active = bool(active)
        self.update()

    def set_show_all_outlines(self, show: bool) -> None:
        self.show_all_outlines = bool(show)
        self.update()

    def set_transform_pending(self, pending: bool) -> None:
        self.transform_pending = bool(pending)
        self.update()

    def set_overlay_opacity(self, opacity: float) -> None:
        self._overlay_opacity = max(0.0, min(1.0, float(opacity)))
        self.update()

    def set_cursor_z_text(self, text: str) -> None:
        self._cursor_z_text = text
        self.update()

    def set_mode(self, mode: str) -> None:
        self.mode = mode
        self._draft_uv.clear()
        self._is_brushing = False
        self._is_lasso_dragging = False
        self._drag_kind = ""
        self._drag_vertex_idx = -1
        self._drag_handle = ""
        if mode in ("draw_new", "add_area", "subtract", "wand", "wand_add", "wand_subtract"):
            self.setCursor(Qt.CursorShape.CrossCursor)
        elif mode == "pan":
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif mode.startswith("brush_"):
            self.setCursor(Qt.CursorShape.BlankCursor)
        else:
            self.setCursor(Qt.CursorShape.ArrowCursor)
        self._sync_draft_bar()
        self.setFocus()
        self.update()

    def _sync_draft_bar(self) -> None:
        is_draw_mode = self.mode in ("draw_new", "add_area", "subtract")
        n_pts = len(self._draft_uv)
        # Only show the "UNFINISHED DRAWING" warning bar once the user has actually placed >= 1 point!
        show_bar = is_draw_mode and n_pts > 0
        if show_bar:
            label_map = {
                "draw_new": "UNFINISHED NEW MASK",
                "add_area": "UNFINISHED ADD TO MASK",
                "subtract": "UNFINISHED SUBTRACT AREA",
            }
            tag = label_map.get(self.mode, "UNFINISHED DRAWING")
            self._lbl_draft_bar.setText(f"⚠ {tag} ({n_pts} pts)")
            can_finish = n_pts >= 3
            self._btn_finish_draft.setEnabled(can_finish)
            self._btn_finish_draft.setText("✓ Finish" if can_finish else f"✓ Finish ({3 - n_pts} more)")
            self._btn_finish_draft.setStyleSheet(
                "background: #15803d; color: white; font-weight: 700; padding: 3px 10px; border-radius: 4px; border: none;"
                if can_finish
                else "background: #64748b; color: #cbd5e1; font-weight: 600; padding: 3px 10px; border-radius: 4px; border: none;"
            )
            self._draft_bar.adjustSize()
            bx = max(10, (self.width() - self._draft_bar.width()) // 2)
            self._draft_bar.move(bx, 38)
            self._draft_bar.show()
            self._draft_bar.raise_()
        else:
            self._draft_bar.hide()
        self.draft_state_changed.emit(bool(show_bar), self.mode, int(n_pts))

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        if self._draft_bar.isVisible():
            bx = max(10, (self.width() - self._draft_bar.width()) // 2)
            self._draft_bar.move(bx, 38)

    def finish_draft_polygon(self) -> None:
        self._finish_draft_polygon()

    def cancel_draft_polygon(self) -> None:
        self._draft_uv.clear()
        self._is_lasso_dragging = False
        if self.mode in ("draw_new", "add_area", "subtract", "wand", "wand_add", "wand_subtract") or self.mode.startswith("brush_"):
            self.set_mode("select")
            self.polygon_cancelled.emit()
        else:
            self._sync_draft_bar()
            self.update()

    def zoom_in(self) -> None:
        self.zoom_factor = min(14.0, self.zoom_factor * 1.25)
        self.update()

    def zoom_out(self) -> None:
        self.zoom_factor = max(0.4, self.zoom_factor / 1.25)
        self.update()

    def fit_content(self) -> None:
        self.zoom_factor = 1.0
        self.pan_x = 0.0
        self.pan_y = 0.0
        self.update()

    def zoom_to_selection(self) -> None:
        """Aspire-style Zoom to Selection: centers and zooms cleanly onto the selected region mask."""
        sel = self._selected_region_obj()
        if sel is None or not sel.visible or len(sel.polygon_uv) < 3 or not self._relief_pm or self._relief_pm.isNull():
            self.fit_content()
            return
        bb = self._region_uv_bbox(sel)
        if bb is None:
            self.fit_content()
            return
        u0, v0, u1, v1 = bb
        span = max(0.05, max(u1 - u0, v1 - v0))
        self.zoom_factor = max(1.0, min(10.0, 0.55 / span))
        # Compute pan to center (cu, cv) in widget
        cu, cv = (u0 + u1) * 0.5, (v0 + v1) * 0.5
        self.pan_x = 0.0
        self.pan_y = 0.0
        r = self._image_rect()
        pt = QPointF(r.left() + cu * r.width(), r.top() + cv * r.height())
        self.pan_x = self.width() * 0.5 - pt.x()
        self.pan_y = (self.height() * 0.5 + 4.0) - pt.y()
        self.update()

    # =========================================================================
    # EXACT SCREEN <-> UV COORDINATE MAPPING & BBOX HELPERS
    # =========================================================================

    def _image_rect(self) -> QRectF:
        if not self._relief_pm or self._relief_pm.isNull():
            return QRectF(0, 0, 1, 1)
        pw = float(self._relief_pm.width())
        ph = float(self._relief_pm.height())
        base_fit = min(
            float(max(40, self.width() - 28)) / max(1.0, pw),
            float(max(40, self.height() - 78)) / max(1.0, ph),
        )
        sc = max(0.05, base_fit * float(self.zoom_factor))
        dw, dh = pw * sc, ph * sc
        cx = self.width() * 0.5 + float(self.pan_x)
        cy = self.height() * 0.5 + 4.0 + float(self.pan_y)
        return QRectF(cx - dw * 0.5, cy - dh * 0.5, dw, dh)

    def widget_to_uv(self, pos: QPointF, *, clamp: bool = False) -> tuple[float, float] | None:
        r = self._image_rect()
        if r.width() < 2 or r.height() < 2:
            return None
        u = (pos.x() - r.left()) / r.width()
        v = (pos.y() - r.top()) / r.height()
        if clamp:
            return (max(0.0, min(1.0, float(u))), max(0.0, min(1.0, float(v))))
        if 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0:
            return (float(u), float(v))
        return None

    def uv_to_widget(self, u: float, v: float) -> QPointF:
        r = self._image_rect()
        return QPointF(r.left() + float(u) * r.width(), r.top() + float(v) * r.height())

    def _selected_region_obj(self) -> ReliefRegionLayer | None:
        for reg in self._regions:
            if reg.region_id == self._selected_region_id:
                return reg
        return None

    @staticmethod
    def _region_uv_bbox(reg: ReliefRegionLayer) -> tuple[float, float, float, float] | None:
        if len(reg.polygon_uv) < 3:
            return None
        us = [p[0] for p in reg.polygon_uv]
        vs = [p[1] for p in reg.polygon_uv]
        return (min(us), min(vs), max(us), max(vs))

    def _bbox_handle_positions(self, reg: ReliefRegionLayer) -> dict[str, QPointF]:
        bb = self._region_uv_bbox(reg)
        if bb is None:
            return {}
        u0, v0, u1, v1 = bb
        um, vm = (u0 + u1) * 0.5, (v0 + v1) * 0.5
        return {
            "nw": self.uv_to_widget(u0, v0),
            "n": self.uv_to_widget(um, v0),
            "ne": self.uv_to_widget(u1, v0),
            "e": self.uv_to_widget(u1, vm),
            "se": self.uv_to_widget(u1, v1),
            "s": self.uv_to_widget(um, v1),
            "sw": self.uv_to_widget(u0, v1),
            "w": self.uv_to_widget(u0, vm),
        }

    def get_selected_bbox_handle_widget_pos(self, handle_name: str) -> QPointF | None:
        """Public helper for tests/tools to locate a named bounding-box handle in widget coordinates."""
        reg = self._selected_region_obj()
        if reg is None or not reg.visible or reg.locked:
            return None
        return self._bbox_handle_positions(reg).get(handle_name)

    # =========================================================================
    # HIT TESTING
    # =========================================================================

    def _hit_selected_vertex(self, pos: QPointF) -> int:
        reg = self._selected_region_obj()
        if reg is None or not reg.visible or reg.locked:
            return -1
        best_i = -1
        best_d = 9.0
        for i, (u, v) in enumerate(reg.polygon_uv):
            pt = self.uv_to_widget(u, v)
            d = math.hypot(pos.x() - pt.x(), pos.y() - pt.y())
            if d <= best_d:
                best_d = d
                best_i = i
        return best_i

    def _hit_selected_bbox_handle(self, pos: QPointF) -> str:
        reg = self._selected_region_obj()
        if reg is None or not reg.visible or reg.locked:
            return ""
        handles = self._bbox_handle_positions(reg)
        best_h = ""
        best_d = 9.0
        for hname, pt in handles.items():
            d = math.hypot(pos.x() - pt.x(), pos.y() - pt.y())
            if d <= best_d:
                best_d = d
                best_h = hname
        return best_h

    def _hit_selected_edge(self, pos: QPointF) -> tuple[int, tuple[float, float]] | None:
        reg = self._selected_region_obj()
        if reg is None or not reg.visible or reg.locked or len(reg.polygon_uv) < 3:
            return None
        n = len(reg.polygon_uv)
        best_idx = -1
        best_d = 9.0
        best_uv = (0.0, 0.0)
        for i in range(n):
            u1, v1 = reg.polygon_uv[i]
            u2, v2 = reg.polygon_uv[(i + 1) % n]
            p1, p2 = self.uv_to_widget(u1, v1), self.uv_to_widget(u2, v2)
            d, t = _point_to_segment_dist(pos.x(), pos.y(), p1.x(), p1.y(), p2.x(), p2.y())
            if d <= best_d and 0.08 <= t <= 0.92:
                best_d = d
                best_idx = i + 1
                best_uv = (round(u1 + t * (u2 - u1), 4), round(v1 + t * (v2 - v1), 4))
        if best_idx >= 0:
            return best_idx, best_uv
        return None

    def _point_in_region(self, reg: ReliefRegionLayer, pos: QPointF) -> bool:
        if not reg.visible or len(reg.polygon_uv) < 3:
            return False
        poly = QPolygonF([self.uv_to_widget(u, v) for u, v in reg.polygon_uv])
        if poly.containsPoint(pos, Qt.FillRule.OddEvenFill):
            return True
        # Also allow clicking directly on the outline stroke (within 6 px)
        n = len(reg.polygon_uv)
        for i in range(n):
            p1 = self.uv_to_widget(*reg.polygon_uv[i])
            p2 = self.uv_to_widget(*reg.polygon_uv[(i + 1) % n])
            d, _ = _point_to_segment_dist(pos.x(), pos.y(), p1.x(), p1.y(), p2.x(), p2.y())
            if d <= 6.5:
                return True
        return False

    def _hit_any_visible_region(self, pos: QPointF) -> ReliefRegionLayer | None:
        """Pick the smallest-area visible region under `pos` (so Eyes/Lips win over Face/Halos!)."""
        candidates: list[tuple[float, ReliefRegionLayer]] = []
        for reg in self._regions:
            if not reg.visible or len(reg.polygon_uv) < 3:
                continue
            if self._point_in_region(reg, pos):
                bb = self._region_uv_bbox(reg)
                area = (bb[2] - bb[0]) * (bb[3] - bb[1]) if bb else 1.0
                candidates.append((area, reg))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    # =========================================================================
    # PAINTING
    # =========================================================================

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.fillRect(self.rect(), QColor("#334155"))

        if not self._relief_pm or self._relief_pm.isNull():
            p.setPen(QColor("#e2e8f0"))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Open a project with a relief source image to sculpt regions.")
            return

        if self.view_mode == "before_after" and self._before_after_pm and not self._before_after_pm.isNull():
            # Clean side-by-side BEFORE | AFTER clay comparison — ZERO mask fill, nodes, handles, or source color
            pm = self._before_after_pm
            avail = self.rect().adjusted(10, 40, -10, -34)
            scaled = pm.scaled(avail.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            dx = avail.left() + (avail.width() - scaled.width()) // 2
            dy = avail.top() + (avail.height() - scaled.height()) // 2
            p.drawPixmap(dx, dy, scaled)
        elif self.view_mode == "orbit_3d" and self._orbit_pm and not self._orbit_pm.isNull():
            # Clean 3D Orbitable Raking-Light Clay view — ZERO mask fill, nodes, handles, or source color
            pm = self._orbit_pm
            avail = self.rect().adjusted(10, 40, -10, -34)
            scaled = pm.scaled(avail.size(), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
            dx = avail.left() + (avail.width() - scaled.width()) // 2
            dy = avail.top() + (avail.height() - scaled.height()) // 2
            p.drawPixmap(dx, dy, scaled)
            if getattr(self, "show_3d_grid", False):
                p.save()
                p.setPen(QPen(QColor(226, 232, 240, 75), 1, Qt.PenStyle.DotLine))
                for step in range(1, 10):
                    gx = dx + int(scaled.width() * step / 10)
                    gy = dy + int(scaled.height() * step / 10)
                    p.drawLine(gx, dy, gx, dy + scaled.height())
                    p.drawLine(dx, gy, dx + scaled.width(), gy)
                p.setPen(QPen(QColor(56, 189, 248, 160), 1, Qt.PenStyle.DashLine))
                p.drawLine(dx + scaled.width() // 2, dy, dx + scaled.width() // 2, dy + scaled.height())
                p.drawLine(dx, dy + scaled.height() // 2, dx + scaled.width(), dy + scaled.height() // 2)
                p.restore()
        else:
            r = self._image_rect()
            if self.view_mode == "source" and self._source_pm and not self._source_pm.isNull():
                p.drawPixmap(r.toRect(), self._source_pm)
            else:
                p.drawPixmap(r.toRect(), self._relief_pm)
                if self.view_mode == "overlay" and self._source_pm and not self._source_pm.isNull() and self._overlay_opacity > 0.01:
                    p.save()
                    p.setOpacity(self._overlay_opacity)
                    p.drawPixmap(r.toRect(), self._source_pm)
                    p.restore()

        palette = [QColor("#38bdf8"), QColor("#4ade80"), QColor("#fb923c"), QColor("#e879f9"), QColor("#facc15")]
        clean_clay_view = self.view_mode in ("before_after", "orbit_3d")

        # 1. Draw non-selected visible outlines ONLY if `show_all_outlines` and `show_mask_outline` are toggled on
        if (not clean_clay_view) and self.show_mask_outline and self.show_all_outlines:
            for idx, reg in enumerate(self._regions):
                if not reg.visible or len(reg.polygon_uv) < 3 or reg.region_id == self._selected_region_id:
                    continue
                col = QColor(palette[idx % len(palette)])
                col.setAlpha(155)
                poly = QPolygonF([self.uv_to_widget(u, v) for u, v in reg.polygon_uv])
                p.setBrush(Qt.BrushStyle.NoBrush)
                pen = QPen(col, 1.3, Qt.PenStyle.DashLine if reg.locked else Qt.PenStyle.SolidLine)
                p.setPen(pen)
                p.drawPolygon(poly)

        # 2. Draw selected region (thin non-obscuring outline when wand/drawing; handles only in select mode)
        sel_reg = self._selected_region_obj()
        if (not clean_clay_view) and self.show_mask_outline and sel_reg is not None and sel_reg.visible and len(sel_reg.polygon_uv) >= 3:
            poly = QPolygonF([self.uv_to_widget(u, v) for u, v in sel_reg.polygon_uv])
            selecting_edges = self.mode in ("wand", "wand_add", "wand_subtract", "draw_new", "add_area", "subtract")
            if sel_reg.locked or getattr(sel_reg, "action_mode", "") == "protect":
                col = QColor("#f59e0b")
                p.setBrush(Qt.BrushStyle.NoBrush if selecting_edges else QBrush(QColor(245, 158, 11, 20)))
                p.setPen(QPen(col, 2.0, Qt.PenStyle.DashLine))
                p.drawPolygon(poly)
                bb = self._region_uv_bbox(sel_reg)
                if bb is not None:
                    tl = self.uv_to_widget(bb[0], bb[1])
                    p.setFont(QFont("Helvetica Neue", 8, QFont.Weight.Bold))
                    p.setBrush(QColor(120, 53, 15, 225))
                    p.setPen(QPen(QColor("#fbbf24"), 1.0))
                    badge = QRectF(tl.x(), max(38.0, tl.y() - 20.0), 82.0, 17.0)
                    p.drawRoundedRect(badge, 4, 4)
                    p.setPen(QColor("#fef3c7"))
                    p.drawText(badge, Qt.AlignmentFlag.AlignCenter, "PROTECTED")
            else:
                col = QColor("#38bdf8") if not self.transform_pending else QColor("#facc15")
                # Keep interior completely transparent during wand/drawing so hairline, face & halo are 100% visible!
                p.setBrush(Qt.BrushStyle.NoBrush if selecting_edges else QBrush(QColor(col.red(), col.green(), col.blue(), 18)))
                p.setPen(QPen(col, 2.0))
                p.drawPolygon(poly)

            # Added areas inside selected region
            for add_p in getattr(sel_reg, "add_polygons_uv", []) or []:
                if len(add_p) >= 3:
                    apoly = QPolygonF([self.uv_to_widget(u, v) for u, v in add_p])
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor("#4ade80"), 1.7, Qt.PenStyle.DashLine))
                    p.drawPolygon(apoly)

            # Subtracted holes inside selected region
            for sub in sel_reg.subtract_polygons_uv:
                if len(sub) >= 3:
                    spoly = QPolygonF([self.uv_to_widget(u, v) for u, v in sub])
                    p.setBrush(Qt.BrushStyle.NoBrush if selecting_edges else QColor(239, 68, 68, 28))
                    p.setPen(QPen(QColor("#f87171"), 1.6, Qt.PenStyle.DashLine))
                    p.drawPolygon(spoly)

            # Bounding Box + 8 Resize Handles + Editable Polygon Vertices (only in select mode when unlocked)
            if not sel_reg.locked and self.mode == "select":
                bb = self._region_uv_bbox(sel_reg)
                if bb is not None:
                    tl = self.uv_to_widget(bb[0], bb[1])
                    br = self.uv_to_widget(bb[2], bb[3])
                    bbox_rect = QRectF(tl, br)
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor("#bae6fd"), 1.1, Qt.PenStyle.DashLine))
                    p.drawRect(bbox_rect)

                    handles = self._bbox_handle_positions(sel_reg)
                    for hname, hpt in handles.items():
                        is_corner = len(hname) == 2
                        hs = 4.2 if is_corner else 3.5
                        p.setPen(QPen(QColor("#ffffff"), 1.2))
                        p.setBrush(QColor("#0284c7") if is_corner else QColor("#0ea5e9"))
                        p.drawRect(QRectF(hpt.x() - hs, hpt.y() - hs, hs * 2, hs * 2))

                # Vertex handles
                for vi, (u, v) in enumerate(sel_reg.polygon_uv):
                    pt = self.uv_to_widget(u, v)
                    is_v_sel = vi == self._selected_vertex_idx
                    p.setPen(QPen(QColor("#0f172a"), 1.2))
                    p.setBrush(QColor("#facc15") if is_v_sel else QColor("#ffffff"))
                    p.drawEllipse(pt, 4.8 if is_v_sel else 3.8, 4.8 if is_v_sel else 3.8)

                # Interactive '+' edge-insert preview dot when hovering over any edge
                if self._hover_edge_hit is not None and not self._drag_kind:
                    _ins_i, (hu, hv) = self._hover_edge_hit
                    hpt = self.uv_to_widget(hu, hv)
                    p.setPen(QPen(QColor("#0f172a"), 1.3))
                    p.setBrush(QColor("#22c55e"))
                    p.drawEllipse(hpt, 5.5, 5.5)
                    p.setPen(QPen(QColor("#ffffff"), 1.6))
                    p.drawLine(QPointF(hpt.x() - 3.0, hpt.y()), QPointF(hpt.x() + 3.0, hpt.y()))
                    p.drawLine(QPointF(hpt.x(), hpt.y() - 3.0), QPointF(hpt.x(), hpt.y() + 3.0))

        # Cross-section indicator line (OFF by default; only shown when user enables Show Section Line)
        if (not clean_clay_view) and self.show_section_line and self._section_uv is not None:
            u0, v0, u1, v1 = self._section_uv
            p0, p1 = self.uv_to_widget(u0, v0), self.uv_to_widget(u1, v1)
            p.setPen(QPen(QColor("#fde047"), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(p0, p1)
            p.setBrush(QColor("#22c55e"))
            p.drawEllipse(p0, 3.5, 3.5)
            p.setBrush(QColor("#ef4444"))
            p.drawEllipse(p1, 3.5, 3.5)

        # Smart Snapping magenta alignment guide lines
        if (not clean_clay_view) and self._active_snap_u is not None:
            r = self._image_rect()
            sx = self.uv_to_widget(self._active_snap_u, 0.0).x()
            p.setPen(QPen(QColor("#e879f9"), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(sx, r.top()), QPointF(sx, r.bottom()))
        if (not clean_clay_view) and self._active_snap_v is not None:
            r = self._image_rect()
            sy = self.uv_to_widget(0.0, self._active_snap_v).y()
            p.setPen(QPen(QColor("#e879f9"), 1.5, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(r.left(), sy), QPointF(r.right(), sy))

        # Active draft polygon during Draw Region / Add Area / Subtract Area (never shown in clean clay views)
        if (not clean_clay_view) and self.mode in ("draw_new", "add_area", "subtract") and self._draft_uv:
            dcol = QColor("#38bdf8") if self.mode == "draw_new" else (QColor("#4ade80") if self.mode == "add_area" else QColor("#f87171"))
            pts = [self.uv_to_widget(u, v) for u, v in self._draft_uv]
            p.setPen(QPen(dcol, 2.2))
            for i in range(len(pts) - 1):
                p.drawLine(pts[i], pts[i + 1])
            if self._mouse_pos is not None:
                p.setPen(QPen(dcol, 1.4, Qt.PenStyle.DashLine))
                p.drawLine(pts[-1], self._mouse_pos)
                if len(pts) >= 2:
                    p.drawLine(self._mouse_pos, pts[0])
            p.setBrush(QColor("#ffffff"))
            p.setPen(QPen(dcol, 1.5))
            for pt in pts:
                p.drawEllipse(pt, 3.8, 3.8)

        # Exact mm-scaled hover Brush Cursor (shown BEFORE clicking!)
        if (not clean_clay_view) and self.mode.startswith("brush_") and self._mouse_pos is not None:
            r = self._image_rect()
            rad_px = max(4.0, (self.brush_diameter_mm * 0.5 / self._width_mm) * r.width())
            bcol = QColor("#38bdf8") if self.mode == "brush_raise" else (
                QColor("#f87171") if self.mode == "brush_lower" else QColor("#fde047")
            )
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#0f172a"), 2.4))
            p.drawEllipse(self._mouse_pos, rad_px, rad_px)
            p.setPen(QPen(bcol, 1.4))
            p.drawEllipse(self._mouse_pos, rad_px, rad_px)
            p.drawLine(QPointF(self._mouse_pos.x() - 4, self._mouse_pos.y()), QPointF(self._mouse_pos.x() + 4, self._mouse_pos.y()))
            p.drawLine(QPointF(self._mouse_pos.x(), self._mouse_pos.y() - 4), QPointF(self._mouse_pos.x(), self._mouse_pos.y() + 4))

        # Top mode instructions banner
        banner, b_edge = self._current_banner_text_and_color(sel_reg)
        bf = QFont("Helvetica Neue", 9)
        bf.setBold(True)
        p.setFont(bf)
        bw = min(self.width() - 20, max(240, p.fontMetrics().horizontalAdvance(banner) + 22))
        bx = (self.width() - bw) // 2
        p.setPen(QPen(b_edge, 1.5))
        p.setBrush(QColor(15, 23, 42, 235))
        p.drawRoundedRect(QRectF(bx, 8, bw, 25), 6, 6)
        p.setPen(QColor("#f8fafc"))
        p.drawText(QRectF(bx, 8, bw, 25), Qt.AlignmentFlag.AlignCenter, banner)

        # Bottom zoom & live cursor physical Z readout pill
        lf = QFont("Helvetica Neue", 8)
        p.setFont(lf)
        z_info = self._cursor_z_text or "Move cursor over relief for physical Z (mm)"
        leg = f"Zoom: {self.zoom_factor:.2f}x (Scroll/Pinch · Shift+Drag Pan) · {z_info}"
        lw = min(self.width() - 24, p.fontMetrics().horizontalAdvance(leg) + 20)
        p.setPen(QPen(QColor("#475569"), 1.0))
        p.setBrush(QColor(15, 23, 42, 230))
        p.drawRoundedRect(QRectF(12, self.height() - 29, lw, 21), 5, 5)
        p.setPen(QColor("#e2e8f0"))
        p.drawText(QRectF(12, self.height() - 29, lw, 21), Qt.AlignmentFlag.AlignCenter, leg)

    def _current_banner_text_and_color(self, sel_reg: ReliefRegionLayer | None) -> tuple[str, QColor]:
        if self._is_updating_preview:
            return "Updating preview… (latest edit will display immediately)", QColor("#38bdf8")
        if self.view_mode == "before_after":
            return "BEFORE | AFTER (Clean Clay — No Mask/Color) · Compare change clearly, then Accept or Undo", QColor("#38bdf8")
        if self.view_mode == "orbit_3d":
            return f"3D ORBIT CLAY (Yaw {self.orbit_yaw_deg:+.0f}°, Pitch {self.orbit_pitch_deg:.0f}°): Drag to orbit / tilt to side profile", QColor("#a855f7")
        if self._before_mode_active and sel_reg is not None:
            return f"BEFORE PREVIEW ({sel_reg.name} temporarily hidden) · Click Before/After to return", QColor("#f59e0b")
        if self.mode == "draw_new":
            return "DRAW NEW MASK: Click points or drag lasso · Click Finish / Enter to close · Cancel / Esc", QColor("#38bdf8")
        if self.mode == "add_area":
            return "ADD TO MASK (+): Draw area to add to selected mask · Click Finish / Enter · Cancel / Esc", QColor("#4ade80")
        if self.mode == "subtract":
            return "SUBTRACT FROM MASK (−): Draw area to exclude · Click Finish / Enter · Cancel / Esc", QColor("#f87171")
        if self.mode == "wand":
            return "WAND SELECT: Click dark hair or colored area to auto-mask · Adjust Threshold in panel · Esc exit", QColor("#a855f7")
        if self.mode == "wand_add":
            return "WAND ADD (+): Click another area to ADD to the current mask · Esc exit", QColor("#4ade80")
        if self.mode == "wand_subtract":
            return "WAND SUBTRACT (−): Click area (e.g., face/halo) to REMOVE from mask · Esc exit", QColor("#f87171")
        if self.mode.startswith("brush_"):
            bname = self.mode.replace("brush_", "").upper()
            return f"BRUSH {bname} ({self.brush_diameter_mm:.1f} mm): Drag inside selected region · Esc to exit", QColor("#f59e0b")
        if self.mode == "pan":
            return "PAN MODE: Drag to pan · Scroll/Pinch to zoom", QColor("#94a3b8")
        if self.transform_pending and sel_reg is not None:
            return f"PREVIEWING EDIT ({sel_reg.name}): Click Accept (Enter) to keep · Cancel (Esc) to revert", QColor("#facc15")
        if sel_reg is not None and not sel_reg.visible:
            return f"HIDDEN REGION '{sel_reg.name}' — click Hide/Show to display & edit", QColor("#94a3b8")
        if sel_reg is not None and (sel_reg.locked or getattr(sel_reg, "action_mode", "") == "protect"):
            return f"PROTECTED REGION '{sel_reg.name}' — safe from later edits", QColor("#f59e0b")
        if sel_reg is not None:
            return f"SELECTED ({sel_reg.name}): Choose an action on the right · Preview · Accept or Undo", QColor("#38bdf8")
        return f"RELIEF REGIONS · Click Wand or Draw to mark an area · Relief Range: 0.00–{self.max_z_mm:.2f} mm", QColor("#38bdf8")

    # =========================================================================
    # INTERACTIVE INPUT (ZOOM, PAN, SELECT/MOVE/RESIZE/VERTEX, DRAW, BRUSH)
    # =========================================================================

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.ShortcutOverride and isinstance(ev, QKeyEvent):
            if ev.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape):
                if self.mode != "select" or self.transform_pending:
                    ev.accept()
                    return True
            if ev.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
                if self.mode == "select" and self._selected_vertex_idx >= 0:
                    ev.accept()
                    return True
            if ev.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
                if ev.key() in (Qt.Key.Key_C, Qt.Key.Key_V, Qt.Key.Key_D):
                    ev.accept()
                    return True
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                factor = max(0.6, min(1.8, 1.0 + float(ev.value())))
                self._zoom_at(factor, ev.position())
                ev.accept()
                return True
        return super().event(ev)

    def _zoom_at(self, factor: float, pos: QPointF) -> None:
        old_z = self.zoom_factor
        new_z = max(0.4, min(14.0, old_z * factor))
        if abs(new_z - old_z) < 1e-5:
            return
        cx = self.width() * 0.5
        cy = self.height() * 0.5 + 4.0
        ratio = new_z / old_z
        self.pan_x = (pos.x() - cx) - (pos.x() - cx - self.pan_x) * ratio
        self.pan_y = (pos.y() - cy) - (pos.y() - cy - self.pan_y) * ratio
        self.zoom_factor = new_z
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        px = event.pixelDelta()
        ang = event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            dx = px.x() if not px.isNull() else ang.x() * 0.25
            dy = px.y() if not px.isNull() else ang.y() * 0.25
            self.pan_x += dx
            self.pan_y += dy
            self.update()
            event.accept()
            return
        if not px.isNull() and px.y() != 0:
            factor = math.exp(max(-120.0, min(120.0, float(px.y()))) * 0.0045)
            self._zoom_at(factor, event.position())
            event.accept()
            return
        if ang.y() != 0:
            factor = 1.15 if ang.y() > 0 else 1.0 / 1.15
            self._zoom_at(factor, event.position())
            event.accept()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier):
            if event.key() == Qt.Key.Key_C:
                self.copy_requested.emit()
                event.accept()
                return
            if event.key() == Qt.Key.Key_V:
                self.paste_requested.emit()
                event.accept()
                return
            if event.key() == Qt.Key.Key_D:
                self.duplicate_requested.emit()
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.mode in ("draw_new", "add_area", "subtract"):
                self._finish_draft_polygon()
                event.accept()
                return
            if self.mode == "select" and self.transform_pending:
                self.region_transform_apply_requested.emit()
                event.accept()
                return
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.mode == "select":
                sel_reg = self._selected_region_obj()
                if sel_reg is not None and not sel_reg.locked and sel_reg.visible and len(sel_reg.polygon_uv) > 3:
                    if 0 <= self._selected_vertex_idx < len(sel_reg.polygon_uv):
                        vdel = self._selected_vertex_idx
                        self._selected_vertex_idx = max(0, vdel - 1)
                        self.region_vertex_removed.emit(sel_reg.region_id, vdel)
                        event.accept()
                        return
        if event.key() == Qt.Key.Key_Escape:
            if self.mode in ("draw_new", "add_area", "subtract", "wand", "wand_add", "wand_subtract") or self.mode.startswith("brush_"):
                self.cancel_draft_polygon()
                event.accept()
                return
            if self.mode == "select" and self.transform_pending:
                self.region_transform_cancel_requested.emit()
                event.accept()
                return
            if self.mode == "edit_nodes" or self._selected_region_id is not None:
                self._selected_region_id = None
                self._selected_vertex_idx = -1
                self.set_mode("select")
                self.region_selected.emit("")
                self.update()
                event.accept()
                return
        super().keyPressEvent(event)

    def _finish_draft_polygon(self) -> None:
        if len(self._draft_uv) < 3:
            self._draft_uv.clear()
            self._sync_draft_bar()
            self.update()
            return
        poly = list(self._draft_uv)
        cur_mode = self.mode
        self._draft_uv.clear()
        self.set_mode("select")
        self.polygon_completed.emit(cur_mode, poly)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        self._mouse_pos = pos
        self.setFocus()

        # Interactive 3D Orbit drag when in 3D Orbit view mode
        if self.view_mode == "orbit_3d" and event.button() == Qt.MouseButton.LeftButton:
            self._is_orbiting = True
            self._orbit_last = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        if self.view_mode == "before_after":
            event.accept()
            return

        # Panning (never moves a region!)
        if event.button() == Qt.MouseButton.MiddleButton or (
            event.button() == Qt.MouseButton.LeftButton
            and (self.mode == "pan" or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
        ):
            self._is_panning = True
            self._pan_last = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        # Right-click opens context-aware menu (Vertex / Edge / Region / Empty Canvas)
        if event.button() == Qt.MouseButton.RightButton:
            uv_rc = self.widget_to_uv(pos)
            vidx = self._hit_selected_vertex(pos) if self.mode == "select" else -1
            edge_hit = self._hit_selected_edge(pos) if (self.mode == "select" and vidx < 0) else None
            hit_reg = self._hit_any_visible_region(pos)
            sel_reg = self._selected_region_obj()
            if vidx >= 0:
                self._selected_vertex_idx = vidx
                self.update()
            elif hit_reg is not None and hit_reg.region_id != self._selected_region_id:
                self._selected_region_id = hit_reg.region_id
                self._selected_vertex_idx = -1
                self.region_selected.emit(hit_reg.region_id)
                sel_reg = hit_reg
                self.update()
            hit_info = {
                "uv": uv_rc,
                "vertex_idx": vidx,
                "edge_hit": edge_hit,
                "region_id": sel_reg.region_id if (vidx >= 0 or edge_hit is not None or (hit_reg is not None)) else "",
            }
            self.context_menu_requested.emit(event.globalPosition().toPoint(), hit_info)
            event.accept()
            return

        if event.button() != Qt.MouseButton.LeftButton:
            return

        uv = self.widget_to_uv(pos)

        # Magic-Wand 1-click color-select / add / subtract region
        if self.mode in ("wand", "wand_add", "wand_subtract"):
            if uv is not None:
                self.wand_clicked.emit(uv[0], uv[1])
            event.accept()
            return

        # Drawing / Adding / Subtracting new polygon
        if self.mode in ("draw_new", "add_area", "subtract"):
            if uv is not None:
                self._draft_uv.append([round(uv[0], 4), round(uv[1], 4)])
                self._is_lasso_dragging = True
                self._sync_draft_bar()
                self.update()
            event.accept()
            return

        # Sculpt brush
        if self.mode.startswith("brush_"):
            if uv is not None:
                self._is_brushing = True
                self.brush_stroke_started.emit()
                self.brush_dab_requested.emit(uv[0], uv[1])
            event.accept()
            return

        # Select / Edit Region mode
        if self.mode == "select":
            sel_reg = self._selected_region_obj()
            if sel_reg is not None and sel_reg.visible and not sel_reg.locked:
                # 1. Hit a vertex handle?
                vidx = self._hit_selected_vertex(pos)
                if vidx >= 0:
                    if event.modifiers() & Qt.KeyboardModifier.AltModifier and len(sel_reg.polygon_uv) > 3:
                        self.region_vertex_removed.emit(sel_reg.region_id, vidx)
                        event.accept()
                        return
                    self._selected_vertex_idx = vidx
                    self._drag_kind = "vertex"
                    self._drag_vertex_idx = vidx
                    self.region_transform_started.emit(sel_reg.region_id)
                    self.update()
                    event.accept()
                    return

                # 2. Hit one of the 8 bounding-box resize handles?
                hname = self._hit_selected_bbox_handle(pos)
                if hname and uv is not None:
                    bb = self._region_uv_bbox(sel_reg)
                    if bb is not None:
                        self._drag_kind = "resize"
                        self._drag_handle = hname
                        self._drag_start_uv = uv
                        self._drag_orig_poly = copy.deepcopy(sel_reg.polygon_uv)
                        self._drag_orig_subs = copy.deepcopy(sel_reg.subtract_polygons_uv)
                        self._drag_orig_bbox = bb
                        self.region_transform_started.emit(sel_reg.region_id)
                        event.accept()
                        return

                # 2b. Click directly on an edge (green '+' hover dot) -> Insert Vertex RIGHT HERE & drag it immediately!
                edge_hit = self._hit_selected_edge(pos)
                if edge_hit is not None:
                    ins_idx, (nu, nv) = edge_hit
                    self.region_vertex_added.emit(sel_reg.region_id, ins_idx, nu, nv)
                    self._selected_vertex_idx = ins_idx
                    self._drag_kind = "vertex"
                    self._drag_vertex_idx = ins_idx
                    self._hover_edge_hit = None
                    self.update()
                    event.accept()
                    return

                # 3. If user clicked a much smaller nested region (e.g. Eye inside Face/Halos), select it first!
                hit_smaller = self._hit_any_visible_region(pos)
                if hit_smaller is not None and hit_smaller.region_id != sel_reg.region_id:
                    bb_sel = self._region_uv_bbox(sel_reg)
                    bb_hit = self._region_uv_bbox(hit_smaller)
                    if bb_sel and bb_hit:
                        a_sel = (bb_sel[2] - bb_sel[0]) * (bb_sel[3] - bb_sel[1])
                        a_hit = (bb_hit[2] - bb_hit[0]) * (bb_hit[3] - bb_hit[1])
                        if a_hit < a_sel * 0.45:
                            self._selected_region_id = hit_smaller.region_id
                            self._selected_vertex_idx = -1
                            self.region_selected.emit(hit_smaller.region_id)
                            self.update()
                            event.accept()
                            return

                # 4. Click inside the selected polygon OR its bounding box (+4 px forgiving margin for small eye masks) -> Drag to Move!
                bb_sel = self._region_uv_bbox(sel_reg)
                in_bbox = False
                if bb_sel is not None:
                    tl = self.uv_to_widget(bb_sel[0], bb_sel[1])
                    br = self.uv_to_widget(bb_sel[2], bb_sel[3])
                    in_bbox = QRectF(tl, br).adjusted(-4.0, -4.0, 4.0, 4.0).contains(pos)
                if uv is not None and (self._point_in_region(sel_reg, pos) or in_bbox):
                    self._drag_kind = "move"
                    self._drag_start_uv = uv
                    self._drag_orig_poly = copy.deepcopy(sel_reg.polygon_uv)
                    self._drag_orig_subs = copy.deepcopy(sel_reg.subtract_polygons_uv)
                    self.region_transform_started.emit(sel_reg.region_id)
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                    event.accept()
                    return

            # 5. Click another visible region outline/interior -> select it!
            hit_reg = self._hit_any_visible_region(pos)
            if hit_reg is not None:
                if hit_reg.region_id != self._selected_region_id:
                    self._selected_region_id = hit_reg.region_id
                    self._selected_vertex_idx = -1
                    self.region_selected.emit(hit_reg.region_id)
                    self.update()
                event.accept()
                return

            # 6. Only pan on empty background if NOT near the selected mask (> 24 px away) so misses never slide the whole image!
            if sel_reg is not None and sel_reg.visible:
                bb_sel = self._region_uv_bbox(sel_reg)
                if bb_sel is not None:
                    tl = self.uv_to_widget(bb_sel[0], bb_sel[1])
                    br = self.uv_to_widget(bb_sel[2], bb_sel[3])
                    if QRectF(tl, br).adjusted(-24.0, -24.0, 24.0, 24.0).contains(pos):
                        event.accept()
                        return
            self._is_panning = True
            self._pan_last = pos
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            if self.mode in ("draw_new", "add_area", "subtract"):
                self._finish_draft_polygon()
                event.accept()
                return
            if self.mode == "select":
                # Double-click on an edge of the selected unlocked region -> Insert Vertex!
                edge_hit = self._hit_selected_edge(event.position())
                reg = self._selected_region_obj()
                if edge_hit is not None and reg is not None and not reg.locked and reg.visible:
                    ins_idx, (nu, nv) = edge_hit
                    self.region_vertex_added.emit(reg.region_id, ins_idx, nu, nv)
                    self._selected_vertex_idx = ins_idx
                    self.update()
                    event.accept()
                    return
        super().mouseDoubleClickEvent(event)

    def _update_hover_cursor(self, pos: QPointF) -> None:
        if self.mode != "select":
            return
        sel_reg = self._selected_region_obj()
        if sel_reg is not None and sel_reg.visible and not sel_reg.locked:
            if self._hit_selected_vertex(pos) >= 0:
                self._hover_edge_hit = None
                self.setCursor(Qt.CursorShape.PointingHandCursor)
                return
            hname = self._hit_selected_bbox_handle(pos)
            if hname:
                self._hover_edge_hit = None
            if hname in ("nw", "se"):
                self.setCursor(Qt.CursorShape.SizeFDiagCursor)
                return
            if hname in ("ne", "sw"):
                self.setCursor(Qt.CursorShape.SizeBDiagCursor)
                return
            if hname in ("n", "s"):
                self.setCursor(Qt.CursorShape.SizeVerCursor)
                return
            if hname in ("e", "w"):
                self.setCursor(Qt.CursorShape.SizeHorCursor)
                return
            edge_hit = self._hit_selected_edge(pos)
            if edge_hit is not None:
                self._hover_edge_hit = edge_hit
                self.setCursor(Qt.CursorShape.CrossCursor)
                return
            self._hover_edge_hit = None
            if self._point_in_region(sel_reg, pos):
                self.setCursor(Qt.CursorShape.SizeAllCursor)
                return
        self._hover_edge_hit = None
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position()
        self._mouse_pos = pos

        if self._is_orbiting and self._orbit_last is not None and self.view_mode == "orbit_3d":
            dx = pos.x() - self._orbit_last.x()
            dy = pos.y() - self._orbit_last.y()
            self._orbit_last = pos
            self.orbit_yaw_deg = ((self.orbit_yaw_deg + dx * 0.45 + 180.0) % 360.0) - 180.0
            self.orbit_pitch_deg = max(8.0, min(86.0, self.orbit_pitch_deg + dy * 0.35))
            self.orbit_angles_changed.emit(float(self.orbit_yaw_deg), float(self.orbit_pitch_deg))
            self.update()
            return

        if self.view_mode in ("before_after", "orbit_3d"):
            return

        uv = self.widget_to_uv(pos)
        if uv is not None:
            self.cursor_uv_moved.emit(uv[0], uv[1])

        if self._is_panning and self._pan_last is not None:
            self.pan_x += pos.x() - self._pan_last.x()
            self.pan_y += pos.y() - self._pan_last.y()
            self._pan_last = pos
            self.update()
            return

        if self._is_lasso_dragging and self.mode in ("draw_new", "add_area", "subtract") and uv is not None:
            if not self._draft_uv:
                self._draft_uv.append([round(uv[0], 4), round(uv[1], 4)])
            else:
                lu, lv = self._draft_uv[-1]
                if math.hypot(uv[0] - lu, uv[1] - lv) >= 0.012:
                    self._draft_uv.append([round(uv[0], 4), round(uv[1], 4)])
            self._sync_draft_bar()
            self.update()
            return

        if self._is_brushing and self.mode.startswith("brush_") and uv is not None:
            self.brush_dab_requested.emit(uv[0], uv[1])
            self.update()
            return

        # Interactive Select/Edit Transforms (Vertex Drag / Move / Resize)
        if self._drag_kind and self.mode == "select":
            uv_c = self.widget_to_uv(pos, clamp=True)
            sel_reg = self._selected_region_obj()
            if uv_c is not None and sel_reg is not None and not sel_reg.locked:
                if self._drag_kind == "vertex" and 0 <= self._drag_vertex_idx < len(sel_reg.polygon_uv):
                    sel_reg.polygon_uv[self._drag_vertex_idx] = [round(uv_c[0], 4), round(uv_c[1], 4)]
                    self.region_geometry_changed.emit(sel_reg.region_id)
                elif self._drag_kind == "move":
                    du = uv_c[0] - self._drag_start_uv[0]
                    dv = uv_c[1] - self._drag_start_uv[1]
                    # Clamp translation so polygon stays within [0, 1]
                    us = [p[0] for p in self._drag_orig_poly]
                    vs = [p[1] for p in self._drag_orig_poly]
                    du = max(-min(us), min(1.0 - max(us), du))
                    dv = max(-min(vs), min(1.0 - max(vs), dv))
                    self._active_snap_u = None
                    self._active_snap_v = None
                    if self.snap_enabled:
                        cu_new = (min(us) + max(us)) * 0.5 + du
                        cv_new = (min(vs) + max(vs)) * 0.5 + dv
                        if abs(cu_new - 0.5) <= 0.008:
                            du += 0.5 - cu_new
                            self._active_snap_u = 0.5
                        if abs(cv_new - 0.5) <= 0.008:
                            dv += 0.5 - cv_new
                            self._active_snap_v = 0.5
                    sel_reg.polygon_uv = [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in self._drag_orig_poly]
                    sel_reg.subtract_polygons_uv = [
                        [[round(p[0] + du, 4), round(p[1] + dv, 4)] for p in sp] for sp in self._drag_orig_subs
                    ]
                    self.region_geometry_changed.emit(sel_reg.region_id)
                elif self._drag_kind == "resize":
                    self._apply_bbox_resize_drag(
                        sel_reg,
                        uv_c[0],
                        uv_c[1],
                        free_aspect=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier),
                    )
                    self.region_geometry_changed.emit(sel_reg.region_id)
                self.update()
            return

        self._update_hover_cursor(pos)
        self.update()

    def _apply_bbox_resize_drag(self, reg: ReliefRegionLayer, cur_u: float, cur_v: float, *, free_aspect: bool) -> None:
        u0, v0, u1, v1 = self._drag_orig_bbox
        ow = max(1e-4, u1 - u0)
        oh = max(1e-4, v1 - v0)
        min_span = 0.008  # ~2 mm minimum region span
        h = self._drag_handle

        nu0, nv0, nu1, nv1 = u0, v0, u1, v1
        if "w" in h:
            nu0 = min(u1 - min_span, max(0.0, cur_u))
        if "e" in h:
            nu1 = max(u0 + min_span, min(1.0, cur_u))
        if "n" in h:
            nv0 = min(v1 - min_span, max(0.0, cur_v))
        if "s" in h:
            nv1 = max(v0 + min_span, min(1.0, cur_v))

        # Corner handles default to proportional scaling (Aspire-style); Shift = free scaling!
        if len(h) == 2 and not free_aspect:
            sx = (nu1 - nu0) / ow
            sy = (nv1 - nv0) / oh
            s = sx if abs(sx - 1.0) >= abs(sy - 1.0) else sy
            s = max(min_span / min(ow, oh), s)
            nw, nh = ow * s, oh * s
            if "w" in h:
                nu0 = max(0.0, u1 - nw)
            else:
                nu1 = min(1.0, u0 + nw)
            if "n" in h:
                nv0 = max(0.0, v1 - nh)
            else:
                nv1 = min(1.0, v0 + nh)

        def _remap(pts: list[list[float]]) -> list[list[float]]:
            out: list[list[float]] = []
            for pu, pv in pts:
                tx = (pu - u0) / ow
                ty = (pv - v0) / oh
                out.append([round(nu0 + tx * (nu1 - nu0), 4), round(nv0 + ty * (nv1 - nv0), 4)])
            return out

        reg.polygon_uv = _remap(self._drag_orig_poly)
        reg.subtract_polygons_uv = [_remap(sp) for sp in self._drag_orig_subs]

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._is_orbiting:
            self._is_orbiting = False
            self._orbit_last = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if self.view_mode == "orbit_3d" else Qt.CursorShape.ArrowCursor)
            self.orbit_angles_changed.emit(self.orbit_yaw_deg, self.orbit_pitch_deg)
        if self._is_panning:
            self._is_panning = False
            self._pan_last = None
            self.set_mode(self.mode)
        if self._is_lasso_dragging:
            self._is_lasso_dragging = False
        if self._is_brushing:
            self._is_brushing = False
            self.brush_stroke_finished.emit()
        if self._drag_kind:
            self._drag_kind = ""
            self._drag_vertex_idx = -1
            self._drag_handle = ""
            self._active_snap_u = None
            self._active_snap_v = None
            self._update_hover_cursor(event.position())
            self.update()
        super().mouseReleaseEvent(event)
