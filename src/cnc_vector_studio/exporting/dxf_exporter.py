"""DXF export in millimetres with Y-up CAD orientation via ezdxf."""

from __future__ import annotations

import math
import os
from pathlib import Path

import ezdxf

from cnc_vector_studio.domain.models import PathSegment, VectorDocument
from cnc_vector_studio.exporting.svg_exporter import ExportError


def _flatten_segment(
    seg: PathSegment,
    tol_px: float,
) -> list[tuple[float, float]]:
    """Adaptively subdivide quad/cubic Bezier into polyline points within `tol_px`."""
    if seg.kind == "line":
        return [seg.end]

    pts: list[tuple[float, float]] = []

    def _eval(t: float) -> tuple[float, float]:
        u = 1.0 - t
        if seg.kind == "quad" and seg.ctrl1 is not None:
            x = u * u * seg.start[0] + 2 * u * t * seg.ctrl1[0] + t * t * seg.end[0]
            y = u * u * seg.start[1] + 2 * u * t * seg.ctrl1[1] + t * t * seg.end[1]
            return (x, y)
        if seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
            x = (
                u * u * u * seg.start[0]
                + 3 * u * u * t * seg.ctrl1[0]
                + 3 * u * t * t * seg.ctrl2[0]
                + t * t * t * seg.end[0]
            )
            y = (
                u * u * u * seg.start[1]
                + 3 * u * u * t * seg.ctrl1[1]
                + 3 * u * t * t * seg.ctrl2[1]
                + t * t * t * seg.end[1]
            )
            return (x, y)
        return seg.end

    chord = math.hypot(seg.end[0] - seg.start[0], seg.end[1] - seg.start[1])
    steps = max(4, min(64, int(math.ceil(chord / max(0.2, tol_px * 2.0)))))
    for i in range(1, steps + 1):
        pts.append(_eval(i / steps))
    return pts


def export_dxf_atomic(
    doc: VectorDocument,
    dest_path: Path,
    curve_tolerance_mm: float = 0.05,
    source_image_path: Path | None = None,
) -> Path:
    """Export enabled layers to a DXF R2010 file in millimetres."""
    if source_image_path is not None:
        try:
            if dest_path.resolve() == source_image_path.resolve():
                raise ExportError("Cannot overwrite the original source image file.")
        except OSError:
            pass

    if doc.canvas_width_px <= 0 or doc.physical_width_mm <= 0:
        raise ExportError("Document dimensions must be positive.")

    mm_per_px = doc.mm_per_px
    tol_px = max(0.05, curve_tolerance_mm / max(1e-9, mm_per_px))
    canvas_h = float(doc.canvas_height_px)

    dxf = ezdxf.new("R2010")
    dxf.header["$INSUNITS"] = 4  # Millimetres
    msp = dxf.modelspace()

    layer_map = {ly.layer_id: ly for ly in doc.layers}
    created_layers: set[str] = set()

    for rec in doc.paths:
        layer = layer_map.get(rec.layer_id)
        if layer is not None and not layer.export_enabled:
            continue
        layer_name = (layer.name if layer else "Main Design").replace("/", "_")
        if layer_name not in created_layers and layer_name != "0":
            if layer_name not in dxf.layers:
                dxf.layers.add(layer_name)
            created_layers.add(layer_name)

        for sp in rec.subpaths:
            if not sp.segments:
                continue
            raw_pts = [sp.segments[0].start]
            for seg in sp.segments:
                raw_pts.extend(_flatten_segment(seg, tol_px))

            mm_pts = [
                (x * mm_per_px, (canvas_h - y) * mm_per_px)
                for (x, y) in raw_pts
            ]
            is_closed = (
                sp.closure in ("explicit_closed", "coincident_closed", "closed")
                or bool(getattr(sp, "closed", False))
                or (
                    len(mm_pts) >= 3
                    and math.hypot(mm_pts[0][0] - mm_pts[-1][0], mm_pts[0][1] - mm_pts[-1][1]) <= 0.25
                )
            )
            if is_closed and len(mm_pts) > 2:
                if math.hypot(mm_pts[0][0] - mm_pts[-1][0], mm_pts[0][1] - mm_pts[-1][1]) <= 0.25:
                    mm_pts.pop()
            if len(mm_pts) >= 2:
                msp.add_lwpolyline(
                    mm_pts,
                    close=is_closed,
                    dxfattribs={"layer": layer_name},
                )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    try:
        dxf.saveas(str(tmp_path))
        os.replace(tmp_path, dest_path)
    except OSError as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise ExportError(f"Could not write DXF to '{dest_path}': {exc}") from exc
    return dest_path


