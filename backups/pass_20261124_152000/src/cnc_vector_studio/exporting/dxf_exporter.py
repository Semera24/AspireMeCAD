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
            is_closed = sp.closure in ("explicit_closed", "coincident_closed")
            if is_closed and len(mm_pts) > 2:
                if math.hypot(mm_pts[0][0] - mm_pts[-1][0], mm_pts[0][1] - mm_pts[-1][1]) < 1e-4:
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

