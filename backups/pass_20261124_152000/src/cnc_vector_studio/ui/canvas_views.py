"""Zoomable/pannable QGraphicsView canvases with multi-node selection & shape fitting."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter, QPainterPath, QPen, QPixmap, QWheelEvent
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
            if seg.kind == "line":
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

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.15 if delta > 0 else 1.0 / 1.15
        self.scale(factor, factor)

    def zoom_in(self) -> None:
        self.scale(1.25, 1.25)

    def zoom_out(self) -> None:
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

    def set_image_file(self, path: Path | None) -> None:
        self._scene.clear()
        self._pixmap_item = None
        if path is None or not path.exists():
            return
        pix = QPixmap(str(path))
        if pix.isNull():
            return
        rect = QRectF(0, 0, pix.width(), pix.height())
        bg = QGraphicsRectItem(rect)
        bg.setBrush(QBrush(Qt.GlobalColor.white))
        bg.setPen(QPen(QColor("#888888"), 1))
        self._scene.addItem(bg)

        self._pixmap_item = self._scene.addPixmap(pix)
        self._scene.setSceneRect(rect.adjusted(-20, -20, 20, 20))
        self.fit_content()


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


class VectorPreviewView(_ZoomPanGraphicsView):
    """Renders parsed PathRecords with Fill/Wireframe, multi-node selection, and shape fitting."""

    selection_changed = Signal(int)
    node_selection_changed = Signal(int)
    pin_placed = Signal(float, float)
    region_selected = Signal(object)
    paths_committed = Signal(list)

    def __init__(self) -> None:
        super().__init__()
        self._paths: list[PathRecord] = []
        self._reference_paths: list[PathRecord] = []
        self._workspace_mode: Literal["perfected", "original", "overlay"] = "perfected"
        self._canvas_w: int = 0
        self._canvas_h: int = 0
        self._wireframe: bool = False
        self._edit_mode: bool = False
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
        self._underlay_path: Path | None = None
        self._underlay_opacity: float = 0.0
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

    def set_underlay(self, path: Path | None, opacity: float) -> None:
        self._underlay_path = path
        self._underlay_opacity = max(0.0, min(1.0, opacity))
        self._rebuild_scene()

    def set_edit_mode(self, enabled: bool) -> None:
        self._edit_mode = enabled
        if enabled:
            self.setDragMode(QGraphicsView.DragMode.NoDrag)
        else:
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

    def clear_vector(self) -> None:
        self._paths = []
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
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._marquee_active and self._rubber_origin is not None:
            self._rubber_band.setGeometry(QRect(self._rubber_origin, event.pos()).normalized())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._marquee_active and self._rubber_origin is not None:
            rect = QRect(self._rubber_origin, event.pos()).normalized()
            self._rubber_band.hide()
            self._marquee_active = False
            self._rubber_origin = None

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
        sps = list(rec.subpaths)
        if not (0 <= sp_idx < len(sps)):
            return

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
                if has_fill:
                    item.setBrush(QBrush(QColor(rec.fill)))
                elif not has_stroke:
                    item.setBrush(QBrush(QColor("#1e293b")))
                else:
                    item.setBrush(QBrush(Qt.BrushStyle.NoBrush))

                if is_sel:
                    item.setPen(sel_pen)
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

        if self._edit_mode and 0 <= self._selected_idx < len(self._paths):
            self._spawn_node_handles(self._paths[self._selected_idx])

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