def _polygon_area_mm2(pts: list[tuple[float, float]]) -> float:
    if len(pts) < 3:
        return 0.0
    acc = 0.0
    n = len(pts)
    for i in range(n):
        x0, y0 = pts[i]
        x1, y1 = pts[(i + 1) % n]
        acc += x0 * y1 - x1 * y0
    return abs(acc) * 0.5


def export_aspire_layered_dxf(
    doc: VectorDocument,
    dest_path: Path,
    curve_tolerance_mm: float = 0.05,
    zero_origin_lower_left: bool = True,
) -> dict[str, object]:
    """Export an Aspire-ready R2010 DXF in millimetres with distinct closed-vector layers:

    - ``Outer_Profile``: 1 closed LWPOLYLINE (master outer cross contour)
    - ``Through_Holes``: N separate closed LWPOLYLINEs (shared interior through-holes)
    - ``Engrave_Details``: shallow engraving / centerline vectors (if present)
    """
    if doc.canvas_width_px <= 0 or doc.physical_width_mm <= 0:
        raise ExportError("Document dimensions must be positive.")

    mm_per_px = doc.mm_per_px
    tol_px = max(0.05, curve_tolerance_mm / max(1e-9, mm_per_px))
    canvas_h = float(doc.canvas_height_px)
    layer_map = {ly.layer_id: ly for ly in doc.layers}

    cut_polys: list[tuple[float, list[tuple[float, float]]]] = []
    engrave_polys: list[tuple[bool, list[tuple[float, float]]]] = []

    for rec in doc.paths:
        layer = layer_map.get(rec.layer_id)
        if layer is not None and not layer.export_enabled:
            continue
        op_role = str(getattr(layer, "operation_role", "cut") or "cut").lower() if layer else "cut"
        gkind = str(getattr(rec, "geometry_kind", "") or "").lower()
        is_engrave = op_role.startswith("engrave") or "engrave" in gkind

        for sp in rec.subpaths:
            if not sp.segments:
                continue
            raw_pts = [sp.segments[0].start]
            for seg in sp.segments:
                raw_pts.extend(_flatten_segment(seg, tol_px))
            mm_pts = [(x * mm_per_px, (canvas_h - y) * mm_per_px) for (x, y) in raw_pts]
            if len(mm_pts) < 2:
                continue
            is_closed = (
                sp.closure in ("explicit_closed", "coincident_closed", "closed")
                or bool(getattr(sp, "closed", False))
                or (
                    len(mm_pts) >= 3
                    and math.hypot(mm_pts[0][0] - mm_pts[-1][0], mm_pts[0][1] - mm_pts[-1][1]) <= 0.35
                )
            )
            if is_closed and len(mm_pts) > 2:
                if math.hypot(mm_pts[0][0] - mm_pts[-1][0], mm_pts[0][1] - mm_pts[-1][1]) <= 0.35:
                    mm_pts.pop()

            if is_engrave:
                engrave_polys.append((is_closed, mm_pts))
            else:
                # Cut contours are always closed profiles (outer silhouette or through-hole)
                if len(mm_pts) >= 3:
                    area = _polygon_area_mm2(mm_pts)
                    if area >= 1.0:
                        cut_polys.append((area, mm_pts))

    if not cut_polys:
        raise ExportError("No closed cut contours found for Aspire DXF export.")

    # Sort cut contours by descending area: largest is Outer_Profile, rest are Through_Holes
    cut_polys.sort(key=lambda item: item[0], reverse=True)
    outer_pts = cut_polys[0][1]
    hole_polys = [pts for _a, pts in cut_polys[1:]]

    ox = min(p[0] for p in outer_pts) if zero_origin_lower_left else 0.0
    oy = min(p[1] for p in outer_pts) if zero_origin_lower_left else 0.0

    def _shift(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
        return [(round(x - ox, 4), round(y - oy, 4)) for (x, y) in pts]

    dxf = ezdxf.new("R2010")
    dxf.header["$INSUNITS"] = 4  # Millimetres
    dxf.layers.add("Outer_Profile", dxfattribs={"color": 5})     # Blue
    dxf.layers.add("Through_Holes", dxfattribs={"color": 1})     # Red
    dxf.layers.add("Engrave_Details", dxfattribs={"color": 3})   # Green
    msp = dxf.modelspace()

    msp.add_lwpolyline(_shift(outer_pts), close=True, dxfattribs={"layer": "Outer_Profile"})
    for h_pts in hole_polys:
        msp.add_lwpolyline(_shift(h_pts), close=True, dxfattribs={"layer": "Through_Holes"})
    for is_cl, e_pts in engrave_polys:
        msp.add_lwpolyline(_shift(e_pts), close=is_cl, dxfattribs={"layer": "Engrave_Details"})

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    dxf.saveas(str(tmp_path))
    os.replace(tmp_path, dest_path)

    return verify_aspire_dxf(dest_path)


def verify_aspire_dxf(dxf_path: Path) -> dict[str, object]:
    """Reopen an exported Aspire DXF from disk and verify layers, closure, counts, bounds, and hole centers."""
    d = ezdxf.readfile(str(dxf_path))
    msp = d.modelspace()
    by_layer: dict[str, list[dict[str, object]]] = {}
    all_xs: list[float] = []
    all_ys: list[float] = []

    for ent in msp:
        if ent.dxftype() != "LWPOLYLINE":
            continue
        ly = str(ent.dxf.layer)
        pts = [(float(p[0]), float(p[1])) for p in ent.get_points()]
        if not pts:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        if ly == "Outer_Profile":
            all_xs.extend(xs)
            all_ys.extend(ys)
        by_layer.setdefault(ly, []).append({
            "closed": bool(ent.closed),
            "vertices": len(pts),
            "cx_mm": round(0.5 * (min(xs) + max(xs)), 2),
            "cy_mm": round(0.5 * (min(ys) + max(ys)), 2),
            "w_mm": round(max(xs) - min(xs), 2),
            "h_mm": round(max(ys) - min(ys), 2),
        })

    outer_list = by_layer.get("Outer_Profile", [])
    holes_list = by_layer.get("Through_Holes", [])
    eng_list = by_layer.get("Engrave_Details", [])
    w_mm = round(max(all_xs) - min(all_xs), 3) if all_xs else 0.0
    h_mm = round(max(all_ys) - min(all_ys), 3) if all_ys else 0.0

    return {
        "dxf_path": str(dxf_path),
        "insunits": int(d.header.get("$INSUNITS", 0)),
        "units_mm": int(d.header.get("$INSUNITS", 0)) == 4,
        "layers_present": sorted(by_layer.keys()),
        "outer_profile_count": len(outer_list),
        "outer_profile_all_closed": all(bool(x["closed"]) for x in outer_list) and len(outer_list) == 1,
        "through_holes_count": len(holes_list),
        "through_holes_all_closed": all(bool(x["closed"]) for x in holes_list),
        "engrave_details_count": len(eng_list),
        "bounds_mm": {
            "min_x": round(min(all_xs), 3) if all_xs else 0.0,
            "min_y": round(min(all_ys), 3) if all_ys else 0.0,
            "max_x": round(max(all_xs), 3) if all_xs else 0.0,
            "max_y": round(max(all_ys), 3) if all_ys else 0.0,
            "width_mm": w_mm,
            "height_mm": h_mm,
        },
        "sample_holes": holes_list[:5],
    }

