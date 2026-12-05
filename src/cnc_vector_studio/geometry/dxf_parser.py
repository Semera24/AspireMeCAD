"""DXF file parser for CNC Vector Studio.

Extracts CAD entities into internal PathRecords, preserves DXF layer names,
handles millimetre scaling via $INSUNITS, and tracks unsupported entities.
"""

from __future__ import annotations

import math
from collections import defaultdict
from pathlib import Path
from typing import Any

import ezdxf
import ezdxf.math as em

from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
    VectorStats,
)
from cnc_vector_studio.exporting.svg_exporter import build_export_svg
from cnc_vector_studio.geometry.path_edit import compute_stats
from cnc_vector_studio.geometry.svg_parser import segments_to_d


def _bulge_to_polyline(
    p1: tuple[float, float],
    p2: tuple[float, float],
    bulge: float,
    max_step_mm: float = 0.5,
) -> list[tuple[float, float]]:
    """Convert a single DXF bulge arc into a sequence of points."""
    if abs(bulge) < 1e-6:
        return [p2]

    try:
        center, start_angle, end_angle, radius = em.bulge_to_arc(p1, p2, bulge)
    except Exception:
        return [p2]

    if bulge > 0:
        if end_angle < start_angle:
            end_angle += 2 * math.pi
        arc_len = radius * (end_angle - start_angle)
    else:
        if start_angle < end_angle:
            start_angle += 2 * math.pi
        arc_len = radius * (start_angle - end_angle)

    steps = max(2, min(64, int(math.ceil(arc_len / max_step_mm))))
    pts: list[tuple[float, float]] = []

    for i in range(1, steps + 1):
        t = i / steps
        if bulge > 0:
            ang = start_angle + t * (end_angle - start_angle)
        else:
            ang = start_angle - t * (start_angle - end_angle)
        pts.append((center.x + radius * math.cos(ang), center.y + radius * math.sin(ang)))

    return pts


