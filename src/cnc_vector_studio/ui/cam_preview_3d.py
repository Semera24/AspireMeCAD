"""Lightweight VCarve/Carbide-style 3D CAM Preview with real Z-depth extrusion and wood/infill color studio.

Engineered specifically for Apple Silicon Macs (8 GB RAM):
- Zero heavy 3D libraries (uses NumPy + OpenCV C++ SIMD + PySide6 QPainter).
- Sleeps completely (0% CPU / 0 MB cache) when user is in 2D vector mode.
- Renders true physical Z thickness (e.g. 25.0 mm / 2.5 cm board walls, interior cutout shafts,
  3.5 mm hold-down tabs, and V-bevel or flat-pocket engraving depth) via monotone Z-stack projection.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PySide6.QtCore import QEvent, QMarginsF, QPoint, QPointF, QRectF, QSizeF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QNativeGestureEvent,
    QPageLayout,
    QPageSize,
    QPainter,
    QPainterPath,
    QPdfWriter,
    QPen,
    QPixmap,
    QPolygonF,
    QWheelEvent,
)
from PySide6.QtWidgets import QColorDialog, QFileDialog, QWidget

from cnc_vector_studio.cam.toolpath import CAMJob, _subpath_to_polygon_points
from cnc_vector_studio.domain.models import VectorDocument
from cnc_vector_studio.geometry.path_edit import subpath_signed_area


@dataclass(frozen=True)
class WoodPreset:
    preset_id: str
    name: str
    base_rgb: tuple[int, int, int]
    grain_dark_rgb: tuple[int, int, int]
    side_wall_rgb: tuple[int, int, int]
    carved_floor_rgb: tuple[int, int, int]
    grain_strength: float = 0.16


WOOD_PRESETS: list[WoodPreset] = [
    WoodPreset(
        preset_id="wanza",
        name="Ethiopian Wanza (Golden Hardwood)",
        base_rgb=(194, 136, 78),
        grain_dark_rgb=(142, 89, 42),
        side_wall_rgb=(150, 98, 49),
        carved_floor_rgb=(162, 108, 56),
        grain_strength=0.20,
    ),
    WoodPreset(
        preset_id="white_oak",
        name="Solid White Oak",
        base_rgb=(210, 174, 126),
        grain_dark_rgb=(166, 130, 84),
        side_wall_rgb=(172, 136, 90),
        carved_floor_rgb=(184, 148, 100),
        grain_strength=0.18,
    ),
    WoodPreset(
        preset_id="walnut",
        name="Dark American Walnut",
        base_rgb=(104, 70, 49),
        grain_dark_rgb=(64, 40, 26),
        side_wall_rgb=(78, 50, 34),
        carved_floor_rgb=(86, 56, 38),
        grain_strength=0.20,
    ),
    WoodPreset(
        preset_id="mahogany",
        name="African Mahogany",
        base_rgb=(156, 74, 52),
        grain_dark_rgb=(108, 44, 30),
        side_wall_rgb=(122, 54, 38),
        carved_floor_rgb=(134, 60, 42),
        grain_strength=0.17,
    ),
    WoodPreset(
        preset_id="maple_pine",
        name="Light Maple / Pine",
        base_rgb=(236, 212, 172),
        grain_dark_rgb=(204, 174, 126),
        side_wall_rgb=(206, 178, 134),
        carved_floor_rgb=(216, 188, 144),
        grain_strength=0.14,
    ),
    WoodPreset(
        preset_id="ebony",
        name="Ebony / Black Stained Wood",
        base_rgb=(54, 50, 48),
        grain_dark_rgb=(30, 28, 27),
        side_wall_rgb=(40, 37, 35),
        carved_floor_rgb=(46, 42, 40),
        grain_strength=0.14,
    ),
    WoodPreset(
        preset_id="white_mdf",
        name="Painted White Board",
        base_rgb=(242, 244, 247),
        grain_dark_rgb=(228, 232, 238),
        side_wall_rgb=(198, 178, 146),  # raw wood/MDF core visible inside cuts!
        carved_floor_rgb=(206, 184, 150),
        grain_strength=0.03,
    ),
]


ENGRAVE_FILL_PRESETS: list[tuple[str, str, tuple[int, int, int] | None]] = [
    ("natural", "Natural Carved Wood (No Paint)", None),
    ("gold", "24K Gold / Brass Inlay", (218, 172, 52)),
    ("black", "Deep Black Paint / Epoxy", (28, 32, 38)),
    ("royal_blue", "Ethiopian Royal Blue", (24, 98, 198)),
    ("ivory", "Ivory / White Infill", (245, 242, 232)),
    ("crimson", "Crimson Red Infill", (182, 36, 42)),
    ("emerald", "Emerald Green Infill", (22, 132, 84)),
]


@dataclass(frozen=True)
class FinishPreset:
    finish_id: str
    name: str
    tone_rgb_mul: tuple[float, float, float]
    grain_contrast_mul: float
    spec_strength: float
    shininess: float
    coat_sheen_strength: float
    fiber_shimmer: float


FINISH_PRESETS: list[FinishPreset] = [
    FinishPreset(
        finish_id="raw",
        name="Raw Sanded (Unfinished)",
        tone_rgb_mul=(1.06, 1.05, 1.04),
        grain_contrast_mul=0.82,
        spec_strength=0.0,
        shininess=2.0,
        coat_sheen_strength=0.0,
        fiber_shimmer=0.01,
    ),
    FinishPreset(
        finish_id="oil_wax",
        name="Natural Oil / Beeswax Rub",
        tone_rgb_mul=(0.93, 0.86, 0.77),
        grain_contrast_mul=1.42,
        spec_strength=24.0,
        shininess=10.0,
        coat_sheen_strength=14.0,
        fiber_shimmer=0.07,
    ),
    FinishPreset(
        finish_id="satin_varnish",
        name="Satin Polyurethane Varnish",
        tone_rgb_mul=(0.90, 0.84, 0.75),
        grain_contrast_mul=1.55,
        spec_strength=46.0,
        shininess=22.0,
        coat_sheen_strength=24.0,
        fiber_shimmer=0.09,
    ),
    FinishPreset(
        finish_id="high_gloss",
        name="High-Gloss Lacquer / Polish",
        tone_rgb_mul=(0.86, 0.79, 0.70),
        grain_contrast_mul=1.75,
        spec_strength=88.0,
        shininess=54.0,
        coat_sheen_strength=38.0,
        fiber_shimmer=0.11,
    ),
    FinishPreset(
        finish_id="clay_matte",
        name="Gray Clay Matte (Geometry Check)",
        tone_rgb_mul=(1.0, 1.0, 1.0),
        grain_contrast_mul=0.0,
        spec_strength=6.0,
        shininess=8.0,
        coat_sheen_strength=3.0,
        fiber_shimmer=0.0,
    ),
    FinishPreset(
        finish_id="bit_accuracy",
        name="Bit Accuracy & Rest-Material (Blue)",
        tone_rgb_mul=(0.95, 0.90, 0.84),
        grain_contrast_mul=0.80,
        spec_strength=14.0,
        shininess=12.0,
        coat_sheen_strength=6.0,
        fiber_shimmer=0.02,
    ),
]


SIM_STAGE_PRESETS: list[tuple[str, str]] = [
    ("final", "Final Part (All Cuts)"),
    ("op1_engrave", "Stage 1: Engraved Only"),
    ("op2_holes", "Stage 2: Op 1 Done (Holes)"),
    ("op3_tabs", "Stage 3: On Bed (+Tabs)"),
]


BACKDROP_PRESETS: list[tuple[str, str, tuple[int, int, int], tuple[int, int, int]]] = [
    ("dark_studio", "Dark Studio", (22, 32, 50), (11, 18, 32)),
    ("white_catalog", "White Catalog", (252, 253, 255), (233, 238, 245)),
    ("warm_gallery", "Warm Gallery Wall", (246, 240, 230), (224, 214, 198)),
    ("transparent", "Transparent PNG", (240, 244, 248), (222, 228, 236)),
]


def _make_custom_wood_preset(rgb: tuple[int, int, int]) -> WoodPreset:
    r, g, b = rgb
    dark = (max(0, int(r * 0.72)), max(0, int(g * 0.72)), max(0, int(b * 0.72)))
    side = (max(0, int(r * 0.78)), max(0, int(g * 0.78)), max(0, int(b * 0.78)))
    floor = (max(0, int(r * 0.85)), max(0, int(g * 0.85)), max(0, int(b * 0.85)))
    return WoodPreset(
        preset_id="custom",
        name="Custom Board Color",
        base_rgb=rgb,
        grain_dark_rgb=dark,
        side_wall_rgb=side,
        carved_floor_rgb=floor,
        grain_strength=0.14,
    )


def _generate_wood_grain_field(h: int, w: int) -> np.ndarray:
    """Create a realistic longitudinal wood-grain scalar field in [0.0, 1.0] aligned with Y."""
    yy = np.linspace(0.0, 1.0, h, dtype=np.float32)[:, None]
    xx = np.linspace(0.0, 1.0, w, dtype=np.float32)[None, :]
    # Subtle cathedral arch rings + fine longitudinal fibers
    wave = np.sin(xx * 26.0 + np.sin(yy * 7.5) * 1.8) * 0.5 + 0.5
    fine_rng = np.random.default_rng(42)
    streaks = fine_rng.uniform(0.0, 1.0, size=(max(8, h // 10), w)).astype(np.float32)
    streaks = cv2.resize(streaks, (w, h), interpolation=cv2.INTER_LINEAR)
    streaks = cv2.GaussianBlur(streaks, (3, 31), 0)
    grain = np.clip(0.55 * wave + 0.45 * streaks, 0.0, 1.0)
    return grain


class Cam3DPreviewWidget(QWidget):
    """Interactive 3D CAM carved board & Cross viewer with wood/infill colors and true Z depth."""

    view_changed = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 280)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_AcceptTouchEvents, True)

        # Camera state (degrees, zoom, pan)
        self.azimuth_deg: float = -28.0
        self.elevation_deg: float = 48.0
        self.zoom_factor: float = 1.0
        self.pan_x_px: float = 0.0
        self.pan_y_px: float = 0.0

        # Material, Finish, Stage & Fixture choices
        self.wood_preset_id: str = "wanza"
        self.custom_wood_rgb: tuple[int, int, int] = (194, 136, 78)
        self.engrave_fill_id: str = "natural"
        self.custom_engrave_rgb: tuple[int, int, int] = (218, 172, 52)
        self.finish_preset_id: str = "satin_varnish"
        self.backdrop_id: str = "dark_studio"
        self.sim_stage: str = "final"
        self.show_clamps_and_datum: bool = False
        self.remove_scrap: bool = True
        self.show_toolpaths: bool = False
        self.depth_scale_factor: float = 1.0  # 1.0 = True 1:1 physical mm/cm; 2.0 = Relief boost

        # Source data references (only built when visible/requested)
        self._doc: VectorDocument | None = None
        self._cam_settings: dict[str, Any] = {}
        self._cam_job: CAMJob | None = None
        self._visible_layer_ids: set[str] | None = None
        self._model_dirty: bool = True
        self._render_dirty: bool = True
        self._is_dragging: bool = False
        self._last_mouse_pos: QPoint | None = None
        self._drag_button: Qt.MouseButton = Qt.MouseButton.NoButton

        # Cached 2.5D heightmap & shaded texture buffers (~6-10 MB when active, None when cleared)
        self._z_top_mm: np.ndarray | None = None      # float32 (H, W), NaN where air/removed
        self._engrave_mask: np.ndarray | None = None  # float32 (H, W) in [0..1]
        self._nx: np.ndarray | None = None            # float32 surface normal X
        self._ny: np.ndarray | None = None            # float32 surface normal Y
        self._nz: np.ndarray | None = None            # float32 surface normal Z
        self._wall_nx: np.ndarray | None = None       # float32 perimeter edge normal X
        self._wall_ny: np.ndarray | None = None       # float32 perimeter edge normal Y
        self._grain_field: np.ndarray | None = None
        self._board_w_mm: float = 600.0
        self._board_h_mm: float = 950.0
        self._stock_thick_mm: float = 24.0
        self._engrave_depth_mm: float = 1.5
        self._tab_height_mm: float = 3.5
        self._engrave_mode: str = "engrave_follow"
        self._tabs_mm: list[tuple[float, float, float]] = []
        self._rest_material_mask: np.ndarray | None = None
        self._uncut_corner_count: int = 0
        self._inner_tool_diam_mm: float = 3.175
        self._outer_tool_diam_mm: float = 6.35
        self._clamp_zones_mm: list[dict[str, Any]] = []
        self._min_clamp_clearance_mm: float = 999.0
        self._cached_frame: QImage | None = None

        self._hq_timer = QTimer(self)
        self._hq_timer.setSingleShot(True)
        self._hq_timer.timeout.connect(self._trigger_hq_redraw)

        self._spin_timer = QTimer(self)
        self._spin_timer.setInterval(45)
        self._spin_timer.timeout.connect(self._on_spin_tick)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def clear_cache_to_sleep(self) -> None:
        """Release heightmap arrays when returning to 2D mode so idle RAM overhead is 0 MB."""
        if self._spin_timer.isActive():
            self._spin_timer.stop()
        self._z_top_mm = None
        self._engrave_mask = None
        self._rest_material_mask = None
        self._nx = None
        self._ny = None
        self._nz = None
        self._wall_nx = None
        self._wall_ny = None
        self._grain_field = None
        self._cached_frame = None
        self._model_dirty = True
        self._render_dirty = True

    def set_project_state(
        self,
        doc: VectorDocument | None,
        cam_settings: dict[str, Any] | None = None,
        cam_job: CAMJob | None = None,
    ) -> None:
        """Update document & CAM depth/tool parameters and mark 3D model for rebuild."""
        self._doc = doc
        self._cam_settings = dict(cam_settings or {})
        self._cam_job = cam_job
        self._model_dirty = True
        self._render_dirty = True
        if self.isVisible():
            self.update()

    def set_visible_layers(self, visible_ids: set[str] | None) -> None:
        self._visible_layer_ids = set(visible_ids) if visible_ids is not None else None
        self._model_dirty = True
        self._render_dirty = True
        if self.isVisible():
            self.update()

    def set_wood_preset(self, preset_id: str, custom_rgb: tuple[int, int, int] | None = None) -> None:
        self.wood_preset_id = preset_id
        if custom_rgb is not None:
            self.custom_wood_rgb = custom_rgb
        self._render_dirty = True
        self.update()

    def set_engrave_fill(self, fill_id: str, custom_rgb: tuple[int, int, int] | None = None) -> None:
        self.engrave_fill_id = fill_id
        if custom_rgb is not None:
            self.custom_engrave_rgb = custom_rgb
        self._render_dirty = True
        self.update()
        self.view_changed.emit()

    def set_finish_preset(self, finish_id: str) -> None:
        if (finish_id == "bit_accuracy") != (self.finish_preset_id == "bit_accuracy"):
            self._model_dirty = True
        self.finish_preset_id = finish_id
        self._render_dirty = True
        self.update()
        self.view_changed.emit()

    def set_backdrop(self, backdrop_id: str) -> None:
        self.backdrop_id = backdrop_id
        self._render_dirty = True
        self.update()
        self.view_changed.emit()

    def get_appearance_dict(self) -> dict[str, Any]:
        """Serialize all 3D material, polish, backdrop, and camera settings for .cncvector persistence."""
        return {
            "wood_preset_id": self.wood_preset_id,
            "custom_wood_rgb": list(self.custom_wood_rgb),
            "engrave_fill_id": self.engrave_fill_id,
            "custom_engrave_rgb": list(self.custom_engrave_rgb),
            "finish_preset_id": self.finish_preset_id,
            "backdrop_id": self.backdrop_id,
            "sim_stage": self.sim_stage,
            "show_clamps_and_datum": self.show_clamps_and_datum,
            "remove_scrap": self.remove_scrap,
            "depth_scale_factor": round(self.depth_scale_factor, 2),
            "azimuth_deg": round(self.azimuth_deg, 2),
            "elevation_deg": round(self.elevation_deg, 2),
            "zoom_factor": round(self.zoom_factor, 3),
        }

    def apply_appearance_dict(self, data: dict[str, Any]) -> None:
        """Restore saved 3D wood, finish/varnish, backdrop, and camera settings from a .cncvector archive."""
        if not isinstance(data, dict) or not data:
            return
        if "wood_preset_id" in data:
            self.wood_preset_id = str(data["wood_preset_id"])
        if isinstance(data.get("custom_wood_rgb"), (list, tuple)) and len(data["custom_wood_rgb"]) == 3:
            self.custom_wood_rgb = tuple(int(v) for v in data["custom_wood_rgb"])  # type: ignore[assignment]
        if "engrave_fill_id" in data:
            self.engrave_fill_id = str(data["engrave_fill_id"])
        if isinstance(data.get("custom_engrave_rgb"), (list, tuple)) and len(data["custom_engrave_rgb"]) == 3:
            self.custom_engrave_rgb = tuple(int(v) for v in data["custom_engrave_rgb"])  # type: ignore[assignment]
        if "finish_preset_id" in data:
            self.finish_preset_id = str(data["finish_preset_id"])
        if "backdrop_id" in data:
            self.backdrop_id = str(data["backdrop_id"])
        if "sim_stage" in data:
            new_stg = str(data["sim_stage"])
            if new_stg != self.sim_stage:
                self.sim_stage = new_stg
                self._model_dirty = True
        if "show_clamps_and_datum" in data:
            self.show_clamps_and_datum = bool(data["show_clamps_and_datum"])
        if "remove_scrap" in data:
            new_rem = bool(data["remove_scrap"])
            if new_rem != self.remove_scrap:
                self.remove_scrap = new_rem
                self._model_dirty = True
        if "depth_scale_factor" in data:
            self.depth_scale_factor = max(0.5, min(5.0, float(data["depth_scale_factor"])))
        if "azimuth_deg" in data:
            self.azimuth_deg = float(data["azimuth_deg"])
        if "elevation_deg" in data:
            self.elevation_deg = max(8.0, min(89.5, float(data["elevation_deg"])))
        if "zoom_factor" in data:
            self.zoom_factor = max(0.35, min(6.0, float(data["zoom_factor"])))
        self._render_dirty = True
        if self.isVisible():
            self.update()

    def set_sim_stage(self, stage_id: str) -> None:
        if self.sim_stage != stage_id:
            self.sim_stage = stage_id
            self._model_dirty = True
            self._render_dirty = True
            self.update()
            self.view_changed.emit()

    def set_show_clamps_and_datum(self, show: bool) -> None:
        if self.show_clamps_and_datum != show:
            self.show_clamps_and_datum = show
            self._render_dirty = True
            self.update()
            self.view_changed.emit()

    def set_turntable_spin(self, spinning: bool) -> None:
        if spinning:
            self._is_dragging = True
            self._spin_timer.start()
        else:
            self._spin_timer.stop()
            self._is_dragging = False
            self._render_dirty = True
            self.update()

    def _on_spin_tick(self) -> None:
        self.azimuth_deg = (self.azimuth_deg + 2.2) % 360.0
        self._is_dragging = True
        self._render_dirty = True
        self.update()

    def focus_view(self, full_fit: bool = False) -> None:
        """PhysCAD-style F (focus center detail) / Shift+F (fit full model)."""
        self.pan_x_px = 0.0
        self.pan_y_px = 0.0
        self.zoom_factor = 1.0 if full_fit else (1.75 if abs(self.zoom_factor - 1.75) > 0.2 else 1.0)
        self._render_dirty = True
        self.update()

    def set_remove_scrap(self, remove: bool) -> None:
        if self.remove_scrap != remove:
            self.remove_scrap = remove
            self._model_dirty = True
            self._render_dirty = True
            self.update()

    def set_show_toolpaths(self, show: bool) -> None:
        if self.show_toolpaths != show:
            self.show_toolpaths = show
            self._render_dirty = True
            self.update()

    def set_depth_scale(self, scale: float) -> None:
        self.depth_scale_factor = max(0.5, min(5.0, float(scale)))
        self._render_dirty = True
        self.update()

    def set_camera_preset(self, preset: str) -> None:
        if preset == "iso":
            self.azimuth_deg = -28.0
            self.elevation_deg = 48.0
            self.zoom_factor = 1.0
            self.pan_x_px = 0.0
            self.pan_y_px = 0.0
        elif preset == "top":
            self.azimuth_deg = 0.0
            self.elevation_deg = 89.0
            self.zoom_factor = 1.0
            self.pan_x_px = 0.0
            self.pan_y_px = 0.0
        elif preset == "edge":
            # Low side/front angle to clearly inspect 2.5 cm / 24 mm vertical board depth & tabs!
            self.azimuth_deg = -18.0
            self.elevation_deg = 16.0
            self.zoom_factor = 1.18
            self.pan_x_px = 0.0
            self.pan_y_px = 0.0
        elif preset == "closeup":
            self.azimuth_deg = -22.0
            self.elevation_deg = 52.0
            self.zoom_factor = 2.1
            self.pan_x_px = 0.0
            self.pan_y_px = 20.0
        self._render_dirty = True
        self.update()

    def render_to_image(
        self,
        width: int = 1400,
        height: int = 1050,
        transparent_bg: bool | None = None,
        show_overlays: bool = True,
        high_quality: bool = True,
        device_pixel_ratio: float = 1.0,
    ) -> QImage:
        """Render a high-quality studio snapshot of the current 3D view (supports pure transparent alpha PNG)."""
        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()
        use_transp = (self.backdrop_id == "transparent") if transparent_bg is None else transparent_bg
        dpr = max(1.0, float(device_pixel_ratio))
        pw = max(1, int(round(width * dpr)))
        ph = max(1, int(round(height * dpr)))
        img = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
        img.setDevicePixelRatio(dpr)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self._paint_3d_scene(
            painter,
            width,
            height,
            high_quality=high_quality,
            transparent_export=use_transp,
            show_overlays=show_overlays,
        )
        painter.end()
        return img

    def save_snapshot_dialog(self) -> Path | None:
        proj_slug = (self._doc.project_name if self._doc and self._doc.project_name else "Cross").replace(" ", "_")
        fin = self._resolve_active_finish().finish_id
        default_name = f"{proj_slug}_3D_{fin}_{self._stock_thick_mm:.0f}mm.png"
        dest_str, _ = QFileDialog.getSaveFileName(
            self,
            "Save 3D Polished Preview Image",
            default_name,
            "PNG Image (*.png)",
        )
        if not dest_str:
            return None
        out_p = Path(dest_str)
        if out_p.suffix.lower() != ".png":
            out_p = out_p.with_suffix(".png")
        img = self.render_to_image(1600, 1200)
        img.save(str(out_p), "PNG")
        return out_p

    def export_presentation_sheet(self, dest_path: Path) -> Path:
        """Export a 1-page Customer Approval Sheet (.pdf or .png) showing 3D Polished, Top, and Edge Depth views."""
        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()

        saved_state = (self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px, self.backdrop_id)
        try:
            self.backdrop_id = "white_catalog"
            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px = -28.0, 48.0, 1.04, 0.0, 0.0
            iso_img = self.render_to_image(1100, 1260, transparent_bg=False, show_overlays=False)

            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px = 0.0, 89.0, 1.02, 0.0, 0.0
            top_img = self.render_to_image(760, 620, transparent_bg=False, show_overlays=False)

            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px = -18.0, 16.0, 1.15, 0.0, 0.0
            edge_img = self.render_to_image(760, 480, transparent_bg=False, show_overlays=False)
        finally:
            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px, self.backdrop_id = saved_state
            self._render_dirty = True

        page_w, page_h = 2200, 1555  # Landscape A4 proportion at crisp studio resolution
        sheet = QImage(page_w, page_h, QImage.Format.Format_RGB32)
        sheet.fill(QColor("#f8fafc"))

        p = QPainter(sheet)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Header bar
        p.fillRect(0, 0, page_w, 130, QColor("#0f172a"))
        proj_title = self._doc.project_name if self._doc and self._doc.project_name else "Ethiopian Processional Cross"
        p.setPen(QColor("#f8fafc"))
        p.setFont(QFont("Helvetica Neue", 28, QFont.Weight.Bold))
        p.drawText(QRectF(50, 22, 1450, 52), Qt.AlignmentFlag.AlignVCenter, f"{proj_title} — 3D Finished Wood Preview")
        p.setPen(QColor("#94a3b8"))
        p.setFont(QFont("Helvetica Neue", 15))
        p.drawText(
            QRectF(50, 74, 1650, 36),
            Qt.AlignmentFlag.AlignVCenter,
            "Client Design & Finish Approval Sheet · Generated by CNC Vector Studio (No Editable Vectors Attached)",
        )

        # Left Hero Card: 3D Polished Perspective
        hero_r = QRectF(45, 165, 1140, 1335)
        p.setPen(QPen(QColor("#cbd5e1"), 2))
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(hero_r, 14, 14)
        p.drawImage(QRectF(55, 175, 1120, 1255), iso_img)
        p.setPen(QColor("#1e293b"))
        p.setFont(QFont("Helvetica Neue", 16, QFont.Weight.Bold))
        p.drawText(QRectF(70, 1440, 900, 42), Qt.AlignmentFlag.AlignVCenter, "1. 3D Polished Perspective View")

        # Right Top Card: Front Top View
        top_r = QRectF(1220, 165, 935, 580)
        p.setPen(QPen(QColor("#cbd5e1"), 2))
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(top_r, 14, 14)
        p.drawImage(QRectF(1235, 175, 905, 510), top_img)
        p.setPen(QColor("#1e293b"))
        p.drawText(QRectF(1245, 692, 800, 40), Qt.AlignmentFlag.AlignVCenter, "2. Front Finished Face")

        # Right Mid Card: Low-Angle Edge Thickness View
        edge_r = QRectF(1220, 770, 935, 415)
        p.setPen(QPen(QColor("#cbd5e1"), 2))
        p.setBrush(QColor("#ffffff"))
        p.drawRoundedRect(edge_r, 14, 14)
        p.drawImage(QRectF(1235, 780, 905, 345), edge_img)
        st_cm = self._stock_thick_mm / 10.0
        p.setPen(QColor("#1e293b"))
        p.drawText(
            QRectF(1245, 1132, 880, 40),
            Qt.AlignmentFlag.AlignVCenter,
            f"3. Timber Edge Depth Profile — {self._stock_thick_mm:.1f} mm ({st_cm:.2f} cm)",
        )

        # Right Bottom Card: Material, Finish & Dimension Spec Box
        spec_r = QRectF(1220, 1210, 935, 290)
        p.setPen(QPen(QColor("#0284c7"), 2))
        p.setBrush(QColor("#f1f5f9"))
        p.drawRoundedRect(spec_r, 14, 14)

        wood = self._resolve_active_wood()
        finish = self._resolve_active_finish()
        fill_name = next((fn for fid, fn, _ in ENGRAVE_FILL_PRESETS if fid == self.engrave_fill_id), "Custom Infill Color")
        from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
        if self._doc and self._doc.paths:
            b = compute_artwork_bounds(self._doc.paths, self._doc.mm_per_px, self._doc.canvas_width_px, self._doc.canvas_height_px)
            art_dim = f"{b['width_mm']:.1f} × {b['height_mm']:.1f} mm ({b['width_mm']/10.0:.2f} × {b['height_mm']/10.0:.2f} cm)"
        else:
            art_dim = f"{self._board_w_mm:.1f} × {self._board_h_mm:.1f} mm"

        specs = [
            ("Finished Artwork Size:", art_dim),
            ("Timber Thickness (Depth):", f"{self._stock_thick_mm:.1f} mm ({st_cm:.2f} cm)  |  Carve Depth: -{self._engrave_depth_mm:.2f} mm"),
            ("Wood Species / Board:", wood.name),
            ("Surface Finish / Polish:", finish.name),
            ("Carved Relief Infill:", fill_name),
        ]
        y_cursor = 1230
        for k_txt, v_txt in specs:
            p.setPen(QColor("#475569"))
            p.setFont(QFont("Helvetica Neue", 14, QFont.Weight.Bold))
            p.drawText(QRectF(1248, y_cursor, 280, 44), Qt.AlignmentFlag.AlignVCenter, k_txt)
            p.setPen(QColor("#0f172a"))
            p.setFont(QFont("Helvetica Neue", 14, QFont.Weight.Medium))
            p.drawText(QRectF(1530, y_cursor, 605, 44), Qt.AlignmentFlag.AlignVCenter, v_txt)
            y_cursor += 50

        p.end()

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.suffix.lower() == ".pdf":
            writer = QPdfWriter(str(dest_path))
            writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            writer.setPageOrientation(QPageLayout.Orientation.Landscape)
            writer.setPageMargins(QMarginsF(0, 0, 0, 0))
            writer.setResolution(300)
            pdf_p = QPainter(writer)
            target_rect = QRectF(0, 0, writer.width(), writer.height())
            pdf_p.drawImage(target_rect, sheet)
            pdf_p.end()
        else:
            sheet.save(str(dest_path), "PNG")
        return dest_path

    def export_shop_drawing_pdf(self, dest_path: Path) -> Path:
        """Export a PhysCAD-inspired 3-View Auto-Dimensioned Engineering Shop Drawing (.pdf or .png)."""
        from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds

        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()

        doc = self._doc
        cw = float(doc.physical_width_mm if doc else self._board_w_mm)
        ch = float(doc.physical_height_mm if doc else self._board_h_mm)
        sw = float((getattr(doc, "stock_width_mm", 0.0) if doc else 0.0) or max(cw + 40.0, self._board_w_mm))
        sh = float((getattr(doc, "stock_height_mm", 0.0) if doc else 0.0) or max(ch + 40.0, self._board_h_mm))
        st_th = self._stock_thick_mm
        ab = (
            compute_artwork_bounds(doc.paths, doc.mm_per_px, doc.canvas_width_px, doc.canvas_height_px)
            if (doc and doc.paths)
            else {"min_x_mm": 0.0, "min_y_mm": 0.0, "max_x_mm": cw, "max_y_mm": ch, "width_mm": cw, "height_mm": ch}
        )

        # Render 3D isometric inset
        saved = (self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px, self.backdrop_id)
        try:
            self.backdrop_id = "white_catalog"
            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px = -28.0, 48.0, 1.05, 0.0, 0.0
            iso_inset = self.render_to_image(760, 760, transparent_bg=False, show_overlays=False)
        finally:
            self.azimuth_deg, self.elevation_deg, self.zoom_factor, self.pan_x_px, self.pan_y_px, self.backdrop_id = saved
            self._render_dirty = True

        page_w, page_h = 2200, 1555
        sheet = QImage(page_w, page_h, QImage.Format.Format_RGB32)
        sheet.fill(QColor("#ffffff"))
        p = QPainter(sheet)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Outer CAD Drawing Border
        p.setPen(QPen(QColor("#0f172a"), 4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(30, 30, page_w - 60, page_h - 60)
        p.setPen(QPen(QColor("#334155"), 1.5))
        p.drawRect(40, 40, page_w - 80, page_h - 80)

        # Title Header
        p.fillRect(41, 41, page_w - 82, 86, QColor("#f1f5f9"))
        p.setPen(QColor("#0f172a"))
        p.setFont(QFont("Helvetica Neue", 22, QFont.Weight.Bold))
        proj_title = (doc.project_name if doc and doc.project_name else "Ethiopian Processional Cross")
        p.drawText(QRectF(65, 48, 1380, 42), Qt.AlignmentFlag.AlignVCenter, f"ENGINEERING SHOP DRAWING — {proj_title}")
        p.setPen(QColor("#475569"))
        p.setFont(QFont("Helvetica Neue", 13))
        p.drawText(
            QRectF(65, 88, 1650, 30),
            Qt.AlignmentFlag.AlignVCenter,
            f"ALL DIMENSIONS IN MILLIMETRES (mm) · THIRD-ANGLE ORTHOGRAPHIC PROJECTION · G54 ORIGIN AT LOWER-LEFT (0, 0)",
        )

        # VIEW 1: Front Orthographic CAD View with Auto-Dimensions (Left Half)
        front_box = QRectF(80, 170, 1140, 1280)
        p.setPen(QPen(QColor("#cbd5e1"), 1.5))
        p.drawRect(front_box)

        margin_draw = 150.0
        avail_w = front_box.width() - margin_draw * 2.0
        avail_h = front_box.height() - margin_draw * 2.0
        sc = min(avail_w / max(10.0, sw), avail_h / max(10.0, sh))

        stk_w_px = sw * sc
        stk_h_px = sh * sc
        stk_x0 = front_box.center().x() - stk_w_px * 0.5
        stk_y0 = front_box.center().y() - stk_h_px * 0.5

        # Center canvas inside stock blank
        off_x_mm = max(0.0, (sw - cw) * 0.5)
        off_y_mm = max(0.0, (sh - ch) * 0.5)
        can_x0 = stk_x0 + off_x_mm * sc
        can_y0 = stk_y0 + off_y_mm * sc

        # Dashed Stock Blank Envelope
        p.setPen(QPen(QColor("#64748b"), 2.0, Qt.PenStyle.DashLine))
        p.setBrush(QColor("#f8fafc"))
        p.drawRect(QRectF(stk_x0, stk_y0, stk_w_px, stk_h_px))

        # Draw 4 Clamp Keep-Out Pads on Stock Perimeter
        clamp_col = QColor(16, 185, 129, 85)
        p.setPen(QPen(QColor("#059669"), 1.8))
        p.setBrush(clamp_col)
        cw_pad = 22.0 * sc
        cl_pad = 42.0 * sc
        for cy_frac in (0.22, 0.78):
            cy_p = stk_y0 + stk_h_px * cy_frac - cl_pad * 0.5
            p.drawRect(QRectF(stk_x0, cy_p, cw_pad, cl_pad))
            p.drawRect(QRectF(stk_x0 + stk_w_px - cw_pad, cy_p, cw_pad, cl_pad))

        # Draw Vector Contours (Cut = crisp dark line, Engrave = technical blue)
        if doc and doc.paths:
            mm_px = doc.mm_per_px
            role_by_id = {ly.layer_id: ly.operation_role for ly in doc.layers}
            for rec in doc.paths:
                role = role_by_id.get(rec.layer_id, "")
                if role == "reference":
                    continue
                is_eng = role.startswith("engrave") or "engrav" in rec.layer_id.lower()
                qp = QPainterPath()
                qp.setFillRule(Qt.FillRule.OddEvenFill)
                for sp in rec.subpaths:
                    if not sp.segments:
                        continue
                    s0 = sp.segments[0].start
                    qp.moveTo(can_x0 + s0[0] * mm_px * sc, can_y0 + s0[1] * mm_px * sc)
                    for seg in sp.segments:
                        ex = can_x0 + seg.end[0] * mm_px * sc
                        ey = can_y0 + seg.end[1] * mm_px * sc
                        if seg.kind == "line":
                            qp.lineTo(ex, ey)
                        elif seg.kind == "quad" and seg.ctrl1:
                            qp.quadTo(can_x0 + seg.ctrl1[0] * mm_px * sc, can_y0 + seg.ctrl1[1] * mm_px * sc, ex, ey)
                        elif seg.kind == "cubic" and seg.ctrl1 and seg.ctrl2:
                            qp.cubicTo(
                                can_x0 + seg.ctrl1[0] * mm_px * sc,
                                can_y0 + seg.ctrl1[1] * mm_px * sc,
                                can_x0 + seg.ctrl2[0] * mm_px * sc,
                                can_y0 + seg.ctrl2[1] * mm_px * sc,
                                ex,
                                ey,
                            )
                    if sp.closed_explicitly:
                        qp.closeSubpath()
                if is_eng:
                    p.setBrush(Qt.BrushStyle.NoBrush)
                    p.setPen(QPen(QColor("#0284c7"), 1.6))
                else:
                    p.setBrush(QColor(226, 232, 240, 150))
                    p.setPen(QPen(QColor("#0f172a"), 2.2))
                p.drawPath(qp)

        # Helper to draw CAD linear dimension lines
        def _draw_dim_h(x1: float, x2: float, y_ref: float, y_dim: float, label: str, col: str = "#1d4ed8") -> None:
            c = QColor(col)
            p.setPen(QPen(c, 1.4))
            p.drawLine(QPointF(x1, y_ref), QPointF(x1, y_dim))
            p.drawLine(QPointF(x2, y_ref), QPointF(x2, y_dim))
            p.setPen(QPen(c, 2.0))
            p.drawLine(QPointF(x1, y_dim), QPointF(x2, y_dim))
            for xp, d in ((x1, 1.0), (x2, -1.0)):
                p.drawLine(QPointF(xp, y_dim), QPointF(xp + d * 10.0, y_dim - 4.5))
                p.drawLine(QPointF(xp, y_dim), QPointF(xp + d * 10.0, y_dim + 4.5))
            p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Bold))
            tw = p.fontMetrics().horizontalAdvance(label) + 16
            lbl_r = QRectF(0.5 * (x1 + x2) - tw * 0.5, y_dim - 13, tw, 26)
            p.fillRect(lbl_r, QColor("#ffffff"))
            p.drawText(lbl_r, Qt.AlignmentFlag.AlignCenter, label)

        def _draw_dim_v(y1: float, y2: float, x_ref: float, x_dim: float, label: str, col: str = "#1d4ed8") -> None:
            c = QColor(col)
            p.setPen(QPen(c, 1.4))
            p.drawLine(QPointF(x_ref, y1), QPointF(x_dim, y1))
            p.drawLine(QPointF(x_ref, y2), QPointF(x_dim, y2))
            p.setPen(QPen(c, 2.0))
            p.drawLine(QPointF(x_dim, y1), QPointF(x_dim, y2))
            for yp, d in ((y1, 1.0), (y2, -1.0)):
                p.drawLine(QPointF(x_dim, yp), QPointF(x_dim - 4.5, yp + d * 10.0))
                p.drawLine(QPointF(x_dim, yp), QPointF(x_dim + 4.5, yp + d * 10.0))
            p.save()
            p.translate(x_dim, 0.5 * (y1 + y2))
            p.rotate(-90.0)
            p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Bold))
            tw = p.fontMetrics().horizontalAdvance(label) + 16
            lbl_r = QRectF(-tw * 0.5, -13, tw, 26)
            p.fillRect(lbl_r, QColor("#ffffff"))
            p.drawText(lbl_r, Qt.AlignmentFlag.AlignCenter, label)
            p.restore()

        art_x0 = can_x0 + ab["min_x_mm"] * sc
        art_x1 = can_x0 + ab["max_x_mm"] * sc
        art_y0 = can_y0 + ab["min_y_mm"] * sc
        art_y1 = can_y0 + ab["max_y_mm"] * sc

        _draw_dim_h(art_x0, art_x1, art_y0, stk_y0 - 38.0, f"ARTWORK W: {ab['width_mm']:.1f} mm ({ab['width_mm']/10.0:.2f} cm)", "#0284c7")
        _draw_dim_h(stk_x0, stk_x0 + stk_w_px, stk_y0, stk_y0 - 78.0, f"STOCK BLANK W: {sw:.1f} mm", "#475569")
        _draw_dim_v(art_y0, art_y1, art_x1, stk_x0 + stk_w_px + 42.0, f"ARTWORK H: {ab['height_mm']:.1f} mm ({ab['height_mm']/10.0:.2f} cm)", "#0284c7")
        _draw_dim_v(stk_y0, stk_y0 + stk_h_px, stk_x0 + stk_w_px, stk_x0 + stk_w_px + 86.0, f"STOCK BLANK H: {sh:.1f} mm", "#475569")

        # G54 (0,0) Datum Symbol + DO NOT FLIP Arrow at lower-left
        g54_x, g54_y = stk_x0, stk_y0 + stk_h_px
        p.setPen(QPen(QColor("#059669"), 3.0))
        p.setBrush(QColor("#10b981"))
        p.drawEllipse(QPointF(g54_x, g54_y), 9.0, 9.0)
        p.drawLine(QPointF(g54_x, g54_y), QPointF(g54_x + 58.0, g54_y))
        p.drawLine(QPointF(g54_x, g54_y), QPointF(g54_x, g54_y - 58.0))
        p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Bold))
        p.setPen(QColor("#065f46"))
        p.drawText(QRectF(g54_x - 10, g54_y + 14, 580, 28), Qt.AlignmentFlag.AlignVCenter, "G54 DATUM (X0, Y0) — FRONT EDGE (DO NOT FLIP BETWEEN OP 1 & OP 2)")

        p.setPen(QColor("#0f172a"))
        p.setFont(QFont("Helvetica Neue", 14, QFont.Weight.Bold))
        p.drawText(QRectF(96, 1412, 700, 32), Qt.AlignmentFlag.AlignVCenter, "VIEW A: FRONT DIMENSIONED LAYOUT & CLAMP ZONES")

        # VIEW 2: Side Cross-Section Depth Profile (Top Right)
        sec_box = QRectF(1255, 170, 885, 360)
        p.setPen(QPen(QColor("#cbd5e1"), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(sec_box)

        slab_x, slab_y, slab_w, slab_h = 1360.0, 255.0, 520.0, 130.0
        p.setPen(QPen(QColor("#0f172a"), 2.5))
        p.setBrush(QColor("#e2c799"))
        p.drawRect(QRectF(slab_x, slab_y, slab_w, slab_h))
        # V-Groove / Pocket cutout notch in section
        groove_h = max(16.0, min(65.0, (self._engrave_depth_mm / max(1.0, st_th)) * slab_h * 2.5))
        p.setBrush(QColor("#ffffff"))
        p.setPen(QPen(QColor("#0284c7"), 2.2))
        v_poly = QPolygonF([
            QPointF(slab_x + 190, slab_y),
            QPointF(slab_x + 225, slab_y + groove_h),
            QPointF(slab_x + 260, slab_y),
        ])
        p.drawPolygon(v_poly)
        # Perimeter Tab step on right edge
        tab_px_h = max(18.0, (self._tab_height_mm / max(1.0, st_th)) * slab_h)
        p.setBrush(QColor("#f59e0b"))
        p.setPen(QPen(QColor("#b45309"), 2.0))
        p.drawRect(QRectF(slab_x + slab_w, slab_y + slab_h - tab_px_h, 36.0, tab_px_h))

        _draw_dim_v(slab_y, slab_y + slab_h, slab_x, slab_x - 38.0, f"THICK: {st_th:.1f} mm ({st_th/10.0:.2f} cm)", "#0f172a")
        p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Bold))
        p.setPen(QColor("#0284c7"))
        p.drawText(QRectF(slab_x + 150, slab_y - 34, 280, 26), Qt.AlignmentFlag.AlignCenter, f"CARVE DEPTH: -{self._engrave_depth_mm:.2f} mm")
        p.setPen(QColor("#b45309"))
        p.drawText(QRectF(slab_x + slab_w - 20, slab_y + slab_h + 10, 190, 26), Qt.AlignmentFlag.AlignVCenter, f"TAB: {self._tab_height_mm:.1f} mm")
        p.setPen(QColor("#0f172a"))
        p.setFont(QFont("Helvetica Neue", 14, QFont.Weight.Bold))
        p.drawText(QRectF(1272, 492, 760, 32), Qt.AlignmentFlag.AlignVCenter, "VIEW B: TIMBER DEPTH SECTION & HOLD-DOWN TAB PROFILE")

        # VIEW 3: 3D Isometric Reference + Engineering Title Block (Bottom Right)
        iso_box = QRectF(1255, 555, 885, 610)
        p.setPen(QPen(QColor("#cbd5e1"), 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(iso_box)
        p.drawImage(QRectF(1385, 565, 625, 555), iso_inset)
        p.setPen(QColor("#0f172a"))
        p.setFont(QFont("Helvetica Neue", 14, QFont.Weight.Bold))
        p.drawText(QRectF(1272, 1126, 700, 32), Qt.AlignmentFlag.AlignVCenter, "VIEW C: 3D CARVED ISOMETRIC REFERENCE")

        tb_box = QRectF(1255, 1185, 885, 265)
        p.setPen(QPen(QColor("#0f172a"), 2.2))
        p.setBrush(QColor("#f8fafc"))
        p.drawRect(tb_box)
        rows = [
            ("FINISHED PART EXTENT:", f"{ab['width_mm']:.2f} × {ab['height_mm']:.2f} mm ({ab['width_mm']/10.0:.2f} × {ab['height_mm']/10.0:.2f} cm)"),
            ("TIMBER STOCK BLANK:", f"{sw:.1f} × {sh:.1f} × {st_th:.1f} mm  |  G54 Datum: Lower-Left (0, 0)"),
            ("CUTTING TOOLING:", f"Engrave V-Bit (-{self._engrave_depth_mm:.2f}mm) · Holes Ø{self._inner_tool_diam_mm:.3g}mm · Outer Ø{self._outer_tool_diam_mm:.3g}mm"),
            ("CLAMP & BIT CHECK:", f"Min Clamp Clearance: {self._min_clamp_clearance_mm:.1f} mm  |  Sharp Rest Corners: {self._uncut_corner_count}"),
        ]
        ty = 1202
        for k_s, v_s in rows:
            p.setPen(QColor("#475569"))
            p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Bold))
            p.drawText(QRectF(1275, ty, 245, 36), Qt.AlignmentFlag.AlignVCenter, k_s)
            p.setPen(QColor("#0f172a"))
            p.setFont(QFont("Helvetica Neue", 12, QFont.Weight.Medium))
            p.drawText(QRectF(1522, ty, 605, 36), Qt.AlignmentFlag.AlignVCenter, v_s)
            ty += 58

        p.end()
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        if dest_path.suffix.lower() == ".pdf":
            writer = QPdfWriter(str(dest_path))
            writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
            writer.setPageOrientation(QPageLayout.Orientation.Landscape)
            writer.setPageMargins(QMarginsF(0, 0, 0, 0))
            writer.setResolution(300)
            pdf_p = QPainter(writer)
            pdf_p.drawImage(QRectF(0, 0, writer.width(), writer.height()), sheet)
            pdf_p.end()
        else:
            sheet.save(str(dest_path), "PNG")
        return dest_path

    def export_turntable_gif(
        self,
        dest_path: Path,
        frames: int = 24,
        size: tuple[int, int] = (480, 520),
    ) -> Path:
        """Render a smooth 360-degree rotating 3D preview .GIF (ideal for WhatsApp/Telegram client approval)."""
        from PIL import Image

        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()

        saved_az = self.azimuth_deg
        pil_frames: list[Image.Image] = []
        fw, fh = size
        try:
            for i in range(max(8, frames)):
                self.azimuth_deg = (saved_az + (360.0 * i) / max(8, frames)) % 360.0
                qimg = self.render_to_image(fw, fh, transparent_bg=False, show_overlays=False, high_quality=False)
                q_rgb = qimg.convertToFormat(QImage.Format.Format_RGB888)
                ptr = q_rgb.constBits()
                arr = np.frombuffer(ptr, dtype=np.uint8).reshape((q_rgb.height(), q_rgb.bytesPerLine()))
                rgb_np = arr[:, : fw * 3].reshape((fh, fw, 3)).copy()
                pil_frames.append(Image.fromarray(rgb_np, mode="RGB").quantize(colors=128, method=Image.Quantize.FASTOCTREE))
        finally:
            self.azimuth_deg = saved_az
            self._render_dirty = True

        dest_path.parent.mkdir(parents=True, exist_ok=True)
        pil_frames[0].save(
            str(dest_path),
            save_all=True,
            append_images=pil_frames[1:],
            duration=75,
            loop=0,
            optimize=False,
        )
        return dest_path

    def export_stl_mesh(self, dest_path: Path) -> Path:
        """Export watertight binary .STL 3D mesh of the carved Cross in physical millimetres."""
        import struct

        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()
        if self._z_top_mm is None:
            raise RuntimeError("No 3D artwork available to export.")

        # Downsample cleanly to ~260 max grid edge so STL is compact (~4-6 MB) and builds in ~50 ms
        z_src = self._z_top_mm
        gh, gw = z_src.shape
        step = max(1, int(round(max(gh, gw) / 260.0)))
        z_sub = z_src[::step, ::step]
        sh, sw = z_sub.shape
        valid = ~np.isnan(z_sub)

        dx_mm = self._board_w_mm / float(max(1, sw - 1))
        dy_mm = self._board_h_mm / float(max(1, sh - 1))
        xs = (np.arange(sw, dtype=np.float32) * dx_mm)[None, :]
        # Flip Y so STL uses standard right-handed Z-up CAD coordinates
        ys = ((sh - 1 - np.arange(sh, dtype=np.float32)) * dy_mm)[:, None]
        xx = np.broadcast_to(xs, (sh, sw))
        yy = np.broadcast_to(ys, (sh, sw))
        zz = np.where(valid, z_sub, 0.0).astype(np.float32)

        tris_list: list[np.ndarray] = []

        # 1. Top & Bottom surface triangles on active 2x2 quads
        q_valid = valid[:-1, :-1] & valid[:-1, 1:] & valid[1:, :-1] & valid[1:, 1:]
        qy, qx = np.nonzero(q_valid)
        if len(qy) > 0:
            p00 = np.stack([xx[qy, qx], yy[qy, qx], zz[qy, qx]], axis=-1)
            p10 = np.stack([xx[qy, qx + 1], yy[qy, qx + 1], zz[qy, qx + 1]], axis=-1)
            p01 = np.stack([xx[qy + 1, qx], yy[qy + 1, qx], zz[qy + 1, qx]], axis=-1)
            p11 = np.stack([xx[qy + 1, qx + 1], yy[qy + 1, qx + 1], zz[qy + 1, qx + 1]], axis=-1)

            # Top carved face (two triangles per quad)
            tris_list.append(np.stack([p00, p01, p11], axis=1))
            tris_list.append(np.stack([p00, p11, p10], axis=1))

            # Bottom flat face at Z = 0
            b00 = p00.copy(); b00[:, 2] = 0.0
            b10 = p10.copy(); b10[:, 2] = 0.0
            b01 = p01.copy(); b01[:, 2] = 0.0
            b11 = p11.copy(); b11[:, 2] = 0.0
            tris_list.append(np.stack([b00, b11, b01], axis=1))
            tris_list.append(np.stack([b00, b10, b11], axis=1))

        # 2. Vertical side-wall quads along silhouette & all 30 interior cutout holes
        pad = np.pad(q_valid, 1, mode="constant", constant_values=False)

        def _add_wall_edges(ey: np.ndarray, ex: np.ndarray, ax0, ay0, ax1, ay1, z_a, z_b) -> None:
            if len(ey) == 0:
                return
            t0 = np.stack([ax0, ay0, z_a], axis=-1)
            t1 = np.stack([ax1, ay1, z_b], axis=-1)
            b0 = t0.copy(); b0[:, 2] = 0.0
            b1 = t1.copy(); b1[:, 2] = 0.0
            tris_list.append(np.stack([b0, b1, t1], axis=1))
            tris_list.append(np.stack([b0, t1, t0], axis=1))

        # North boundary edges (q_valid True, neighbor y-1 False)
        ny_i, nx_i = np.nonzero(q_valid & (~pad[:-2, 1:-1]))
        _add_wall_edges(ny_i, nx_i, xx[ny_i, nx_i + 1], yy[ny_i, nx_i + 1], xx[ny_i, nx_i], yy[ny_i, nx_i], zz[ny_i, nx_i + 1], zz[ny_i, nx_i])
        # South boundary edges
        sy_i, sx_i = np.nonzero(q_valid & (~pad[2:, 1:-1]))
        _add_wall_edges(sy_i, sx_i, xx[sy_i + 1, sx_i], yy[sy_i + 1, sx_i], xx[sy_i + 1, sx_i + 1], yy[sy_i + 1, sx_i + 1], zz[sy_i + 1, sx_i], zz[sy_i + 1, sx_i + 1])
        # West boundary edges
        wy_i, wx_i = np.nonzero(q_valid & (~pad[1:-1, :-2]))
        _add_wall_edges(wy_i, wx_i, xx[wy_i, wx_i], yy[wy_i, wx_i], xx[wy_i + 1, wx_i], yy[wy_i + 1, wx_i], zz[wy_i, wx_i], zz[wy_i + 1, wx_i])
        # East boundary edges
        ey_i, ex_i = np.nonzero(q_valid & (~pad[1:-1, 2:]))
        _add_wall_edges(ey_i, ex_i, xx[ey_i + 1, ex_i + 1], yy[ey_i + 1, ex_i + 1], xx[ey_i, ex_i + 1], yy[ey_i, ex_i + 1], zz[ey_i + 1, ex_i + 1], zz[ey_i, ex_i + 1])

        all_tris = np.concatenate(tris_list, axis=0).astype("<f4") if tris_list else np.zeros((0, 3, 3), dtype="<f4")
        v1 = all_tris[:, 1] - all_tris[:, 0]
        v2 = all_tris[:, 2] - all_tris[:, 0]
        normals = np.cross(v1, v2)
        n_len = np.linalg.norm(normals, axis=1, keepdims=True) + 1e-9
        normals = (normals / n_len).astype("<f4")

        stl_dtype = np.dtype([
            ("normal", "<f4", (3,)),
            ("v0", "<f4", (3,)),
            ("v1", "<f4", (3,)),
            ("v2", "<f4", (3,)),
            ("attr", "<u2"),
        ])
        records = np.empty(len(all_tris), dtype=stl_dtype)
        records["normal"] = normals
        records["v0"] = all_tris[:, 0]
        records["v1"] = all_tris[:, 1]
        records["v2"] = all_tris[:, 2]
        records["attr"] = 0

        header = b"CNC Vector Studio 3D Carved Cross Mesh (mm)".ljust(80, b"\x00")
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        with open(dest_path, "wb") as fh:
            fh.write(header)
            fh.write(struct.pack("<I", len(records)))
            fh.write(records.tobytes())
        return dest_path

    # ------------------------------------------------------------------
    # 2.5D + Extruded Slab Geometry Builder (Runs in ~45 ms on Apple M1)
    # ------------------------------------------------------------------
    def _resolve_active_wood(self) -> WoodPreset:
        if self.wood_preset_id == "custom":
            return _make_custom_wood_preset(self.custom_wood_rgb)
        for wp in WOOD_PRESETS:
            if wp.preset_id == self.wood_preset_id:
                return wp
        return WOOD_PRESETS[0]

    def _resolve_active_finish(self) -> FinishPreset:
        for fp in FINISH_PRESETS:
            if fp.finish_id == self.finish_preset_id:
                return fp
        return FINISH_PRESETS[2]  # Satin Polyurethane Varnish default

    def _resolve_engrave_rgb(self, wood: WoodPreset) -> tuple[int, int, int] | None:
        if self.engrave_fill_id == "custom":
            return self.custom_engrave_rgb
        for fid, _, rgb in ENGRAVE_FILL_PRESETS:
            if fid == self.engrave_fill_id:
                return rgb
        return None

    def _rebuild_3d_heightmap(self) -> None:
        self._model_dirty = False
        if self._doc is None or not self._doc.paths:
            self._z_top_mm = None
            return

        doc = self._doc
        cw_mm = max(10.0, float(doc.physical_width_mm or 600.0))
        ch_mm = max(10.0, float(doc.physical_height_mm or 950.0))
        mm_per_px = doc.mm_per_px

        # Extract CAM parameters
        st_th = float(
            self._cam_settings.get(
                "stock_thickness_mm",
                getattr(doc, "stock_thickness_mm", 24.0) or 24.0,
            )
        )
        ops = self._cam_settings.get("operations", [])
        eng_depth = 1.5
        eng_mode = "engrave_follow"
        v_angle_deg = 60.0
        inner_tool_diam = 3.175
        outer_tool_diam = 6.35
        tab_count = int(self._cam_settings.get("tabs_count", 8))
        tab_width_mm = 8.0
        tab_height_mm = 3.5

        for op in ops:
            oid = str(op.get("operation_id", ""))
            otype = str(op.get("operation_type", ""))
            tid = str(op.get("tool_id", ""))
            if "ENGRAVE" in oid or otype.startswith("engrave"):
                eng_depth = float(op.get("target_depth_mm", 1.5))
                eng_mode = otype or "engrave_follow"
                if "90" in tid:
                    v_angle_deg = 90.0
            elif "CUTOUT" in oid or otype == "profile_inside":
                if "635" in tid or "6MM" in tid:
                    inner_tool_diam = 6.0
                elif "2MM" in tid:
                    inner_tool_diam = 2.0
            elif "PERIMETER" in oid or otype == "profile_outside":
                tab_count = int(op.get("tab_count", tab_count))
                tab_width_mm = float(op.get("tab_width_mm", 8.0))
                tab_height_mm = float(op.get("tab_height_mm", 3.5))
                if "3175" in tid or "3MM" in tid:
                    outer_tool_diam = 3.175

        eng_depth = max(0.1, min(st_th - 0.2, eng_depth))
        tab_height_mm = max(0.0, min(st_th, tab_height_mm))

        # Expand 3D bounds automatically when free-standing Cross is sculpted/stretched beyond initial canvas edges
        off_x_mm = 0.0
        off_y_mm = 0.0
        if self.remove_scrap and self.sim_stage == "final":
            from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
            ab = compute_artwork_bounds(doc.paths, mm_per_px)
            if ab.get("width_mm", 0.0) > 1.0:
                pad_mm = 16.0
                bx0 = min(0.0, float(ab["min_x_mm"]) - pad_mm)
                by0 = min(0.0, float(ab["min_y_mm"]) - pad_mm)
                bx1 = max(cw_mm, float(ab["max_x_mm"]) + pad_mm)
                by1 = max(ch_mm, float(ab["max_y_mm"]) + pad_mm)
                off_x_mm = -bx0
                off_y_mm = -by0
                cw_mm = max(10.0, bx1 - bx0)
                ch_mm = max(10.0, by1 - by0)

        self._board_w_mm = cw_mm
        self._board_h_mm = ch_mm
        self._stock_thick_mm = st_th
        self._engrave_depth_mm = eng_depth
        self._tab_height_mm = tab_height_mm
        self._engrave_mode = eng_mode

        # Choose crisp, M1-friendly grid resolution (~600 px on longest edge -> ~1.8 MB float32, <35 ms build)
        max_dim_px = 600
        scale_px_per_mm = max_dim_px / max(cw_mm, ch_mm)
        grid_w = max(120, int(round(cw_mm * scale_px_per_mm)))
        grid_h = max(120, int(round(ch_mm * scale_px_per_mm)))
        mm_per_grid = cw_mm / float(grid_w)

        role_map = {ly.layer_id: ly.operation_role for ly in doc.layers}
        vis_map = {ly.layer_id: ly.visible for ly in doc.layers}

        outer_polys: list[np.ndarray] = []
        hole_polys: list[np.ndarray] = []
        engrave_polys: list[list[np.ndarray]] = []
        outer_pts_mm_for_tabs: list[tuple[float, float]] = []

        for rec in doc.paths:
            if self._visible_layer_ids is not None and rec.layer_id not in self._visible_layer_ids:
                continue
            if not vis_map.get(rec.layer_id, True):
                continue
            role = role_map.get(rec.layer_id, "")
            if role == "reference":
                continue
            is_eng = role.startswith("engrave") or "engrav" in rec.layer_id.lower()
            is_cut = role == "cut" or "cut" in rec.layer_id.lower() or not is_eng

            if is_eng:
                rec_rings: list[np.ndarray] = []
                for sp in rec.subpaths:
                    pts_mm = _subpath_to_polygon_points(sp, mm_per_px, samples_per_seg=10)
                    if len(pts_mm) >= 3:
                        arr = np.array(
                            [[(p[0] + off_x_mm) * scale_px_per_mm, (p[1] + off_y_mm) * scale_px_per_mm] for p in pts_mm],
                            dtype=np.int32,
                        )
                        rec_rings.append(arr)
                if rec_rings:
                    engrave_polys.append(rec_rings)
            elif is_cut:
                for sp_idx, sp in enumerate(rec.subpaths):
                    pts_mm = _subpath_to_polygon_points(sp, mm_per_px, samples_per_seg=10)
                    if len(pts_mm) < 3:
                        continue
                    area_val = subpath_signed_area(sp)
                    if len(rec.subpaths) > 1:
                        is_outer = (sp_idx == 0) or (area_val > 0)
                    else:
                        is_outer = (area_val > 0) or (len(pts_mm) > 50)
                    arr = np.array(
                        [[(p[0] + off_x_mm) * scale_px_per_mm, (p[1] + off_y_mm) * scale_px_per_mm] for p in pts_mm],
                        dtype=np.int32,
                    )
                    if is_outer:
                        outer_polys.append(arr)
                        if len(pts_mm) > len(outer_pts_mm_for_tabs):
                            outer_pts_mm_for_tabs = pts_mm
                    else:
                        hole_polys.append(arr)

        # 1. Build Solid Timber Mask vs Stage-Aware Machined Kerfs & PhysCAD Rest-Material Accuracy
        self._inner_tool_diam_mm = inner_tool_diam
        self._outer_tool_diam_mm = outer_tool_diam

        body_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
        desired_holes_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
        if outer_polys:
            cv2.fillPoly(body_mask, outer_polys, 255)
            if hole_polys:
                cv2.fillPoly(body_mask, hole_polys, 0)
                cv2.fillPoly(desired_holes_mask, hole_polys, 255)
        else:
            body_mask[:, :] = 255

        # Compute sharp internal hole corners unreachable by round inner_tool_diam endmill (PhysCAD Accuracy Check!)
        r_tool_px = max(1, int(round((inner_tool_diam * 0.5) * scale_px_per_mm)))
        if hole_polys and r_tool_px >= 1:
            k_size = r_tool_px * 2 + 1
            disk_k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_size, k_size))
            machinable_holes = cv2.morphologyEx(desired_holes_mask, cv2.MORPH_OPEN, disk_k)
            corner_rest_u8 = cv2.subtract(desired_holes_mask, machinable_holes)
            # Dilate slightly by 1 px so thin corner fillets are clearly visible onto adjacent top edge in Accuracy view
            rest_vis_u8 = cv2.dilate(corner_rest_u8, np.ones((3, 3), np.uint8), iterations=1)
            num_lbls, _ = cv2.connectedComponents((corner_rest_u8 > 0).astype(np.uint8))
            self._uncut_corner_count = max(0, int(num_lbls) - 1)
        else:
            rest_vis_u8 = np.zeros((grid_h, grid_w), dtype=np.uint8)
            self._uncut_corner_count = 0

        # Evaluate 4 Perimeter Hold-Down Clamps & minimum distance to outer toolpath
        sw_board = max(cw_mm, float(getattr(doc, "stock_width_mm", 0.0) or cw_mm))
        sh_board = max(ch_mm, float(getattr(doc, "stock_height_mm", 0.0) or ch_mm))
        margin_x_extra = max(0.0, (sw_board - cw_mm) * 0.5)
        margin_y_extra = max(0.0, (sh_board - ch_mm) * 0.5)
        clamp_w_mm = 22.0
        clamp_l_mm = 42.0
        raw_clamps = [
            {"id": "CL1_BL", "x0": -margin_x_extra, "x1": -margin_x_extra + clamp_w_mm, "y0": ch_mm * 0.76, "y1": ch_mm * 0.76 + clamp_l_mm},
            {"id": "CL2_TL", "x0": -margin_x_extra, "x1": -margin_x_extra + clamp_w_mm, "y0": ch_mm * 0.18, "y1": ch_mm * 0.18 + clamp_l_mm},
            {"id": "CL3_BR", "x0": cw_mm + margin_x_extra - clamp_w_mm, "x1": cw_mm + margin_x_extra, "y0": ch_mm * 0.76, "y1": ch_mm * 0.76 + clamp_l_mm},
            {"id": "CL4_TR", "x0": cw_mm + margin_x_extra - clamp_w_mm, "x1": cw_mm + margin_x_extra, "y0": ch_mm * 0.18, "y1": ch_mm * 0.18 + clamp_l_mm},
        ]
        min_cl_dist = 999.0
        pts_check = outer_pts_mm_for_tabs[::max(1, len(outer_pts_mm_for_tabs) // 180)] if outer_pts_mm_for_tabs else []
        for cz in raw_clamps:
            best_d = 999.0
            for px_m, py_m in pts_check:
                dx_c = max(cz["x0"] - px_m, 0.0, px_m - cz["x1"])
                dy_c = max(cz["y0"] - py_m, 0.0, py_m - cz["y1"])
                d_val = math.hypot(dx_c, dy_c) - outer_tool_diam * 0.5
                if d_val < best_d:
                    best_d = d_val
            cz["clearance_mm"] = round(best_d, 1) if best_d < 900.0 else round(margin_x_extra, 1)
            cz["collision_risk"] = cz["clearance_mm"] < 15.0
            min_cl_dist = min(min_cl_dist, cz["clearance_mm"])
        self._clamp_zones_mm = raw_clamps
        self._min_clamp_clearance_mm = round(min_cl_dist if min_cl_dist < 900.0 else 25.0, 1)

        stage = self.sim_stage
        show_free_standing = (stage == "final" and self.remove_scrap and bool(outer_polys))

        if show_free_standing:
            # Free-standing 3D Cross: outside scrap & dropped hole plugs removed; keep sharp rest-material corners if in bit_accuracy!
            keep_wood = (body_mask > 127) | ((self.finish_preset_id == "bit_accuracy") & (rest_vis_u8 > 0))
            z_top = np.where(keep_wood, st_th, np.nan).astype(np.float32)
            self._tabs_mm = []
        elif stage == "op1_engrave":
            # Stage 1: Full timber plank — only shallow engraving is machined so far!
            z_top = np.full((grid_h, grid_w), st_th, dtype=np.float32)
            self._tabs_mm = []
            # Uncut kerf lines highlighted in bit_accuracy mode
            kerf_preview = np.zeros((grid_h, grid_w), dtype=np.uint8)
            if outer_polys:
                cv2.polylines(kerf_preview, outer_polys, True, 255, max(2, int(round(outer_tool_diam * scale_px_per_mm))))
            if hole_polys:
                cv2.fillPoly(kerf_preview, hole_polys, 255)
            rest_vis_u8 = np.maximum(rest_vis_u8, kerf_preview)
        elif stage == "op2_holes":
            # Stage 2 (Operator 1 Finished Handover!): Engraving + Inner Holes pierced, Outer Perimeter UNCUT!
            z_top = np.full((grid_h, grid_w), st_th, dtype=np.float32)
            if hole_polys:
                holes_cut = machinable_holes if (hole_polys and r_tool_px >= 1) else desired_holes_mask
                z_top[holes_cut > 127] = np.nan
            self._tabs_mm = []
            if outer_polys:
                outer_uncut = np.zeros((grid_h, grid_w), dtype=np.uint8)
                cv2.polylines(outer_uncut, outer_polys, True, 255, max(2, int(round(outer_tool_diam * scale_px_per_mm))))
                rest_vis_u8 = np.maximum(rest_vis_u8, outer_uncut)
        else:
            # Stage 3 ('op3_tabs') or 'final' with Remove Scrap unchecked: Full plank on bed with kerfs & 3D hold-down tabs!
            z_top = np.full((grid_h, grid_w), st_th, dtype=np.float32)
            kerf_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
            outer_kerf_px = max(2, int(round(outer_tool_diam * scale_px_per_mm)))
            inner_kerf_px = max(2, int(round(inner_tool_diam * scale_px_per_mm)))
            if outer_polys:
                cv2.polylines(kerf_mask, outer_polys, isClosed=True, color=255, thickness=outer_kerf_px, lineType=cv2.LINE_AA)
            if hole_polys:
                cv2.polylines(kerf_mask, hole_polys, isClosed=True, color=255, thickness=inner_kerf_px, lineType=cv2.LINE_AA)
            z_top[kerf_mask > 80] = np.nan

            tabs_mm: list[tuple[float, float, float]] = []
            if self._cam_job is not None:
                for op_tp in self._cam_job.operations:
                    for tb in op_tp.tabs_placed:
                        tabs_mm.append((tb.x, tb.y, tb.width_mm))
            elif tab_count > 0 and outer_pts_mm_for_tabs:
                from cnc_vector_studio.cam.toolpath import _select_smart_perimeter_tabs
                for tb in _select_smart_perimeter_tabs(outer_pts_mm_for_tabs, tab_count, tab_width_mm, tab_height_mm):
                    tabs_mm.append((tb.x, tb.y, tb.width_mm))
            self._tabs_mm = tabs_mm

            if tabs_mm and tab_height_mm > 0.05:
                tab_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
                for tx_mm, ty_mm, tw_mm in tabs_mm:
                    cx_i = int(round(tx_mm * scale_px_per_mm))
                    cy_i = int(round(ty_mm * scale_px_per_mm))
                    rad_i = max(3, int(round(tw_mm * 0.55 * scale_px_per_mm)))
                    cv2.circle(tab_mask, (cx_i, cy_i), rad_i, 255, -1)
                in_slot_tab = (kerf_mask > 80) & (tab_mask > 127)
                z_top[in_slot_tab] = tab_height_mm

        self._rest_material_mask = (rest_vis_u8.astype(np.float32) / 255.0)

        # 2. Carve Blue Engraving Layer into Z_top (Outline V-Groove vs Flat-Bottom Pocket)
        eng_alpha = np.zeros((grid_h, grid_w), dtype=np.float32)
        if engrave_polys:
            half_tan = math.tan(math.radians(v_angle_deg * 0.5))
            if eng_mode in ("engrave_pocket", "pocket_clearing"):
                # Flat-bottom carved pocket inside each filled engraving shape with V-sloped walls
                pock_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
                for rings in engrave_polys:
                    tmp = np.zeros((grid_h, grid_w), dtype=np.uint8)
                    cv2.fillPoly(tmp, rings, 255)  # OpenCV fillPoly uses even-odd rule for rings list
                    pock_mask = np.maximum(pock_mask, tmp)
                dist_in_mm = cv2.distanceTransform(pock_mask, cv2.DIST_L2, 5) * mm_per_grid
                slope_depth = dist_in_mm / max(0.25, half_tan)
                carve_d = np.clip(slope_depth, 0.0, eng_depth)
                valid_wood = ~np.isnan(z_top)
                z_top[valid_wood] = np.maximum(0.2, z_top[valid_wood] - carve_d[valid_wood])
                eng_alpha = np.clip(carve_d / max(0.15, eng_depth * 0.35), 0.0, 1.0)
            else:
                # Outline V-groove carved strictly along the border of each engraving shape
                v_half_w_mm = max(0.45, eng_depth * half_tan)
                groove_line = np.zeros((grid_h, grid_w), dtype=np.uint8)
                for rings in engrave_polys:
                    cv2.polylines(groove_line, rings, isClosed=True, color=255, thickness=1)
                inv_line = np.where(groove_line > 0, 0, 255).astype(np.uint8)
                dist_to_line_mm = cv2.distanceTransform(inv_line, cv2.DIST_L2, 5) * mm_per_grid
                carve_d = np.clip((1.0 - dist_to_line_mm / v_half_w_mm) * eng_depth, 0.0, eng_depth)
                valid_wood = ~np.isnan(z_top)
                z_top[valid_wood] = np.maximum(0.2, z_top[valid_wood] - carve_d[valid_wood])
                eng_alpha = np.clip(carve_d / max(0.15, eng_depth * 0.28), 0.0, 1.0)

        # 3. Compute Surface Normals (for crisp 3D relief lighting) + Perimeter Wall Normals
        z_filled = np.where(np.isnan(z_top), 0.0, z_top).astype(np.float32)
        dz_dx = cv2.Sobel(z_filled, cv2.CV_32F, 1, 0, ksize=3) / (8.0 * mm_per_grid)
        dz_dy = cv2.Sobel(z_filled, cv2.CV_32F, 0, 1, ksize=3) / (8.0 * mm_per_grid)
        # Zero out spurious cliff gradients right at through-cut NaN boundaries on the top surface
        solid_u8 = (~np.isnan(z_top)).astype(np.uint8) * 255
        eroded = cv2.erode(solid_u8, np.ones((3, 3), np.uint8), iterations=1)
        cliff = (solid_u8 > 0) & (eroded == 0)
        dz_dx[cliff] = 0.0
        dz_dy[cliff] = 0.0

        nx = -dz_dx
        ny = -dz_dy
        nz = np.ones_like(z_filled)
        norm_len = np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6
        self._nx = nx / norm_len
        self._ny = ny / norm_len
        self._nz = nz / norm_len

        # Outward XY wall normals for vertical 2.5 cm board/hole side-walls
        smooth_solid = cv2.GaussianBlur(solid_u8.astype(np.float32), (5, 5), 1.2)
        wnx = -cv2.Sobel(smooth_solid, cv2.CV_32F, 1, 0, ksize=3)
        wny = -cv2.Sobel(smooth_solid, cv2.CV_32F, 0, 1, ksize=3)
        wlen = np.hypot(wnx, wny) + 1e-5
        self._wall_nx = wnx / wlen
        self._wall_ny = wny / wlen

        self._z_top_mm = z_top
        self._engrave_mask = eng_alpha
        self._grain_field = _generate_wood_grain_field(grid_h, grid_w)

    # ------------------------------------------------------------------
    # Real-Time Monotone Z-Stack 3D Projection & Lighting
    # ------------------------------------------------------------------
    def _build_projection_matrix(
        self,
        view_w: int,
        view_h: int,
        grid_w: int,
        grid_h: int,
        z_mm: float,
        pan_scale: float = 1.0,
    ) -> np.ndarray:
        """3x3 homography mapping heightmap grid (gx, gy) at physical height z_mm to screen (sx, sy)."""
        cw = self._board_w_mm
        ch = self._board_h_mm
        az = math.radians(self.azimuth_deg)
        el = math.radians(self.elevation_deg)
        cos_a, sin_a = math.cos(az), math.sin(az)
        sin_e, cos_e = math.sin(el), math.cos(el)

        # Base fit scale so entire 600x950xT mm board fits comfortably with margin
        diag_mm = math.hypot(cw, ch) + self._stock_thick_mm * 2.0
        px_per_mm = (min(view_w, view_h) * 0.84 / max(10.0, diag_mm * 0.78)) * self.zoom_factor
        cx_s = view_w * 0.5 + self.pan_x_px * pan_scale
        cy_s = view_h * 0.52 + self.pan_y_px * pan_scale

        z_eff = (z_mm - self._stock_thick_mm * 0.5) * self.depth_scale_factor

        # 4 corners of heightmap grid in centered physical mm: (x_c, y_c)
        # Note: grid y=0 is top of cross -> y_c = -ch/2; screen Y increases downward
        src = np.array(
            [
                [0.0, 0.0],
                [float(grid_w), 0.0],
                [float(grid_w), float(grid_h)],
                [0.0, float(grid_h)],
            ],
            dtype=np.float32,
        )
        corners_mm = [
            (-cw * 0.5, -ch * 0.5),
            (cw * 0.5, -ch * 0.5),
            (cw * 0.5, ch * 0.5),
            (-cw * 0.5, ch * 0.5),
        ]
        dst_pts = []
        cam_dist = max(1400.0, diag_mm * 2.4)
        for xm, ym in corners_mm:
            rx = xm * cos_a - ym * sin_a
            ry = xm * sin_a + ym * cos_a
            # Subtle true 3D perspective foreshortening + vertical Z lift (-cos_e * z_eff)
            depth_y = ry * cos_e - z_eff * sin_e
            persp = cam_dist / max(300.0, cam_dist + depth_y * 0.45)
            sx = cx_s + (rx * px_per_mm) * persp
            sy = cy_s + ((ry * sin_e - z_eff * cos_e) * px_per_mm) * persp
            dst_pts.append([sx, sy])

        dst = np.array(dst_pts, dtype=np.float32)
        return cv2.getPerspectiveTransform(src, dst)

    def _project_3d_point_mm(self, x_mm: float, y_mm: float, z_mm: float, view_w: int, view_h: int) -> tuple[float, float]:
        cw = self._board_w_mm
        ch = self._board_h_mm
        az = math.radians(self.azimuth_deg)
        el = math.radians(self.elevation_deg)
        cos_a, sin_a = math.cos(az), math.sin(az)
        sin_e, cos_e = math.sin(el), math.cos(el)
        diag_mm = math.hypot(cw, ch) + self._stock_thick_mm * 2.0
        px_per_mm = (min(view_w, view_h) * 0.84 / max(10.0, diag_mm * 0.78)) * self.zoom_factor
        cx_s = view_w * 0.5 + self.pan_x_px
        cy_s = view_h * 0.52 + self.pan_y_px

        xm = x_mm - cw * 0.5
        ym = y_mm - ch * 0.5
        z_eff = (z_mm - self._stock_thick_mm * 0.5) * self.depth_scale_factor
        rx = xm * cos_a - ym * sin_a
        ry = xm * sin_a + ym * cos_a
        cam_dist = max(1400.0, diag_mm * 2.4)
        depth_y = ry * cos_e - z_eff * sin_e
        persp = cam_dist / max(300.0, cam_dist + depth_y * 0.45)
        sx = cx_s + (rx * px_per_mm) * persp
        sy = cy_s + ((ry * sin_e - z_eff * cos_e) * px_per_mm) * persp
        return (sx, sy)

    def _paint_3d_scene(
        self,
        painter: QPainter,
        view_w: int,
        view_h: int,
        high_quality: bool = True,
        transparent_export: bool = False,
        show_overlays: bool = True,
    ) -> None:
        # Resolve backdrop colors
        bd_top, bd_bot = (22, 32, 50), (11, 18, 32)
        for bid, _, c_top, c_bot in BACKDROP_PRESETS:
            if bid == self.backdrop_id:
                bd_top, bd_bot = c_top, c_bot
                break

        if not transparent_export:
            grad = QLinearGradient(0, 0, 0, view_h)
            grad.setColorAt(0.0, QColor(*bd_top))
            grad.setColorAt(1.0, QColor(*bd_bot))
            painter.fillRect(0, 0, view_w, view_h, grad)
            if self.backdrop_id == "transparent":
                # Subtle checkerboard indicator on screen so user sees transparent export mode
                chk_c = QColor(203, 213, 225, 110)
                tile = 18
                for cy in range(0, view_h, tile):
                    for cx in range((cy // tile % 2) * tile, view_w, tile * 2):
                        painter.fillRect(cx, cy, tile, tile, chk_c)

        if self._doc is None or not self._doc.paths:
            painter.setPen(QColor("#64748b" if bd_top[0] > 180 else "#94a3b8"))
            painter.setFont(QFont("Helvetica Neue", 13, QFont.Weight.Bold))
            painter.drawText(
                QRectF(0, 0, view_w, view_h),
                Qt.AlignmentFlag.AlignCenter,
                "Import or trace artwork first to view the 3D CAM Model.",
            )
            return

        if self._model_dirty or self._z_top_mm is None:
            self._rebuild_3d_heightmap()
        if self._z_top_mm is None:
            return

        z_top = self._z_top_mm
        grid_h, grid_w = z_top.shape
        wood = self._resolve_active_wood()
        finish = self._resolve_active_finish()
        eng_fill_rgb = self._resolve_engrave_rgb(wood)
        grain = self._grain_field if self._grain_field is not None else np.zeros((grid_h, grid_w), dtype=np.float32)
        eng_alpha = self._engrave_mask if self._engrave_mask is not None else np.zeros((grid_h, grid_w), dtype=np.float32)

        # Dynamic key light from upper-left of camera + spatially varying softbox reflection for varnish sheen!
        az_rad = math.radians(self.azimuth_deg)
        el_rad = math.radians(self.elevation_deg)
        lx_cam, ly_cam, lz_cam = -0.46, -0.50, 0.73
        lx = lx_cam * math.cos(-az_rad) - ly_cam * math.sin(-az_rad)
        ly = lx_cam * math.sin(-az_rad) + ly_cam * math.cos(-az_rad)
        lz = lz_cam

        # Perturb surface normals slightly by wood fiber grain for realistic oil/varnish chatoyancy
        nx_base = self._nx if self._nx is not None else np.zeros_like(z_top)
        ny_base = self._ny if self._ny is not None else np.zeros_like(z_top)
        nz_base = self._nz if self._nz is not None else np.ones_like(z_top)
        fiber_pert = (grain - 0.5) * finish.fiber_shimmer
        nx = nx_base + fiber_pert
        ny = ny_base + fiber_pert * 0.35
        nz = nz_base
        inv_n = 1.0 / (np.sqrt(nx * nx + ny * ny + nz * nz) + 1e-6)
        nx *= inv_n
        ny *= inv_n
        nz *= inv_n

        ndotl = np.clip(nx * lx + ny * ly + nz * lz, 0.0, 1.0)
        shade_top = 0.40 + 0.66 * ndotl
        depth_ao = np.clip(1.0 - 0.19 * eng_alpha, 0.72, 1.0)
        shade_top *= depth_ao

        # Spatially varying view + studio softbox half-vector H(x, y) so flat varnished wood shows a realistic gliding sheen!
        ux = np.linspace(-0.55, 0.55, grid_w, dtype=np.float32)[None, :]
        uy = np.linspace(-0.55, 0.55, grid_h, dtype=np.float32)[:, None]
        vx_cam = -ux * 0.65
        vy_cam = -uy * 0.65 - math.cos(el_rad) * 0.55
        vz_cam = math.sin(el_rad) * 0.85 + 0.35
        vx = vx_cam * math.cos(-az_rad) - vy_cam * math.sin(-az_rad)
        vy = vx_cam * math.sin(-az_rad) + vy_cam * math.cos(-az_rad)
        vz = vz_cam
        hx = lx + vx
        hy = ly + vy
        hz = lz + vz
        inv_h = 1.0 / (np.sqrt(hx * hx + hy * hy + hz * hz) + 1e-6)
        ndoth = np.clip((nx * hx + ny * hy + nz * hz) * inv_h, 0.0, 1.0)

        # Apply Wood Finish / Clay Matte / Bit-Accuracy Rest-Material Shading
        tone_m = np.array(finish.tone_rgb_mul, dtype=np.float32)
        if finish.finish_id == "clay_matte":
            base_c = np.array([202.0, 208.0, 216.0], dtype=np.float32)
            dark_c = np.array([178.0, 185.0, 194.0], dtype=np.float32)
            carved_c = np.array([152.0, 162.0, 175.0], dtype=np.float32)
            side_override = np.array([168.0, 176.0, 186.0], dtype=np.float32)
        else:
            base_c = np.clip(np.array(wood.base_rgb, dtype=np.float32) * tone_m, 0.0, 255.0)
            dark_c = np.clip(np.array(wood.grain_dark_rgb, dtype=np.float32) * (tone_m * 0.90), 0.0, 255.0)
            carved_c = np.clip(np.array(wood.carved_floor_rgb, dtype=np.float32) * tone_m, 0.0, 255.0)
            side_override = None

        g_mix = np.clip(grain * (wood.grain_strength * finish.grain_contrast_mul), 0.0, 0.65)[..., None]
        wood_tex = base_c * (1.0 - g_mix) + dark_c * g_mix

        coat_spec = np.zeros((grid_h, grid_w, 1), dtype=np.float32)
        if finish.spec_strength > 0.1:
            sharp_lobe = np.power(ndoth, finish.shininess) * finish.spec_strength
            broad_sheen = np.power(ndoth, max(2.5, finish.shininess * 0.22)) * finish.coat_sheen_strength
            coat_spec = (sharp_lobe + broad_sheen)[..., None]

        coat_tint = np.array([255.0, 246.0, 228.0], dtype=np.float32) * (1.0 / 255.0)

        if eng_fill_rgb is None or finish.finish_id == "clay_matte":
            carve_tex = carved_c * (1.0 - g_mix * 1.15) + dark_c * (g_mix * 1.15)
            mixed_base = (wood_tex * (1.0 - eng_alpha[..., None]) + carve_tex * eng_alpha[..., None]) * shade_top[..., None]
            top_rgb = np.clip(mixed_base + coat_spec * coat_tint, 0.0, 255.0).astype(np.uint8)
        else:
            fill_arr = np.array(eng_fill_rgb, dtype=np.float32)
            infill_spec = np.power(ndoth, 16.0)[..., None] * (55.0 if self.engrave_fill_id == "gold" else 24.0)
            carve_shaded = fill_arr * shade_top[..., None] + infill_spec
            wood_shaded = wood_tex * shade_top[..., None] + coat_spec * coat_tint
            ea3 = eng_alpha[..., None]
            top_rgb = np.clip(wood_shaded * (1.0 - ea3) + carve_shaded * ea3, 0.0, 255.0).astype(np.uint8)

        # PhysCAD-style Cyan-Blue Rest-Material / Uncut Wood Overlay when 'bit_accuracy' finish is selected!
        if finish.finish_id == "bit_accuracy" and self._rest_material_mask is not None:
            rm = np.clip(self._rest_material_mask[..., None], 0.0, 1.0)
            blue_rest = np.array([14.0, 165.0, 233.0], dtype=np.float32) * np.clip(shade_top[..., None] * 1.15, 0.55, 1.15)
            top_rgb = np.clip(top_rgb.astype(np.float32) * (1.0 - 0.82 * rm) + blue_rest * (0.82 * rm), 0.0, 255.0).astype(np.uint8)

        # Compose Side-Wall RGB texture (varnished/oiled end-grain & side walls!)
        wnx = self._wall_nx if self._wall_nx is not None else np.zeros_like(z_top)
        wny = self._wall_ny if self._wall_ny is not None else np.zeros_like(z_top)
        wall_ndotl = np.clip(wnx * lx + wny * ly + 0.25 * lz, 0.0, 1.0)
        wall_spec = np.power(wall_ndotl, max(4.0, finish.shininess * 0.45))[..., None] * (finish.spec_strength * 0.38)
        wall_shade = 0.34 + 0.68 * wall_ndotl
        side_c = side_override if side_override is not None else np.clip(np.array(wood.side_wall_rgb, dtype=np.float32) * tone_m, 0.0, 255.0)
        wall_rgb = np.clip(
            (side_c * (1.0 - g_mix * 0.8) + dark_c * (g_mix * 0.8)) * wall_shade[..., None] + wall_spec * coat_tint,
            0.0,
            255.0,
        ).astype(np.uint8)

        # Render onto C++ uint8 BGR (+ Alpha for transparent PNG export) canvas via monotone Z-stack
        scale_div = 1 if high_quality else 2
        rw = max(160, view_w // scale_div)
        rh = max(140, view_h // scale_div)
        pan_sc = rw / max(1.0, float(view_w))

        any_solid_u8 = (~np.isnan(z_top)).astype(np.uint8) * 255
        shadow_blur = cv2.GaussianBlur(any_solid_u8, (21, 21), 7.5)
        m_z0 = self._build_projection_matrix(rw, rh, grid_w, grid_h, 0.0, pan_scale=pan_sc)
        warped_shadow = cv2.warpPerspective(shadow_blur, m_z0, (rw, rh), flags=cv2.INTER_LINEAR)

        if transparent_export:
            canvas_bgr = np.zeros((rh, rw, 3), dtype=np.uint8)
            alpha_acc = (warped_shadow.astype(np.uint16) * 110 >> 8).astype(np.uint8)  # soft drop shadow alpha
        else:
            yy_grad = np.linspace(0.0, 1.0, rh, dtype=np.float32)[:, None]
            bg_t_bgr = np.array([bd_top[2], bd_top[1], bd_top[0]], dtype=np.float32)
            bg_b_bgr = np.array([bd_bot[2], bd_bot[1], bd_bot[0]], dtype=np.float32)
            grad_col = (bg_t_bgr * (1.0 - yy_grad) + bg_b_bgr * yy_grad).astype(np.uint8)[:, None, :]
            canvas_bgr = np.broadcast_to(grad_col, (rh, rw, 3)).copy()
            if self.backdrop_id == "transparent":
                # Composite checkerboard directly into canvas_bgr when viewing transparent mode interactively
                tile = max(6, 18 // scale_div)
                gy_idx = (np.arange(rh) // tile)[:, None]
                gx_idx = (np.arange(rw) // tile)[None, :]
                chk_mask = ((gy_idx + gx_idx) % 2) == 1
                canvas_bgr[chk_mask] = np.array([232, 224, 214], dtype=np.uint8)
            sh_strength = 95 if bd_top[0] > 180 else 128
            sh_keep = 255 - ((warped_shadow.astype(np.uint16) * sh_strength) >> 8).astype(np.uint8)
            canvas_bgr = ((canvas_bgr.astype(np.uint16) * sh_keep[..., None]) >> 8).astype(np.uint8)
            alpha_acc = np.full((rh, rw), 255, dtype=np.uint8)

        # Convert RGB -> BGR once outside the slice loop
        top_bgr_src = top_rgb[..., ::-1].copy()
        wall_bgr_src = wall_rgb[..., ::-1].copy()

        st_th = self._stock_thick_mm
        tab_h = self._tab_height_mm
        eng_d = self._engrave_depth_mm
        eng_floor_z = max(0.2, st_th - eng_d)

        p_bot = self._project_3d_point_mm(self._board_w_mm * 0.5, self._board_h_mm * 0.5, 0.0, rw, rh)
        p_top = self._project_3d_point_mm(self._board_w_mm * 0.5, self._board_h_mm * 0.5, st_th, rw, rh)
        z_screen_px = math.hypot(p_top[0] - p_bot[0], p_top[1] - p_bot[1])
        max_slices = 28 if high_quality else 11
        num_slices = max(6, min(max_slices, int(math.ceil(z_screen_px * 0.95)) + 3))

        has_tabs = bool(self._tabs_mm) and tab_h > 0.05
        main_body_u8 = ((~np.isnan(z_top)) & (z_top > tab_h + 0.15)).astype(np.uint8) * 255 if has_tabs else any_solid_u8
        uncarved_u8 = ((~np.isnan(z_top)) & (z_top >= st_th - 0.12)).astype(np.uint8) * 255

        base_levels = list(np.linspace(0.0, st_th, num_slices))
        if has_tabs and 0.1 < tab_h < st_th - 0.1:
            base_levels.append(tab_h)
        if 0.25 < eng_floor_z < st_th - 0.25:
            base_levels.append(eng_floor_z)
        z_levels = sorted(set(round(float(z), 3) for z in base_levels))

        for s_i, z_lvl in enumerate(z_levels):
            is_last = (s_i == len(z_levels) - 1)
            is_tab_cap = has_tabs and abs(z_lvl - tab_h) < 0.02
            is_eng_floor = abs(z_lvl - eng_floor_z) < 0.02 and not is_last

            if is_last:
                src_bgr = top_bgr_src
                mask_u8 = uncarved_u8 if eng_d >= 0.8 else main_body_u8
            elif is_eng_floor:
                src_bgr = top_bgr_src
                mask_u8 = main_body_u8
            elif is_tab_cap:
                src_bgr = top_bgr_src
                mask_u8 = any_solid_u8
            elif z_lvl < tab_h:
                src_bgr = wall_bgr_src
                mask_u8 = any_solid_u8
            elif z_lvl > eng_floor_z:
                src_bgr = wall_bgr_src
                mask_u8 = uncarved_u8
            else:
                src_bgr = wall_bgr_src
                mask_u8 = main_body_u8

            m_zk = self._build_projection_matrix(rw, rh, grid_w, grid_h, z_lvl, pan_scale=pan_sc)
            warped_bgr = cv2.warpPerspective(src_bgr, m_zk, (rw, rh), flags=cv2.INTER_LINEAR)
            warped_mask = cv2.warpPerspective(mask_u8, m_zk, (rw, rh), flags=cv2.INTER_LINEAR)

            if is_last or is_eng_floor:
                a16 = warped_mask.astype(np.uint16)[..., None]
                canvas_bgr = ((warped_bgr.astype(np.uint16) * a16 + canvas_bgr.astype(np.uint16) * (255 - a16)) >> 8).astype(np.uint8)
                if transparent_export:
                    alpha_acc = np.maximum(alpha_acc, warped_mask)
            else:
                solid_hit = (warped_mask > 110).astype(np.uint8) * 255
                cv2.copyTo(warped_bgr, solid_hit, canvas_bgr)
                if transparent_export:
                    alpha_acc = np.maximum(alpha_acc, solid_hit)

        if transparent_export:
            bgra_out = np.dstack([canvas_bgr, alpha_acc])
            qimg = QImage(bgra_out.data, rw, rh, rw * 4, QImage.Format.Format_ARGB32).copy()
        else:
            rgb_out = cv2.cvtColor(canvas_bgr, cv2.COLOR_BGR2RGB)
            qimg = QImage(rgb_out.data, rw, rh, rw * 3, QImage.Format.Format_RGB888).copy()
        painter.drawImage(QRectF(0, 0, view_w, view_h), qimg)

        if self.show_clamps_and_datum and not transparent_export:
            self._draw_clamps_and_datum_3d(painter, view_w, view_h)

        if self.show_toolpaths and self._cam_job is not None:
            self._draw_3d_toolpaths(painter, view_w, view_h)

        if show_overlays and not transparent_export:
            self._draw_3d_depth_ruler(painter, view_w, view_h)
            self._draw_hud_overlay(painter, view_w, view_h, f"{wood.name} · {finish.name}")

    def _draw_clamps_and_datum_3d(self, painter: QPainter, view_w: int, view_h: int) -> None:
        """Draw PhysCAD-inspired 3D Hold-Down Clamps, G54 (0,0,Z0) Touch-Off Target, and Do-Not-Flip Orientation Arrow."""
        st_th = self._stock_thick_mm
        cw = self._board_w_mm
        ch = self._board_h_mm

        # Dashed Stock Blank Top Perimeter Wireframe
        stk_w = max(cw, float(getattr(self._doc, "stock_width_mm", 0.0) or cw)) if self._doc else cw
        stk_h = max(ch, float(getattr(self._doc, "stock_height_mm", 0.0) or ch)) if self._doc else ch
        mx = max(0.0, (stk_w - cw) * 0.5)
        my = max(0.0, (stk_h - ch) * 0.5)
        stk_corners = [(-mx, -my), (cw + mx, -my), (cw + mx, ch + my), (-mx, ch + my)]
        stk_poly = QPolygonF([QPointF(*self._project_3d_point_mm(x, y, st_th, view_w, view_h)) for x, y in stk_corners])
        painter.setPen(QPen(QColor(148, 163, 184, 175), 1.5, Qt.PenStyle.DashLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolygon(stk_poly)

        # 1. Draw 4 Hold-Down Router Clamps (Green = Safe >= 15 mm, Red = Collision Warning < 15 mm!)
        z_jaw = st_th + 4.0
        for cz in self._clamp_zones_mm:
            risk = bool(cz.get("collision_risk", False))
            jaw_pts = [
                self._project_3d_point_mm(cz["x0"], cz["y0"], z_jaw, view_w, view_h),
                self._project_3d_point_mm(cz["x1"], cz["y0"], z_jaw, view_w, view_h),
                self._project_3d_point_mm(cz["x1"], cz["y1"], z_jaw, view_w, view_h),
                self._project_3d_point_mm(cz["x0"], cz["y1"], z_jaw, view_w, view_h),
            ]
            poly = QPolygonF([QPointF(px, py) for px, py in jaw_pts])
            painter.setPen(QPen(QColor("#ef4444" if risk else "#10b981"), 2.2))
            painter.setBrush(QColor(239, 68, 68, 175) if risk else QColor(16, 185, 129, 145))
            painter.drawPolygon(poly)

        # 2. Draw Green G54 (X0, Y0, Z0) Touch-Off Origin Datum at Front-Left Corner (-mx, ch + my, st_th)
        gx, gy = -mx, ch + my
        p_orig = self._project_3d_point_mm(gx, gy, st_th, view_w, view_h)
        p_xax = self._project_3d_point_mm(gx + 85.0, gy, st_th, view_w, view_h)
        p_yax = self._project_3d_point_mm(gx, gy - 85.0, st_th, view_w, view_h)

        painter.setPen(QPen(QColor("#ef4444"), 2.6))
        painter.drawLine(QPointF(*p_orig), QPointF(*p_xax))
        painter.setPen(QPen(QColor("#22c55e"), 2.6))
        painter.drawLine(QPointF(*p_orig), QPointF(*p_yax))

        painter.setPen(QPen(QColor("#ffffff"), 2.0))
        painter.setBrush(QColor("#10b981"))
        painter.drawEllipse(QPointF(*p_orig), 7.5, 7.5)

        lbl_g54 = "G54 (X0, Y0, Z0)"
        painter.setFont(QFont("Helvetica Neue", 9, QFont.Weight.Bold))
        tw_g = painter.fontMetrics().horizontalAdvance(lbl_g54) + 14
        g_box = QRectF(p_orig[0] + 10, p_orig[1] + 4, tw_g, 20)
        painter.setPen(QPen(QColor("#10b981"), 1.2))
        painter.setBrush(QColor(6, 78, 59, 225))
        painter.drawRoundedRect(g_box, 4, 4)
        painter.setPen(QColor("#ecfdf5"))
        painter.drawText(g_box, Qt.AlignmentFlag.AlignCenter, lbl_g54)

        # 3. Draw Front-Edge Orientation Callout ("FRONT EDGE · DO NOT FLIP FOR OP 2")
        p_front_mid = self._project_3d_point_mm(cw * 0.5, ch + my + 18.0, 0.0, view_w, view_h)
        orient_txt = "⬆ GRAIN / TOP · FRONT EDGE — DO NOT ROTATE OR FLIP FOR OP 2"
        painter.setFont(QFont("Helvetica Neue", 9, QFont.Weight.Bold))
        tw_o = painter.fontMetrics().horizontalAdvance(orient_txt) + 18
        o_box = QRectF(p_front_mid[0] - tw_o * 0.5, min(view_h - 68.0, p_front_mid[1]), tw_o, 21)
        painter.setPen(QPen(QColor("#f59e0b"), 1.1))
        painter.setBrush(QColor(15, 23, 42, 220))
        painter.drawRoundedRect(o_box, 5, 5)
        painter.setPen(QColor("#fde68a"))
        painter.drawText(o_box, Qt.AlignmentFlag.AlignCenter, orient_txt)

    def _draw_3d_toolpaths(self, painter: QPainter, view_w: int, view_h: int) -> None:
        if self._cam_job is None:
            return
        st_th = self._stock_thick_mm
        z_ref = getattr(self._cam_job.machine_profile, "z_zero_reference", "stock_top")

        op_colors = [QColor("#38bdf8"), QColor("#34d399"), QColor("#fbbf24"), QColor("#c084fc")]
        rapid_pen = QPen(QColor(248, 113, 113, 120), 1.0, Qt.PenStyle.DashLine)

        for op_i, op_tp in enumerate(self._cam_job.operations):
            cut_pen = QPen(op_colors[op_i % len(op_colors)], 1.35)
            cut_path = QPainterPath()
            rapid_path = QPainterPath()
            prev_sx, prev_sy = None, None
            moves = op_tp.moves
            step = max(1, len(moves) // 2500)  # Cap segments for instant 60 FPS drawing
            for m in moves[::step]:
                # Convert G-code Z into board height [0..st_th]
                z_board = m.z if z_ref == "spoilboard" else (st_th + m.z)
                sx, sy = self._project_3d_point_mm(m.x, m.y, z_board, view_w, view_h)
                if prev_sx is not None and prev_sy is not None:
                    if m.move_type == "G0":
                        rapid_path.moveTo(prev_sx, prev_sy)
                        rapid_path.lineTo(sx, sy)
                    else:
                        cut_path.moveTo(prev_sx, prev_sy)
                        cut_path.lineTo(sx, sy)
                prev_sx, prev_sy = sx, sy
            painter.setPen(rapid_pen)
            painter.drawPath(rapid_path)
            painter.setPen(cut_pen)
            painter.drawPath(cut_path)

    def _draw_3d_depth_ruler(self, painter: QPainter, view_w: int, view_h: int) -> None:
        """Draw a crisp 3D vertical Z-depth ruler next to the lower-left stock corner."""
        x_ref = -18.0
        y_ref = self._board_h_mm
        p0 = self._project_3d_point_mm(x_ref, y_ref, 0.0, view_w, view_h)
        pt = self._project_3d_point_mm(x_ref, y_ref, self._stock_thick_mm, view_w, view_h)

        pen = QPen(QColor("#38bdf8"), 2.0)
        painter.setPen(pen)
        painter.drawLine(QPoint(int(p0[0]), int(p0[1])), QPoint(int(pt[0]), int(pt[1])))
        # End ticks
        for px, py in (p0, pt):
            painter.drawLine(int(px - 5), int(py), int(px + 5), int(py))

        mx = 0.5 * (p0[0] + pt[0]) - 8.0
        my = 0.5 * (p0[1] + pt[1])
        cm_val = self._stock_thick_mm / 10.0
        lbl = f"Z = {self._stock_thick_mm:.1f} mm ({cm_val:.2f} cm)"
        painter.setFont(QFont("Helvetica Neue", 10, QFont.Weight.Bold))
        fm = painter.fontMetrics()
        tw = fm.horizontalAdvance(lbl) + 12
        th = fm.height() + 6
        box = QRectF(max(8.0, mx - tw), my - th * 0.5, tw, th)
        painter.setPen(QPen(QColor("#0284c7"), 1.0))
        painter.setBrush(QColor(15, 23, 42, 215))
        painter.drawRoundedRect(box, 5, 5)
        painter.setPen(QColor("#e0f2fe"))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, lbl)

    def _draw_hud_overlay(self, painter: QPainter, view_w: int, view_h: int, wood_name: str) -> None:
        st_cm = self._stock_thick_mm / 10.0
        eng_cm = self._engrave_depth_mm / 10.0
        mode_txt = "Pocket Clear" if self._engrave_mode in ("engrave_pocket", "pocket_clearing") else "V-Groove Outline"
        scale_txt = "" if abs(self.depth_scale_factor - 1.0) < 0.05 else f" · {self.depth_scale_factor:g}× Z-Boost"
        stage_lbl = next((sn for sid, sn in SIM_STAGE_PRESETS if sid == self.sim_stage), "Final Part")
        stage_suffix = "" if self.sim_stage == "final" else f" · [{stage_lbl}]"
        hud_line1 = (
            f"3D CAM Preview · Board Depth: {self._stock_thick_mm:.1f} mm ({st_cm:.2f} cm) · "
            f"Engrave ({mode_txt}): -{self._engrave_depth_mm:.2f} mm ({eng_cm:.2f} cm){scale_txt}{stage_suffix}"
        )
        extras: list[str] = []
        if self.finish_preset_id == "bit_accuracy":
            extras.append(f"Blue Rest-Material: {self._uncut_corner_count} sharp corners (< Ø{self._inner_tool_diam_mm:g}mm)")
        if self.show_clamps_and_datum:
            cl_stat = "⚠️ COLLISION <15mm" if self._min_clamp_clearance_mm < 15.0 else f"✓ Clamps Safe ({self._min_clamp_clearance_mm:.1f}mm)"
            extras.append(cl_stat)
        extra_str = (" · " + " · ".join(extras)) if extras else " · Trackpad: 2-Finger Orbit / Pinch Zoom · F: Focus"
        hud_line2 = f"Material: {wood_name}{extra_str}"

        bold_font = QFont("Helvetica Neue", 10, QFont.Weight.Bold)
        reg_font = QFont("Helvetica Neue", 10)
        painter.setFont(bold_font)
        fm_bold = painter.fontMetrics()
        painter.setFont(reg_font)
        fm_reg = painter.fontMetrics()
        w_box = min(view_w - 24, max(fm_bold.horizontalAdvance(hud_line1), fm_reg.horizontalAdvance(hud_line2)) + 32)
        h_box = 42
        rect = QRectF(12, view_h - h_box - 10, w_box, h_box)

        painter.setPen(QPen(QColor(148, 163, 184, 70), 1.0))
        painter.setBrush(QColor(15, 23, 42, 215))
        painter.drawRoundedRect(rect, 8, 8)

        painter.setPen(QColor("#f8fafc"))
        painter.setFont(bold_font)
        painter.drawText(QRectF(22, view_h - h_box - 6, w_box - 24, 18), Qt.AlignmentFlag.AlignVCenter, hud_line1)

        painter.setPen(QColor("#94a3b8"))
        painter.setFont(reg_font)
        painter.drawText(QRectF(22, view_h - h_box + 13, w_box - 24, 18), Qt.AlignmentFlag.AlignVCenter, hud_line2)

    # ------------------------------------------------------------------
    # Qt Events (Interactive 60 FPS Drag + Crisp Release Redraw)
    # ------------------------------------------------------------------
    def _trigger_hq_redraw(self) -> None:
        self._is_dragging = False
        self._render_dirty = True
        self.update()

    def paintEvent(self, event) -> None:  # noqa: ANN001
        w, h = max(1, self.width()), max(1, self.height())
        dpr = max(1.0, self.devicePixelRatioF())
        pw, ph = int(round(w * dpr)), int(round(h * dpr))

        if (
            self._render_dirty
            or self._model_dirty
            or self._cached_frame is None
            or self._cached_frame.width() != pw
            or self._cached_frame.height() != ph
        ):
            img = QImage(pw, ph, QImage.Format.Format_ARGB32_Premultiplied)
            img.setDevicePixelRatio(dpr)
            ip = QPainter(img)
            ip.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            ip.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            self._paint_3d_scene(ip, w, h, high_quality=not self._is_dragging)
            ip.end()
            self._cached_frame = img
            self._render_dirty = False

        p = QPainter(self)
        if self._cached_frame is not None:
            p.drawImage(0, 0, self._cached_frame)
        p.end()

    def resizeEvent(self, event) -> None:  # noqa: ANN001
        super().resizeEvent(event)
        self._render_dirty = True

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._last_mouse_pos = event.position().toPoint()
        self._drag_button = event.button()
        self._is_dragging = True
        self.setCursor(Qt.CursorShape.ClosedHandCursor)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._last_mouse_pos is None or not (event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.RightButton | Qt.MouseButton.MiddleButton)):
            return
        cur = event.position().toPoint()
        dx = cur.x() - self._last_mouse_pos.x()
        dy = cur.y() - self._last_mouse_pos.y()
        self._last_mouse_pos = cur

        is_pan = (
            self._drag_button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton)
            or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        )
        if is_pan:
            self.pan_x_px += dx
            self.pan_y_px += dy
        else:
            self.azimuth_deg = (self.azimuth_deg + dx * 0.45) % 360.0
            self.elevation_deg = max(8.0, min(89.5, self.elevation_deg + dy * 0.38))

        self._is_dragging = True
        self._render_dirty = True
        self._hq_timer.start(110)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._last_mouse_pos = None
        self.unsetCursor()
        self._hq_timer.start(30)

    def event(self, ev: QEvent) -> bool:
        if ev.type() == QEvent.Type.NativeGesture and isinstance(ev, QNativeGestureEvent):
            if ev.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
                factor = max(0.5, min(2.0, 1.0 + float(ev.value())))
                self.zoom_factor = max(0.35, min(6.0, self.zoom_factor * factor))
                self._is_dragging = True
                self._render_dirty = True
                self._hq_timer.start(100)
                self.update()
                ev.accept()
                return True
        return super().event(ev)

    def wheelEvent(self, event: QWheelEvent) -> None:
        # PhysCAD-style MacBook Trackpad auto-detection:
        # 2-finger trackpad swipe -> smooth 3D orbit (or Shift+2-finger -> pan); Ctrl/pinch or mouse wheel -> zoom!
        px_delta = event.pixelDelta()
        has_ctrl = bool(event.modifiers() & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.MetaModifier))
        has_shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        if not px_delta.isNull() and not has_ctrl and event.phase() != Qt.ScrollPhase.NoScrollPhase:
            if has_shift:
                self.pan_x_px += px_delta.x()
                self.pan_y_px += px_delta.y()
            else:
                self.azimuth_deg = (self.azimuth_deg - px_delta.x() * 0.35) % 360.0
                self.elevation_deg = max(8.0, min(89.5, self.elevation_deg - px_delta.y() * 0.30))
            self._is_dragging = True
            self._render_dirty = True
            self._hq_timer.start(110)
            self.update()
            event.accept()
            return

        delta = event.angleDelta().y()
        if delta == 0:
            return
        factor = 1.12 if delta > 0 else (1.0 / 1.12)
        self.zoom_factor = max(0.35, min(6.0, self.zoom_factor * factor))
        self._is_dragging = True
        self._render_dirty = True
        self._hq_timer.start(100)
        self.update()
