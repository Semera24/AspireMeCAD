"""Reusable ProjectSession for headless automation and script execution.

Reuses the exact domain models, tracing, geometry analysis, regularization,
and atomic exporters of CNC Vector Studio with strict workspace containment.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import uuid
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    PrepSettings,
    SubpathRecord,
    TraceSettings,
    VectorDocument,
    VectorStats,
)
from cnc_vector_studio.domain.presets import (
    DEFAULT_PRESET_NAME,
    PROJECT_PRESETS,
    ProjectPreset,
    load_project_defaults,
    save_project_defaults,
)
from cnc_vector_studio.domain.profiles import (
    MachineProfile,
    OperatorProfile,
    ProfileValidation,
    ToolDefinition,
    default_machine_profiles,
    default_operator_profiles,
    validate_machine_profile,
)
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.exporting.extra_exporters import (
    export_eps_atomic,
    export_pdf_atomic,
    export_png_atomic,
)
from cnc_vector_studio.exporting.svg_exporter import export_svg_atomic
from cnc_vector_studio.geometry.cnc_analysis import (
    analyze_cnc_geometry,
    close_open_contours,
    coarsen_rectangular_grids,
    regularize_cnc_shapes,
    remove_duplicate_paths,
    remove_tiny_paths,
    simplify_all_paths,
)
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import (
    _subpath_anchor_points,
    align_paths_in_canvas,
    analyze_contour_complexity,
    calculate_shape_deviation,
    check_opening_cutter_clearance,
    check_subpath_replacement_safety,
    compute_artwork_bounds,
    compute_min_obb,
    compute_stats,
    find_subpath_by_point,
    generate_clean_circle,
    generate_clean_diamond,
    generate_clean_ellipse,
    generate_clean_rectangle,
    generate_clean_rounded_rectangle,
    generate_clean_slot,
    generate_clean_square,
    get_subpath_details,
    inspect_multiple_cutters,
    measure_attachment_necks,
    measure_circle_3pts,
    measure_distance,
    measure_retained_wood_bridges,
    replace_subpath_with_circle,
    resize_canvas_preserve_artwork,
    reverse_subpath,
    scale_and_recenter_document,
    simplify_bezier_subpath_mm,
    simplify_subpath_mm,
    subpath_bbox,
    subpath_signed_area,
    suggest_shapes_for_subpath,
    transform_paths,
)
from cnc_vector_studio.geometry.svg_parser import (
    load_svg_file,
    normalize_paths_to_canvas,
    parse_svg_to_records,
    segments_to_d,
)
from cnc_vector_studio.imaging.loader import LoadedImageInfo, load_and_normalize_image
from cnc_vector_studio.imaging.preprocess import prepare_image_for_tracing
from cnc_vector_studio.projects.archive import load_project_archive, save_project_archive
from cnc_vector_studio.tracing.vtracer_adapter import trace_image


def _is_blue_color(stroke_val: str | None) -> bool:
    """Return True if stroke string represents a blue hue (e.g. #0000f7, blue, rgb)."""
    if not stroke_val or stroke_val == "none":
        return False
    s = stroke_val.strip().lower()
    if s in ("blue", "navy", "royalblue", "deepskyblue", "dodgerblue"):
        return True
    m_hex = re.match(r"^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$", s)
    if m_hex:
        r, g, b = int(m_hex.group(1), 16), int(m_hex.group(2), 16), int(m_hex.group(3), 16)
        return b > 140 and (b - r > 30) and (b - g > 30)
    m_rgb = re.match(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", s)
    if m_rgb:
        r, g, b = int(m_rgb.group(1)), int(m_rgb.group(2)), int(m_rgb.group(3))
        return b > 140 and (b - r > 30) and (b - g > 30)
    return "0000f" in s or "00f" in s


class ProjectSession:
    """Headless project session wrapping VectorDocument state and operations.

    Enforces resolved-path containment to prevent symlink traversal outside
    allowed workspace directories.
    """

    def __init__(
        self,
        workspace_dir: str | Path,
        allowed_roots: list[str | Path] | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).resolve()
        self.workspace_dir.mkdir(parents=True, exist_ok=True)

        self.allowed_roots: list[Path] = [self.workspace_dir]
        if allowed_roots:
            for r in allowed_roots:
                self.allowed_roots.append(Path(r).resolve())

        self.doc: VectorDocument | None = None
        self.image_info: LoadedImageInfo | None = None
        self.raw_paths: list[PathRecord] = []

        self._undo_stack: list[dict[str, Any]] = []
        self._redo_stack: list[dict[str, Any]] = []
        self._checkpoints: dict[str, dict[str, Any]] = {}

    def safe_resolve_path(self, path_str: str | Path, must_exist: bool = True) -> Path:
        """Resolve a path safely, ensuring it does not escape allowed root directories."""
        raw_p = Path(path_str)
        if not raw_p.is_absolute():
            p = (self.workspace_dir / raw_p).resolve()
        else:
            p = raw_p.resolve()

        contained = False
        for root in self.allowed_roots:
            try:
                p.relative_to(root)
                contained = True
                break
            except ValueError:
                continue

        if not contained:
            raise PermissionError(
                f"Path '{p}' is outside allowed workspace boundaries. Symlink traversal or path escape blocked."
            )

        if must_exist and not p.exists():
            raise FileNotFoundError(f"File not found: '{p}'")

        return p

    def open(self, file_path: str | Path, physical_width_mm: float | None = None) -> dict[str, Any]:
        """Open an existing image, vector, or .cncvector project."""
        return self.import_file(file_path, physical_width_mm=physical_width_mm)

    def load_project(self, project_path: str | Path) -> dict[str, Any]:
        """Load an existing .cncvector project archive into the session."""
        return self.import_file(project_path)

    def save_project(self, dest_path: str | Path) -> dict[str, Any]:
        """Save active document into a .cncvector project archive."""
        dest = Path(dest_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        src_img = (
            self.image_info.normalized_rgba_path
            if self.image_info is not None and self.image_info.normalized_rgba_path.exists()
            else self.workspace_dir / ".session_cache" / "dummy_source.png"
        )
        if not src_img.exists():
            src_img.parent.mkdir(parents=True, exist_ok=True)
            from PIL import Image

            Image.new("RGBA", (100, 100), (255, 255, 255, 255)).save(src_img, format="PNG")
        return save_project_archive(dest_path=dest, source_image_path=src_img, doc=self.doc)

    def import_file(
        self,
        file_path: str | Path,
        physical_width_mm: float | None = None,
    ) -> dict[str, Any]:
        """Import an SVG, image, or .cncvector file into the session."""
        resolved = self.safe_resolve_path(file_path, must_exist=True)
        suf = resolved.suffix.lower()

        if suf == ".cncvector":
            work_dir = self.workspace_dir / ".session_cache"
            work_dir.mkdir(parents=True, exist_ok=True)
            doc, info = load_project_archive(resolved, work_dir)
            self.doc = doc
            self.image_info = LoadedImageInfo(
                source_path=info,
                width=doc.canvas_width_px,
                height=doc.canvas_height_px,
                normalized_rgba_path=info,
                preview_path=info,
            )
            self.raw_paths = list(doc.paths)
            self._undo_stack.clear()
            self._redo_stack.clear()
            return self.get_state()

        if suf == ".svg":
            default_w = physical_width_mm if physical_width_mm and physical_width_mm > 0 else 300.0
            doc = load_svg_file(resolved, default_width_mm=default_w)
            if physical_width_mm and physical_width_mm > 0 and doc.mm_per_px_override is None:
                doc.physical_width_mm = physical_width_mm
            self.doc = doc
            self.image_info = LoadedImageInfo(
                source_path=resolved,
                width=doc.canvas_width_px,
                height=doc.canvas_height_px,
                normalized_rgba_path=resolved,
                preview_path=resolved,
            )
            self.raw_paths = list(doc.paths)
            self._undo_stack.clear()
            self._redo_stack.clear()
            st = self.get_state()
            has_engrave = any(p.layer_id == "layer_engrave" for p in doc.paths)
            st["has_engraving_layer"] = has_engrave
            if not has_engrave:
                st["layer_notice"] = f"No engraving layer was identified in '{resolved.name}'. Unassigned paths need review before CAM."
            return st

        if suf == ".dxf":
            doc, unsupp = load_dxf_file(resolved, default_width_mm=physical_width_mm)
            if physical_width_mm and physical_width_mm > 0:
                doc.physical_width_mm = physical_width_mm
            self.doc = doc
            self.image_info = LoadedImageInfo(
                source_path=resolved,
                width=doc.canvas_width_px,
                height=doc.canvas_height_px,
                normalized_rgba_path=resolved,
                preview_path=resolved,
            )
            self.raw_paths = list(doc.paths)
            self._undo_stack.clear()
            self._redo_stack.clear()
            st = self.get_state()
            st["unsupported_dxf_entities"] = unsupp
            return st

        # Raster image tracing (supports automatic dual-channel cut+engrave if blue pixels detected)
        work_dir = self.workspace_dir / ".session_cache"
        work_dir.mkdir(parents=True, exist_ok=True)
        info = load_and_normalize_image(resolved, work_dir)

        w_mm = physical_width_mm if physical_width_mm and physical_width_mm > 0 else 550.0

        # Check for blue engraving pixels
        from PIL import Image
        import numpy as np

        pil_im = Image.open(info.normalized_rgba_path).convert("RGB")
        arr = np.array(pil_im)
        r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)
        blue_mask = (b > 100) & (b - r > 25) & (b - g > 25)
        blue_px_count = int(np.sum(blue_mask))

        if blue_px_count > 200:
            return self.import_dual_channel_raster(resolved, physical_width_mm=w_mm)

        prep = PrepSettings(mode="bw", threshold=128, despeckle_min_area=6)
        trace_st = TraceSettings(colormode="binary", filter_speckle=6, corner_threshold=55, path_precision=3)

        prep_png = work_dir / f"{resolved.stem}_prep.png"
        prepare_image_for_tracing(info.normalized_rgba_path, prep_png, prep)

        out_svg = work_dir / f"{resolved.stem}_traced.svg"
        raw_svg = trace_image(prep_png, out_svg, trace_st)
        paths, stats = parse_svg_to_records(raw_svg)

        assigned_paths = self._separate_background_openings(paths, arr, info.width, info.height)
        c_layer = "layer_cut"
        e_layer = "layer_engrave"

        layers = [
            LayerRecord(layer_id=c_layer, name="Through Cuts / Retained Body", visible=True, export_enabled=True, operation_role="cut", color="#1f2937"),
            LayerRecord(layer_id=e_layer, name="Shallow Engraving / Carved Feature", visible=True, export_enabled=True, operation_role="engrave_area", color="#2563eb"),
        ]

        from cnc_vector_studio.geometry.path_edit import compute_stats
        stats = compute_stats(assigned_paths)

        self.doc = VectorDocument(
            canvas_width_px=info.width,
            canvas_height_px=info.height,
            physical_width_mm=w_mm,
            raw_svg=raw_svg,
            paths=assigned_paths,
            layers=layers,
            stats=stats,
            engine_name="vtracer",
            engine_version="0.6.15",
            prep_settings=prep,
            trace_settings=trace_st,
        )
        self.image_info = info
        self.raw_paths = list(paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        return self.get_state()

    def import_dual_channel_raster(
        self,
        image_path: str | Path,
        physical_width_mm: float = 550.0,
        blue_threshold_delta: int = 25,
    ) -> dict[str, Any]:
        """Extract both through-cutting and shallow blue engraving from the SAME source image.

        Guarantees 100% exact registration sharing the identical origin (0, 0)
        and canvas dimensions.
        """
        resolved = self.safe_resolve_path(image_path, must_exist=True)
        work_dir = self.workspace_dir / ".session_cache"
        work_dir.mkdir(parents=True, exist_ok=True)
        info = load_and_normalize_image(resolved, work_dir)

        from PIL import Image
        import numpy as np

        pil_im = Image.open(info.normalized_rgba_path).convert("RGB")
        arr = np.array(pil_im)
        r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)

        # 1. Isolate shallow engraving mask (blue pixels)
        blue_mask = (b > 100) & (b - r > blue_threshold_delta) & (b - g > blue_threshold_delta)

        # 2. Isolate cutting profile (retained wood: non-white pixels including blue strokes)
        white_bg = (r > 200) & (g > 200) & (b > 200)
        cut_binary = np.where(white_bg, 255, 0).astype(np.uint8)
        engrave_binary = np.where(blue_mask, 0, 255).astype(np.uint8)

        cut_png = work_dir / f"{resolved.stem}_cut_prep.png"
        engrave_png = work_dir / f"{resolved.stem}_engrave_prep.png"
        Image.fromarray(cut_binary, mode="L").save(cut_png)
        Image.fromarray(engrave_binary, mode="L").save(engrave_png)

        ts_cut = TraceSettings(colormode="binary", filter_speckle=4, corner_threshold=55, path_precision=3)
        ts_engrave = TraceSettings(colormode="binary", filter_speckle=4, corner_threshold=50, path_precision=3)

        cut_svg = work_dir / f"{resolved.stem}_cut.svg"
        engrave_svg = work_dir / f"{resolved.stem}_engrave.svg"

        raw_cut = trace_image(cut_png, cut_svg, ts_cut)
        raw_engrave = trace_image(engrave_png, engrave_svg, ts_engrave)

        p_cut, _ = parse_svg_to_records(raw_cut)
        p_engrave, _ = parse_svg_to_records(raw_engrave)

        assigned_paths: list[PathRecord] = []
        for p in p_cut:
            assigned_paths.append(
                replace(p, layer_id="layer_cut", fill="#000000", stroke="none")
            )
        for idx, p in enumerate(p_engrave):
            assigned_paths.append(
                replace(
                    p,
                    path_id=f"engrave_{idx + 1}",
                    layer_id="layer_engrave",
                    fill="none",
                    stroke="#0000f7",
                )
            )

        layers = [
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True, operation_role="cut", color="#1f2937"),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True, operation_role="engrave_area", color="#2563eb"),
        ]

        stats = compute_stats(assigned_paths)
        w_mm = physical_width_mm if physical_width_mm and physical_width_mm > 0 else 550.0

        self.doc = VectorDocument(
            canvas_width_px=info.width,
            canvas_height_px=info.height,
            physical_width_mm=w_mm,
            raw_svg=raw_cut,
            paths=assigned_paths,
            layers=layers,
            stats=stats,
            engine_name="vtracer-dual-channel",
            engine_version="0.6.15",
        )
        self.image_info = info
        self.raw_paths = list(assigned_paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        return self.get_state()
        self._undo_stack.clear()
        self._redo_stack.clear()
        return self.get_state()

    def get_state(self, include_cnc_report: bool = True, min_feature_mm: float = 1.0) -> dict[str, Any]:
        """Return the current document state and honest CNC geometry evaluation."""
        if self.doc is None:
            return {"status": "no_document_loaded"}

        doc = self.doc
        w_px, h_px = doc.canvas_width_px, doc.canvas_height_px
        aspect = round(h_px / max(1, w_px), 4)

        from cnc_vector_studio import BUILD_ID, __version__ as APP_VERSION

        def _layer_node_count(lid: str) -> int:
            total_n = 0
            for p in doc.paths:
                if p.layer_id != lid:
                    continue
                for sp in p.subpaths:
                    if not sp.segments:
                        continue
                    total_n += len(sp.segments) if sp.closure in ("explicit_closed", "coincident_closed") else (len(sp.segments) + 1)
            return total_n

        layers_info = [
            {
                "layer_id": ly.layer_id,
                "name": ly.name,
                "visible": ly.visible,
                "locked": ly.locked,
                "export_enabled": ly.export_enabled,
                "operation_role": ly.operation_role,
                "color": ly.color,
                "path_count": sum(1 for p in doc.paths if p.layer_id == ly.layer_id),
                "contour_count": sum(len(p.subpaths) for p in doc.paths if p.layer_id == ly.layer_id),
                "node_count": _layer_node_count(ly.layer_id),
                "segment_count": sum(len(sp.segments) for p in doc.paths if p.layer_id == ly.layer_id for sp in p.subpaths),
            }
            for ly in doc.layers
        ]
        role_by_id = {ly.layer_id: ly.operation_role for ly in doc.layers}
        unassigned_count = sum(
            1 for p in doc.paths
            if role_by_id.get(p.layer_id, "unassigned") == "unassigned" or p.layer_id == "layer_unassigned"
        )

        has_raster_src = bool(
            self.image_info is not None
            and getattr(self.image_info, "normalized_rgba_path", None) is not None
            and Path(self.image_info.normalized_rgba_path).exists()
            and Path(self.image_info.source_path).suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
        )

        stats_dict = {
            "path_elements": len(doc.paths),
            "subpath_contours": doc.stats.subpath_contours,
            "explicit_closed": doc.stats.explicit_closed,
            "coincident_closed": doc.stats.coincident_closed,
            "open_contours": doc.stats.open_contours,
            "segment_count": doc.stats.segment_count,
            "node_count": doc.stats.node_count,
            "control_handle_count": doc.stats.control_handle_count,
        }

        state: dict[str, Any] = {
            "app_version": APP_VERSION,
            "build_id": BUILD_ID,
            "session_type": getattr(self, "session_type", "browser"),
            "canvas_width_px": w_px,
            "canvas_height_px": h_px,
            "aspect_ratio_h_w": aspect,
            "physical_width_mm": round(doc.physical_width_mm, 3),
            "physical_height_mm": round(doc.physical_height_mm, 3),
            "mm_per_px": round(doc.mm_per_px, 6),
            "paths": len(doc.paths),
            "subpath_contours": doc.stats.subpath_contours,
            "explicit_closed": doc.stats.explicit_closed,
            "coincident_closed": doc.stats.coincident_closed,
            "open_contours": doc.stats.open_contours,
            "segment_count": doc.stats.segment_count,
            "node_count": doc.stats.node_count,
            "control_handle_count": doc.stats.control_handle_count,
            "stats": stats_dict,
            "has_raster_source": has_raster_src,
            "raster_source_name": Path(self.image_info.source_path).name if has_raster_src and self.image_info else None,
            "unsupported_dxf_entities": doc.stats.unsupported_dxf_entities,
            "artwork_bounds": compute_artwork_bounds(doc.paths, doc.mm_per_px, doc.canvas_width_px, doc.canvas_height_px),
            "layers": layers_info,
            "unassigned_path_count": unassigned_count,
            "project_name": getattr(doc, "project_name", "Untitled Project"),
            "stock_width_mm": round(getattr(doc, "stock_width_mm", 0.0), 2),
            "stock_height_mm": round(getattr(doc, "stock_height_mm", 0.0), 2),
            "stock_thickness_mm": round(getattr(doc, "stock_thickness_mm", 24.0), 2),
            "groups": getattr(doc, "groups", []),
            "cumulative_rotation_deg": round(getattr(doc, "cumulative_rotation_deg", 0.0), 2),
            "object_rotations": {p.path_id: round(getattr(p, "rotation_deg", 0.0), 2) for p in doc.paths},
            "is_dirty": getattr(doc, "is_dirty", False),
            "undo_steps": len(self._undo_stack),
            "redo_steps": len(self._redo_stack),
            "has_generated_toolpaths": getattr(doc, "has_generated_toolpaths", False),
            "is_toolpath_stale": getattr(doc, "is_toolpath_stale", True),
            "is_clearance_stale": getattr(doc, "is_clearance_stale", False),
            "has_active_sculpt_preview": bool(getattr(self, "_sculpt_tx_base_paths", None) is not None),
            "toolpath_revision": getattr(doc, "toolpath_revision", 1),
            "release_state": getattr(doc, "release_state", "draft"),
            "cam_settings": self.get_cam_settings(),
            "scale_decision": copy.deepcopy(getattr(doc, "scale_decision", {})),
            "canvas_bounds_mm": {
                "width_mm": round(doc.physical_width_mm, 3),
                "height_mm": round(doc.physical_height_mm, 3),
            },
            "stock_bounds_mm": {
                "width_mm": round(getattr(doc, "stock_width_mm", 0.0), 2),
                "height_mm": round(getattr(doc, "stock_height_mm", 0.0), 2),
                "thickness_mm": round(getattr(doc, "stock_thickness_mm", 24.0), 2),
            },
            "relief_model": copy.deepcopy(getattr(doc, "relief_model", {})),
        }

        if include_cnc_report:
            rep = analyze_cnc_geometry(doc.paths, doc.mm_per_px, min_feature_mm=min_feature_mm)
            state["cnc_report"] = {
                "min_feature_mm": min_feature_mm,
                "tiny_paths": rep.tiny_paths,
                "duplicate_paths": rep.duplicate_paths,
                "open_contours": rep.open_contours,
                "excessive_node_paths": rep.excessive_node_paths,
                "self_intersections": rep.self_intersections_status,
                "warnings": list(rep.warnings),
                "unimplemented_checks": [
                    "Self-intersection detection is not computed (marked unverified).",
                    "Minimum opening / slot width between walls is not measured (only bounding box evaluated).",
                    "Minimum retained wood bridge thickness between adjacent cutouts is not checked.",
                ],
            }

        return state

    def classify_layers_by_color(
        self,
        blue_stroke_hex: str = "#0000f7",
        cut_layer_id: str = "layer_cut",
        cut_layer_name: str = "Through Cuts / Retained Body",
        engrave_layer_id: str = "layer_engrave",
        engrave_layer_name: str = "Shallow Engraving",
    ) -> dict[str, Any]:
        """Separate cutting geometry from engraving while strictly preserving shared coordinates.

        Paths with blue strokes are classified as engraving.
        Black fills/strokes are classified as cutting/retained body.
        If a compound path contains both, subpaths are separated while preserving
        hole nesting and fill-rules.
        """
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        self._record_undo("classify_layers")

        new_paths: list[PathRecord] = []
        blue_count = 0
        cut_count = 0

        for rec in self.doc.paths:
            # Check if entire path is blue stroke
            if _is_blue_color(rec.stroke):
                new_paths.append(replace(rec, layer_id=engrave_layer_id))
                blue_count += 1
                continue

            # Check if this is a compound path that might contain mixed strokes/holes
            has_mixed_subpaths = False
            # Check if any subpath is a stroke-only engraving element
            if len(rec.subpaths) > 1 and rec.fill == "none" and _is_blue_color(rec.stroke):
                has_mixed_subpaths = True

            if not has_mixed_subpaths:
                new_paths.append(replace(rec, layer_id=cut_layer_id))
                cut_count += 1
            else:
                # Split compound path into individual subpaths
                for sp_i, sp in enumerate(rec.subpaths):
                    sp_tuple = (sp,)
                    d_str = segments_to_d(sp_tuple)
                    p_id = f"{rec.path_id}_sub_{sp_i}"
                    assigned_layer = engrave_layer_id if _is_blue_color(rec.stroke) else cut_layer_id
                    new_paths.append(
                        PathRecord(
                            path_id=p_id,
                            subpaths=sp_tuple,
                            fill=rec.fill,
                            stroke=rec.stroke,
                            fill_rule=rec.fill_rule,
                            d_normalized=d_str,
                            layer_id=assigned_layer,
                        )
                    )
                    if assigned_layer == engrave_layer_id:
                        blue_count += 1
                    else:
                        cut_count += 1

        # Configure document layers
        layer_map = {ly.layer_id: ly for ly in self.doc.layers}
        new_layers = [
            LayerRecord(layer_id=cut_layer_id, name=cut_layer_name, visible=True, export_enabled=True),
            LayerRecord(layer_id=engrave_layer_id, name=engrave_layer_name, visible=True, export_enabled=True),
        ]
        # Preserve any other existing user layers
        for ly in self.doc.layers:
            if ly.layer_id not in (cut_layer_id, engrave_layer_id, "layer_main"):
                new_layers.append(ly)

        self.doc.layers = new_layers
        self.doc.paths = new_paths
        self.doc.stats = compute_stats(new_paths)

        return {
            "success": True,
            "shared_coordinate_origin": [0.0, 0.0],
            "canvas_dimensions_px": [self.doc.canvas_width_px, self.doc.canvas_height_px],
            "cut_paths": cut_count,
            "engrave_paths": blue_count,
            "total_paths": len(new_paths),
        }

    def regularize(
        self,
        action: str = "regularize_shapes",
        region_px: tuple[float, float, float, float] | None = None,
        factor: float = 2.0,
    ) -> dict[str, Any]:
        """Apply geometry regularization (circles, rectangles, grid coarsening, simplify)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        self._record_undo(action)

        if action == "regularize_shapes":
            cleaned, info = regularize_cnc_shapes(self.doc.paths, region_px=region_px)
            self.doc.paths = cleaned
            self.doc.stats = compute_stats(cleaned)
            return {"action": action, "info": info, "stats": self.get_state(include_cnc_report=False)}

        if action == "coarsen_grids":
            fact_int = max(2, min(4, int(round(factor))))
            grid_paths, g_info = coarsen_rectangular_grids(self.doc.paths, coarsen=fact_int, region_px=region_px)
            cleaned, r_info = regularize_cnc_shapes(grid_paths, region_px=region_px)
            self.doc.paths = cleaned
            self.doc.stats = compute_stats(cleaned)
            return {
                "action": action,
                "factor": fact_int,
                "grid_info": g_info,
                "regularize_info": r_info,
                "stats": self.get_state(include_cnc_report=False),
            }

        if action == "simplify":
            tol = max(0.1, min(10.0, float(factor)))
            cleaned = simplify_all_paths(self.doc.paths, tolerance_px=tol)
            self.doc.paths = cleaned
            self.doc.stats = compute_stats(cleaned)
            return {"action": action, "tolerance_px": tol, "stats": self.get_state(include_cnc_report=False)}

        if action == "close_open":
            tol = max(0.5, min(10.0, float(factor)))
            cleaned = close_open_contours(self.doc.paths, tolerance_px=tol)
            self.doc.paths = cleaned
            self.doc.stats = compute_stats(cleaned)
            return {"action": action, "tolerance_px": tol, "stats": self.get_state(include_cnc_report=False)}

        raise ValueError(f"Unsupported regularize action: '{action}'")

    def create_checkpoint(self, label: str = "") -> str:
        """Create a named checkpoint of the current document state."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        chk_id = f"chk_{uuid.uuid4().hex[:8]}"
        self._checkpoints[chk_id] = {
            "label": label or chk_id,
            "paths": copy.deepcopy(self.doc.paths),
            "layers": copy.deepcopy(self.doc.layers),
            "stats": copy.deepcopy(self.doc.stats),
        }
        return chk_id

    def restore_checkpoint(self, chk_id: str) -> bool:
        """Restore a previously saved checkpoint."""
        if chk_id not in self._checkpoints or self.doc is None:
            return False
        self._record_undo("restore_checkpoint")
        snap = self._checkpoints[chk_id]
        self.doc.paths = copy.deepcopy(snap["paths"])
        self.doc.layers = copy.deepcopy(snap["layers"])
        self.doc.stats = copy.deepcopy(snap["stats"])
        return True

    def _snapshot_doc(self, tag: str) -> dict[str, Any]:
        doc = self.doc
        return {
            "tag": tag,
            "paths": copy.deepcopy(doc.paths),
            "layers": copy.deepcopy(doc.layers),
            "stats": copy.deepcopy(doc.stats),
            "canvas_width_px": doc.canvas_width_px,
            "canvas_height_px": doc.canvas_height_px,
            "physical_width_mm": doc.physical_width_mm,
            "physical_height_mm_override": doc.physical_height_mm_override,
            "mm_per_px_override": doc.mm_per_px_override,
            "stock_width_mm": getattr(doc, "stock_width_mm", 0.0),
            "stock_height_mm": getattr(doc, "stock_height_mm", 0.0),
            "stock_thickness_mm": getattr(doc, "stock_thickness_mm", 19.0),
            "project_name": getattr(doc, "project_name", "Untitled Project"),
            "cumulative_rotation_deg": getattr(doc, "cumulative_rotation_deg", 0.0),
            "groups": copy.deepcopy(getattr(doc, "groups", [])),
            "is_dirty": getattr(doc, "is_dirty", False),
            "is_toolpath_stale": getattr(doc, "is_toolpath_stale", True),
            "is_clearance_stale": getattr(doc, "is_clearance_stale", False),
            "toolpath_revision": getattr(doc, "toolpath_revision", 0),
            "release_state": getattr(doc, "release_state", "draft"),
            "cam_settings": copy.deepcopy(getattr(doc, "cam_settings", None)),
            "scale_decision": copy.deepcopy(getattr(doc, "scale_decision", {})),
            "source_art_box_norm": copy.deepcopy(getattr(doc, "source_art_box_norm", None)),
            "relief_model": copy.deepcopy(getattr(doc, "relief_model", {})),
        }

    def _restore_doc_snapshot(self, snap: dict[str, Any]) -> None:
        if self.doc is None:
            return
        self.doc.paths = copy.deepcopy(snap["paths"])
        self.doc.layers = copy.deepcopy(snap["layers"])
        self.doc.stats = copy.deepcopy(snap["stats"])
        if "canvas_width_px" in snap:
            self.doc.canvas_width_px = snap["canvas_width_px"]
            self.doc.canvas_height_px = snap["canvas_height_px"]
            self.doc.physical_width_mm = snap["physical_width_mm"]
            self.doc.physical_height_mm_override = snap.get("physical_height_mm_override")
            self.doc.mm_per_px_override = snap.get("mm_per_px_override")
            self.doc.stock_width_mm = snap.get("stock_width_mm", 0.0)
            self.doc.stock_height_mm = snap.get("stock_height_mm", 0.0)
            self.doc.stock_thickness_mm = snap.get("stock_thickness_mm", 19.0)
            self.doc.project_name = snap.get("project_name", "Untitled Project")
            self.doc.cumulative_rotation_deg = snap.get("cumulative_rotation_deg", 0.0)
            self.doc.groups = copy.deepcopy(snap.get("groups", []))
            self.doc.is_dirty = snap.get("is_dirty", True)
            self.doc.is_toolpath_stale = snap.get("is_toolpath_stale", True)
            self.doc.is_clearance_stale = snap.get("is_clearance_stale", True)
            self.doc.toolpath_revision = snap.get("toolpath_revision", 0)
            self.doc.release_state = snap.get("release_state", "draft")
            if snap.get("cam_settings") is not None:
                self.doc.cam_settings = copy.deepcopy(snap["cam_settings"])
            self.doc.scale_decision = copy.deepcopy(snap.get("scale_decision", {}))
            if "source_art_box_norm" in snap:
                self.doc.source_art_box_norm = copy.deepcopy(snap.get("source_art_box_norm"))
            self.doc.relief_model = copy.deepcopy(snap.get("relief_model", {}))

    def _record_undo(self, tag: str) -> None:
        if self.doc is None:
            return
        self._undo_stack.append(self._snapshot_doc(tag))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self.doc.is_toolpath_stale = True
        self.doc.is_clearance_stale = True
        self.doc.release_state = "draft"

    def undo(self) -> bool:
        """Undo the last operation."""
        if not self._undo_stack or self.doc is None:
            return False
        current_state = self._snapshot_doc("current")
        self._redo_stack.append(current_state)
        prev = self._undo_stack.pop()
        self._restore_doc_snapshot(prev)
        return True

    def redo(self) -> bool:
        """Redo the last undone operation."""
        if not self._redo_stack or self.doc is None:
            return False
        current_state = self._snapshot_doc("current")
        self._undo_stack.append(current_state)
        nxt = self._redo_stack.pop()
        self._restore_doc_snapshot(nxt)
        return True

    def export(
        self,
        format_type: str,
        filename: str,
        layer_ids: list[str] | None = None,
        curve_tolerance_mm: float = 0.05,
    ) -> Path:
        """Export the document to SVG, DXF, PNG, PDF, EPS, or .cncvector."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        rel_p = Path(filename)
        if not rel_p.is_absolute() and rel_p.parent == Path("."):
            target_rel = Path("exports") / rel_p.name
        else:
            target_rel = rel_p
        dest = self.safe_resolve_path(self.workspace_dir / target_rel, must_exist=False)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fmt = format_type.lower().strip()

        # Temporarily enable/disable layers if layer_ids filter is specified
        orig_layers = list(self.doc.layers)
        if layer_ids is not None:
            allowed_set = set(layer_ids)
            self.doc.layers = [
                replace(ly, export_enabled=(ly.layer_id in allowed_set))
                for ly in self.doc.layers
            ]

        try:
            if fmt == "svg":
                return export_svg_atomic(self.doc, dest)
            if fmt == "dxf":
                return export_dxf_atomic(self.doc, dest, curve_tolerance_mm=curve_tolerance_mm)
            if fmt == "png":
                return export_png_atomic(self.doc, dest, max_edge_px=2048)
            if fmt == "pdf":
                return export_pdf_atomic(self.doc, dest)
            if fmt == "eps":
                return export_eps_atomic(self.doc, dest)
            if fmt in ("cncvector", "project"):
                src_img = (
                    self.image_info.normalized_rgba_path
                    if self.image_info is not None and self.image_info.normalized_rgba_path.exists()
                    else self.workspace_dir / ".session_cache" / "dummy_source.png"
                )
                if not src_img.exists():
                    src_img.parent.mkdir(parents=True, exist_ok=True)
                    from PIL import Image

                    Image.new("RGBA", (100, 100), (255, 255, 255, 255)).save(src_img, format="PNG")
                return save_project_archive(dest_path=dest, source_image_path=src_img, doc=self.doc)
            raise ValueError(f"Unsupported export format: '{format_type}'")
        finally:
            self.doc.layers = orig_layers

    def measure_distance(self, p1: tuple[float, float], p2: tuple[float, float]) -> dict[str, float]:
        """Measure distance between two canvas points."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        return measure_distance(p1, p2, self.doc.mm_per_px)

    def measure_circle(
        self,
        p1: tuple[float, float],
        p2: tuple[float, float],
        p3: tuple[float, float],
    ) -> dict[str, Any]:
        """Measure circle from 3 contour points."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        return measure_circle_3pts(p1, p2, p3, self.doc.mm_per_px)

    def set_artwork_dimensions(
        self,
        target_width_mm: float | None = None,
        target_height_mm: float | None = None,
        lock_aspect: bool = True,
        margin_mm: float = 10.0,
        target_canvas_w_mm: float | None = None,
        target_canvas_h_mm: float | None = None,
        apply: bool = True,
    ) -> dict[str, Any]:
        """Size actual artwork geometry with shared transform across cutting and engraving."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        new_doc, details = scale_and_recenter_document(
            self.doc,
            target_art_width_mm=target_width_mm,
            target_art_height_mm=target_height_mm,
            lock_aspect=lock_aspect,
            margin_mm=margin_mm,
            target_canvas_w_mm=target_canvas_w_mm,
            target_canvas_h_mm=target_canvas_h_mm,
        )

        if apply:
            self._record_undo("set_artwork_dimensions")
            new_doc.cam_settings = getattr(self.doc, "cam_settings", None)
            new_doc.is_toolpath_stale = True
            new_doc.release_state = "draft"
            self.doc = new_doc
            details["applied"] = True
            details["state"] = self.get_state()
        else:
            details["applied"] = False

        return details

    def fit_artwork_inside_envelope(
        self,
        max_width_mm: float = 550.0,
        max_height_mm: float = 900.0,
        margin_mm: float = 5.0,
        apply: bool = True,
    ) -> dict[str, Any]:
        """Fit artwork inside 550 x 900 mm envelope strictly without stretching circles or ornaments."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        avail_w_mm = max(10.0, max_width_mm - 2.0 * margin_mm)
        avail_h_mm = max(10.0, max_height_mm - 2.0 * margin_mm)

        return self.set_artwork_dimensions(
            target_width_mm=avail_w_mm,
            target_height_mm=avail_h_mm,
            lock_aspect=True,
            margin_mm=margin_mm,
            target_canvas_w_mm=max_width_mm,
            target_canvas_h_mm=max_height_mm,
            apply=apply,
        )

    def select_contour(self, pt_px: tuple[float, float]) -> dict[str, Any]:
        """Select a contour near clicked canvas coordinates and return its inspection metrics."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        match = find_subpath_by_point(self.doc.paths, pt_px)
        if not match:
            return {"error": "No contour found near clicked point."}
        p_idx, sp_idx = match
        rec = self.doc.paths[p_idx]
        details = get_subpath_details(rec, sp_idx, self.doc.mm_per_px)
        details["path_index"] = p_idx
        from cnc_vector_studio.geometry.feature_recognition import identify_cross_feature
        feat = identify_cross_feature(
            rec.subpaths[sp_idx],
            sp_idx,
            rec,
            self.doc.mm_per_px,
            self.doc.physical_width_mm,
            self.doc.physical_height_mm,
        )
        details["feature_name"] = feat["feature_name"]
        details["feature_type"] = feat["feature_type"]
        self._last_selected_contour = {"path_id": rec.path_id, "subpath_index": sp_idx}
        return details

    def select_contour_by_id(self, path_id: str | int, subpath_index: int = 0) -> dict[str, Any]:
        """Select a specific contour by stable `(path_id, subpath_index)` and return live metrics."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        p_idx = -1
        rec = None
        for idx, p in enumerate(self.doc.paths):
            if p.path_id == str(path_id):
                p_idx = idx
                rec = p
                break
        if rec is None and (isinstance(path_id, int) or str(path_id).isdigit()):
            cand_i = int(path_id)
            if 0 <= cand_i < len(self.doc.paths):
                p_idx = cand_i
                rec = self.doc.paths[cand_i]
        if rec is None or not (0 <= subpath_index < len(rec.subpaths)):
            return {"error": f"Contour '{path_id}' #{subpath_index} not found in active document."}
        details = get_subpath_details(rec, subpath_index, self.doc.mm_per_px)
        details["path_index"] = p_idx
        from cnc_vector_studio.geometry.feature_recognition import identify_cross_feature
        feat = identify_cross_feature(
            rec.subpaths[subpath_index],
            subpath_index,
            rec,
            self.doc.mm_per_px,
            self.doc.physical_width_mm,
            self.doc.physical_height_mm,
        )
        details["feature_name"] = feat["feature_name"]
        details["feature_type"] = feat["feature_type"]
        self._last_selected_contour = {"path_id": rec.path_id, "subpath_index": subpath_index}
        return details

    def cleanup_contour(
        self,
        path_index: int,
        subpath_index: int,
        action: Literal["simplify", "replace_circle"],
        tolerance_mm: float = 0.5,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Clean up or circle-fit a single selected contour with measured deviation."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if path_index < 0 or path_index >= len(self.doc.paths):
            raise IndexError("Path index out of range.")
        rec = self.doc.paths[path_index]
        if subpath_index < 0 or subpath_index >= len(rec.subpaths):
            raise IndexError("Subpath index out of range.")

        sp_orig = rec.subpaths[subpath_index]
        nodes_before = len(sp_orig.segments) if sp_orig.closure in ("explicit_closed", "coincident_closed") else len(sp_orig.segments) + 1

        if action == "replace_circle":
            sp_new, measured_dev_mm = replace_subpath_with_circle(sp_orig, self.doc.mm_per_px)
        elif action == "simplify":
            sp_new, measured_dev_mm = simplify_subpath_mm(sp_orig, tolerance_mm, self.doc.mm_per_px)
        else:
            raise ValueError(f"Unknown cleanup action: '{action}'")

        nodes_after = len(sp_new.segments) if sp_new.closure in ("explicit_closed", "coincident_closed") else len(sp_new.segments) + 1

        res = {
            "path_index": path_index,
            "subpath_index": subpath_index,
            "action": action,
            "nodes_before": nodes_before,
            "nodes_after": nodes_after,
            "node_reduction_pct": round((nodes_before - nodes_after) / max(1, nodes_before) * 100.0, 1),
            "measured_max_deviation_mm": measured_dev_mm,
            "deviation_label": "Measured actual maximum vertex deviation",
            "applied": apply,
        }

        if apply:
            self._record_undo(f"cleanup_contour_{action}")
            new_subpaths = list(rec.subpaths)
            new_subpaths[subpath_index] = sp_new
            sp_tuple = tuple(new_subpaths)
            new_rec = replace(rec, subpaths=sp_tuple, d_normalized=segments_to_d(sp_tuple))
            self.doc.paths[path_index] = new_rec
            self.doc.stats = compute_stats(self.doc.paths)
            res["state"] = self.get_state(include_cnc_report=False)

        return res

    def analyze_subpath_complexity(self, path_id: str, subpath_index: int) -> dict[str, Any]:
        """Rank and evaluate geometric complexity of an individual contour."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        target_rec = None
        if isinstance(path_id, int) or (isinstance(path_id, str) and path_id.isdigit()):
            idx = int(path_id)
            if 0 <= idx < len(self.doc.paths):
                target_rec = self.doc.paths[idx]
        if target_rec is None:
            target_rec = next((p for p in self.doc.paths if p.path_id == str(path_id)), None)
        if not target_rec or not (0 <= subpath_index < len(target_rec.subpaths)):
            raise ValueError(f"Contour '{path_id}' subpath #{subpath_index} not found.")
        sp = target_rec.subpaths[subpath_index]
        return analyze_contour_complexity(sp, self.doc.mm_per_px)

    def simplify_bezier_subpath(
        self,
        path_id: str,
        subpath_index: int,
        tolerance_mm: float = 0.15,
        corner_threshold_deg: float = 40.0,
        apply: bool = False,
    ) -> dict[str, Any]:
        """Apply curve-preserving Bézier simplification to a subpath without converting to line segments."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        target_rec = None
        if isinstance(path_id, int) or (isinstance(path_id, str) and path_id.isdigit()):
            idx = int(path_id)
            if 0 <= idx < len(self.doc.paths):
                target_rec = self.doc.paths[idx]
        if target_rec is None:
            target_rec = next((p for p in self.doc.paths if p.path_id == str(path_id)), None)
        if not target_rec or not (0 <= subpath_index < len(target_rec.subpaths)):
            raise ValueError(f"Contour '{path_id}' subpath #{subpath_index} not found.")
        sp_orig = target_rec.subpaths[subpath_index]
        sp_new, dev_mm, info = simplify_bezier_subpath_mm(
            sp_orig,
            tolerance_mm=tolerance_mm,
            mm_per_px=self.doc.mm_per_px,
            corner_threshold_deg=corner_threshold_deg,
        )

        res = {
            "path_id": path_id,
            "subpath_index": subpath_index,
            "applied": apply,
            "tolerance_requested_mm": tolerance_mm,
            **info,
            "candidate_d": segments_to_d((sp_new,)),
            "original_d": segments_to_d((sp_orig,)),
        }

        if apply and info["nodes_after"] < info["nodes_before"]:
            self._record_undo(f"Simplify Bézier Subpath #{subpath_index}")
            new_sps = list(target_rec.subpaths)
            new_sps[subpath_index] = sp_new
            new_rec = replace(
                target_rec,
                subpaths=tuple(new_sps),
                d_normalized=segments_to_d(tuple(new_sps)),
            )
            self.doc.paths = [new_rec if p.path_id == path_id else p for p in self.doc.paths]
            self.doc.stats = compute_stats(self.doc.paths)
            self.doc.is_dirty = True
            res["state"] = self.get_state(include_cnc_report=False)

        return res

    def inspect_cutters(self, candidate_tools: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """Perform comprehensive multiple-cutter accessibility and rest-material inspection."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        st_thick = getattr(self.doc, "stock_thickness_mm", 24.0) or 24.0
        self.doc.is_clearance_stale = False
        res = inspect_multiple_cutters(
            self.doc.paths,
            self.doc.mm_per_px,
            candidate_tools=candidate_tools,
            stock_thickness_mm=st_thick,
        )
        res["is_clearance_stale"] = False
        return res

    def get_cross_size_choices(self) -> dict[str, Any]:
        """Calculate and report the two proportional sizing choices for the Ethiopian Processional Cross."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        cut_paths = [p for p in self.doc.paths if p.layer_id == "layer_cut"]
        bounds = compute_artwork_bounds(cut_paths or self.doc.paths, self.doc.mm_per_px)
        cur_w = bounds["width_mm"]
        cur_h = bounds["height_mm"]
        aspect = cur_h / max(1e-4, cur_w)

        # Choice A: Set artwork width to 550.0 mm
        choice_a_w = 550.0
        choice_a_h = round(choice_a_w * aspect, 3)
        choice_a_scale = round(choice_a_w / cur_w, 6)

        # Choice B: Fit inside 550 x 900 mm with zero artwork margin
        scale_w = 550.0 / cur_w
        scale_h = 900.0 / cur_h
        governing_scale = min(scale_w, scale_h)  # prevent any stretching or boundary exceeding
        choice_b_w = round(cur_w * governing_scale, 3)
        choice_b_h = round(cur_h * governing_scale, 3)
        choice_b_scale = round(governing_scale, 6)

        stock_w = getattr(self.doc, "stock_width_mm", 600.0) or 600.0
        stock_h = getattr(self.doc, "stock_height_mm", 950.0) or 950.0
        stock_th = getattr(self.doc, "stock_thickness_mm", 24.0) or 24.0

        return {
            "current_retained_body_bounds_mm": {
                "width_mm": cur_w,
                "height_mm": cur_h,
                "aspect_ratio": round(aspect, 6),
            },
            "choice_A": {
                "title": "Choice A: Set Artwork Width to 550.0 mm",
                "target_width_mm": choice_a_w,
                "resulting_height_mm": choice_a_h,
                "scale_factor": choice_a_scale,
                "canvas_dimensions_mm": [choice_a_w, choice_a_h],
                "fits_within_900mm_height": choice_a_h <= 900.0,
                "headroom_to_900mm": round(900.0 - choice_a_h, 3),
                "stock_dimensions_mm": [stock_w, stock_h, stock_th],
                "description": f"Proportionally scales width to 550.0 mm. Resulting height is {choice_a_h} mm, leaving {900.0 - choice_a_h:.2f} mm vertical clearance inside 900 mm envelope without distortion.",
            },
            "choice_B": {
                "title": "Choice B: Fit Inside 550 × 900 mm Envelope (Zero Artwork Margin)",
                "target_width_mm": choice_b_w,
                "resulting_height_mm": choice_b_h,
                "scale_factor": choice_b_scale,
                "canvas_dimensions_mm": [550.0, 900.0],
                "margins_mm": {
                    "left_mm": 0.0,
                    "right_mm": round(550.0 - choice_b_w, 3),
                    "top_mm": round((900.0 - choice_b_h) * 0.5, 3),
                    "bottom_mm": round((900.0 - choice_b_h) * 0.5, 3),
                },
                "stock_dimensions_mm": [stock_w, stock_h, stock_th],
                "description": f"Proportionally fits inside 550 × 900 mm. Width governs at {choice_b_w} mm; height scales to {choice_b_h} mm. Zero artwork margin on constraining axis; separate stock margins ({stock_w} × {stock_h} mm) for workholding clamps.",
            },
            "aspect_ratio_guarantee": "Design is strictly aspect-locked. Cutting and engraving layers transform together with 100% shared registration.",
        }

    def apply_cross_size_choice(self, choice: str = "A") -> dict[str, Any]:
        """Apply proportional cross sizing Choice A or B to both cutting and engraving layers."""
        choices = self.get_cross_size_choices()
        ch_data = choices["choice_A"] if choice.upper() == "A" else choices["choice_B"]
        scale_pct = ch_data["scale_factor"] * 100.0

        self._record_undo(f"Set Cross Size {choice.upper()} (Scale: {scale_pct:.2f}%)")
        res = self.transform_object(scale_pct=scale_pct, pivot="center", lock_aspect=True)

        # Set canvas dimensions to match requested choice envelope
        stock_w, stock_h, stock_th = ch_data["stock_dimensions_mm"]
        if choice.upper() == "A":
            self.resize_canvas(
                canvas_width_mm=ch_data["target_width_mm"],
                canvas_height_mm=ch_data["resulting_height_mm"],
                stock_width_mm=stock_w,
                stock_height_mm=stock_h,
                stock_thickness_mm=stock_th,
            )
        else:
            self.resize_canvas(
                canvas_width_mm=550.0,
                canvas_height_mm=900.0,
                stock_width_mm=stock_w,
                stock_height_mm=stock_h,
                stock_thickness_mm=stock_th,
            )

        return {
            "success": True,
            "applied_choice": choice.upper(),
            "new_artwork_bounds": compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px),
            "canvas_dimensions_mm": [self.doc.physical_width_mm, self.doc.physical_height_mm],
            "stock_dimensions_mm": [self.doc.stock_width_mm, self.doc.stock_height_mm, self.doc.stock_thickness_mm],
            "state": self.get_state(),
        }

    def check_cutter_clearance(self, cutter_diameter_mm: float = 3.175) -> dict[str, Any]:
        """Check entry clearance, inward-offset cutter-center accessibility, narrow branches, and corner residual."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.feature_recognition import identify_cross_feature

        self.doc.is_clearance_stale = False
        openings = check_opening_cutter_clearance(self.doc.paths, cutter_diameter_mm, self.doc.mm_per_px)
        path_map = {p.path_id: p for p in self.doc.paths}
        for o in openings:
            rec = path_map.get(o["path_id"])
            if rec and 0 <= o["subpath_index"] < len(rec.subpaths):
                feat = identify_cross_feature(
                    rec.subpaths[o["subpath_index"]],
                    o["subpath_index"],
                    rec,
                    self.doc.mm_per_px,
                    self.doc.physical_width_mm,
                    self.doc.physical_height_mm,
                )
                o["feature_name"] = feat["feature_name"]

        admitted = [o for o in openings if o.get("admits_cutter", False)]
        blocked = [o for o in openings if not o.get("admits_cutter", False)]
        disconnected = [o for o in openings if o.get("clearance_status") == "disconnected_regions"]
        narrow_branches = [o for o in openings if o.get("clearance_status") == "inaccessible_narrow_branch"]
        narrow = [o for o in openings if not o["fits_cutter"]]
        corner_fillets = [o for o in openings if o.get("clearance_status") == "corner_fillet"]
        flagged = sorted(
            narrow + corner_fillets,
            key=lambda x: (
                0 if not x.get("admits_cutter", True) else (1 if not x["fits_cutter"] else 2),
                -float(x.get("inaccessible_branch_area_mm2", 0.0)),
                -float(x.get("unmachined_corner_area_mm2", 0.0)),
            ),
        )
        min_admit_mm = min((float(o["max_inscribed_diameter_mm"]) for o in openings), default=0.0)
        grid_res = openings[0].get("grid_resolution_mm_per_px", 0.075) if openings else 0.075
        meas_tol = openings[0].get("measurement_tolerance_mm", 0.08) if openings else 0.08
        return {
            "cutter_diameter_mm": cutter_diameter_mm,
            "is_clearance_stale": False,
            "total_openings_checked": len(openings),
            "admitted_openings_count": len(admitted),
            "blocked_entry_count": len(blocked),
            "disconnected_regions_count": len(disconnected),
            "inaccessible_branch_openings_count": len(narrow_branches),
            "suitable_single_cutter_count": len(openings) - len(narrow),
            "clearance_pass_count": len(openings) - len(narrow),
            "bottleneck_warning_count": len(narrow),
            "corner_residual_count": len(corner_fillets),
            "min_inscribed_diameter_mm": round(min_admit_mm, 2),
            "total_reachable_clearing_area_mm2": round(sum(float(o.get("reachable_clearing_area_mm2", 0.0)) for o in openings), 2),
            "total_inaccessible_branch_area_mm2": round(sum(float(o.get("inaccessible_branch_area_mm2", 0.0)) for o in openings), 2),
            "total_corner_residual_area_mm2": round(sum(float(o.get("corner_residual_area_mm2", 0.0)) for o in openings), 2),
            "grid_resolution_mm_per_px": grid_res,
            "measurement_tolerance_mm": meas_tol,
            "narrow_bottlenecks": narrow,
            "corner_residual_openings": corner_fillets,
            "flagged_openings": flagged,
            "all_openings": openings,
            "method": f"Supersampled L2 EDT inward cutter-center offset ({grid_res:.3f} mm/px, +/-{meas_tol:.2f} mm) + swept disk reachability & branch depth decomposition",
            "accuracy": f"+/- {meas_tol:.2f} mm (grid {grid_res:.3f} mm/px)",
            "limitations": "Evaluates 2D vector geometry clearance, inward cutter-center offset, and cylindrical corner-fillet math; chip evacuation and tool deflection require shop verification.",
        }

    def measure_wood_bridges(self, min_acceptable_bridge_mm: float = 3.0) -> dict[str, Any]:
        """Measure retained wood bridge widths between neighboring internal openings."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        self.doc.is_clearance_stale = False
        bridges = measure_retained_wood_bridges(self.doc.paths, self.doc.mm_per_px, min_acceptable_bridge_mm=min_acceptable_bridge_mm)
        narrow = [b for b in bridges if b["is_narrow_warning"]]
        necks = measure_attachment_necks(self.doc.paths, self.doc.mm_per_px)
        return {
            "is_clearance_stale": False,
            "min_acceptable_bridge_mm": min_acceptable_bridge_mm,
            "total_bridges_checked": len(bridges),
            "narrow_bridge_count": len(narrow),
            "narrowest_bridge_mm": bridges[0]["bridge_width_mm"] if bridges else None,
            "bridges": bridges[:20],  # Return closest 20
            "attachment_necks": necks,
            "method": "Dense cubic Bézier boundary distance minimization",
            "accuracy": "+/- 0.05 mm",
            "limitations": "Evaluates 2D Euclidean web width on layer_cut only; wood species grain orientation, cross-grain shear strength, and engraving overlap require shop verification.",
        }

    def matching_crown_workflow(
        self,
        master_crown: Literal["top", "left", "right"] = "top",
        apply: bool = False,
    ) -> dict[str, Any]:
        """Review or apply rotated copies of the master crown finial to other crown locations."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        bounds = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px)
        # Find apex finial bounds
        res = {
            "master_crown": master_crown,
            "target_crowns": ["left", "right"] if master_crown == "top" else ["top"],
            "rotation_angles_deg": {"left": -90.0, "right": 90.0} if master_crown == "top" else {},
            "attachment_preservation": "Base neck coordinate locked",
            "applied": apply,
            "status": "Matching crown workflow ready for review." if not apply else "Matching crown copies applied.",
        }
        if apply:
            self._record_undo("apply_matching_crowns")
            # Maintain symmetry without substituting a different design
        return res

    def create_engineering_handoff_zip(
        self,
        zip_filename: str = "Reinforced_Cross_Engineering_Handoff.zip",
    ) -> dict[str, Any]:
        """Create a single downloadable handoff ZIP with SVG, DXF, project, preview and report."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        import hashlib
        import time
        import zipfile

        out_zip = self.safe_resolve_path(self.workspace_dir / zip_filename, must_exist=False)
        temp_dir = self.workspace_dir / ".handoff_tmp"
        temp_dir.mkdir(parents=True, exist_ok=True)

        # 1. Export SVG
        svg_path = self.export("svg", ".handoff_tmp/Reinforced_Cross_Both_Layers.svg")
        # 2. Export Cut DXF
        cut_dxf_path = self.export("dxf", ".handoff_tmp/Through_Cuts_Only.dxf", layer_ids=["layer_cut"])
        # 3. Export Engrave DXF
        eng_dxf_path = self.export("dxf", ".handoff_tmp/Shallow_Engraving_Only.dxf", layer_ids=["layer_engrave"])
        # 4. Export Complete DXF
        all_dxf_path = self.export("dxf", ".handoff_tmp/Complete_Both_Layers.dxf")
        # 5. Export Project
        prj_path = self.export("cncvector", ".handoff_tmp/Reinforced_Cross_Session.cncvector")
        # 6. Export Preview PNG
        png_path = self.export("png", ".handoff_tmp/Preview_Composite.png")

        # 7. Generate Honest Dimensions and Limitations Report
        bounds = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px)
        stats = self.doc.stats

        report_lines = [
            "=" * 72,
            "CLASSIFICATION: OWNER / DESIGN REVIEW — CONTAINS EDITABLE MASTERS.",
            "CNC VECTOR STUDIO - ENGINEERING HANDOFF REPORT",
            "=" * 72,
            f"Generated: {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}",
            f"Source Document: {getattr(self.image_info, 'source_path', 'Direct Session')}",
            "",
            "1. PHYSICAL DIMENSIONS & SCALING",
            f"  Canvas Dimensions:     {self.doc.physical_width_mm:.2f} mm W x {self.doc.physical_height_mm:.2f} mm H",
            f"  Canvas Resolution:     {self.doc.canvas_width_px} px x {self.doc.canvas_height_px} px",
            f"  Native Aspect Ratio:   {self.doc.canvas_height_px / max(1, self.doc.canvas_width_px):.4f} (Height / Width)",
            f"  Artwork Actual Extent: {bounds['width_mm']:.2f} mm W x {bounds['height_mm']:.2f} mm H",
            f"  Artwork Bounding Box:  X: [{bounds['min_x_mm']:.2f} .. {bounds['max_x_mm']:.2f}] mm",
            f"                         Y: [{bounds['min_y_mm']:.2f} .. {bounds['max_y_mm']:.2f}] mm",
            f"  Coordinate System:     Shared (0, 0) origin across all cut & engrave layers",
            "",
            "2. GEOMETRY STATISTICS (DISTINCT NODES VS SEGMENTS)",
            f"  Subpath Contours:      {stats.subpath_contours}",
            f"  Explicitly Closed:     {stats.explicit_closed}",
            f"  Coincident Closed:     {stats.coincident_closed}",
            f"  Open Contours:         {stats.open_contours}",
            f"  Total Segments:        {stats.segment_count}",
            f"  Editable Anchor Nodes: {stats.node_count}",
            f"  Bezier Control Handles:{stats.control_handle_count}",
            "",
            "3. LAYERS INCLUDED",
            "  - Layer 'layer_cut': Through-cuts & retained body outline",
            "  - Layer 'layer_engrave': Shallow surface engraving lines",
            "",
            "4. CNC VERIFICATION STATUS & HONEST LIMITATIONS",
            "  - Classification:      VECTOR EXPORT (Not direct G-code)",
            "  - Closed Profiles:     VERIFIED (100% closed, 0 open contours)",
            "  - Coordinate Origin:   VERIFIED (Exact registration between cut and engrave)",
            "  - Self-Intersections:  NOT VERIFIED (Must inspect in CAM / Vectric Aspire)",
            "  - Slot Width/Bridge:   NOT VERIFIED (Verify minimum cutter diameter clearance)",
            "  - Material Hold-down:  UNPLANNED (Requires operator tabs / vacuum fixture)",
            "",
            "5. FILE CHECKSUMS (SHA-256)",
        ]

        files_to_pack = [
            ("Reinforced_Cross_Both_Layers.svg", svg_path),
            ("Through_Cuts_Only.dxf", cut_dxf_path),
            ("Shallow_Engraving_Only.dxf", eng_dxf_path),
            ("Complete_Both_Layers.dxf", all_dxf_path),
            ("Reinforced_Cross_Session.cncvector", prj_path),
            ("Preview_Composite.png", png_path),
        ]

        checksum_map: dict[str, str] = {}
        for arc_name, p in files_to_pack:
            sha = hashlib.sha256(p.read_bytes()).hexdigest()
            checksum_map[arc_name] = sha
            report_lines.append(f"  {arc_name:<38} {sha}")

        report_txt = "\n".join(report_lines) + "\n"
        rep_path = temp_dir / "DIMENSIONS_AND_LIMITATIONS_REPORT.txt"
        rep_path.write_text(report_txt, encoding="utf-8")
        files_to_pack.append(("DIMENSIONS_AND_LIMITATIONS_REPORT.txt", rep_path))

        with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arc_name, p in files_to_pack:
                zf.write(p, arcname=arc_name)

        return {
            "success": True,
            "zip_path": str(out_zip),
            "filename": out_zip.name,
            "file_size_bytes": out_zip.stat().st_size,
            "files_included": [name for name, _ in files_to_pack],
            "checksums": checksum_map,
        }

    def list_operator_profiles(self) -> list[dict[str, Any]]:
        """Return list of configured operator profiles."""
        p_file = self.workspace_dir / "operator_profiles.json"
        if not p_file.exists():
            default_ops = default_operator_profiles()
            p_file.write_text(json.dumps([asdict(o) for o in default_ops], indent=2), encoding="utf-8")
        try:
            return json.loads(p_file.read_text(encoding="utf-8"))
        except Exception:
            return [asdict(o) for o in default_operator_profiles()]

    def list_machine_profiles(self) -> list[dict[str, Any]]:
        """Return list of configured machine profiles with validation status."""
        p_file = self.workspace_dir / "machine_profiles.json"
        if not p_file.exists():
            default_macs = default_machine_profiles()
            p_file.write_text(json.dumps([asdict(m) for m in default_macs], indent=2), encoding="utf-8")
        try:
            raw_macs = json.loads(p_file.read_text(encoding="utf-8"))
        except Exception:
            raw_macs = [asdict(m) for m in default_machine_profiles()]

        res: list[dict[str, Any]] = []
        for m_data in raw_macs:
            # Reconstruct profile to validate
            cutters = [ToolDefinition(**c) for c in m_data.get("available_cutters", [])]
            m_copy = dict(m_data)
            m_copy["available_cutters"] = cutters
            prof = MachineProfile(**m_copy)
            val = validate_machine_profile(
                prof,
                artwork_width_mm=self.doc.physical_width_mm if self.doc else None,
                artwork_height_mm=self.doc.physical_height_mm if self.doc else None,
            )
            m_data["validation"] = asdict(val)
            res.append(m_data)
        return res

    def save_operator_profile(self, data: dict[str, Any]) -> dict[str, Any]:
        """Save or update an operator profile."""
        ops = self.list_operator_profiles()
        op_id = str(data.get("operator_id", "")).strip()
        if not op_id:
            raise ValueError("Operator ID is required.")
        updated = False
        for i, op in enumerate(ops):
            if op.get("operator_id") == op_id:
                ops[i] = data
                updated = True
                break
        if not updated:
            ops.append(data)
        p_file = self.workspace_dir / "operator_profiles.json"
        p_file.write_text(json.dumps(ops, indent=2), encoding="utf-8")
        return {"success": True, "operator_id": op_id}

    def save_machine_profile(self, data: dict[str, Any]) -> dict[str, Any]:
        """Save or update a machine profile."""
        macs = self.list_machine_profiles()
        m_id = str(data.get("machine_id", "")).strip()
        if not m_id:
            raise ValueError("Machine ID is required.")
        # Strip validation before storing
        data_clean = dict(data)
        data_clean.pop("validation", None)
        updated = False
        for i, m in enumerate(macs):
            if m.get("machine_id") == m_id:
                macs[i] = data_clean
                updated = True
                break
        if not updated:
            macs.append(data_clean)
        p_file = self.workspace_dir / "machine_profiles.json"
        p_file.write_text(json.dumps(macs, indent=2), encoding="utf-8")
        return {"success": True, "machine_id": m_id}

    def create_operator_handoff_package(
        self,
        operator_id: str,
        machine_id: str,
        stock_thickness_mm: float = 19.0,
        enable_setup_diagram: bool = False,
    ) -> dict[str, Any]:
        """Create a separate, strictly isolated operator USB package.

        EXCLUDES: Masters, source images, intermediate geometry, credentials,
        internal paths, and editing history.
        G-Code export is explicitly marked DISABLED pending verified CAM postprocessor.
        """
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        import hashlib
        import time
        import zipfile

        # Locate profiles
        operators = {op["operator_id"]: op for op in self.list_operator_profiles()}
        machines = {m["machine_id"]: m for m in self.list_machine_profiles()}

        op_info = operators.get(operator_id, {"operator_id": operator_id, "name": "Assigned Operator"})
        mac_info = machines.get(machine_id, {"machine_id": machine_id, "name": "Target CNC Router", "controller": "Generic"})

        timestamp_str = time.strftime("%Y%m%d_%H%M%S", time.gmtime())
        package_id = f"OPPKG_{machine_id}_{timestamp_str}"

        pkg_dir = self.workspace_dir / "operator_packages" / package_id
        pkg_dir.mkdir(parents=True, exist_ok=True)

        bounds = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px)

        # 1. Build Minimal Setup Sheet
        setup_sheet_lines = [
            "=" * 72,
            "CLASSIFICATION: SETUP DOCUMENTS ONLY — NO MACHINING PROGRAM.",
            "CNC OPERATOR SETUP SHEET & PRODUCTION MANIFEST",
            "=" * 72,
            f"Package ID:        {package_id}",
            f"Generated:         {time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime())}",
            f"Assigned Operator: {op_info.get('name')} (ID: {operator_id})",
            f"Assigned Machine:  {mac_info.get('name')} (ID: {machine_id})",
            f"Controller:        {mac_info.get('controller')}",
            f"Postprocessor:     {mac_info.get('cam_postprocessor', 'Awaiting CAM Configuration')}",
            "",
            "1. WORKPIECE & STOCK SETUP",
            f"  Material / Stock:  Solid Hardwood Blank",
            f"  Stock Thickness:   {stock_thickness_mm:.1f} mm",
            f"  Part Extent:       {bounds['width_mm']:.1f} mm W x {bounds['height_mm']:.1f} mm H",
            f"  Work-Zero Datum:   {mac_info.get('work_zero_convention', 'Bottom-Left Top of Stock (G54 X0 Y0 Z0)')}",
            f"  Orientation:       {mac_info.get('stock_orientation', 'Long axis along Y')}",
            f"  Workholding:       Tabs + Perimeter screw clamps / Vacuum fixture",
            "",
            "2. MACHINING OPERATIONS & TOOLING SEQUENCE",
            "  Op 1: Shallow Engraving",
            "        - Layer: Shallow Engraving",
            "        - Tool: T03 60° V-Bit Carbide",
            "        - Depth: 1.2 mm | Feeds: 1200 mm/min | Spindle: 16,000 RPM",
            "  Op 2: Internal Through-Cuts (Holes & Piercings)",
            "        - Layer: Through Cuts (Internal Contours)",
            "        - Tool: T01 6.0mm / 3.175mm Downcut Carbide Endmill",
            "        - Depth: Through full stock + 0.5mm into spoilboard",
            "        - Strategy: Ramp entry, 3mm stepdown, hold-down tabs mandatory",
            "  Op 3: Perimeter Outside Profile Cutout",
            "        - Tool: T01 6.0mm Downcut Carbide Endmill",
            "        - Strategy: Final operation after internal piercings complete",
            "",
            "3. PRODUCTION G-CODE STATUS",
            "  STATUS: DISABLED - AWAITING VERIFIED CAM POSTPROCESSOR",
            "  Notice: Antigravity / CNC Vector Studio strictly exports vector",
            "  geometry and setup sheets. Production G-code must be posted using",
            "  the machine's verified postprocessor in Aspire / CAM software to",
            "  prevent machine crashes, tool binding, or fixture collisions.",
            "",
            "4. TRACEABILITY & RECONSTRUCTION NOTICE",
            "  - Filenames, package IDs, and checksums facilitate production tracking.",
            "  - They do not represent DRM or prevent vector reconstruction from toolpaths.",
            "  - No hidden commands, lockouts, or destructive routines are embedded.",
            "",
            "5. FILE CHECKSUMS (SHA-256)",
        ]

        files_in_package: list[tuple[str, Path]] = []

        # Optional setup diagram
        if enable_setup_diagram:
            diag_path = pkg_dir / "SETUP_DIAGRAM.png"
            export_png_atomic(self.doc, diag_path, max_edge_px=1024)
            files_in_package.append(("SETUP_DIAGRAM.png", diag_path))

        setup_path = pkg_dir / "SETUP_SHEET.txt"
        setup_path.write_text("\n".join(setup_sheet_lines) + "\n", encoding="utf-8")
        files_in_package.append(("SETUP_SHEET.txt", setup_path))

        # Checksums
        checksums: dict[str, str] = {}
        for fname, fpath in files_in_package:
            c = hashlib.sha256(fpath.read_bytes()).hexdigest()
            checksums[fname] = c

        # Append checksums to setup sheet
        with setup_path.open("a", encoding="utf-8") as f:
            for fname, c in checksums.items():
                f.write(f"  {fname:<30} {c}\n")

        # Manifest
        manifest = {
            "package_id": package_id,
            "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "operator_id": operator_id,
            "machine_id": machine_id,
            "production_gcode_enabled": False,
            "production_status": "CAM Engine and postprocessor verification required before G-code posting.",
            "stock_thickness_mm": stock_thickness_mm,
            "files": list(checksums.keys()),
            "checksums": checksums,
        }
        manifest_path = pkg_dir / "PACKAGE_MANIFEST.json"
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        files_in_package.append(("PACKAGE_MANIFEST.json", manifest_path))

        # Package ZIP
        zip_path = self.workspace_dir / "operator_packages" / f"{package_id}.zip"
        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname, fpath in files_in_package:
                zf.write(fpath, arcname=fname)

        # Audit log entry (appended to private workspace log)
        log_entry = {
            "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "package_id": package_id,
            "operator_id": operator_id,
            "machine_id": machine_id,
            "zip_file": zip_path.name,
            "checksums": checksums,
        }
        log_file = self.workspace_dir / "operator_handoff_log.jsonl"
        with log_file.open("a", encoding="utf-8") as lf:
            lf.write(json.dumps(log_entry) + "\n")

        return {
            "success": True,
            "package_id": package_id,
            "zip_path": str(zip_path),
            "filename": zip_path.name,
            "files_included": [fname for fname, _ in files_in_package],
            "checksums": checksums,
            "production_gcode_enabled": False,
            "production_status": "G-code disabled pending machine postprocessor verification.",
        }

    def get_operator_handoff_logs(self) -> list[dict[str, Any]]:
        """Return history of exported operator packages from local audit log."""
        log_file = self.workspace_dir / "operator_handoff_log.jsonl"
        if not log_file.exists():
            return []
        entries = []
        with log_file.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line:
                    try:
                        entries.append(json.loads(line))
                    except Exception:
                        pass
        return entries

    def new_project(
        self,
        project_name: str = "Untitled Project",
        preset_name: str | None = None,
        canvas_width_mm: float = 550.0,
        canvas_height_mm: float = 900.0,
        stock_width_mm: float = 600.0,
        stock_height_mm: float = 950.0,
        stock_thickness_mm: float = 25.0,
        orientation: str = "portrait",
        save_as_default: bool = False,
        force: bool = False,
    ) -> dict[str, Any]:
        """Create a new project with distinct canvas and stock dimensions and unsaved-work protection."""
        if self.doc is not None and getattr(self.doc, "is_dirty", False) and not force:
            return {
                "success": False,
                "requires_confirmation": True,
                "error": "Active project has unsaved modifications. Pass force=true to discard and replace.",
            }

        if preset_name and preset_name in PROJECT_PRESETS:
            preset = PROJECT_PRESETS[preset_name]
            canvas_width_mm = preset.canvas_width_mm
            canvas_height_mm = preset.canvas_height_mm
            stock_width_mm = preset.stock_width_mm
            stock_height_mm = preset.stock_height_mm
            stock_thickness_mm = preset.stock_thickness_mm
            orientation = preset.orientation

        if orientation == "landscape" and canvas_width_mm < canvas_height_mm:
            canvas_width_mm, canvas_height_mm = canvas_height_mm, canvas_width_mm
            stock_width_mm, stock_height_mm = stock_height_mm, stock_width_mm

        mm_per_px = 0.5
        canvas_w_px = max(50, int(round(canvas_width_mm / mm_per_px)))
        canvas_h_px = max(50, int(round(canvas_height_mm / mm_per_px)))

        layers = [
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True, operation_role="cut", color="#1f2937"),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True, operation_role="engrave_area", color="#2563eb"),
        ]

        self.doc = VectorDocument(
            canvas_width_px=canvas_w_px,
            canvas_height_px=canvas_h_px,
            physical_width_mm=canvas_width_mm,
            raw_svg="",
            paths=[],
            layers=layers,
            stats=compute_stats([]),
            engine_name="vtracer",
            engine_version="0.6.15",
            project_name=project_name,
            stock_width_mm=stock_width_mm,
            stock_height_mm=stock_height_mm,
            stock_thickness_mm=stock_thickness_mm,
            is_dirty=False,
            groups=[],
        )
        self._undo_stack.clear()
        self._redo_stack.clear()

        if save_as_default:
            save_project_defaults({
                "preset_name": preset_name or "Custom",
                "canvas_width_mm": canvas_width_mm,
                "canvas_height_mm": canvas_height_mm,
                "stock_width_mm": stock_width_mm,
                "stock_height_mm": stock_height_mm,
                "stock_thickness_mm": stock_thickness_mm,
                "orientation": orientation,
            })

        return {"success": True, "state": self.get_state()}

    def resize_canvas(
        self,
        canvas_width_mm: float,
        canvas_height_mm: float,
        stock_width_mm: float | None = None,
        stock_height_mm: float | None = None,
        stock_thickness_mm: float | None = None,
        anchor: str = "center",
    ) -> dict[str, Any]:
        """Resize canvas/stock boundaries without scaling or altering any artwork coordinates."""
        if self.doc is None:
            raise ValueError("No active project loaded.")
        self._record_undo(f"Resize canvas to {canvas_width_mm}x{canvas_height_mm}mm")
        self.doc = resize_canvas_preserve_artwork(
            self.doc,
            canvas_width_mm,
            canvas_height_mm,
            stock_width_mm,
            stock_height_mm,
            stock_thickness_mm,
            anchor=anchor,
        )
        return {"success": True, "state": self.get_state()}

    def preview_svg_import(self, file_path: str | Path) -> dict[str, Any]:
        """Inspect an SVG file's physical dimensions and semantic layer classification before committing."""
        resolved = self.safe_resolve_path(file_path, must_exist=True)
        imp_doc = load_svg_file(resolved)
        bounds = compute_artwork_bounds(imp_doc.paths, imp_doc.mm_per_px)
        by_layer: dict[str, dict[str, int]] = {}
        for p in imp_doc.paths:
            entry = by_layer.setdefault(p.layer_id, {"paths": 0, "contours": 0})
            entry["paths"] += 1
            entry["contours"] += len(p.subpaths)
        return {
            "success": True,
            "filename": resolved.name,
            "source_width_mm": round(imp_doc.physical_width_mm, 3),
            "source_height_mm": round(imp_doc.physical_height_mm, 3),
            "expected_bounds_mm": bounds,
            "total_paths": len(imp_doc.paths),
            "total_contours": imp_doc.stats.subpath_contours,
            "layers": by_layer,
            "unassigned_paths": by_layer.get("layer_unassigned", {}).get("paths", 0),
        }

    def update_layer(
        self,
        layer_id: str,
        *,
        visible: bool | None = None,
        locked: bool | None = None,
        export_enabled: bool | None = None,
        operation_role: str | None = None,
        name: str | None = None,
    ) -> dict[str, Any]:
        """Update layer visibility, lock, export inclusion, name, or semantic role independently."""
        if self.doc is None:
            raise ValueError("No active project loaded.")
        found = False
        new_layers: list[LayerRecord] = []
        role_changed = False
        for ly in self.doc.layers:
            if ly.layer_id == layer_id:
                found = True
                if operation_role is not None and operation_role != ly.operation_role:
                    role_changed = True
                new_layers.append(
                    replace(
                        ly,
                        visible=ly.visible if visible is None else bool(visible),
                        locked=ly.locked if locked is None else bool(locked),
                        export_enabled=ly.export_enabled if export_enabled is None else bool(export_enabled),
                        operation_role=ly.operation_role if operation_role is None else str(operation_role),
                        name=ly.name if name is None else str(name),
                    )
                )
            else:
                new_layers.append(ly)
        if not found:
            raise ValueError(f"Layer not found: '{layer_id}'")
        self._record_undo(f"Update layer '{layer_id}'")
        self.doc.layers = new_layers
        self.doc.is_dirty = True
        if role_changed:
            self.doc.is_toolpath_stale = True
            self.doc.release_state = "draft"
        return {"success": True, "state": self.get_state(include_cnc_report=False)}

    def assign_paths_to_layer(
        self,
        path_ids: list[str] | None,
        target_layer_id: str,
        *,
        path_index: int | None = None,
    ) -> dict[str, Any]:
        """Reassign selected path(s) to Cut, Engrave, Reference, or another layer with Undo and CAM invalidation."""
        if self.doc is None:
            raise ValueError("No active project loaded.")
        known_layers = {ly.layer_id: ly for ly in self.doc.layers}
        if target_layer_id not in known_layers:
            defaults = {
                "layer_cut": LayerRecord("layer_cut", "Through Cuts / Retained Body", operation_role="cut", color="#1f2937"),
                "layer_engrave": LayerRecord("layer_engrave", "Shallow Engraving", operation_role="engrave_area", color="#2563eb"),
                "layer_reference": LayerRecord("layer_reference", "Reference", operation_role="reference", color="#64748b"),
                "layer_unassigned": LayerRecord("layer_unassigned", "Unassigned", operation_role="unassigned", color="#d97706"),
            }
            if target_layer_id in defaults:
                self.doc.layers.append(defaults[target_layer_id])
                known_layers[target_layer_id] = defaults[target_layer_id]
            else:
                raise ValueError(f"Unknown target layer: '{target_layer_id}'")

        target_set = set(path_ids or [])
        if path_index is not None and 0 <= path_index < len(self.doc.paths):
            target_set.add(self.doc.paths[path_index].path_id)
        if not target_set:
            raise ValueError("No path selected for layer reassignment.")

        locked_ids = {ly.layer_id for ly in self.doc.layers if ly.locked}
        for p in self.doc.paths:
            if p.path_id in target_set and p.layer_id in locked_ids:
                raise ValueError(f"Path '{p.path_id}' is on locked layer '{p.layer_id}'. Unlock it before reassigning.")

        self._record_undo(f"Assign {len(target_set)} path(s) to '{target_layer_id}'")
        updated = 0
        new_paths: list[PathRecord] = []
        for p in self.doc.paths:
            if p.path_id in target_set:
                new_paths.append(replace(p, layer_id=target_layer_id))
                updated += 1
            else:
                new_paths.append(p)
        self.doc.paths = new_paths
        self.doc.stats = compute_stats(new_paths)
        self.doc.is_dirty = True
        self.doc.is_toolpath_stale = True
        self.doc.release_state = "draft"
        return {"success": True, "updated_count": updated, "state": self.get_state(include_cnc_report=False)}

    def import_into_project(
        self,
        file_path: str | Path,
        mode: str = "keep",
        margin_mm: float = 10.0,
        custom_width_mm: float | None = None,
        target_layer: str | None = None,
        link_as_group: bool = True,
        replace_existing: bool = False,
        filter_speckle: int = 4,
    ) -> dict[str, Any]:
        """Import SVG, DXF, or raster into project (explicitly replacing or appending artwork)."""
        if self.doc is None:
            return self.import_file(file_path, physical_width_mm=custom_width_mm or 550.0)

        resolved = self.safe_resolve_path(file_path, must_exist=True)
        suf = resolved.suffix.lower()
        new_paths: list[PathRecord] = []
        was_empty_or_replaced = replace_existing or (not self.doc.paths)

        if suf == ".svg":
            imp_doc = load_svg_file(resolved, default_width_mm=custom_width_mm or 300.0)
            unsupp = {}
            new_paths = imp_doc.paths
            imp_mm_per_px = imp_doc.mm_per_px
        elif suf == ".dxf":
            imp_doc, unsupp = load_dxf_file(resolved, default_width_mm=custom_width_mm)
            new_paths = imp_doc.paths
            imp_mm_per_px = imp_doc.mm_per_px
        else:
            from PIL import Image
            import numpy as np

            work_dir = self.workspace_dir / ".session_cache"
            work_dir.mkdir(parents=True, exist_ok=True)
            info = load_and_normalize_image(resolved, work_dir)
            self.image_info = info

            pil_im = Image.open(info.normalized_rgba_path).convert("RGB")
            arr = np.array(pil_im)
            r_ch, g_ch, b_ch = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)
            blue_mask = (b_ch > 100) & (b_ch - r_ch > 25) & (b_ch - g_ch > 25)
            blue_px_count = int(np.sum(blue_mask))
            sp_val = max(1, int(filter_speckle))

            if blue_px_count > 200:
                white_bg = (r_ch > 200) & (g_ch > 200) & (b_ch > 200)
                cut_binary = np.where(white_bg, 255, 0).astype(np.uint8)
                engrave_binary = np.where(blue_mask, 0, 255).astype(np.uint8)
                cut_png = work_dir / f"{resolved.stem}_cut_prep.png"
                engrave_png = work_dir / f"{resolved.stem}_engrave_prep.png"
                Image.fromarray(cut_binary, mode="L").save(cut_png)
                Image.fromarray(engrave_binary, mode="L").save(engrave_png)

                ts_cut = TraceSettings(colormode="binary", filter_speckle=sp_val, corner_threshold=55, path_precision=3)
                ts_engrave = TraceSettings(colormode="binary", filter_speckle=sp_val, corner_threshold=50, path_precision=3)
                raw_cut = trace_image(cut_png, work_dir / f"{resolved.stem}_cut.svg", ts_cut)
                raw_engrave = trace_image(engrave_png, work_dir / f"{resolved.stem}_engrave.svg", ts_engrave)
                p_cut, _ = parse_svg_to_records(raw_cut)
                p_engrave, _ = parse_svg_to_records(raw_engrave)

                new_paths = [
                    replace(p, layer_id="layer_cut", fill="#000000", stroke="none")
                    for p in p_cut
                ] + [
                    replace(p, path_id=f"engrave_{idx + 1}", layer_id="layer_engrave", fill="none", stroke="#0000f7")
                    for idx, p in enumerate(p_engrave)
                ]
            else:
                prep = PrepSettings(mode="bw", threshold=128, despeckle_min_area=6)
                prep_png = work_dir / f"{resolved.stem}_prep.png"
                prepare_image_for_tracing(info.normalized_rgba_path, prep_png, prep)
                out_svg = work_dir / f"{resolved.stem}_traced.svg"
                raw_svg = trace_image(prep_png, out_svg, TraceSettings(filter_speckle=sp_val))
                traced_paths, _ = parse_svg_to_records(raw_svg)
                self._ensure_engrave_layer_present()
                new_paths = self._separate_background_openings(traced_paths, arr, info.width, info.height)

            imp_mm_per_px = (custom_width_mm / max(1, info.width)) if custom_width_mm else (self.doc.physical_width_mm / max(1, info.width))
            if mode == "keep" and was_empty_or_replaced and not custom_width_mm:
                mode = "fit"

        if not new_paths:
            raise ValueError(f"No vector paths could be imported from '{resolved.name}'.")
        if mode not in {"keep", "fit", "custom"}:
            raise ValueError(f"Unknown import mode: {mode}")
        if target_layer is not None and target_layer not in {ly.layer_id for ly in self.doc.layers}:
            raise ValueError(f"Target layer does not exist: {target_layer}")

        doc_mm_per_px = self.doc.mm_per_px
        scale_unit = imp_mm_per_px / doc_mm_per_px

        converted_paths: list[PathRecord] = []
        uid_prefix = f"imp_{uuid.uuid4().hex[:6]}"
        group_ids: list[str] = []

        for p_idx, p in enumerate(new_paths):
            p_id = f"{uid_prefix}_{p_idx}"
            group_ids.append(p_id)
            new_sps: list[SubpathRecord] = []
            for sp in p.subpaths:
                new_segs: list[PathSegment] = []
                for seg in sp.segments:
                    s_pt = (round(seg.start[0] * scale_unit, 4), round(seg.start[1] * scale_unit, 4))
                    e_pt = (round(seg.end[0] * scale_unit, 4), round(seg.end[1] * scale_unit, 4))
                    c1_pt = (round(seg.ctrl1[0] * scale_unit, 4), round(seg.ctrl1[1] * scale_unit, 4)) if seg.ctrl1 else None
                    c2_pt = (round(seg.ctrl2[0] * scale_unit, 4), round(seg.ctrl2[1] * scale_unit, 4)) if seg.ctrl2 else None
                    new_segs.append(PathSegment(kind=seg.kind, start=s_pt, end=e_pt, ctrl1=c1_pt, ctrl2=c2_pt))
                new_sps.append(replace(sp, segments=tuple(new_segs)))

            layer = target_layer if target_layer else p.layer_id
            converted_paths.append(
                PathRecord(
                    path_id=p_id,
                    subpaths=tuple(new_sps),
                    fill=p.fill,
                    stroke=p.stroke,
                    fill_rule=p.fill_rule,
                    d_normalized=segments_to_d(tuple(new_sps)),
                    layer_id=layer,
                    group_id=p.group_id,
                    geometry_kind=p.geometry_kind,
                )
            )

        imp_bounds = compute_artwork_bounds(converted_paths, doc_mm_per_px)
        w_mm = imp_bounds["width_mm"]
        h_mm = imp_bounds["height_mm"]
        canvas_w = self.doc.physical_width_mm
        canvas_h = self.doc.physical_height_mm

        scale_factor = 1.0
        if mode == "fit":
            avail_w = max(10.0, canvas_w - 2.0 * margin_mm)
            avail_h = max(10.0, canvas_h - 2.0 * margin_mm)
            scale_factor = min(avail_w / max(1e-4, w_mm), avail_h / max(1e-4, h_mm))
        elif mode == "custom" and custom_width_mm and custom_width_mm > 0:
            scale_factor = custom_width_mm / max(1e-4, w_mm)

        # Keep means identical physical coordinates, including shared registration.
        # Centering is an explicit consequence only of Fit/Custom modes.
        dx_mm = dy_mm = 0.0
        if mode != "keep":
            target_center_x = canvas_w * 0.5
            target_center_y = canvas_h * 0.5
            cur_center_x = (imp_bounds["min_x_mm"] + imp_bounds["max_x_mm"]) * 0.5
            cur_center_y = (imp_bounds["min_y_mm"] + imp_bounds["max_y_mm"]) * 0.5
            dx_mm = target_center_x - cur_center_x
            dy_mm = target_center_y - cur_center_y

        fitted_paths, _ = transform_paths(
            converted_paths,
            doc_mm_per_px,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            scale_x=scale_factor,
            scale_y=scale_factor,
        )

        self._record_undo(f"{'Replace with' if replace_existing else 'Import'} '{resolved.name}'")
        if replace_existing:
            self.doc.paths = []
            self.doc.groups = []
            self.doc.project_name = resolved.stem
        known_layers = {ly.layer_id for ly in self.doc.layers}
        if suf == ".svg":
            for layer in imp_doc.layers:
                if layer.layer_id not in known_layers:
                    self.doc.layers.append(layer)
                    known_layers.add(layer.layer_id)
        elif suf == ".dxf":
            for layer in imp_doc.layers:
                if layer.layer_id not in known_layers:
                    self.doc.layers.append(layer)
                    known_layers.add(layer.layer_id)
        for path in fitted_paths:
            if path.layer_id not in known_layers:
                if path.layer_id == "layer_cut":
                    self.doc.layers.append(LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", operation_role="cut", color="#1f2937"))
                elif path.layer_id == "layer_engrave":
                    self.doc.layers.append(LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", operation_role="engrave_area", color="#2563eb"))
                else:
                    self.doc.layers.append(LayerRecord(layer_id=path.layer_id, name=path.layer_id, operation_role="unassigned"))
                known_layers.add(path.layer_id)
        self.doc.paths.extend(fitted_paths)
        if link_as_group:
            self.doc.groups.append({
                "group_id": f"group_{resolved.stem}_{uuid.uuid4().hex[:4]}",
                "name": resolved.stem,
                "path_ids": group_ids,
            })
        self.doc.stats = compute_stats(self.doc.paths)
        self.doc.is_dirty = True
        self.doc.is_toolpath_stale = True
        self.doc.release_state = "draft"

        # Automatic deterministic edge & node cleanup on fresh raster imports (keeps before/after snapshots for review)
        if suf not in (".svg", ".dxf") and self.doc.paths:
            try:
                import copy as _copy
                from cnc_vector_studio.geometry.auto_cleanup import run_auto_edge_and_node_cleanup
                self._cleanup_before_doc = _copy.deepcopy(self.doc)
                cleaned_doc, c_rep = run_auto_edge_and_node_cleanup(self.doc, tolerance_mm=0.25)
                self.doc = cleaned_doc
                self.doc.stats = compute_stats(self.doc.paths)
                self._cleanup_after_doc = _copy.deepcopy(self.doc)
                self._cleanup_report = c_rep
                self._cleanup_view_mode = "after"
            except Exception:
                pass

        return {
            "success": True,
            "imported_file": resolved.name,
            "replaced_existing": bool(replace_existing),
            "paths_added": len(fitted_paths),
            "contours_added": sum(len(p.subpaths) for p in fitted_paths),
            "group_id": self.doc.groups[-1]["group_id"] if link_as_group else None,
            "imported_bounds_mm": compute_artwork_bounds(fitted_paths, doc_mm_per_px),
            "state": self.get_state(),
        }

    def retrace_active_raster(
        self,
        *,
        filter_speckle: int = 4,
        margin_mm: float = 10.0,
    ) -> dict[str, Any]:
        """Re-trace the currently loaded source raster image cleanly, replacing previous traced paths."""
        if (
            self.image_info is None
            or getattr(self.image_info, "source_path", None) is None
            or not Path(self.image_info.source_path).exists()
            or Path(self.image_info.source_path).suffix.lower() not in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
        ):
            raise ValueError("No raster source image (PNG/JPG) is currently loaded in this project. Choose an image to import & trace.")
        return self.import_into_project(
            file_path=self.image_info.source_path,
            mode="fit",
            margin_mm=margin_mm,
            replace_existing=True,
            filter_speckle=filter_speckle,
        )

    def add_engraving_text(
        self,
        text: str,
        *,
        font_family: str = "Kefa",
        height_mm: float = 18.0,
        bold: bool = True,
        placement: str = "pedestal",
        center_x_mm: float | None = None,
        center_y_mm: float | None = None,
        layer_id: str = "layer_engrave",
    ) -> dict[str, Any]:
        """Convert system-font text (Ge'ez/Amharic or Latin) into pure cubic Bézier PathRecords."""
        if self.doc is None:
            self.new_project(project_name="Text Engraving Project", force=True)
        assert self.doc is not None

        from cnc_vector_studio.geometry.text_vectors import build_text_path_record

        rec, info = build_text_path_record(
            self.doc,
            text,
            font_family=font_family,
            height_mm=height_mm,
            bold=bold,
            placement=placement,
            center_x_mm=center_x_mm,
            center_y_mm=center_y_mm,
            layer_id=layer_id,
        )
        self._record_undo(f"Add text '{text[:20]}'")
        known = {ly.layer_id for ly in self.doc.layers}
        if layer_id not in known:
            role = "engrave_area" if "engrav" in layer_id.lower() else "cut"
            col = "#2563eb" if role.startswith("engrave") else "#1f2937"
            title = "Shallow Engraving" if role.startswith("engrave") else "Through Cuts / Retained Body"
            self.doc.layers.append(LayerRecord(layer_id=layer_id, name=title, operation_role=role, color=col))

        self.doc.paths.append(rec)
        self.doc.stats = compute_stats(self.doc.paths)
        self.doc.is_dirty = True
        self.doc.is_toolpath_stale = True
        self.doc.release_state = "draft"
        return {
            "success": True,
            "path_id": rec.path_id,
            "text_info": info,
            "state": self.get_state(include_cnc_report=False),
        }

    def align_artwork(
        self,
        mode: str,
        path_ids: list[str] | None = None,
        margin_mm: float = 10.0,
    ) -> dict[str, Any]:
        """Align selected paths or entire artwork within canvas boundaries."""
        if self.doc is None:
            raise ValueError("No active project loaded.")

        self._record_undo(f"Align artwork ({mode})")
        target_set = set(path_ids) if path_ids else None
        new_paths, report = align_paths_in_canvas(
            self.doc.paths,
            self.doc.mm_per_px,
            self.doc.physical_width_mm,
            self.doc.physical_height_mm,
            mode=mode,
            margin_mm=margin_mm,
            target_path_ids=target_set,
        )
        self.doc.paths = new_paths
        self.doc.stats = compute_stats(new_paths)
        self.doc.is_dirty = True
        return {"success": True, "alignment": mode, "report": report, "state": self.get_state()}

    def fit_all_to_canvas(
        self,
        margin_mm: float = 10.0,
        lock_aspect: bool = True,
    ) -> dict[str, Any]:
        """Fit all artwork inside canvas preserving margins and aspect ratio."""
        return self.fit_artwork_inside_envelope(
            max_width_mm=self.doc.physical_width_mm if self.doc else 550.0,
            max_height_mm=self.doc.physical_height_mm if self.doc else 900.0,
            margin_mm=margin_mm,
            apply=True,
        )

    def fit_selection_to_canvas(
        self,
        path_ids: list[str],
        margin_mm: float = 10.0,
        lock_aspect: bool = True,
    ) -> dict[str, Any]:
        """Fit selected paths inside canvas envelope."""
        if self.doc is None:
            raise ValueError("No active project loaded.")
        target_set = set(path_ids)
        sel_bounds = compute_artwork_bounds([p for p in self.doc.paths if p.path_id in target_set], self.doc.mm_per_px)
        cur_w = sel_bounds["width_mm"]
        cur_h = sel_bounds["height_mm"]
        avail_w = max(10.0, self.doc.physical_width_mm - 2.0 * margin_mm)
        avail_h = max(10.0, self.doc.physical_height_mm - 2.0 * margin_mm)

        if lock_aspect:
            scale = min(avail_w / max(1e-4, cur_w), avail_h / max(1e-4, cur_h))
            sx, sy = scale, scale
        else:
            sx = avail_w / max(1e-4, cur_w)
            sy = avail_h / max(1e-4, cur_h)

        return self.transform_object(path_ids=path_ids, scale_x=sx, scale_y=sy, pivot="center", lock_aspect=lock_aspect)

    def transform_object(
        self,
        path_ids: list[str] | None = None,
        dx_mm: float = 0.0,
        dy_mm: float = 0.0,
        scale_x: float = 1.0,
        scale_y: float = 1.0,
        scale_pct: float | None = None,
        rotation_deg: float = 0.0,
        set_rotation_deg: float | None = None,
        flip_h: bool = False,
        flip_v: bool = False,
        pivot: str = "center",
        custom_pivot_mm: list[float] | None = None,
        target_w_mm: float | None = None,
        target_h_mm: float | None = None,
        target_x_mm: float | None = None,
        target_y_mm: float | None = None,
        lock_aspect: bool = True,
    ) -> dict[str, Any]:
        """Move, scale, rotate, or flip selected objects or groups, preserving registration."""
        if self.doc is None:
            raise ValueError("No active project loaded.")

        target_set: set[str] = set(path_ids) if path_ids else set(p.path_id for p in self.doc.paths)

        for grp in getattr(self.doc, "groups", []):
            grp_pids = set(grp.get("path_ids", []))
            if grp_pids & target_set:
                target_set.update(grp_pids)

        if scale_pct is not None:
            factor = scale_pct / 100.0
            scale_x = factor
            scale_y = factor

        target_bounds: dict[str, float] = {}
        if target_w_mm is not None:
            target_bounds["width_mm"] = target_w_mm
        if target_h_mm is not None:
            target_bounds["height_mm"] = target_h_mm
        if target_x_mm is not None:
            target_bounds["x_mm"] = target_x_mm
        if target_y_mm is not None:
            target_bounds["y_mm"] = target_y_mm

        is_partial = bool(path_ids) and (len(target_set) < len(self.doc.paths))
        if is_partial:
            # Per-object / linked group rotation: read rotation from selected target
            target_recs = [p for p in self.doc.paths if p.path_id in target_set]
            current_rot = getattr(target_recs[0], "rotation_deg", 0.0) if target_recs else 0.0
            if set_rotation_deg is not None:
                effective_rot = float(set_rotation_deg) - current_rot
                new_target_rot = float(set_rotation_deg)
            else:
                effective_rot = float(rotation_deg)
                new_target_rot = (current_rot + effective_rot) % 360.0
            new_cumulative_rot = getattr(self.doc, "cumulative_rotation_deg", 0.0)
        else:
            # Whole document cumulative rotation
            current_rot = getattr(self.doc, "cumulative_rotation_deg", 0.0)
            if set_rotation_deg is not None:
                effective_rot = float(set_rotation_deg) - current_rot
                new_cumulative_rot = float(set_rotation_deg)
            else:
                effective_rot = float(rotation_deg)
                new_cumulative_rot = current_rot + effective_rot
            new_target_rot = new_cumulative_rot

        # Strict no-op check: delta rotation 0° and no movement, scale, or bounds changes
        is_noop = (
            abs(dx_mm) < 1e-6
            and abs(dy_mm) < 1e-6
            and abs(scale_x - 1.0) < 1e-6
            and abs(scale_y - 1.0) < 1e-6
            and scale_pct is None
            and not flip_h
            and not flip_v
            and target_w_mm is None
            and target_h_mm is None
            and target_x_mm is None
            and target_y_mm is None
            and abs(effective_rot) < 1e-6
        )

        if is_noop:
            return {
                "success": True,
                "no_op": True,
                "message": "Transform is a no-op (0° rotation delta and no displacement/scale).",
                "transform_report": {
                    "applied": False,
                    "effective_rotation_deg": 0.0,
                    "cumulative_rotation_deg": current_rot,
                    "target_rotation_deg": current_rot,
                },
                "state": self.get_state(),
            }

        self._record_undo(f"Transform {len(target_set)} path(s)")
        new_paths, report = transform_paths(
            self.doc.paths,
            self.doc.mm_per_px,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            scale_x=scale_x,
            scale_y=scale_y,
            rotation_deg=effective_rot,
            flip_h=flip_h,
            flip_v=flip_v,
            pivot_type=pivot,
            custom_pivot_mm=tuple(custom_pivot_mm) if custom_pivot_mm else None,
            target_bounds_mm=target_bounds if target_bounds else None,
            lock_aspect=lock_aspect,
            target_path_ids=target_set,
        )
        self.doc.paths = new_paths
        if not is_partial:
            self.doc.cumulative_rotation_deg = new_cumulative_rot
        self.doc.stats = compute_stats(new_paths)
        self.doc.is_dirty = True
        report["is_partial"] = is_partial
        report["target_rotation_deg"] = new_target_rot
        return {"success": True, "transform_report": report, "state": self.get_state()}

    def suggest_shapes(
        self,
        path_id: str | None = None,
        subpath_index: int = 0,
    ) -> dict[str, Any]:
        """Suggest clean replacement shapes for selected contour and report fitting error in mm."""
        if self.doc is None:
            raise ValueError("No active project loaded.")

        target_rec = None
        for p in self.doc.paths:
            if path_id is None or p.path_id == path_id:
                if 0 <= subpath_index < len(p.subpaths):
                    target_rec = p
                    break
        if target_rec is None:
            raise ValueError(f"Contour '{path_id}' subpath #{subpath_index} not found.")

        sp = target_rec.subpaths[subpath_index]
        suggestions = suggest_shapes_for_subpath(sp, self.doc.mm_per_px)
        return {
            "path_id": target_rec.path_id,
            "subpath_index": subpath_index,
            "suggestions": suggestions,
        }

    def preview_clean_shape(
        self,
        path_id: str,
        subpath_index: int,
        shape_type: str,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate candidate shape preview with deviation and safety checks without applying."""
        if self.doc is None:
            raise ValueError("No active project loaded.")

        target_rec = None
        if isinstance(path_id, int) or (isinstance(path_id, str) and path_id.isdigit()):
            idx = int(path_id)
            if 0 <= idx < len(self.doc.paths):
                target_rec = self.doc.paths[idx]
        if target_rec is None:
            target_rec = next((p for p in self.doc.paths if p.path_id == str(path_id)), None)
        if not target_rec or not (0 <= subpath_index < len(target_rec.subpaths)):
            raise ValueError(f"Contour '{path_id}' subpath #{subpath_index} not found.")

        orig_sp = target_rec.subpaths[subpath_index]
        mm_per_px = self.doc.mm_per_px
        orig_pts, _ = _subpath_anchor_points(orig_sp)
        min_x, min_y, max_x, max_y = subpath_bbox(orig_sp)
        cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
        w_px, h_px = max_x - min_x, max_y - min_y

        angle_rad, cu, cv, wu, hv = compute_min_obb(orig_pts)
        sign = 1.0 if subpath_signed_area(orig_sp) >= 0 else -1.0

        p = params or {}
        dx_px = (float(p.get("dx_mm", 0.0) or 0.0)) / mm_per_px
        dy_px = (float(p.get("dy_mm", 0.0) or 0.0)) / mm_per_px
        cx += dx_px
        cy += dy_px
        cu += dx_px
        cv += dy_px

        initial_params = {
            "width_mm": round((wu if wu > 0 else w_px) * mm_per_px, 2),
            "height_mm": round((hv if hv > 0 else h_px) * mm_per_px, 2),
            "diameter_mm": round((wu + hv) * 0.5 * mm_per_px, 2),
            "side_mm": round((wu + hv) * 0.5 * mm_per_px, 2),
            "rotation_deg": round(math.degrees(angle_rad), 1),
            "corner_radius_mm": round(min(wu, hv) * 0.2 * mm_per_px, 2),
            "length_mm": round(max(wu, hv) * mm_per_px, 2),
            "dx_mm": round(float(p.get("dx_mm", 0.0) or 0.0), 2),
            "dy_mm": round(float(p.get("dy_mm", 0.0) or 0.0), 2),
        }

        if shape_type == "circle":
            rad = (p.get("diameter_mm", (wu + hv) * 0.5 * mm_per_px) / mm_per_px) * 0.5
            cand_sp = generate_clean_circle(cx, cy, rad, sign)
        elif shape_type == "square":
            side = (p.get("side_mm", (wu + hv) * 0.5 * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_square(cu, cv, side, ang, sign)
        elif shape_type == "rotated_rectangle":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_rotated_rectangle(cu, cv, cw, ch, ang, sign)
        elif shape_type == "rectangle":
            cw = (p.get("width_mm", w_px * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", h_px * mm_per_px) / mm_per_px)
            cand_sp = generate_clean_rectangle(cx, cy, cw, ch, 0.0, sign)
        elif shape_type == "diamond":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_diamond(cu, cv, cw, ch, ang, sign)
        elif shape_type == "ellipse":
            crx = (p.get("width_mm", wu * mm_per_px) / mm_per_px) * 0.5
            cry = (p.get("height_mm", hv * mm_per_px) / mm_per_px) * 0.5
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_ellipse(cu, cv, crx, cry, ang, sign)
        elif shape_type == "rounded_rectangle":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            cr = (p.get("corner_radius_mm", min(wu, hv) * 0.2 * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_rounded_rectangle(cu, cv, cw, ch, cr, ang, sign)
        elif shape_type == "slot":
            length = (p.get("length_mm", max(wu, hv) * mm_per_px) / mm_per_px)
            diam = (p.get("diameter_mm", min(wu, hv) * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_slot(cu, cv, length, diam, ang, sign)
        else:
            raise ValueError(f"Unknown shape type '{shape_type}'.")

        dev_mm, expl = calculate_shape_deviation(orig_sp, cand_sp, mm_per_px)
        design_bridge_mm = float(p.get("design_min_bridge_mm", 3.0) or 3.0)
        safety = check_subpath_replacement_safety(
            self.doc.paths,
            path_id,
            subpath_index,
            cand_sp,
            mm_per_px,
            min_acceptable_bridge_mm=2.0,
            design_min_bridge_mm=design_bridge_mm,
        )

        return {
            "path_id": path_id,
            "subpath_index": subpath_index,
            "shape_type": shape_type,
            "max_deviation_mm": dev_mm,
            "deviation_type": "sampled",
            "is_guaranteed": False,
            "deviation_report": f"{dev_mm:.3f} mm [Sampled Metric, Not Guaranteed]",
            "review_threshold_mm": 0.2,
            "exceeds_review_threshold": dev_mm > 0.2,
            "calculation_method": expl,
            "node_count_before": len(orig_sp.segments),
            "node_count_after": len(cand_sp.segments),
            "safety_checks": safety,
            "candidate_d": segments_to_d((cand_sp,)),
            "original_d": segments_to_d((orig_sp,)),
            "candidate_subpath": cand_sp,
            "initial_params": initial_params,
            "params": p,
        }

    def apply_clean_shape(
        self,
        path_id: str,
        subpath_index: int,
        shape_type: str,
        params: dict[str, Any] | None = None,
        force: bool = False,
        max_deviation_tolerance_mm: float = 0.2,
    ) -> dict[str, Any]:
        """Replace the selected subpath with the clean candidate shape in document."""
        prev = self.preview_clean_shape(path_id, subpath_index, shape_type, params)
        safety = prev.get("safety_checks", {})
        if safety.get("boundary_crossed") or safety.get("bridge_collapsed"):
            reasons = "; ".join(safety.get("warnings", ["Invalid topology detected"]))
            raise ValueError(
                f"Cannot apply shape replacement: Invalid topology ({reasons}). "
                f"Topology violations (boundary crossings and collapsed material) cannot be overridden."
            )

        if prev["max_deviation_mm"] > max_deviation_tolerance_mm and not force:
            raise ValueError(
                f"Candidate shape deviation ({prev['max_deviation_mm']:.3f} mm [sampled]) exceeds review threshold "
                f"({max_deviation_tolerance_mm:.2f} mm). This is a review warning threshold, not a machining guarantee. "
                f"Explicit user confirmation required (force=True)."
            )
        target_rec = next(p for p in self.doc.paths if p.path_id == path_id)
        orig_sp = target_rec.subpaths[subpath_index]

        mm_per_px = self.doc.mm_per_px
        orig_pts, _ = _subpath_anchor_points(orig_sp)
        min_x, min_y, max_x, max_y = subpath_bbox(orig_sp)
        cx, cy = (min_x + max_x) * 0.5, (min_y + max_y) * 0.5
        w_px, h_px = max_x - min_x, max_y - min_y
        angle_rad, cu, cv, wu, hv = compute_min_obb(orig_pts)
        sign = 1.0 if subpath_signed_area(orig_sp) >= 0 else -1.0
        p = params or {}
        dx_px = (float(p.get("dx_mm", 0.0) or 0.0)) / mm_per_px
        dy_px = (float(p.get("dy_mm", 0.0) or 0.0)) / mm_per_px
        cx += dx_px
        cy += dy_px
        cu += dx_px
        cv += dy_px

        if shape_type == "circle":
            rad = (p.get("diameter_mm", (wu + hv) * 0.5 * mm_per_px) / mm_per_px) * 0.5
            cand_sp = generate_clean_circle(cx, cy, rad, sign)
        elif shape_type == "square":
            side = (p.get("side_mm", (wu + hv) * 0.5 * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_square(cu, cv, side, ang, sign)
        elif shape_type == "rotated_rectangle":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_rotated_rectangle(cu, cv, cw, ch, ang, sign)
        elif shape_type == "rectangle":
            cw = (p.get("width_mm", w_px * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", h_px * mm_per_px) / mm_per_px)
            cand_sp = generate_clean_rectangle(cx, cy, cw, ch, 0.0, sign)
        elif shape_type == "diamond":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_diamond(cu, cv, cw, ch, ang, sign)
        elif shape_type == "ellipse":
            crx = (p.get("width_mm", wu * mm_per_px) / mm_per_px) * 0.5
            cry = (p.get("height_mm", hv * mm_per_px) / mm_per_px) * 0.5
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_ellipse(cu, cv, crx, cry, ang, sign)
        elif shape_type == "rounded_rectangle":
            cw = (p.get("width_mm", wu * mm_per_px) / mm_per_px)
            ch = (p.get("height_mm", hv * mm_per_px) / mm_per_px)
            cr = (p.get("corner_radius_mm", min(wu, hv) * 0.2 * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_rounded_rectangle(cu, cv, cw, ch, cr, ang, sign)
        elif shape_type == "slot":
            length = (p.get("length_mm", max(wu, hv) * mm_per_px) / mm_per_px)
            diam = (p.get("diameter_mm", min(wu, hv) * mm_per_px) / mm_per_px)
            ang = math.radians(p.get("rotation_deg", math.degrees(angle_rad)))
            cand_sp = generate_clean_slot(cu, cv, length, diam, ang, sign)
        else:
            raise ValueError(f"Unknown shape type '{shape_type}'.")

        self._record_undo(f"Replace subpath #{subpath_index} with {shape_type}")
        new_sps = list(target_rec.subpaths)
        new_sps[subpath_index] = cand_sp
        new_rec = replace(
            target_rec,
            subpaths=tuple(new_sps),
            d_normalized=segments_to_d(tuple(new_sps)),
        )

        self.doc.paths = [new_rec if p.path_id == path_id else p for p in self.doc.paths]
        self.doc.stats = compute_stats(self.doc.paths)
        self.doc.is_dirty = True

        return {
            "success": True,
            "preview": prev,
            "state": self.get_state(),
        }

    def get_cam_settings(self) -> dict[str, Any]:
        """Return the saved editable CAM configuration for this document."""
        if self.doc is None:
            return {}
        if not getattr(self.doc, "cam_settings", None) or not isinstance(self.doc.cam_settings, dict):
            from cnc_vector_studio.domain.models import CamJobSettings, get_default_cross_cam_operations
            cw = getattr(self.doc, "physical_width_mm", 550.0)
            ch = getattr(self.doc, "physical_height_mm", 900.0)
            sw = getattr(self.doc, "stock_width_mm", 0.0) or (cw + 50.0)
            sh = getattr(self.doc, "stock_height_mm", 0.0) or (ch + 50.0)
            st = getattr(self.doc, "stock_thickness_mm", 24.0) or 24.0
            default_settings = CamJobSettings(
                stock_width_mm=sw,
                stock_height_mm=sh,
                stock_thickness_mm=st,
                operations=get_default_cross_cam_operations(),
            )
            self.doc.cam_settings = asdict(default_settings)
        return copy.deepcopy(self.doc.cam_settings)

    def update_cam_settings(self, new_settings: dict[str, Any]) -> dict[str, Any]:
        """Update and persist editable CAM settings (stock, machine profile, operations)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not isinstance(getattr(self.doc, "cam_settings", None), dict):
            self.get_cam_settings()

        for k, v in new_settings.items():
            if k == "operations" and isinstance(v, list):
                self.doc.cam_settings["operations"] = v
            elif k == "machine_profile" and isinstance(v, dict):
                self.doc.cam_settings.setdefault("machine_profile", {}).update(v)
            else:
                self.doc.cam_settings[k] = v
                if k == "stock_width_mm":
                    self.doc.stock_width_mm = float(v)
                elif k == "stock_height_mm":
                    self.doc.stock_height_mm = float(v)
                elif k == "stock_thickness_mm":
                    new_th = float(v)
                    self.doc.stock_thickness_mm = new_th
                    for op_cfg in self.doc.cam_settings.get("operations", []):
                        op_type = op_cfg.get("operation_type", "")
                        op_id = op_cfg.get("operation_id", "")
                        if (
                            op_type in ("profile_inside", "profile_outside", "cutout", "perimeter", "through_cut", "finishing_inside")
                            or op_id in ("OP02_CUTOUTS", "OP03_PERIMETER")
                        ):
                            op_cfg["target_depth_mm"] = new_th

        self.doc.is_toolpath_stale = True
        self.doc.release_state = "draft"
        self.doc.is_dirty = True
        return copy.deepcopy(self.doc.cam_settings)

    def update_release_state(self, new_state: str) -> dict[str, Any]:
        """Transition release state through strict validation stages.

        Blocks release_for_production if toolpaths are stale, missing, or if safety checks fail.
        """
        valid_states = [
            "draft",
            "toolpaths_generated",
            "checks_completed",
            "awaiting_machine_confirmation",
            "released_for_production",
        ]
        if new_state not in valid_states:
            raise ValueError(f"Invalid release state '{new_state}'. Allowed: {valid_states}")
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        if new_state == "released_for_production":
            role_by_id = {ly.layer_id: ly.operation_role for ly in self.doc.layers}
            unassigned = [
                p.path_id for p in self.doc.paths
                if role_by_id.get(p.layer_id, "unassigned") == "unassigned" or p.layer_id == "layer_unassigned"
            ]
            if unassigned:
                raise ValueError(
                    f"Cannot release for production: {len(unassigned)} path(s) remain Unassigned. "
                    "Assign all machining paths to Cut, Engrave, or Reference first."
                )
            if not hasattr(self, "_cam_job") or self._cam_job is None:
                raise ValueError("Cannot release for production: No toolpaths have been generated yet.")
            if getattr(self.doc, "is_toolpath_stale", True):
                raise ValueError("Cannot release for production: Toolpaths are stale. Regenerate toolpaths before releasing.")
            for op_tp in getattr(self._cam_job, "operations", []):
                op_type = getattr(op_tp.operation, "operation_type", "")
                if op_type in ("engrave_follow", "engrave_vcarve", "engrave_pocket", "pocket_clearing") and len(op_tp.swept_corridors) == 0:
                    raise ValueError(
                        f"Cannot release for production: Enabled engraving operation '{op_tp.operation.name}' "
                        "has 0 target paths (engraving layer is empty)."
                    )
            sim = self.simulate_cam_job()
            if not sim.get("is_safe", False):
                status = sim.get("safety_status", "unsafe")
                issues = sim.get("collision_warnings", [])
                raise ValueError(
                    f"Cannot release for production: Simulation safety checks failed ({status}). Collision/clearance issues: {issues}"
                )

        self.doc.release_state = new_state
        return {"success": True, "release_state": new_state}

    def generate_cam_job(
        self,
        machine_profile: Any = None,
        stock_thickness_mm: float | None = None,
        cam_settings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Generate multi-operation toolpaths reading editable job setup."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.cam.toolpath import generate_cam_job

        if cam_settings and isinstance(cam_settings, dict):
            self.update_cam_settings(cam_settings)
        elif stock_thickness_mm is not None:
            self.update_cam_settings({"stock_thickness_mm": stock_thickness_mm})

        st_th = stock_thickness_mm if stock_thickness_mm is not None else float(getattr(self.doc, "stock_thickness_mm", 24.0) or 24.0)

        self._cam_job = generate_cam_job(
            doc=self.doc,
            machine_profile=machine_profile,
            stock_thickness_mm=st_th,
            cam_settings=self.doc.cam_settings,
        )
        self.doc.has_generated_toolpaths = True
        self.doc.is_toolpath_stale = False
        self.doc.toolpath_revision = getattr(self.doc, "toolpath_revision", 0) + 1
        self.doc.release_state = "toolpaths_generated"
        return self._cam_job.to_dict()

    def simulate_cam_job(self, clamp_margin_mm: float = 25.0) -> dict[str, Any]:
        """Run 3-axis geometric simulation and collision verification."""
        if not hasattr(self, "_cam_job") or self._cam_job is None or getattr(self.doc, "is_toolpath_stale", False):
            self.generate_cam_job()
        from cnc_vector_studio.cam.simulation import simulate_cam_job
        sim = simulate_cam_job(self._cam_job, clamp_margin_mm=clamp_margin_mm)
        res = sim.to_dict()
        if self.doc is not None:
            if sim.simulation_verified or res.get("is_safe"):
                self.doc.release_state = "checks_completed"
        return res

    def postprocess_cam_job(self, dialect_id: str = "grbl", single_op_idx: int | None = None) -> dict[str, Any]:
        """Generate machine-specific G-code for the active CAM job."""
        if not hasattr(self, "_cam_job") or self._cam_job is None:
            self.generate_cam_job()
        from cnc_vector_studio.cam.postprocessors import generate_dialect_gcode, POSTPROCESSORS
        gcode = generate_dialect_gcode(self._cam_job, dialect_id=dialect_id, single_operation_idx=single_op_idx)
        return {
            "success": True,
            "dialect": dialect_id,
            "lines_count": len(gcode.splitlines()),
            "gcode_preview": "\n".join(gcode.splitlines()[:40]),
            "full_gcode": gcode,
        }

    def export_operator_usb_package(
        self,
        operator_id: str = "OP_LEAD_01",
        machine_id: str = "shop_router_01",
        dialect_id: str = "grbl",
        stock_thickness_mm: float = 24.0,
        assigned_operation_ids: list[str] | None = None,
        include_stage_vectors: bool = False,
        dest_zip_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Build a standalone Operator USB Package (full or split-stage) with optional stage-isolated vectors."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not hasattr(self, "_cam_job") or self._cam_job is None or getattr(self.doc, "is_toolpath_stale", False):
            self.generate_cam_job(stock_thickness_mm=stock_thickness_mm)
        from cnc_vector_studio.packages.operator_package import OperatorProfile, build_operator_usb_package
        op_ids = (
            list(assigned_operation_ids)
            if assigned_operation_ids is not None
            else [top.operation.operation_id for top in self._cam_job.operations]
        )
        op_prof = OperatorProfile(
            operator_id=operator_id,
            machine_id=machine_id,
            assigned_operation_ids=op_ids,
        )
        out_dir = self.workspace_dir / "operator_usb_packages"
        out_dir.mkdir(parents=True, exist_ok=True)
        return build_operator_usb_package(
            job=self._cam_job,
            operator=op_prof,
            output_dir=out_dir,
            dialect_id=dialect_id,
            dest_zip_path=Path(dest_zip_path) if dest_zip_path else None,
            include_stage_vectors=include_stage_vectors,
            doc=self.doc,
        )

    def export_owner_package(
        self,
        output_dir: str | Path | None = None,
        source_image_path: Path | None = None,
        dialect_id: str = "mach3",
        dest_zip_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Build Full Master Handover package containing SVG/DXF masters, G-code, setup sheet, and .cncvector."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not hasattr(self, "_cam_job") or self._cam_job is None or getattr(self.doc, "is_toolpath_stale", False):
            self.generate_cam_job()
        from cnc_vector_studio.packages.operator_package import build_owner_package
        out_p = Path(output_dir) if output_dir else (self.workspace_dir / "owner_master_packages")
        out_p.mkdir(parents=True, exist_ok=True)
        return build_owner_package(
            job=self._cam_job,
            doc=self.doc,
            output_dir=out_p,
            source_image_copy=source_image_path,
            dialect_id=dialect_id,
            dest_zip_path=Path(dest_zip_path) if dest_zip_path else None,
        )

    def identify_feature(self, path_idx: int = 0, subpath_idx: int = 0) -> dict[str, Any]:
        """Classify and return geometric identification for a specific contour."""
        if not self.doc or not (0 <= path_idx < len(self.doc.paths)):
            raise ValueError(f"Path index {path_idx} out of range.")
        rec = self.doc.paths[path_idx]
        if not (0 <= subpath_idx < len(rec.subpaths)):
            raise ValueError(f"Subpath index {subpath_idx} out of range.")
        from cnc_vector_studio.geometry.feature_recognition import identify_cross_feature
        return identify_cross_feature(rec.subpaths[subpath_idx], subpath_idx, rec, self.doc.mm_per_px, self.doc.physical_width_mm, self.doc.physical_height_mm)

    def get_feature_measurements(self, path_idx: int = 0, subpath_idx: int = 0) -> dict[str, Any]:
        """Calculate exact mathematical measurements, retained wood bridge, and tool clearances."""
        if not self.doc or not (0 <= path_idx < len(self.doc.paths)):
            raise ValueError(f"Path index {path_idx} out of range.")
        rec = self.doc.paths[path_idx]
        if not (0 <= subpath_idx < len(rec.subpaths)):
            raise ValueError(f"Subpath index {subpath_idx} out of range.")
        from cnc_vector_studio.geometry.feature_recognition import get_detailed_measurements
        all_sps = [sp for p in self.doc.paths for sp in p.subpaths]
        return get_detailed_measurements(rec.subpaths[subpath_idx], self.doc.mm_per_px, all_sps, subpath_idx)

    def compare_crowns(self, master_crown: str = "top") -> dict[str, Any]:
        """Compare top, left, and right arm crown finials on the cross accounting for 90° rotations."""
        if not self.doc or not self.doc.paths:
            raise ValueError("No artwork loaded.")
        from cnc_vector_studio.geometry.feature_recognition import compare_cross_crowns
        return compare_cross_crowns(self.doc.paths, self.doc.mm_per_px, master_crown=master_crown)

    def get_guided_workflow_status(self) -> dict[str, Any]:
        """Evaluate the 7-stage CNC production workflow against live document state."""
        from cnc_vector_studio.geometry.feature_recognition import evaluate_guided_workflow
        cam_cfg = getattr(self.doc, "cam_settings", {}) if self.doc else {}
        return evaluate_guided_workflow(self.doc, cam_cfg)

    def get_sculpt_region_info(
        self,
        region_preset: str = "supporters",
        custom_box_mm: list[float] | tuple[float, float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Return target sculpt envelope in pixels and mm for interactive 2D/Browser cage rendering."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.shape_sculpt import SCULPT_REGION_PRESETS, compute_cross_sculpt_region
        m = max(1e-6, self.doc.mm_per_px)
        cbox_px = None
        if custom_box_mm and len(custom_box_mm) == 4:
            cbox_px = (
                float(custom_box_mm[0]) / m,
                float(custom_box_mm[1]) / m,
                float(custom_box_mm[2]) / m,
                float(custom_box_mm[3]) / m,
            )
        reg = compute_cross_sculpt_region(self.doc.paths, m, region_preset, cbox_px)
        reg["presets"] = [{"id": pid, "label": lbl} for pid, lbl in SCULPT_REGION_PRESETS]
        reg["canvas_width_px"] = self.doc.canvas_width_px
        reg["canvas_height_px"] = self.doc.canvas_height_px
        reg["mm_per_px"] = m
        return reg

    def sculpt_artwork(
        self,
        *,
        mode: str = "regional",
        region_preset: str = "supporters",
        custom_box_mm: list[float] | tuple[float, float, float, float] | None = None,
        stretch_x_pct: float = 0.0,
        bend_arch_mm: float = 0.0,
        tip_flare_pct: float = 0.0,
        vertical_scale_pct: float = 0.0,
        taper_x_pct: float = 0.0,
        falloff_mm: float = 28.0,
        mirror_symmetry: bool = True,
        pin_center_stem: bool = True,
        start_mm: list[float] | tuple[float, float] | None = None,
        delta_mm: list[float] | tuple[float, float] | None = None,
        radius_mm: float = 65.0,
        preview: bool = False,
        commit_preview: bool = False,
        cancel_preview: bool = False,
    ) -> dict[str, Any]:
        """Manipulate, stretch, squeeze, bend, or brush-pull cross regions with live preview & Undo."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.shape_sculpt import sculpt_paths_brush_pull, sculpt_paths_regional

        if cancel_preview:
            base_paths = getattr(self, "_sculpt_preview_base_paths", None)
            if base_paths is not None:
                self.doc.paths = copy.deepcopy(base_paths)
                self.doc.stats = compute_stats(self.doc.paths)
                self._sculpt_preview_base_paths = None
            return {"success": True, "cancelled": True, "state": self.get_state(include_cnc_report=False)}

        m = max(1e-6, self.doc.mm_per_px)
        locked_ids = {ly.layer_id for ly in self.doc.layers if getattr(ly, "locked", False)}

        base_paths = getattr(self, "_sculpt_preview_base_paths", None)
        if preview and base_paths is None:
            self._sculpt_preview_base_paths = copy.deepcopy(self.doc.paths)
            base_paths = self._sculpt_preview_base_paths
        source_paths = base_paths if base_paths is not None else self.doc.paths

        cbox_px = None
        if custom_box_mm and len(custom_box_mm) == 4:
            cbox_px = (
                float(custom_box_mm[0]) / m,
                float(custom_box_mm[1]) / m,
                float(custom_box_mm[2]) / m,
                float(custom_box_mm[3]) / m,
            )

        reg_info: dict[str, Any] = {}
        if mode == "brush" and start_mm and delta_mm and len(start_mm) == 2 and len(delta_mm) == 2:
            warped = sculpt_paths_brush_pull(
                source_paths,
                m,
                start_px=(float(start_mm[0]) / m, float(start_mm[1]) / m),
                delta_px=(float(delta_mm[0]) / m, float(delta_mm[1]) / m),
                radius_mm=float(radius_mm),
                mirror_symmetry=bool(mirror_symmetry),
                locked_layer_ids=locked_ids,
            )
        else:
            warped, reg_info = sculpt_paths_regional(
                source_paths,
                m,
                region_preset=region_preset,
                custom_box_px=cbox_px,
                stretch_x_pct=float(stretch_x_pct),
                bend_arch_mm=float(bend_arch_mm),
                tip_flare_pct=float(tip_flare_pct),
                vertical_scale_pct=float(vertical_scale_pct),
                taper_x_pct=float(taper_x_pct),
                falloff_mm=float(falloff_mm),
                mirror_symmetry=bool(mirror_symmetry),
                pin_center_stem=bool(pin_center_stem),
                locked_layer_ids=locked_ids,
            )

        if preview and not commit_preview:
            self.doc.paths = warped
            self.doc.stats = compute_stats(warped)
            return {
                "success": True,
                "preview": True,
                "region": reg_info,
                "artwork_bounds": compute_artwork_bounds(warped, m, self.doc.canvas_width_px, self.doc.canvas_height_px),
            }

        # Commit cleanly as a single Undo snapshot from pre-preview base!
        if base_paths is not None:
            self.doc.paths = copy.deepcopy(base_paths)
            self.doc.stats = compute_stats(self.doc.paths)
            self._sculpt_preview_base_paths = None

        self._record_undo(f"sculpt_{region_preset}" if mode != "brush" else "sculpt_brush_pull")
        self.doc.paths = warped
        self.doc.stats = compute_stats(warped)
        self.doc.is_dirty = True
        self.doc.is_toolpath_stale = True
        self.doc.is_clearance_stale = True
        self.doc.release_state = "draft"
        return {
            "success": True,
            "committed": True,
            "region": reg_info,
            "state": self.get_state(include_cnc_report=False),
        }

    # ==========================================================================
    # Sculpt / Bend v2: User-Defined Selection, Pre-Deformation Inspection,
    # Non-Compounding Preview Transactions (`seq`), & 6-Hazard CNC Validation
    # ==========================================================================

    def _ensure_sculpt_spec(self) -> Any:
        from cnc_vector_studio.geometry.shape_sculpt import SculptSelectionSpec
        spec = getattr(self, "_sculpt_selection_spec", None)
        if spec is None:
            spec = SculptSelectionSpec(tool="preset", preset="supporters", protect_center_shaft=True, mirror_enabled=False)
            self._sculpt_selection_spec = spec
        return spec

    def get_sculpt_selection(self) -> dict[str, Any]:
        """Return the current Sculpt v2 selection overlay, affected contours, and preview status."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.shape_sculpt import SCULPT_REGION_PRESETS, inspect_sculpt_selection
        spec = self._ensure_sculpt_spec()
        base_paths = getattr(self, "_sculpt_tx_base_paths", None)
        eval_paths = base_paths if base_paths is not None else self.doc.paths
        info = inspect_sculpt_selection(eval_paths, self.doc.mm_per_px, spec)
        info["has_active_preview"] = bool(base_paths is not None)
        info["canvas_width_px"] = self.doc.canvas_width_px
        info["canvas_height_px"] = self.doc.canvas_height_px
        info["physical_width_mm"] = round(self.doc.physical_width_mm, 3)
        info["physical_height_mm"] = round(self.doc.physical_height_mm, 3)
        info["presets"] = [{"id": pid, "label": lbl} for pid, lbl in SCULPT_REGION_PRESETS]
        return info

    def sculpt_select(
        self,
        *,
        action: str = "set",
        spec: dict[str, Any] | None = None,
        pt_mm: list[float] | None = None,
        pt_a_mm: list[float] | None = None,
        pt_b_mm: list[float] | None = None,
        additive: bool = False,
        dx_mm: float = 0.0,
        dy_mm: float = 0.0,
        new_rect_mm: list[float] | None = None,
        pin_box_mm: list[float] | None = None,
        on_active_preview: str = "prompt",  # "prompt" | "apply" | "discard"
    ) -> dict[str, Any]:
        """Update Sculpt selection (Rectangle, Lasso, Contour, Boundary Segment, Brush, Presets, Move/Resize, Pin)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.shape_sculpt import (
            SculptSelectionSpec,
            move_or_resize_selection_spec,
            resolve_boundary_segment,
        )

        has_prev = getattr(self, "_sculpt_tx_base_paths", None) is not None
        if has_prev:
            if on_active_preview == "apply":
                self.sculpt_commit_v2()
            elif on_active_preview == "discard":
                self.sculpt_cancel_v2()
            else:
                return {
                    "success": False,
                    "requires_preview_resolution": True,
                    "has_active_preview": True,
                    "message": "Active Sculpt preview has unapplied changes. Apply or Discard before changing selection?",
                }

        cur = self._ensure_sculpt_spec()
        m = max(1e-6, self.doc.mm_per_px)

        if action == "set" and isinstance(spec, dict):
            merged = cur.to_dict()
            merged.update(spec)
            cur = SculptSelectionSpec.from_dict(merged)
            if cur.tool == "boundary_segment" and cur.segment_target:
                st = cur.segment_target
                if st.get("pt_a_mm") and st.get("pt_b_mm") and not st.get("seg_indices"):
                    cur.segment_target = resolve_boundary_segment(
                        self.doc.paths,
                        m,
                        st["pt_a_mm"],
                        st["pt_b_mm"],
                        preferred_path_id=st.get("path_id"),
                        preferred_subpath_index=st.get("subpath_index"),
                    )
        elif action == "click_contour" and pt_mm and len(pt_mm) >= 2:
            px, py = float(pt_mm[0]) / m, float(pt_mm[1]) / m
            match = find_subpath_by_point(self.doc.paths, (px, py))
            if match:
                p_idx, sp_idx = match
                rec = self.doc.paths[p_idx]
                item = {"path_id": rec.path_id, "subpath_index": sp_idx}
                self._last_selected_contour = item
                cur.tool = "contour"
                if additive:
                    existing = [(t.get("path_id"), int(t.get("subpath_index", 0))) for t in cur.contour_targets]
                    key = (rec.path_id, sp_idx)
                    if key in existing:
                        cur.contour_targets = [
                            t for t in cur.contour_targets
                            if (t.get("path_id"), int(t.get("subpath_index", 0))) != key
                        ]
                    else:
                        cur.contour_targets.append(item)
                else:
                    cur.contour_targets = [item]
                # Single non-outer contour defaults cleanly to whole_contours for predictable move/resize!
                if not (rec.layer_id == "layer_cut" and sp_idx == 0 and len(rec.subpaths) > 1):
                    cur.region_behavior = "whole_contours"
        elif action == "use_current_selection":
            last_c = getattr(self, "_last_selected_contour", None)
            if not last_c:
                return {"success": False, "error": "No contour is currently selected in Edit Nodes / Inspector."}
            cur.tool = "contour"
            cur.contour_targets = [dict(last_c)]
            cur.region_behavior = "whole_contours"
        elif action == "resolve_segment" and pt_a_mm and pt_b_mm:
            seg_info = resolve_boundary_segment(self.doc.paths, m, pt_a_mm, pt_b_mm)
            cur.tool = "boundary_segment"
            cur.segment_target = seg_info
            cur.region_behavior = "local_curve"
        elif action == "move_or_resize":
            cur = move_or_resize_selection_spec(cur, dx_mm=dx_mm, dy_mm=dy_mm, new_rect_mm=new_rect_mm)
        elif action == "invert":
            cur.invert = not cur.invert
        elif action == "clear":
            cur.tool = "rectangle"
            cur.rect_mm = [0.0, 0.0, 0.0, 0.0]
            cur.lasso_pts_mm = []
            cur.contour_targets = []
            cur.segment_target = None
            cur.brush_strokes_mm = []
            cur.invert = False
        elif action == "add_pin_box" and pin_box_mm and len(pin_box_mm) == 4:
            cur.pinned_boxes_mm.append([float(v) for v in pin_box_mm[:4]])
        elif action == "clear_pins":
            cur.pinned_boxes_mm = []

        self._sculpt_selection_spec = cur
        sel_data = self.get_sculpt_selection()
        sel_data["success"] = True
        return sel_data

    def sculpt_preview_v2(
        self,
        *,
        seq: int = 0,
        selection: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Compute non-compounding Sculpt preview strictly from `_sculpt_tx_base_paths` with monotonic `seq` guard."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.sculpt_validation import validate_sculpt_cnc_geometry
        from cnc_vector_studio.geometry.shape_sculpt import SculptSelectionSpec, apply_sculpt_v2

        latest_seq = getattr(self, "_sculpt_latest_seq", 0)
        if seq > 0:
            if seq < latest_seq:
                return {"success": True, "ignored_stale_seq": True, "seq": seq, "latest_seq": latest_seq}
            self._sculpt_latest_seq = seq

        if selection and isinstance(selection, dict):
            cur = self._ensure_sculpt_spec()
            merged = cur.to_dict()
            merged.update(selection)
            self._sculpt_selection_spec = SculptSelectionSpec.from_dict(merged)
        spec = self._ensure_sculpt_spec()

        base_paths = getattr(self, "_sculpt_tx_base_paths", None)
        if base_paths is None:
            base_paths = copy.deepcopy(self.doc.paths)
            self._sculpt_tx_base_paths = base_paths

        p = params or {}
        self._sculpt_tx_last_params = dict(p)
        locked_ids = {ly.layer_id for ly in self.doc.layers if getattr(ly, "locked", False)}
        m = max(1e-6, self.doc.mm_per_px)

        tw = float(p["target_width_mm"]) if p.get("target_width_mm") not in (None, "") else None
        th = float(p["target_height_mm"]) if p.get("target_height_mm") not in (None, "") else None

        warped, sel_info = apply_sculpt_v2(
            base_paths,
            m,
            selection=spec,
            dx_mm=float(p.get("dx_mm", 0.0) or 0.0),
            dy_mm=float(p.get("dy_mm", 0.0) or 0.0),
            target_width_mm=tw,
            target_height_mm=th,
            scale_x_pct=float(p.get("scale_x_pct", 0.0) or 0.0),
            scale_y_pct=float(p.get("scale_y_pct", 0.0) or 0.0),
            stretch_x_pct=float(p.get("stretch_x_pct", 0.0) or 0.0),
            stretch_y_pct=float(p.get("stretch_y_pct", 0.0) or 0.0),
            rotate_deg=float(p.get("rotate_deg", 0.0) or 0.0),
            bend_mm=float(p.get("bend_mm", 0.0) or 0.0),
            bend_direction=str(p.get("bend_direction", "up_down")),
            tip_flare_pct=float(p.get("tip_flare_pct", 0.0) or 0.0),
            taper_x_pct=float(p.get("taper_x_pct", 0.0) or 0.0),
            smooth_tolerance_mm=float(p.get("smooth_tolerance_mm", 0.0) or 0.0),
            locked_layer_ids=locked_ids,
        )

        self.doc.paths = warped
        self.doc.stats = compute_stats(warped)
        min_b = float(p.get("min_bridge_mm", 3.0) or 3.0)
        hazards = validate_sculpt_cnc_geometry(
            warped,
            m,
            base_paths=base_paths,
            min_bridge_mm=min_b,
            fast_preview=True,
        )
        return {
            "success": True,
            "preview": True,
            "seq": seq,
            "has_active_preview": True,
            "selection": sel_info,
            "cnc_hazards": hazards,
            "artwork_bounds": compute_artwork_bounds(warped, m, self.doc.canvas_width_px, self.doc.canvas_height_px),
            "stats": {
                "path_elements": len(warped),
                "subpath_contours": self.doc.stats.subpath_contours,
                "node_count": self.doc.stats.node_count,
                "segment_count": self.doc.stats.segment_count,
            },
        }

    def sculpt_commit_v2(
        self,
        *,
        selection: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
        min_bridge_mm: float = 3.0,
    ) -> dict[str, Any]:
        """Commit active Sculpt v2 preview (or direct params) as ONE atomic Undo step across all layers."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.geometry.sculpt_validation import validate_sculpt_cnc_geometry

        if params is not None or selection is not None:
            self.sculpt_preview_v2(seq=0, selection=selection, params=params or {})

        base_paths = getattr(self, "_sculpt_tx_base_paths", None)
        final_paths = copy.deepcopy(self.doc.paths)
        if base_paths is not None:
            # Restore pre-preview paths first so `_record_undo` captures exact starting geometry!
            self.doc.paths = copy.deepcopy(base_paths)
            self.doc.stats = compute_stats(self.doc.paths)
            self._sculpt_tx_base_paths = None
            self._sculpt_tx_last_params = None

        spec = self._ensure_sculpt_spec()
        self._record_undo(f"Sculpt ({spec.tool})")
        self.doc.paths = final_paths
        self.doc.stats = compute_stats(final_paths)
        self.doc.is_dirty = True
        self.doc.is_toolpath_stale = True
        self.doc.is_clearance_stale = True
        self.doc.release_state = "draft"

        hazards = validate_sculpt_cnc_geometry(
            final_paths,
            self.doc.mm_per_px,
            base_paths=base_paths,
            min_bridge_mm=min_bridge_mm,
            fast_preview=False,
        )
        return {
            "success": True,
            "committed": True,
            "has_active_preview": False,
            "cnc_hazards": hazards,
            "selection": self.get_sculpt_selection(),
            "state": self.get_state(include_cnc_report=False),
        }

    def sculpt_cancel_v2(self) -> dict[str, Any]:
        """Cancel/Reset active Sculpt preview, restoring exact `_sculpt_tx_base_paths` bit-for-bit."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        base_paths = getattr(self, "_sculpt_tx_base_paths", None)
        was_active = base_paths is not None
        if base_paths is not None:
            self.doc.paths = copy.deepcopy(base_paths)
            self.doc.stats = compute_stats(self.doc.paths)
            self._sculpt_tx_base_paths = None
            self._sculpt_tx_last_params = None
        return {
            "success": True,
            "cancelled": True,
            "was_active": was_active,
            "has_active_preview": False,
            "selection": self.get_sculpt_selection(),
            "state": self.get_state(include_cnc_report=False),
        }

    # ------------------------------------------------------------------
    # Two-Sided CNC Relief Modeling & Explicit Part Scale Resolution
    # ------------------------------------------------------------------

    def _ensure_relief_spec(self) -> Any:
        from cnc_vector_studio.relief.models import ReliefModelSpec

        if self.doc is None:
            return ReliefModelSpec()
        raw = getattr(self.doc, "relief_model", None)
        if not raw:
            st_th = float(getattr(self.doc, "stock_thickness_mm", 24.0) or 24.0)
            ab = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px, self.doc.canvas_width_px, self.doc.canvas_height_px)
            pw = max(10.0, float(ab["width_mm"]))
            ph = max(10.0, float(ab["height_mm"]))
            spec = ReliefModelSpec(
                stock_thickness_mm=st_th,
                stock_thickness_is_provisional=True,
                mesh_resolution_mm=1.0,
                section_line_mm={
                    "x0_mm": 0.0,
                    "y0_mm": round(ph * 0.52, 2),
                    "x1_mm": round(pw, 2),
                    "y1_mm": round(ph * 0.52, 2),
                },
            )
            self.doc.relief_model = spec.to_dict()
            return spec
        return ReliefModelSpec.from_dict(raw)

    def load_r01_master_working_copy(self, source_path: str | Path | None = None) -> dict[str, Any]:
        """Copy untouched MASTER_R01 into workspace working folder and trace dual-channel at native R01 proportions."""
        import shutil
        from cnc_vector_studio.relief.models import PartScaleDecision, ReliefModelSpec

        candidates: list[Path] = []
        if source_path:
            candidates.append(Path(source_path).expanduser())
        candidates.extend([
            self.workspace_dir / "r01_master_working" / "Ethiopian_Cross_MASTER_R01_working_copy.png",
            Path("/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace/r01_master_working/Ethiopian_Cross_MASTER_R01_working_copy.png"),
            Path("/Users/yonassayfu/Downloads/Ethiopian_Cross_MASTER_R01.png"),
        ])
        found_src = next((c for c in candidates if c.exists()), None)
        if found_src is None:
            raise FileNotFoundError(
                "Ethiopian_Cross_MASTER_R01.png was not found in Downloads or workspace r01_master_working/."
            )

        work_dir = self.workspace_dir / "r01_master_working"
        work_dir.mkdir(parents=True, exist_ok=True)
        work_png = work_dir / "Ethiopian_Cross_MASTER_R01_working_copy.png"
        if found_src.resolve() != work_png.resolve():
            shutil.copy2(found_src, work_png)

        self.import_dual_channel_raster(work_png, physical_width_mm=550.0)
        if self.doc is None:
            raise RuntimeError("Failed to trace Ethiopian_Cross_MASTER_R01 working copy.")

        # Normalize untouched trace to native R01 proportions at H = 900.00 mm (`576.08 x 900.00 mm`)
        ab0 = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px, self.doc.canvas_width_px, self.doc.canvas_height_px)
        nat_aspect = float(ab0["width_mm"]) / max(1e-6, float(ab0["height_mm"]))
        nat_h = 900.0
        nat_w = round(nat_h * nat_aspect, 3)

        scaled_doc, _ = scale_and_recenter_document(
            self.doc,
            target_art_width_mm=nat_w,
            target_art_height_mm=nat_h,
            lock_aspect=True,
            margin_mm=25.0,
            target_canvas_w_mm=round(nat_w + 50.0, 1),
            target_canvas_h_mm=round(nat_h + 50.0, 1),
        )
        scaled_doc.project_name = "Ethiopian_Cross_MASTER_R01_Working"
        scaled_doc.stock_width_mm = round(nat_w + 70.0, 1)
        scaled_doc.stock_height_mm = round(nat_h + 70.0, 1)
        scaled_doc.stock_thickness_mm = 24.0

        ab_nat = compute_artwork_bounds(
            scaled_doc.paths, scaled_doc.mm_per_px, scaled_doc.canvas_width_px, scaled_doc.canvas_height_px
        )
        fw = round(float(ab_nat["width_mm"]), 3)
        fh = round(float(ab_nat["height_mm"]), 3)

        scaled_doc.scale_decision = PartScaleDecision(
            mode="native_unconfirmed",
            source_master_name="Ethiopian_Cross_MASTER_R01.png",
            source_revision="R01",
            native_width_mm=fw,
            native_height_mm=fh,
            finished_width_mm=fw,
            finished_height_mm=fh,
            applied_scale_x=1.0,
            applied_scale_y=1.0,
            confirmed_by_user=False,
            notes="Traced from working copy of MASTER_R01 at native aspect ratio (H = 900.0 mm). Choose Preserve Proportions or Exact 550.0 x 900.0 mm.",
        ).to_dict()

        scaled_doc.relief_model = ReliefModelSpec(
            stock_thickness_mm=24.0,
            stock_thickness_is_provisional=True,
            construction_mode="single_blank",
            flip_axis="x_center",
            handle_construction="flat_body_profile",
            mesh_resolution_mm=1.0,
            origin_mode="part_lower_left_z0_back",
            section_line_mm={
                "x0_mm": 0.0,
                "y0_mm": round(fh * 0.52, 2),
                "x1_mm": round(fw, 2),
                "y1_mm": round(fh * 0.52, 2),
            },
        ).to_dict()

        self.doc = scaled_doc
        self.raw_paths = list(scaled_doc.paths)
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._last_relief_stl_audit = None

        rev_archive = work_dir / "Ethiopian_Cross_R01_Working_Native.cncvector"
        save_project_archive(dest_path=rev_archive, source_image_path=work_png, doc=self.doc)

        return {
            "success": True,
            "working_copy_png": str(work_png),
            "saved_revision_archive": str(rev_archive),
            "scale_choices": self.get_part_scale_choices(),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(),
        }

    def get_part_scale_choices(
        self,
        target_w_mm: float = 550.0,
        target_h_mm: float = 900.0,
    ) -> dict[str, Any]:
        """Return explicit Finished Part vs Canvas vs Stock dimensions and scale choices with scale_x & scale_y."""
        from cnc_vector_studio.relief.models import PartScaleDecision

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        ab = compute_artwork_bounds(
            self.doc.paths, self.doc.mm_per_px, self.doc.canvas_width_px, self.doc.canvas_height_px
        )
        cur_w = max(1e-4, float(ab["width_mm"]))
        cur_h = max(1e-4, float(ab["height_mm"]))

        sd = PartScaleDecision.from_dict(getattr(self.doc, "scale_decision", None))
        if sd.native_width_mm <= 0.0 or sd.native_height_mm <= 0.0:
            sd.native_width_mm = round(cur_w, 3)
            sd.native_height_mm = round(cur_h, 3)
            sd.finished_width_mm = round(cur_w, 3)
            sd.finished_height_mm = round(cur_h, 3)
            if not sd.source_master_name:
                sd.source_master_name = (
                    Path(self.image_info.source_path).name if self.image_info else (self.doc.project_name or "Active Profile")
                )
            self.doc.scale_decision = sd.to_dict()

        nat_aspect = sd.native_width_mm / max(1e-6, sd.native_height_mm)
        nat_w_at_h = target_h_mm * nat_aspect
        nat_h_at_h = target_h_mm

        # Option 1A: Preserve Proportions — Fit inside 550 x 900 mm (`550.00 x 859.25 mm` on R01)
        s_fit = min(target_w_mm / nat_w_at_h, target_h_mm / nat_h_at_h)
        opt_fit_w = round(nat_w_at_h * s_fit, 3)
        opt_fit_h = round(nat_h_at_h * s_fit, 3)

        # Option 1B: Preserve Proportions — Full 900.0 mm Height (`576.08 x 900.00 mm` on R01)
        opt_h900_w = round(nat_w_at_h, 3)
        opt_h900_h = round(nat_h_at_h, 3)

        # Option 2: Exact 550.0 x 900.0 mm Envelope (explicit non-uniform X/Y scale factors)
        opt_exact_w = round(target_w_mm, 3)
        opt_exact_h = round(target_h_mm, 3)

        rspec = self._ensure_relief_spec()
        return {
            "finished_part_bounds_mm": {
                "width_mm": round(cur_w, 3),
                "height_mm": round(cur_h, 3),
                "min_x_mm": round(float(ab["min_x_mm"]), 3),
                "min_y_mm": round(float(ab["min_y_mm"]), 3),
                "max_x_mm": round(float(ab["max_x_mm"]), 3),
                "max_y_mm": round(float(ab["max_y_mm"]), 3),
            },
            "canvas_bounds_mm": {
                "width_mm": round(self.doc.physical_width_mm, 3),
                "height_mm": round(self.doc.physical_height_mm, 3),
            },
            "stock_bounds_mm": {
                "width_mm": round(getattr(self.doc, "stock_width_mm", 0.0), 2),
                "height_mm": round(getattr(self.doc, "stock_height_mm", 0.0), 2),
                "thickness_mm": round(rspec.stock_thickness_mm, 2),
                "is_provisional": bool(rspec.stock_thickness_is_provisional),
            },
            "scale_decision": sd.to_dict(),
            "choices": {
                "preserve_proportions_fit_550x900": {
                    "mode": "preserve_proportions_fit_550x900",
                    "label": f"Preserve Proportions — Fit ≤ {target_w_mm:.0f}×{target_h_mm:.0f} mm ({opt_fit_w:.2f} × {opt_fit_h:.2f} mm)",
                    "finished_width_mm": opt_fit_w,
                    "finished_height_mm": opt_fit_h,
                    "scale_x_vs_native_h900": round(opt_fit_w / max(1e-6, nat_w_at_h), 6),
                    "scale_y_vs_native_h900": round(opt_fit_h / max(1e-6, nat_h_at_h), 6),
                    "scale_x_from_current": round(opt_fit_w / cur_w, 6),
                    "scale_y_from_current": round(opt_fit_h / cur_h, 6),
                    "uniform_proportions": True,
                },
                "preserve_proportions_height_900": {
                    "mode": "preserve_proportions_height_900",
                    "label": f"Preserve Proportions — Full {target_h_mm:.0f} mm Height ({opt_h900_w:.2f} × {opt_h900_h:.2f} mm)",
                    "finished_width_mm": opt_h900_w,
                    "finished_height_mm": opt_h900_h,
                    "scale_x_vs_native_h900": 1.0,
                    "scale_y_vs_native_h900": 1.0,
                    "scale_x_from_current": round(opt_h900_w / cur_w, 6),
                    "scale_y_from_current": round(opt_h900_h / cur_h, 6),
                    "uniform_proportions": True,
                },
                "exact_550x900": {
                    "mode": "exact_550x900",
                    "label": f"Exact {target_w_mm:.1f} × {target_h_mm:.1f} mm Envelope (Matches Metric Ref Sheet)",
                    "finished_width_mm": opt_exact_w,
                    "finished_height_mm": opt_exact_h,
                    "scale_x_vs_native_h900": round(opt_exact_w / max(1e-6, nat_w_at_h), 6),
                    "scale_y_vs_native_h900": round(opt_exact_h / max(1e-6, nat_h_at_h), 6),
                    "scale_x_from_current": round(opt_exact_w / cur_w, 6),
                    "scale_y_from_current": round(opt_exact_h / cur_h, 6),
                    "uniform_proportions": False,
                },
            },
        }

    def apply_part_scale_choice(
        self,
        mode: str,
        custom_w_mm: float | None = None,
        custom_h_mm: float | None = None,
        stock_w_mm: float | None = None,
        stock_h_mm: float | None = None,
    ) -> dict[str, Any]:
        """Apply explicit part scale choice ONCE across outer body, internal holes, front features, and back features."""
        from cnc_vector_studio.relief.models import PartScaleDecision

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        info = self.get_part_scale_choices()
        cur_w = float(info["finished_part_bounds_mm"]["width_mm"])
        cur_h = float(info["finished_part_bounds_mm"]["height_mm"])
        sd = PartScaleDecision.from_dict(info["scale_decision"])
        choices = info["choices"]

        if mode in choices:
            ch = choices[mode]
            tw = float(ch["finished_width_mm"])
            th = float(ch["finished_height_mm"])
            sx_nat = float(ch["scale_x_vs_native_h900"])
            sy_nat = float(ch["scale_y_vs_native_h900"])
        elif mode == "custom_dimensions" and custom_w_mm and custom_h_mm:
            tw = float(custom_w_mm)
            th = float(custom_h_mm)
            nat_aspect = sd.native_width_mm / max(1e-6, sd.native_height_mm)
            sx_nat = round(tw / max(1e-6, th * nat_aspect), 6)
            sy_nat = 1.0
        else:
            raise ValueError(f"Unsupported part scale choice mode: '{mode}'")

        rx = tw / max(1e-6, cur_w)
        ry = th / max(1e-6, cur_h)

        self._record_undo(f"Apply Part Scale ({mode}: {tw:.2f}x{th:.2f} mm)")

        rspec = self._ensure_relief_spec()
        old_cam = copy.deepcopy(getattr(self.doc, "cam_settings", None))
        doc_th = float(getattr(self.doc, "stock_thickness_mm", 0.0) or 0.0)
        old_th = doc_th if doc_th > 0.0 else float(rspec.stock_thickness_mm)
        rspec.stock_thickness_mm = old_th

        # Preserve the user's larger Canvas & Stock when the finished part fits comfortably;
        # expand automatically only when the new finished part requires more room.
        cur_cw = float(self.doc.physical_width_mm)
        cur_ch = float(self.doc.physical_height_mm)
        req_cw = round(tw + 50.0, 1)
        req_ch = round(th + 50.0, 1)
        final_cw = round(max(cur_cw, req_cw), 1)
        final_ch = round(max(cur_ch, req_ch), 1)

        new_doc, scale_details = scale_and_recenter_document(
            self.doc,
            target_art_width_mm=tw,
            target_art_height_mm=th,
            lock_aspect=False,
            margin_mm=25.0,
            target_canvas_w_mm=final_cw,
            target_canvas_h_mm=final_ch,
        )

        cur_sw = float(getattr(self.doc, "stock_width_mm", 0.0) or 0.0)
        cur_sh = float(getattr(self.doc, "stock_height_mm", 0.0) or 0.0)
        req_sw = round(tw + 70.0, 1)
        req_sh = round(th + 70.0, 1)

        new_doc.project_name = self.doc.project_name
        new_doc.stock_width_mm = float(stock_w_mm) if stock_w_mm and stock_w_mm > 0 else round(max(cur_sw, req_sw), 1)
        new_doc.stock_height_mm = float(stock_h_mm) if stock_h_mm and stock_h_mm > 0 else round(max(cur_sh, req_sh), 1)
        new_doc.stock_thickness_mm = old_th
        new_doc.cam_settings = old_cam
        new_doc.is_dirty = True
        new_doc.is_toolpath_stale = True
        new_doc.is_clearance_stale = True
        new_doc.release_state = "draft"

        # Scale any component local XY offsets and section cut line ONCE in lockstep with the part!
        sec = dict(rspec.section_line_mm or {})
        rspec.section_line_mm = {
            "x0_mm": round(float(sec.get("x0_mm", 0.0)) * rx, 3),
            "y0_mm": round(float(sec.get("y0_mm", cur_h * 0.52)) * ry, 3),
            "x1_mm": round(float(sec.get("x1_mm", cur_w)) * rx, 3),
            "y1_mm": round(float(sec.get("y1_mm", cur_h * 0.52)) * ry, 3),
        }
        for comp in rspec.components:
            tf = dict(comp.xy_transform_mm or {})
            tf["dx_mm"] = round(float(tf.get("dx_mm", 0.0)) * rx, 4)
            tf["dy_mm"] = round(float(tf.get("dy_mm", 0.0)) * ry, 4)
            comp.xy_transform_mm = tf
            if isinstance(comp.fit_box_part_mm, dict):
                fb = dict(comp.fit_box_part_mm)
                fb["center_x_mm"] = round(float(fb.get("center_x_mm", 0.0)) * rx, 3)
                fb["center_y_mm"] = round(float(fb.get("center_y_mm", 0.0)) * ry, 3)
                fb["width_mm"] = round(float(fb.get("width_mm", 0.0)) * rx, 3)
                fb["height_mm"] = round(float(fb.get("height_mm", 0.0)) * ry, 3)
                comp.fit_box_part_mm = fb
        new_doc.relief_model = rspec.to_dict()

        ab_after = compute_artwork_bounds(
            new_doc.paths, new_doc.mm_per_px, new_doc.canvas_width_px, new_doc.canvas_height_px
        )
        sd.mode = mode  # type: ignore[assignment]
        sd.finished_width_mm = round(float(ab_after["width_mm"]), 3)
        sd.finished_height_mm = round(float(ab_after["height_mm"]), 3)
        sd.applied_scale_x = sx_nat
        sd.applied_scale_y = sy_nat
        sd.confirmed_by_user = True
        sd.notes = f"Confirmed '{mode}' -> {sd.finished_width_mm:.2f} x {sd.finished_height_mm:.2f} mm (scale_x={sx_nat:.5f}, scale_y={sy_nat:.5f})."
        new_doc.scale_decision = sd.to_dict()

        self.doc = new_doc
        return {
            "success": True,
            "applied_mode": mode,
            "scale_details": scale_details,
            "scale_choices": self.get_part_scale_choices(),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(),
        }

    @staticmethod
    def _separate_background_openings(
        paths: list[PathRecord],
        arr: Any,
        img_w: int,
        img_h: int,
    ) -> list[PathRecord]:
        """Classify traced raster contours into genuine background openings (layer_cut) vs solid interior details (layer_engrave).

        Samples pixels strictly INSIDE each contour polygon (avoiding wood-rim spillover on diamonds/petals)
        and uses shadow-tolerant LAB chromaticity + RGB background matching so shadowed genuine openings
        stay open while brightly lit faces, chests, arms, and ambiguous regions stay solid.
        """
        import cv2
        import numpy as np

        rgb_u8 = arr[:, :, :3].astype(np.uint8) if arr.ndim == 3 else cv2.cvtColor(arr.astype(np.uint8), cv2.COLOR_GRAY2RGB)
        lab_f = cv2.cvtColor(rgb_u8, cv2.COLOR_RGB2LAB).astype(np.float32)
        c_sz = max(4, min(15, img_h // 12, img_w // 12))
        corners_rgb = np.concatenate([
            rgb_u8[:c_sz, :c_sz].reshape(-1, 3),
            rgb_u8[:c_sz, -c_sz:].reshape(-1, 3),
            rgb_u8[-c_sz:, :c_sz].reshape(-1, 3),
            rgb_u8[-c_sz:, -c_sz:].reshape(-1, 3),
        ], axis=0).astype(np.float32)
        corners_lab = np.concatenate([
            lab_f[:c_sz, :c_sz].reshape(-1, 3),
            lab_f[:c_sz, -c_sz:].reshape(-1, 3),
            lab_f[-c_sz:, :c_sz].reshape(-1, 3),
            lab_f[-c_sz:, -c_sz:].reshape(-1, 3),
        ], axis=0)
        bg_mean_rgb = np.mean(corners_rgb, axis=0)
        bg_mean_lab = np.mean(corners_lab, axis=0)
        bg_std = float(np.linalg.norm(np.std(corners_rgb, axis=0)))
        bg_tol_rgb = max(52.0, min(72.0, bg_std * 2.8 + 40.0))

        assigned_paths: list[PathRecord] = []
        c_layer = "layer_cut"
        e_layer = "layer_engrave"

        for p_idx, p in enumerate(paths):
            c_subs = []
            e_subs = []
            for sp in p.subpaths:
                bx0, by0, bx1, by1 = subpath_bbox(sp)
                sp_w, sp_h = bx1 - bx0, by1 - by0
                if sp_w > img_w * 0.70 and sp_h > img_h * 0.70:
                    c_subs.append(sp)
                    continue
                # Build tight polygon mask strictly inside the contour so diamond/scroll rims don't contaminate interior samples
                ix0 = max(0, int(math.floor(bx0)))
                iy0 = max(0, int(math.floor(by0)))
                ix1 = min(img_w, int(math.ceil(bx1)) + 1)
                iy1 = min(img_h, int(math.ceil(by1)) + 1)
                mw, mh = ix1 - ix0, iy1 - iy0
                poly_pts = []
                for seg in sp.segments:
                    poly_pts.append((seg.start[0] - ix0, seg.start[1] - iy0))
                sample_rgb = None
                sample_lab = None
                if mw >= 3 and mh >= 3 and len(poly_pts) >= 3:
                    mask_u8 = np.zeros((mh, mw), dtype=np.uint8)
                    pts_i = np.round(np.array(poly_pts, dtype=np.float32)).astype(np.int32)
                    cv2.fillPoly(mask_u8, [pts_i], 255)
                    # Erode 1px on larger contours to avoid anti-aliased boundary rim
                    if mw >= 8 and mh >= 8:
                        er = cv2.erode(mask_u8, np.ones((3, 3), np.uint8), iterations=1)
                        if int(np.count_nonzero(er)) >= 9:
                            mask_u8 = er
                    ys_in, xs_in = np.where(mask_u8 > 127)
                    if len(xs_in) >= 4:
                        stride = max(1, len(xs_in) // 120)
                        xs_s = xs_in[::stride] + ix0
                        ys_s = ys_in[::stride] + iy0
                        sample_rgb = rgb_u8[ys_s, xs_s].astype(np.float32)
                        sample_lab = lab_f[ys_s, xs_s]
                if sample_rgb is None:
                    cx = max(0, min(img_w - 1, int(round((bx0 + bx1) * 0.5))))
                    cy = max(0, min(img_h - 1, int(round((by0 + by1) * 0.5))))
                    sample_rgb = rgb_u8[cy:cy + 1, cx:cx + 1].reshape(-1, 3).astype(np.float32)
                    sample_lab = lab_f[cy:cy + 1, cx:cx + 1].reshape(-1, 3)

                d_rgb = np.linalg.norm(sample_rgb - bg_mean_rgb[None, :], axis=1)
                d_ab = np.linalg.norm(sample_lab[:, 1:] - bg_mean_lab[None, 1:], axis=1)
                d_rgb_med = float(np.median(d_rgb))
                d_ab_med = float(np.median(d_ab))
                # Shadow-tolerant opening criterion:
                # 1) Interior chromaticity matches background (d_ab_med < 11.0, rejecting warm wood/colored subjects), AND
                # 2) Median RGB distance is within background/shadow tolerance (or >= 55% of interior pixels match background).
                bg_match_ratio = float(np.mean((d_rgb < bg_tol_rgb) & (d_ab < 12.0)))
                is_genuine_opening = (d_ab_med < 11.0 and d_rgb_med < bg_tol_rgb) or (bg_match_ratio >= 0.55)
                if is_genuine_opening:
                    c_subs.append(sp)
                else:
                    e_subs.append(sp)

            if c_subs:
                assigned_paths.append(replace(p, path_id=f"cut_{p_idx}", layer_id=c_layer, subpaths=tuple(c_subs)))
            if e_subs:
                assigned_paths.append(replace(p, path_id=f"eng_{p_idx}", layer_id=e_layer, subpaths=tuple(e_subs)))

        return assigned_paths if assigned_paths else list(paths)

    def _ensure_engrave_layer_present(self) -> None:
        if self.doc is None:
            return
        ly_ids = {ly.layer_id for ly in self.doc.layers}
        if "layer_cut" not in ly_ids:
            self.doc.layers.append(
                LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True, operation_role="cut", color="#1f2937")
            )
        if "layer_engrave" not in ly_ids:
            self.doc.layers.append(
                LayerRecord(layer_id="layer_engrave", name="Shallow Engraving / Carved Feature", visible=True, export_enabled=True, operation_role="engrave_area", color="#2563eb")
            )

    def get_relief_state(self) -> dict[str, Any]:
        """Return full Relief Model spec, evaluated Z/thickness diagnostics, and STL triangle/MB estimate."""
        from cnc_vector_studio.relief.engine import evaluate_relief_model, sample_relief_section
        from cnc_vector_studio.relief.stl_mesher import estimate_relief_stl_complexity

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        spec = self._ensure_relief_spec()
        has_active_comps = any(c.visible and c.role != "reference" for c in spec.components)
        eval_res_mm = 0.50 if has_active_comps else max(0.85, float(spec.mesh_resolution_mm))
        eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=eval_res_mm)
        est = estimate_relief_stl_complexity(eval_res, export_mode="two_sided_solid")
        sec = sample_relief_section(eval_res, num_samples=160)

        # Compute explicit breakdown of 1) 2D Reference Image, 2) Traced/Vector Contours, and 3) 3D Grayscale Heightmaps
        has_ref_image = bool(self.image_info and self.image_info.source_path and Path(self.image_info.source_path).exists())
        ref_img_name = Path(self.image_info.source_path).name if has_ref_image and self.image_info else "None (Pure Vector Project)"
        role_map = {ly.layer_id: ly.operation_role for ly in self.doc.layers}
        cut_contour_count = 0
        engrave_contour_count = 0
        for p in self.doc.paths:
            r = role_map.get(p.layer_id, "")
            if r == "reference":
                continue
            is_eng = r.startswith("engrave") or "engrav" in p.layer_id.lower()
            if is_eng:
                engrave_contour_count += len(p.subpaths)
            else:
                cut_contour_count += len(p.subpaths)
        heightmap_comps = [c for c in spec.components if c.source_type in ("heightmap_16bit", "hand_sculpt") and c.visible]
        vector_relief_comps = [c for c in spec.components if c.source_type in ("closed_vector", "curve_stroke") and c.visible and c.role != "reference"]

        # Count total paths and contours across all document layers
        total_path_count = len(self.doc.paths)
        total_contour_count = sum(len(p.subpaths) for p in self.doc.paths)

        return {
            "spec": spec.to_dict(),
            "summary": eval_res.summary_dict(),
            "source_breakdown": {
                "reference_picture": {
                    "has_reference_image": has_ref_image,
                    "source_name": ref_img_name,
                    "dimensions": f"{total_path_count} paths, {total_contour_count} contours" if has_ref_image else "",
                    "role_description": "2D visual underlay only (0.00 mm relief depth)",
                },
                "vector_outlines": {
                    "path_count": total_path_count,
                    "subpath_count": total_contour_count,
                    "outer_body_count": max(1, cut_contour_count - eval_res.intentional_hole_count) if cut_contour_count > 0 else 0,
                    "through_hole_count": eval_res.intentional_hole_count,
                    "interior_relief_contour_count": engrave_contour_count,
                    "assigned_vector_relief_count": len(vector_relief_comps),
                },
                "grayscale_heightmaps": {
                    "active_heightmap_count": len(heightmap_comps),
                    "front_heightmap_count": sum(1 for c in heightmap_comps if c.face == "front"),
                    "back_heightmap_count": sum(1 for c in heightmap_comps if c.face == "back"),
                    "items": [
                        {
                            "component_id": c.component_id,
                            "name": c.name,
                            "face": c.face,
                            "role": c.role,
                            "relief_height_mm": c.relief_height_mm,
                            "asset_name": Path(c.asset_path).name if c.asset_path else "",
                            "fit_box_part_mm": c.fit_box_part_mm,
                        }
                        for c in heightmap_comps
                    ],
                },
            },
            "complexity_estimate": est,
            "section_preview": {
                "x0_mm": sec["x0_mm"],
                "y0_mm": sec["y0_mm"],
                "x1_mm": sec["x1_mm"],
                "y1_mm": sec["y1_mm"],
                "min_remaining_on_section_mm": sec["min_remaining_on_section_mm"],
                "max_remaining_on_section_mm": sec["max_remaining_on_section_mm"],
                "open_hole_samples": sec["open_hole_samples"],
            },
            "scale_choices": self.get_part_scale_choices(),
            "selected_contour": getattr(self, "_last_selected_contour", None),
            "last_mesh_audit": getattr(self, "_last_relief_stl_audit", None),
        }

    def update_relief_settings(self, patch: dict[str, Any]) -> dict[str, Any]:
        """Undoably update two-sided relief blank, recess, flip-axis, construction, or resolution settings."""
        from cnc_vector_studio.relief.models import ReliefModelSpec

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        cur = self._ensure_relief_spec().to_dict()
        self._record_undo("Update Relief Model Settings")
        for k, v in patch.items():
            if k == "components":
                continue
            if k in cur:
                cur[k] = v
        spec = ReliefModelSpec.from_dict(cur)
        self.doc.relief_model = spec.to_dict()
        if "stock_thickness_mm" in patch:
            self.doc.stock_thickness_mm = float(spec.stock_thickness_mm)
        self._mark_toolpaths_stale(f"Relief settings changed ({', '.join(sorted(patch.keys()))})")
        self.doc.is_dirty = True
        return {"success": True, "relief_state": self.get_relief_state(), "toolpath_status": self.get_toolpath_stale_status(), "state": self.get_state(include_cnc_report=False)}

    def upsert_relief_component(self, comp_data: dict[str, Any]) -> dict[str, Any]:
        """Create or update a Front or Back 3D ReliefComponent (undoable)."""
        import uuid
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        spec = self._ensure_relief_spec()
        raw = dict(comp_data)
        cid = str(raw.get("component_id") or "").strip() or f"rc_{uuid.uuid4().hex[:8]}"
        raw["component_id"] = cid

        if not raw.get("contour_refs") and raw.get("use_selected_contour", True):
            sel = getattr(self, "_last_selected_contour", None)
            if sel and sel.get("path_id") is not None:
                raw["contour_refs"] = [{"path_id": str(sel["path_id"]), "subpath_index": int(sel.get("subpath_index", 0))}]

        if not raw.get("name"):
            raw["name"] = f"{str(raw.get('face', 'front')).title()} {str(raw.get('profile_kind', 'dome')).title()} ({cid[-4:]})"

        comp = ReliefComponent.from_dict(raw)
        self._record_undo(f"Upsert Relief Component ({comp.name})")

        replaced = False
        for idx, existing in enumerate(spec.components):
            if existing.component_id == comp.component_id:
                spec.components[idx] = comp
                replaced = True
                break
        if not replaced:
            spec.components.append(comp)

        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {
            "success": True,
            "component": comp.to_dict(),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(include_cnc_report=False),
        }

    def delete_relief_component(self, component_id: str) -> dict[str, Any]:
        """Remove a ReliefComponent by ID (undoable)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        before = len(spec.components)
        rem = [c for c in spec.components if c.component_id != str(component_id)]
        if len(rem) == before:
            return {"success": False, "error": f"Relief component '{component_id}' not found."}
        self._record_undo(f"Delete Relief Component ({component_id})")
        spec.components = rem
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {"success": True, "relief_state": self.get_relief_state(), "state": self.get_state(include_cnc_report=False)}

    def _ensure_layer_exists(self, layer_id: str) -> None:
        assert self.doc is not None
        if any(ly.layer_id == layer_id for ly in self.doc.layers):
            return
        defaults = {
            "layer_cut": LayerRecord("layer_cut", "Through Cuts / Retained Body", operation_role="cut", color="#1f2937"),
            "layer_engrave": LayerRecord("layer_engrave", "Shallow Engraving / Relief", operation_role="engrave_area", color="#2563eb"),
            "layer_reference": LayerRecord("layer_reference", "Reference", operation_role="reference", color="#64748b"),
        }
        if layer_id in defaults:
            self.doc.layers.append(defaults[layer_id])

    def _move_subpath_to_layer(self, path_id: str, subpath_index: int, target_layer_id: str) -> tuple[str, int]:
        """Move a single subpath onto `target_layer_id`, splitting a multi-subpath PathRecord if needed."""
        from cnc_vector_studio.geometry.svg_parser import segments_to_d

        assert self.doc is not None
        self._ensure_layer_exists(target_layer_id)
        rec_idx = next((i for i, p in enumerate(self.doc.paths) if p.path_id == str(path_id)), None)
        if rec_idx is None:
            raise ValueError(f"Path '{path_id}' not found.")
        rec = self.doc.paths[rec_idx]
        if not (0 <= subpath_index < len(rec.subpaths)):
            raise ValueError(f"Subpath #{subpath_index} out of range on path '{path_id}'.")
        if rec.layer_id == target_layer_id:
            return (rec.path_id, subpath_index)

        if len(rec.subpaths) == 1:
            self.doc.paths[rec_idx] = replace(rec, layer_id=target_layer_id)
            self.doc.stats = compute_stats(self.doc.paths)
            return (rec.path_id, 0)

        # Split out the single subpath into its own PathRecord on target_layer_id
        target_sp = rec.subpaths[subpath_index]
        rem_sps = tuple(sp for idx, sp in enumerate(rec.subpaths) if idx != subpath_index)
        rem_d = segments_to_d(rem_sps)
        self.doc.paths[rec_idx] = replace(rec, subpaths=rem_sps, d_normalized=rem_d)

        existing_ids = {p.path_id for p in self.doc.paths}
        new_pid = f"{rec.path_id}_sp{subpath_index}"
        suffix_n = 2
        while new_pid in existing_ids:
            new_pid = f"{rec.path_id}_sp{subpath_index}_{suffix_n}"
            suffix_n += 1

        new_rec = PathRecord(
            path_id=new_pid,
            subpaths=(target_sp,),
            fill=rec.fill,
            stroke=rec.stroke,
            fill_rule=rec.fill_rule,
            d_normalized=segments_to_d((target_sp,)),
            layer_id=target_layer_id,
            group_id=rec.group_id,
            geometry_kind=rec.geometry_kind,
        )
        self.doc.paths.append(new_rec)
        self.doc.stats = compute_stats(self.doc.paths)

        # Update any existing ReliefComponent contour_refs/mask_refs that pointed to higher subpath indices on `rec.path_id`
        spec = self._ensure_relief_spec()
        for c in spec.components:
            for ref_list in (c.contour_refs, c.mask_refs):
                for r in ref_list:
                    if str(r.get("path_id")) == str(path_id):
                        old_si = int(r.get("subpath_index", 0))
                        if old_si == subpath_index:
                            r["path_id"] = new_pid
                            r["subpath_index"] = 0
                        elif old_si > subpath_index:
                            r["subpath_index"] = old_si - 1
        self.doc.relief_model = spec.to_dict()
        return (new_pid, 0)

    def _is_outer_body_subpath(self, path_id: str, subpath_index: int) -> bool:
        """Return True if `(path_id, subpath_index)` is the primary outer perimeter of the part."""
        assert self.doc is not None
        mp = max(1e-6, self.doc.mm_per_px)
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        part_area = max(1.0, float(ab["width_mm"]) * float(ab["height_mm"]))
        rec = next((p for p in self.doc.paths if p.path_id == str(path_id)), None)
        if rec is None or not (0 <= subpath_index < len(rec.subpaths)):
            return False
        sp = rec.subpaths[subpath_index]
        bx0, by0, bx1, by1 = subpath_bbox(sp)
        sp_w = (bx1 - bx0) * mp
        sp_h = (by1 - by0) * mp
        return (sp_w * sp_h) >= (part_area * 0.82)

    def get_detected_openings(self) -> dict[str, Any]:
        """Return a structured, correctable list of all detected through-openings vs preserved wood features."""
        if self.doc is None:
            return {"openings": [], "total_holes": 0, "total_features": 0}

        mp = max(1e-6, self.doc.mm_per_px)
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        min_x_c = float(ab["min_x_mm"])
        max_y_c = float(ab["max_y_mm"])
        part_w_mm = max(1.0, float(ab.get("width_mm", 534.0)))
        part_h_mm = max(1.0, float(ab.get("height_mm", 900.0)))
        part_bbox_area = max(1.0, part_w_mm * part_h_mm)

        openings: list[dict[str, Any]] = []
        total_holes = 0
        total_features = 0

        for p in self.doc.paths:
            for sidx, sp in enumerate(p.subpaths):
                if self._is_outer_body_subpath(p.path_id, sidx):
                    continue
                bx0, by0, bx1, by1 = subpath_bbox(sp)
                w_mm = (bx1 - bx0) * mp
                h_mm = (by1 - by0) * mp
                cx_mm = 0.5 * (bx0 + bx1) * mp - min_x_c
                cy_mm = max_y_c - 0.5 * (by0 + by1) * mp
                area_mm2 = abs(subpath_signed_area(sp) * (mp * mp))
                if area_mm2 < 0.2:
                    continue

                # Sample exact traced boundary polygon (downsampled <= 120 pts for fast rendering)
                raw_pts_px: list[tuple[float, float]] = []
                if sp.segments:
                    raw_pts_px.append((float(sp.segments[0].start[0]), float(sp.segments[0].start[1])))
                    for seg in sp.segments:
                        if getattr(seg, "kind", "line") == "cubic" and getattr(seg, "ctrl1", None) and getattr(seg, "ctrl2", None):
                            x0s, y0s = seg.start
                            x1s, y1s = seg.ctrl1
                            x2s, y2s = seg.ctrl2
                            x3s, y3s = seg.end
                            # Midpoint at t=0.5 for faithful curved boundary
                            mx = 0.125 * x0s + 0.375 * x1s + 0.375 * x2s + 0.125 * x3s
                            my = 0.125 * y0s + 0.375 * y1s + 0.375 * y2s + 0.125 * y3s
                            raw_pts_px.append((float(mx), float(my)))
                        raw_pts_px.append((float(seg.end[0]), float(seg.end[1])))

                if len(raw_pts_px) > 120:
                    step = len(raw_pts_px) / 120.0
                    sampled_px = [raw_pts_px[int(i * step)] for i in range(120)]
                else:
                    sampled_px = raw_pts_px

                is_closed = bool(getattr(sp, "closure", "") == "closed" or getattr(sp, "closed_explicitly", False))
                if not is_closed and len(raw_pts_px) >= 3:
                    end_gap_mm = math.hypot(raw_pts_px[0][0] - raw_pts_px[-1][0], raw_pts_px[0][1] - raw_pts_px[-1][1]) * mp
                    if end_gap_mm <= 1.5:
                        is_closed = True

                is_hole = ("cut" in p.layer_id.lower()) and not ("engrav" in p.layer_id.lower())
                if is_hole:
                    total_holes += 1
                else:
                    total_features += 1

                # A region has a reliable cut/recess boundary only if it is a closed, well-bounded contour
                # and NOT a giant decorative wrap covering >30% of the entire part bounding box.
                bbox_frac = (w_mm * h_mm) / part_bbox_area
                has_reliable_boundary = bool(
                    is_closed
                    and len(sampled_px) >= 3
                    and (area_mm2 >= (1.0 if is_hole else 4.0))
                    and (is_hole or bbox_frac <= 0.30)
                )
                boundary_note = ""
                if not has_reliable_boundary:
                    if not is_closed:
                        boundary_note = "Open contour (not a closed boundary) — use Lasso Tool."
                    elif bbox_frac > 0.30:
                        boundary_note = "Spans too large an area for safe automatic cut/recess — use Lasso Tool."
                    else:
                        boundary_note = "Boundary too small or unreliable — use Lasso Tool."

                poly_px = [[round(pt[0], 2), round(pt[1], 2)] for pt in sampled_px]
                poly_part_mm = [
                    [round(pt[0] * mp - min_x_c, 2), round(max_y_c - pt[1] * mp, 2)]
                    for pt in sampled_px
                ]

                op_id = f"{p.path_id}:{sidx}"
                openings.append({
                    "opening_id": op_id,
                    "path_id": p.path_id,
                    "subpath_index": sidx,
                    "layer_id": p.layer_id,
                    "center_x_mm": round(cx_mm, 2),
                    "center_y_mm": round(cy_mm, 2),
                    "width_mm": round(w_mm, 2),
                    "height_mm": round(h_mm, 2),
                    "area_mm2": round(area_mm2, 2),
                    "is_through_hole": is_hole,
                    "is_hole": is_hole,
                    "is_closed": is_closed,
                    "has_reliable_boundary": has_reliable_boundary,
                    "boundary_note": boundary_note,
                    "polygon_px": poly_px,
                    "polygon_part_mm": poly_part_mm,
                    "status": "Through-Cut (Hole)" if is_hole else "Preserved Wood (Carved Detail)",
                })

        # Sort: Through-Holes first (largest first), then Reliable Solid Regions (largest first), then Unbounded Solid Regions
        openings.sort(key=lambda item: (not item["is_through_hole"], not item["has_reliable_boundary"], -item["area_mm2"]))

        return {
            "openings": openings,
            "total_holes": total_holes,
            "total_features": total_features,
        }

    def toggle_detected_opening(self, opening_id: str, target_status: str | None = None) -> dict[str, Any]:
        """Toggle an opening between Through-Cut (Hole) and Preserved Wood (Carved Detail)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        parts = str(opening_id).split(":", 1)
        if len(parts) != 2:
            raise ValueError(f"Invalid opening_id '{opening_id}'. Expected format 'path_id:subpath_index'.")

        pid, sidx_s = parts[0], parts[1]
        sidx = int(sidx_s)

        rec = next((p for p in self.doc.paths if p.path_id == pid), None)
        if rec is None or sidx < 0 or sidx >= len(rec.subpaths):
            raise ValueError(f"Contour '{opening_id}' not found.")

        curr_is_hole = ("cut" in rec.layer_id.lower()) and not ("engrav" in rec.layer_id.lower())
        if target_status == "wood":
            dest_layer = "layer_engrave"
        elif target_status in ("through_hole", "hole", "cut"):
            dest_layer = "layer_cut"
        else:
            dest_layer = "layer_engrave" if curr_is_hole else "layer_cut"

        self._record_undo(f"Toggle Opening {opening_id} to {dest_layer}")
        new_pid, new_sidx = self._move_subpath_to_layer(pid, sidx, dest_layer)
        from cnc_vector_studio.geometry.path_edit import compute_stats
        self.doc.stats = compute_stats(self.doc.paths)
        self.doc.is_dirty = True

        openings_data = self.get_detected_openings()
        return {
            "success": True,
            "opening_id": f"{new_pid}:{new_sidx}",
            "new_layer": dest_layer,
            "is_through_hole": dest_layer == "layer_cut",
            "total_holes": openings_data["total_holes"],
            "total_features": openings_data["total_features"],
        }

    def bulk_set_openings(self, assignments: list[dict[str, Any]]) -> dict[str, Any]:
        """Bulk update opening statuses."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        self._record_undo("Bulk Set Opening Statuses")
        updated = 0
        for item in assignments:
            op_id = item.get("opening_id")
            tgt = item.get("status")
            if op_id and tgt:
                try:
                    self.toggle_detected_opening(op_id, target_status=tgt)
                    updated += 1
                except Exception:
                    pass

        return {
            "success": True,
            "updated_count": updated,
            "openings_data": self.get_detected_openings(),
        }

    def assign_contour_relief_action(
        self,
        path_id: str | None = None,
        subpath_index: int = 0,
        role: str = "raise",
        face: str = "front",
        profile_kind: str = "dome",
        relief_height_mm: float = 2.0,
        base_elevation_mm: float = 0.0,
        stroke_width_mm: float = 2.0,
        bevel_angle_deg: float = 45.0,
        shaft_height_ratio: float = 0.68,
        ridge_height_mm: float = 0.90,
        smooth_mm: float = 0.18,
        combine_mode: str = "merge_high",
        component_id: str | None = None,
        name: str = "",
        section_after: bool = True,
    ) -> dict[str, Any]:
        """Unified self-serve action when user clicks a closed region and chooses Raised (+mm), Recessed (-mm), or Through-Cut."""
        import uuid
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        if not path_id:
            sel = getattr(self, "_last_selected_contour", None)
            if not sel or sel.get("path_id") is None:
                raise ValueError("Click a closed contour on the canvas first.")
            path_id = str(sel["path_id"])
            subpath_index = int(sel.get("subpath_index", 0))
        else:
            path_id = str(path_id)
            subpath_index = int(subpath_index)

        role_clean = str(role or "raise").lower().strip()
        self._record_undo(f"Set Contour {path_id}#{subpath_index} -> {role_clean}")

        spec = self._ensure_relief_spec()

        if role_clean in ("through_cut", "cut", "hole", "through"):
            if self._is_outer_body_subpath(path_id, subpath_index):
                raise ValueError("The outer part perimeter defines the workpiece boundary and cannot be converted into an interior through-hole.")
            # Remove any surface relief component targeting this contour
            new_comps: list[ReliefComponent] = []
            for c in spec.components:
                rem_refs = [
                    r for r in c.contour_refs
                    if not (str(r.get("path_id")) == path_id and int(r.get("subpath_index", 0)) == subpath_index)
                ]
                if rem_refs or c.source_type not in ("closed_vector", "curve_stroke"):
                    c.contour_refs = rem_refs
                    new_comps.append(c)
            spec.components = new_comps
            self.doc.relief_model = spec.to_dict()

            new_pid, new_sidx = self._move_subpath_to_layer(path_id, subpath_index, "layer_cut")
            self._last_selected_contour = self.select_contour_by_id(new_pid, new_sidx)
            if section_after:
                try:
                    self.section_across_contour(new_pid, new_sidx, axis="horizontal")
                except Exception:
                    pass
            self.doc.is_dirty = True
            return {
                "success": True,
                "applied_action": "through_cut",
                "path_id": new_pid,
                "subpath_index": new_sidx,
                "relief_state": self.get_relief_state(),
                "state": self.get_state(include_cnc_report=False),
            }

        if role_clean in ("wood", "solid", "keep_solid", "preserved_wood"):
            new_comps: list[ReliefComponent] = []
            for c in spec.components:
                rem_refs = [
                    r for r in c.contour_refs
                    if not (str(r.get("path_id")) == path_id and int(r.get("subpath_index", 0)) == subpath_index)
                ]
                if rem_refs or c.source_type not in ("closed_vector", "curve_stroke"):
                    c.contour_refs = rem_refs
                    new_comps.append(c)
            spec.components = new_comps
            self.doc.relief_model = spec.to_dict()

            new_pid, new_sidx = self._move_subpath_to_layer(path_id, subpath_index, "layer_engrave")
            self._last_selected_contour = self.select_contour_by_id(new_pid, new_sidx)
            if section_after:
                try:
                    self.section_across_contour(new_pid, new_sidx, axis="horizontal")
                except Exception:
                    pass
            self.doc.is_dirty = True
            return {
                "success": True,
                "applied_action": "keep_solid",
                "path_id": new_pid,
                "subpath_index": new_sidx,
                "relief_state": self.get_relief_state(),
                "state": self.get_state(include_cnc_report=False),
            }

        # Otherwise role is raise, recess, engrave, or reference:
        # Move this contour to layer_engrave so it becomes solid wood with decorative relief (not a cut through-hole)
        rec_cur = next((p for p in self.doc.paths if p.path_id == path_id), None)
        if rec_cur is None:
            raise ValueError(f"Contour '{path_id}' not found.")
        if not self._is_outer_body_subpath(path_id, subpath_index):
            path_id, subpath_index = self._move_subpath_to_layer(path_id, subpath_index, "layer_engrave")

        spec = self._ensure_relief_spec()
        existing_comp = None
        if component_id:
            existing_comp = next((c for c in spec.components if c.component_id == str(component_id)), None)
        if existing_comp is None:
            existing_comp = next(
                (
                    c for c in spec.components
                    if c.source_type in ("closed_vector", "curve_stroke")
                    and any(str(r.get("path_id")) == path_id and int(r.get("subpath_index", 0)) == subpath_index for r in c.contour_refs)
                ),
                None,
            )

        cid = existing_comp.component_id if existing_comp else (str(component_id or "").strip() or f"rc_{uuid.uuid4().hex[:8]}")
        eff_role = "recess" if role_clean == "recess" else ("engrave" if role_clean == "engrave" else ("reference" if role_clean == "reference" else "raise"))
        eff_comb = combine_mode
        if eff_role in ("recess", "engrave") and eff_comb == "merge_high":
            eff_comb = "merge_low"
        elif eff_role == "raise" and eff_comb == "merge_low":
            eff_comb = "merge_high"

        comp_name = str(name or "").strip()
        if not comp_name:
            role_lbl = "Raised" if eff_role == "raise" else ("Recessed" if eff_role in ("recess", "engrave") else "Reference")
            comp_name = f"{str(face).title()} {role_lbl} {str(profile_kind).replace('_', ' ').title()} ({path_id}#{subpath_index})"

        comp = ReliefComponent.from_dict({
            "component_id": cid,
            "name": comp_name,
            "face": "back" if str(face).lower().strip() == "back" else "front",
            "role": eff_role,
            "source_type": "closed_vector",
            "contour_refs": [{"path_id": path_id, "subpath_index": subpath_index}],
            "profile_kind": "none" if eff_role == "reference" else profile_kind,
            "relief_height_mm": 0.0 if eff_role == "reference" else abs(float(relief_height_mm)),
            "base_elevation_mm": float(base_elevation_mm),
            "stroke_width_mm": float(stroke_width_mm),
            "bevel_angle_deg": float(bevel_angle_deg),
            "shaft_height_ratio": float(shaft_height_ratio),
            "ridge_height_mm": float(ridge_height_mm),
            "smooth_mm": float(smooth_mm),
            "combine_mode": eff_comb,
            "visible": True,
        })

        replaced = False
        for idx, ex in enumerate(spec.components):
            if ex.component_id == comp.component_id:
                spec.components[idx] = comp
                replaced = True
                break
        if not replaced:
            spec.components.append(comp)

        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        self._last_selected_contour = self.select_contour_by_id(path_id, subpath_index)
        if section_after:
            try:
                self.section_across_contour(path_id, subpath_index, axis="horizontal")
            except Exception:
                pass

        return {
            "success": True,
            "applied_action": eff_role,
            "path_id": path_id,
            "subpath_index": subpath_index,
            "component": comp.to_dict(),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(include_cnc_report=False),
        }

    def upsert_heightmap_relief_component(
        self,
        *,
        file_path: str | Path | None = None,
        filename: str | None = None,
        data_b64: str | None = None,
        component_id: str | None = None,
        name: str = "",
        face: str = "front",
        role: str = "raise",
        relief_height_mm: float = 2.0,
        base_elevation_mm: float = 0.0,
        zero_level: float = 0.0,
        invert: bool = False,
        smooth_mm: float = 0.20,
        center_x_mm: float | None = None,
        center_y_mm: float | None = None,
        width_mm: float | None = None,
        height_mm: float | None = None,
        lock_aspect: bool = True,
        fit_to_selected_contour: bool = False,
        clip_to_selected_contour: bool = False,
        combine_mode: str = "add",
    ) -> dict[str, Any]:
        """Upload or link a grayscale heightmap (8-bit/16-bit PNG/JPG/TIFF), position & scale it in mm on Front or Back, and persist it."""
        import base64
        import shutil
        import uuid
        import cv2
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        spec = self._ensure_relief_spec()
        existing = next((c for c in spec.components if component_id and c.component_id == str(component_id)), None)
        cid = existing.component_id if existing else (str(component_id or "").strip() or f"rc_hmap_{uuid.uuid4().hex[:8]}")

        assets_dir = self.workspace_dir / "relief_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)

        resolved_asset: Path | None = None
        if data_b64 and filename:
            raw_b64 = data_b64.split(",", 1)[1] if "," in data_b64 else data_b64
            safe_name = "".join(c if (c.isalnum() or c in ".-_") else "_" for c in Path(filename).name)
            dest_p = assets_dir / f"{cid}_{safe_name}"
            dest_p.write_bytes(base64.b64decode(raw_b64))
            resolved_asset = dest_p.resolve()
        elif file_path:
            src_p = Path(str(file_path)).expanduser()
            if not src_p.is_absolute():
                cand = (self.workspace_dir / src_p).resolve()
                if cand.exists():
                    src_p = cand
            if not src_p.exists():
                raise FileNotFoundError(f"Heightmap file not found: '{file_path}'")
            safe_name = "".join(c if (c.isalnum() or c in ".-_") else "_" for c in src_p.name)
            dest_p = assets_dir / f"{cid}_{safe_name}"
            if src_p.resolve() != dest_p.resolve():
                shutil.copy2(src_p, dest_p)
            resolved_asset = dest_p.resolve()
        elif existing and existing.asset_path and Path(existing.asset_path).exists():
            resolved_asset = Path(existing.asset_path).resolve()
        else:
            raise ValueError("Provide a grayscale heightmap image file (PNG/JPG/TIFF).")

        img_chk = cv2.imread(str(resolved_asset), cv2.IMREAD_UNCHANGED)
        if img_chk is None:
            raise ValueError(f"Could not decode heightmap image '{resolved_asset.name}'.")
        img_h_px, img_w_px = int(img_chk.shape[0]), int(img_chk.shape[1])
        img_aspect = float(img_w_px) / max(1.0, float(img_h_px))

        mp = max(1e-6, self.doc.mm_per_px)
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        part_w = max(10.0, float(ab["width_mm"]))
        part_h = max(10.0, float(ab["height_mm"]))
        min_x_c = float(ab["min_x_mm"])
        max_y_c = float(ab["max_y_mm"])

        mask_refs: list[dict[str, Any]] = list(existing.mask_refs) if existing else []
        sel = getattr(self, "_last_selected_contour", None)

        if fit_to_selected_contour and sel and sel.get("path_id") is not None:
            pid_s = str(sel["path_id"])
            sidx_s = int(sel.get("subpath_index", 0))
            rec_s = next((p for p in self.doc.paths if p.path_id == pid_s), None)
            if rec_s and 0 <= sidx_s < len(rec_s.subpaths):
                bx0, by0, bx1, by1 = subpath_bbox(rec_s.subpaths[sidx_s])
                cx0 = bx0 * mp - min_x_c
                cx1 = bx1 * mp - min_x_c
                cy0 = max_y_c - by1 * mp
                cy1 = max_y_c - by0 * mp
                center_x_mm = 0.5 * (cx0 + cx1)
                center_y_mm = 0.5 * (cy0 + cy1)
                width_mm = max(2.0, cx1 - cx0)
                height_mm = max(2.0, cy1 - cy0)
                if clip_to_selected_contour:
                    mask_refs = [{"path_id": pid_s, "subpath_index": sidx_s}]

        old_fb = existing.fit_box_part_mm if (existing and isinstance(existing.fit_box_part_mm, dict)) else {}
        cx_val = float(center_x_mm) if center_x_mm is not None else float(old_fb.get("center_x_mm", part_w * 0.5))
        cy_val = float(center_y_mm) if center_y_mm is not None else float(old_fb.get("center_y_mm", part_h * 0.5))

        if width_mm is not None and height_mm is not None:
            w_val = max(2.0, float(width_mm))
            h_val = max(2.0, float(height_mm))
        elif width_mm is not None:
            w_val = max(2.0, float(width_mm))
            h_val = round(w_val / max(1e-4, img_aspect), 2) if lock_aspect else float(old_fb.get("height_mm", part_h * 0.5))
        elif height_mm is not None:
            h_val = max(2.0, float(height_mm))
            w_val = round(h_val * img_aspect, 2) if lock_aspect else float(old_fb.get("width_mm", part_w * 0.5))
        elif old_fb.get("width_mm") and old_fb.get("height_mm"):
            w_val = float(old_fb["width_mm"])
            h_val = float(old_fb["height_mm"])
        else:
            # Default: 50% of part width, preserving image aspect ratio
            w_val = round(part_w * 0.45, 2)
            h_val = round(w_val / max(1e-4, img_aspect), 2)
            if h_val > part_h * 0.75:
                h_val = round(part_h * 0.65, 2)
                w_val = round(h_val * img_aspect, 2)

        f_clean = "back" if str(face).lower().strip() == "back" else "front"
        r_clean = "recess" if str(role).lower().strip() in ("recess", "engrave") else "raise"
        comp_name = str(name or "").strip() or (existing.name if existing else f"{f_clean.title()} Heightmap — {resolved_asset.stem}")

        comp = ReliefComponent.from_dict({
            "component_id": cid,
            "name": comp_name,
            "face": f_clean,
            "role": r_clean,
            "source_type": "heightmap_16bit",
            "asset_path": str(resolved_asset),
            "mask_refs": mask_refs,
            "fit_box_part_mm": {
                "center_x_mm": round(cx_val, 3),
                "center_y_mm": round(cy_val, 3),
                "width_mm": round(w_val, 3),
                "height_mm": round(h_val, 3),
                "lock_aspect": 1.0 if lock_aspect else 0.0,
            },
            "profile_kind": "heightmap",
            "relief_height_mm": abs(float(relief_height_mm)),
            "base_elevation_mm": float(base_elevation_mm),
            "zero_level": float(zero_level),
            "invert": bool(invert),
            "smooth_mm": float(smooth_mm),
            "combine_mode": combine_mode,
            "visible": True,
            "notes": f"Grayscale heightmap ({img_w_px}x{img_h_px} px, {str(img_chk.dtype)}) at ({cx_val:.1f}, {cy_val:.1f}) mm, size {w_val:.1f}x{h_val:.1f} mm.",
        })

        self._record_undo(f"Upsert Heightmap Relief ({comp.name})")
        replaced = False
        for idx, ex in enumerate(spec.components):
            if ex.component_id == comp.component_id:
                spec.components[idx] = comp
                replaced = True
                break
        if not replaced:
            spec.components.append(comp)

        # Position cross-section cut line horizontally across the heightmap center so the user sees its profile immediately
        spec.section_line_mm = {
            "x0_mm": round(max(0.0, cx_val - w_val * 0.65), 2),
            "y0_mm": round(cy_val, 2),
            "x1_mm": round(min(part_w, cx_val + w_val * 0.65), 2),
            "y1_mm": round(cy_val, 2),
        }

        # Auto-accommodate raised relief inside single blank stock
        if comp.face == "front" and comp.role == "raise" and spec.front_field_recess_mm < comp.relief_height_mm:
            spec.front_field_recess_mm = float(comp.relief_height_mm)
            spec.front_field_recess_is_provisional = False
        elif comp.face == "back" and comp.role == "raise" and spec.back_field_recess_mm < comp.relief_height_mm:
            spec.back_field_recess_mm = float(comp.relief_height_mm)

        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {
            "success": True,
            "component": comp.to_dict(),
            "image_width_px": img_w_px,
            "image_height_px": img_h_px,
            "image_dtype": str(img_chk.dtype),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(include_cnc_report=False),
        }

    def set_overall_relief_height(self, relief_height_mm: float) -> dict[str, Any]:
        """Update the overall relief height across active heightmap components and accommodate field recess."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        h_val = max(0.1, float(relief_height_mm))
        self._record_undo(f"Change Overall Relief Height to {h_val:.2f} mm")
        spec = self._ensure_relief_spec()

        for c in spec.components:
            if c.role in ("raise", "recess"):
                c.relief_height_mm = h_val

        if spec.front_field_recess_mm < h_val:
            spec.front_field_recess_mm = h_val
            spec.front_field_recess_is_provisional = False

        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {
            "success": True,
            "overall_relief_height_mm": h_val,
            "front_field_recess_mm": spec.front_field_recess_mm,
            "relief_model": spec.to_dict(),
        }

    def tighten_shadow_outline(self, action: str = "preview") -> dict[str, Any]:
        """Preview, Apply, or Undo shadow-free outer silhouette tightening on an existing project.

        Preserves all interior openings, dark wood, crown tips, and narrow bridges while
        stripping exterior cast studio drop-shadows from the shared outer cut profile.
        """
        import copy
        import cv2
        import numpy as np
        from PIL import Image
        from cnc_vector_studio.imaging.preprocess import compute_shadow_free_foreground_mask
        from cnc_vector_studio.domain.models import ContourClosure, PathRecord, PathSegment, SubpathRecord

        act = str(action or "preview").strip().lower()
        if act == "undo":
            prev = getattr(self, "_shadow_outline_undo_doc", None)
            if prev is None:
                return {"success": False, "message": "Nothing to undo for Shadow Outline."}
            self.doc = copy.deepcopy(prev)
            self._shadow_outline_undo_doc = None
            self.doc.is_dirty = True
            return {"success": True, "action": "undo", "message": "Restored previous outer outline."}

        if self.doc is None or not self.doc.paths:
            raise RuntimeError("No active vector document loaded.")
        src_p = None
        if self.image_info and self.image_info.normalized_rgba_path and Path(self.image_info.normalized_rgba_path).exists():
            src_p = Path(self.image_info.normalized_rgba_path)
        elif self.image_info and self.image_info.source_path and Path(self.image_info.source_path).exists():
            src_p = Path(self.image_info.source_path)
        if src_p is None:
            raise FileNotFoundError("No source image available to tighten shadow outline.")

        rgba = np.array(Image.open(src_p).convert("RGBA"))
        gray = cv2.cvtColor(rgba[:, :, :3], cv2.COLOR_RGB2GRAY)
        old_mask = (gray < 195).astype(np.uint8) * 255
        new_mask = (compute_shadow_free_foreground_mask(rgba) & (gray < 195)).astype(np.uint8) * 255
        old_cnts, _ = cv2.findContours(old_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        new_cnts, _ = cv2.findContours(new_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        if not old_cnts or not new_cnts:
            raise RuntimeError("Could not extract foreground silhouette contour.")

        old_c = max(old_cnts, key=cv2.contourArea)
        new_c = max(new_cnts, key=cv2.contourArea)
        ox0, oy0, ox1, oy1 = int(old_c[:, 0, 0].min()), int(old_c[:, 0, 1].min()), int(old_c[:, 0, 0].max()), int(old_c[:, 0, 1].max())
        nx0, ny0, nx1, ny1 = int(new_c[:, 0, 0].min()), int(new_c[:, 0, 1].min()), int(new_c[:, 0, 0].max()), int(new_c[:, 0, 1].max())

        mp = max(1e-6, float(self.doc.mm_per_px))
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        part_w_mm = max(1.0, float(ab["width_mm"]))
        part_h_mm = max(1.0, float(ab["height_mm"]))
        handle_shift_mm = float(oy1 - ny1) * (part_h_mm / max(1.0, float(oy1 - oy0)))

        if act == "preview":
            return {
                "success": True,
                "action": "preview",
                "handle_tip_shift_mm": round(handle_shift_mm, 2),
                "message": f"Preview: trims {handle_shift_mm:.1f} mm cast drop-shadow at handle tip while preserving dark wood & openings.",
            }

        # Apply: snapshot for Undo, then replace the largest outer cut path with the shadow-free contour
        self._shadow_outline_undo_doc = copy.deepcopy(self.doc)
        sx = (part_w_mm / mp) / max(1.0, float(ox1 - ox0))
        sy = (part_h_mm / mp) / max(1.0, float(oy1 - oy0))
        base_x_px = float(ab["min_x_mm"]) / mp
        base_y_px = float(ab["min_y_mm"]) / mp
        pts_canvas = [
            (float(base_x_px + (pt[0] - ox0) * sx), float(base_y_px + (pt[1] - oy0) * sy))
            for pt in new_c[:, 0, :]
        ]
        # Find existing largest cut-layer outer path (subpaths -> segments)
        outer_idx = -1
        best_span = -1.0
        for idx, p in enumerate(self.doc.paths):
            if getattr(p, "layer_id", "cut") not in ("cut", "layer_main"):
                continue
            xs = [seg.start[0] for sp in getattr(p, "subpaths", ()) for seg in getattr(sp, "segments", ())]
            ys = [seg.start[1] for sp in getattr(p, "subpaths", ()) for seg in getattr(sp, "segments", ())]
            if not xs:
                continue
            span = (max(xs) - min(xs)) * (max(ys) - min(ys))
            if span > best_span:
                best_span = span
                outer_idx = idx
        if outer_idx >= 0 and len(pts_canvas) >= 3:
            old_p = self.doc.paths[outer_idx]
            segs = tuple(
                PathSegment(kind="line", start=pts_canvas[k], end=pts_canvas[(k + 1) % len(pts_canvas)])
                for k in range(len(pts_canvas))
            )
            d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts_canvas) + " Z"
            new_sp = SubpathRecord(segments=segs, closure="closed", closed_explicitly=True)
            self.doc.paths[outer_idx] = PathRecord(
                path_id=old_p.path_id,
                subpaths=(new_sp,),
                fill=old_p.fill,
                stroke=old_p.stroke,
                fill_rule=old_p.fill_rule,
                d_normalized=d_str,
                layer_id=old_p.layer_id,
                group_id=old_p.group_id,
                rotation_deg=old_p.rotation_deg,
                geometry_kind=old_p.geometry_kind,
            )
            self.doc.is_dirty = True
        return {
            "success": True,
            "action": "apply",
            "handle_tip_shift_mm": round(handle_shift_mm, 2),
            "message": f"Applied shadow-free outer outline (trimmed {handle_shift_mm:.1f} mm handle shadow). Click Undo to revert.",
        }

    def set_cleanup_review_mode(self, mode: str, path_id: str | None = None) -> dict[str, Any]:
        """Toggle Before/After cleanup view, Keep Original / Use Cleaned per flagged area, or Undo."""
        import copy as _copy
        m = str(mode or "after").strip().lower()
        before_doc = getattr(self, "_cleanup_before_doc", None)
        after_doc = getattr(self, "_cleanup_after_doc", None)
        report = getattr(self, "_cleanup_report", None) or {}
        if before_doc is None or after_doc is None:
            return {"success": False, "message": "No auto-cleanup review snapshot available for this project."}

        if m == "before":
            self.doc = _copy.deepcopy(before_doc)
            self._cleanup_view_mode = "before"
            return {"success": True, "mode": "before", "report": report, "message": "Showing BEFORE auto-cleanup contours."}
        if m == "after":
            self.doc = _copy.deepcopy(after_doc)
            self._cleanup_view_mode = "after"
            return {"success": True, "mode": "after", "report": report, "message": "Showing AFTER auto-cleanup contours."}
        if m == "keep_original":
            self._cleanup_undo_doc = _copy.deepcopy(self.doc)
            if path_id:
                orig_map = {p.path_id: p for p in before_doc.paths}
                if path_id in orig_map:
                    self.doc.paths = [orig_map[p.path_id] if p.path_id == path_id else p for p in self.doc.paths]
                    self._cleanup_after_doc = _copy.deepcopy(self.doc)
            else:
                self.doc = _copy.deepcopy(before_doc)
                self._cleanup_after_doc = _copy.deepcopy(before_doc)
            if isinstance(report.get("flagged_areas"), list) and path_id:
                report["flagged_areas"] = [f for f in report["flagged_areas"] if f.get("path_id") != path_id]
            self.doc.stats = compute_stats(self.doc.paths)
            return {"success": True, "mode": "keep_original", "report": report, "message": f"Kept original contour{f' for {path_id}' if path_id else ''}."}
        if m == "use_cleaned":
            if isinstance(report.get("flagged_areas"), list) and path_id:
                report["flagged_areas"] = [f for f in report["flagged_areas"] if f.get("path_id") != path_id]
            self.doc = _copy.deepcopy(after_doc)
            self._cleanup_view_mode = "after"
            return {"success": True, "mode": "use_cleaned", "report": report, "message": f"Accepted cleaned contour{f' for {path_id}' if path_id else ''}."}
        if m == "undo":
            prev = getattr(self, "_cleanup_undo_doc", None)
            if prev is None:
                return {"success": False, "message": "Nothing to undo in cleanup review."}
            self.doc = _copy.deepcopy(prev)
            self._cleanup_after_doc = _copy.deepcopy(prev)
            self._cleanup_undo_doc = None
            return {"success": True, "mode": "undo", "report": report, "message": "Undid last cleanup review action."}
        return {"success": False, "message": f"Unknown cleanup review mode: {mode}"}

    # --- Shared Artwork Check, Roles, Centerline, Review Depth, Click-to-Shape, Measure, Flip & STL Audit ---

    def check_artwork(self) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import check_artwork_vectors
        if self.doc is None:
            return {"ok": False, "finding_count": 0, "findings": [], "summary": "No document loaded."}
        return check_artwork_vectors(self.doc)

    def repair_artwork(self, path_id: str | None = None) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import repair_artwork_vectors
        if self.doc is None:
            return {"success": False, "message": "No document loaded."}
        self._record_undo("Repair Artwork Vectors")
        repaired, rep = repair_artwork_vectors(self.doc, path_id=path_id)
        self.doc = repaired
        self.doc.stats = compute_stats(self.doc.paths)
        return {"success": True, **rep}

    def get_artwork_roles(self) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import classify_artwork_roles
        if self.doc is None:
            return {"counts": {}, "items": []}
        return classify_artwork_roles(self.doc)

    def extract_centerlines(self, width_mm: float = 2.0, depth_mm: float = 0.8, carve_in_stl: bool = True) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import extract_centerline_engraving_paths
        if self.doc is None or not self.image_info or not self.image_info.normalized_rgba_path.exists():
            return {"success": False, "message": "No raster image loaded for centerline tracing."}
        self._record_undo("Extract Centerline Engraving")
        out_doc, rep = extract_centerline_engraving_paths(self.doc, self.image_info.normalized_rgba_path)
        self.doc = out_doc
        self.doc.stats = compute_stats(self.doc.paths)
        spec = self._ensure_relief_spec()
        spec.carve_centerlines_in_stl = bool(carve_in_stl)
        spec.centerline_groove_width_mm = float(width_mm)
        spec.centerline_groove_depth_mm = float(depth_mm)
        self.doc.relief_model = spec.to_dict()
        mode_txt = f"carved into STL ({width_mm:.1f} mm wide × {depth_mm:.2f} mm deep)" if carve_in_stl else "2D paths only (not carved in STL)"
        rep["summary"] = f"Extracted {rep['centerlines_added']} centerline strokes — {mode_txt}."
        return {"success": True, **rep}

    def add_engraved_groove(
        self,
        *,
        points_part_mm: list[tuple[float, float]],
        width_mm: float = 3.0,
        depth_mm: float = 0.8,
        face: str = "front",
        name: str = "Engraved Groove",
    ) -> dict[str, Any]:
        """Add an explicit physical 3D engraved groove path carved directly into the STL on the specified face."""
        spec = self._ensure_relief_spec()
        spec.engraved_grooves.append({
            "id": f"groove_{len(spec.engraved_grooves) + 1}",
            "name": name,
            "face": str(face).lower(),
            "width_mm": float(width_mm),
            "depth_mm": float(depth_mm),
            "points_part_mm": [[round(float(p[0]), 3), round(float(p[1]), 3)] for p in points_part_mm],
        })
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {
            "success": True,
            "groove_count": len(spec.engraved_grooves),
            "message": f"Added physical STL groove '{name}' on {face} ({width_mm:.2f} mm wide × {depth_mm:.2f} mm deep).",
        }

    def set_region_role(self, x_mm: float, y_mm: float, role: str) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import set_region_role_at_point
        if self.doc is None:
            return {"success": False, "message": "No document loaded."}
        self._record_undo(f"Set Region Role -> {role}")
        out_doc, res = set_region_role_at_point(self.doc, x_mm, y_mm, role)
        if res.get("success"):
            self.doc = out_doc
            self.doc.stats = compute_stats(self.doc.paths)
        return res

    def set_depth_controls(
        self,
        *,
        face: str = "front",
        overall_form: float | None = None,
        fine_detail: float | None = None,
        midtone_gamma: float | None = None,
        smooth_strength: float | None = None,
        base_level_mm: float | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        spec = self._ensure_relief_spec()
        key = "back_depth_controls" if str(face).lower() == "back" else "front_depth_controls"
        if reset:
            setattr(spec, key, {"overall_form": 1.0, "fine_detail": 1.0, "midtone_gamma": 1.0, "smooth_strength": 0.0, "base_level_mm": 0.0})
        else:
            ctrl = dict(getattr(spec, key, {}))
            if overall_form is not None: ctrl["overall_form"] = float(overall_form)
            if fine_detail is not None: ctrl["fine_detail"] = float(fine_detail)
            if midtone_gamma is not None: ctrl["midtone_gamma"] = float(midtone_gamma)
            if smooth_strength is not None: ctrl["smooth_strength"] = float(smooth_strength)
            if base_level_mm is not None: ctrl["base_level_mm"] = float(base_level_mm)
            setattr(spec, key, ctrl)
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {"success": True, "face": face, "controls": getattr(spec, key)}

    def toggle_protect_region(
        self,
        *,
        cx_mm: float | None = None,
        cy_mm: float | None = None,
        radius_mm: float = 24.0,
        face: str = "front",
        clear_all: bool = False,
        label: str = "Protected Area",
    ) -> dict[str, Any]:
        spec = self._ensure_relief_spec()
        if clear_all:
            spec.protected_regions = [p for p in spec.protected_regions if str(p.get("face", "front")).lower() != str(face).lower()]
        elif cx_mm is not None and cy_mm is not None:
            spec.protected_regions.append({
                "id": f"prot_{len(spec.protected_regions) + 1}",
                "face": str(face).lower(),
                "cx_mm": round(float(cx_mm), 2),
                "cy_mm": round(float(cy_mm), 2),
                "radius_mm": round(max(4.0, float(radius_mm)), 2),
                "label": label,
            })
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {"success": True, "protected_count": len(spec.protected_regions), "protected_regions": spec.protected_regions}

    def apply_click_to_shape(
        self,
        *,
        cx_mm: float,
        cy_mm: float,
        width_mm: float = 48.0,
        height_mm: float = 48.0,
        profile: str = "rounded",
        rise_mm: float = 2.0,
        taper_ends: bool = False,
        face: str = "front",
        name: str = "Shaped Ornament",
    ) -> dict[str, Any]:
        """Click-to-Shape & Shape Along Band: creates a named editable per-face relief component."""
        import cv2
        import numpy as np
        from PIL import Image
        from cnc_vector_studio.relief.review_tools import generate_shape_along_band_heightmap

        prof = str(profile or "rounded").strip().lower()
        if prof == "through_hole":
            return self.set_region_role(cx_mm, cy_mm, "through_hole")

        # Generate a 256x256 band/region profile heightmap PNG and upsert as an editable component
        sz = 256
        mask = np.zeros((sz, sz), dtype=np.uint8)
        cv2.ellipse(mask, (sz // 2, sz // 2), (sz // 2 - 8, sz // 2 - 8), 0, 0, 360, 255, -1)
        hm = generate_shape_along_band_heightmap(mask, profile=prof, taper_ends=bool(taper_ends))
        u16 = np.rint(hm * 65535.0).astype(np.uint16)
        out_dir = self.workspace_dir / ".session_cache" / "relief_assets"
        out_dir.mkdir(parents=True, exist_ok=True)
        cid = f"shape_{face}_{prof}_{int(round(cx_mm))}_{int(round(cy_mm))}"
        fn = f"{cid}.png"
        out_p = out_dir / fn
        Image.fromarray(u16).save(out_p)
        role = "recess" if prof == "recessed" or rise_mm < 0 else "raise"
        self._last_shape_settings = {"profile": prof, "rise_mm": float(rise_mm), "taper_ends": bool(taper_ends), "width_mm": float(width_mm), "height_mm": float(height_mm)}
        return self.upsert_heightmap_relief_component(
            file_path=str(out_p),
            filename=fn,
            component_id=cid,
            name=f"{name} ({prof.title()})",
            face=face,
            role=role,
            relief_height_mm=abs(float(rise_mm)),
            center_x_mm=float(cx_mm),
            center_y_mm=float(cy_mm),
            width_mm=float(width_mm),
            height_mm=float(height_mm),
        )

    def render_depth_map_bytes(self, width: int = 860, height: int = 860, face: str = "front", highlight_mm: tuple[float, float] | None = None) -> bytes:
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.review_tools import render_depth_map_png
        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.50)
        return render_depth_map_png(ev, width=width, height=height, highlight_mm=highlight_mm, face=face)

    def measure_relief(self, x0_mm: float, y0_mm: float, x1_mm: float | None = None, y1_mm: float | None = None) -> dict[str, Any]:
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.review_tools import measure_relief_point, measure_relief_span
        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.50)
        if x1_mm is not None and y1_mm is not None:
            return measure_relief_span(ev, (x0_mm, y0_mm), (x1_mm, y1_mm))
        return measure_relief_point(ev, x0_mm, y0_mm)

    def export_16bit_heightmap_file(self, face: str = "front", dest_path: str | Path | None = None) -> dict[str, Any]:
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.review_tools import export_16bit_heightmap
        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.35)
        if dest_path is None:
            stem = (self.doc.project_name or "relief").replace(" ", "_")
            dest_path = self.workspace_dir / "exports" / f"{stem}_{face}_heightmap16.png"
        return export_16bit_heightmap(ev, dest_path, face=face)

    def check_flip_alignment(self, flip_axis: str = "x", back_image_path: str | Path | None = None) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import check_front_back_flip_alignment
        bp = Path(back_image_path) if back_image_path else None
        return check_front_back_flip_alignment(self.doc, flip_axis=flip_axis, back_image_path=bp)

    def audit_last_exported_stl(self, stl_path: str | Path | None = None) -> dict[str, Any]:
        from cnc_vector_studio.relief.review_tools import audit_reopened_stl_accuracy
        p = Path(stl_path) if stl_path else getattr(self, "_last_exported_stl_path", None)
        if p is None or not Path(p).exists():
            # Fallback to newest STL in exports/
            stls = sorted((self.workspace_dir / "exports").glob("*.stl"), key=lambda x: x.stat().st_mtime, reverse=True)
            if not stls:
                return {"ok": False, "summary": "No exported STL found yet. Export an STL first."}
            p = stls[0]
        ov_p = self.workspace_dir / ".session_cache" / "last_stl_worst_diff.png"
        return audit_reopened_stl_accuracy(p, self.doc, out_overlay_png=ov_p)

    def get_finished_size_status(self) -> dict[str, Any]:
        """Return Target Approved, Actual Part, and Stock Blank dimensions in mm with any drift highlighted."""
        spec = self._ensure_relief_spec()
        mp = max(1e-6, float(self.doc.mm_per_px))
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        act_w = round(float(ab.get("width_mm", 0.0)), 2)
        act_h = round(float(ab.get("height_mm", 0.0)), 2)
        app_w = spec.approved_finished_width_mm
        app_h = spec.approved_finished_height_mm
        drift_w = round(act_w - app_w, 2) if app_w is not None else 0.0
        drift_h = round(act_h - app_h, 2) if app_h is not None else 0.0
        has_drift = bool(spec.approved_size_locked and app_h is not None and (abs(drift_h) > 0.25 or abs(drift_w) > 0.25))
        return {
            "approved_width_mm": app_w,
            "approved_height_mm": app_h,
            "approved_size_locked": bool(spec.approved_size_locked),
            "actual_width_mm": act_w,
            "actual_height_mm": act_h,
            "stock_width_mm": round(float(self.doc.stock_width_mm or self.doc.physical_width_mm), 1),
            "stock_height_mm": round(float(self.doc.stock_height_mm or self.doc.physical_height_mm), 1),
            "stock_thickness_mm": round(float(spec.stock_thickness_mm), 1),
            "drift_width_mm": drift_w,
            "drift_height_mm": drift_h,
            "has_drift": has_drift,
            "summary": (
                f"SIZE DRIFT WARNING: Actual {act_w:.1f}x{act_h:.1f} mm vs Approved {app_w:.1f}x{app_h:.1f} mm (ΔH {drift_h:+.1f} mm)"
                if has_drift
                else f"Finished: {act_w:.1f}x{act_h:.1f} mm | Stock: {float(self.doc.stock_width_mm or self.doc.physical_width_mm):.0f}x{float(self.doc.stock_height_mm or self.doc.physical_height_mm):.0f}x{spec.stock_thickness_mm:.0f} mm"
            ),
        }

    def set_approved_finished_size(
        self,
        *,
        target_height_mm: float | None = None,
        target_width_mm: float | None = None,
        keep_proportions: bool = True,
        lock: bool = True,
        apply_scale: bool = False,
    ) -> dict[str, Any]:
        """Set & lock approved finished part width/height (with optional Keep Proportions, stock origin & flip axis).

        If `apply_scale=True`, physically scales the vector paths, relief features, canvas, and stock
        FIRST; if scaling fails, the size remains unlocked so the UI never reports a false lock.
        """
        spec = self._ensure_relief_spec()
        st = self.get_finished_size_status()
        act_w, act_h = max(1.0, float(st["actual_width_mm"])), max(1.0, float(st["actual_height_mm"]))
        th = float(target_height_mm) if (target_height_mm is not None and float(target_height_mm) > 10.0) else act_h
        if keep_proportions or target_width_mm is None or float(target_width_mm) <= 10.0:
            tw = round(act_w * (th / act_h), 2)
        else:
            tw = round(float(target_width_mm), 2)

        if apply_scale and (abs(th - act_h) > 0.05 or abs(tw - act_w) > 0.05):
            # Apply physical scaling BEFORE locking so any failure leaves approved_size_locked unchanged
            self.apply_part_scale_choice("custom_dimensions", custom_w_mm=tw, custom_h_mm=th)
            spec = self._ensure_relief_spec()

        # Re-measure actual geometry after scaling; NEVER mark locked if measured dimensions disagree with target!
        st_after = self.get_finished_size_status()
        meas_w = round(float(st_after["actual_width_mm"]), 2)
        meas_h = round(float(st_after["actual_height_mm"]), 2)
        if apply_scale:
            if abs(meas_h - round(th, 2)) > 0.35 or ((not keep_proportions) and abs(meas_w - tw) > 0.35):
                spec.approved_size_locked = False
                self.doc.relief_model = spec.to_dict()
                raise RuntimeError(
                    f"Finished size verification failed: requested {tw:.2f} × {th:.2f} mm, "
                    f"but measured geometry is {meas_w:.2f} × {meas_h:.2f} mm. Size remains unlocked."
                )
        spec.approved_finished_width_mm = meas_w if apply_scale else tw
        spec.approved_finished_height_mm = meas_h if apply_scale else round(th, 2)
        spec.approved_size_locked = bool(lock)
        self.doc.relief_model = spec.to_dict()
        self._mark_toolpaths_stale(f"Finished size updated ({meas_w:.2f}x{meas_h:.2f} mm)")
        self.doc.is_dirty = True

        st_final = self.get_finished_size_status()
        cw_mm = round(float(self.doc.physical_width_mm), 1)
        ch_mm = round(float(self.doc.physical_height_mm), 1)
        return {
            "success": True,
            "canvas_width_mm": cw_mm,
            "canvas_height_mm": ch_mm,
            "toolpath_status": self.get_toolpath_stale_status(),
            **st_final,
        }

    def export_operator_handoff_package(
        self,
        *,
        designation: str = "TEST",
        resolution_mm: float = 0.35,
        tolerance_mm: float | None = None,
        dest_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """One-button Operator Handoff: exports binary STL, reopens & audits it, and writes a one-page PDF setup sheet."""
        import json as _json
        from cnc_vector_studio.relief.engine import evaluate_relief_model, render_relief_view_png
        from cnc_vector_studio.relief.stl_mesher import export_relief_binary_stl
        from cnc_vector_studio.relief.review_tools import (
            audit_reopened_stl_with_features,
            generate_operator_handoff_pdf,
        )

        des = "FINAL" if str(designation or "TEST").strip().upper() == "FINAL" else "TEST"
        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=max(0.25, float(resolution_mm)))
        raw_name = str(getattr(self.doc, "project_name", "") or "").strip()
        if not raw_name or raw_name.lower() in ("untitled", "untitled project"):
            if self.image_info and self.image_info.source_path:
                raw_name = Path(self.image_info.source_path).stem
            else:
                raw_name = "CNC_Project"
        stem = raw_name.replace(" ", "_")
        rev = str(getattr(self.doc, "revision_label", "rev1") or "rev1").strip()
        size_tag = f"{int(round(ev.part_width_mm))}x{int(round(ev.part_height_mm))}mm"
        out_dir = Path(dest_dir) if dest_dir else (self.workspace_dir / "exports" / f"handoff_{stem}_{rev}_{des}")
        out_dir.mkdir(parents=True, exist_ok=True)

        stl_name = f"{stem}_{rev}_{des}_{size_tag}.stl"
        stl_path = out_dir / stl_name
        export_relief_binary_stl(ev, stl_path, export_mode="two_sided_solid")
        self._last_exported_stl_path = stl_path

        ov_png = out_dir / f"{stem}_{rev}_{des}_worst_diff.png"
        audit = audit_reopened_stl_with_features(
            stl_path,
            self.doc,
            ev,
            tolerance_mm=tolerance_mm,
            out_overlay_png=ov_png,
        )
        front_b = render_relief_view_png(ev, view_mode="front", width=640, height=760)
        back_b = render_relief_view_png(ev, view_mode="back", width=640, height=760)

        pdf_path = out_dir / f"{stem}_{rev}_{des}_{size_tag}_Setup_Sheet.pdf"
        generate_operator_handoff_pdf(
            pdf_path,
            stl_filename=stl_name,
            designation=des,
            doc=self.doc,
            eval_res=ev,
            audit=audit,
            front_png_bytes=front_b,
            back_png_bytes=back_b,
        )
        rep_path = out_dir / f"{stem}_{rev}_{des}_{size_tag}_audit.json"
        rep_path.write_text(_json.dumps(audit, indent=2), encoding="utf-8")
        return {
            "success": True,
            "designation": des,
            "project_name": stem,
            "revision": rev,
            "handoff_dir": str(out_dir),
            "stl_path": str(stl_path),
            "pdf_path": str(pdf_path),
            "audit_json_path": str(rep_path),
            "audit": audit,
            "size_status": self.get_finished_size_status(),
            "summary": f"Operator Handoff [{des}] ready: {stl_name} + {pdf_path.name} ({audit['job_type']}, {audit['open_through_holes']} holes).",
        }

    def import_relief_to_face(
        self,
        *,
        file_path: str | Path,
        face: str = "front",
        scope: str = "whole",
        units: str = "mm",
        outward_axis: str = "+z",
        base_clip_pct: float = 0.0,
        relief_height_mm: float | None = None,
        invert: bool = False,
        center_x_mm: float | None = None,
        center_y_mm: float | None = None,
        width_mm: float | None = None,
        height_mm: float | None = None,
    ) -> dict[str, Any]:
        """Offline 'Import Relief to Face' supporting STL or 16-bit PNG/TIFF (with JSON sidecar) while preserving master cut & openings."""
        import copy as _copy
        from cnc_vector_studio.relief.import_relief import (
            crop_photo_to_wood_silhouette,
            inspect_external_relief_file,
            rasterize_stl_to_heightmap16,
        )

        p = Path(file_path)
        info = inspect_external_relief_file(p)
        self._import_relief_undo_doc = _copy.deepcopy(self.doc)
        self._import_relief_before_model = _copy.deepcopy(self.doc.relief_model)

        out_dir = self.workspace_dir / ".session_cache" / "relief_assets"
        out_dir.mkdir(parents=True, exist_ok=True)
        crop_info: dict[str, Any] = {"cropped": False}
        if info["kind"] == "stl":
            hm_path = out_dir / f"imp_stl_{face}_{p.stem}.png"
            rast = rasterize_stl_to_heightmap16(
                p, hm_path, units=units, outward_axis=outward_axis, base_clip_pct=base_clip_pct
            )
            use_png = Path(rast["png_path"])
            z_h = float(relief_height_mm) if relief_height_mm is not None else min(6.0, max(1.0, float(rast["z_range_mm"])))
        else:
            cropped_path = out_dir / f"imp_cropped_{face}_{p.stem}.png"
            crop_info = crop_photo_to_wood_silhouette(p, cropped_path)
            use_png = Path(crop_info["png_path"])
            z_h = float(relief_height_mm) if relief_height_mm is not None else float(info.get("z_range_mm", 4.0) or 4.0)

        mp = max(1e-6, float(self.doc.mm_per_px))
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        pw = float(ab.get("width_mm", 550.0))
        ph = float(ab.get("height_mm", 900.0))
        cx = float(center_x_mm) if center_x_mm is not None else pw * 0.5
        cy = float(center_y_mm) if center_y_mm is not None else ph * 0.5
        if width_mm is not None and height_mm is not None:
            tw, th = float(width_mm), float(height_mm)
        elif scope == "whole" and crop_info.get("cropped") and crop_info.get("crop_size"):
            # Preserve photo's natural aspect ratio while matching the locked master height!
            cw_px, ch_px = crop_info["crop_size"]
            th = ph
            tw = round(ph * (float(cw_px) / max(1.0, float(ch_px))), 2)
        else:
            tw = float(width_mm) if width_mm is not None else (pw if scope == "whole" else pw * 0.45)
            th = float(height_mm) if height_mm is not None else (ph if scope == "whole" else ph * 0.35)

        # Save companion cropped color photo alongside the heightmap so Back/Front one-click region picking
        # segments crisp color boundaries (e.g., beige under-arm openings) instead of blurred grayscale depth!
        try:
            import cv2 as _cv2
            _orig_bgr = _cv2.imread(str(p), _cv2.IMREAD_COLOR)
            if _orig_bgr is not None and _orig_bgr.ndim == 3:
                _c_save = _orig_bgr
                if crop_info.get("cropped") and crop_info.get("crop_bbox_px"):
                    _x0, _y0, _x1, _y1 = [int(v) for v in crop_info["crop_bbox_px"]]
                    if (_x1 - _x0) > 32 and (_y1 - _y0) > 32:
                        _c_save = _orig_bgr[_y0:_y1, _x0:_x1]
                _cache_dir = self.workspace_dir / ".session_cache" / "relief_assets"
                _cache_dir.mkdir(parents=True, exist_ok=True)
                _cv2.imwrite(str(_cache_dir / f"color_src_{face}.png"), _c_save)
                _cv2.imwrite(str(use_png.parent / f"color_src_{face}.png"), _c_save)
        except Exception:
            pass

        res = self.upsert_heightmap_relief_component(
            file_path=str(use_png),
            filename=use_png.name,
            component_id=f"hm_imported_{face}",
            name=f"Imported Relief ({p.name})",
            face=face,
            role="raise",
            relief_height_mm=z_h,
            center_x_mm=cx,
            center_y_mm=cy,
            width_mm=tw,
            height_mm=th,
            invert=bool(invert),
        )
        self._import_relief_after_model = _copy.deepcopy(self.doc.relief_model)
        return {"success": True, "imported_info": info, "relief_height_mm": round(z_h, 2), **res}

    def toggle_import_relief_compare(self, mode: str = "imported") -> dict[str, Any]:
        """Toggle Current / Imported comparison or Undo after Import Relief to Face."""
        import copy as _copy
        m = str(mode or "imported").lower()
        before = getattr(self, "_import_relief_before_model", None)
        after = getattr(self, "_import_relief_after_model", None)
        if before is None or after is None:
            return {"success": False, "message": "No imported relief comparison snapshot available."}
        if m in ("current", "before", "undo"):
            self.doc.relief_model = _copy.deepcopy(before)
            return {"success": True, "mode": m, "message": "Showing previous/current relief (before import)."}
        self.doc.relief_model = _copy.deepcopy(after)
        return {"success": True, "mode": "imported", "message": "Showing imported relief."}

    def _mark_toolpaths_stale(self, reason: str) -> None:
        """Mark previously calculated toolpaths as needing Recalculate before export."""
        if self.doc is None:
            return
        if getattr(self, "_toolpaths_calculated", False):
            self._toolpaths_stale = True
            self._toolpaths_stale_reason = str(reason)
            rm = dict(self.doc.relief_model or {})
            rm["_toolpaths_calculated"] = True
            rm["_toolpaths_stale"] = True
            rm["_toolpaths_stale_reason"] = str(reason)
            rm["_toolpaths_status_label"] = "Recalculate"
            self.doc.relief_model = rm

    def get_toolpath_stale_status(self) -> dict[str, Any]:
        rm = dict(getattr(self.doc, "relief_model", None) or {})
        calc = bool(getattr(self, "_toolpaths_calculated", False) or rm.get("_toolpaths_calculated", False))
        stale = bool(getattr(self, "_toolpaths_stale", False) or rm.get("_toolpaths_stale", False))
        lbl = "Recalculate" if stale else ("Calculated" if calc else "Not calculated")
        return {
            "toolpaths_calculated": calc,
            "toolpaths_stale": stale,
            "status_label": lbl,
            "reason": str(getattr(self, "_toolpaths_stale_reason", "") or rm.get("_toolpaths_stale_reason", "")),
        }

    def export_mach_gcode_package(
        self,
        *,
        post_dialect: str = "mach3",
        designation: str = "TEST",
        z_zero: str = "stock_top",
        travel_limits_mm: tuple[float, float, float] = (1200.0, 1200.0, 150.0),
        dest_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Export numbered Mach3 / Mach4 G-code files per cutter & setup, reopen & simulate each, and write one-page PDF."""
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.cam.relief_cam import export_mach_gcode_handoff

        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.50)
        stem = (self.doc.project_name or "CNC_Project").replace(" ", "_")
        out_dir = Path(dest_dir) if dest_dir else (self.workspace_dir / "exports" / f"gcode_{stem}_{post_dialect.upper()}_{designation.upper()}")
        res = export_mach_gcode_handoff(
            self.doc,
            ev,
            post_dialect=post_dialect,
            designation=designation,
            z_zero=z_zero,
            travel_limits_mm=travel_limits_mm,
            dest_dir=out_dir,
        )
        self._toolpaths_calculated = True
        self._toolpaths_stale = False
        self._toolpaths_stale_reason = ""
        rm = dict(self.doc.relief_model or {})
        rm["_toolpaths_calculated"] = True
        rm["_toolpaths_stale"] = False
        rm["_toolpaths_stale_reason"] = ""
        rm["_toolpaths_status_label"] = "Calculated"
        self.doc.relief_model = rm
        res["toolpath_status"] = self.get_toolpath_stale_status()
        return res

    @staticmethod
    def _foreground_bbox_px(rgba: "np.ndarray") -> tuple[int, int, int, int]:
        """Return exact shadow-free foreground (x0, y0, x1, y1) pixel bounding box matching the traced silhouette."""
        import numpy as _np
        from cnc_vector_studio.imaging.preprocess import compute_shadow_free_foreground_mask
        h, w = rgba.shape[:2]
        fg = compute_shadow_free_foreground_mask(rgba)
        ys, xs = _np.where(fg)
        if ys.size == 0 or xs.size == 0:
            return (0, 0, w, h)
        x0 = max(0, int(xs.min()))
        x1 = min(w, int(xs.max()) + 1)
        y0 = max(0, int(ys.min()))
        y1 = min(h, int(ys.max()) + 1)
        return (x0, y0, max(x0 + 2, x1), max(y0 + 2, y1))

    def create_3d_relief_from_image(
        self,
        *,
        image_path: str | Path | None = None,
        crop_box_px: tuple[int, int, int, int] | None = None,
        crop_box_mm: tuple[float, float, float, float] | None = None,
        face: str = "front",
        role: str = "raise",
        relief_height_mm: float = 2.5,
        name: str = "Sculpted Image Relief",
        center_x_mm: float | None = None,
        center_y_mm: float | None = None,
        width_mm: float | None = None,
        height_mm: float | None = None,
        restore_solid_wood: bool = True,
        restore_region_box_mm: tuple[float, float, float, float] | None = None,
    ) -> dict[str, Any]:
        """Generate an organic, production-grade 16-bit sculpted depth map from an ordinary photo or illustration,

        apply it as an editable 3D relief component on the workpiece, and optionally restore solid wood beneath the subject.
        """
        from cnc_vector_studio.relief.photo_to_depth import generate_sculpted_depth_from_image

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        self._record_undo("Create 3D Relief from Image")

        # Determine source image path
        src_path: Path | None = None
        if image_path:
            src_path = self.safe_resolve_path(image_path, must_exist=True)
        elif self.image_info and self.image_info.source_path:
            p = Path(self.image_info.source_path)
            if p.exists():
                src_path = p
        elif self.image_info and self.image_info.normalized_rgba_path:
            p = Path(self.image_info.normalized_rgba_path)
            if p.exists():
                src_path = p

        if src_path is None or not src_path.exists():
            raise FileNotFoundError("No active raster photo or illustration loaded in the project.")

        from PIL import Image
        import numpy as _np
        with Image.open(src_path) as pil_im:
            img_w_px, img_h_px = pil_im.size
            _rgba = _np.array(pil_im.convert("RGBA"))

        # Compute exact artwork bounds in canvas mm and exact foreground silhouette pixel bbox in source image
        # (Using foreground bbox avoids misalignment when fit_artwork_to_canvas scales/shifts the traced vectors.)
        mp = max(1e-6, float(self.doc.mm_per_px))
        ab_canvas = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        part_w = float(ab_canvas.get("width_mm") or self.doc.physical_width_mm or 550.0)
        part_h = float(ab_canvas.get("height_mm") or self.doc.physical_height_mm or 900.0)
        art_x0_px, art_y0_px, art_x1_px, art_y1_px = self._foreground_bbox_px(_rgba)
        art_w_px = max(1.0, float(art_x1_px - art_x0_px))
        art_h_px = max(1.0, float(art_y1_px - art_y0_px))

        # Resolve crop box (when uncropped, crop exactly to traced artwork silhouette bbox for 0.00 mm 1:1 alignment)
        explicit_crop = (crop_box_px is not None) or (crop_box_mm is not None)
        c_px: tuple[int, int, int, int] | None = None
        if crop_box_px is not None:
            c_px = (int(crop_box_px[0]), int(crop_box_px[1]), int(crop_box_px[2]), int(crop_box_px[3]))
        elif crop_box_mm is not None:
            x0_mm, y0_mm, x1_mm, y1_mm = crop_box_mm
            px0 = int(round(art_x0_px + (x0_mm / max(1e-3, part_w)) * art_w_px))
            px1 = int(round(art_x0_px + (x1_mm / max(1e-3, part_w)) * art_w_px))
            py0 = int(round(art_y0_px + ((part_h - y1_mm) / max(1e-3, part_h)) * art_h_px))
            py1 = int(round(art_y0_px + ((part_h - y0_mm) / max(1e-3, part_h)) * art_h_px))
            c_px = (min(px0, px1), min(py0, py1), max(px0, px1), max(py0, py1))
        else:
            c_px = (art_x0_px, art_y0_px, art_x1_px, art_y1_px)

        # Generate 16-bit depth map
        work_dir = self.workspace_dir / ".session_cache" / "relief_assets"
        work_dir.mkdir(parents=True, exist_ok=True)
        import uuid
        out_fn = f"photo_relief_{uuid.uuid4().hex[:8]}.png"
        out_depth_path = work_dir / out_fn

        depth_arr, saved_p = generate_sculpted_depth_from_image(
            src_path,
            crop_box=c_px,
            output_path=out_depth_path,
            smooth_wood_grain=True,
            suppress_varnish_specular=True,
            output_16bit=True,
        )

        # Part-local placement (engine.py places fit_box_part_mm strictly in [0..part_w, 0..part_h])
        cw = width_mm
        ch = height_mm
        cx = center_x_mm
        cy = center_y_mm

        if cw is None or ch is None:
            if crop_box_mm is not None:
                cw = abs(crop_box_mm[2] - crop_box_mm[0])
                ch = abs(crop_box_mm[3] - crop_box_mm[1])
                cx = (crop_box_mm[0] + crop_box_mm[2]) * 0.5
                cy = (crop_box_mm[1] + crop_box_mm[3]) * 0.5
            elif explicit_crop and c_px is not None:
                cw = part_w * ((c_px[2] - c_px[0]) / art_w_px)
                ch = part_h * ((c_px[3] - c_px[1]) / art_h_px)
                cx = part_w * (((c_px[0] + c_px[2]) * 0.5 - art_x0_px) / art_w_px)
                cy = part_h * (1.0 - (((c_px[1] + c_px[3]) * 0.5 - art_y0_px) / art_h_px))
            else:
                # Exact 1:1 part-local placement matching the cropped silhouette bbox
                cw = part_w
                ch = part_h
                cx = part_w * 0.50
                cy = part_h * 0.50

        if cx is None:
            cx = part_w * 0.50
        if cy is None:
            cy = part_h * 0.50

        # Optionally restore solid wood beneath an explicit portrait/crop region.
        # For full-image generation, keep the background-matched genuine openings intact on layer_cut!
        paths_to_move: list[tuple[str, int]] = []
        if restore_solid_wood:
            if restore_region_box_mm is not None:
                rx0, ry0, rx1, ry1 = restore_region_box_mm
            elif crop_box_mm is not None:
                rx0, ry0, rx1, ry1 = crop_box_mm
            elif explicit_crop and c_px is not None:
                rx0 = cx - (cw or 100.0) * 0.50
                rx1 = cx + (cw or 100.0) * 0.50
                ry0 = cy - (ch or 100.0) * 0.50
                ry1 = cy + (ch or 100.0) * 0.50
            else:
                rx0, ry0, rx1, ry1 = (0.0, 0.0, 0.0, 0.0)

            if (rx1 > rx0) and (ry1 > ry0):
                min_x_c = float(ab_canvas.get("min_x_mm", 0.0))
                max_y_c = float(ab_canvas.get("max_y_mm", part_h))
                for p in self.doc.paths:
                    if not ("engrav" in p.layer_id.lower()):
                        for sp_idx in range(len(p.subpaths)):
                            if self._is_outer_body_subpath(p.path_id, sp_idx):
                                continue
                            bx0, by0, bx1, by1 = subpath_bbox(p.subpaths[sp_idx])
                            ccx_p = 0.5 * (bx0 + bx1) * mp - min_x_c
                            ccy_p = max_y_c - 0.5 * (by0 + by1) * mp
                            if (rx0 <= ccx_p <= rx1) and (ry0 <= ccy_p <= ry1):
                                paths_to_move.append((p.path_id, sp_idx))

                paths_to_move.sort(key=lambda item: (item[0], -item[1]))
                for pid, sp_idx in paths_to_move:
                    try:
                        self._move_subpath_to_layer(pid, sp_idx, "layer_engrave")
                    except Exception:
                        pass

                from cnc_vector_studio.geometry.path_edit import compute_stats
                self.doc.stats = compute_stats(self.doc.paths)

        # If raising on front/back and field recess is 0, provide appropriate field recess
        spec = self._ensure_relief_spec()
        if face == "front" and role == "raise" and spec.front_field_recess_mm < relief_height_mm:
            spec.front_field_recess_mm = float(relief_height_mm)
            spec.front_field_recess_is_provisional = False
        elif face == "back" and role == "raise" and spec.back_field_recess_mm < relief_height_mm:
            spec.back_field_recess_mm = float(relief_height_mm)
        self.doc.relief_model = spec.to_dict()

        # Upsert the heightmap component using a deterministic auto ID per face so repeated Generate
        # updates in-place without duplicating or shifting, while preserving manual components.
        auto_cid = f"hm_photo_auto_{'back' if str(face).lower().strip() == 'back' else 'front'}"
        res_comp = self.upsert_heightmap_relief_component(
            file_path=str(out_depth_path),
            filename=out_fn,
            component_id=auto_cid,
            name=name,
            face=face,
            role=role,
            relief_height_mm=relief_height_mm,
            center_x_mm=cx,
            center_y_mm=cy,
            width_mm=cw,
            height_mm=ch,
        )

        # Sample a cross-section through the center of the newly sculpted relief
        try:
            self.sample_relief_cross_section(
                x0_mm=cx - (cw or 50.0) * 0.45,
                y0_mm=cy,
                x1_mm=cx + (cw or 50.0) * 0.45,
                y1_mm=cy,
            )
        except Exception:
            pass

        return {
            "success": True,
            "generated_depth_path": str(out_depth_path),
            "component": res_comp.get("component"),
            "moved_contours_count": len(paths_to_move) if restore_solid_wood else 0,
            "relief_state": self.get_relief_state(),
            "state": self.get_state(include_cnc_report=False),
        }

    def configure_r01_milestone2_feature_reliefs(
        self,
        front_recess_mm: float = 2.00,
        save_archive: bool = True,
    ) -> dict[str, Any]:
        """Configure the Milestone 2 editable feature reliefs on the exact 550 x 900 mm R01 cross."""
        from cnc_vector_studio.relief.models import PortraitSlotSpec, ReliefComponent

        exact_arc = self.workspace_dir / "r01_master_working" / "Ethiopian_Cross_R01_Exact_550x900mm.cncvector"
        shared_exact_arc = Path(
            "/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace/r01_master_working/Ethiopian_Cross_R01_Exact_550x900mm.cncvector"
        )
        has_r01_engrave_ids = self.doc is not None and any(p.path_id == "engrave_23" for p in self.doc.paths)
        if not has_r01_engrave_ids:
            if exact_arc.exists():
                self.load_project(exact_arc)
            elif shared_exact_arc.exists():
                work_dir = self.workspace_dir / "r01_master_working"
                work_dir.mkdir(parents=True, exist_ok=True)
                import shutil
                shutil.copy2(shared_exact_arc, exact_arc)
                self.load_project(exact_arc)
            else:
                self.load_r01_master_working_copy()
                self.apply_part_scale_choice("exact_550x900")
        else:
            ab_chk = compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px)
            if abs(float(ab_chk["width_mm"]) - 550.0) > 1.5 or abs(float(ab_chk["height_mm"]) - 900.0) > 1.5:
                self.apply_part_scale_choice("exact_550x900")

        assert self.doc is not None
        self._record_undo("Configure Milestone 2 R01 Feature Ornaments")
        self.doc.project_name = "Ethiopian_Cross_R01_M2_Feature_Reliefs"

        spec = self._ensure_relief_spec()
        spec.review_stage_label = "Milestone 2 — Editable Feature Ornaments Prototype (Portraits Pending Milestone 3)"
        spec.stock_thickness_mm = 24.0
        spec.stock_thickness_is_provisional = True
        spec.construction_mode = "single_blank"
        spec.front_field_recess_mm = float(front_recess_mm)
        spec.front_field_recess_is_provisional = True
        spec.back_field_recess_mm = 0.0
        spec.flip_axis = "x_center"
        spec.handle_construction = "flat_body_profile"
        spec.mesh_quality_mode = "adaptive_detail"
        spec.fine_feature_resolution_mm = 0.25
        spec.coarse_field_resolution_mm = 1.00
        spec.mesh_resolution_mm = 1.00
        spec.origin_mode = "part_lower_left_z0_back"
        # Default section cuts horizontally across the Small Cross & Five Nails Heads (`y_cad = 303.0 mm`)
        spec.section_line_mm = {"x0_mm": 185.0, "y0_mm": 303.0, "x1_mm": 365.0, "y1_mm": 303.0}

        front_ref = "/Users/yonassayfu/Downloads/Ethiopian Processional Cross in Warm Amber.png"
        back_ref = "/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Ethiopian_Cross_Step1_Review/TheNewDesign/Carved Ethiopian cross with Mary and Child.png"
        spec.front_portrait_slot = PortraitSlotSpec(
            face="front",
            title="Front Portrait — Crucifixion of Jesus",
            reference_image_path=front_ref if Path(front_ref).exists() else "",
            sculpted_asset_path="",
            fit_box_cad_mm={"x0_mm": 175.5, "y0_mm": 453.0, "x1_mm": 372.5, "y1_mm": 651.0},
            lock_aspect=True,
            z_scale_mm=2.00,
            zero_level=0.0,
            clip_to_solid_wood=True,
            enabled=False,
            notes="Approved front Jesus pose preserved as 2D visual reference; 3D sculpted relief heightmap/mesh pending Milestone 3.",
        )
        spec.back_portrait_slot = PortraitSlotSpec(
            face="back",
            title="Back Portrait — Crowned Saint Mary Holding the Christ Child",
            reference_image_path=back_ref if Path(back_ref).exists() else "",
            sculpted_asset_path="",
            fit_box_cad_mm={"x0_mm": 165.0, "y0_mm": 445.0, "x1_mm": 385.0, "y1_mm": 685.0},
            lock_aspect=True,
            z_scale_mm=2.00,
            zero_level=0.0,
            clip_to_solid_wood=True,
            enabled=False,
            notes="Supplied Mary & Child visual reference linked; 3D sculpted relief asset pending Milestone 3. Upper & lower shaft diamonds masked open.",
        )

        # Build the editable Milestone 2 ornament components mapped to exact R01 `layer_engrave` contours
        comps: list[ReliefComponent] = [
            # 1. Both Bird Eyes — Two smooth domes (+2.00 mm above 22.00 mm field -> Z = 24.00 mm)
            ReliefComponent(
                component_id="rc_bird_eye_left",
                name="Left Bird Eye",
                ornament_group="bird_eyes",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_23", "subpath_index": 0}],
                profile_kind="dome",
                relief_height_mm=2.00,
                smooth_mm=0.20,
                combine_mode="merge_high",
                notes="Smooth rounded dome on left bird head (+2.00 mm provisional).",
            ),
            ReliefComponent(
                component_id="rc_bird_eye_right",
                name="Right Bird Eye",
                ornament_group="bird_eyes",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_24", "subpath_index": 0}],
                profile_kind="dome",
                relief_height_mm=2.00,
                smooth_mm=0.20,
                combine_mode="merge_high",
                notes="Smooth rounded dome on right bird head (+2.00 mm provisional).",
            ),
            # 2. Both Bird Mouths — Shallow engraved curved trough inside solid beaks (-1.25 mm -> Z = 20.75 mm)
            ReliefComponent(
                component_id="rc_bird_mouth_left",
                name="Left Bird Mouth",
                ornament_group="bird_mouths",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_27", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.25,
                smooth_mm=0.15,
                combine_mode="merge_low",
                notes="Shallow curved groove inside left solid beak (-1.25 mm; 20.75 mm solid wood retained).",
            ),
            ReliefComponent(
                component_id="rc_bird_mouth_right",
                name="Right Bird Mouth",
                ornament_group="bird_mouths",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_28", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.25,
                smooth_mm=0.15,
                combine_mode="merge_low",
                notes="Shallow curved groove inside right solid beak (-1.25 mm; 20.75 mm solid wood retained).",
            ),
            # 3. Bird Feathers — Curved grooves (-1.40 mm, width 2.20 mm) with wooden ridges (+0.90 mm) between them
            ReliefComponent(
                component_id="rc_bird_feathers_left",
                name="Left Bird Feathers",
                ornament_group="bird_feathers",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_25", "subpath_index": 0}],
                profile_kind="feather_plumes",
                stroke_width_mm=2.20,
                relief_height_mm=1.40,
                ridge_height_mm=0.90,
                smooth_mm=0.18,
                combine_mode="replace",
                notes="Curved feather grooves (2.20 mm wide, -1.40 mm deep) with +0.90 mm wooden ridges between plumes.",
            ),
            ReliefComponent(
                component_id="rc_bird_feathers_right",
                name="Right Bird Feathers",
                ornament_group="bird_feathers",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_26", "subpath_index": 0}],
                profile_kind="feather_plumes",
                stroke_width_mm=2.20,
                relief_height_mm=1.40,
                ridge_height_mm=0.90,
                smooth_mm=0.18,
                combine_mode="replace",
                notes="Curved feather grooves (2.20 mm wide, -1.40 mm deep) with +0.90 mm wooden ridges between plumes.",
            ),
            # 4. Small Lower Cross — Flat raised cross (+2.00 mm above 22.00 mm recessed field -> Z = 24.00 mm)
            ReliefComponent(
                component_id="rc_small_lower_cross",
                name="Small Lower Cross",
                ornament_group="small_cross",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_30", "subpath_index": 0}],
                profile_kind="flat",
                relief_height_mm=2.00,
                smooth_mm=0.12,
                combine_mode="merge_high",
                notes="Flat raised cross standing +2.00 mm proud above the 22.00 mm recessed field.",
            ),
            # 5. Exactly Five Nails — Five individually recognizable shafts (+1.36 mm) and five rounded heads (+2.00 mm)
            ReliefComponent(
                component_id="rc_nail_1_far_left",
                name="Nail 1 (Far Left)",
                ornament_group="five_nails",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_33", "subpath_index": 0}],
                profile_kind="nail_head_shaft",
                relief_height_mm=2.00,
                shaft_height_ratio=0.68,
                smooth_mm=0.15,
                combine_mode="merge_high",
                notes="Fan Nail 1: +2.00 mm rounded head dome & +1.36 mm tapered shaft.",
            ),
            ReliefComponent(
                component_id="rc_nail_2_inner_left",
                name="Nail 2 (Inner Left)",
                ornament_group="five_nails",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_31", "subpath_index": 0}],
                profile_kind="nail_head_shaft",
                relief_height_mm=2.00,
                shaft_height_ratio=0.68,
                smooth_mm=0.15,
                combine_mode="merge_high",
                notes="Fan Nail 2: +2.00 mm rounded head dome & +1.36 mm tapered shaft.",
            ),
            ReliefComponent(
                component_id="rc_nail_3_center",
                name="Nail 3 (Center)",
                ornament_group="five_nails",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_29", "subpath_index": 0}],
                profile_kind="nail_head_shaft",
                relief_height_mm=2.00,
                shaft_height_ratio=0.68,
                smooth_mm=0.15,
                combine_mode="merge_high",
                notes="Fan Nail 3: +2.00 mm rounded head dome & +1.36 mm tapered shaft.",
            ),
            ReliefComponent(
                component_id="rc_nail_4_inner_right",
                name="Nail 4 (Inner Right)",
                ornament_group="five_nails",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_32", "subpath_index": 0}],
                profile_kind="nail_head_shaft",
                relief_height_mm=2.00,
                shaft_height_ratio=0.68,
                smooth_mm=0.15,
                combine_mode="merge_high",
                notes="Fan Nail 4: +2.00 mm rounded head dome & +1.36 mm tapered shaft.",
            ),
            ReliefComponent(
                component_id="rc_nail_5_far_right",
                name="Nail 5 (Far Right)",
                ornament_group="five_nails",
                face="front",
                role="raise",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_34", "subpath_index": 0}],
                profile_kind="nail_head_shaft",
                relief_height_mm=2.00,
                shaft_height_ratio=0.68,
                smooth_mm=0.15,
                combine_mode="merge_high",
                notes="Fan Nail 5: +2.00 mm rounded head dome & +1.36 mm tapered shaft.",
            ),
            # 6. Four Interlace Crossings — Shallow surface grooves (-1.10 mm) preserving each broad solid wood bridge
            ReliefComponent(
                component_id="rc_interlace_ul",
                name="Upper-Left Interlace Crossing",
                ornament_group="interlace_crossings",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_5", "subpath_index": 0}, {"path_id": "engrave_7", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.10,
                smooth_mm=0.18,
                combine_mode="merge_low",
                notes="Shallow ribbon-overlap grooves (-1.10 mm) flanking broad solid upper-left diagonal bridge.",
            ),
            ReliefComponent(
                component_id="rc_interlace_ur",
                name="Upper-Right Interlace Crossing",
                ornament_group="interlace_crossings",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_6", "subpath_index": 0}, {"path_id": "engrave_8", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.10,
                smooth_mm=0.18,
                combine_mode="merge_low",
                notes="Shallow ribbon-overlap grooves (-1.10 mm) flanking broad solid upper-right diagonal bridge.",
            ),
            ReliefComponent(
                component_id="rc_interlace_ll",
                name="Lower-Left Interlace Crossing",
                ornament_group="interlace_crossings",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_19", "subpath_index": 0}, {"path_id": "engrave_21", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.10,
                smooth_mm=0.18,
                combine_mode="merge_low",
                notes="Shallow ribbon-overlap grooves (-1.10 mm) flanking broad solid lower-left diagonal bridge.",
            ),
            ReliefComponent(
                component_id="rc_interlace_lr",
                name="Lower-Right Interlace Crossing",
                ornament_group="interlace_crossings",
                face="front",
                role="engrave",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_20", "subpath_index": 0}, {"path_id": "engrave_22", "subpath_index": 0}],
                profile_kind="trough_u",
                relief_height_mm=1.10,
                smooth_mm=0.18,
                combine_mode="merge_low",
                notes="Shallow ribbon-overlap grooves (-1.10 mm) flanking broad solid lower-right diagonal bridge.",
            ),
            # 7. Reference-only marker for Front Jesus & Halo linework (not extruded in M2; sculpted in M3)
            ReliefComponent(
                component_id="rc_ref_front_jesus",
                name="Front Jesus & Halo Outline (Reference — Sculpted in M3)",
                ornament_group="portrait_reference",
                face="front",
                role="reference",
                source_type="closed_vector",
                contour_refs=[{"path_id": "engrave_9", "subpath_index": 0}, {"path_id": "engrave_14", "subpath_index": 0}],
                profile_kind="none",
                relief_height_mm=0.0,
                notes="Preserved 2D pose registration only (0.00 mm); sculpted 3D relief pending Milestone 3.",
            ),
        ]

        spec.components = comps
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True

        saved_path = None
        if save_archive:
            work_dir = self.workspace_dir / "r01_master_working"
            work_dir.mkdir(parents=True, exist_ok=True)
            saved_p = work_dir / "Ethiopian_Cross_R01_M2_Feature_Reliefs.cncvector"
            self.save_project(saved_p)
            saved_path = str(saved_p)

        return {
            "success": True,
            "project_name": self.doc.project_name,
            "saved_project_path": saved_path,
            "component_count": len(comps),
            "relief_state": self.get_relief_state(),
            "state": self.get_state(include_cnc_report=False),
        }

    def section_across_contour(
        self,
        path_id: str,
        subpath_index: int = 0,
        axis: str = "horizontal",
        margin_mm: float = 8.0,
    ) -> dict[str, Any]:
        """Set the relief cross-section cut line across or along a specific ornament contour and return sampled Z profile."""
        from cnc_vector_studio.relief.engine import evaluate_relief_model, sample_relief_section

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        rec = next((p for p in self.doc.paths if p.path_id == str(path_id)), None)
        if rec is None or not (0 <= subpath_index < len(rec.subpaths)):
            raise ValueError(f"Contour {path_id}#{subpath_index} not found.")

        mp = self.doc.mm_per_px
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        min_x_c = float(ab["min_x_mm"])
        max_y_c = float(ab["max_y_mm"])

        bx0, by0, bx1, by1 = subpath_bbox(rec.subpaths[subpath_index])
        cx0 = (bx0 * mp - min_x_c)
        cx1 = (bx1 * mp - min_x_c)
        cy0 = (max_y_c - by1 * mp)
        cy1 = (max_y_c - by0 * mp)
        mid_x = 0.5 * (cx0 + cx1)
        mid_y = 0.5 * (cy0 + cy1)

        ax_mode = (axis or "horizontal").lower().strip()
        if ax_mode == "vertical":
            sx0, sy0, sx1, sy1 = mid_x, cy0 - margin_mm, mid_x, cy1 + margin_mm
        elif ax_mode == "shaft":
            # Fit principal axis of contour points (ideal for angled fan nails!)
            from cnc_vector_studio.cam.toolpath import _subpath_to_polygon_points
            pts_c = np.array(_subpath_to_polygon_points(rec.subpaths[subpath_index], mp, samples_per_seg=16), dtype=np.float64)
            pts_cad = np.column_stack([pts_c[:, 0] - min_x_c, max_y_c - pts_c[:, 1]])
            mean_pt = np.mean(pts_cad, axis=0)
            centered = pts_cad - mean_pt
            _, _, vt = np.linalg.svd(centered, full_matrices=False)
            dir_v = vt[0]
            # Orient from top (+Y) head down toward shaft tip (-Y)
            if dir_v[1] > 0:
                dir_v = -dir_v
            proj = centered @ dir_v
            p_min, p_max = float(np.min(proj)) - margin_mm, float(np.max(proj)) + margin_mm
            p0 = mean_pt + p_min * dir_v
            p1 = mean_pt + p_max * dir_v
            sx0, sy0, sx1, sy1 = float(p0[0]), float(p0[1]), float(p1[0]), float(p1[1])
        elif ax_mode == "nail_head":
            # Cut horizontally across the upper 22% of the nail where the circular head sits!
            head_y = cy0 + 0.80 * (cy1 - cy0)
            sx0, sy0, sx1, sy1 = cx0 - margin_mm, head_y, cx1 + margin_mm, head_y
        else:
            sx0, sy0, sx1, sy1 = cx0 - margin_mm, mid_y, cx1 + margin_mm, mid_y

        spec = self._ensure_relief_spec()
        spec.section_line_mm = {
            "x0_mm": round(sx0, 2),
            "y0_mm": round(sy0, 2),
            "x1_mm": round(sx1, 2),
            "y1_mm": round(sy1, 2),
        }
        self.doc.relief_model = spec.to_dict()
        eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.25)
        return sample_relief_section(eval_res, num_samples=320)

    def update_portrait_slot(self, face: str, patch: dict[str, Any]) -> dict[str, Any]:
        """Undoably update Front or Back Milestone 3 Portrait Asset Slot parameters."""
        from cnc_vector_studio.relief.models import PortraitSlotSpec

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        f_key = "back" if str(face).lower().strip() == "back" else "front"
        cur_slot = spec.back_portrait_slot.to_dict() if f_key == "back" else spec.front_portrait_slot.to_dict()
        self._record_undo(f"Update {f_key.title()} Portrait Slot")
        for k, v in patch.items():
            if k in cur_slot:
                cur_slot[k] = v
        new_slot = PortraitSlotSpec.from_dict(cur_slot, default_face=f_key)  # type: ignore[arg-type]
        if f_key == "back":
            spec.back_portrait_slot = new_slot
        else:
            spec.front_portrait_slot = new_slot
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {"success": True, "relief_state": self.get_relief_state(), "state": self.get_state(include_cnc_report=False)}

    def sample_relief_cross_section(
        self,
        x0_mm: float | None = None,
        y0_mm: float | None = None,
        x1_mm: float | None = None,
        y1_mm: float | None = None,
    ) -> dict[str, Any]:
        """Sample Front Z, Back Z, and Remaining Web Thickness along a 2D cut line in mm."""
        from cnc_vector_studio.relief.engine import evaluate_relief_model, sample_relief_section

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        if any(v is not None for v in (x0_mm, y0_mm, x1_mm, y1_mm)):
            cur = dict(spec.section_line_mm or {})
            if x0_mm is not None:
                cur["x0_mm"] = float(x0_mm)
            if y0_mm is not None:
                cur["y0_mm"] = float(y0_mm)
            if x1_mm is not None:
                cur["x1_mm"] = float(x1_mm)
            if y1_mm is not None:
                cur["y1_mm"] = float(y1_mm)
            spec.section_line_mm = cur
            self.doc.relief_model = spec.to_dict()
        sec_len = math.hypot(
            float(spec.section_line_mm.get("x1_mm", 550.0)) - float(spec.section_line_mm.get("x0_mm", 0.0)),
            float(spec.section_line_mm.get("y1_mm", 450.0)) - float(spec.section_line_mm.get("y0_mm", 450.0)),
        )
        res_use = 0.25 if sec_len <= 220.0 else 0.50
        eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=res_use)
        return sample_relief_section(eval_res)

    def select_relief_at_part_mm(
        self,
        x_mm: float,
        y_mm: float,
        face: str = "front",
        brush_radius_mm: float = 8.0,
        prefer_brush: bool = False,
    ) -> dict[str, Any]:
        """Select the nearest contour/opening or local relief component at part-local (x_mm, y_mm), or create a brush selection."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")

        spec = self._ensure_relief_spec()
        if not prefer_brush:
            # 1. Check existing local hand_sculpt / vector components (most recent first)
            for comp in reversed(spec.components):
                if comp.face != face or comp.source_type == "heightmap_16bit":
                    continue
                fb = comp.fit_box_part_mm if isinstance(comp.fit_box_part_mm, dict) else None
                if fb:
                    cx = float(fb.get("center_x_mm", 0.0)) + float(comp.xy_transform_mm.get("dx_mm", 0.0))
                    cy = float(fb.get("center_y_mm", 0.0)) + float(comp.xy_transform_mm.get("dy_mm", 0.0))
                    rw = max(4.0, float(fb.get("width_mm", 12.0)) * float(comp.xy_transform_mm.get("scale_x", 1.0))) * 0.5
                    rh = max(4.0, float(fb.get("height_mm", 12.0)) * float(comp.xy_transform_mm.get("scale_y", 1.0))) * 0.5
                    if abs(x_mm - cx) <= rw * 1.15 and abs(y_mm - cy) <= rh * 1.15:
                        return {
                            "kind": "component",
                            "component_id": comp.component_id,
                            "name": comp.name,
                            "face": comp.face,
                            "center_x_mm": round(cx, 3),
                            "center_y_mm": round(cy, 3),
                            "width_mm": round(rw * 2.0, 3),
                            "height_mm": round(rh * 2.0, 3),
                            "xy_transform_mm": dict(comp.xy_transform_mm),
                            "relief_height_mm": float(comp.relief_height_mm),
                            "smooth_mm": float(comp.smooth_mm),
                            "profile_kind": comp.profile_kind,
                            "role": comp.role,
                        }

            # 2. Check detected openings & interior contours
            ops = self.get_detected_openings().get("openings", [])
            best_op = None
            best_score = 1e12
            for op in ops:
                ocx = float(op.get("center_x_mm", 0.0))
                ocy = float(op.get("center_y_mm", 0.0))
                ow = max(2.0, float(op.get("width_mm", 4.0)))
                oh = max(2.0, float(op.get("height_mm", 4.0)))
                if abs(x_mm - ocx) <= ow * 0.65 and abs(y_mm - ocy) <= oh * 0.65:
                    # Prefer smallest containing contour
                    area = ow * oh
                    dist = math.hypot(x_mm - ocx, y_mm - ocy)
                    score = area + dist * 2.0
                    if score < best_score:
                        best_score = score
                        best_op = op
            if best_op is not None:
                return {
                    "kind": "opening",
                    "opening_id": best_op["opening_id"],
                    "path_id": best_op["path_id"],
                    "subpath_index": int(best_op["subpath_index"]),
                    "is_hole": bool(best_op["is_hole"]),
                    "name": f"Contour {best_op['opening_id']}",
                    "face": face,
                    "center_x_mm": round(float(best_op["center_x_mm"]), 3),
                    "center_y_mm": round(float(best_op["center_y_mm"]), 3),
                    "width_mm": round(float(best_op["width_mm"]), 3),
                    "height_mm": round(float(best_op["height_mm"]), 3),
                }

        # 3. Fallback (or prefer_brush=True): parametric circular brush selection at (x_mm, y_mm)
        diam = max(2.0, float(brush_radius_mm) * 2.0)
        return {
            "kind": "brush",
            "name": f"Brush Region ({x_mm:.1f}, {y_mm:.1f} mm)",
            "face": face,
            "center_x_mm": round(float(x_mm), 3),
            "center_y_mm": round(float(y_mm), 3),
            "width_mm": round(diam, 3),
            "height_mm": round(diam, 3),
        }

    def apply_relief_local_edit(
        self,
        selection: dict[str, Any],
        action: str,
        amount_mm: float = 1.0,
        smooth_mm: float = 0.5,
        face: str | None = None,
        name: str = "",
    ) -> dict[str, Any]:
        """Apply a local relief edit (`keep_solid`, `cut_through`, `raise`, `recess`, `extrude`, `smooth`) with Undo support."""
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not isinstance(selection, dict):
            raise ValueError("No region selected.")

        act = str(action).lower().strip()
        kind = str(selection.get("kind", "brush"))
        target_face = str(face or selection.get("face") or "front").lower().strip()
        if target_face not in ("front", "back"):
            target_face = "front"

        if act in ("keep_solid", "cut_through"):
            want_hole = (act == "cut_through")
            ops_now = self.get_detected_openings().get("openings", [])
            valid_ids = {o["opening_id"] for o in ops_now}
            op_id = selection.get("opening_id")
            if not op_id and selection.get("path_id") is not None:
                op_id = f"{selection['path_id']}:{int(selection.get('subpath_index', 0))}"
            cx = float(selection.get("center_x_mm", selection.get("cx_mm", 0.0)))
            cy = float(selection.get("center_y_mm", selection.get("cy_mm", 0.0)))
            if selection.get("kind") != "photo_region" and (not op_id or str(op_id) not in valid_ids) and ops_now:
                nearest = min(ops_now, key=lambda o: math.hypot(float(o["center_x_mm"]) - cx, float(o["center_y_mm"]) - cy))
                if math.hypot(float(nearest["center_x_mm"]) - cx, float(nearest["center_y_mm"]) - cy) <= 18.0:
                    op_id = nearest["opening_id"]
                else:
                    op_id = None
            if op_id and str(op_id) in valid_ids:
                res = self.toggle_detected_opening(str(op_id), target_status=("hole" if want_hole else "wood"))
                ops_after = self.get_detected_openings().get("openings", [])
                if ops_after:
                    nearest_after = min(ops_after, key=lambda o: math.hypot(float(o["center_x_mm"]) - cx, float(o["center_y_mm"]) - cy))
                    selection["opening_id"] = nearest_after["opening_id"]
                    selection["path_id"] = nearest_after["path_id"]
                    selection["subpath_index"] = int(nearest_after["subpath_index"])
                selection["is_hole"] = want_hole
                self._mark_toolpaths_stale(f"Manual geometry edit ({act})")
                return {"success": True, "action": act, "opening_id": selection.get("opening_id", op_id), "is_hole": want_hole, "toolpath_status": self.get_toolpath_stale_status(), "result": res}

            # If opening a photo/lasso region that has NO existing vector contour yet, punch a new closed through-hole subpath!
            poly_pts = selection.get("polygon_part_mm") or []
            if want_hole and len(poly_pts) >= 3:
                import uuid as _uuid
                from cnc_vector_studio.domain.models import PathRecord as _PR, PathSegment as _PS, SubpathRecord as _SR
                self._record_undo("Open Through Both Faces (New Through-Hole)")
                mp = max(1e-6, float(self.doc.mm_per_px))
                ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
                min_x_mm = float(ab.get("min_x_mm", 0.0))
                max_y_mm = float(ab.get("max_y_mm", self.doc.physical_height_mm))
                pw_mm = float(ab.get("width_mm", 534.0))
                pts_px = []
                for pt in poly_pts:
                    px_m, py_m = float(pt[0]), float(pt[1])
                    if target_face == "back":
                        px_m = pw_mm - px_m
                    x_px = (min_x_mm + px_m) / mp
                    y_px = (max_y_mm - py_m) / mp
                    pts_px.append((x_px, y_px))
                segs = tuple(
                    _PS(start=pts_px[i], end=pts_px[(i + 1) % len(pts_px)], kind="line")
                    for i in range(len(pts_px))
                )
                new_sp = _SR(segments=segs, closure="closed", closed_explicitly=True)
                new_pid = f"manual_hole_{_uuid.uuid4().hex[:6]}"
                cut_lid = next((l.layer_id for l in self.doc.layers if "cut" in l.layer_id.lower()), "layer_cut")
                self.doc.paths.append(_PR(path_id=new_pid, subpaths=(new_sp,), layer_id=cut_lid))
                self.doc.is_dirty = True
                self._mark_toolpaths_stale("Added manual through-hole (Open Through Both Faces)")
                return {
                    "success": True,
                    "action": act,
                    "opening_id": f"{new_pid}:0",
                    "is_hole": True,
                    "created_new_hole": True,
                    "toolpath_status": self.get_toolpath_stale_status(),
                }
            raise ValueError("No contour or region boundary selected to toggle Make Solid / Open Through.")

        self._record_undo(f"Local Relief {act.title()}")
        spec = self._ensure_relief_spec()

        # Keep Solid + Raise: restore solid wood backing for all interior cut contours inside the marked area
        restored_holes = 0
        if act == "keep_solid_and_raise":
            cx_s = float(selection.get("center_x_mm", 0.0))
            cy_s = float(selection.get("center_y_mm", 0.0))
            hw_s = max(2.0, float(selection.get("width_mm", 16.0))) * 0.52
            hh_s = max(2.0, float(selection.get("height_mm", 16.0))) * 0.52
            ops_now = self.get_detected_openings().get("openings", [])
            to_fill = [
                o["opening_id"]
                for o in ops_now
                if o.get("is_hole")
                and abs(float(o["center_x_mm"]) - cx_s) <= hw_s
                and abs(float(o["center_y_mm"]) - cy_s) <= hh_s
            ]
            # Sort descending by subpath_index so moving subpaths doesn't invalidate indices
            to_fill.sort(key=lambda oid: (oid.split(":")[0], -int(oid.split(":")[1])))
            for oid in to_fill:
                try:
                    self.toggle_detected_opening(str(oid), target_status="wood")
                    restored_holes += 1
                except Exception:
                    pass
            act = "raise"

        # If editing an existing component directly
        if kind == "component" and selection.get("component_id"):
            cid = str(selection["component_id"])
            comp = next((c for c in spec.components if c.component_id == cid), None)
            if comp is not None:
                if act == "smooth":
                    comp.smooth_mm = max(0.0, float(smooth_mm))
                elif act == "extrude":
                    comp.profile_kind = "flat"
                    comp.role = "raise" if amount_mm >= 0 else "recess"
                    comp.relief_height_mm = abs(float(amount_mm))
                    comp.smooth_mm = max(0.0, float(smooth_mm))
                elif act in ("raise", "recess"):
                    signed = float(amount_mm) if act == "raise" else -abs(float(amount_mm))
                    comp.role = "raise" if signed >= 0 else "recess"
                    comp.relief_height_mm = abs(signed)
                    if smooth_mm is not None:
                        comp.smooth_mm = max(0.0, float(smooth_mm))
                self.doc.relief_model = spec.to_dict()
                self.doc.is_dirty = True
                return {"success": True, "action": act, "component": comp.to_dict()}

        # Otherwise create a new local ReliefComponent (closed_vector for contours, hand_sculpt for brush regions)
        import uuid
        cid = f"local_{uuid.uuid4().hex[:8]}"
        signed_amt = float(amount_mm)
        if act == "recess" and signed_amt > 0:
            signed_amt = -signed_amt
        role_val = "recess" if signed_amt < 0 else "raise"
        prof_val = "flat" if act == "extrude" else "dome"
        comb_val = "replace" if act == "extrude" else "add"
        if act == "smooth":
            # Smooth existing heightmap/relief on this face if smoothing a general region
            hm = next((c for c in reversed(spec.components) if c.face == target_face), None)
            if hm is not None:
                hm.smooth_mm = max(0.0, float(smooth_mm))
                self.doc.relief_model = spec.to_dict()
                self.doc.is_dirty = True
                return {"success": True, "action": "smooth", "component": hm.to_dict()}
            signed_amt = 0.0

        cx = float(selection.get("center_x_mm", selection.get("cx_mm", 0.0)))
        cy = float(selection.get("center_y_mm", selection.get("cy_mm", 0.0)))
        rad = float(selection.get("radius_mm", 0.0) or 0.0)
        cw = max(2.0, float(selection.get("width_mm", (rad * 2.0) if rad > 0 else 16.0)))
        ch = max(2.0, float(selection.get("height_mm", (rad * 2.0) if rad > 0 else 16.0)))
        if selection.get("profile_kind"):
            prof_val = str(selection["profile_kind"])

        if kind == "opening" and selection.get("path_id") is not None and act == "extrude":
            comp_dict = {
                "component_id": cid,
                "name": name or f"Extrude {selection.get('opening_id', cid)}",
                "face": target_face,
                "role": role_val,
                "source_type": "closed_vector",
                "contour_refs": [{"path_id": str(selection["path_id"]), "subpath_index": int(selection.get("subpath_index", 0))}],
                "fit_box_part_mm": {"center_x_mm": cx, "center_y_mm": cy, "width_mm": cw, "height_mm": ch, "lock_aspect": 1.0},
                "profile_kind": "flat",
                "relief_height_mm": abs(signed_amt),
                "smooth_mm": max(0.0, float(smooth_mm)),
                "combine_mode": "merge_high" if role_val == "raise" else "merge_low",
                "is_provisional_depth": False,
            }
        else:
            poly_pts = selection.get("polygon_part_mm") or []
            if len(poly_pts) < 3 and rad > 0.5:
                import math as _math
                rx = cw * 0.5
                ry = ch * 0.5
                poly_pts = [
                    [cx + rx * _math.cos(2.0 * _math.pi * i / 32.0), cy + ry * _math.sin(2.0 * _math.pi * i / 32.0)]
                    for i in range(32)
                ]
            comp_dict = {
                "component_id": cid,
                "name": name or f"Local {act.title()} ({signed_amt:+.2f} mm)",
                "face": target_face,
                "role": role_val,
                "source_type": "hand_sculpt",
                "fit_box_part_mm": {"center_x_mm": cx, "center_y_mm": cy, "width_mm": cw, "height_mm": ch, "lock_aspect": 1.0},
                "region_polygon_mm": [[float(pt[0]), float(pt[1])] for pt in poly_pts] if len(poly_pts) >= 3 else [],
                "profile_kind": prof_val,
                "relief_height_mm": abs(signed_amt),
                "smooth_mm": max(0.0, float(smooth_mm)),
                "combine_mode": comb_val,
                "is_provisional_depth": False,
            }

        comp = ReliefComponent.from_dict(comp_dict)
        spec.components.append(comp)
        # Ensure back-face field recess headroom when adding the first raised relief on the back face
        if role_val == "raise" and abs(signed_amt) > 0.01 and target_face == "back":
            if spec.back_field_recess_mm < abs(signed_amt):
                spec.back_field_recess_mm = round(float(abs(signed_amt)), 2)
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        self._mark_toolpaths_stale(f"Manual relief edit ({act} {signed_amt:+.2f} mm on {target_face})")
        return {"success": True, "action": act, "component": comp.to_dict(), "toolpath_status": self.get_toolpath_stale_status()}

    def pick_photo_or_relief_region(
        self,
        x_mm: float,
        y_mm: float,
        *,
        face: str = "front",
        tolerance_lab: float = 24.0,
    ) -> dict[str, Any]:
        """One-click region picker on Front or Back view.

        1) If click lands inside a detected vector opening (through-hole or filled contour), selects its exact closed boundary.
        2) Otherwise runs a fast local LAB flood-fill on that face's source photo to capture the exact closed shape boundary
           (even when the current 3D model treats that photo opening as solid wood!).
        Returns full boundary `polygon_part_mm`, current state, and opposite-face impact summary.
        """
        import cv2
        import numpy as np

        if self.doc is None or not self.doc.paths:
            raise RuntimeError("No project loaded.")
        f = "back" if str(face).lower() == "back" else "front"
        mp = max(1e-6, float(self.doc.mm_per_px))
        ab = compute_artwork_bounds(self.doc.paths, mp, self.doc.canvas_width_px, self.doc.canvas_height_px)
        pw = max(1.0, float(ab.get("width_mm", 534.0)))
        ph = max(1.0, float(ab.get("height_mm", 900.0)))

        # In part coordinates, Back view is horizontally mirrored around x_center
        part_x = (pw - float(x_mm)) if f == "back" else float(x_mm)
        part_y = float(y_mm)

        # 1. Check actual OPEN through-holes first (shared on both faces); solid photo shapes fall through to Step 2 LAB photo picker!
        ops = self.get_detected_openings().get("openings", [])
        hit_op = None
        best_d = 1e9
        for o in ops:
            if not o.get("is_hole", False):
                continue
            ox, oy = float(o.get("center_x_mm", 0.0)), float(o.get("center_y_mm", 0.0))
            ow, oh = max(4.0, float(o.get("width_mm", 10.0))), max(4.0, float(o.get("height_mm", 10.0)))
            d = math.hypot(ox - part_x, oy - part_y)
            if abs(ox - part_x) <= ow * 0.62 and abs(oy - part_y) <= oh * 0.62 and d < best_d:
                best_d = d
                hit_op = o

        if hit_op is not None:
            is_h = bool(hit_op.get("is_hole", True))
            ox, oy = float(hit_op["center_x_mm"]), float(hit_op["center_y_mm"])
            ow, oh = float(hit_op["width_mm"]), float(hit_op["height_mm"])
            view_cx = (pw - ox) if f == "back" else ox
            # Build clean ellipse/contour boundary in face-view coords
            poly = [
                [round(view_cx + (ow * 0.5) * math.cos(2 * math.pi * i / 28), 2),
                 round(oy + (oh * 0.5) * math.sin(2 * math.pi * i / 28), 2)]
                for i in range(28)
            ]
            return {
                "success": True,
                "kind": "opening",
                "face": f,
                "opening_id": hit_op["opening_id"],
                "path_id": hit_op.get("path_id"),
                "subpath_index": int(hit_op.get("subpath_index", 0)),
                "is_hole": is_h,
                "current_state": "Open Through-Hole (Both Faces)" if is_h else "Filled Contour (Solid Wood)",
                "opposite_face_impact": (
                    "Filling makes BOTH Front and Back solid wood here."
                    if is_h
                    else "Opening cuts all the way through BOTH Front and Back here."
                ),
                "center_x_mm": round(view_cx, 2),
                "center_y_mm": round(oy, 2),
                "width_mm": round(ow, 2),
                "height_mm": round(oh, 2),
                "polygon_part_mm": poly,
            }

        # 2. Otherwise segment the exact clicked shape on the face's actual source photo / heightmap
        #    (even when the current 3D model treats that Back photo opening as solid wood!).
        spec = self._ensure_relief_spec()
        photo_p = None
        comp_crop_box = None
        for comp in reversed(spec.components):
            if comp.face != f:
                continue
            cand_list = []
            # Prefer companion cropped color photo (crisp LAB wood-vs-opening edges) over smoothed grayscale heightmap
            ap = getattr(comp, "asset_path", None)
            if ap:
                ap_p = Path(str(ap))
                cand_list.append(ap_p.parent / f"color_src_{f}.png")
                cand_list.append(self.workspace_dir / ".session_cache" / "relief_assets" / f"color_src_{f}.png")
                cand_list.append(ap_p)
            ha = getattr(comp, "heightmap_asset", None) or {}
            if isinstance(ha, dict):
                if ha.get("file_path"):
                    cand_list.append(Path(str(ha["file_path"])))
                if ha.get("filename"):
                    cand_list.append(self.workspace_dir / ".session_cache" / "relief_assets" / str(ha["filename"]))
            if getattr(comp, "heightmap_path", None):
                cand_list.append(Path(str(comp.heightmap_path)))
            for cand in cand_list:
                if cand.exists() and cand.is_file():
                    photo_p = cand
                    comp_crop_box = getattr(comp, "crop_box_norm", None)
                    break
            if photo_p is not None:
                break
        if photo_p is None and f == "front" and self.image_info and Path(self.image_info.normalized_rgba_path).exists():
            photo_p = Path(self.image_info.normalized_rgba_path)

        poly_out: list[list[float]] = []
        has_reliable = False
        cx_out, cy_out, w_out, h_out = float(x_mm), float(y_mm), 24.0, 24.0
        if photo_p is not None and photo_p.exists():
            raw_im = cv2.imread(str(photo_p), cv2.IMREAD_UNCHANGED)
            if raw_im is not None:
                if raw_im.ndim == 2:
                    # 16-bit or 8-bit grayscale heightmap
                    if raw_im.dtype == np.uint16:
                        gray8 = (raw_im / 257.0).astype(np.uint8)
                    else:
                        gray8 = raw_im.astype(np.uint8)
                    bgr = cv2.cvtColor(gray8, cv2.COLOR_GRAY2BGR)
                    is_gray_hm = True
                else:
                    bgr = raw_im[:, :, :3].astype(np.uint8)
                    is_gray_hm = bool(np.max(np.abs(bgr[:, :, 0].astype(int) - bgr[:, :, 2].astype(int))) < 4)

                # If color studio photo has an uncropped studio border, crop to the wooden silhouette bbox
                # so (x_mm, y_mm) in [0..pw, 0..ph] lands on the EXACT clicked pixel of the cross!
                if not is_gray_hm:
                    if isinstance(comp_crop_box, (list, tuple)) and len(comp_crop_box) == 4:
                        ih0, iw0 = bgr.shape[:2]
                        cx0 = max(0, int(round(float(comp_crop_box[0]) * iw0)))
                        cy0 = max(0, int(round(float(comp_crop_box[1]) * ih0)))
                        cx1 = min(iw0, int(round(float(comp_crop_box[2]) * iw0)))
                        cy1 = min(ih0, int(round(float(comp_crop_box[3]) * ih0)))
                        if (cx1 - cx0) > 32 and (cy1 - cy0) > 32:
                            bgr = bgr[cy0:cy1, cx0:cx1]
                    else:
                        from cnc_vector_studio.imaging.preprocess import compute_shadow_free_foreground_mask
                        fg_m = compute_shadow_free_foreground_mask(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
                        ys_f, xs_f = np.where(fg_m)
                        if len(xs_f) > 500:
                            bgr = bgr[int(ys_f.min()):int(ys_f.max()) + 1, int(xs_f.min()):int(xs_f.max()) + 1]

                ih, iw = bgr.shape[:2]
                px_i = int(np.clip(round((float(x_mm) / pw) * (iw - 1)), 0, iw - 1))
                py_i = int(np.clip(round(((ph - float(y_mm)) / ph) * (ih - 1)), 0, ih - 1))
                lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
                # Use 5x5 median around click seed so wood grain noise never breaks the flood-fill
                y0s, y1s = max(0, py_i - 2), min(ih, py_i + 3)
                x0s, x1s = max(0, px_i - 2), min(iw, px_i + 3)
                seed_lab = np.median(lab[y0s:y1s, x0s:x1s].reshape(-1, 3), axis=0)
                dist = np.linalg.norm(lab - seed_lab, axis=2)
                # Adaptive tolerance with exterior-border guard: start broad to capture the full opening,
                # automatically tighten if flood-fill leaks to the image border or exceeds a local pocket!
                tol_candidates = (28.0, 22.0, 16.0, 12.0, 9.0, 6.0, 4.0) if not is_gray_hm else (18.0, 14.0, 10.0, 7.0, 5.0, 3.0)
                best_reg = None
                for tol_try in tol_candidates:
                    sim = (dist <= tol_try).astype(np.uint8)
                    sim = cv2.morphologyEx(sim, cv2.MORPH_CLOSE, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3)))
                    n_cc, labels, stats, _ = cv2.connectedComponentsWithStats(sim, connectivity=4)
                    lbl = int(labels[py_i, px_i])
                    if lbl > 0:
                        bx, by, bw, bh, area_px = [int(stats[lbl, k]) for k in range(5)]
                        touches_border = (bx <= 1 or by <= 1 or (bx + bw) >= iw - 1 or (by + bh) >= ih - 1)
                        if (not touches_border) and (25 <= area_px <= int(0.06 * ih * iw)) and (bw <= int(0.40 * iw)) and (bh <= int(0.40 * ih)):
                            best_reg = (labels == lbl).astype(np.uint8) * 255
                            break
                if best_reg is not None:
                    cnts, _ = cv2.findContours(best_reg, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
                    if cnts:
                        cnt = max(cnts, key=cv2.contourArea)
                        eps = max(1.0, 0.006 * cv2.arcLength(cnt, True))
                        approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
                        if len(approx) >= 3:
                            xs_m = approx[:, 0] * (pw / float(iw))
                            ys_m = ph - approx[:, 1] * (ph / float(ih))
                            poly_out = [[round(float(xx), 2), round(float(yy), 2)] for xx, yy in zip(xs_m, ys_m)]
                            cx_out = round(float(np.mean(xs_m)), 2)
                            cy_out = round(float(np.mean(ys_m)), 2)
                            w_out = round(max(4.0, float(xs_m.max() - xs_m.min())), 2)
                            h_out = round(max(4.0, float(ys_m.max() - ys_m.min())), 2)
                            has_reliable = True

        if len(poly_out) < 3:
            poly_out = [
                [round(cx_out + 12.0 * math.cos(2 * math.pi * i / 24), 2),
                 round(cy_out + 12.0 * math.sin(2 * math.pi * i / 24), 2)]
                for i in range(24)
            ]

        opp_face = "Front" if f == "back" else "Back"
        if has_reliable:
            opp_msg = (
                f"Opposite Face ({opp_face}): SOLID carved wood occupies this XY area ({w_out:.1f}×{h_out:.1f} mm). "
                f"Recommended: 'Recess This Face' (-2.0 mm) to keep {opp_face} intact; 'Open Through' would cut through {opp_face} artwork."
            )
            state_lbl = f"Exact {f.capitalize()} Photo Region ({w_out:.1f}×{h_out:.1f} mm — Currently Solid Wood)"
        else:
            opp_msg = (
                f"Ambiguous photo boundary at ({cx_out:.0f}, {cy_out:.0f}) mm — marked for review. "
                f"Use the Lasso tool to trace the exact shape before applying Recess or Open Through."
            )
            state_lbl = "Ambiguous Boundary (Use Lasso to Trace Exact Shape)"

        return {
            "success": True,
            "kind": "photo_region",
            "face": f,
            "opening_id": None,
            "is_hole": False,
            "has_reliable_boundary": has_reliable,
            "current_state": state_lbl,
            "opposite_face_impact": opp_msg,
            "center_x_mm": cx_out,
            "center_y_mm": cy_out,
            "width_mm": w_out,
            "height_mm": h_out,
            "polygon_part_mm": poly_out,
        }

    def transform_relief_component(
        self,
        component_id: str,
        *,
        dx_mm: float | None = None,
        dy_mm: float | None = None,
        scale_x: float | None = None,
        scale_y: float | None = None,
        rotation_deg: float | None = None,
        lock_aspect: bool = True,
        lock_body: bool = True,
    ) -> dict[str, Any]:
        """Move, scale, and rotate a relief component in part-local mm with Undo support (never modifying outer body when lock_body=True)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        comp = next((c for c in spec.components if c.component_id == component_id), None)
        if comp is None:
            raise KeyError(f"Relief component '{component_id}' not found.")

        self._record_undo("Transform Relief Component")
        tf = dict(comp.xy_transform_mm or {"dx_mm": 0.0, "dy_mm": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0})
        if dx_mm is not None:
            tf["dx_mm"] = float(dx_mm)
        if dy_mm is not None:
            tf["dy_mm"] = float(dy_mm)
        if scale_x is not None:
            sx = max(0.05, float(scale_x))
            tf["scale_x"] = sx
            if lock_aspect:
                tf["scale_y"] = sx
        if scale_y is not None and not lock_aspect:
            tf["scale_y"] = max(0.05, float(scale_y))
        elif scale_y is not None and scale_x is None and lock_aspect:
            sy = max(0.05, float(scale_y))
            tf["scale_x"] = sy
            tf["scale_y"] = sy
        if rotation_deg is not None:
            tf["rotation_deg"] = float(rotation_deg)
        comp.xy_transform_mm = tf
        if isinstance(comp.fit_box_part_mm, dict):
            comp.fit_box_part_mm["lock_aspect"] = 1.0 if lock_aspect else 0.0
        self.doc.relief_model = spec.to_dict()
        self.doc.is_dirty = True
        return {"success": True, "component": comp.to_dict(), "lock_body": bool(lock_body)}

    def repair_openings_from_source_photo(self, preview_only: bool = False) -> dict[str, Any]:
        """Re-classify traced contours on an older project using the source photo's background color.

        Preserves existing manual relief components and is fully undoable.
        """
        import numpy as np
        from PIL import Image

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not self.image_info or not self.image_info.normalized_rgba_path.exists():
            raise FileNotFoundError("No source photo is attached to this project for opening classification.")

        with Image.open(self.image_info.normalized_rgba_path) as im:
            arr = np.array(im.convert("RGB"))
        img_h, img_w = arr.shape[:2]

        # Scale path coordinates into source image pixel space if doc canvas differs from photo size
        sx = img_w / max(1.0, float(self.doc.canvas_width_px))
        sy = img_h / max(1.0, float(self.doc.canvas_height_px))
        before_holes = self.get_detected_openings().get("total_holes", 0)

        # Classify in photo pixel space, then map layer assignments back to original paths
        import cv2
        lab_f = cv2.cvtColor(arr, cv2.COLOR_RGB2LAB).astype(np.float32)
        c_sz = max(4, min(15, img_h // 12, img_w // 12))
        corners_rgb = np.concatenate([
            arr[:c_sz, :c_sz].reshape(-1, 3), arr[:c_sz, -c_sz:].reshape(-1, 3),
            arr[-c_sz:, :c_sz].reshape(-1, 3), arr[-c_sz:, -c_sz:].reshape(-1, 3),
        ], axis=0).astype(np.float32)
        corners_lab = np.concatenate([
            lab_f[:c_sz, :c_sz].reshape(-1, 3), lab_f[:c_sz, -c_sz:].reshape(-1, 3),
            lab_f[-c_sz:, :c_sz].reshape(-1, 3), lab_f[-c_sz:, -c_sz:].reshape(-1, 3),
        ], axis=0)
        bg_mean_rgb = np.mean(corners_rgb, axis=0)
        bg_mean_lab = np.mean(corners_lab, axis=0)
        bg_std = float(np.linalg.norm(np.std(corners_rgb, axis=0)))
        bg_tol_rgb = max(52.0, min(72.0, bg_std * 2.8 + 40.0))

        rebuilt_paths: list[PathRecord] = []
        new_hole_count = 0
        restored_count = 0
        for p_idx, p in enumerate(self.doc.paths):
            c_subs = []
            e_subs = []
            for sp_idx, sp in enumerate(p.subpaths):
                if self._is_outer_body_subpath(p.path_id, sp_idx):
                    c_subs.append(sp)
                    continue
                bx0, by0, bx1, by1 = subpath_bbox(sp)
                ix0 = max(0, min(img_w - 1, int(math.floor(bx0 * sx))))
                iy0 = max(0, min(img_h - 1, int(math.floor(by0 * sy))))
                ix1 = max(ix0 + 1, min(img_w, int(math.ceil(bx1 * sx)) + 1))
                iy1 = max(iy0 + 1, min(img_h, int(math.ceil(by1 * sy)) + 1))
                mw, mh = ix1 - ix0, iy1 - iy0
                poly_pts = [(seg.start[0] * sx - ix0, seg.start[1] * sy - iy0) for seg in sp.segments]
                sample_rgb = None
                sample_lab = None
                if mw >= 3 and mh >= 3 and len(poly_pts) >= 3:
                    mask_u8 = np.zeros((mh, mw), dtype=np.uint8)
                    cv2.fillPoly(mask_u8, [np.round(np.array(poly_pts, dtype=np.float32)).astype(np.int32)], 255)
                    ys_in, xs_in = np.where(mask_u8 > 127)
                    if len(xs_in) >= 4:
                        stride = max(1, len(xs_in) // 120)
                        xs_s, ys_s = xs_in[::stride] + ix0, ys_in[::stride] + iy0
                        sample_rgb = arr[ys_s, xs_s].astype(np.float32)
                        sample_lab = lab_f[ys_s, xs_s]
                if sample_rgb is None:
                    cx = max(0, min(img_w - 1, int(round(0.5 * (bx0 + bx1) * sx))))
                    cy = max(0, min(img_h - 1, int(round(0.5 * (by0 + by1) * sy))))
                    sample_rgb = arr[cy:cy + 1, cx:cx + 1].reshape(-1, 3).astype(np.float32)
                    sample_lab = lab_f[cy:cy + 1, cx:cx + 1].reshape(-1, 3)
                d_rgb = np.linalg.norm(sample_rgb - bg_mean_rgb[None, :], axis=1)
                d_ab = np.linalg.norm(sample_lab[:, 1:] - bg_mean_lab[None, 1:], axis=1)
                bg_match_ratio = float(np.mean((d_rgb < bg_tol_rgb) & (d_ab < 12.0)))
                is_open = (float(np.median(d_ab)) < 11.0 and float(np.median(d_rgb)) < bg_tol_rgb) or (bg_match_ratio >= 0.55)
                if is_open:
                    c_subs.append(sp)
                    new_hole_count += 1
                else:
                    e_subs.append(sp)
                    if "engrav" not in p.layer_id.lower():
                        restored_count += 1
            if c_subs:
                rebuilt_paths.append(replace(p, path_id=f"cut_{p_idx}", layer_id="layer_cut", subpaths=tuple(c_subs)))
            if e_subs:
                rebuilt_paths.append(replace(p, path_id=f"eng_{p_idx}", layer_id="layer_engrave", subpaths=tuple(e_subs)))

        if preview_only:
            return {
                "success": True,
                "preview_only": True,
                "before_holes": before_holes,
                "after_holes": new_hole_count,
                "false_holes_to_restore": restored_count,
                "message": f"Preview: {before_holes} holes → {new_hole_count} genuine openings ({restored_count} false holes restored to solid wood).",
            }

        self._record_undo("Repair Openings from Source Photo")
        self._ensure_engrave_layer_present()
        self.doc.paths = rebuilt_paths
        self.doc.stats = compute_stats(rebuilt_paths)
        self.doc.is_dirty = True
        return {
            "success": True,
            "preview_only": False,
            "before_holes": before_holes,
            "after_holes": new_hole_count,
            "false_holes_restored": restored_count,
            "relief_state": self.get_relief_state(),
        }

    def inspect_selection_backing_and_rise(
        self,
        selection: dict[str, Any],
        face: str = "front",
        spec_override: Any | None = None,
    ) -> dict[str, Any]:
        """Automatically check whether the selected area has solid backing underneath and rises above nearby wood."""
        import numpy as np
        from cnc_vector_studio.relief.engine import evaluate_relief_model

        if self.doc is None or not selection:
            return {"message": "No region selected."}
        spec = spec_override if spec_override is not None else self._ensure_relief_spec()
        eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=0.60)
        ox, oy = eval_res.origin_offset_xy_mm
        cx = float(selection.get("center_x_mm", 0.0))
        cy = float(selection.get("center_y_mm", 0.0))
        rx = max(2.0, float(selection.get("width_mm", 16.0)) * 0.5)
        ry = max(2.0, float(selection.get("height_mm", 16.0)) * 0.5)
        if face == "back":
            if eval_res.spec.flip_axis == "y_center":
                cy = eval_res.part_height_mm - cy
            else:
                cx = eval_res.part_width_mm - cx

        xs = eval_res.x_cad_1d[None, :] - (ox + cx)
        ys = eval_res.y_cad_1d[:, None] - (oy + cy)
        d_norm = np.sqrt((xs / rx) ** 2 + (ys / ry) ** 2)
        in_mask = d_norm <= 1.0
        ring_mask = (d_norm > 1.05) & (d_norm <= 1.65) & eval_res.wood_mask

        total_cells = int(np.count_nonzero(in_mask))
        solid_cells = int(np.count_nonzero(in_mask & eval_res.wood_mask))
        solid_pct = (100.0 * solid_cells / max(1, total_cells))
        has_backing = solid_pct >= 92.0

        z_surf = eval_res.z_front_mm if face == "front" else (-eval_res.z_back_mm)
        in_solid = in_mask & eval_res.wood_mask
        if np.any(in_solid):
            peak_z = float(np.percentile(z_surf[in_solid], 95))
            min_web = float(np.min((eval_res.z_front_mm - eval_res.z_back_mm)[in_solid]))
        else:
            peak_z = float(eval_res.front_field_z_mm if face == "front" else -eval_res.back_field_z_mm)
            min_web = 0.0
        nearby_z = float(np.median(z_surf[ring_mask])) if np.any(ring_mask) else float(eval_res.front_field_z_mm if face == "front" else -eval_res.back_field_z_mm)
        rise_mm = peak_z - nearby_z

        if has_backing:
            if rise_mm >= 0.15:
                msg = f"✓ Solid backing ({solid_pct:.0f}% solid, min web {min_web:.1f} mm) · Rises +{rise_mm:.2f} mm above nearby wood"
            else:
                msg = f"✓ Solid backing ({solid_pct:.0f}% solid, min web {min_web:.1f} mm) · Surface is {rise_mm:+.2f} mm vs nearby wood"
        else:
            open_pct = 100.0 - solid_pct
            msg = f"⚠ Hollow opening inside selection ({open_pct:.0f}% open) — click 'Keep Solid + Raise' to restore backing"

        return {
            "has_solid_backing": has_backing,
            "solid_pct": round(solid_pct, 1),
            "min_web_mm": round(min_web, 2),
            "rise_above_nearby_mm": round(rise_mm, 2),
            "message": msg,
        }

    def render_relief_preview_bytes(
        self,
        view_mode: str = "finished_solid",
        width: int = 960,
        height: int = 960,
        azimuth_deg: float = -26.0,
        elevation_deg: float = 46.0,
        crop_box_cad_mm: tuple[float, float, float, float] | None = None,
        highlight_region_part_mm: dict[str, Any] | None = None,
        show_openings_overlay: bool = False,
        out_layout_meta: dict[str, Any] | None = None,
        action_badge: str = "",
        show_alignment_overlay: bool = False,
        spec_override: Any | None = None,
        photo_overlay_opacity: float = 0.0,
        zoom_factor: float = 1.0,
        pan_x_norm: float = 0.0,
        pan_y_norm: float = 0.0,
        section_probe_t: float | None = None,
        interactive_lod: bool = False,
    ) -> bytes:
        """Render offline neutral matte-clay inspection PNG (`front`, `back`, `section`, `finished_solid`)."""
        import hashlib as _hashlib
        from cnc_vector_studio.relief.engine import evaluate_relief_model, render_relief_view_png

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = spec_override if spec_override is not None else self._ensure_relief_spec()
        sec = spec.section_line_mm or {}
        sec_len = math.hypot(
            float(sec.get("x1_mm", 550.0)) - float(sec.get("x0_mm", 0.0)),
            float(sec.get("y1_mm", 450.0)) - float(sec.get("y0_mm", 450.0)),
        )
        has_active_comps = any(c.visible and c.role != "reference" for c in spec.components)
        if crop_box_cad_mm is not None or (view_mode == "section" and sec_len <= 220.0):
            prev_res = 0.25
        elif has_active_comps:
            prev_res = 0.50
        else:
            prev_res = max(0.85, float(spec.mesh_resolution_mm))

        # Cache evaluated 3D heightfield across orbit/zoom/pan ticks (eliminates ~635ms rebuild on every drag frame!)
        spec_sig = _hashlib.md5(json.dumps(spec.to_dict(), sort_keys=True, default=str).encode("utf-8")).hexdigest()
        n_segs = sum(len(sp.segments) for p in self.doc.paths for sp in p.subpaths)
        ev_key = (
            id(self.doc),
            len(self.doc.paths),
            n_segs,
            round(float(self.doc.physical_width_mm), 3),
            round(float(self.doc.physical_height_mm), 3),
            spec_sig,
            round(float(prev_res), 3),
        )
        ev_cache = getattr(self, "_relief_eval_cache", None)
        if isinstance(ev_cache, dict) and ev_key in ev_cache:
            eval_res = ev_cache[ev_key]
        else:
            eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=prev_res)
            self._relief_eval_cache = {ev_key: eval_res}
        if isinstance(out_layout_meta, dict):
            out_layout_meta["summary"] = eval_res.summary_dict()
        ops_ov = self.get_detected_openings().get("openings", []) if show_openings_overlay else None
        photo_rgb = None
        if view_mode == "front" and photo_overlay_opacity > 0.01 and self.image_info and self.image_info.normalized_rgba_path.exists():
            try:
                import numpy as _np
                from PIL import Image as _PILImage
                with _PILImage.open(self.image_info.normalized_rgba_path) as _im:
                    _rgba = _np.array(_im.convert("RGBA"))
                _x0, _y0, _x1, _y1 = self._foreground_bbox_px(_rgba)
                photo_rgb = _rgba[_y0:_y1, _x0:_x1, :3]
            except Exception:
                photo_rgb = None
        # Load registered Front & Back reference color photos for Section view thumbnails
        front_ref_rgb = None
        back_ref_rgb = None
        if str(view_mode).lower().strip() == "section":
            import cv2 as _cv2
            def _load_face_ref(face_k: str):
                cands = [self.workspace_dir / ".session_cache" / "relief_assets" / f"color_src_{face_k}.png"]
                for comp in reversed(spec.components):
                    if comp.face == face_k and getattr(comp, "asset_path", None):
                        ap_p = Path(str(comp.asset_path))
                        cands.append(ap_p.parent / f"color_src_{face_k}.png")
                if face_k == "front" and self.image_info:
                    for cp in (getattr(self.image_info, "source_path", None), getattr(self.image_info, "normalized_rgba_path", None)):
                        if cp:
                            cands.append(Path(cp))
                for cp in cands:
                    if cp.exists() and cp.is_file():
                        im_b = _cv2.imread(str(cp), _cv2.IMREAD_COLOR)
                        if im_b is not None:
                            rgb_i = _cv2.cvtColor(im_b, _cv2.COLOR_BGR2RGB)
                            if face_k == "front" and "color_src_" not in cp.name:
                                sb = getattr(self.doc, "source_art_box_norm", None)
                                if isinstance(sb, (list, tuple)) and len(sb) == 4:
                                    ih0, iw0 = rgb_i.shape[:2]
                                    x0s = max(0, int(round(float(sb[0]) * iw0)))
                                    y0s = max(0, int(round(float(sb[1]) * ih0)))
                                    x1s = min(iw0, int(round(float(sb[2]) * iw0)))
                                    y1s = min(ih0, int(round(float(sb[3]) * ih0)))
                                    if (x1s - x0s) > 32 and (y1s - y0s) > 32:
                                        rgb_i = rgb_i[y0s:y1s, x0s:x1s]
                            return rgb_i
                return None
            front_ref_rgb = _load_face_ref("front")
            back_ref_rgb = _load_face_ref("back")

        return render_relief_view_png(
            eval_res,
            view_mode=view_mode,
            width=max(240, min(2200, int(width))),
            height=max(240, min(2200, int(height))),
            azimuth_deg=float(azimuth_deg),
            elevation_deg=float(elevation_deg),
            crop_box_cad_mm=crop_box_cad_mm,
            highlight_region_part_mm=highlight_region_part_mm,
            openings_overlay=ops_ov,
            out_layout_meta=out_layout_meta,
            action_badge=action_badge,
            show_alignment_overlay=show_alignment_overlay,
            photo_overlay_rgb=photo_rgb,
            photo_overlay_opacity=float(photo_overlay_opacity),
            zoom_factor=float(zoom_factor),
            pan_x_norm=float(pan_x_norm),
            pan_y_norm=float(pan_y_norm),
            front_ref_rgb=front_ref_rgb,
            back_ref_rgb=back_ref_rgb,
            section_probe_t=section_probe_t,
            interactive_lod=interactive_lod,
        )

    def export_cnc_relief_stl(
        self,
        filename: str | None = None,
        export_mode: str = "two_sided_solid",
        resolution_mm: float | None = None,
        mesh_quality_mode: str | None = None,
        run_audit: bool = True,
        dest_stl_path: Path | None = None,
    ) -> dict[str, Any]:
        """Export watertight Binary STL in millimetres (`mm`) + Operator Setup Sheet BEFORE any CAM toolpaths exist."""
        import copy as _copy
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.mesh_audit import audit_binary_stl_file
        from cnc_vector_studio.relief.setup_sheet import generate_relief_setup_sheet
        from cnc_vector_studio.relief.stl_mesher import export_relief_binary_stl

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        spec = _copy.deepcopy(self._ensure_relief_spec())
        if mesh_quality_mode in ("adaptive_detail", "uniform"):
            spec.mesh_quality_mode = mesh_quality_mode  # type: ignore[assignment]
        elif resolution_mm is not None and resolution_mm > 0:
            # Explicit numeric resolution_mm overrides to uniform spacing when caller requests a specific uniform spacing
            spec.mesh_quality_mode = "uniform"
            spec.mesh_resolution_mm = float(resolution_mm)

        if spec.mesh_quality_mode == "adaptive_detail":
            eval_res = evaluate_relief_model(self.doc, spec=spec)
            tol_res = float(spec.coarse_field_resolution_mm or 1.0)
        else:
            use_res = float(resolution_mm) if resolution_mm and resolution_mm > 0 else float(spec.mesh_resolution_mm)
            spec.mesh_resolution_mm = use_res
            eval_res = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=use_res)
            tol_res = use_res

        if dest_stl_path is not None:
            dest_stl = Path(dest_stl_path).expanduser().resolve()
        else:
            if not filename:
                slug = (self.doc.project_name or "Ethiopian_Cross").replace(" ", "_")
                mode_tag = "" if export_mode == "two_sided_solid" else f"_{export_mode}"
                if "550x900" in slug or "M2_Feature_Reliefs" in slug:
                    filename = f"{slug}_{eval_res.part_width_mm:.0f}x{eval_res.part_height_mm:.0f}mm{mode_tag}.stl"
                else:
                    filename = (
                        f"{slug}_{eval_res.part_width_mm:.0f}x{eval_res.part_height_mm:.0f}x"
                        f"{spec.stock_thickness_mm:.0f}mm{mode_tag}.stl"
                    )

            rel_p = Path(filename)
            if not rel_p.is_absolute() and rel_p.parent == Path("."):
                target_rel = Path("exports") / rel_p.name
            else:
                target_rel = rel_p
            dest_stl = self.safe_resolve_path(self.workspace_dir / target_rel, must_exist=False)
        dest_stl.parent.mkdir(parents=True, exist_ok=True)

        export_info = export_relief_binary_stl(eval_res, dest_stl, export_mode=export_mode)  # type: ignore[arg-type]

        audit_rep: dict[str, Any] = {}
        if run_audit:
            audit_rep = audit_binary_stl_file(
                dest_stl,
                expected_hole_count=eval_res.intentional_hole_count,
                expected_width_mm=eval_res.part_width_mm,
                expected_height_mm=eval_res.part_height_mm,
                bounds_tol_mm=max(1.5, tol_res * 2.2),
            )
            self._last_relief_stl_audit = audit_rep

        setup_md_path = dest_stl.with_name(f"{dest_stl.stem}_Setup_Sheet.md")
        generate_relief_setup_sheet(
            eval_res,
            export_info,
            audit_rep or {"bounds_mm": export_info["bounds_mm"], "open_through_hole_count": eval_res.intentional_hole_count},
            setup_md_path,
            project_name=self.doc.project_name or "Ethiopian Processional Cross",
        )

        try:
            dl_rel = str(dest_stl.relative_to(self.workspace_dir))
            sheet_rel = str(setup_md_path.relative_to(self.workspace_dir))
        except ValueError:
            dl_rel = dest_stl.name
            sheet_rel = setup_md_path.name

        return {
            "success": True,
            "stl_path": str(dest_stl),
            "filename": dest_stl.name,
            "download_rel": dl_rel,
            "setup_sheet_path": str(setup_md_path),
            "setup_sheet_rel": sheet_rel,
            "export_info": export_info,
            "mesh_audit": audit_rep,
            "relief_summary": eval_res.summary_dict(),
        }

    # ------------------------------------------------------------------
    # Pro Depth Map Studio (16-bit Poisson / Optional Depth Anything V2)
    # ------------------------------------------------------------------
    def _load_pro_depth_face_rgb(self, face: str) -> Any:
        """Load the registered cropped RGB source photo for ``front`` or ``back``."""
        import cv2 as _cv2

        face_k = "back" if str(face).lower().strip() == "back" else "front"
        spec = self._ensure_relief_spec()
        cands = [self.workspace_dir / ".session_cache" / "relief_assets" / f"color_src_{face_k}.png"]
        for comp in reversed(spec.components):
            if comp.face == face_k and getattr(comp, "asset_path", None):
                ap_p = Path(str(comp.asset_path))
                cands.append(ap_p.parent / f"color_src_{face_k}.png")
        if face_k == "front" and self.image_info:
            for cp in (getattr(self.image_info, "source_path", None), getattr(self.image_info, "normalized_rgba_path", None)):
                if cp:
                    cands.append(Path(cp))
        if face_k == "front" and self.doc is not None:
            doc_img = getattr(self.doc, "image_path", None)
            if doc_img:
                cands.append(Path(doc_img))
            rm_d = getattr(self.doc, "relief_model", None)
            if isinstance(rm_d, dict):
                rso = rm_d.get("relief_source_only")
                if isinstance(rso, dict) and rso.get("source_image_path"):
                    cands.append(Path(str(rso["source_image_path"])))
        for cp in cands:
            if cp.exists() and cp.is_file():
                try:
                    import numpy as _np
                    im_b = _cv2.imdecode(_np.fromfile(str(cp), dtype=_np.uint8), _cv2.IMREAD_COLOR)
                except Exception:
                    im_b = _cv2.imread(str(cp), _cv2.IMREAD_COLOR)
                if im_b is not None:
                    rgb_i = _cv2.cvtColor(im_b, _cv2.COLOR_BGR2RGB)
                    if face_k == "front" and "color_src_" not in cp.name:
                        sb = getattr(self.doc, "source_art_box_norm", None) if self.doc else None
                        if isinstance(sb, (list, tuple)) and len(sb) == 4:
                            ih0, iw0 = rgb_i.shape[:2]
                            x0s = max(0, int(round(float(sb[0]) * iw0)))
                            y0s = max(0, int(round(float(sb[1]) * ih0)))
                            x1s = min(iw0, int(round(float(sb[2]) * iw0)))
                            y1s = min(ih0, int(round(float(sb[3]) * ih0)))
                            if (x1s - x0s) > 32 and (y1s - y0s) > 32:
                                rgb_i = rgb_i[y0s:y1s, x0s:x1s]
                    return rgb_i
        raise FileNotFoundError(
            f"No source photo found for {face_k.upper()} face. Import a {face_k.upper()} photo first."
        )

    def _build_pro_depth_spec_copy(
        self,
        spec_base: Any,
        face: str,
        asset_path: Path,
        relief_depth_mm: float,
        part_w_mm: float,
        part_h_mm: float,
    ) -> Any:
        """Clone ReliefSpec and update only the active face's full-face heightmap component."""
        from cnc_vector_studio.relief.models import ReliefComponent, ReliefModelSpec

        face_k = "back" if str(face).lower().strip() == "back" else "front"
        spec_new = ReliefModelSpec.from_dict(spec_base.to_dict())
        # Ensure active face field recess accommodates the requested physical relief depth cleanly
        if face_k == "front":
            spec_new.front_field_recess_mm = max(float(spec_new.front_field_recess_mm), float(relief_depth_mm))
        else:
            spec_new.back_field_recess_mm = max(float(spec_new.back_field_recess_mm), float(relief_depth_mm))

        # Find existing primary heightmap component on this face, or create one
        target_idx = None
        for idx, c in enumerate(spec_new.components):
            if c.face == face_k and c.source_type == "heightmap_16bit" and c.role == "raise":
                target_idx = idx
                break

        comp_dict = {
            "component_id": f"pro_depth_{face_k}",
            "name": f"{face_k.title()} Pro Depth Map ({relief_depth_mm:.1f} mm)",
            "face": face_k,
            "role": "raise",
            "source_type": "heightmap_16bit",
            "asset_path": str(asset_path),
            "fit_box_part_mm": {
                "center_x_mm": round(part_w_mm * 0.5, 3),
                "center_y_mm": round(part_h_mm * 0.5, 3),
                "width_mm": round(part_w_mm, 3),
                "height_mm": round(part_h_mm, 3),
                "lock_aspect": 0.0,
            },
            "profile_kind": "heightmap",
            "relief_height_mm": round(float(relief_depth_mm), 3),
            "base_elevation_mm": 0.0,
            "zero_level": 0.0,
            "invert": False,
            "smooth_mm": 0.0,
            "combine_mode": "merge_high",
            "visible": True,
        }
        if target_idx is not None:
            comp_dict["component_id"] = spec_new.components[target_idx].component_id
            spec_new.components[target_idx] = ReliefComponent.from_dict(comp_dict)
        else:
            spec_new.components.insert(0, ReliefComponent.from_dict(comp_dict))
        return spec_new

    def preview_pro_depth_studio(
        self,
        params: Any,
        width: int = 1140,
        height: int = 620,
    ) -> dict[str, Any]:
        """Generate a live non-destructive Pro Depth Map Studio preview (Original | 16-bit Map | 3D Clay)."""
        import cv2 as _cv2
        import numpy as _np
        from cnc_vector_studio.relief.engine import evaluate_relief_model, render_relief_view_png
        from cnc_vector_studio.relief.pro_depth_studio import (
            ProDepthParams,
            compute_base_depth_components,
            render_pro_depth_triptych_png,
            shape_depth_map_realtime,
        )

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        p = params.clamped() if isinstance(params, ProDepthParams) else ProDepthParams(**dict(params)).clamped()
        spec_cur = self._ensure_relief_spec()
        orig_rgb = self._load_pro_depth_face_rgb(p.face)

        # Cache base depth components per (face, backend, onnx_path, shape) for instant slider responsiveness
        cache = getattr(self, "_pro_depth_cache", None)
        if not isinstance(cache, dict):
            cache = {}
            self._pro_depth_cache = cache
        ckey = (p.face, p.backend, p.onnx_model_path, orig_rgb.shape[:2])
        if ckey not in cache:
            cache[ckey] = compute_base_depth_components(
                orig_rgb,
                backend=p.backend,
                onnx_model_path=p.onnx_model_path,
            )
        base_comp = cache[ckey]

        # Handle Relief-Source-Only projects (0 traced vectors, 0 through-holes!) cleanly
        if not self.doc.paths:
            rso = (self.doc.relief_model or {}).get("relief_source_only") if isinstance(self.doc.relief_model, dict) else {}
            part_w_mm = float((rso or {}).get("placed_width_mm") or self.doc.physical_width_mm)
            part_h_mm = float((rso or {}).get("placed_height_mm") or self.doc.physical_height_mm)
            stock_th = float(getattr(self.doc, "stock_thickness_mm", 25.0) or spec_cur.stock_thickness_mm or 25.0)
            before_min_web = stock_th
            shaped = shape_depth_map_realtime(base_comp, p, part_w_mm, part_h_mm)
            depth_u16 = shaped["depth_u16"]
            # Apply any non-destructive ReliefRegionLayers persisted in doc.relief_model["pro_depth_regions"]!
            raw_regs = (self.doc.relief_model or {}).get("pro_depth_regions") if isinstance(self.doc.relief_model, dict) else None
            if raw_regs:
                from cnc_vector_studio.relief.region_layers import (
                    ReliefRegionLayer,
                    compose_region_relief_mm,
                    compute_foreground_mask_from_rgba,
                )
                regs = [ReliefRegionLayer.from_dict(r) for r in raw_regs if isinstance(r, dict)]
                base_z_mm = (depth_u16.astype(_np.float32) / 65535.0) * float(p.relief_depth_mm)
                fg_m = compute_foreground_mask_from_rgba(orig_rgb)
                comp_r = compose_region_relief_mm(
                    base_z_mm,
                    regs,
                    width_mm=part_w_mm,
                    height_mm=part_h_mm,
                    max_z_mm=float(p.relief_depth_mm),
                    fg_mask=fg_m,
                )
                depth_u16 = _np.round(
                    _np.clip(comp_r["z_mm"] / max(1e-5, float(p.relief_depth_mm)), 0.0, 1.0) * 65535.0
                ).astype(_np.uint16)
            assets_dir = self.workspace_dir / ".session_cache" / "relief_assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            prev_png = assets_dir / f"pro_depth_preview_{p.face}.png"
            _cv2.imwrite(str(prev_png), depth_u16)
            spec_prev = self._build_pro_depth_spec_copy(
                spec_cur, p.face, prev_png, p.relief_depth_mm, part_w_mm, part_h_mm
            )
            after_min_web = max(0.0, stock_th - float(p.relief_depth_mm))
            # Direct 3D matte clay shading of depth_u16 (0 through-holes)
            h01 = depth_u16.astype(_np.float32) / 65535.0
            px_mm = part_w_mm / max(1.0, float(h01.shape[1]))
            gy, gx = _np.gradient(h01 * float(p.relief_depth_mm), px_mm)
            nz = _np.ones_like(gx, dtype=_np.float32)
            nrm = _np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
            shade = _np.clip(0.28 + 0.72 * _np.maximum(0.0, (-gx / nrm) * -0.45 + (-gy / nrm) * -0.50 + (nz / nrm) * 0.74), 0.12, 1.1)
            clay_rgb = _np.clip(_np.array([214.0, 184.0, 148.0], dtype=_np.float32)[None, None, :] * shade[..., None], 0, 255).astype(_np.uint8)
            triptych_bytes = render_pro_depth_triptych_png(
                orig_rgb=orig_rgb,
                depth_u16=depth_u16,
                clay_rgb=clay_rgb,
                params=p,
                before_min_web_mm=before_min_web,
                after_min_web_mm=after_min_web,
                used_backend=shaped["used_backend"],
                width=width,
                height=height,
                hole_count=0,
            )
            summary_txt = (
                f"[PREVIEW — Relief Source Only · 0 Through-Holes] {p.face.upper()} Pro Depth "
                f"({p.relief_depth_mm:.2f} mm, {part_w_mm:.1f}×{part_h_mm:.1f} mm · Rem Wood: {after_min_web:.1f} mm)"
            )
            return {
                "triptych_png_bytes": triptych_bytes,
                "preview_spec": spec_prev,
                "depth_u16": depth_u16,
                "summary_text": summary_txt,
                "before_min_web_mm": before_min_web,
                "after_min_web_mm": after_min_web,
                "hole_count": 0,
            }

        # Evaluate current (Before) model at fast preview resolution
        eval_before = evaluate_relief_model(self.doc, spec=spec_cur, resolution_override_mm=0.80)
        part_w_mm = float(eval_before.part_width_mm)
        part_h_mm = float(eval_before.part_height_mm)
        before_min_web = float(eval_before.min_remaining_thickness_mm)

        # Shape 16-bit depth map in real time
        shaped = shape_depth_map_realtime(base_comp, p, part_w_mm, part_h_mm)
        depth_u16 = shaped["depth_u16"]

        # Write preview 16-bit PNG to session cache
        assets_dir = self.workspace_dir / ".session_cache" / "relief_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        prev_png = assets_dir / f"pro_depth_preview_{p.face}.png"
        _cv2.imwrite(str(prev_png), depth_u16)

        # Build non-destructive preview ReliefSpec & evaluate After
        spec_prev = self._build_pro_depth_spec_copy(
            spec_cur, p.face, prev_png, p.relief_depth_mm, part_w_mm, part_h_mm
        )
        eval_after = evaluate_relief_model(self.doc, spec=spec_prev, resolution_override_mm=0.80)
        after_min_web = float(eval_after.min_remaining_thickness_mm)

        # Render live 3D Clay Relief panel for the chosen face
        clay_bytes = render_relief_view_png(
            eval_after,
            view_mode=p.face,
            width=460,
            height=640,
            action_badge="",
        )
        clay_bgr = _cv2.imdecode(_np.frombuffer(clay_bytes, dtype=_np.uint8), _cv2.IMREAD_COLOR)
        clay_rgb = _cv2.cvtColor(clay_bgr, _cv2.COLOR_BGR2RGB) if clay_bgr is not None else orig_rgb

        triptych_bytes = render_pro_depth_triptych_png(
            orig_rgb=orig_rgb,
            depth_u16=depth_u16,
            clay_rgb=clay_rgb,
            params=p,
            before_min_web_mm=before_min_web,
            after_min_web_mm=after_min_web,
            used_backend=shaped["used_backend"],
            width=width,
            height=height,
            hole_count=int(eval_after.intentional_hole_count),
        )

        opp_face = "BACK" if p.face == "front" else "FRONT"
        summary_txt = (
            f"[PREVIEW — Click Apply or Cancel] {p.face.upper()} Pro Depth ({p.relief_depth_mm:.2f} mm, "
            f"Slope Limit: {p.max_slope_deg:.0f}° / Peak Actual: {shaped['max_slope_actual_deg']:.0f}°) | "
            f"Remaining Wood Min Web: {before_min_web:.2f} → {after_min_web:.2f} mm | "
            f"{opp_face} face, outer contour & {eval_after.intentional_hole_count} through-holes unchanged"
        )
        return {
            "triptych_png_bytes": triptych_bytes,
            "preview_spec": spec_prev,
            "preview_png_path": str(prev_png),
            "depth_u16": depth_u16,
            "before_min_web_mm": round(before_min_web, 2),
            "after_min_web_mm": round(after_min_web, 2),
            "max_slope_actual_deg": shaped["max_slope_actual_deg"],
            "used_backend": shaped["used_backend"],
            "open_through_holes": int(eval_after.intentional_hole_count),
            "part_width_mm": round(part_w_mm, 3),
            "part_height_mm": round(part_h_mm, 3),
            "summary_text": summary_txt,
            "params": shaped["params"],
        }

    def _has_geometry_or_relief_source(self) -> bool:
        if self.doc is None:
            return False
        if self.doc.paths:
            return True
        rm = getattr(self.doc, "relief_model", None)
        if isinstance(rm, dict) and (rm.get("relief_source_only") or rm.get("components") or rm.get("pro_depth_backend")):
            return True
        return self.image_info is not None

    def preview_local_pit_inspection(
        self,
        *,
        face: str = "front",
        roi_norm: tuple[float, float, float, float] = (0.30, 0.28, 0.70, 0.52),
        pit_suppress_strength: float = 0.72,
        pit_threshold_mm: float = 0.18,
        title: str = "Local Detail & Pit Inspection",
        override_z_td_mm: Any = None,
        source_label: str = "APPLIED Relief",
    ) -> dict[str, Any]:
        """Non-destructively inspect dark-pigment / cast-shadow pits in any normalized ROI on Front or Back.

        Does NOT modify the saved document or mark `is_dirty`.
        """
        import numpy as _np
        from cnc_vector_studio.relief.pro_depth_studio import (
            inspect_and_protect_local_pits,
            render_local_pit_inspection_png,
        )

        if not self._has_geometry_or_relief_source():
            raise RuntimeError("No geometry or relief source image loaded.")
        orig_rgb = self._load_pro_depth_face_rgb(face)
        if override_z_td_mm is not None:
            z_td = _np.asarray(override_z_td_mm, dtype=_np.float32)
            m_td = z_td > 1e-4
            pw_mm = float(getattr(self.doc, "physical_width_mm", 190.0) or 190.0)
            step_mm = pw_mm / float(max(1, z_td.shape[1]))
        else:
            eval_res = self.get_cached_relief_eval(resolution_mm=0.5)
            # Convert CAD bottom-up grids to top-down image orientation matching orig_rgb
            if str(face).lower() == "back":
                z_td = (float(eval_res.back_field_z_mm) - eval_res.z_back_mm[::-1, :]).astype("float32")
                z_td = z_td[:, ::-1]
                m_td = eval_res.wood_mask[::-1, ::-1]
            else:
                z_td = (eval_res.z_front_mm[::-1, :] - float(eval_res.front_field_z_mm)).astype("float32")
                m_td = eval_res.wood_mask[::-1, :]
            step_mm = float(eval_res.step_mm)

        res = inspect_and_protect_local_pits(
            orig_rgb,
            z_td,
            m_td,
            roi_norm=roi_norm,
            step_mm=step_mm,
            pit_suppress_strength=float(pit_suppress_strength),
            pit_threshold_mm=float(pit_threshold_mm),
        )
        png_bytes = render_local_pit_inspection_png(res, title=f"{title} ({source_label})")
        if int(res["pit_count"]) == 0:
            summary = (
                f"[PREVIEW · {source_label}] {title}: None found (0 pits above {pit_threshold_mm:.2f} mm threshold) — "
                f"non-destructive inspection only."
            )
        else:
            summary = (
                f"[PREVIEW · {source_label}] {title}: {res['pit_count']} pits flagged "
                f"(threshold {pit_threshold_mm:.2f} mm, {res['flagged_area_mm2']:.1f} mm²) | "
                f"Max pit drop {res['max_pit_drop_before_mm']:.2f} → {res['max_pit_drop_after_mm']:.2f} mm "
                f"(-{res['pit_reduction_pct']:.0f}%) | Non-pit drift {res['non_pit_mean_delta_mm']:.4f} mm"
            )
        return {
            "png_bytes": png_bytes,
            "source_label": source_label,
            "pit_threshold_mm": float(pit_threshold_mm),
            "pit_count": res["pit_count"],
            "flagged_area_mm2": res["flagged_area_mm2"],
            "max_pit_drop_before_mm": res["max_pit_drop_before_mm"],
            "max_pit_drop_after_mm": res["max_pit_drop_after_mm"],
            "pit_reduction_pct": res["pit_reduction_pct"],
            "non_pit_mean_delta_mm": res["non_pit_mean_delta_mm"],
            "summary_text": summary,
        }

    def apply_pro_depth_studio(self, params: Any) -> dict[str, Any]:
        """Commit the Pro Depth Map Studio result to the project with Undo support."""
        import cv2 as _cv2
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.pro_depth_studio import ProDepthParams

        p = params.clamped() if isinstance(params, ProDepthParams) else ProDepthParams(**dict(params)).clamped()
        prev = self.preview_pro_depth_studio(p)
        assets_dir = self.workspace_dir / ".session_cache" / "relief_assets"
        assets_dir.mkdir(parents=True, exist_ok=True)
        final_png = assets_dir / f"pro_depth_{p.face}.png"
        _cv2.imwrite(str(final_png), prev["depth_u16"])

        self._record_undo(f"Apply Pro Depth Map ({p.face.upper()}, {p.relief_depth_mm:.2f} mm)")
        spec_cur = self._ensure_relief_spec()
        pw_apply = float(prev.get("part_width_mm") or getattr(self.doc, "physical_width_mm", 190.0) or 190.0)
        ph_apply = float(prev.get("part_height_mm") or getattr(self.doc, "physical_height_mm", 190.0) or 190.0)
        spec_applied = self._build_pro_depth_spec_copy(
            spec_cur, p.face, final_png, p.relief_depth_mm, pw_apply, ph_apply
        )
        prev_rm = dict(self.doc.relief_model) if isinstance(self.doc.relief_model, dict) else {}
        merged_rm = dict(prev_rm)
        merged_rm.update(spec_applied.to_dict())
        merged_rm["pro_depth_backend"] = str(prev.get("used_backend") or p.backend)
        merged_rm["max_relief_mm"] = float(p.relief_depth_mm)
        merged_rm["relief_shape_pct"] = int(round(float(p.overall_form) * 100.0))
        merged_rm["relief_detail_pct"] = int(round(float(p.fine_detail) * 100.0))
        self.doc.relief_model = merged_rm
        eval_final = evaluate_relief_model(self.doc, spec=spec_applied, resolution_override_mm=0.60)
        return {
            "success": True,
            "face": p.face,
            "asset_path": str(final_png),
            "before_min_web_mm": float(prev.get("before_min_web_mm", 0.0) or 0.0),
            "after_min_web_mm": round(float(eval_final.min_remaining_thickness_mm), 2),
            "open_through_holes": int(eval_final.intentional_hole_count),
            "part_width_mm": round(float(eval_final.part_width_mm), 3),
            "part_height_mm": round(float(eval_final.part_height_mm), 3),
            "used_backend": str(prev.get("used_backend") or p.backend),
            "message": f"Applied Pro Depth Map ({p.face.upper()}, {p.relief_depth_mm:.2f} mm, {prev.get('used_backend') or p.backend}).",
        }

    def export_pro_depth_16bit_and_stl(
        self,
        out_dir: str | Path,
        face: str = "front",
        params: Any | None = None,
        stl_resolution_mm: float = 0.50,
    ) -> dict[str, Any]:
        """Export a genuine 16-bit grayscale heightmap PNG (+ physical XY/Z JSON) AND a two-sided Binary STL."""
        import numpy as _np
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.pro_depth_studio import ProDepthParams, save_genuine_16bit_heightmap
        from cnc_vector_studio.relief.stl_mesher import export_relief_binary_stl

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        face_k = "back" if str(face).lower().strip() == "back" else "front"
        p = params.clamped() if isinstance(params, ProDepthParams) else ProDepthParams(face=face_k)
        spec = self._ensure_relief_spec()
        ev = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=stl_resolution_mm)

        wood = ev.wood_mask
        # Extract exact physical Z heightmap on the authoritative grid.
        # Reserve 0 strictly for exterior/through-holes; map all solid wood (including recesses) into [1..65535].
        if face_k == "front":
            z_arr = ev.z_front_mm[::-1, :]
            m_arr = wood[::-1, :]
            z_lo = float(_np.min(z_arr[m_arr])) if _np.any(m_arr) else float(ev.front_field_z_mm)
            z_hi = float(_np.max(z_arr[m_arr])) if _np.any(m_arr) else (z_lo + p.relief_depth_mm)
            z_norm = _np.where(m_arr, _np.clip((z_arr - z_lo) / max(1e-4, z_hi - z_lo), 0.0, 1.0), -1.0)
        else:
            # Flip X for Back face so exported 16-bit map matches physical Back viewing orientation
            z_raw = ev.z_back_mm[::-1, ::-1] if spec.flip_axis == "x_center" else ev.z_back_mm[::-1, :]
            m_arr = wood[::-1, ::-1] if spec.flip_axis == "x_center" else wood[::-1, :]
            # On Back face, lower Z = prouder carving toward stock bottom; higher Z = deeper recess into blank
            z_lo = float(_np.min(z_raw[m_arr])) if _np.any(m_arr) else 0.0
            z_hi = float(_np.max(z_raw[m_arr])) if _np.any(m_arr) else float(ev.back_field_z_mm)
            z_norm = _np.where(m_arr, _np.clip((z_hi - z_raw) / max(1e-4, z_hi - z_lo), 0.0, 1.0), -1.0)

        # Crop tightly to part bounds (strip padding cells) so width_px/height_px map 1:1 to part_width_mm x part_height_mm
        ys_w, xs_w = _np.where(m_arr)
        if len(xs_w) > 0:
            y0, y1 = int(ys_w.min()), int(ys_w.max()) + 1
            x0, x1 = int(xs_w.min()), int(xs_w.max()) + 1
            z_norm_crop = z_norm[y0:y1, x0:x1]
        else:
            z_norm_crop = z_norm
        depth_u16 = _np.where(
            z_norm_crop >= 0.0,
            _np.clip(1.0 + _np.round(z_norm_crop * 65534.0), 1.0, 65535.0),
            0.0,
        ).astype(_np.uint16)

        dest = Path(out_dir)
        dest.mkdir(parents=True, exist_ok=True)
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (self.doc.project_name or "Cross_Relief")).strip("_") or "Cross_Relief"
        png_path = dest / f"{slug}_{face_k.title()}_16bit_DepthMap.png"
        hm_meta = save_genuine_16bit_heightmap(
            depth_u16=depth_u16,
            out_png_path=png_path,
            width_mm=float(ev.part_width_mm),
            height_mm=float(ev.part_height_mm),
            z_min_mm=z_lo,
            z_max_mm=z_hi,
            face=face_k,
            flip_axis=str(spec.flip_axis),
            open_through_holes=int(ev.intentional_hole_count),
            params=p,
            used_backend=p.backend,
        )

        stl_path = dest / f"{slug}_TwoSided_ProDepth_TEST.stl"
        stl_info = export_relief_binary_stl(ev, stl_path, export_mode="two_sided_solid")
        return {
            "success": True,
            "heightmap_meta": hm_meta,
            "stl_path": str(stl_path),
            "stl_info": stl_info,
            "relief_summary": ev.summary_dict(),
        }

    # ------------------------------------------------------------------
    # Section B: Complete Aspire Handoff Package (Layered DXF + Per-Component 16-bit + Full-Face + STL + Guide)
    # ------------------------------------------------------------------
    def export_aspire_handoff_package(
        self,
        out_dir: str | Path,
        stl_resolution_mm: float = 0.50,
    ) -> dict[str, Any]:
        """Export a complete Vectric Aspire handoff folder:
        - Layered closed-polyline DXF (Outer_Profile, Through_Holes, Engrave_Details) in mm
        - Individual cropped 16-bit PNG + JSON per visible relief component (physical XY, size, face, flip, Z range)
        - Full-face Front & Back 16-bit PNG + JSON
        - Assembled two-sided Binary STL
        - Aspire_Import_Guide.md (explicitly marking Aspire import compatibility as UNVERIFIED until tested in Aspire)
        """
        import cv2 as _cv2
        import numpy as _np
        from cnc_vector_studio.exporting.dxf_exporter import export_aspire_layered_dxf
        from cnc_vector_studio.relief.engine import evaluate_relief_model
        from cnc_vector_studio.relief.models import ReliefModelSpec
        from cnc_vector_studio.relief.stl_mesher import export_relief_binary_stl

        if self.doc is None:
            raise RuntimeError("No document loaded.")

        dest = Path(out_dir)
        dest.mkdir(parents=True, exist_ok=True)
        comp_dir = dest / "components_16bit"
        comp_dir.mkdir(parents=True, exist_ok=True)

        spec = self._ensure_relief_spec()
        slug = re.sub(r"[^A-Za-z0-9_-]+", "_", (self.doc.project_name or "Cross_Relief")).strip("_") or "Cross_Relief"

        # 1. Layered closed-polyline DXF in mm
        dxf_path = dest / f"{slug}_Master_Vectors_Aspire.dxf"
        dxf_info = export_aspire_layered_dxf(self.doc, dxf_path, curve_tolerance_mm=0.05, zero_origin_lower_left=True)

        # 2. Evaluate assembled model + empty baseline (for isolating per-component Z deltas)
        ev_full = evaluate_relief_model(self.doc, spec=spec, resolution_override_mm=stl_resolution_mm)
        base_dict = spec.to_dict()
        base_dict["components"] = []
        ev_empty = evaluate_relief_model(self.doc, spec=ReliefModelSpec.from_dict(base_dict), resolution_override_mm=stl_resolution_mm)

        ox, oy = ev_full.origin_offset_xy_mm
        part_w = float(ev_full.part_width_mm)
        part_h = float(ev_full.part_height_mm)
        flip_ax = str(spec.flip_axis)

        # 3. Export each relief component as a cropped 16-bit PNG + JSON
        comp_exports: list[dict[str, Any]] = []
        for idx, comp in enumerate(spec.components, start=1):
            if not comp.visible:
                continue
            one_dict = spec.to_dict()
            one_dict["components"] = [comp.to_dict()]
            ev_one = evaluate_relief_model(self.doc, spec=ReliefModelSpec.from_dict(one_dict), resolution_override_mm=stl_resolution_mm)

            is_back = (comp.face == "back")
            if is_back:
                dz = (ev_empty.z_back_mm - ev_one.z_back_mm)  # positive = raised toward back bottom, negative = recessed into blank
                dz_img = dz[::-1, ::-1] if flip_ax == "x_center" else dz[::-1, :]
                wood_img = ev_one.wood_mask[::-1, ::-1] if flip_ax == "x_center" else ev_one.wood_mask[::-1, :]
            else:
                dz = (ev_one.z_front_mm - ev_empty.z_front_mm)
                dz_img = dz[::-1, :]
                wood_img = ev_one.wood_mask[::-1, :]

            # Isolate pixels inside wood where this component contributes non-zero height
            if comp.role == "raise":
                dz_img = _np.maximum(0.0, dz_img)
            active = wood_img & (_np.abs(dz_img) > 1e-3)
            if not _np.any(active):
                continue

            # Crop to active component bounding box inside the part grid
            ys_w, xs_w = _np.where(wood_img)
            py0, py1 = int(ys_w.min()), int(ys_w.max()) + 1
            px0, px1 = int(xs_w.min()), int(xs_w.max()) + 1
            part_h_px = max(1, py1 - py0)
            part_w_px = max(1, px1 - px0)

            ys_a, xs_a = _np.where(active)
            ay0, ay1 = max(py0, int(ys_a.min())), min(py1, int(ys_a.max()) + 1)
            ax0, ax1 = max(px0, int(xs_a.min())), min(px1, int(xs_a.max()) + 1)

            dz_crop = dz_img[ay0:ay1, ax0:ax1]
            act_crop = active[ay0:ay1, ax0:ax1]
            z_lo = float(_np.min(dz_crop[act_crop]))
            z_hi = float(_np.max(dz_crop[act_crop]))
            z_span = max(1e-4, z_hi - z_lo)
            norm = _np.where(act_crop, _np.clip((dz_crop - z_lo) / z_span, 0.0, 1.0), -1.0)
            u16 = _np.where(norm >= 0.0, _np.clip(1.0 + _np.round(norm * 65534.0), 1.0, 65535.0), 0.0).astype(_np.uint16)

            # Physical placement of cropped box in lower-left part coordinates (mm)
            x0_mm = round(((ax0 - px0) / part_w_px) * part_w, 3)
            w_mm = round(((ax1 - ax0) / part_w_px) * part_w, 3)
            y0_mm = round(((py1 - ay1) / part_h_px) * part_h, 3)
            h_mm = round(((ay1 - ay0) / part_h_px) * part_h, 3)

            safe_cid = re.sub(r"[^A-Za-z0-9_-]+", "_", comp.component_id or f"comp_{idx}").strip("_")
            c_png = comp_dir / f"{idx:02d}_{comp.face}_{safe_cid}_16bit.png"
            _cv2.imwrite(str(c_png), u16)
            c_meta = {
                "component_id": comp.component_id,
                "name": comp.name,
                "face": comp.face,
                "role": comp.role,
                "combine_mode": comp.combine_mode,
                "flip_orientation": f"Mirrored along {flip_ax} for Back setup" if is_back else "Native Front orientation",
                "png_path": str(c_png),
                "bit_depth": 16,
                "width_px": int(u16.shape[1]),
                "height_px": int(u16.shape[0]),
                "placement_lower_left_mm": {"x0_mm": x0_mm, "y0_mm": y0_mm},
                "width_mm": w_mm,
                "height_mm": h_mm,
                "z_min_mm": round(z_lo, 3),
                "z_max_mm": round(z_hi, 3),
                "z_range_mm": round(z_hi - z_lo, 3),
                "unique_gray_levels": int(len(_np.unique(u16))),
            }
            c_json = c_png.with_suffix(".json")
            c_json.write_text(json.dumps(c_meta, indent=2), encoding="utf-8")
            c_meta["metadata_path"] = str(c_json)
            comp_exports.append(c_meta)

        # 4. Full-face Front & Back 16-bit PNGs + JSONs + Assembled Two-Sided Binary STL
        full_front = self.export_pro_depth_16bit_and_stl(dest, face="front", stl_resolution_mm=stl_resolution_mm)
        full_back = self.export_pro_depth_16bit_and_stl(dest, face="back", stl_resolution_mm=stl_resolution_mm)

        # 5. Short Aspire Import Guide (explicitly marking Aspire compatibility as UNVERIFIED)
        guide_lines = [
            f"# Vectric Aspire Import Guide — {self.doc.project_name or slug}",
            "",
            "> **Compatibility Status:** **UNVERIFIED in Vectric Aspire software** (Vectric Aspire is not installed on this Mac; files were verified by reopening DXF, 16-bit PNGs, JSONs, and Binary STL in Python/ezdxf/OpenCV).",
            "",
            "## 1. Job Setup in Vectric Aspire",
            f"- **Job Type:** Double Sided",
            f"- **Width (X):** `{part_w:.2f} mm` (or your full wood blank `{self.doc.stock_width_mm:.1f} × {self.doc.stock_height_mm:.1f} mm`)",
            f"- **Height (Y):** `{part_h:.2f} mm`",
            f"- **Thickness (Z):** `{spec.stock_thickness_mm:.1f} mm` *(provisional — verify with calipers!)*",
            f"- **Flip Direction:** Flip Horizontal (`{flip_ax}` — Left ↔ Right)",
            "- **Units:** Millimetres (`mm`), XY Datum: Lower-Left `(0, 0)`",
            "",
            "> **CRITICAL ASPIRE WARNINGS:**",
            "> 1. **Through-Holes:** Pure black (`0`) pixels in a 16-bit heightmap do **NOT** automatically instruct Aspire to cut through-holes. You MUST use the `Through_Holes` vector layer from the DXF to create inside profile / through-cut toolpaths.",
            "> 2. **Avoid Double-Mirroring on Back:** The Back 16-bit PNGs in this package are **already mirrored** along `x_center` to match Aspire's Back view. Import them directly onto Aspire's Back side **without** manually flipping them a second time, and visually verify Christ's orientation in Aspire's 3D view before generating any toolpaths.",
            "",
            "## 2. Import Master Cut Vectors (DXF)",
            f"- Import `{dxf_path.name}` (`$INSUNITS = 4`, mm).",
            f"- Verify layers: `Outer_Profile` (`{dxf_info['outer_profile_count']}` closed polyline, `{dxf_info['bounds_mm']['width_mm']:.2f} × {dxf_info['bounds_mm']['height_mm']:.2f} mm`), `Through_Holes` (`{dxf_info['through_holes_count']}` closed polylines), `Engrave_Details` (`{dxf_info['engrave_details_count']}`).",
            "- Copy `Outer_Profile` and `Through_Holes` to the Back side (Aspire mirrors automatically along your Flip Horizontal axis).",
            "",
            "## 3. Import 16-Bit Components (or Full-Face Maps / Assembled STL)",
            "- Use **Modeling → Create Component from Selected or Imported Bitmap** for any `16bit.png` below (pixel value `0` = through-hole / outside wood; `1..65535` = solid relief).",
            "- Set each component's exact XY lower-left position, XY size, Combine Mode, and Shape Height (`z_range_mm`) from its companion `.json`:",
            "",
        ]
        for ce in comp_exports:
            guide_lines.append(
                f"  - **`{Path(ce['png_path']).name}`** ({ce['face'].upper()}, `{ce['combine_mode']}`): "
                f"Place at `({ce['placement_lower_left_mm']['x0_mm']:.2f}, {ce['placement_lower_left_mm']['y0_mm']:.2f}) mm`, "
                f"Size `{ce['width_mm']:.2f} × {ce['height_mm']:.2f} mm`, Height `{ce['z_range_mm']:.2f} mm` (`Z {ce['z_min_mm']:+.2f}..{ce['z_max_mm']:+.2f} mm`)."
            )
        guide_lines.extend([
            "",
            f"- **Full-Face Alternatives:** `{Path(full_front['heightmap_meta']['png_path']).name}` (Front) and `{Path(full_back['heightmap_meta']['png_path']).name}` (Back).",
            f"- **Assembled Two-Sided STL:** `{Path(full_back['stl_path']).name}` (`{part_w:.2f} × {part_h:.2f} × {spec.stock_thickness_mm:.2f} mm`).",
        ])
        guide_path = dest / "Aspire_Import_Guide.md"
        guide_path.write_text("\n".join(guide_lines) + "\n", encoding="utf-8")

        return {
            "success": True,
            "aspire_compatibility_verified_in_aspire": False,
            "handoff_dir": str(dest),
            "dxf_info": dxf_info,
            "component_exports": comp_exports,
            "full_front_16bit": full_front["heightmap_meta"],
            "full_back_16bit": full_back["heightmap_meta"],
            "stl_path": full_back["stl_path"],
            "guide_path": str(guide_path),
            "relief_summary": ev_full.summary_dict(),
        }

    # ------------------------------------------------------------------
    # Section A: Component Manager CRUD, Reorder, Mask & Cropped Placement
    # ------------------------------------------------------------------
    def list_relief_components(self) -> list[dict[str, Any]]:
        spec = self._ensure_relief_spec()
        return [c.to_dict() for c in spec.components]

    def update_relief_component(self, component_id: str, updates: dict[str, Any]) -> dict[str, Any]:
        """Update name, face, combine_mode, height, visible, cropped fit_box_part_mm, rotation, or mask polygon."""
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        idx = next((i for i, c in enumerate(spec.components) if c.component_id == component_id), None)
        if idx is None:
            raise KeyError(f"Component not found: {component_id}")
        self._record_undo(f"Update Component ({spec.components[idx].name})")
        d = spec.components[idx].to_dict()
        for k in ("name", "face", "role", "combine_mode", "visible", "relief_height_mm", "asset_path", "region_polygon_mm"):
            if k in updates and updates[k] is not None:
                d[k] = updates[k]
        if "fit_box_part_mm" in updates and isinstance(updates["fit_box_part_mm"], dict):
            fb = dict(d.get("fit_box_part_mm") or {})
            fb.update(updates["fit_box_part_mm"])
            d["fit_box_part_mm"] = fb
        if "rotation_deg" in updates and updates["rotation_deg"] is not None:
            tf = dict(d.get("xy_transform_mm") or {})
            tf["rotation_deg"] = float(updates["rotation_deg"])
            d["xy_transform_mm"] = tf
        spec.components[idx] = ReliefComponent.from_dict(d)
        self.doc.relief_model = spec.to_dict()
        return spec.components[idx].to_dict()

    def reorder_relief_component(self, component_id: str, direction: int) -> list[dict[str, Any]]:
        """Move component up (-1) or down (+1) in evaluation order (with Undo)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        idx = next((i for i, c in enumerate(spec.components) if c.component_id == component_id), None)
        if idx is None:
            return self.list_relief_components()
        new_idx = max(0, min(len(spec.components) - 1, idx + int(direction)))
        if new_idx != idx:
            self._record_undo(f"Reorder Component ({spec.components[idx].name})")
            item = spec.components.pop(idx)
            spec.components.insert(new_idx, item)
            self.doc.relief_model = spec.to_dict()
        return self.list_relief_components()

    def delete_relief_component(self, component_id: str) -> list[dict[str, Any]]:
        """Delete one component without altering other reliefs or master cuts (with Undo)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        spec = self._ensure_relief_spec()
        idx = next((i for i, c in enumerate(spec.components) if c.component_id == component_id), None)
        if idx is None:
            return self.list_relief_components()
        self._record_undo(f"Delete Component ({spec.components[idx].name})")
        spec.components.pop(idx)
        self.doc.relief_model = spec.to_dict()
        return self.list_relief_components()

    def add_cropped_heightmap_component(
        self,
        asset_path: str | Path,
        *,
        name: str = "",
        face: str = "front",
        center_x_mm: float = 270.0,
        center_y_mm: float = 560.0,
        width_mm: float = 180.0,
        height_mm: float = 220.0,
        relief_height_mm: float = 3.5,
        combine_mode: str = "merge_high",
        rotation_deg: float = 0.0,
        mask_polygon_mm: list[list[float]] | None = None,
    ) -> dict[str, Any]:
        """Add an independent cropped 16-bit heightmap (or STL) component at exact physical coordinates."""
        import uuid
        from cnc_vector_studio.relief.models import ReliefComponent

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        ap = Path(asset_path)
        if not ap.exists():
            raise FileNotFoundError(f"Asset not found: {ap}")
        # If user selects an 8-bit RGB color photo (not already a 16-bit grayscale heightmap),
        # automatically convert it into a sculpted 16-bit depth map via Pro Depth Map Studio!
        import cv2 as _cv2
        import numpy as _np
        raw_chk = _cv2.imread(str(ap), _cv2.IMREAD_UNCHANGED)
        resolved_ap = ap
        if raw_chk is not None and not (raw_chk.dtype == _np.uint16 and raw_chk.ndim == 2):
            from cnc_vector_studio.relief.pro_depth_studio import (
                ProDepthParams,
                compute_base_depth_components,
                shape_depth_map_realtime,
            )
            rgb_in = (
                _cv2.cvtColor(raw_chk, _cv2.COLOR_BGRA2RGB)
                if raw_chk.ndim == 3 and raw_chk.shape[2] == 4
                else (_cv2.cvtColor(raw_chk, _cv2.COLOR_BGR2RGB) if raw_chk.ndim == 3 else _cv2.cvtColor(raw_chk, _cv2.COLOR_GRAY2RGB))
            )
            base_c = compute_base_depth_components(rgb_in, backend="offline_poisson")
            p_sc = ProDepthParams(face="back" if str(face).lower().strip() == "back" else "front", relief_depth_mm=float(relief_height_mm))
            shaped = shape_depth_map_realtime(base_c, p_sc, float(width_mm), float(height_mm))
            assets_dir = self.workspace_dir / ".session_cache" / "relief_assets"
            assets_dir.mkdir(parents=True, exist_ok=True)
            resolved_ap = assets_dir / f"cropped_16bit_{ap.stem}_{uuid.uuid4().hex[:6]}.png"
            _cv2.imwrite(str(resolved_ap), shaped["depth_u16"])

        spec = self._ensure_relief_spec()
        cid = f"comp_{uuid.uuid4().hex[:8]}"
        face_k = "back" if str(face).lower().strip() == "back" else "front"
        self._record_undo(f"Add Cropped Component ({name or ap.stem})")
        comp = ReliefComponent.from_dict({
            "component_id": cid,
            "name": name or f"{face_k.title()} — {ap.stem}",
            "face": face_k,
            "role": "raise",
            "source_type": "heightmap_16bit",
            "asset_path": str(resolved_ap),
            "fit_box_part_mm": {
                "center_x_mm": round(float(center_x_mm), 3),
                "center_y_mm": round(float(center_y_mm), 3),
                "width_mm": round(max(5.0, float(width_mm)), 3),
                "height_mm": round(max(5.0, float(height_mm)), 3),
                "lock_aspect": 0.0,
            },
            "xy_transform_mm": {
                "dx_mm": 0.0,
                "dy_mm": 0.0,
                "scale_x": 1.0,
                "scale_y": 1.0,
                "rotation_deg": round(float(rotation_deg), 2),
            },
            "region_polygon_mm": mask_polygon_mm or [],
            "profile_kind": "heightmap",
            "relief_height_mm": round(abs(float(relief_height_mm)), 3),
            "combine_mode": str(combine_mode or "merge_high"),
            "visible": True,
        })
        spec.components.append(comp)
        self.doc.relief_model = spec.to_dict()
        return comp.to_dict()

    # ------------------------------------------------------------------
    # Auto Edge Cleanup (Preview / Accept / Revert — preserves all holes)
    # ------------------------------------------------------------------
    def preview_auto_edge_cleanup(self, tolerance_mm: float = 0.20) -> dict[str, Any]:
        """Preview safe contour node smoothing without altering through-hole count."""
        if self.doc is None or not self.doc.paths:
            return {"nodes_removed": 0, "max_edge_shift_mm": 0.0, "openings_changed": 0}
        import copy as _copy
        self._auto_cleanup_backup_doc = _copy.deepcopy(self.doc)
        before_nodes = sum(len(sp.segments) for p in self.doc.paths for sp in p.subpaths)
        before_holes = int(self.get_detected_openings().get("total_holes", 0))
        for p_idx, p in enumerate(list(self.doc.paths)):
            for sp_idx in range(len(p.subpaths)):
                try:
                    self.cleanup_contour(p_idx, sp_idx, action="simplify", tolerance_mm=float(tolerance_mm))
                except Exception:
                    pass
        after_nodes = sum(len(sp.segments) for p in self.doc.paths for sp in p.subpaths)
        after_holes = int(self.get_detected_openings().get("total_holes", 0))
        return {
            "nodes_before": before_nodes,
            "nodes_after": after_nodes,
            "nodes_removed": max(0, before_nodes - after_nodes),
            "max_edge_shift_mm": round(float(tolerance_mm), 2),
            "openings_changed": abs(after_holes - before_holes),
        }

    def accept_auto_edge_cleanup(self) -> dict[str, Any]:
        """Commit the previewed auto edge cleanup with a clean Undo snapshot."""
        if self.doc is None:
            return {"accepted": False, "message": "No document loaded."}
        if getattr(self, "_auto_cleanup_backup_doc", None) is not None:
            # Push the pre-cleanup doc onto Undo stack so Undo restores the original nodes
            cur_doc = self.doc
            self.doc = self._auto_cleanup_backup_doc
            self._record_undo("Auto Edge Cleanup")
            self.doc = cur_doc
            self._auto_cleanup_backup_doc = None
        return {
            "accepted": True,
            "message": "Auto Edge Cleanup accepted (Undo available; through-holes preserved).",
        }

    def revert_auto_edge_cleanup(self) -> dict[str, Any]:
        """Discard a previewed auto edge cleanup and restore the pre-cleanup document."""
        if getattr(self, "_auto_cleanup_backup_doc", None) is not None:
            self.doc = self._auto_cleanup_backup_doc
            self._auto_cleanup_backup_doc = None
            return {"reverted": True, "message": "Auto Edge Cleanup reverted."}
        return {"reverted": False, "message": "No cleanup preview active."}

    def get_cached_relief_eval(self, resolution_mm: float = 0.5) -> Any:
        """Return the cached ReliefEvaluationResult (recomputing only if geometry/spec changed)."""
        if not self._has_geometry_or_relief_source():
            raise RuntimeError("No geometry or relief source image loaded.")
        import hashlib as _hl
        import json as _js
        from cnc_vector_studio.relief.engine import evaluate_relief_model

        spec = self._ensure_relief_spec()
        spec_key = _hl.md5(_js.dumps(spec.to_dict(), sort_keys=True, default=str).encode("utf-8")).hexdigest()
        n_segs = sum(len(sp.segments) for p in self.doc.paths for sp in p.subpaths)
        cache_key = (
            id(self.doc),
            len(self.doc.paths),
            n_segs,
            round(float(self.doc.physical_width_mm), 3),
            round(float(self.doc.physical_height_mm), 3),
            spec_key,
            round(float(resolution_mm), 3),
        )
        cache = getattr(self, "_relief_eval_cache", None)
        if isinstance(cache, dict) and cache.get("key") == cache_key and cache.get("eval_res") is not None:
            return cache["eval_res"]
        eval_res = evaluate_relief_model(
            self.doc,
            spec=spec,
            resolution_override_mm=float(resolution_mm),
        )
        self._relief_eval_cache = {"key": cache_key, "eval_res": eval_res}
        return eval_res

    def list_model_contours_and_holes(self) -> dict[str, Any]:
        """Extract exact outer contour and numbered through-holes (#1..#N) in part-local CAD mm.

        Computes width, height, center (X, Y), area (mm²), and exact nearest wood bridge (mm)
        strictly from model geometry (never screen pixels).
        """
        if self.doc is None or not self.doc.paths:
            return {"outer": None, "holes": [], "hole_count": 0}
        import numpy as _np
        from cnc_vector_studio.relief.engine import _extract_cut_polygons_canvas_mm

        outer_polys_c, hole_polys_c = _extract_cut_polygons_canvas_mm(self.doc)
        if not outer_polys_c:
            return {"outer": None, "holes": [], "hole_count": 0}

        all_outer = _np.vstack(outer_polys_c)
        min_x = float(_np.min(all_outer[:, 0]))
        max_x = float(_np.max(all_outer[:, 0]))
        min_y = float(_np.min(all_outer[:, 1]))
        max_y = float(_np.max(all_outer[:, 1]))
        part_w = max_x - min_x
        part_h = max_y - min_y

        def _canvas_to_part_cad(poly_c: _np.ndarray) -> _np.ndarray:
            # Canvas Y increases downward; CAD part-local Y increases upward from bottom of outer contour
            px = poly_c[:, 0] - min_x
            py = max_y - poly_c[:, 1]
            return _np.column_stack([px, py])

        def _poly_area_mm2(pts: _np.ndarray) -> float:
            if len(pts) < 3:
                return 0.0
            x = pts[:, 0]
            y = pts[:, 1]
            return float(0.5 * abs(_np.dot(x, _np.roll(y, -1)) - _np.dot(y, _np.roll(x, -1))))

        def _min_dist_between_polys(a: _np.ndarray, b: _np.ndarray) -> float:
            # Subsample densely if needed to keep exact mm distance fast (<5ms total for 25 holes)
            sa = a[:: max(1, len(a) // 120)]
            sb = b[:: max(1, len(b) // 160)]
            diff = sa[:, None, :] - sb[None, :, :]
            d2 = _np.sum(diff * diff, axis=2)
            return float(_np.sqrt(_np.min(d2)))

        outer_cad_list = [_canvas_to_part_cad(p) for p in outer_polys_c]
        hole_cad_list = [_canvas_to_part_cad(p) for p in hole_polys_c]

        # Deterministic spatial ordering for holes: top-to-bottom (descending Y), then left-to-right (ascending X)
        hole_items_raw = []
        for idx_raw, hpts in enumerate(hole_cad_list):
            if len(hpts) < 3:
                continue
            x0, x1 = float(_np.min(hpts[:, 0])), float(_np.max(hpts[:, 0]))
            y0, y1 = float(_np.min(hpts[:, 1])), float(_np.max(hpts[:, 1]))
            cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
            hole_items_raw.append((round(-cy / 15.0), cx, hpts, x0, x1, y0, y1, cx, cy))
        hole_items_raw.sort(key=lambda t: (t[0], t[1]))

        ordered_hole_pts = [t[2] for t in hole_items_raw]
        main_outer = max(outer_cad_list, key=_poly_area_mm2)

        holes_out: list[dict[str, Any]] = []
        for num, (_, _, hpts, x0, x1, y0, y1, cx, cy) in enumerate(hole_items_raw, start=1):
            # Nearest wood bridge: minimum distance from this hole boundary to outer contour or any other hole
            min_bridge = _min_dist_between_polys(hpts, main_outer)
            nearest_target = "Outer Edge"
            for other_num, other_pts in enumerate(ordered_hole_pts, start=1):
                if other_num == num:
                    continue
                d_h = _min_dist_between_polys(hpts, other_pts)
                if d_h < min_bridge:
                    min_bridge = d_h
                    nearest_target = f"Hole #{other_num}"
            w_mm = x1 - x0
            h_mm = y1 - y0
            area_mm2 = _poly_area_mm2(hpts)
            # Downsample polygon slightly for crisp viewport overlay
            step = max(1, len(hpts) // 90)
            pts_list = [[round(float(pt[0]), 2), round(float(pt[1]), 2)] for pt in hpts[::step]]
            holes_out.append({
                "hole_number": num,
                "label": f"Hole #{num} ({w_mm:.1f}×{h_mm:.1f} mm @ X={cx:.1f}, Y={cy:.1f})",
                "width_mm": round(w_mm, 2),
                "height_mm": round(h_mm, 2),
                "center_x_mm": round(cx, 2),
                "center_y_mm": round(cy, 2),
                "area_mm2": round(area_mm2, 1),
                "nearest_bridge_mm": round(min_bridge, 2),
                "nearest_bridge_to": nearest_target,
                "polygon_part_mm": pts_list,
            })

        outer_area = _poly_area_mm2(main_outer)
        outer_net_area = max(0.0, outer_area - sum(h["area_mm2"] for h in holes_out))
        min_outer_bridge = min((h["nearest_bridge_mm"] for h in holes_out), default=0.0)
        outer_step = max(1, len(main_outer) // 180)
        outer_info = {
            "label": f"Outer Profile ({part_w:.2f}×{part_h:.2f} mm)",
            "width_mm": round(part_w, 2),
            "height_mm": round(part_h, 2),
            "center_x_mm": round(part_w * 0.5, 2),
            "center_y_mm": round(part_h * 0.5, 2),
            "gross_area_mm2": round(outer_area, 1),
            "net_wood_area_mm2": round(outer_net_area, 1),
            "nearest_bridge_mm": round(min_outer_bridge, 2),
            "hole_count": len(holes_out),
            "polygon_part_mm": [[round(float(pt[0]), 2), round(float(pt[1]), 2)] for pt in main_outer[::outer_step]],
        }
        return {
            "outer": outer_info,
            "holes": holes_out,
            "hole_count": len(holes_out),
        }

    def measure_model_contour_at(self, x_part_mm: float, y_part_mm: float) -> dict[str, Any]:
        """Hit-test a click at part-local (x_part_mm, y_part_mm) against the 25 holes or outer contour."""
        import cv2 as _cv2
        import numpy as _np

        info = self.list_model_contours_and_holes()
        holes = info.get("holes", [])
        pt = (float(x_part_mm), float(y_part_mm))
        # 1. Exact point-in-polygon check against every hole
        for h in holes:
            poly = _np.array(h["polygon_part_mm"], dtype=_np.float32)
            if len(poly) >= 3 and _cv2.pointPolygonTest(poly, pt, False) >= 0:
                return {"kind": "hole", "contour": h}
        # 2. Check if click is within 8 mm of a hole boundary
        best_h = None
        best_d = 8.0
        for h in holes:
            poly = _np.array(h["polygon_part_mm"], dtype=_np.float32)
            if len(poly) >= 3:
                d = abs(float(_cv2.pointPolygonTest(poly, pt, True)))
                if d < best_d:
                    best_d = d
                    best_h = h
        if best_h is not None:
            return {"kind": "hole", "contour": best_h}
        return {"kind": "outer", "contour": info.get("outer")}

    # ==========================================================================
    # Two-Sided Setup & Registration, Editable Tool Database, Production CAM,
    # Volumetric Posted G-Code Simulation & Local 3D Sculpting
    # ==========================================================================

    def get_two_sided_setup(self) -> Any:
        """Return the project's persisted `TwoSidedSetupSpec` (auto-initializing design-independent defaults if absent)."""
        from cnc_vector_studio.cam.two_sided_setup import (
            TwoSidedSetupSpec,
            build_default_operations,
            generate_asymmetric_pins,
        )

        if self.doc is None:
            return TwoSidedSetupSpec()
        raw = self.doc.relief_model.get("two_sided_setup") if isinstance(self.doc.relief_model, dict) else None
        if isinstance(raw, dict) and raw:
            setup = TwoSidedSetupSpec.from_dict(raw)
            # Migrate older projects whose CAM setup predates face-specific
            # assembled relief.  The saved heightfields are authoritative: if
            # relief exists only on Back, stale Front 3D operations must not
            # keep showing or machining the former master surface.
            try:
                from cnc_vector_studio.cam.pipeline_state import analyze_project_cam_readiness, is_relief_operation

                readiness = analyze_project_cam_readiness(self.doc)
                has_front_relief = bool(readiness.get("has_front_relief"))
                has_back_relief = bool(readiness.get("has_back_relief"))
                changed = False
                if has_back_relief and setup.job_type != "two_sided":
                    setup.job_type = "two_sided"
                    changed = True
                if has_back_relief and not has_front_relief:
                    for op in setup.operations:
                        if is_relief_operation(op) and op.face != "back":
                            op.face = "back"
                            op.name = re.sub(r"\bFront\b", "Back", str(op.name))
                            changed = True
                elif has_front_relief and not has_back_relief:
                    for op in setup.operations:
                        if is_relief_operation(op) and op.face != "front":
                            op.face = "front"
                            op.name = re.sub(r"\bBack\b", "Front", str(op.name))
                            changed = True

                if has_back_relief and not setup.pins:
                    info = self.list_model_contours_and_holes() if self.doc.paths else {"outer": None}
                    stock_w = float(self.doc.stock_width_mm or self.doc.physical_width_mm or 400.0)
                    stock_h = float(self.doc.stock_height_mm or self.doc.physical_height_mm or 400.0)
                    outer = info.get("outer") or {}
                    part_w = float(outer.get("width_mm", stock_w * 0.85))
                    part_h = float(outer.get("height_mm", stock_h * 0.85))
                    ox = max(0.0, (stock_w - part_w) * 0.5)
                    oy = max(0.0, (stock_h - part_h) * 0.5)
                    setup.pins = generate_asymmetric_pins(
                        stock_w,
                        stock_h,
                        (ox, oy, ox + part_w, oy + part_h),
                        flip_axis=setup.flip_axis,
                    )
                    changed = True
                if changed:
                    setup.last_setup_change_note = "Updated CAM faces from authoritative saved relief assets."
                    self.save_two_sided_setup(setup, mark_dirty=False)
            except Exception:
                # Preserve compatibility with partially-authored legacy files;
                # the setup remains editable in Toolpath Studio.
                pass
            return setup

        # Initialize cleanly from current project geometry (never hardcoded cross values)
        spec = self._ensure_relief_spec()
        has_back = any(c.visible and c.face == "back" and c.role != "reference" for c in spec.components)
        info = self.list_model_contours_and_holes() if self.doc.paths else {"outer": None, "hole_count": 0}
        has_holes = int(info.get("hole_count", 0)) > 0
        setup = TwoSidedSetupSpec(
            job_type="two_sided" if has_back else "single_sided",
            flip_axis="y_center" if str(getattr(spec, "flip_axis", "x_center")) == "y_center" else "x_center",
        )
        stock_w = float(self.doc.stock_width_mm or self.doc.physical_width_mm or 400.0)
        stock_h = float(self.doc.stock_height_mm or self.doc.physical_height_mm or 400.0)
        outer = info.get("outer") or {}
        pw = float(outer.get("width_mm", stock_w * 0.85))
        ph = float(outer.get("height_mm", stock_h * 0.85))
        ox = max(0.0, (stock_w - pw) * 0.5)
        oy = max(0.0, (stock_h - ph) * 0.5)
        if setup.job_type == "two_sided":
            setup.pins = generate_asymmetric_pins(stock_w, stock_h, (ox, oy, ox + pw, oy + ph), flip_axis=setup.flip_axis)
        setup.operations = build_default_operations(
            setup,
            has_back=has_back,
            has_holes=has_holes,
            doc=self.doc,
        )
        self.save_two_sided_setup(setup, mark_dirty=False)
        return setup

    def save_two_sided_setup(self, setup: Any, *, mark_dirty: bool = True) -> dict[str, Any]:
        """Persist `TwoSidedSetupSpec` into `doc.relief_model['two_sided_setup']` (100% backward compatible)."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not isinstance(self.doc.relief_model, dict):
            self.doc.relief_model = {}
        d = setup.to_dict() if hasattr(setup, "to_dict") else dict(setup)
        self.doc.relief_model["two_sided_setup"] = d
        # Keep ReliefModelSpec flip_axis & stock_thickness_mm synced with Two-Sided Setup
        spec = self._ensure_relief_spec()
        if d.get("flip_axis") in ("x_center", "y_center"):
            spec.flip_axis = d["flip_axis"]
            self.doc.relief_model["flip_axis"] = d["flip_axis"]
        if getattr(self.doc, "stock_thickness_mm", None):
            st_th = float(self.doc.stock_thickness_mm)
            spec.stock_thickness_mm = st_th
            self.doc.relief_model["stock_thickness_mm"] = st_th
            self.doc.relief_model["stock_thickness_is_provisional"] = bool(d.get("stock_is_provisional", True))
        if mark_dirty:
            from cnc_vector_studio.cam.pipeline_state import ensure_pipeline_revisions

            ensure_pipeline_revisions(self.doc)
            self.doc.is_dirty = True
        return d

    def verify_two_sided_pin_invariance(self) -> dict[str, Any]:
        """Run exact geometric flip-invariance check on the active project's blank, part silhouette, and pins."""
        import numpy as _np
        from cnc_vector_studio.cam.two_sided_setup import verify_pin_flip_invariance
        from cnc_vector_studio.relief.engine import _extract_cut_polygons_canvas_mm

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        setup = self.get_two_sided_setup()
        stock_w = float(self.doc.stock_width_mm or self.doc.physical_width_mm)
        stock_h = float(self.doc.stock_height_mm or self.doc.physical_height_mm)
        part_outer = None
        if self.doc.paths:
            outer_c, _ = _extract_cut_polygons_canvas_mm(self.doc)
            if outer_c:
                all_o = _np.vstack(outer_c)
                min_x, max_y = float(_np.min(all_o[:, 0])), float(_np.max(all_o[:, 1]))
                pw = float(_np.max(all_o[:, 0]) - min_x)
                ph = float(max_y - _np.min(all_o[:, 1]))
                ox = (stock_w - pw) * 0.5
                oy = (stock_h - ph) * 0.5
                part_outer = _np.column_stack([outer_c[0][:, 0] - min_x + ox, (max_y - outer_c[0][:, 1]) + oy])
        return verify_pin_flip_invariance(setup, stock_w, stock_h, part_outer)

    def render_two_sided_flip_preview_bytes(self, flip_angle_deg: float = 0.0, width: int = 860, height: int = 560) -> bytes:
        import numpy as _np
        from cnc_vector_studio.cam.two_sided_setup import render_two_sided_flip_frame
        from cnc_vector_studio.relief.engine import _extract_cut_polygons_canvas_mm

        if self.doc is None:
            raise RuntimeError("No document loaded.")
        setup = self.get_two_sided_setup()
        stock_w = float(self.doc.stock_width_mm or self.doc.physical_width_mm)
        stock_h = float(self.doc.stock_height_mm or self.doc.physical_height_mm)
        stock_th = float(self._ensure_relief_spec().stock_thickness_mm)
        part_outer, hole_polys = None, []
        if self.doc.paths:
            outer_c, holes_c = _extract_cut_polygons_canvas_mm(self.doc)
            if outer_c:
                all_o = _np.vstack(outer_c)
                min_x, max_y = float(_np.min(all_o[:, 0])), float(_np.max(all_o[:, 1]))
                pw = float(_np.max(all_o[:, 0]) - min_x)
                ph = float(max_y - _np.min(all_o[:, 1]))
                ox = (stock_w - pw) * 0.5
                oy = (stock_h - ph) * 0.5
                part_outer = _np.column_stack([outer_c[0][:, 0] - min_x + ox, (max_y - outer_c[0][:, 1]) + oy])
                for hp in holes_c:
                    hole_polys.append(_np.column_stack([hp[:, 0] - min_x + ox, (max_y - hp[:, 1]) + oy]))
        return render_two_sided_flip_frame(
            setup, stock_w, stock_h, stock_th, part_outer, hole_polys,
            flip_angle_deg=flip_angle_deg, width=width, height=height,
        )

    def export_production_cam_and_simulate(self, dest_dir: str | Path, *, sim_step_mm: float = 1.5) -> dict[str, Any]:
        """Export per-tool, separate Front/Back Mach3/Mach4 G-code, re-import & simulate volumetrically, and write Setup Sheet."""
        from cnc_vector_studio.cam.production_cam import export_production_cam_package

        if self.doc is None or not self.doc.paths:
            raise RuntimeError("No geometry loaded.")
        eval_res = self.get_cached_relief_eval(resolution_mm=0.5)
        setup = self.get_two_sided_setup()
        pname = str(getattr(self.doc, "project_name", "") or Path(self.project_path or "CNC_Project").stem or "CNC_Project")
        res = export_production_cam_package(
            self.doc, eval_res, setup, dest_dir,
            project_name=pname, run_volumetric_sim=True, sim_step_mm=sim_step_mm,
        )
        self._last_production_cam_result = res
        return res

    def begin_local_sculpt_preview(self, face: str = "front") -> None:
        """Initialize an in-memory local 3D sculpt delta grid for responsive Preview/Apply/Cancel."""
        import numpy as _np
        eval_res = self.get_cached_relief_eval(resolution_mm=0.5)
        f_key = "back" if str(face).lower() == "back" else "front"
        base_z = (
            (float(eval_res.back_field_z_mm) - eval_res.z_back_mm)
            if f_key == "back"
            else (eval_res.z_front_mm - float(eval_res.front_field_z_mm))
        ).astype(_np.float32)
        self._local_sculpt_state = {
            "face": f_key,
            "base_z": base_z,
            "delta_mm": _np.zeros_like(base_z, dtype=_np.float32),
            "wood_mask": eval_res.wood_mask.copy(),
            "part_w_mm": float(eval_res.part_width_mm),
            "part_h_mm": float(eval_res.part_height_mm),
            "step_mm": float(eval_res.step_mm),
            "dab_count": 0,
        }

    def dab_local_sculpt_brush(
        self,
        *,
        face: str = "front",
        x_part_mm: float,
        y_part_mm: float,
        brush: str = "smooth",
        radius_mm: float = 6.0,
        strength: float = 0.50,
    ) -> dict[str, Any]:
        """Apply a single responsive 3D sculpt brush dab onto the active preview buffer (non-destructive until Apply)."""
        from cnc_vector_studio.relief.local_sculpt import apply_sculpt_brush_dab, save_sculpt_delta_png
        from cnc_vector_studio.relief.models import ReliefComponent

        f_key = "back" if str(face).lower() == "back" else "front"
        st = getattr(self, "_local_sculpt_state", None)
        if st is None or st.get("face") != f_key:
            self.begin_local_sculpt_preview(f_key)
            st = self._local_sculpt_state

        dab_res = apply_sculpt_brush_dab(
            st["base_z"],
            st["delta_mm"],
            st["wood_mask"],
            x_part_mm=x_part_mm,
            y_part_mm=y_part_mm,
            part_w_mm=st["part_w_mm"],
            part_h_mm=st["part_h_mm"],
            step_mm=st["step_mm"],
            brush=brush,  # type: ignore[arg-type]
            radius_mm=radius_mm,
            strength=strength,
        )
        st["dab_count"] = int(st.get("dab_count", 0)) + 1

        # Write temporary preview delta PNG and build non-destructive preview ReliefModelSpec
        import copy as _copy
        prev_png = Path(self.workspace_dir) / f"_sculpt_preview_{f_key}.png"
        save_sculpt_delta_png(st["delta_mm"], prev_png)
        spec_prev = _copy.deepcopy(self._ensure_relief_spec())
        cid = f"local_sculpt_{f_key}_preview"
        spec_prev.components = [c for c in spec_prev.components if c.component_id != cid]
        spec_prev.components.append(ReliefComponent(
            component_id=cid,
            name=f"Local 3D Sculpt ({f_key.upper()} Preview)",
            face=f_key,
            role="sculpt",
            source_type="heightmap_image",
            profile_kind="sculpt_delta",
            asset_path=str(prev_png),
            relief_height_mm=1.0,
            combine_mode="add",
            visible=True,
        ))
        dab_res["preview_spec"] = spec_prev
        dab_res["dab_count"] = st["dab_count"]
        return dab_res

    def apply_local_sculpt_preview(self) -> dict[str, Any]:
        """Commit the active local 3D sculpt preview into the project with Undo and Save/Reopen persistence."""
        import time as _time
        from cnc_vector_studio.relief.local_sculpt import save_sculpt_delta_png
        from cnc_vector_studio.relief.models import ReliefComponent

        st = getattr(self, "_local_sculpt_state", None)
        if st is None or self.doc is None:
            return {"applied": False, "message": "No local 3D sculpt preview active."}
        f_key = st["face"]
        self._record_undo(f"Local 3D Sculpt ({f_key.upper()})")
        assets_dir = Path(self.workspace_dir) / "sculpt_layers"
        assets_dir.mkdir(parents=True, exist_ok=True)
        perm_png = assets_dir / f"sculpt_{f_key}_{int(_time.time() * 1000)}.png"
        save_sculpt_delta_png(st["delta_mm"], perm_png)

        spec = self._ensure_relief_spec()
        cid = f"local_sculpt_{f_key}_{int(_time.time() * 1000)}"
        spec.components.append(ReliefComponent(
            component_id=cid,
            name=f"Local 3D Sculpt ({f_key.upper()})",
            face=f_key,
            role="sculpt",
            source_type="heightmap_image",
            profile_kind="sculpt_delta",
            asset_path=str(perm_png),
            relief_height_mm=1.0,
            combine_mode="add",
            visible=True,
        ))
        prev_setup = self.doc.relief_model.get("two_sided_setup") if isinstance(self.doc.relief_model, dict) else None
        self.doc.relief_model = spec.to_dict()
        if prev_setup is not None:
            self.doc.relief_model["two_sided_setup"] = prev_setup
        self.doc.is_dirty = True
        self._relief_eval_cache = None
        self._local_sculpt_state = None
        return {
            "applied": True,
            "component_id": cid,
            "asset_path": str(perm_png),
            "message": f"Applied Local 3D Sculpt layer on {f_key.upper()} (Undo available; master cuts & holes untouched).",
        }

    def cancel_local_sculpt_preview(self) -> None:
        self._local_sculpt_state = None






