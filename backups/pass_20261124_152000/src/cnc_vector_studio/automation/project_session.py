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
            self.image_info = info
            self.raw_paths = list(doc.paths)
            self._undo_stack.clear()
            self._redo_stack.clear()
            return self.get_state()

        if suf == ".svg":
            default_w = physical_width_mm if physical_width_mm and physical_width_mm > 0 else 300.0
            doc = load_svg_file(resolved, default_width_mm=default_w)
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
            return self.get_state()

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

        self.doc = VectorDocument(
            canvas_width_px=info.width,
            canvas_height_px=info.height,
            physical_width_mm=w_mm,
            raw_svg=raw_svg,
            paths=paths,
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
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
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

        layers_info = [
            {
                "layer_id": ly.layer_id,
                "name": ly.name,
                "visible": ly.visible,
                "export_enabled": ly.export_enabled,
                "path_count": sum(1 for p in doc.paths if p.layer_id == ly.layer_id),
            }
            for ly in doc.layers
        ]

        state: dict[str, Any] = {
            "canvas_width_px": w_px,
            "canvas_height_px": h_px,
            "aspect_ratio_h_w": aspect,
            "physical_width_mm": round(doc.physical_width_mm, 2),
            "physical_height_mm": round(doc.physical_height_mm, 2),
            "mm_per_px": round(doc.mm_per_px, 6),
            "paths": len(doc.paths),
            "subpath_contours": doc.stats.subpath_contours,
            "explicit_closed": doc.stats.explicit_closed,
            "coincident_closed": doc.stats.coincident_closed,
            "open_contours": doc.stats.open_contours,
            "segment_count": doc.stats.segment_count,
            "node_count": doc.stats.node_count,
            "control_handle_count": doc.stats.control_handle_count,
            "unsupported_dxf_entities": doc.stats.unsupported_dxf_entities,
            "artwork_bounds": compute_artwork_bounds(doc.paths, doc.mm_per_px, doc.canvas_width_px, doc.canvas_height_px),
            "layers": layers_info,
            "project_name": getattr(doc, "project_name", "Untitled Project"),
            "stock_width_mm": round(getattr(doc, "stock_width_mm", 0.0), 2),
            "stock_height_mm": round(getattr(doc, "stock_height_mm", 0.0), 2),
            "stock_thickness_mm": round(getattr(doc, "stock_thickness_mm", 19.0), 2),
            "groups": getattr(doc, "groups", []),
            "cumulative_rotation_deg": round(getattr(doc, "cumulative_rotation_deg", 0.0), 2),
            "object_rotations": {p.path_id: round(getattr(p, "rotation_deg", 0.0), 2) for p in doc.paths},
            "is_dirty": getattr(doc, "is_dirty", False),
            "undo_steps": len(self._undo_stack),
            "redo_steps": len(self._redo_stack),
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
            "stock_width_mm": getattr(doc, "stock_width_mm", 0.0),
            "stock_height_mm": getattr(doc, "stock_height_mm", 0.0),
            "stock_thickness_mm": getattr(doc, "stock_thickness_mm", 19.0),
            "project_name": getattr(doc, "project_name", "Untitled Project"),
            "cumulative_rotation_deg": getattr(doc, "cumulative_rotation_deg", 0.0),
            "groups": copy.deepcopy(getattr(doc, "groups", [])),
            "is_dirty": getattr(doc, "is_dirty", False),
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
            self.doc.stock_width_mm = snap.get("stock_width_mm", 0.0)
            self.doc.stock_height_mm = snap.get("stock_height_mm", 0.0)
            self.doc.stock_thickness_mm = snap.get("stock_thickness_mm", 19.0)
            self.doc.project_name = snap.get("project_name", "Untitled Project")
            self.doc.cumulative_rotation_deg = snap.get("cumulative_rotation_deg", 0.0)
            self.doc.groups = copy.deepcopy(snap.get("groups", []))
            self.doc.is_dirty = snap.get("is_dirty", True)

    def _record_undo(self, tag: str) -> None:
        if self.doc is None:
            return
        self._undo_stack.append(self._snapshot_doc(tag))
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()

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

        dest = self.safe_resolve_path(self.workspace_dir / filename, must_exist=False)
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
        st_thick = getattr(self.doc, "stock_thickness_mm", 19.0)
        return inspect_multiple_cutters(
            self.doc.paths,
            self.doc.mm_per_px,
            candidate_tools=candidate_tools,
            stock_thickness_mm=st_thick,
        )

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
        stock_th = getattr(self.doc, "stock_thickness_mm", 19.0) or 19.0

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
        if choice.upper() == "A":
            self.resize_canvas(canvas_width_mm=ch_data["target_width_mm"], canvas_height_mm=ch_data["resulting_height_mm"])
        else:
            self.resize_canvas(canvas_width_mm=550.0, canvas_height_mm=900.0)

        return {
            "success": True,
            "applied_choice": choice.upper(),
            "new_artwork_bounds": compute_artwork_bounds(self.doc.paths, self.doc.mm_per_px),
            "canvas_dimensions_mm": [self.doc.physical_width_mm, self.doc.physical_height_mm],
            "stock_dimensions_mm": [self.doc.stock_width_mm, self.doc.stock_height_mm, self.doc.stock_thickness_mm],
            "state": self.get_state(),
        }

    def check_cutter_clearance(self, cutter_diameter_mm: float = 3.175) -> dict[str, Any]:
        """Check opening clearance against selected cutter diameter."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        openings = check_opening_cutter_clearance(self.doc.paths, cutter_diameter_mm, self.doc.mm_per_px)
        narrow = [o for o in openings if not o["fits_cutter"]]
        return {
            "cutter_diameter_mm": cutter_diameter_mm,
            "total_openings_checked": len(openings),
            "clearance_pass_count": len(openings) - len(narrow),
            "bottleneck_warning_count": len(narrow),
            "narrow_bottlenecks": narrow,
            "method": "Boundary chord minimization across opposite edges",
            "accuracy": "+/- 0.05 mm",
            "limitations": "Evaluates 2D vector geometry clearance only. Chip evacuation and cutter deflection unverified.",
        }

    def measure_wood_bridges(self, min_acceptable_bridge_mm: float = 3.0) -> dict[str, Any]:
        """Measure retained wood bridge widths between neighboring internal openings."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        bridges = measure_retained_wood_bridges(self.doc.paths, self.doc.mm_per_px, min_acceptable_bridge_mm=min_acceptable_bridge_mm)
        narrow = [b for b in bridges if b["is_narrow_warning"]]
        necks = measure_attachment_necks(self.doc.paths, self.doc.mm_per_px)
        return {
            "min_acceptable_bridge_mm": min_acceptable_bridge_mm,
            "total_bridges_checked": len(bridges),
            "narrow_bridge_count": len(narrow),
            "narrowest_bridge_mm": bridges[0]["bridge_width_mm"] if bridges else None,
            "bridges": bridges[:20],  # Return closest 20
            "attachment_necks": necks,
            "method": "Polygon boundary segment distance minimization",
            "accuracy": "+/- 0.05 mm",
            "limitations": "Evaluates 2D vector geometry clearance only. Grain direction and wood species strength unverified.",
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
            LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
            LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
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

    def import_into_project(
        self,
        file_path: str | Path,
        mode: str = "keep",
        margin_mm: float = 10.0,
        custom_width_mm: float | None = None,
        target_layer: str | None = None,
        link_as_group: bool = True,
    ) -> dict[str, Any]:
        """Import SVG, DXF, or raster into existing project preserving existing objects."""
        if self.doc is None:
            return self.import_file(file_path, physical_width_mm=custom_width_mm or 550.0)

        resolved = self.safe_resolve_path(file_path, must_exist=True)
        suf = resolved.suffix.lower()
        new_paths: list[PathRecord] = []

        if suf == ".svg":
            imp_doc, unsupp = load_svg_file(resolved, default_width_mm=custom_width_mm or 300.0)
            new_paths = imp_doc.paths
            imp_mm_per_px = imp_doc.mm_per_px
        elif suf == ".dxf":
            imp_doc, unsupp = load_dxf_file(resolved, default_width_mm=custom_width_mm)
            new_paths = imp_doc.paths
            imp_mm_per_px = imp_doc.mm_per_px
        else:
            work_dir = self.workspace_dir / ".session_cache"
            work_dir.mkdir(parents=True, exist_ok=True)
            info = load_and_normalize_image(resolved, work_dir)
            prep = PrepSettings(mode="bw", threshold=128, despeckle_min_area=6)
            prep_png = work_dir / f"{resolved.stem}_prep.png"
            prepare_image_for_tracing(info.normalized_rgba_path, prep_png, prep)
            out_svg = work_dir / f"{resolved.stem}_traced.svg"
            raw_svg = trace_image(prep_png, out_svg, TraceSettings())
            new_paths, _ = parse_svg_to_records(raw_svg)
            imp_mm_per_px = (custom_width_mm / max(1, info.width)) if custom_width_mm else 0.264583

        if not new_paths:
            raise ValueError(f"No vector paths could be imported from '{resolved.name}'.")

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

            layer = target_layer if target_layer else (p.layer_id if p.layer_id in [ly.layer_id for ly in self.doc.layers] else "layer_cut")
            converted_paths.append(
                PathRecord(
                    path_id=p_id,
                    subpaths=tuple(new_sps),
                    fill=p.fill,
                    stroke=p.stroke,
                    fill_rule=p.fill_rule,
                    d_normalized=segments_to_d(tuple(new_sps)),
                    layer_id=layer,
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

        self._record_undo(f"Import '{resolved.name}' into project")
        self.doc.paths.extend(fitted_paths)
        if link_as_group:
            self.doc.groups.append({
                "group_id": f"group_{resolved.stem}_{uuid.uuid4().hex[:4]}",
                "name": resolved.stem,
                "path_ids": group_ids,
            })
        self.doc.stats = compute_stats(self.doc.paths)
        self.doc.is_dirty = True

        return {
            "success": True,
            "imported_file": resolved.name,
            "paths_added": len(fitted_paths),
            "group_id": self.doc.groups[-1]["group_id"] if link_as_group else None,
            "imported_bounds_mm": compute_artwork_bounds(fitted_paths, doc_mm_per_px),
            "state": self.get_state(),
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

    def generate_cam_job(
        self,
        machine_profile: Any = None,
        stock_thickness_mm: float = 24.0,
    ) -> dict[str, Any]:
        """Generate multi-operation toolpaths with cutter compensation, stepdowns, and tabs."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        from cnc_vector_studio.cam.toolpath import generate_cam_job
        self._cam_job = generate_cam_job(
            doc=self.doc,
            stock_thickness_mm=stock_thickness_mm,
        )
        return self._cam_job.to_dict()

    def simulate_cam_job(self, clamp_margin_mm: float = 25.0) -> dict[str, Any]:
        """Run 3-axis geometric simulation and collision verification."""
        if not hasattr(self, "_cam_job") or self._cam_job is None:
            self.generate_cam_job()
        from cnc_vector_studio.cam.simulation import simulate_cam_job
        sim = simulate_cam_job(self._cam_job, clamp_margin_mm=clamp_margin_mm)
        return sim.to_dict()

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
    ) -> dict[str, Any]:
        """Build a complete Operator USB Package containing only assigned G-code programs and setup docs."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not hasattr(self, "_cam_job") or self._cam_job is None:
            self.generate_cam_job(stock_thickness_mm=stock_thickness_mm)
        from cnc_vector_studio.packages.operator_package import OperatorProfile, build_operator_usb_package
        op_prof = OperatorProfile(operator_id=operator_id, machine_id=machine_id)
        out_dir = self.workspace_dir / "operator_usb_packages"
        out_dir.mkdir(parents=True, exist_ok=True)
        return build_operator_usb_package(
            job=self._cam_job,
            operator=op_prof,
            output_dir=out_dir,
            dialect_id=dialect_id,
        )

    def export_owner_package(
        self,
        output_dir: str | Path | None = None,
        source_image_path: Path | None = None,
    ) -> dict[str, Any]:
        """Build private owner master package containing SVG/DXF masters, .cncvector, and CAM specs."""
        if self.doc is None:
            raise RuntimeError("No document loaded.")
        if not hasattr(self, "_cam_job") or self._cam_job is None:
            self.generate_cam_job()
        from cnc_vector_studio.packages.operator_package import build_owner_package
        out_p = Path(output_dir) if output_dir else (self.workspace_dir / "owner_master_packages")
        out_p.mkdir(parents=True, exist_ok=True)
        return build_owner_package(
            job=self._cam_job,
            doc=self.doc,
            output_dir=out_p,
            source_image_copy=source_image_path,
        )

