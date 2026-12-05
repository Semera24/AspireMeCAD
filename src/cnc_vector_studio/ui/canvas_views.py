"""Zoomable/pannable QGraphicsView canvases with multi-node selection & shape fitting."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QNativeGestureEvent, QPainter, QPainterPath, QPen, QPixmap, QPolygonF, QWheelEvent
from PySide6.QtWidgets import (
    QGraphicsEllipseItem,
    QGraphicsItem,
    QGraphicsLineItem,
    QGraphicsPathItem,
    QGraphicsPixmapItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsSceneMouseEvent,
    QGraphicsView,
    QRubberBand,
)

from cnc_vector_studio.domain.models import PathRecord
from cnc_vector_studio.geometry.path_edit import (
    align_subpath_anchors,
    delete_subpath_anchors,
    _subpath_anchor_points,
    compute_min_obb,
    fit_circle_subpath,
    fit_rectangle_subpath,
    generate_clean_circle,
    generate_clean_diamond,
    generate_clean_ellipse,
    generate_clean_rectangle,
    generate_clean_rounded_rectangle,
    generate_clean_slot,
    generate_clean_square,
    move_subpath_anchor,
    move_subpath_handle,
    nearest_subpath_index,
    rebuild_path_record,
    simplify_subpath,
    smooth_subpath_anchors,
    straighten_subpath_anchors,
    subpath_bbox,
    subpath_signed_area,
)
from cnc_vector_studio.geometry.shape_sculpt import (
    compute_cross_sculpt_region,
    sculpt_paths_brush_pull,
    sculpt_paths_regional,
)


def _record_to_qpath(rec: PathRecord) -> QPainterPath:
    qpath = QPainterPath()
    if rec.fill_rule == "evenodd":
        qpath.setFillRule(Qt.FillRule.OddEvenFill)
    else:
        qpath.setFillRule(Qt.FillRule.WindingFill)

    for sp in rec.subpaths:
        if not sp.segments:
            continue
        sx, sy = sp.segments[0].start
        qpath.moveTo(sx, sy)
        for seg in sp.segments:
            ex, ey = seg.end
            if seg.kind in ("line", "L"):
                qpath.lineTo(ex, ey)
            elif seg.kind == "quad" and seg.ctrl1 is not None:
                qpath.quadTo(seg.ctrl1[0], seg.ctrl1[1], ex, ey)
            elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                qpath.cubicTo(
                    seg.ctrl1[0], seg.ctrl1[1],
                    seg.ctrl2[0], seg.ctrl2[1],
                    ex, ey,
                )
        if sp.closed_explicitly:
            qpath.closeSubpath()
    return qpath


class _ZoomPanGraphicsView(QGraphicsView):
    """Base QGraphicsView with wheel zoom, drag pan, and fit-to-view."""

    def __init__(self) -> None:
        super().__init__()
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        self.setBackgroundBrush(QBrush(QColor("#0d1117")))
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                factor = max(0.5, min(2.0, 1.0 + float(ev.value())))
                self.scale(factor, factor)
                ev.accept()
                return True
        return super().event(ev)

    def wheelEvent(self, event: QWheelEvent) -> None:
        # Smooth zoom toward cursor on both mouse wheel and MacBook trackpad vertical scroll
        # (Hold Shift for horizontal/vertical scroll panning; Drag pans; Pinch also zooms).
        has_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        px_delta = event.pixelDelta()
        if has_shift and not px_delta.isNull():
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - px_delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - px_delta.y())
            event.accept()
            return
        dy = float(px_delta.y()) if not px_delta.isNull() and px_delta.y() != 0 else float(event.angleDelta().y())
        if abs(dy) < 1e-4:
            if not px_delta.isNull() and px_delta.x() != 0:
                self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - px_delta.x())
                event.accept()
            return
        # Smooth proportional zoom factor for trackpad pixelDelta vs. discrete mouse wheel angleDelta
        if not px_delta.isNull() and px_delta.y() != 0:
            factor = max(0.80, min(1.25, 1.0 + dy * 0.008))
        else:
            factor = 1.15 if dy > 0 else 1.0 / 1.15
        cur_scale = self.transform().m11()
        next_scale = cur_scale * factor
        if 0.03 <= next_scale <= 50.0:
            self.scale(factor, factor)
        event.accept()

    def zoom_in(self) -> None:
        if self.transform().m11() < 40.0:
            self.scale(1.25, 1.25)

    def zoom_out(self) -> None:
        if self.transform().m11() > 0.04:
            self.scale(0.8, 0.8)

    def fit_content(self) -> None:
        rect = self._scene.sceneRect()
        if not rect.isNull() and rect.width() > 0 and rect.height() > 0:
            self.resetTransform()
            self.fitInView(rect, Qt.AspectRatioMode.KeepAspectRatio)


class RasterPreviewView(_ZoomPanGraphicsView):
    """Displays a bounded raster preview on a white backing."""

    def __init__(self) -> None:
        super().__init__()
        self._pixmap_item: QGraphicsPixmapItem | None = None

    def set_image_file(self, path: Path | None, empty_message: str = "No source image available.\nImport a PNG/JPG to compare Original & Prepared views.") -> None:
        self._scene.clear()
        self._pixmap_item = None
        if path is None or not Path(path).exists():
            txt = self._scene.addText(empty_message)
            txt.setDefaultTextColor(QColor("#94a3b8"))
            self._scene.setSceneRect(txt.boundingRect().adjusted(-40, -40, 40, 40))
            self.fit_content()
            return
        pix = QPixmap(str(path))
        if pix.isNull():
            txt = self._scene.addText(f"Could not decode image:\n{Path(path).name}")
            txt.setDefaultTextColor(QColor("#f87171"))
            self._scene.setSceneRect(txt.boundingRect().adjusted(-40, -40, 40, 40))
            self.fit_content()
            return
        rect = QRectF(0, 0, pix.width(), pix.height())
        bg = QGraphicsRectItem(rect)
        bg.setBrush(QBrush(Qt.GlobalColor.white))
        bg.setPen(QPen(QColor("#888888"), 1))
        self._scene.addItem(bg)

        self._pixmap_item = self._scene.addPixmap(pix)
        self._scene.setSceneRect(rect.adjusted(-20, -20, 20, 20))
        self._review_hl_items: list = []
        self.fit_content()

    def set_review_highlight_norm(
        self,
        rect_norm: tuple[float, float, float, float] | None,
        label: str = "",
        color_hex: str = "#00e5ff",
        polygon_norm: list[tuple[float, float]] | None = None,
        is_reliable: bool = True,
    ) -> None:
        """Draw the exact traced polygon boundary (or dashed box if unreliable) on the Original photo."""
        for it in getattr(self, "_review_hl_items", []):
            try:
                self._scene.removeItem(it)
            except Exception:
                pass
        self._review_hl_items = []
        if rect_norm is None or self._pixmap_item is None:
            return
        pw = float(self._pixmap_item.pixmap().width())
        ph = float(self._pixmap_item.pixmap().height())
        x0, y0, x1, y1 = rect_norm
        rx0, ry0 = x0 * pw, y0 * ph
        rw, rh = max(10.0, (x1 - x0) * pw), max(10.0, (y1 - y0) * ph)
        col = QColor(color_hex)
        fill = QColor(col.red(), col.green(), col.blue(), 26 if is_reliable else 18)
        pen_outer = QPen(QColor("#0f172a"), max(4.0, pw * 0.0055))
        pen_inner = QPen(col, max(2.4, pw * 0.0034))
        if not is_reliable:
            pen_inner.setStyle(Qt.PenStyle.DashLine)
        if polygon_norm and len(polygon_norm) >= 3:
            poly = QPolygonF([QPointF(float(px) * pw, float(py) * ph) for px, py in polygon_norm])
            r_out = self._scene.addPolygon(poly, pen_outer)
            r_in = self._scene.addPolygon(poly, pen_inner, QBrush(fill))
            br = poly.boundingRect()
            rx0, ry0 = br.left(), br.top()
        else:
            r_out = self._scene.addRect(QRectF(rx0, ry0, rw, rh), pen_outer)
            r_in = self._scene.addRect(QRectF(rx0, ry0, rw, rh), pen_inner, QBrush(fill))
        r_out.setZValue(900)
        r_in.setZValue(901)
        self._review_hl_items.extend([r_out, r_in])
        if label:
            t = self._scene.addText(label)
            t.setDefaultTextColor(QColor("#ffffff"))
            f = t.font()
            f.setBold(True)
            f.setPointSize(max(10, int(pw * 0.017)))
            t.setFont(f)
            tb = t.boundingRect()
            bx = max(4.0, min(pw - tb.width() - 8.0, rx0))
            by = max(4.0, ry0 - tb.height() - 6.0)
            bg = self._scene.addRect(QRectF(bx - 4, by - 2, tb.width() + 8, tb.height() + 4), QPen(col, 2), QBrush(QColor("#0f172a")))
            bg.setZValue(902)
            t.setPos(bx, by)
            t.setZValue(903)
            self._review_hl_items.extend([bg, t])


class _EditablePathItem(QGraphicsPathItem):
    """Clickable vector path item that notifies the parent view on selection."""

    def __init__(self, path_idx: int, qpath: QPainterPath, owner: VectorPreviewView) -> None:
        super().__init__(qpath)
        self.path_idx = path_idx
        self._owner = owner

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if self._owner.edit_mode and event.button() == Qt.MouseButton.LeftButton:
            pt = event.scenePos()
            self._owner.select_path(self.path_idx, (pt.x(), pt.y()))
            event.accept()
            return
        super().mousePressEvent(event)


class _AnchorNodeItem(QGraphicsRectItem):
    """Selectable & draggable anchor point (supports single & multi-node selection)."""

    def __init__(
        self,
        sp_idx: int,
        anchor_idx: int,
        pos: tuple[float, float],
        selected: bool,
        owner: VectorPreviewView,
    ) -> None:
        super().__init__(-4.5, -4.5, 9.0, 9.0)
        self.sp_idx = sp_idx
        self.anchor_idx = anchor_idx
        self._owner = owner
        self._last_pos = QPointF(pos[0], pos[1])
        self.setPos(pos[0], pos[1])
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.set_selected_style(selected)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setZValue(20)

    def set_selected_style(self, selected: bool) -> None:
        if selected:
            self.setBrush(QBrush(QColor("#ff2d55")))
            self.setPen(QPen(QColor("#ffff00"), 1.6))
        else:
            self.setBrush(QBrush(QColor("#ff7b00")))
            self.setPen(QPen(QColor("#ffffff"), 1.1))

    def mousePressEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self._owner._on_anchor_clicked((self.sp_idx, self.anchor_idx), shift=shift)
        super().mousePressEvent(event)

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: object) -> object:
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            p: QPointF = self.pos()
            dx = p.x() - self._last_pos.x()
            dy = p.y() - self._last_pos.y()
            self._last_pos = QPointF(p.x(), p.y())
            self._owner._on_anchor_moved(self.sp_idx, self.anchor_idx, (p.x(), p.y()), dx, dy)
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        self._owner._commit_drag_edit()


class _ControlHandleItem(QGraphicsEllipseItem):
    """Draggable Bezier control handle."""

    def __init__(
        self,
        sp_idx: int,
        seg_idx: int,
        handle_kind: Literal["ctrl1", "ctrl2"],
        pos: tuple[float, float],
        owner: VectorPreviewView,
    ) -> None:
        super().__init__(-3.5, -3.5, 7.0, 7.0)
        self.sp_idx = sp_idx
        self.seg_idx = seg_idx
        self.handle_kind = handle_kind
        self._owner = owner
        self.setPos(pos[0], pos[1])
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setBrush(QBrush(QColor("#00aaff")))
        self.setPen(QPen(QColor("#ffffff"), 1.0))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setZValue(15)

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value: object) -> object:
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            p: QPointF = self.pos()
            self._owner._on_handle_moved(
                self.sp_idx, self.seg_idx, self.handle_kind, (p.x(), p.y())
            )
        return super().itemChange(change, value)

    def mouseReleaseEvent(self, event: QGraphicsSceneMouseEvent) -> None:
        super().mouseReleaseEvent(event)
        self._owner._commit_drag_edit()


class _SculptHandleItem(QGraphicsEllipseItem):
    """Interactive handle on the Sculpt & Bend cage (Stretch/Squeeze ↔, Bend/Arch ⌒, Vertical ↕)."""

    def __init__(
        self,
        handle_kind: str,
        pos: tuple[float, float],
        color_hex: str,
        tooltip_text: str,
        cursor_shape: Qt.CursorShape,
    ) -> None:
        r = 4.8 if handle_kind.startswith("resize_sel_") else 5.8
        super().__init__(-r, -r, r * 2.0, r * 2.0)
        self.handle_kind = handle_kind
        self.setPos(pos[0], pos[1])
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setBrush(QBrush(QColor(color_hex)))
        self.setPen(QPen(QColor("#ffffff"), 2.0))
        self.setToolTip(tooltip_text)
        self.setCursor(cursor_shape)
        self.setZValue(38)


class VectorPreviewView(_ZoomPanGraphicsView):
    """Renders parsed PathRecords with Fill/Wireframe, multi-node selection, shape fitting, and Sculpt/Bend."""

    selection_changed = Signal(int)
    node_selection_changed = Signal(int)
    pin_placed = Signal(float, float)
    region_selected = Signal(object)
    paths_committed = Signal(list)
    cursor_moved = Signal(float, float)
    sculpt_live_changed = Signal(dict)
    canvas_clicked_px = Signal(float, float)
    paths_drag_moved = Signal(float, float)
    paths_drag_duplicated = Signal(float, float)        # Option/Alt + Drag duplicate (dx_mm, dy_mm)
    paths_scaled = Signal(float, float, float, float)   # (ax_px, ay_px, sx, sy)
    paths_rotated = Signal(float, float, float)         # (cx_px, cy_px, angle_deg)
    node_edit_requested = Signal(int)                   # path_idx double-clicked for node editing
    interactive_polyline_finished = Signal(object, bool)            # (list[(x_px,y_px)], closed)
    interactive_arc3_finished = Signal(float, float, float, float, float, float)  # p1,p2,p3 px
    scissors_trim_clicked = Signal(float, float)                    # (x_px, y_px)
    calibrate_2pt_picked = Signal(float, float, float, float)       # (x1_px, y1_px, x2_px, y2_px)
    interactive_tabs_changed = Signal(object)                       # list[[x_mm, y_mm]]

    def __init__(self) -> None:
        super().__init__()
        self.setMouseTracking(True)
        self._paths: list[PathRecord] = []
        self._reference_paths: list[PathRecord] = []
        self._workspace_mode: Literal["perfected", "original", "overlay"] = "perfected"
        self._canvas_w: int = 0
        self._canvas_h: int = 0
        self._mm_per_px: float = 0.5
        self._wireframe: bool = False
        self._edit_mode: bool = False
        self._sculpt_mode: bool = False
        self._sculpt_tool: str = "rectangle"
        self._sculpt_region_preset: str = "supporters"
        self._sculpt_mirror: bool = False
        self._sculpt_pin_stem: bool = True
        self._sculpt_brush_radius_mm: float = 28.0
        self._sculpt_falloff_mm: float = 18.0
        self._sculpt_custom_box: tuple[float, float, float, float] | None = None
        self._sculpt_overlay_info: dict | None = None
        self._sculpt_live_pts: list[tuple[float, float]] = []
        self._sculpt_seg_pt_a_mm: tuple[float, float] | None = None
        self._sculpt_drag_kind: str | None = None
        self._sculpt_drag_origin: QPointF | None = None
        self._review_hl_items: list = []
        self._sculpt_drag_base_paths: list[PathRecord] | None = None
        self._sculpt_drag_reg: dict[str, float] | None = None
        self._brush_cursor_item: QGraphicsEllipseItem | None = None
        self._brush_mirror_item: QGraphicsEllipseItem | None = None
        self._pin_mode: bool = False
        self._region_mode: bool = False
        self._pin_pos: tuple[float, float] | None = None
        self._region_rect: tuple[float, float, float, float] | None = None
        self._candidate_preview_sp: SubpathRecord | None = None
        self._selected_idx: int = -1
        self._selected_sp_idx: int = 0
        self._selected_nodes: set[tuple[int, int]] = set()
        self._highlighted_subpaths: set[tuple[int, int]] = set()
        self._show_highlights: bool = True
        self._visible_layers: set[str] | None = None
        self._locked_layers: set[str] = set()
        self._underlay_path: Path | None = None
        self._underlay_opacity: float = 0.0
        self._underlay_source_art_box_norm: tuple[float, float, float, float] | None = None
        self._underlay_align_dx_mm: float = 0.0
        self._underlay_align_dy_mm: float = 0.0
        self._underlay_align_scale: float = 1.0
        self._cut_fill_opacity: float = 1.0
        self._path_items: list[_EditablePathItem] = []
        self._anchor_items: dict[tuple[int, int], _AnchorNodeItem] = {}
        self._handle_lines: list[tuple[QGraphicsLineItem, int, int, Literal["ctrl1", "ctrl2"]]] = []
        self._drag_dirty: bool = False
        self._suppress_handle_sync: bool = False

        # Marquee box selection
        self._rubber_band = QRubberBand(QRubberBand.Shape.Rectangle, self.viewport())
        self._rubber_origin: QPoint | None = None
        self._marquee_active: bool = False

        # Live simplify preview state
        self._simplify_base_rec: PathRecord | None = None
        self._cam_tabs_px: list[tuple[float, float, float]] = []
        # Design Canvas Rulers, Metric Grid, Snap-to-Grid & Stock/Part Boundaries
        self._grid_visible: bool = True
        self._rulers_visible: bool = True
        self._snap_to_grid: bool = False
        self._grid_spacing_mm: float = 10.0
        self._show_stock_boundary: bool = True
        self._display_units: str = "mm"
        self._stock_w_mm: float = 0.0
        self._stock_h_mm: float = 0.0
        self._canvas_bg_hex: str = "#f1f5f9"
        self._hidden_layer_ids: set[str] = set()
        self._locked_layer_ids: set[str] = set()
        # Aspire V12 2D View Controls: Draggable Guidelines & Box Zoom
        self._guides_v_mm: list[float] = []
        self._guides_h_mm: list[float] = []
        # Direct 2D vector left-click drag-move, 8-handle scale, rotate & marquee selection state
        self._vec_drag_active: bool = False
        self._vec_drag_mode: str = "move"  # "move" | "scale_<h>" | "rotate" | "marquee"
        self._vec_drag_start_scene: QPointF | None = None
        self._vec_drag_items: list[QGraphicsPathItem] = []
        self._vec_drag_bbox: QRectF = QRectF()
        self._vec_drag_anchor: QPointF = QPointF()
        self._vec_drag_scale: tuple[float, float] = (1.0, 1.0)
        self._vec_drag_angle_deg: float = 0.0
        self._sel_box_item: QGraphicsRectItem | None = None
        self._sel_handle_items: dict[str, QGraphicsItem] = {}
        self._sel_handle_centers: dict[str, QPointF] = {}
        self._sel_bbox_scene: QRectF = QRectF()
        self._guides_visible: bool = True
        self._drag_guide: tuple[str, int] | None = None  # ("v"|"h", idx)
        self._zoom_box_mode: bool = False
        self._zoom_box_origin: QPoint | None = None
        # Interactive CAD tools: "" | "polyline" | "arc3" | "trim" | "calibrate" | "tabs"
        self._interactive_tool: str = ""
        self._interactive_pts: list[tuple[float, float]] = []
        self._interactive_hover: tuple[float, float] | None = None
        self._interactive_tabs_mm: list[list[float]] = []
        self._drag_tab_idx: int = -1
        # 2D Toolpath Overlay (#11)
        self._tp_overlay_visible: bool = False
        self._tp_overlay_solid: bool = False
        self._tp_overlay_polylines_mm: list[list[tuple[float, float]]] = []
        self._tp_overlay_width_mm: float = 3.175

    def set_interactive_tool(self, tool: str) -> None:
        self._interactive_tool = str(tool or "").strip().lower()
        self._interactive_pts = []
        self._interactive_hover = None
        self._drag_tab_idx = -1
        if self._interactive_tool in ("polyline", "arc3", "trim", "calibrate", "tabs"):
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
        self.viewport().update()

    def interactive_tool(self) -> str:
        return self._interactive_tool

    def set_interactive_tabs_mm(self, tabs_mm: list[list[float]]) -> None:
        self._interactive_tabs_mm = [[float(p[0]), float(p[1])] for p in (tabs_mm or []) if len(p) >= 2]
        self.viewport().update()

    def set_toolpath_2d_overlay(
        self,
        polylines_mm: list[list[tuple[float, float]]],
        *,
        visible: bool = True,
        solid: bool = False,
        tool_diameter_mm: float = 3.175,
    ) -> None:
        self._tp_overlay_polylines_mm = list(polylines_mm or [])
        self._tp_overlay_visible = bool(visible)
        self._tp_overlay_solid = bool(solid)
        self._tp_overlay_width_mm = max(0.2, float(tool_diameter_mm or 3.175))
        self.viewport().update()

    def set_guides_visible(self, visible: bool) -> None:
        self._guides_visible = bool(visible)
        self.viewport().update()

    def add_center_guides(self) -> None:
        if self._canvas_w > 0 and self._canvas_h > 0 and self._mm_per_px > 1e-6:
            cx = round((self._canvas_w * self._mm_per_px) * 0.5, 2)
            cy = round((self._canvas_h * self._mm_per_px) * 0.5, 2)
            if not any(abs(g - cx) < 0.05 for g in self._guides_v_mm):
                self._guides_v_mm.append(cx)
            if not any(abs(g - cy) < 0.05 for g in self._guides_h_mm):
                self._guides_h_mm.append(cy)
            self._guides_visible = True
            self.viewport().update()

    def clear_guides(self) -> None:
        self._guides_v_mm.clear()
        self._guides_h_mm.clear()
        self.viewport().update()

    def set_zoom_box_mode(self, enabled: bool) -> None:
        self._zoom_box_mode = bool(enabled)
        self._zoom_box_origin = None
        self.setCursor(Qt.CursorShape.CrossCursor if enabled else Qt.CursorShape.ArrowCursor)

    def zoom_to_selection(self) -> None:
        """Aspire-style Zoom to Selection (or Fit Content if nothing is selected)."""
        rect = QRectF()
        for it in self._scene.selectedItems():
            rect = rect.united(it.sceneBoundingRect()) if not rect.isEmpty() else it.sceneBoundingRect()
        if rect.isEmpty() and self._selected_path_ids:
            for pid, it in getattr(self, "_path_items", {}).items():
                if pid in self._selected_path_ids:
                    r = it.sceneBoundingRect()
                    rect = rect.united(r) if not rect.isEmpty() else r
        if rect.isEmpty() or rect.width() < 1 or rect.height() < 1:
            self.fit_content()
            return
        pad_x = max(12.0, rect.width() * 0.22)
        pad_y = max(12.0, rect.height() * 0.22)
        self.fitInView(rect.adjusted(-pad_x, -pad_y, pad_x, pad_y), Qt.AspectRatioMode.KeepAspectRatio)
        self.viewport().update()

    def _hit_guide_at(self, pos: QPoint) -> tuple[str, int] | None:
        if not self._guides_visible or self._mm_per_px <= 1e-6:
            return None
        m = float(self._mm_per_px)
        for i, gx in enumerate(self._guides_v_mm):
            vx = self.mapFromScene(QPointF(gx / m, 0.0)).x()
            if abs(pos.x() - vx) <= 6:
                return ("v", i)
        for i, gy in enumerate(self._guides_h_mm):
            vy = self.mapFromScene(QPointF(0.0, gy / m)).y()
            if abs(pos.y() - vy) <= 6:
                return ("h", i)
        return None

    def set_canvas_background(self, bg_hex: str) -> None:
        """Set independent 2D canvas background color while keeping grid & rulers crisp."""
        col = QColor(bg_hex)
        if not col.isValid():
            return
        self._canvas_bg_hex = col.name()
        self.setBackgroundBrush(QBrush(col))
        self.viewport().update()

    def set_layer_states(self, hidden_ids: set[str], locked_ids: set[str]) -> None:
        """Update preview-only layer visibility and edit-blocking layer lock states."""
        new_h = set(hidden_ids)
        new_l = set(locked_ids)
        changed = (new_h != self._hidden_layer_ids) or (new_l != self._locked_layer_ids)
        self._hidden_layer_ids = new_h
        self._locked_layer_ids = new_l
        if changed:
            self._rebuild_scene()

    def set_canvas_grid_options(
        self,
        *,
        grid_visible: bool | None = None,
        rulers_visible: bool | None = None,
        snap_to_grid: bool | None = None,
        grid_spacing_mm: float | None = None,
        show_stock_boundary: bool | None = None,
        display_units: str | None = None,
        stock_w_mm: float | None = None,
        stock_h_mm: float | None = None,
    ) -> None:
        """Configure optional 2D canvas rulers, metric grid, snap-to-grid, and stock/finished boundaries."""
        if grid_visible is not None:
            self._grid_visible = bool(grid_visible)
        if rulers_visible is not None:
            self._rulers_visible = bool(rulers_visible)
        if snap_to_grid is not None:
            self._snap_to_grid = bool(snap_to_grid)
        if grid_spacing_mm is not None:
            self._grid_spacing_mm = max(1.0, float(grid_spacing_mm))
        if show_stock_boundary is not None:
            self._show_stock_boundary = bool(show_stock_boundary)
        if display_units is not None:
            self._display_units = "inch" if display_units == "inch" else "mm"
        if stock_w_mm is not None:
            self._stock_w_mm = max(0.0, float(stock_w_mm))
        if stock_h_mm is not None:
            self._stock_h_mm = max(0.0, float(stock_h_mm))
        self.viewport().update()

    def snap_point_px(self, x_px: float, y_px: float) -> tuple[float, float]:
        """Snap a scene coordinate (px) to guidelines, job centerlines, and active metric grid."""
        if self._mm_per_px <= 1e-6:
            return (x_px, y_px)
        m = float(self._mm_per_px)
        sx, sy = x_px, y_px
        tol_px = max(3.0, 4.0 / m)
        if self._guides_visible:
            for gx in self._guides_v_mm:
                if abs(sx - (gx / m)) <= tol_px:
                    sx = gx / m
                    break
            for gy in self._guides_h_mm:
                if abs(sy - (gy / m)) <= tol_px:
                    sy = gy / m
                    break
        if self._snap_to_grid:
            step_px = max(0.5, float(self._grid_spacing_mm) / m)
            if sx == x_px:
                sx = round(sx / step_px) * step_px
            if sy == y_px:
                sy = round(sy / step_px) * step_px
        return (sx, sy)

    def drawForeground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawForeground(painter, rect)
        if self._canvas_w <= 0 or self._canvas_h <= 0 or self._mm_per_px <= 1e-6:
            return
        m = float(self._mm_per_px)
        w_px = float(self._canvas_w)
        h_px = float(self._canvas_h)

        # 1. Metric Grid (scene space, cosmetic lines)
        if self._grid_visible:
            step_mm = max(1.0, float(self._grid_spacing_mm))
            step_px = step_mm / m
            # Auto-coarsen visually if zoomed far out so grid never turns solid
            view_scale = max(1e-4, abs(self.transform().m11()))
            while step_px * view_scale < 8.0:
                step_px *= 2.0
                step_mm *= 2.0
            painter.save()
            minor_pen = QPen(QColor(148, 163, 184, 52), 1.0)
            minor_pen.setCosmetic(True)
            major_pen = QPen(QColor(148, 163, 184, 105), 1.2)
            major_pen.setCosmetic(True)
            x0 = max(0.0, float(int(rect.left() // step_px)) * step_px)
            x1 = min(w_px, rect.right())
            y0 = max(0.0, float(int(rect.top() // step_px)) * step_px)
            y1 = min(h_px, rect.bottom())
            gx = x0
            ix = int(round(x0 / step_px))
            while gx <= x1 + 1e-3:
                painter.setPen(major_pen if (ix % 5 == 0) else minor_pen)
                painter.drawLine(QPointF(gx, max(0.0, rect.top())), QPointF(gx, min(h_px, rect.bottom())))
                gx += step_px
                ix += 1
            gy = y0
            iy = int(round(y0 / step_px))
            while gy <= y1 + 1e-3:
                painter.setPen(major_pen if (iy % 5 == 0) else minor_pen)
                painter.drawLine(QPointF(max(0.0, rect.left()), gy), QPointF(min(w_px, rect.right()), gy))
                gy += step_px
                iy += 1
            painter.restore()

        # 2. Clear Stock Blank vs. Finished Part Boundaries
        if self._show_stock_boundary and self._paths:
            painter.save()
            # Finished part bounding box across active non-reference paths
            p_min_x, p_min_y, p_max_x, p_max_y = 1e9, 1e9, -1e9, -1e9
            for rec in self._paths:
                for sp in rec.subpaths:
                    bx0, by0, bx1, by1 = subpath_bbox(sp)
                    p_min_x = min(p_min_x, bx0)
                    p_min_y = min(p_min_y, by0)
                    p_max_x = max(p_max_x, bx1)
                    p_max_y = max(p_max_y, by1)
            if p_max_x > p_min_x and p_max_y > p_min_y:
                part_pen = QPen(QColor("#10b981"), 1.6, Qt.PenStyle.SolidLine)
                part_pen.setCosmetic(True)
                painter.setPen(part_pen)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(QRectF(p_min_x, p_min_y, p_max_x - p_min_x, p_max_y - p_min_y))

                sw_px = (self._stock_w_mm / m) if self._stock_w_mm > 1.0 else w_px
                sh_px = (self._stock_h_mm / m) if self._stock_h_mm > 1.0 else h_px
                cx_p = (p_min_x + p_max_x) * 0.5
                cy_p = (p_min_y + p_max_y) * 0.5
                stock_rect = QRectF(cx_p - sw_px * 0.5, cy_p - sh_px * 0.5, sw_px, sh_px)
                stock_pen = QPen(QColor("#f59e0b"), 1.8, Qt.PenStyle.DashLine)
                stock_pen.setCosmetic(True)
                painter.setPen(stock_pen)
                painter.drawRect(stock_rect)
            painter.restore()

        # 2b. Aspire-style Draggable Guidelines (cyan dashed lines in scene space)
        if self._guides_visible and (self._guides_v_mm or self._guides_h_mm):
            painter.save()
            gpen = QPen(QColor("#06b6d4"), 1.3, Qt.PenStyle.DashLine)
            gpen.setCosmetic(True)
            painter.setPen(gpen)
            for gx in self._guides_v_mm:
                sx_g = gx / m
                painter.drawLine(QPointF(sx_g, rect.top()), QPointF(sx_g, rect.bottom()))
            for gy in self._guides_h_mm:
                sy_g = gy / m
                painter.drawLine(QPointF(rect.left(), sy_g), QPointF(rect.right(), sy_g))
            painter.restore()

        # 2b. 2D Toolpath Line & Solid Preview Overlay (#11)
        if self._tp_overlay_visible and self._tp_overlay_polylines_mm:
            painter.save()
            inv_m = 1.0 / m
            if self._tp_overlay_solid:
                w_px = max(1.0, self._tp_overlay_width_mm * inv_m)
                spen = QPen(QColor(139, 92, 246, 95), w_px, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
                painter.setPen(spen)
                for pl in self._tp_overlay_polylines_mm:
                    if len(pl) >= 2:
                        qpp = QPainterPath()
                        qpp.moveTo(pl[0][0] * inv_m, pl[0][1] * inv_m)
                        for px_m, py_m in pl[1:]:
                            qpp.lineTo(px_m * inv_m, py_m * inv_m)
                        painter.drawPath(qpp)
            lpen = QPen(QColor(37, 99, 235, 220), 1.35)
            lpen.setCosmetic(True)
            painter.setPen(lpen)
            for pl in self._tp_overlay_polylines_mm:
                if len(pl) >= 2:
                    qpp = QPainterPath()
                    qpp.moveTo(pl[0][0] * inv_m, pl[0][1] * inv_m)
                    for px_m, py_m in pl[1:]:
                        qpp.lineTo(px_m * inv_m, py_m * inv_m)
                    painter.drawPath(qpp)
            painter.restore()

        # 2c. Interactive Holding Tabs Overlay (#8)
        if self._interactive_tabs_mm:
            painter.save()
            inv_m = 1.0 / m
            view_scale = max(1e-4, abs(self.transform().m11()))
            rad_sc = 7.5 / view_scale
            t_pen = QPen(QColor("#b45309"), 1.6)
            t_pen.setCosmetic(True)
            painter.setPen(t_pen)
            painter.setBrush(QBrush(QColor("#fde047")))
            for tx_mm, ty_mm in self._interactive_tabs_mm:
                tx, ty = tx_mm * inv_m, ty_mm * inv_m
                painter.drawRect(QRectF(tx - rad_sc, ty - rad_sc, rad_sc * 2.0, rad_sc * 2.0))
            painter.restore()

        # 2d. Interactive Polyline / 3-Point Arc / 2-Point Calibrate Rubber Preview (#6, #19)
        if self._interactive_tool in ("polyline", "arc3", "calibrate") and self._interactive_pts:
            painter.save()
            ipen = QPen(QColor("#0284c7" if self._interactive_tool != "calibrate" else "#dc2626"), 1.8, Qt.PenStyle.DashLine)
            ipen.setCosmetic(True)
            painter.setPen(ipen)
            pts_draw = list(self._interactive_pts)
            if self._interactive_hover is not None:
                pts_draw.append(self._interactive_hover)
            for i in range(len(pts_draw) - 1):
                painter.drawLine(QPointF(pts_draw[i][0], pts_draw[i][1]), QPointF(pts_draw[i + 1][0], pts_draw[i + 1][1]))
            view_scale = max(1e-4, abs(self.transform().m11()))
            r_pt = 4.0 / view_scale
            painter.setBrush(QBrush(QColor("#0284c7" if self._interactive_tool != "calibrate" else "#dc2626")))
            for px_i, py_i in self._interactive_pts:
                painter.drawEllipse(QPointF(px_i, py_i), r_pt, r_pt)
            painter.restore()

        # 3. Pinned Top & Left Rulers in viewport coordinates
        if self._rulers_visible:
            painter.save()
            painter.resetTransform()
            vw = self.viewport().width()
            vh = self.viewport().height()
            r_sz = 22
            bg_col = QColor("#111827")
            tick_col = QColor("#94a3b8")
            txt_col = QColor("#e2e8f0")
            painter.fillRect(0, 0, vw, r_sz, bg_col)
            painter.fillRect(0, 0, r_sz, vh, bg_col)
            painter.setPen(QPen(QColor("#334155"), 1))
            painter.drawLine(r_sz, r_sz, vw, r_sz)
            painter.drawLine(r_sz, r_sz, r_sz, vh)

            unit_div = 25.4 if self._display_units == "inch" else 1.0
            unit_lbl = "in" if self._display_units == "inch" else "mm"
            font = painter.font()
            font.setPointSize(8)
            painter.setFont(font)
            painter.setPen(txt_col)
            painter.drawText(QRectF(0, 0, r_sz, r_sz), Qt.AlignmentFlag.AlignCenter, unit_lbl)

            # Choose clean ruler major tick step in display units
            p0_scene = self.mapToScene(QPoint(r_sz, r_sz))
            p1_scene = self.mapToScene(QPoint(r_sz + 80, r_sz))
            units_per_80px = max(1e-4, abs(p1_scene.x() - p0_scene.x()) * m / unit_div)
            nice_steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 20, 25, 50, 100, 200, 500]
            major_u = nice_steps[-1]
            for ns in nice_steps:
                if ns >= units_per_80px:
                    major_u = ns
                    break
            step_scene_px = (major_u * unit_div) / m

            # Horizontal ruler ticks
            top_left_s = self.mapToScene(QPoint(r_sz, 0))
            top_right_s = self.mapToScene(QPoint(vw, 0))
            start_ix = int(top_left_s.x() // step_scene_px) - 1
            end_ix = int(top_right_s.x() // step_scene_px) + 1
            for k in range(start_ix, end_ix + 1):
                sx = k * step_scene_px
                vx = int(round(self.mapFromScene(QPointF(sx, 0.0)).x()))
                if vx < r_sz or vx > vw:
                    continue
                painter.setPen(tick_col)
                painter.drawLine(vx, r_sz - 7, vx, r_sz)
                val = k * major_u
                lbl = f"{val:.1f}" if major_u < 1 else f"{int(round(val))}"
                painter.setPen(txt_col)
                painter.drawText(vx + 2, 11, lbl)

            # Vertical ruler ticks
            bot_left_s = self.mapToScene(QPoint(0, vh))
            start_iy = int(top_left_s.y() // step_scene_px) - 1
            end_iy = int(bot_left_s.y() // step_scene_px) + 1
            for k in range(start_iy, end_iy + 1):
                sy = k * step_scene_px
                vy = int(round(self.mapFromScene(QPointF(0.0, sy)).y()))
                if vy < r_sz or vy > vh:
                    continue
                painter.setPen(tick_col)
                painter.drawLine(r_sz - 7, vy, r_sz, vy)
                val = k * major_u
                lbl = f"{val:.1f}" if major_u < 1 else f"{int(round(val))}"
                painter.save()
                painter.translate(11, vy + 2)
                painter.rotate(-90)
                painter.setPen(txt_col)
                painter.drawText(0, 0, lbl)
                painter.restore()
            painter.restore()

    def set_review_highlight_px(
        self,
        rect_px: tuple[float, float, float, float] | None,
        label: str = "",
        color_hex: str = "#00e5ff",
        polygon_px: list[tuple[float, float]] | None = None,
        is_reliable: bool = True,
    ) -> None:
        """Draw the exact traced polygon boundary (or dashed box if unreliable) on the 2D trace without rebuilding the scene."""
        for it in getattr(self, "_review_hl_items", []):
            try:
                self._scene.removeItem(it)
            except Exception:
                pass
        self._review_hl_items = []
        if rect_px is None:
            return
        x0, y0, x1, y1 = rect_px
        rw, rh = max(8.0, x1 - x0), max(8.0, y1 - y0)
        col = QColor(color_hex)
        fill = QColor(col.red(), col.green(), col.blue(), 28 if is_reliable else 18)
        pen_outer = QPen(QColor("#0f172a"), max(4.0, self._canvas_w * 0.0055))
        pen_inner = QPen(col, max(2.4, self._canvas_w * 0.0034))
        if not is_reliable:
            pen_inner.setStyle(Qt.PenStyle.DashLine)
        if polygon_px and len(polygon_px) >= 3:
            poly = QPolygonF([QPointF(float(px), float(py)) for px, py in polygon_px])
            r_out = self._scene.addPolygon(poly, pen_outer)
            r_in = self._scene.addPolygon(poly, pen_inner, QBrush(fill))
            br = poly.boundingRect()
            x0, y0 = br.left(), br.top()
        else:
            r_out = self._scene.addRect(QRectF(x0, y0, rw, rh), pen_outer)
            r_in = self._scene.addRect(QRectF(x0, y0, rw, rh), pen_inner, QBrush(fill))
        r_out.setZValue(900)
        r_in.setZValue(901)
        self._review_hl_items.extend([r_out, r_in])
        if label:
            t = self._scene.addText(label)
            t.setDefaultTextColor(QColor("#ffffff"))
            f = t.font()
            f.setBold(True)
            f.setPointSize(max(10, int(max(600, self._canvas_w) * 0.015)))
            t.setFont(f)
            tb = t.boundingRect()
            bx = max(4.0, x0)
            by = max(4.0, y0 - tb.height() - 6.0)
            bg = self._scene.addRect(QRectF(bx - 4, by - 2, tb.width() + 8, tb.height() + 4), QPen(col, 2), QBrush(QColor("#0f172a")))
            bg.setZValue(902)
            t.setPos(bx, by)
            t.setZValue(903)
            self._review_hl_items.extend([bg, t])

    def set_cam_tabs_overlay(self, tabs_px: list[tuple[float, float, float]]) -> None:
        """Display or clear hold-down tab markers (x_px, y_px, width_px) on the vector canvas."""
        self._cam_tabs_px = list(tabs_px)
        self._rebuild_scene()

    @property
    def edit_mode(self) -> bool:
        return self._edit_mode

    @property
    def selected_index(self) -> int:
        return self._selected_idx

    @property
    def selected_subpath_index(self) -> int:
        return self._selected_sp_idx

    @property
    def selected_nodes(self) -> set[tuple[int, int]]:
        return set(self._selected_nodes)

    @property
    def pin_pos(self) -> tuple[float, float] | None:
        return self._pin_pos

    @property
    def region_rect(self) -> tuple[float, float, float, float] | None:
        return self._region_rect

    def clear_region(self) -> None:
        self._region_rect = None
        self.region_selected.emit(None)
        self._rebuild_scene()

    def set_region_mode(self, enabled: bool) -> None:
        self._region_mode = enabled
        if enabled:
            self._pin_mode = False
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
            self.setDragMode(
                QGraphicsView.DragMode.NoDrag
                if self._edit_mode
                else QGraphicsView.DragMode.ScrollHandDrag
            )

    def set_pin_mode(self, enabled: bool) -> None:
        self._pin_mode = enabled
        if enabled:
            self._region_mode = False
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self.unsetCursor()
            self.setDragMode(
                QGraphicsView.DragMode.NoDrag
                if self._edit_mode
                else QGraphicsView.DragMode.ScrollHandDrag
            )

    @property
    def selected_node_count(self) -> int:
        return len(self._selected_nodes)

    def set_visible_layers(self, visible_ids: set[str] | None) -> None:
        self._visible_layers = visible_ids
        self._rebuild_scene()

    def set_locked_layers(self, locked_ids: set[str]) -> None:
        self._locked_layers = set(locked_ids)
        if 0 <= self._selected_idx < len(self._paths) and self._paths[self._selected_idx].layer_id in self._locked_layers:
            self.select_path(-1)
        self._rebuild_scene()

    def set_highlighted_subpaths(self, subpaths: set[tuple[int, int]]) -> None:
        self._highlighted_subpaths = set(subpaths)
        self._rebuild_scene()

    def set_show_highlights(self, show: bool) -> None:
        self._show_highlights = show
        self._rebuild_scene()

    def set_reference_paths(self, ref_paths: list[PathRecord]) -> None:
        self._reference_paths = list(ref_paths)
        self._rebuild_scene()

    def set_workspace_mode(self, mode: Literal["perfected", "original", "overlay"]) -> None:
        self._workspace_mode = mode
        self._rebuild_scene()

    def set_cut_fill_opacity(self, opacity: float) -> None:
        """Set cut-body solid fill opacity [0..1]; below 0.99 renders a thin high-contrast outline over the photo."""
        self._cut_fill_opacity = max(0.0, min(1.0, float(opacity)))
        self._rebuild_scene()

    def set_underlay(
        self,
        path: Path | None,
        opacity: float,
        source_art_box_norm: tuple[float, float, float, float] | None = None,
    ) -> None:
        self._underlay_path = path
        self._underlay_opacity = max(0.0, min(1.0, opacity))
        if source_art_box_norm is not None or path is None:
            self._underlay_source_art_box_norm = source_art_box_norm
        self._rebuild_scene()

    @property
    def sculpt_mode(self) -> bool:
        return self._sculpt_mode

    def set_mm_per_px(self, mm_per_px: float) -> None:
        self._mm_per_px = max(1e-5, float(mm_per_px))

    def set_sculpt_mode(self, enabled: bool) -> None:
        self._sculpt_mode = bool(enabled)
        if enabled:
            self._edit_mode = False
            self._pin_mode = False
            self._region_mode = False
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
            self.setCursor(Qt.CursorShape.CrossCursor)
        else:
            self._sculpt_drag_kind = None
            self._sculpt_drag_base_paths = None
            self.unsetCursor()
            self.setDragMode(
                QGraphicsView.DragMode.NoDrag
                if self._edit_mode
                else QGraphicsView.DragMode.ScrollHandDrag
            )
        self._rebuild_scene()

    def set_sculpt_options(
        self,
        *,
        tool: str | None = None,
        region_preset: str | None = None,
        mirror_symmetry: bool | None = None,
        pin_center_stem: bool | None = None,
        brush_radius_mm: float | None = None,
        falloff_mm: float | None = None,
        custom_box_px: tuple[float, float, float, float] | None = None,
        overlay_info: dict | None = None,
    ) -> None:
        if tool is not None:
            self._sculpt_tool = str(tool)
            self._sculpt_seg_pt_a_mm = None
        if region_preset is not None:
            self._sculpt_region_preset = region_preset
        if mirror_symmetry is not None:
            self._sculpt_mirror = bool(mirror_symmetry)
        if pin_center_stem is not None:
            self._sculpt_pin_stem = bool(pin_center_stem)
        if brush_radius_mm is not None:
            self._sculpt_brush_radius_mm = max(2.0, float(brush_radius_mm))
        if falloff_mm is not None:
            self._sculpt_falloff_mm = max(0.0, float(falloff_mm))
        if custom_box_px is not None:
            self._sculpt_custom_box = custom_box_px
        if overlay_info is not None:
            self._sculpt_overlay_info = overlay_info
        if self._sculpt_mode:
            self._rebuild_scene()

    def set_edit_mode(self, enabled: bool) -> None:
        self._edit_mode = enabled
        if enabled:
            self._sculpt_mode = False
            self.unsetCursor()
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
        else:
            if not self._sculpt_mode:
                self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
            self._selected_idx = -1
            self._selected_nodes.clear()
            self.selection_changed.emit(-1)
            self.node_selection_changed.emit(0)
        self._rebuild_scene()

    def set_candidate_shape_preview(self, cand_subpath: SubpathRecord | None) -> None:
        """Render a dashed cyan candidate shape preview overlay on top of vector data."""
        self._candidate_preview_sp = cand_subpath
        self._rebuild_scene()

    def set_wireframe(self, wireframe: bool) -> None:
        self._wireframe = wireframe
        self._rebuild_scene()

    def set_vector_data(
        self,
        paths: list[PathRecord],
        width: int,
        height: int,
        fit: bool = True,
    ) -> None:
        self._paths = list(paths)
        self._canvas_w = width
        self._canvas_h = height
        self._simplify_base_rec = None
        if self._selected_idx >= len(self._paths):
            self._selected_idx = -1
            self._selected_nodes.clear()
            self.selection_changed.emit(-1)
            self.node_selection_changed.emit(0)
        self._rebuild_scene()
        if fit:
            self.fit_content()

    def set_theme_colors(
        self,
        bg_color: str = "#0f172a",
        sheet_color: str = "#f8fafc",
        border_color: str = "#d97706",
        cut_color: str = "#dc2626",
        engrave_color: str = "#0284c7",
    ) -> None:
        self.setBackgroundBrush(QBrush(QColor(bg_color)))
        self._theme_sheet_color = sheet_color
        self._theme_border_color = border_color
        self._theme_cut_color = cut_color
        self._theme_engrave_color = engrave_color
        self._rebuild_scene()

    def focus_selected_or_fit(self, full_fit: bool = False) -> bool:
        """PhysCAD-style F / Shift+F focus: tightly frame selected contour (F), or fit full canvas (Shift+F)."""
        if not full_fit and 0 <= self._selected_idx < len(self._paths):
            rec = self._paths[self._selected_idx]
            sp_i = self._selected_sp_idx if 0 <= self._selected_sp_idx < len(rec.subpaths) else 0
            if rec.subpaths:
                min_x, min_y, max_x, max_y = subpath_bbox(rec.subpaths[sp_i])
                span = max(8.0, max_x - min_x, max_y - min_y)
                pad = max(12.0, span * 0.45)
                cx = (min_x + max_x) * 0.5
                cy = (min_y + max_y) * 0.5
                half = span * 0.5 + pad
                target_r = QRectF(cx - half, cy - half, half * 2.0, half * 2.0)
                self.resetTransform()
                self.fitInView(target_r, Qt.AspectRatioMode.KeepAspectRatio)
                return True
        self.fit_content()
        return False

    def select_and_focus_subpath(self, path_idx: int, subpath_idx: int) -> bool:
        """Programmatically select, highlight, and tightly frame a specific `(path_idx, subpath_idx)` contour."""
        if not (0 <= path_idx < len(self._paths)):
            return False
        rec = self._paths[path_idx]
        if not (0 <= subpath_idx < len(rec.subpaths)):
            return False
        self._selected_idx = path_idx
        self._selected_sp_idx = subpath_idx
        self._selected_nodes.clear()
        self._highlighted_subpaths = {(path_idx, subpath_idx)}
        self._show_highlights = True
        self.selection_changed.emit(path_idx)
        self.node_selection_changed.emit(0)
        self._rebuild_scene()
        return self.focus_selected_or_fit(full_fit=False)

    def focus_mm_point_pair(self, pt_a_mm: tuple[float, float], pt_b_mm: tuple[float, float]) -> None:
        """Frame a bridge or feature span given two mm coordinates."""
        m = max(1e-6, self._mm_per_px)
        ax, ay = pt_a_mm[0] / m, pt_a_mm[1] / m
        bx, by = pt_b_mm[0] / m, pt_b_mm[1] / m
        cx, cy = (ax + bx) * 0.5, (ay + by) * 0.5
        span = max(25.0 / m, abs(ax - bx), abs(ay - by)) * 2.4
        target_r = QRectF(cx - span, cy - span, span * 2.0, span * 2.0)
        self.resetTransform()
        self.fitInView(target_r, Qt.AspectRatioMode.KeepAspectRatio)

    def clear_vector(self) -> None:
        self._paths = []
        self._cam_tabs_px = []
        self._canvas_w = 0
        self._canvas_h = 0
        self._selected_idx = -1
        self._selected_nodes.clear()
        self._simplify_base_rec = None
        self._path_items = []
        self._anchor_items = {}
        self._handle_lines = []
        self._scene.clear()
        self.selection_changed.emit(-1)
        self.node_selection_changed.emit(0)

    def select_path(self, path_idx: int, click_pt: tuple[float, float] | None = None) -> None:
        if self._edit_mode and 0 <= path_idx < len(self._paths) and self._paths[path_idx].layer_id in self._locked_layers:
            return
        new_sp = 0
        if 0 <= path_idx < len(self._paths) and click_pt is not None:
            new_sp = nearest_subpath_index(self._paths[path_idx], click_pt)
        if path_idx == self._selected_idx and new_sp == self._selected_sp_idx:
            return
        self._selected_idx = path_idx
        self._selected_sp_idx = new_sp
        self._selected_nodes.clear()
        self._simplify_base_rec = None
        self.selection_changed.emit(path_idx)
        self.node_selection_changed.emit(0)
        self._rebuild_scene()

    def delete_selected_nodes_or_path(self) -> bool:
        """Delete selected anchor nodes if any; otherwise delete the selected path."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return False

        if self._selected_nodes:
            rec = self._paths[self._selected_idx]
            by_sp: dict[int, set[int]] = {}
            for sp_i, a_i in self._selected_nodes:
                by_sp.setdefault(sp_i, set()).add(a_i)
            new_sps = []
            for sp_i, sp in enumerate(rec.subpaths):
                if sp_i in by_sp:
                    updated = delete_subpath_anchors(sp, by_sp[sp_i])
                    if updated is not None:
                        new_sps.append(updated)
                else:
                    new_sps.append(sp)
            self._selected_nodes.clear()
            self.node_selection_changed.emit(0)
            if not new_sps:
                self._paths = [p for i, p in enumerate(self._paths) if i != self._selected_idx]
                self._selected_idx = -1
                self.selection_changed.emit(-1)
            else:
                self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(new_sps))
            self._rebuild_scene()
            self.paths_committed.emit(list(self._paths))
            return True

        new_paths = [p for i, p in enumerate(self._paths) if i != self._selected_idx]
        self._selected_idx = -1
        self._paths = new_paths
        self.selection_changed.emit(-1)
        self._rebuild_scene()
        self.paths_committed.emit(list(self._paths))
        return True

    def convert_selected_to_shape(self, shape: str, params: dict | None = None) -> bool:
        """Replace selected subpath(s) with a clean canonical primitive shape."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return False
        rec = self._paths[self._selected_idx]
        if not rec.subpaths:
            return False

        target_sps = {sp_i for sp_i, _ in self._selected_nodes} if self._selected_nodes else {0}
        new_sps = list(rec.subpaths)
        for sp_i in target_sps:
            if not (0 <= sp_i < len(new_sps)):
                continue
            cur_sp = new_sps[sp_i]
            bbox = subpath_bbox(cur_sp)
            orig_sign = 1.0 if subpath_signed_area(cur_sp) >= 0 else -1.0
            min_x, min_y, max_x, max_y = bbox
            cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
            w_px, h_px = max(1.0, max_x - min_x), max(1.0, max_y - min_y)
            pts, _ = _subpath_anchor_points(cur_sp)
            ang_rad, cu, cv, wu, hv = compute_min_obb(pts) if len(pts) >= 3 else (0.0, cx, cy, w_px, h_px)

            p = params or {}
            if shape == "circle":
                new_sps[sp_i] = generate_clean_circle(cx, cy, (wu + hv) * 0.25, orig_sign)
            elif shape == "square":
                new_sps[sp_i] = generate_clean_square(cu, cv, (wu + hv) * 0.5, ang_rad, orig_sign)
            elif shape == "rotated_rectangle":
                new_sps[sp_i] = generate_clean_rotated_rectangle(cu, cv, wu, hv, ang_rad, orig_sign)
            elif shape == "rectangle":
                new_sps[sp_i] = generate_clean_rectangle(cx, cy, w_px, h_px, 0.0, orig_sign)
            elif shape == "diamond":
                new_sps[sp_i] = generate_clean_diamond(cu, cv, wu, hv, ang_rad, orig_sign)
            elif shape == "ellipse":
                new_sps[sp_i] = generate_clean_ellipse(cu, cv, wu * 0.5, hv * 0.5, ang_rad, orig_sign)
            elif shape == "rounded_rectangle":
                new_sps[sp_i] = generate_clean_rounded_rectangle(cu, cv, wu, hv, min(wu, hv) * 0.2, ang_rad, orig_sign)
            elif shape == "slot":
                new_sps[sp_i] = generate_clean_slot(cu, cv, max(wu, hv), min(wu, hv), ang_rad, orig_sign)
            else:
                new_sps[sp_i] = fit_rectangle_subpath(bbox, target_sign=orig_sign)

        self._selected_nodes.clear()
        self.node_selection_changed.emit(0)
        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(new_sps))
        self._rebuild_scene()
        self.paths_committed.emit(list(self._paths))
        return True

    def preview_simplify_selected(self, tolerance_px: float) -> int:
        """Live-preview simplification on the selected path without committing undo yet."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return 0
        if self._simplify_base_rec is None:
            self._simplify_base_rec = self._paths[self._selected_idx]
        base = self._simplify_base_rec
        new_sps = tuple(simplify_subpath(sp, tolerance_px) for sp in base.subpaths)
        updated = rebuild_path_record(base, new_sps)
        self._paths[self._selected_idx] = updated
        self._selected_nodes.clear()
        self._rebuild_scene()
        return sum(len(sp.segments) for sp in updated.subpaths)

    def commit_simplify_selected(self) -> None:
        """Commit the live-simplified path to the undo stack."""
        if self._simplify_base_rec is None or not (0 <= self._selected_idx < len(self._paths)):
            return
        # Temporarily restore base so MainWindow records base on undo stack
        edited = self._paths[self._selected_idx]
        self._paths[self._selected_idx] = self._simplify_base_rec
        self._simplify_base_rec = None
        new_list = list(self._paths)
        new_list[self._selected_idx] = edited
        self._paths = new_list
        self.paths_committed.emit(list(self._paths))

    def straighten_selected(self) -> bool:
        """Make selected segments/nodes straight lines."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return False
        rec = self._paths[self._selected_idx]
        if not (0 <= self._selected_sp_idx < len(rec.subpaths)):
            return False
        sps = list(rec.subpaths)
        a_indices = {a_i for sp_i, a_i in self._selected_nodes if sp_i == self._selected_sp_idx}
        sps[self._selected_sp_idx] = straighten_subpath_anchors(sps[self._selected_sp_idx], a_indices)
        self._selected_nodes.clear()
        self.node_selection_changed.emit(0)
        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(sps))
        self._rebuild_scene()
        self.paths_committed.emit(list(self._paths))
        return True

    def align_selected(self, axis: Literal["horizontal", "vertical"]) -> bool:
        """Align selected anchor nodes horizontally or vertically."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return False
        rec = self._paths[self._selected_idx]
        if not (0 <= self._selected_sp_idx < len(rec.subpaths)):
            return False
        a_indices = {a_i for sp_i, a_i in self._selected_nodes if sp_i == self._selected_sp_idx}
        if len(a_indices) < 2:
            return False
        sps = list(rec.subpaths)
        sps[self._selected_sp_idx] = align_subpath_anchors(sps[self._selected_sp_idx], a_indices, axis)
        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(sps))
        self._rebuild_scene()
        self.paths_committed.emit(list(self._paths))
        return True

    def smooth_selected(self) -> bool:
        """Convert selected contour/nodes into smooth Bezier curves."""
        if not (0 <= self._selected_idx < len(self._paths)):
            return False
        rec = self._paths[self._selected_idx]
        if not (0 <= self._selected_sp_idx < len(rec.subpaths)):
            return False
        a_indices = {a_i for sp_i, a_i in self._selected_nodes if sp_i == self._selected_sp_idx}
        sps = list(rec.subpaths)
        sps[self._selected_sp_idx] = smooth_subpath_anchors(sps[self._selected_sp_idx], a_indices)
        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(sps))
        self._rebuild_scene()
        self.paths_committed.emit(list(self._paths))
        return True

    def mousePressEvent(self, event) -> None:
        # 0. Aspire-style Box Zoom mode
        if self._zoom_box_mode and event.button() == Qt.MouseButton.LeftButton:
            self._zoom_box_origin = event.pos()
            self._rubber_band.setGeometry(QRect(self._zoom_box_origin, self._zoom_box_origin))
            self._rubber_band.show()
            event.accept()
            return

        # 0b. Pull new Guidelines directly from Top/Left Rulers (or drag/right-click existing guides!)
        if self._rulers_visible and self._mm_per_px > 1e-6:
            pos = event.pos()
            if event.button() == Qt.MouseButton.LeftButton and pos.y() <= 22 and pos.x() > 22:
                gy = round(self.mapToScene(pos).y() * self._mm_per_px, 2)
                self._guides_h_mm.append(gy)
                self._guides_visible = True
                self._drag_guide = ("h", len(self._guides_h_mm) - 1)
                self.viewport().update()
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton and pos.x() <= 22 and pos.y() > 22:
                gx = round(self.mapToScene(pos).x() * self._mm_per_px, 2)
                self._guides_v_mm.append(gx)
                self._guides_visible = True
                self._drag_guide = ("v", len(self._guides_v_mm) - 1)
                self.viewport().update()
                event.accept()
                return
            ghit = self._hit_guide_at(pos)
            if ghit is not None:
                if event.button() == Qt.MouseButton.LeftButton:
                    self._drag_guide = ghit
                    event.accept()
                    return
                if event.button() == Qt.MouseButton.RightButton:
                    from PySide6.QtWidgets import QInputDialog, QMenu
                    kind, idx = ghit
                    cur_val = self._guides_v_mm[idx] if kind == "v" else self._guides_h_mm[idx]
                    menu = QMenu(self)
                    a_pos = menu.addAction(f"Set Exact {'X' if kind == 'v' else 'Y'} Position (mm)…")
                    a_del = menu.addAction("Delete Guide")
                    act = menu.exec(event.globalPosition().toPoint())
                    if act == a_pos:
                        val, ok = QInputDialog.getDouble(self, "Guide Position", f"{'X' if kind == 'v' else 'Y'} (mm):", cur_val, -5000.0, 5000.0, 2)
                        if ok:
                            if kind == "v":
                                self._guides_v_mm[idx] = round(float(val), 2)
                            else:
                                self._guides_h_mm[idx] = round(float(val), 2)
                            self.viewport().update()
                    elif act == a_del:
                        if kind == "v":
                            self._guides_v_mm.pop(idx)
                        else:
                            self._guides_h_mm.pop(idx)
                        self.viewport().update()
                    event.accept()
                    return

        if (not self._sculpt_mode) and event.button() == Qt.MouseButton.LeftButton and self._paths:
            if not (event.modifiers() & Qt.KeyboardModifier.AltModifier):
                sp_click = self.mapToScene(event.pos())
                self.canvas_clicked_px.emit(float(sp_click.x()), float(sp_click.y()))

        if (not self._sculpt_mode) and event.button() == Qt.MouseButton.LeftButton and (event.modifiers() & Qt.KeyboardModifier.AltModifier) and self._paths:
            self.set_sculpt_mode(True)
            self._sculpt_tool = "rectangle"
            self.sculpt_live_changed.emit({"kind": "alt_sculpt_activated"})

        if self._sculpt_mode and event.button() == Qt.MouseButton.LeftButton and self._paths:
            sp = self.mapToScene(event.pos())
            item = self.itemAt(event.pos())
            m = max(1e-6, self._mm_per_px)
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier)

            if isinstance(item, _SculptHandleItem) and not alt:
                self._sculpt_drag_kind = item.handle_kind
                self._sculpt_drag_origin = QPointF(sp.x(), sp.y())
                self._sculpt_drag_base_paths = list(self._paths)
                if self._sculpt_overlay_info and self._sculpt_overlay_info.get("selection_box_mm"):
                    bmm = self._sculpt_overlay_info["selection_box_mm"]
                    self._sculpt_drag_reg = {
                        "x0_px": bmm[0] / m,
                        "y0_px": bmm[1] / m,
                        "x1_px": bmm[2] / m,
                        "y1_px": bmm[3] / m,
                        "x0_mm": bmm[0],
                        "y0_mm": bmm[1],
                        "x1_mm": bmm[2],
                        "y1_mm": bmm[3],
                    }
                else:
                    self._sculpt_drag_reg = compute_cross_sculpt_region(
                        self._paths, m, self._sculpt_region_preset, self._sculpt_custom_box
                    )
                event.accept()
                return

            active_tool = "rectangle" if alt else self._sculpt_tool
            if active_tool == "contour":
                self.sculpt_live_changed.emit({
                    "kind": "click_contour",
                    "x_mm": sp.x() * m,
                    "y_mm": sp.y() * m,
                    "additive": shift,
                })
                event.accept()
                return

            if active_tool == "boundary_segment":
                cur_mm = (sp.x() * m, sp.y() * m)
                if self._sculpt_seg_pt_a_mm is None:
                    self._sculpt_seg_pt_a_mm = cur_mm
                    self._rebuild_scene()
                    self.sculpt_live_changed.emit({"kind": "segment_pt_a_set", "pt_a_mm": list(cur_mm)})
                else:
                    pt_a = self._sculpt_seg_pt_a_mm
                    self._sculpt_seg_pt_a_mm = None
                    self.sculpt_live_changed.emit({
                        "kind": "resolve_segment",
                        "pt_a_mm": list(pt_a),
                        "pt_b_mm": list(cur_mm),
                    })
                event.accept()
                return

            if active_tool in ("rectangle", "pin_box"):
                self._rubber_origin = event.pos()
                self._rubber_band.setGeometry(QRect(self._rubber_origin, QSize()))
                self._rubber_band.show()
                self._marquee_active = True
                self._sculpt_drag_kind = "pin_box" if active_tool == "pin_box" else "custom_box"
                event.accept()
                return

            if active_tool in ("lasso", "brush"):
                self._sculpt_drag_kind = f"draw_{active_tool}"
                self._sculpt_live_pts = [(sp.x(), sp.y())]
                self._rebuild_scene()
                event.accept()
                return

        if self._region_mode and event.button() == Qt.MouseButton.LeftButton:
            self._rubber_origin = event.pos()
            self._rubber_band.setGeometry(QRect(self._rubber_origin, QSize()))
            self._rubber_band.show()
            self._marquee_active = True
            event.accept()
            return
        if self._pin_mode and event.button() == Qt.MouseButton.LeftButton:
            sp = self.mapToScene(event.pos())
            self._pin_pos = (sp.x(), sp.y())
            self.pin_placed.emit(sp.x(), sp.y())
            self._rebuild_scene()
            event.accept()
            return
        if self._edit_mode and event.button() == Qt.MouseButton.LeftButton:
            item = self.itemAt(event.pos())
            if item is None or not isinstance(
                item, (_EditablePathItem, _AnchorNodeItem, _ControlHandleItem)
            ):
                if 0 <= self._selected_idx < len(self._paths):
                    # Start marquee node selection box
                    self._rubber_origin = event.pos()
                    self._rubber_band.setGeometry(QRect(self._rubber_origin, QSize()))
                    self._rubber_band.show()
                    self._marquee_active = True
                    event.accept()
                    return
        # Interactive CAD tools: Polyline (#6), 3-Pt Arc (#6), Scissors Trim (#7), 2-Pt Calibrate (#19), Interactive Tabs (#8)
        if self._interactive_tool and not self._edit_mode and not self._sculpt_mode:
            sp = self.mapToScene(event.pos())
            m = max(1e-4, float(self._mm_per_px or 1.0))
            if event.button() == Qt.MouseButton.RightButton:
                if self._interactive_tool == "polyline" and len(self._interactive_pts) >= 2:
                    pts_out = list(self._interactive_pts)
                    self.set_interactive_tool("")
                    self.interactive_polyline_finished.emit(pts_out, False)
                else:
                    self.set_interactive_tool("")
                event.accept()
                return
            if event.button() == Qt.MouseButton.LeftButton:
                t = self._interactive_tool
                if t == "trim":
                    self.scissors_trim_clicked.emit(float(sp.x()), float(sp.y()))
                    event.accept()
                    return
                if t == "calibrate":
                    self._interactive_pts.append((float(sp.x()), float(sp.y())))
                    if len(self._interactive_pts) >= 2:
                        p1, p2 = self._interactive_pts[0], self._interactive_pts[1]
                        self.set_interactive_tool("")
                        self.calibrate_2pt_picked.emit(p1[0], p1[1], p2[0], p2[1])
                    else:
                        self.viewport().update()
                    event.accept()
                    return
                if t == "arc3":
                    self._interactive_pts.append((float(sp.x()), float(sp.y())))
                    if len(self._interactive_pts) >= 3:
                        p1, p2, p3 = self._interactive_pts[0], self._interactive_pts[1], self._interactive_pts[2]
                        self.set_interactive_tool("")
                        self.interactive_arc3_finished.emit(p1[0], p1[1], p2[0], p2[1], p3[0], p3[1])
                    else:
                        self.viewport().update()
                    event.accept()
                    return
                if t == "polyline":
                    pt = (float(sp.x()), float(sp.y()))
                    # Close loop if clicking near first point (when >= 3 points)
                    if len(self._interactive_pts) >= 3:
                        v_scale = max(1e-4, abs(self.transform().m11()))
                        p0 = self._interactive_pts[0]
                        if ((pt[0] - p0[0]) ** 2 + (pt[1] - p0[1]) ** 2) ** 0.5 * v_scale <= 10.0:
                            pts_out = list(self._interactive_pts)
                            self.set_interactive_tool("")
                            self.interactive_polyline_finished.emit(pts_out, True)
                            event.accept()
                            return
                    self._interactive_pts.append(pt)
                    self.viewport().update()
                    event.accept()
                    return
                if t == "tabs":
                    x_mm, y_mm = float(sp.x()) * m, float(sp.y()) * m
                    v_scale = max(1e-4, abs(self.transform().m11()))
                    hit_tol_mm = (10.0 / v_scale) * m
                    hit_idx = -1
                    for idx_t, tp in enumerate(self._interactive_tabs_mm):
                        if ((tp[0] - x_mm) ** 2 + (tp[1] - y_mm) ** 2) ** 0.5 <= hit_tol_mm:
                            hit_idx = idx_t
                            break
                    if hit_idx >= 0:
                        if event.modifiers() & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.AltModifier):
                            # Shift/Alt+Click deletes the tab
                            self._interactive_tabs_mm.pop(hit_idx)
                            self.interactive_tabs_changed.emit(list(self._interactive_tabs_mm))
                            self.viewport().update()
                        else:
                            # Drag existing tab
                            self._drag_tab_idx = hit_idx
                    else:
                        self._interactive_tabs_mm.append([round(x_mm, 2), round(y_mm, 2)])
                        self.interactive_tabs_changed.emit(list(self._interactive_tabs_mm))
                        self.viewport().update()
                    event.accept()
                    return

        # Direct 2D vector selection, 8-handle scale, rotation, drag-move & marquee multi-selection!
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self._edit_mode
            and not self._sculpt_mode
            and not self._region_mode
            and not self._pin_mode
            and not self._zoom_box_mode
        ):
            sp = self.mapToScene(event.pos())
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            # 0. Check if user clicked one of the 8 resize handles or the green rotation handle
            if self._sel_handle_centers and not self._sel_bbox_scene.isEmpty() and self._selected_path_ids:
                vp_pos = event.pos()
                hit_handle = ""
                for h_key, h_pt in self._sel_handle_centers.items():
                    hp_vp = self.mapFromScene(h_pt)
                    if abs(vp_pos.x() - hp_vp.x()) <= 10 and abs(vp_pos.y() - hp_vp.y()) <= 10:
                        hit_handle = h_key
                        break
                if hit_handle:
                    sel_set = set(self._selected_path_ids)
                    self._vec_drag_items = [
                        pi for idx_i, pi in enumerate(self._path_items)
                        if idx_i < len(self._paths) and self._paths[idx_i].path_id in sel_set
                    ]
                    self._vec_drag_bbox = QRectF(self._sel_bbox_scene)
                    self._vec_drag_start_scene = sp
                    self._vec_drag_active = True
                    self._vec_drag_scale = (1.0, 1.0)
                    self._vec_drag_angle_deg = 0.0
                    if hit_handle == "rot":
                        self._vec_drag_mode = "rotate"
                        self._vec_drag_anchor = self._vec_drag_bbox.center()
                        self.setCursor(Qt.CursorShape.CrossCursor)
                    else:
                        self._vec_drag_mode = f"scale_{hit_handle}"
                        br = self._vec_drag_bbox
                        opp = {
                            "nw": br.bottomRight(), "n": QPointF(br.center().x(), br.bottom()),
                            "ne": br.bottomLeft(),  "e": QPointF(br.left(), br.center().y()),
                            "se": br.topLeft(),     "s": QPointF(br.center().x(), br.top()),
                            "sw": br.topRight(),    "w": QPointF(br.right(), br.center().y()),
                        }
                        self._vec_drag_anchor = br.center() if shift else opp.get(hit_handle, br.center())
                        self.setCursor(Qt.CursorShape.SizeFDiagCursor if hit_handle in ("nw", "se") else (
                            Qt.CursorShape.SizeBDiagCursor if hit_handle in ("ne", "sw") else (
                                Qt.CursorShape.SizeVerCursor if hit_handle in ("n", "s") else Qt.CursorShape.SizeHorCursor
                            )
                        ))
                    event.accept()
                    return

            hit_idx = -1
            # 1. If clicking inside an already-selected vector's bbox (without Shift), drag that selection!
            if not shift and getattr(self, "_selected_path_ids", None):
                sel_set = set(self._selected_path_ids)
                for p_idx, p_item in enumerate(self._path_items):
                    if p_idx < len(self._paths) and self._paths[p_idx].path_id in sel_set:
                        if p_item.boundingRect().adjusted(-5.0, -5.0, 5.0, 5.0).contains(sp):
                            hit_idx = p_idx
                            break
            # 2. Otherwise pick the smallest-area vector whose bbox contains the click (so text inside filled borders wins!)
            if hit_idx < 0:
                best_area = float("inf")
                for p_idx, p_item in enumerate(self._path_items):
                    br = p_item.boundingRect().adjusted(-4.0, -4.0, 4.0, 4.0)
                    if br.contains(sp):
                        area = br.width() * br.height()
                        if area < best_area:
                            best_area = area
                            hit_idx = p_idx
            if 0 <= hit_idx < len(self._paths):
                pid = self._paths[hit_idx].path_id
                if shift:
                    if pid in self._selected_path_ids:
                        self._selected_path_ids.remove(pid)
                    else:
                        self._selected_path_ids.append(pid)
                else:
                    if pid not in self._selected_path_ids:
                        self._selected_path_ids = [pid]
                self._selected_idx = hit_idx
                self.selection_changed.emit(hit_idx)
                self._rebuild_scene()
                sel_set = set(self._selected_path_ids)
                self._vec_drag_items = [
                    pi for idx_i, pi in enumerate(self._path_items)
                    if idx_i < len(self._paths) and self._paths[idx_i].path_id in sel_set
                ]
                if self._vec_drag_items:
                    self._vec_drag_active = True
                    self._vec_drag_mode = "move"
                    self._vec_drag_start_scene = sp
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                event.accept()
                return
            else:
                # Empty canvas click/drag -> start Rubber-Band Marquee Multi-Selection!
                self._vec_drag_active = True
                self._vec_drag_mode = "marquee"
                self._vec_drag_start_scene = sp
                self._rubber_origin = event.pos()
                self._rubber_band.setGeometry(QRect(self._rubber_origin, QSize()))
                self._rubber_band.show()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._interactive_tool == "polyline" and event.button() == Qt.MouseButton.LeftButton:
            if len(self._interactive_pts) >= 2:
                pts_out = list(self._interactive_pts)
                self.set_interactive_tool("")
                self.interactive_polyline_finished.emit(pts_out, False)
            event.accept()
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and not self._edit_mode
            and not self._sculpt_mode
            and 0 <= self._selected_idx < len(self._paths)
        ):
            self.node_edit_requested.emit(self._selected_idx)
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mouseMoveEvent(self, event) -> None:
        sp = self.mapToScene(event.pos())
        self.cursor_moved.emit(sp.x(), sp.y())
        if self._drag_tab_idx >= 0 and self._drag_tab_idx < len(self._interactive_tabs_mm):
            m = max(1e-4, float(self._mm_per_px or 1.0))
            self._interactive_tabs_mm[self._drag_tab_idx] = [round(float(sp.x()) * m, 2), round(float(sp.y()) * m, 2)]
            self.viewport().update()
            event.accept()
            return
        if self._interactive_tool in ("polyline", "arc3", "calibrate") and self._interactive_pts:
            self._interactive_hover = (float(sp.x()), float(sp.y()))
            self.viewport().update()
            event.accept()
            return
        if getattr(self, "_vec_drag_active", False) and self._vec_drag_start_scene is not None:
            mode = getattr(self, "_vec_drag_mode", "move")
            if mode == "marquee":
                if self._rubber_origin is not None:
                    self._rubber_band.setGeometry(QRect(self._rubber_origin, event.pos()).normalized())
                event.accept()
                return
            if mode == "move":
                dx = sp.x() - self._vec_drag_start_scene.x()
                dy = sp.y() - self._vec_drag_start_scene.y()
                for pi in self._vec_drag_items:
                    pi.setPos(dx, dy)
                if self._sel_box_item is not None:
                    self._sel_box_item.setPos(dx, dy)
                for hi in self._sel_handle_items.values():
                    hi.setPos(dx, dy)
                event.accept()
                return
            if mode == "rotate":
                import math as _m
                cx, cy = self._vec_drag_anchor.x(), self._vec_drag_anchor.y()
                a0 = _m.degrees(_m.atan2(self._vec_drag_start_scene.y() - cy, self._vec_drag_start_scene.x() - cx))
                a1 = _m.degrees(_m.atan2(sp.y() - cy, sp.x() - cx))
                deg = a1 - a0
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    deg = round(deg / 15.0) * 15.0
                self._vec_drag_angle_deg = deg
                from PySide6.QtGui import QTransform
                t = QTransform()
                t.translate(cx, cy)
                t.rotate(deg)
                t.translate(-cx, -cy)
                for pi in self._vec_drag_items:
                    pi.setTransform(t)
                if self._sel_box_item is not None:
                    self._sel_box_item.setTransform(t)
                event.accept()
                return
            if mode.startswith("scale_"):
                hk = mode.replace("scale_", "")
                ax, ay = self._vec_drag_anchor.x(), self._vec_drag_anchor.y()
                dx0 = self._vec_drag_start_scene.x() - ax
                dy0 = self._vec_drag_start_scene.y() - ay
                dx1 = sp.x() - ax
                dy1 = sp.y() - ay
                sx = (dx1 / dx0) if (abs(dx0) > 2.0 and hk in ("nw", "ne", "se", "sw", "e", "w")) else 1.0
                sy = (dy1 / dy0) if (abs(dy0) > 2.0 and hk in ("nw", "ne", "se", "sw", "n", "s")) else 1.0
                # Corner handles preserve aspect ratio unless Alt is held
                if hk in ("nw", "ne", "se", "sw") and not (event.modifiers() & Qt.KeyboardModifier.AltModifier):
                    s = sx if abs(sx - 1.0) >= abs(sy - 1.0) else sy
                    sx = sy = s
                sx = max(0.05, min(20.0, sx))
                sy = max(0.05, min(20.0, sy))
                self._vec_drag_scale = (sx, sy)
                from PySide6.QtGui import QTransform
                t = QTransform()
                t.translate(ax, ay)
                t.scale(sx, sy)
                t.translate(-ax, -ay)
                for pi in self._vec_drag_items:
                    pi.setTransform(t)
                if self._sel_box_item is not None:
                    self._sel_box_item.setTransform(t)
                event.accept()
                return
        if self._sculpt_mode:
            if self._brush_cursor_item is not None:
                self._brush_cursor_item.setPos(sp.x(), sp.y())
            if self._brush_mirror_item is not None and self._paths:
                reg_c = self._sculpt_drag_reg or compute_cross_sculpt_region(
                    self._paths, self._mm_per_px, self._sculpt_region_preset, self._sculpt_custom_box
                )
                self._brush_mirror_item.setPos(2.0 * reg_c["cx_px"] - sp.x(), sp.y())

            if self._sculpt_drag_kind in ("draw_lasso", "draw_brush"):
                if not self._sculpt_live_pts or math.hypot(sp.x() - self._sculpt_live_pts[-1][0], sp.y() - self._sculpt_live_pts[-1][1]) >= 2.0:
                    self._sculpt_live_pts.append((sp.x(), sp.y()))
                    self._rebuild_scene()
                event.accept()
                return

            if (
                self._sculpt_drag_kind is not None
                and self._sculpt_drag_kind not in ("custom_box", "pin_box")
                and self._sculpt_drag_origin is not None
                and self._sculpt_drag_reg is not None
            ):
                dx = sp.x() - self._sculpt_drag_origin.x()
                dy = sp.y() - self._sculpt_drag_origin.y()
                reg = self._sculpt_drag_reg
                m = max(1e-6, self._mm_per_px)
                dx_mm = dx * m
                dy_mm = dy * m

                if self._sculpt_drag_kind == "move_pivot":
                    self.sculpt_live_changed.emit({
                        "kind": "pivot_moved",
                        "pivot_x_mm": round(sp.x() * m, 2),
                        "pivot_y_mm": round(sp.y() * m, 2),
                    })
                    event.accept()
                    return

                if self._sculpt_drag_kind == "move_sel" or self._sculpt_drag_kind.startswith("resize_sel_"):
                    x0 = float(reg.get("x0_mm", reg["x0_px"] * m))
                    y0 = float(reg.get("y0_mm", reg["y0_px"] * m))
                    x1 = float(reg.get("x1_mm", reg["x1_px"] * m))
                    y1 = float(reg.get("y1_mm", reg["y1_px"] * m))
                    hk = self._sculpt_drag_kind
                    if hk == "move_sel":
                        nb = [x0 + dx_mm, y0 + dy_mm, x1 + dx_mm, y1 + dy_mm]
                    else:
                        if "w" in hk:
                            x0 = min(x1 - 2.0, x0 + dx_mm)
                        if "e" in hk:
                            x1 = max(x0 + 2.0, x1 + dx_mm)
                        if "n" in hk:
                            y0 = min(y1 - 2.0, y0 + dy_mm)
                        if "s" in hk:
                            y1 = max(y0 + 2.0, y1 + dy_mm)
                        nb = [x0, y0, x1, y1]
                    self._sculpt_custom_box = (nb[0] / m, nb[1] / m, nb[2] / m, nb[3] / m)
                    self.sculpt_live_changed.emit({
                        "kind": "region_drag_live",
                        "is_move": hk == "move_sel",
                        "dx_mm": dx_mm,
                        "dy_mm": dy_mm,
                        "new_rect_mm": nb,
                    })
                    event.accept()
                    return

                # Deform handles -> emit non-compounding delta parameters to MainWindow Sculpt v2 preview!
                span_w_mm = max(20.0, (reg["x1_px"] - reg["x0_px"]) * m * (0.5 if self._sculpt_mirror else 1.0))
                span_h_mm = max(20.0, (reg["y1_px"] - reg["y0_px"]) * m * 0.5)
                payload: dict[str, Any] = {"kind": "handle_deform_live", "handle": self._sculpt_drag_kind}
                if self._sculpt_drag_kind == "deform_move":
                    payload["dx_mm"] = round(dx_mm, 2)
                    payload["dy_mm"] = round(dy_mm, 2)
                elif self._sculpt_drag_kind == "stretch_right":
                    payload["stretch_x_pct"] = round(max(-65.0, min(85.0, (dx_mm / span_w_mm) * 100.0)), 1)
                elif self._sculpt_drag_kind == "stretch_left":
                    payload["stretch_x_pct"] = round(max(-65.0, min(85.0, (-dx_mm / span_w_mm) * 100.0)), 1)
                elif self._sculpt_drag_kind in ("bend_left", "bend_right"):
                    payload["bend_mm"] = round(max(-120.0, min(120.0, -dy_mm)), 1)
                elif self._sculpt_drag_kind in ("scale_top", "scale_bottom"):
                    sgn = -1.0 if self._sculpt_drag_kind == "scale_top" else 1.0
                    payload["stretch_y_pct"] = round(max(-60.0, min(75.0, (sgn * dy_mm / span_h_mm) * 100.0)), 1)
                self.sculpt_live_changed.emit(payload)
                event.accept()
                return

        if self._zoom_box_mode and self._zoom_box_origin is not None:
            self._rubber_band.setGeometry(QRect(self._zoom_box_origin, event.pos()).normalized())
            event.accept()
            return
        if self._drag_guide is not None and self._mm_per_px > 1e-6:
            kind, idx = self._drag_guide
            sp_g = self.mapToScene(event.pos())
            if kind == "v" and 0 <= idx < len(self._guides_v_mm):
                self._guides_v_mm[idx] = round(float(sp_g.x()) * self._mm_per_px, 2)
            elif kind == "h" and 0 <= idx < len(self._guides_h_mm):
                self._guides_h_mm[idx] = round(float(sp_g.y()) * self._mm_per_px, 2)
            self.viewport().update()
            event.accept()
            return
        if self._marquee_active and self._rubber_origin is not None:
            self._rubber_band.setGeometry(QRect(self._rubber_origin, event.pos()).normalized())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag_tab_idx >= 0 and event.button() == Qt.MouseButton.LeftButton:
            self._drag_tab_idx = -1
            self.interactive_tabs_changed.emit(list(self._interactive_tabs_mm))
            self.viewport().update()
            event.accept()
            return
        if getattr(self, "_vec_drag_active", False) and event.button() == Qt.MouseButton.LeftButton:
            mode = getattr(self, "_vec_drag_mode", "move")
            self._vec_drag_active = False
            self.unsetCursor()
            sp = self.mapToScene(event.pos())
            start = self._vec_drag_start_scene
            self._vec_drag_start_scene = None
            self._vec_drag_items = []
            if mode == "marquee":
                self._rubber_band.hide()
                orig_pt = self._rubber_origin
                rect = QRect(orig_pt, event.pos()).normalized() if orig_pt is not None else QRect()
                # Directional Marquee (#13): Left->Right = enclosed only; Right->Left = touching/crossing
                left_to_right = bool(orig_pt is not None and event.pos().x() >= orig_pt.x())
                self._rubber_origin = None
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                if rect.width() < 5 and rect.height() < 5:
                    if not shift and self._selected_path_ids:
                        self._selected_path_ids = []
                        self._selected_idx = -1
                        self.selection_changed.emit(-1)
                        self._rebuild_scene()
                else:
                    sr = self.mapToScene(rect).boundingRect()
                    if not shift:
                        self._selected_path_ids = []
                    last_i = -1
                    for p_idx, pi in enumerate(self._path_items):
                        if p_idx >= len(self._paths):
                            continue
                        br = pi.boundingRect()
                        matched = sr.contains(br) if left_to_right else sr.intersects(br)
                        if matched:
                            pid = self._paths[p_idx].path_id
                            if pid not in self._selected_path_ids:
                                self._selected_path_ids.append(pid)
                            last_i = p_idx
                    self._selected_idx = last_i
                    self.selection_changed.emit(last_i)
                    self._rebuild_scene()
                event.accept()
                return
            if mode == "rotate":
                deg = float(self._vec_drag_angle_deg)
                cx, cy = self._vec_drag_anchor.x(), self._vec_drag_anchor.y()
                if abs(deg) > 0.2:
                    self.paths_rotated.emit(cx, cy, deg)
                else:
                    self._rebuild_scene()
                event.accept()
                return
            if mode.startswith("scale_"):
                sx, sy = self._vec_drag_scale
                ax, ay = self._vec_drag_anchor.x(), self._vec_drag_anchor.y()
                if abs(sx - 1.0) > 0.005 or abs(sy - 1.0) > 0.005:
                    self.paths_scaled.emit(ax, ay, sx, sy)
                else:
                    self._rebuild_scene()
                event.accept()
                return
            if start is not None:
                dx_px = sp.x() - start.x()
                dy_px = sp.y() - start.y()
                if abs(dx_px) > 1.5 or abs(dy_px) > 1.5:
                    m = max(1e-4, float(self._mm_per_px or 1.0))
                    if event.modifiers() & Qt.KeyboardModifier.AltModifier:
                        self.paths_drag_duplicated.emit(dx_px * m, dy_px * m)
                    else:
                        self.paths_drag_moved.emit(dx_px * m, dy_px * m)
            event.accept()
            return
        if self._zoom_box_mode and self._zoom_box_origin is not None:
            r_vp = QRect(self._zoom_box_origin, event.pos()).normalized()
            self._rubber_band.hide()
            self._zoom_box_origin = None
            self.set_zoom_box_mode(False)
            if r_vp.width() > 8 and r_vp.height() > 8:
                r_sc = self.mapToScene(r_vp).boundingRect()
                self.fitInView(r_sc, Qt.AspectRatioMode.KeepAspectRatio)
                self.viewport().update()
            event.accept()
            return
        if self._drag_guide is not None:
            self._drag_guide = None
            self.viewport().update()
            event.accept()
            return
        if self._sculpt_mode and self._sculpt_drag_kind in ("draw_lasso", "draw_brush"):
            dk = self._sculpt_drag_kind
            pts = list(self._sculpt_live_pts)
            self._sculpt_drag_kind = None
            self._sculpt_live_pts = []
            m = max(1e-6, self._mm_per_px)
            pts_mm = [[round(p[0] * m, 3), round(p[1] * m, 3)] for p in pts]
            self.sculpt_live_changed.emit({
                "kind": "draw_complete",
                "tool": "lasso" if dk == "draw_lasso" else "brush",
                "pts_mm": pts_mm,
            })
            self._rebuild_scene()
            event.accept()
            return

        if (
            self._sculpt_mode
            and self._sculpt_drag_kind is not None
            and self._sculpt_drag_kind not in ("custom_box", "pin_box")
        ):
            dk = self._sculpt_drag_kind
            self._sculpt_drag_kind = None
            self._sculpt_drag_origin = None
            self._sculpt_drag_base_paths = None
            self._sculpt_drag_reg = None
            self.sculpt_live_changed.emit({"kind": "handle_drag_finished", "handle": dk})
            self._rebuild_scene()
            event.accept()
            return

        if self._zoom_box_mode and self._zoom_box_origin is not None:
            self._rubber_band.setGeometry(QRect(self._zoom_box_origin, event.pos()).normalized())
            event.accept()
            return
        if self._drag_guide is not None and self._mm_per_px > 1e-6:
            kind, idx = self._drag_guide
            sp_g = self.mapToScene(event.pos())
            if kind == "v" and 0 <= idx < len(self._guides_v_mm):
                self._guides_v_mm[idx] = round(float(sp_g.x()) * self._mm_per_px, 2)
            elif kind == "h" and 0 <= idx < len(self._guides_h_mm):
                self._guides_h_mm[idx] = round(float(sp_g.y()) * self._mm_per_px, 2)
            self.viewport().update()
            event.accept()
            return
        if self._marquee_active and self._rubber_origin is not None:
            rect = QRect(self._rubber_origin, event.pos()).normalized()
            self._rubber_band.hide()
            self._marquee_active = False
            self._rubber_origin = None

            if self._sculpt_mode and self._sculpt_drag_kind in ("custom_box", "pin_box"):
                dk = self._sculpt_drag_kind
                self._sculpt_drag_kind = None
                m = max(1e-6, self._mm_per_px)
                if rect.width() >= 6 and rect.height() >= 6:
                    sr = self.mapToScene(rect).boundingRect()
                    box_mm = [round(sr.left() * m, 3), round(sr.top() * m, 3), round(sr.right() * m, 3), round(sr.bottom() * m, 3)]
                    if dk == "pin_box":
                        self.sculpt_live_changed.emit({"kind": "pin_box_set", "pin_box_mm": box_mm})
                    else:
                        self._sculpt_custom_box = (sr.left(), sr.top(), sr.right(), sr.bottom())
                        self._sculpt_region_preset = "custom"
                        self.sculpt_live_changed.emit({"kind": "custom_box_set", "rect_mm": box_mm})
                self._rebuild_scene()
                event.accept()
                return

            if self._region_mode:
                if rect.width() < 6 and rect.height() < 6:
                    self._region_rect = None
                else:
                    sr = self.mapToScene(rect).boundingRect()
                    self._region_rect = (sr.left(), sr.top(), sr.right(), sr.bottom())
                self.region_selected.emit(self._region_rect)
                self._rebuild_scene()
                event.accept()
                return

            if rect.width() < 4 and rect.height() < 4:
                # Simple click on empty space: clear node selection (or path if no nodes selected)
                if self._selected_nodes:
                    self._selected_nodes.clear()
                    self.node_selection_changed.emit(0)
                    self._rebuild_scene()
                elif self._selected_idx != -1:
                    self._selected_idx = -1
                    self.selection_changed.emit(-1)
                    self._rebuild_scene()
            else:
                scene_poly = self.mapToScene(rect)
                scene_rect = scene_poly.boundingRect()
                shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
                if not shift:
                    self._selected_nodes.clear()
                for key, item in self._anchor_items.items():
                    if scene_rect.contains(item.pos()):
                        self._selected_nodes.add(key)
                self.node_selection_changed.emit(len(self._selected_nodes))
                self._rebuild_scene()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _on_anchor_clicked(self, key: tuple[int, int], shift: bool) -> None:
        if shift:
            if key in self._selected_nodes:
                self._selected_nodes.remove(key)
            else:
                self._selected_nodes.add(key)
        else:
            if key not in self._selected_nodes:
                self._selected_nodes = {key}
        self.node_selection_changed.emit(len(self._selected_nodes))
        for k, item in self._anchor_items.items():
            item.set_selected_style(k in self._selected_nodes)

    def _on_anchor_moved(
        self,
        sp_idx: int,
        anchor_idx: int,
        new_pos: tuple[float, float],
        dx: float,
        dy: float,
    ) -> None:
        if self._suppress_handle_sync or not (0 <= self._selected_idx < len(self._paths)):
            return
        rec = self._paths[self._selected_idx]
        if rec.layer_id in getattr(self, "_locked_layer_ids", set()):
            return
        sps = list(rec.subpaths)
        if not (0 <= sp_idx < len(sps)):
            return

        # Snap primary anchor to metric grid when Snap-to-Grid is enabled
        if self._snap_to_grid:
            snapped = self.snap_point_px(new_pos[0], new_pos[1])
            dx += snapped[0] - new_pos[0]
            dy += snapped[1] - new_pos[1]
            new_pos = snapped

        # Move primary dragged anchor
        sps[sp_idx] = move_subpath_anchor(sps[sp_idx], anchor_idx, new_pos)

        # Also move any other selected anchors by (dx, dy)
        if (sp_idx, anchor_idx) in self._selected_nodes and len(self._selected_nodes) > 1:
            self._suppress_handle_sync = True
            try:
                for other_key in self._selected_nodes:
                    if other_key == (sp_idx, anchor_idx):
                        continue
                    osp_i, oa_i = other_key
                    other_item = self._anchor_items.get(other_key)
                    if other_item is not None and 0 <= osp_i < len(sps):
                        np_pos = (other_item.pos().x() + dx, other_item.pos().y() + dy)
                        other_item.setPos(np_pos[0], np_pos[1])
                        other_item._last_pos = QPointF(np_pos[0], np_pos[1])
                        sps[osp_i] = move_subpath_anchor(sps[osp_i], oa_i, np_pos)
            finally:
                self._suppress_handle_sync = False

        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(sps))
        self._drag_dirty = True
        self._update_selected_path_visuals()

    def _on_handle_moved(
        self,
        sp_idx: int,
        seg_idx: int,
        handle_kind: Literal["ctrl1", "ctrl2"],
        new_pos: tuple[float, float],
    ) -> None:
        if self._suppress_handle_sync or not (0 <= self._selected_idx < len(self._paths)):
            return
        rec = self._paths[self._selected_idx]
        if rec.layer_id in getattr(self, "_locked_layer_ids", set()):
            return
        sps = list(rec.subpaths)
        if not (0 <= sp_idx < len(sps)):
            return
        sps[sp_idx] = move_subpath_handle(sps[sp_idx], seg_idx, handle_kind, new_pos)
        self._paths[self._selected_idx] = rebuild_path_record(rec, tuple(sps))
        self._drag_dirty = True
        self._update_selected_path_visuals()

    def _commit_drag_edit(self) -> None:
        if self._drag_dirty:
            self._drag_dirty = False
            self._rebuild_scene()
            self.paths_committed.emit(list(self._paths))

    def _update_selected_path_visuals(self) -> None:
        if not (0 <= self._selected_idx < len(self._path_items)):
            return
        rec = self._paths[self._selected_idx]
        self._path_items[self._selected_idx].setPath(_record_to_qpath(rec))
        for line_item, sp_idx, seg_idx, kind in self._handle_lines:
            sp = rec.subpaths[sp_idx]
            seg = sp.segments[seg_idx]
            if kind == "ctrl1" and seg.ctrl1 is not None:
                line_item.setLine(seg.start[0], seg.start[1], seg.ctrl1[0], seg.ctrl1[1])
            elif kind == "ctrl2" and seg.ctrl2 is not None:
                line_item.setLine(seg.end[0], seg.end[1], seg.ctrl2[0], seg.ctrl2[1])

    def _rebuild_scene(self) -> None:
        self._scene.clear()
        self._path_items = []
        self._anchor_items = {}
        self._handle_lines = []
        if self._canvas_w <= 0 or self._canvas_h <= 0:
            return

        sheet_col = getattr(self, "_theme_sheet_color", "#f8fafc")
        border_col = getattr(self, "_theme_border_color", "#d97706")
        cut_col = getattr(self, "_theme_cut_color", "#dc2626")
        engrave_col = getattr(self, "_theme_engrave_color", "#0284c7")

        canvas_rect = QRectF(0, 0, self._canvas_w, self._canvas_h)
        paper = QGraphicsRectItem(canvas_rect)
        paper.setBrush(QBrush(QColor(sheet_col)))
        paper.setPen(QPen(QColor(border_col), 1.8))
        self._scene.addItem(paper)

        if (
            self._underlay_path is not None
            and self._underlay_path.exists()
            and self._underlay_opacity > 0.01
        ):
            pix = QPixmap(str(self._underlay_path))
            if not pix.isNull():
                under = self._scene.addPixmap(pix)
                under.setOpacity(self._underlay_opacity)
                if pix.width() > 0 and pix.height() > 0:
                    sb = getattr(self, "_underlay_source_art_box_norm", None)
                    if sb and len(sb) == 4 and self._paths:
                        # Exact affine registration: map source PNG artwork box (sb) onto current fitted vector artwork bbox!
                        xs_a, ys_a = [], []
                        for p_rec in self._paths:
                            for sp_rec in p_rec.subpaths:
                                for seg in sp_rec.segments:
                                    xs_a.append(seg.start[0]); ys_a.append(seg.start[1])
                                    xs_a.append(seg.end[0]); ys_a.append(seg.end[1])
                        if xs_a and ys_a:
                            ax0, ax1 = min(xs_a), max(xs_a)
                            ay0, ay1 = min(ys_a), max(ys_a)
                            sx0, sy0, sx1, sy1 = sb
                            sw_px = max(1e-6, (sx1 - sx0) * float(pix.width()))
                            sh_px = max(1e-6, (sy1 - sy0) * float(pix.height()))
                            sc_x = (max(1e-6, (ax1 - ax0)) / sw_px) * float(getattr(self, "_underlay_align_scale", 1.0))
                            sc_y = (max(1e-6, (ay1 - ay0)) / sh_px) * float(getattr(self, "_underlay_align_scale", 1.0))
                            mp_cur = max(1e-6, float(getattr(self, "_mm_per_px", 1.0)))
                            dx_px = float(getattr(self, "_underlay_align_dx_mm", 0.0)) / mp_cur
                            dy_px = float(getattr(self, "_underlay_align_dy_mm", 0.0)) / mp_cur
                            cx_a = 0.5 * (ax0 + ax1)
                            cy_a = 0.5 * (ay0 + ay1)
                            tx = cx_a - (0.5 * (sx0 + sx1) * float(pix.width())) * sc_x + dx_px
                            ty = cy_a - (0.5 * (sy0 + sy1) * float(pix.height())) * sc_y + dy_px
                            under.setPos(tx, ty)
                            under.setTransform(under.transform().scale(sc_x, sc_y))
                        else:
                            sx = self._canvas_w / float(pix.width())
                            sy = self._canvas_h / float(pix.height())
                            under.setTransform(under.transform().scale(sx, sy))
                    else:
                        sx = self._canvas_w / float(pix.width())
                        sy = self._canvas_h / float(pix.height())
                        under.setTransform(under.transform().scale(sx, sy))

        wire_pen = QPen(QColor("#0284c7"), 1.2)
        wire_pen.setCosmetic(True)
        sel_pen = QPen(QColor("#f59e0b"), 2.2)
        sel_pen.setCosmetic(True)

        if self._workspace_mode in ("original", "overlay") and self._reference_paths:
            ref_pen = QPen(QColor(0, 150, 255, 160), 1.2)
            ref_pen.setCosmetic(True)
            ref_brush = (
                QBrush(QColor(0, 150, 255, 70))
                if self._workspace_mode == "overlay"
                else QBrush(Qt.GlobalColor.black)
            )
            for rec in self._reference_paths:
                qp = _record_to_qpath(rec)
                r_item = QGraphicsPathItem(qp)
                if self._wireframe or self._workspace_mode == "overlay":
                    r_item.setBrush(
                        QBrush(Qt.BrushStyle.NoBrush) if self._wireframe else ref_brush
                    )
                    r_item.setPen(ref_pen)
                else:
                    r_item.setBrush(ref_brush)
                    r_item.setPen(QPen(Qt.PenStyle.NoPen))
                r_item.setZValue(2)
                self._scene.addItem(r_item)

        if self._workspace_mode == "original":
            self._scene.setSceneRect(
                canvas_rect.united(self._scene.itemsBoundingRect()).adjusted(-20, -20, 20, 20)
            )
            return

        for idx, rec in enumerate(self._paths):
            if rec.layer_id in getattr(self, "_hidden_layer_ids", set()):
                continue
            if self._visible_layers is not None and rec.layer_id not in self._visible_layers:
                continue
            qpath = _record_to_qpath(rec)
            item = _EditablePathItem(idx, qpath, self)
            is_sel = self._edit_mode and idx == self._selected_idx
            has_stroke = rec.stroke and rec.stroke != "none"
            has_fill = rec.fill and rec.fill != "none"
            if has_stroke:
                stroke_color = QColor(rec.stroke)
            elif "engrav" in rec.layer_id.lower():
                stroke_color = QColor(engrave_col)
            elif "cut" in rec.layer_id.lower():
                stroke_color = QColor(cut_col)
            else:
                stroke_color = wire_pen.color()

            if self._wireframe:
                item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
                item.setPen(sel_pen if is_sel else QPen(stroke_color, 1.2))
            else:
                is_cut_layer = ("cut" in rec.layer_id.lower()) and ("engrav" not in rec.layer_id.lower())
                fill_op = float(getattr(self, "_cut_fill_opacity", 1.0)) if is_cut_layer else 1.0
                if has_fill:
                    fc = QColor(rec.fill)
                    if fill_op < 0.99:
                        fc.setAlpha(int(round(255 * fill_op)))
                    item.setBrush(QBrush(fc) if fill_op > 0.01 else QBrush(Qt.BrushStyle.NoBrush))
                elif not has_stroke:
                    fc = QColor("#1e293b")
                    if fill_op < 0.99:
                        fc.setAlpha(int(round(255 * fill_op)))
                    item.setBrush(QBrush(fc) if fill_op > 0.01 else QBrush(Qt.BrushStyle.NoBrush))
                else:
                    item.setBrush(QBrush(Qt.BrushStyle.NoBrush))

                if is_sel:
                    item.setPen(sel_pen)
                elif is_cut_layer and fill_op < 0.99:
                    outline_pen = QPen(QColor("#00e5ff"), 1.8)
                    outline_pen.setCosmetic(True)
                    item.setPen(outline_pen)
                elif has_stroke:
                    item.setPen(QPen(stroke_color, 1.2))
                elif "cut" in rec.layer_id.lower():
                    item.setPen(QPen(QColor("#dc2626"), 1.2))
                elif "engrav" in rec.layer_id.lower():
                    item.setPen(QPen(QColor("#0284c7"), 1.0))
                else:
                    item.setPen(QPen(Qt.PenStyle.NoPen))
            if self._edit_mode:
                item.setCursor(Qt.CursorShape.PointingHandCursor)
            self._scene.addItem(item)
            self._path_items.append(item)

        # Draw crisp amber dashed selection bounding box + 8 blue resize handles + green rotation handle!
        self._sel_box_item = None
        self._sel_handle_items = {}
        self._sel_handle_centers = {}
        self._sel_bbox_scene = QRectF()
        if not self._edit_mode and not self._sculpt_mode and getattr(self, "_selected_path_ids", None):
            sel_set = set(self._selected_path_ids)
            sel_rect = QRectF()
            for idx_s, pi in enumerate(self._path_items):
                if idx_s < len(self._paths) and self._paths[idx_s].path_id in sel_set:
                    sel_rect = sel_rect.united(pi.boundingRect())
            if not sel_rect.isEmpty():
                self._sel_bbox_scene = QRectF(sel_rect)
                box_pen = QPen(QColor("#f59e0b"), 1.6, Qt.PenStyle.DashLine)
                box_pen.setCosmetic(True)
                self._sel_box_item = self._scene.addRect(
                    sel_rect.adjusted(-2.0, -2.0, 2.0, 2.0),
                    box_pen,
                    QBrush(QColor(245, 158, 11, 14)),
                )
                self._sel_box_item.setZValue(50)

                zoom = max(0.08, float(self.transform().m11()))
                hs = 5.5 / zoom
                rot_off = 22.0 / zoom
                l, t, r, b = sel_rect.left(), sel_rect.top(), sel_rect.right(), sel_rect.bottom()
                cx, cy = sel_rect.center().x(), sel_rect.center().y()
                pts_h = {
                    "nw": QPointF(l, t), "n": QPointF(cx, t), "ne": QPointF(r, t),
                    "e":  QPointF(r, cy), "se": QPointF(r, b), "s": QPointF(cx, b),
                    "sw": QPointF(l, b), "w": QPointF(l, cy),
                }
                h_pen = QPen(QColor("#ffffff"), 1.3)
                h_pen.setCosmetic(True)
                h_brush = QBrush(QColor("#0284c7"))
                for hk, hp in pts_h.items():
                    hi = self._scene.addRect(QRectF(hp.x() - hs, hp.y() - hs, hs * 2, hs * 2), h_pen, h_brush)
                    hi.setZValue(55)
                    self._sel_handle_items[hk] = hi
                    self._sel_handle_centers[hk] = hp
                # Green rotation stem + circle handle above top-center
                rp = QPointF(cx, t - rot_off)
                stem_pen = QPen(QColor("#10b981"), 1.5)
                stem_pen.setCosmetic(True)
                stem = self._scene.addLine(cx, t, rp.x(), rp.y(), stem_pen)
                stem.setZValue(54)
                self._sel_handle_items["rot_stem"] = stem
                rot_i = self._scene.addEllipse(QRectF(rp.x() - hs, rp.y() - hs, hs * 2, hs * 2), h_pen, QBrush(QColor("#10b981")))
                rot_i.setZValue(56)
                self._sel_handle_items["rot"] = rot_i
                self._sel_handle_centers["rot"] = rp

        if self._edit_mode and 0 <= self._selected_idx < len(self._paths):
            self._spawn_node_handles(self._paths[self._selected_idx])

        self._brush_cursor_item = None
        self._brush_mirror_item = None
        if self._sculpt_mode and self._paths:
            self._spawn_sculpt_overlay()

        if self._show_highlights and self._highlighted_subpaths:
            hl_pen = QPen(QColor("#00c853"), 1.8)
            hl_pen.setCosmetic(True)
            for p_idx, sp_idx in self._highlighted_subpaths:
                if 0 <= p_idx < len(self._paths):
                    rec = self._paths[p_idx]
                    if 0 <= sp_idx < len(rec.subpaths):
                        sp = rec.subpaths[sp_idx]
                        if not sp.segments:
                            continue
                        qp = QPainterPath()
                        qp.moveTo(sp.segments[0].start[0], sp.segments[0].start[1])
                        for seg in sp.segments:
                            if seg.kind == "line":
                                qp.lineTo(seg.end[0], seg.end[1])
                            elif seg.kind == "quad" and seg.ctrl1 is not None:
                                qp.quadTo(seg.ctrl1[0], seg.ctrl1[1], seg.end[0], seg.end[1])
                            elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                                qp.cubicTo(
                                    seg.ctrl1[0], seg.ctrl1[1],
                                    seg.ctrl2[0], seg.ctrl2[1],
                                    seg.end[0], seg.end[1],
                                )
                        if sp.closed_explicitly:
                            qp.closeSubpath()
                        hl_item = QGraphicsPathItem(qp)
                        hl_item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
                        hl_item.setPen(hl_pen)
                        hl_item.setZValue(12)
                        self._scene.addItem(hl_item)

        if self._cam_tabs_px:
            tab_pen = QPen(QColor("#b45309"), 1.6)
            tab_pen.setCosmetic(True)
            tab_brush = QBrush(QColor(245, 158, 11, 195))
            for tx, ty, tw in self._cam_tabs_px:
                r_px = max(3.5, tw * 0.5)
                tab_item = QGraphicsEllipseItem(tx - r_px, ty - r_px, r_px * 2.0, r_px * 2.0)
                tab_item.setPen(tab_pen)
                tab_item.setBrush(tab_brush)
                tab_item.setToolTip("Hold-Down Tab (Perimeter Retention)")
                tab_item.setZValue(25)
                self._scene.addItem(tab_item)

        if self._pin_pos is not None:
            px, py = self._pin_pos
            pin_pen = QPen(QColor("#ff2d55"), 1.6)
            pin_pen.setCosmetic(True)
            l1 = QGraphicsLineItem(-10, 0, 10, 0)
            l2 = QGraphicsLineItem(0, -10, 0, 10)
            for ln in (l1, l2):
                ln.setPos(px, py)
                ln.setPen(pin_pen)
                ln.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
                ln.setZValue(30)
                self._scene.addItem(ln)

        if self._region_rect is not None:
            rx0, ry0, rx1, ry1 = self._region_rect
            reg_pen = QPen(QColor("#e040fb"), 2.2, Qt.PenStyle.DashLine)
            reg_pen.setCosmetic(True)
            reg_item = QGraphicsRectItem(QRectF(rx0, ry0, rx1 - rx0, ry1 - ry0))
            reg_item.setPen(reg_pen)
            reg_item.setBrush(QBrush(QColor(224, 64, 251, 28)))
            reg_item.setZValue(25)
            self._scene.addItem(reg_item)

        if getattr(self, "_candidate_preview_sp", None) is not None:
            cand_sp = self._candidate_preview_sp
            if cand_sp.segments:
                cand_qp = QPainterPath()
                cand_qp.moveTo(cand_sp.segments[0].start[0], cand_sp.segments[0].start[1])
                for seg in cand_sp.segments:
                    if seg.kind == "line":
                        cand_qp.lineTo(seg.end[0], seg.end[1])
                    elif seg.kind == "quad" and seg.ctrl1 is not None:
                        cand_qp.quadTo(seg.ctrl1[0], seg.ctrl1[1], seg.end[0], seg.end[1])
                    elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                        cand_qp.cubicTo(
                            seg.ctrl1[0], seg.ctrl1[1],
                            seg.ctrl2[0], seg.ctrl2[1],
                            seg.end[0], seg.end[1],
                        )
                if cand_sp.closed_explicitly:
                    cand_qp.closeSubpath()
                cand_pen = QPen(QColor("#06b6d4"), 2.2, Qt.PenStyle.DashLine)
                cand_pen.setCosmetic(True)
                cand_item = QGraphicsPathItem(cand_qp)
                cand_item.setBrush(QBrush(QColor(6, 182, 212, 35)))
                cand_item.setPen(cand_pen)
                cand_item.setZValue(22)
                self._scene.addItem(cand_item)

        self._scene.setSceneRect(
            canvas_rect.united(self._scene.itemsBoundingRect()).adjusted(-20, -20, 20, 20)
        )

    def _spawn_node_handles(self, rec: PathRecord) -> None:
        self._suppress_handle_sync = True
        handle_line_pen = QPen(QColor("#00aaff"), 1.0, Qt.PenStyle.DashLine)
        handle_line_pen.setCosmetic(True)

        try:
            sp_idx = self._selected_sp_idx
            if not (0 <= sp_idx < len(rec.subpaths)):
                return
            sp = rec.subpaths[sp_idx]
            if not sp.segments:
                return
            is_closed = sp.closure in ("explicit_closed", "coincident_closed")

            for seg_idx, seg in enumerate(sp.segments):
                if seg.kind in ("quad", "cubic") and seg.ctrl1 is not None:
                    line = QGraphicsLineItem(
                        seg.start[0], seg.start[1], seg.ctrl1[0], seg.ctrl1[1]
                    )
                    line.setPen(handle_line_pen)
                    line.setZValue(10)
                    self._scene.addItem(line)
                    self._handle_lines.append((line, sp_idx, seg_idx, "ctrl1"))
                    self._scene.addItem(
                        _ControlHandleItem(sp_idx, seg_idx, "ctrl1", seg.ctrl1, self)
                    )
                if seg.kind == "cubic" and seg.ctrl2 is not None:
                    line = QGraphicsLineItem(
                        seg.end[0], seg.end[1], seg.ctrl2[0], seg.ctrl2[1]
                    )
                    line.setPen(handle_line_pen)
                    line.setZValue(10)
                    self._scene.addItem(line)
                    self._handle_lines.append((line, sp_idx, seg_idx, "ctrl2"))
                    self._scene.addItem(
                        _ControlHandleItem(sp_idx, seg_idx, "ctrl2", seg.ctrl2, self)
                    )

            key0 = (sp_idx, 0)
            a0 = _AnchorNodeItem(
                sp_idx, 0, sp.segments[0].start, key0 in self._selected_nodes, self
            )
            self._scene.addItem(a0)
            self._anchor_items[key0] = a0

            last_idx = len(sp.segments)
            for a_idx in range(1, last_idx + 1):
                if is_closed and a_idx == last_idx:
                    continue
                pt = sp.segments[a_idx - 1].end
                key = (sp_idx, a_idx)
                item = _AnchorNodeItem(
                    sp_idx, a_idx, pt, key in self._selected_nodes, self
                )
                self._scene.addItem(item)
                self._anchor_items[key] = item
        finally:
            self._suppress_handle_sync = False

    def _spawn_sculpt_overlay(self) -> None:
        """Render full Sculpt v2 pre-deformation visuals: protected zones, influence falloff,
        highlighted affected curves, fixed anchors, movable/resizable selection outline, pivot & handles.
        """
        m = max(1e-6, self._mm_per_px)
        info = self._sculpt_overlay_info
        reg = compute_cross_sculpt_region(
            self._paths,
            m,
            self._sculpt_region_preset,
            self._sculpt_custom_box,
        )

        if info and isinstance(info, dict) and info.get("selection_box_mm"):
            sb = info["selection_box_mm"]
            rx0, ry0, rx1, ry1 = sb[0] / m, sb[1] / m, sb[2] / m, sb[3] / m
            cx = float(info.get("mirror_axis_x_mm", reg["cx_mm"])) / m
            mirror_on = bool(info.get("mirror_enabled", self._sculpt_mirror))
        else:
            rx0, ry0, rx1, ry1 = reg["x0_px"], reg["y0_px"], reg["x1_px"], reg["y1_px"]
            cx = reg["cx_px"]
            mirror_on = self._sculpt_mirror

        rw = rx1 - rx0
        rh = ry1 - ry0
        rmid_x = (rx0 + rx1) * 0.5
        rmid_y = (ry0 + ry1) * 0.5

        # 1. Protected / Pinned Areas (Central Shaft & Jesus + User Pinned Boxes)
        if info and info.get("protected_boxes_mm"):
            prot_pen = QPen(QColor("#e11d48"), 1.5, Qt.PenStyle.DashLine)
            prot_pen.setCosmetic(True)
            prot_brush = QBrush(QColor(225, 29, 72, 24))
            for pb in info["protected_boxes_mm"]:
                if len(pb) >= 4:
                    pr = QGraphicsRectItem(QRectF(pb[0] / m, pb[1] / m, max(1.0, (pb[2] - pb[0]) / m), max(1.0, (pb[3] - pb[1]) / m)))
                    pr.setPen(prot_pen)
                    pr.setBrush(prot_brush)
                    pr.setZValue(29)
                    pr.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                    self._scene.addItem(pr)

        # 2. Symmetry Centerline & Mirrored Region Preview
        if mirror_on:
            sym_pen = QPen(QColor("#8b5cf6"), 1.6, Qt.PenStyle.DashDotLine)
            sym_pen.setCosmetic(True)
            sym_line = QGraphicsLineItem(cx, reg["art_y0_px"] - 18.0, cx, reg["art_y1_px"] + 18.0)
            sym_line.setPen(sym_pen)
            sym_line.setZValue(30)
            self._scene.addItem(sym_line)

            if info and info.get("mirrored_box_mm"):
                mb = info["mirrored_box_mm"]
                ghost_pen = QPen(QColor(139, 92, 246, 175), 1.5, Qt.PenStyle.DotLine)
                ghost_pen.setCosmetic(True)
                ghost_rect = QGraphicsRectItem(QRectF(mb[0] / m, mb[1] / m, max(2.0, (mb[2] - mb[0]) / m), max(2.0, (mb[3] - mb[1]) / m)))
                ghost_rect.setPen(ghost_pen)
                ghost_rect.setBrush(QBrush(QColor(139, 92, 246, 16)))
                ghost_rect.setZValue(30)
                ghost_rect.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                self._scene.addItem(ghost_rect)

        # 3. Translucent Influence Falloff Envelope
        if info and info.get("influence_box_mm") and float(info.get("falloff_mm", 0.0)) > 0.2 and (rw > 1.0 or rh > 1.0):
            ib = info["influence_box_mm"]
            inf_pen = QPen(QColor("#0ea5e9"), 1.3, Qt.PenStyle.DotLine)
            inf_pen.setCosmetic(True)
            inf_rect = QGraphicsRectItem(QRectF(ib[0] / m, ib[1] / m, max(2.0, (ib[2] - ib[0]) / m), max(2.0, (ib[3] - ib[1]) / m)))
            inf_rect.setPen(inf_pen)
            inf_rect.setBrush(QBrush(QColor(14, 165, 233, 18)))
            inf_rect.setZValue(30)
            inf_rect.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._scene.addItem(inf_rect)

        # 4. Highlighted Affected Contours / Curve Segments (vivid amber)
        if info and info.get("affected_contours"):
            aff_pen = QPen(QColor("#f59e0b"), 2.5)
            aff_pen.setCosmetic(True)
            path_by_id = {p.path_id: p for p in self._paths}
            seg_t = (info.get("spec") or {}).get("segment_target") or {}
            seg_pid = str(seg_t.get("path_id", ""))
            seg_sp = int(seg_t.get("subpath_index", -1)) if seg_t.get("subpath_index") is not None else -1
            seg_idx_set = set(int(i) for i in (seg_t.get("seg_indices") or []))

            for ac in info["affected_contours"]:
                rec = path_by_id.get(ac.get("path_id"))
                sp_idx = int(ac.get("subpath_index", 0))
                if not rec or not (0 <= sp_idx < len(rec.subpaths)):
                    continue
                sp = rec.subpaths[sp_idx]
                qp = QPainterPath()
                started = False
                for s_i, seg in enumerate(sp.segments):
                    if info.get("tool") == "boundary_segment" and rec.path_id == seg_pid and sp_idx == seg_sp:
                        if s_i not in seg_idx_set:
                            started = False
                            continue
                    elif (rw > 1.0 or rh > 1.0) and sp_idx == 0 and len(rec.subpaths) > 1 and info.get("tool") != "contour":
                        f_px = float(info.get("falloff_mm", 18.0)) / m
                        mx = (seg.start[0] + seg.end[0]) * 0.5
                        my = (seg.start[1] + seg.end[1]) * 0.5
                        if not ((rx0 - f_px) <= mx <= (rx1 + f_px) and (ry0 - f_px) <= my <= (ry1 + f_px)):
                            started = False
                            continue
                    if not started:
                        qp.moveTo(seg.start[0], seg.start[1])
                        started = True
                    if seg.kind == "line":
                        qp.lineTo(seg.end[0], seg.end[1])
                    elif seg.kind == "quad" and seg.ctrl1 is not None:
                        qp.quadTo(seg.ctrl1[0], seg.ctrl1[1], seg.end[0], seg.end[1])
                    elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                        qp.cubicTo(seg.ctrl1[0], seg.ctrl1[1], seg.ctrl2[0], seg.ctrl2[1], seg.end[0], seg.end[1])
                aff_item = QGraphicsPathItem(qp)
                aff_item.setBrush(QBrush(Qt.BrushStyle.NoBrush))
                aff_item.setPen(aff_pen)
                aff_item.setZValue(31)
                aff_item.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                self._scene.addItem(aff_item)

        # 5. Fixed Boundary Transition Points
        if info and info.get("fixed_boundary_pts_mm"):
            fb_pen = QPen(QColor("#ffffff"), 1.2)
            fb_pen.setCosmetic(True)
            fb_brush = QBrush(QColor("#e11d48"))
            for fp in info["fixed_boundary_pts_mm"][:24]:
                dot = QGraphicsEllipseItem(-4.0, -4.0, 8.0, 8.0)
                dot.setPos(fp[0] / m, fp[1] / m)
                dot.setPen(fb_pen)
                dot.setBrush(fb_brush)
                dot.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
                dot.setZValue(33)
                dot.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
                self._scene.addItem(dot)

        # 6. Selection Outline (Lasso Polygon or Rectangle) + Region Resize & Deform Handles
        if rw > 1.0 or rh > 1.0:
            cage_pen = QPen(QColor("#2563eb"), 2.0, Qt.PenStyle.DashLine)
            cage_pen.setCosmetic(True)
            if info and info.get("tool") == "lasso" and len(info.get("selection_outline_mm") or []) >= 3:
                poly_qp = QPainterPath()
                pts_o = info["selection_outline_mm"]
                poly_qp.moveTo(pts_o[0][0] / m, pts_o[0][1] / m)
                for p_o in pts_o[1:]:
                    poly_qp.lineTo(p_o[0] / m, p_o[1] / m)
                poly_qp.closeSubpath()
                cage_item = QGraphicsPathItem(poly_qp)
                cage_item.setPen(cage_pen)
                cage_item.setBrush(QBrush(QColor(37, 99, 235, 22)))
                cage_item.setZValue(32)
                self._scene.addItem(cage_item)
            else:
                cage_rect = QGraphicsRectItem(QRectF(rx0, ry0, max(2.0, rw), max(2.0, rh)))
                cage_rect.setPen(cage_pen)
                cage_rect.setBrush(QBrush(QColor(37, 99, 235, 18)))
                cage_rect.setZValue(32)
                self._scene.addItem(cage_rect)

            handles = [
                ("resize_sel_nw", (rx0, ry0), "#0284c7", "⤡ Resize Selection Region (NW)", Qt.CursorShape.SizeFDiagCursor),
                ("resize_sel_ne", (rx1, ry0), "#0284c7", "⤢ Resize Selection Region (NE)", Qt.CursorShape.SizeBDiagCursor),
                ("resize_sel_sw", (rx0, ry1), "#0284c7", "⤢ Resize Selection Region (SW)", Qt.CursorShape.SizeBDiagCursor),
                ("resize_sel_se", (rx1, ry1), "#0284c7", "⤡ Resize Selection Region (SE)", Qt.CursorShape.SizeFDiagCursor),
                ("move_sel", (rx0 + max(8.0, rw * 0.18), ry1), "#6366f1", "✥ Move Selection Region Independently", Qt.CursorShape.SizeAllCursor),
                ("deform_move", (rmid_x, rmid_y), "#059669", "✥ Move Selected Geometry (ΔX, ΔY mm)", Qt.CursorShape.OpenHandCursor),
                ("stretch_left", (rx0, rmid_y), "#2563eb", "↔ Stretch / Squeeze Horizontally", Qt.CursorShape.SizeHorCursor),
                ("stretch_right", (rx1, rmid_y), "#2563eb", "↔ Stretch / Squeeze Horizontally", Qt.CursorShape.SizeHorCursor),
                ("bend_left", (rmid_x, ry0), "#d97706", "⌒ Bend Selected Curve Up / Down (mm)", Qt.CursorShape.SizeVerCursor),
                ("scale_bottom", (rmid_x, ry1), "#0d9488", "↕ Stretch / Scale Vertically", Qt.CursorShape.SizeVerCursor),
            ]
            if info and info.get("pivot_mm") and len(info["pivot_mm"]) == 2:
                pvx, pvy = info["pivot_mm"][0] / m, info["pivot_mm"][1] / m
                handles.append(("move_pivot", (pvx, pvy), "#ca8a04", "⊕ Movable Rotation & Resize Pivot", Qt.CursorShape.CrossCursor))

            for h_kind, h_pos, h_col, h_tip, h_cur in handles:
                self._scene.addItem(_SculptHandleItem(h_kind, h_pos, h_col, h_tip, h_cur))

        # Pending Point A marker for Boundary Segment 2-click selection
        if self._sculpt_seg_pt_a_mm is not None:
            pa_item = QGraphicsEllipseItem(-6.0, -6.0, 12.0, 12.0)
            pa_item.setPos(self._sculpt_seg_pt_a_mm[0] / m, self._sculpt_seg_pt_a_mm[1] / m)
            pa_item.setBrush(QBrush(QColor("#10b981")))
            pa_item.setPen(QPen(QColor("#ffffff"), 2.0))
            pa_item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
            pa_item.setZValue(36)
            self._scene.addItem(pa_item)

        # Live Lasso / Brush stroke preview while dragging
        if len(self._sculpt_live_pts) >= 2:
            live_qp = QPainterPath()
            live_qp.moveTo(self._sculpt_live_pts[0][0], self._sculpt_live_pts[0][1])
            for lp in self._sculpt_live_pts[1:]:
                live_qp.lineTo(lp[0], lp[1])
            is_br = self._sculpt_drag_kind == "draw_brush"
            l_pen = QPen(
                QColor(14, 165, 233, 95) if is_br else QColor("#2563eb"),
                max(6.0, (self._sculpt_brush_radius_mm * 2.0) / m) if is_br else 2.0,
                Qt.PenStyle.SolidLine if is_br else Qt.PenStyle.DashLine,
            )
            if not is_br:
                l_pen.setCosmetic(True)
            l_item = QGraphicsPathItem(live_qp)
            l_item.setPen(l_pen)
            l_item.setZValue(37)
            self._scene.addItem(l_item)

        # Brush cursor ring when Brush tool is active
        if self._sculpt_tool == "brush":
            r_px = max(4.0, self._sculpt_brush_radius_mm / m)
            b_pen = QPen(QColor(14, 165, 233, 185), 1.5, Qt.PenStyle.DashLine)
            b_pen.setCosmetic(True)
            b_ring = QGraphicsEllipseItem(-r_px, -r_px, r_px * 2.0, r_px * 2.0)
            b_ring.setPen(b_pen)
            b_ring.setBrush(QBrush(QColor(14, 165, 233, 16)))
            b_ring.setPos(cx, rmid_y)
            b_ring.setZValue(30)
            b_ring.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
            self._scene.addItem(b_ring)
            self._brush_cursor_item = b_ring