def load_dxf_file(
    dxf_path: Path,
    default_width_mm: float | None = None,
) -> tuple[VectorDocument, dict[str, int]]:
    """Parse a DXF file into a VectorDocument preserving layers and mm units."""
    if not dxf_path.exists():
        raise FileNotFoundError(f"DXF file not found: {dxf_path}")

    try:
        doc = ezdxf.readfile(str(dxf_path))
    except Exception as exc:
        raise ValueError(f"Could not read DXF file '{dxf_path.name}': {exc}") from exc

    # 1. Determine scaling factor to millimetres from $INSUNITS
    # 0 = Unitless (treat as mm), 1 = Inches, 2 = Feet, 4 = Millimetres, 5 = Centimetres, 6 = Metres
    units_code = doc.header.get("$INSUNITS", 4)
    unit_multipliers = {
        0: 1.0,       # Unitless -> assume mm
        1: 25.4,      # Inches -> mm
        2: 304.8,     # Feet -> mm
        4: 1.0,       # Millimetres
        5: 10.0,      # Centimetres -> mm
        6: 1000.0,    # Metres -> mm
    }
    scale_to_mm = unit_multipliers.get(int(units_code), 1.0)

    msp = doc.modelspace()
    unsupported_entities: dict[str, int] = defaultdict(int)

    # Temporary storage: layer_name -> list of raw polygons in mm: (pts_mm, is_closed)
    layer_polys: dict[str, list[tuple[list[tuple[float, float]], bool]]] = defaultdict(list)

    all_xs_mm: list[float] = []
    all_ys_mm: list[float] = []

    for entity in msp:
        etype = entity.dxftype()
        layer_name = str(entity.dxf.get("layer", "0")).strip()

        if etype == "LWPOLYLINE":
            raw_pts = list(entity.get_points(format="xyb"))
            if not raw_pts:
                continue
            is_closed = bool(entity.is_closed)
            poly_pts: list[tuple[float, float]] = []

            # First point
            x0, y0, b0 = raw_pts[0]
            curr_pt = (x0 * scale_to_mm, y0 * scale_to_mm)
            poly_pts.append(curr_pt)

            for i in range(len(raw_pts)):
                curr_x, curr_y, bulge = raw_pts[i]
                p_curr = (curr_x * scale_to_mm, curr_y * scale_to_mm)

                if i + 1 < len(raw_pts):
                    next_x, next_y, _ = raw_pts[i + 1]
                    p_next = (next_x * scale_to_mm, next_y * scale_to_mm)
                elif is_closed:
                    p_next = (x0 * scale_to_mm, y0 * scale_to_mm)
                else:
                    break

                if abs(bulge) > 1e-6:
                    arc_pts = _bulge_to_polyline(p_curr, p_next, bulge)
                    poly_pts.extend(arc_pts)
                else:
                    poly_pts.append(p_next)

            if poly_pts:
                for px, py in poly_pts:
                    all_xs_mm.append(px)
                    all_ys_mm.append(py)
                layer_polys[layer_name].append((poly_pts, is_closed))

        elif etype == "LINE":
            p_start = (entity.dxf.start.x * scale_to_mm, entity.dxf.start.y * scale_to_mm)
            p_end = (entity.dxf.end.x * scale_to_mm, entity.dxf.end.y * scale_to_mm)
            all_xs_mm.extend((p_start[0], p_end[0]))
            all_ys_mm.extend((p_start[1], p_end[1]))
            layer_polys[layer_name].append(([p_start, p_end], False))

        elif etype == "ARC":
            cx = entity.dxf.center.x * scale_to_mm
            cy = entity.dxf.center.y * scale_to_mm
            r = entity.dxf.radius * scale_to_mm
            sa = math.radians(entity.dxf.start_angle)
            ea = math.radians(entity.dxf.end_angle)
            if ea < sa:
                ea += 2 * math.pi
            steps = max(8, min(64, int(math.ceil(r * (ea - sa) / 0.5))))
            arc_pts = [
                (cx + r * math.cos(sa + (ea - sa) * i / steps), cy + r * math.sin(sa + (ea - sa) * i / steps))
                for i in range(steps + 1)
            ]
            for px, py in arc_pts:
                all_xs_mm.append(px)
                all_ys_mm.append(py)
            layer_polys[layer_name].append((arc_pts, False))

        elif etype == "CIRCLE":
            cx = entity.dxf.center.x * scale_to_mm
            cy = entity.dxf.center.y * scale_to_mm
            r = entity.dxf.radius * scale_to_mm
            steps = 48
            circ_pts = [
                (cx + r * math.cos(2 * math.pi * i / steps), cy + r * math.sin(2 * math.pi * i / steps))
                for i in range(steps + 1)
            ]
            for px, py in circ_pts:
                all_xs_mm.append(px)
                all_ys_mm.append(py)
            layer_polys[layer_name].append((circ_pts, True))

        elif etype == "SPLINE":
            try:
                spline_pts = [
                    (p.x * scale_to_mm, p.y * scale_to_mm)
                    for p in entity.flattening(distance=0.1 * scale_to_mm)
                ]
                if spline_pts:
                    for px, py in spline_pts:
                        all_xs_mm.append(px)
                        all_ys_mm.append(py)
                    layer_polys[layer_name].append((spline_pts, bool(entity.closed)))
            except Exception:
                unsupported_entities["SPLINE"] += 1

        elif etype == "POLYLINE":
            try:
                pts = [
                    (v.dxf.location.x * scale_to_mm, v.dxf.location.y * scale_to_mm)
                    for v in entity.vertices
                ]
                if pts:
                    for px, py in pts:
                        all_xs_mm.append(px)
                        all_ys_mm.append(py)
                    layer_polys[layer_name].append((pts, bool(entity.is_closed)))
            except Exception:
                unsupported_entities["POLYLINE"] += 1

        else:
            unsupported_entities[etype] += 1

    if not all_xs_mm or not all_ys_mm:
        # Empty drawing
        return VectorDocument(
            canvas_width_px=1000,
            canvas_height_px=1000,
            physical_width_mm=default_width_mm or 550.0,
            raw_svg="",
            paths=[],
            stats=VectorStats(0, 0, 0, 0, 0, 0, 0, 0, dict(unsupported_entities)),
            engine_name="dxf-import",
            engine_version="ezdxf-1.4.5",
        ), dict(unsupported_entities)

    min_x_mm = min(all_xs_mm)
    max_x_mm = max(all_xs_mm)
    min_y_mm = min(all_ys_mm)
    max_y_mm = max(all_ys_mm)

    raw_w_mm = max(1.0, max_x_mm - min_x_mm)
    raw_h_mm = max(1.0, max_y_mm - min_y_mm)

    # Standard CAD placement:
    # If the file bounds are positive (e.g. 0..550 x 0..900), preserve origin coordinates
    origin_x = 0.0 if min_x_mm >= -1.0 else min_x_mm
    origin_y = 0.0 if min_y_mm >= -1.0 else min_y_mm
    total_w_mm = max_x_mm - origin_x
    total_h_mm = max_y_mm - origin_y

    canvas_w = max(100, int(math.ceil(total_w_mm)))
    canvas_h = max(100, int(math.ceil(total_h_mm)))
    physical_w = float(canvas_w)
    mm_per_px = 1.0  # 1:1 mapping in pixels for DXF import

    # Build layers and path records
    layers: list[LayerRecord] = []
    paths: list[PathRecord] = []

    layer_id_map: dict[str, str] = {}
    for idx, raw_name in enumerate(sorted(layer_polys.keys())):
        safe_id = f"dxf_layer_{idx}_{raw_name.replace(' ', '_').lower()}"
        role = "unassigned"
        col = "#64748b"
        if "engrav" in raw_name.lower():
            safe_id = "layer_engrave"
            role = "engrave_area"
            col = "#2563eb"
        elif "cut" in raw_name.lower():
            safe_id = "layer_cut"
            role = "cut"
            col = "#1f2937"
        layer_id_map[raw_name] = safe_id
        layers.append(
            LayerRecord(
                layer_id=safe_id,
                name=raw_name,
                visible=True,
                export_enabled=True,
                operation_role=role,
                color=col,
            )
        )

    path_counter = 0
    for raw_name, polys in layer_polys.items():
        curr_layer_id = layer_id_map[raw_name]
        is_engrave = "engrav" in raw_name.lower() or curr_layer_id == "layer_engrave"

        # Build SubpathRecords
        subpaths: list[SubpathRecord] = []
        for poly_pts, is_closed in polys:
            if len(poly_pts) < 2:
                continue
            segs: list[PathSegment] = []
            for i in range(len(poly_pts) - 1):
                # Convert CAD Y-up to Canvas Y-down
                p1_cad = poly_pts[i]
                p2_cad = poly_pts[i + 1]
                p1 = (p1_cad[0] - origin_x, canvas_h - (p1_cad[1] - origin_y))
                p2 = (p2_cad[0] - origin_x, canvas_h - (p2_cad[1] - origin_y))
                segs.append(PathSegment(kind="line", start=p1, end=p2))

            # Closure check
            dist_ends = math.hypot(segs[0].start[0] - segs[-1].end[0], segs[0].start[1] - segs[-1].end[1])
            if is_closed or dist_ends < 0.05:
                closure = "explicit_closed" if is_closed else "coincident_closed"
                closed_explicit = True
            else:
                closure = "open"
                closed_explicit = False

            subpaths.append(
                SubpathRecord(
                    segments=tuple(segs),
                    closure=closure,
                    closed_explicitly=closed_explicit,
                )
            )

        if subpaths:
            path_counter += 1
            sp_tuple = tuple(subpaths)
            paths.append(
                PathRecord(
                    path_id=f"path_{path_counter}_{curr_layer_id}",
                    subpaths=sp_tuple,
                    fill="none" if is_engrave else "#000000",
                    stroke="#0000f7" if is_engrave else None,
                    fill_rule="evenodd",
                    d_normalized=segments_to_d(sp_tuple),
                    layer_id=curr_layer_id,
                )
            )

    stats = compute_stats(paths, unsupported_dxf_entities=dict(unsupported_entities))

    doc_obj = VectorDocument(
        canvas_width_px=canvas_w,
        canvas_height_px=canvas_h,
        physical_width_mm=physical_w,
        raw_svg="",
        paths=paths,
        layers=layers if layers else [LayerRecord("layer_main", "DXF Modelspace")],
        stats=stats,
        engine_name="dxf-import",
        engine_version="ezdxf-1.4.5",
    )
    doc_obj.raw_svg = build_export_svg(doc_obj)

    return doc_obj, dict(unsupported_entities)

