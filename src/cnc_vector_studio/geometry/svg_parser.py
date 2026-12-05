"""Parse SVG output into internal path/subpath records and compute honest statistics."""

from __future__ import annotations

import io
import math
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import svgelements

from cnc_vector_studio.domain.models import (
    ContourClosure,
    LayerRecord,
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
    VectorStats,
)

COINCIDENT_EPSILON_PX = 1e-3

_LENGTH = re.compile(r"^\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)\s*(mm|cm|in|pt|pc|px)?\s*$", re.I)
_SHAPES = {"path", "rect", "circle", "ellipse", "line", "polyline", "polygon"}


def _length_mm(value: str | None) -> float | None:
    match = _LENGTH.match(value or "")
    if not match:
        return None
    number = float(match.group(1))
    unit = (match.group(2) or "").lower()
    if unit not in {"mm", "cm", "in", "pt", "pc"}:
        return None
    return number * {"mm": 1.0, "cm": 10.0, "in": 25.4, "pt": 25.4 / 72, "pc": 25.4 / 6}[unit]


def _svg_source_info(raw_svg: str) -> tuple[float | None, float | None, list[dict[str, str]]]:
    """Read physical dimensions and element ancestry before reifying SVG transforms."""
    root = ET.fromstring(raw_svg)
    width_mm = _length_mm(root.get("width"))
    height_mm = _length_mm(root.get("height"))
    metadata: list[dict[str, str]] = []
    inkscape_label = "{http://www.inkscape.org/namespaces/inkscape}label"

    def walk(node: ET.Element, groups: list[ET.Element]) -> None:
        tag = node.tag.rsplit("}", 1)[-1]
        if tag in _SHAPES:
            labels = " ".join(
                str(g.get("id", "")) + " " + str(g.get(inkscape_label, "")) + " " + str(g.get("data-name", ""))
                for g in groups
            )
            operation = " ".join(str(g.get("data-operation", "")) for g in groups) + " " + str(node.get("data-operation", ""))
            semantic = (labels + " " + operation).lower()
            op_attr = operation.strip().lower()
            if "reference" in op_attr or "reference" in semantic or "guide" in semantic or "datum" in semantic:
                layer_id, role = "layer_reference", "reference"
            elif "engrav" in semantic or "etch" in semantic or "vcarve" in semantic:
                layer_id, role = "layer_engrave", "engrave_area"
            elif "cut" in semantic or "through" in semantic or "outer_profile" in semantic or "internal_opening" in semantic:
                layer_id, role = "layer_cut", "cut"
            else:
                layer_id, role = "layer_unassigned", "unassigned"
            metadata.append({
                "id": node.get("id", ""), "layer_id": layer_id, "role": role,
                "group_id": groups[-1].get("id", "") if groups else "",
            })
        next_groups = [*groups, node] if tag == "g" else groups
        for child in node:
            walk(child, next_groups)

    walk(root, [])
    return width_mm, height_mm, metadata


def _pt(p: svgelements.Point | None) -> tuple[float, float]:
    if p is None:
        return (0.0, 0.0)
    return (float(p.x), float(p.y))


def _dist(a: tuple[float, float], b: tuple[float, float]) -> float:
    return math.hypot(a[0] - b[0], a[1] - b[1])


def segments_to_d(subpaths: tuple[SubpathRecord, ...]) -> str:
    """Serialize normalized subpaths into an SVG path `d` attribute string."""
    parts: list[str] = []
    for sp in subpaths:
        if not sp.segments:
            continue
        sx, sy = sp.segments[0].start
        parts.append(f"M {sx:.3f} {sy:.3f}")
        for seg in sp.segments:
            ex, ey = seg.end
            if seg.kind == "line":
                parts.append(f"L {ex:.3f} {ey:.3f}")
            elif seg.kind == "quad" and seg.ctrl1 is not None:
                cx, cy = seg.ctrl1
                parts.append(f"Q {cx:.3f} {cy:.3f} {ex:.3f} {ey:.3f}")
            elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                c1x, c1y = seg.ctrl1
                c2x, c2y = seg.ctrl2
                parts.append(f"C {c1x:.3f} {c1y:.3f} {c2x:.3f} {c2y:.3f} {ex:.3f} {ey:.3f}")
        if sp.closed_explicitly:
            parts.append("Z")
    return " ".join(parts)


def parse_svg_to_records(raw_svg: str) -> tuple[list[PathRecord], VectorStats]:
    """Parse an SVG string using svgelements into normalized PathRecords and VectorStats."""
    width_mm, height_mm, metadata = _svg_source_info(raw_svg)
    # Absolute-size SVGs are reified directly into millimetre coordinates.
    # The default 96 ppi would otherwise multiply a 550 mm viewBox by 3.7795.
    svg = svgelements.SVG.parse(io.StringIO(raw_svg), reify=True, ppi=25.4 if width_mm or height_mm else 96.0)
    metadata_by_id = {entry["id"]: entry for entry in metadata if entry["id"]}
    path_records: list[PathRecord] = []

    total_contours = 0
    explicit_closed = 0
    coincident_closed = 0
    open_contours = 0
    total_segments = 0
    total_nodes = 0
    total_handles = 0

    idx = 0
    for elem in svg.elements():
        if not isinstance(elem, svgelements.Shape):
            continue
        if isinstance(elem, (svgelements.SVG, svgelements.Group)):
            continue

        path = elem if isinstance(elem, svgelements.Path) else svgelements.Path(elem)
        path.reify()

        subpaths: list[SubpathRecord] = []
        current_segs: list[PathSegment] = []
        subpath_start: tuple[float, float] | None = None
        last_pt: tuple[float, float] | None = None
        closed_explicitly = False

        def _flush_subpath() -> None:
            nonlocal current_segs, subpath_start, last_pt, closed_explicitly
            nonlocal total_contours, explicit_closed, coincident_closed, open_contours, total_segments, total_nodes
            if not current_segs or subpath_start is None or last_pt is None:
                current_segs = []
                subpath_start = None
                last_pt = None
                closed_explicitly = False
                return

            n_segs = len(current_segs)
            if closed_explicitly:
                closure: ContourClosure = "explicit_closed"
                explicit_closed += 1
                total_nodes += n_segs
            elif _dist(subpath_start, last_pt) <= COINCIDENT_EPSILON_PX:
                closure = "coincident_closed"
                coincident_closed += 1
                total_nodes += n_segs
            else:
                closure = "open"
                open_contours += 1
                total_nodes += n_segs + 1

            total_contours += 1
            total_segments += n_segs
            subpaths.append(
                SubpathRecord(
                    segments=tuple(current_segs),
                    closure=closure,
                    closed_explicitly=closed_explicitly,
                )
            )
            current_segs = []
            subpath_start = None
            last_pt = None
            closed_explicitly = False

        for seg in path:
            if isinstance(seg, svgelements.Move):
                _flush_subpath()
                subpath_start = _pt(seg.end)
                last_pt = subpath_start
            elif isinstance(seg, svgelements.Line):
                start = _pt(seg.start)
                end = _pt(seg.end)
                if subpath_start is None:
                    subpath_start = start
                current_segs.append(PathSegment(kind="line", start=start, end=end))
                last_pt = end
            elif isinstance(seg, svgelements.QuadraticBezier):
                start = _pt(seg.start)
                ctrl1 = _pt(seg.control)
                end = _pt(seg.end)
                if subpath_start is None:
                    subpath_start = start
                current_segs.append(
                    PathSegment(kind="quad", start=start, end=end, ctrl1=ctrl1)
                )
                total_handles += 1
                last_pt = end
            elif isinstance(seg, svgelements.CubicBezier):
                start = _pt(seg.start)
                ctrl1 = _pt(seg.control1)
                ctrl2 = _pt(seg.control2)
                end = _pt(seg.end)
                if subpath_start is None:
                    subpath_start = start
                current_segs.append(
                    PathSegment(
                        kind="cubic", start=start, end=end, ctrl1=ctrl1, ctrl2=ctrl2
                    )
                )
                total_handles += 2
                last_pt = end
            elif isinstance(seg, svgelements.Arc):
                for cubic in seg.as_cubic_curves():
                    start = _pt(cubic.start)
                    ctrl1 = _pt(cubic.control1)
                    ctrl2 = _pt(cubic.control2)
                    end = _pt(cubic.end)
                    if subpath_start is None:
                        subpath_start = start
                    current_segs.append(
                        PathSegment(
                            kind="cubic", start=start, end=end, ctrl1=ctrl1, ctrl2=ctrl2
                        )
                    )
                    total_handles += 2
                    last_pt = end
            elif isinstance(seg, svgelements.Close):
                if subpath_start is not None and last_pt is not None:
                    if _dist(last_pt, subpath_start) > COINCIDENT_EPSILON_PX:
                        current_segs.append(
                            PathSegment(kind="line", start=last_pt, end=subpath_start)
                        )
                        last_pt = subpath_start
                closed_explicitly = True
                _flush_subpath()

        _flush_subpath()

        if subpaths:
            idx += 1
            meta = metadata_by_id.get(elem.id or "") or (metadata[idx - 1] if idx <= len(metadata) else {})
            fill_val = elem.fill.hex if elem.fill is not None and elem.fill.value is not None else "none"
            stroke_val = (
                elem.stroke.hex
                if elem.stroke is not None and elem.stroke.value is not None
                else "none"
            )
            fill_rule = elem.values.get("fill-rule", "nonzero")
            sp_tuple = tuple(subpaths)
            path_records.append(
                PathRecord(
                    path_id=elem.id or f"path_{idx}",
                    subpaths=sp_tuple,
                    fill=fill_val,
                    stroke=stroke_val,
                    fill_rule=fill_rule,
                    d_normalized=segments_to_d(sp_tuple),
                    layer_id=meta.get("layer_id", "layer_unassigned"),
                    group_id=meta.get("group_id") or None,
                    geometry_kind=("area" if fill_val != "none" else "centerline" if stroke_val != "none" else "unknown"),
                )
            )

    stats = VectorStats(
        path_elements=len(path_records),
        subpath_contours=total_contours,
        explicit_closed=explicit_closed,
        coincident_closed=coincident_closed,
        open_contours=open_contours,
        segment_count=total_segments,
        node_count=total_nodes,
        control_handle_count=total_handles,
    )
    return path_records, stats


def _shift_pt(pt: tuple[float, float] | None, dx: float, dy: float) -> tuple[float, float] | None:
    if pt is None:
        return None
    return (pt[0] + dx, pt[1] + dy)


def normalize_paths_to_canvas(
    paths: list[PathRecord],
    padding_px: float = 20.0,
) -> tuple[list[PathRecord], int, int]:
    """Translate paths so artwork starts at (padding, padding) and compute tight canvas size."""
    xs: list[float] = []
    ys: list[float] = []
    for rec in paths:
        for sp in rec.subpaths:
            for seg in sp.segments:
                xs.extend((seg.start[0], seg.end[0]))
                ys.extend((seg.start[1], seg.end[1]))
                if seg.ctrl1 is not None:
                    xs.append(seg.ctrl1[0])
                    ys.append(seg.ctrl1[1])
                if seg.ctrl2 is not None:
                    xs.append(seg.ctrl2[0])
                    ys.append(seg.ctrl2[1])
    if not xs or not ys:
        return (paths, 1000, 1000)

    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    dx = padding_px - min_x
    dy = padding_px - min_y
    canvas_w = max(1, int(round((max_x - min_x) + 2.0 * padding_px)))
    canvas_h = max(1, int(round((max_y - min_y) + 2.0 * padding_px)))

    shifted: list[PathRecord] = []
    for rec in paths:
        new_sps: list[SubpathRecord] = []
        for sp in rec.subpaths:
            new_segs = tuple(
                PathSegment(
                    kind=s.kind,
                    start=(s.start[0] + dx, s.start[1] + dy),
                    end=(s.end[0] + dx, s.end[1] + dy),
                    ctrl1=_shift_pt(s.ctrl1, dx, dy),
                    ctrl2=_shift_pt(s.ctrl2, dx, dy),
                )
                for s in sp.segments
            )
            new_sps.append(
                SubpathRecord(
                    segments=new_segs,
                    closure=sp.closure,
                    closed_explicitly=sp.closed_explicitly,
                )
            )
        sp_tuple = tuple(new_sps)
        shifted.append(
            PathRecord(
                path_id=rec.path_id,
                subpaths=sp_tuple,
                fill=rec.fill,
                stroke=rec.stroke,
                fill_rule=rec.fill_rule,
                d_normalized=segments_to_d(sp_tuple),
                layer_id=rec.layer_id,
                group_id=rec.group_id,
                geometry_kind=rec.geometry_kind,
            )
        )
    return (shifted, canvas_w, canvas_h)


def load_svg_file(svg_path: Path, default_width_mm: float = 300.0) -> VectorDocument:
    """Load an SVG without fitting, centering, or changing its physical geometry."""
    raw_svg = svg_path.read_text(encoding="utf-8")
    width_mm, height_mm, _ = _svg_source_info(raw_svg)
    physical_units = width_mm is not None or height_mm is not None
    svg = svgelements.SVG.parse(io.StringIO(raw_svg), reify=True, ppi=25.4 if physical_units else 96.0)
    paths, stats = parse_svg_to_records(raw_svg)
    canvas_w = max(1, int(round(float(svg.width or 1000.0))))
    canvas_h = max(1, int(round(float(svg.height or 1000.0))))
    source_width_mm = width_mm or default_width_mm
    if height_mm is None and svg.width and svg.height:
        height_mm = source_width_mm * float(svg.height) / float(svg.width)
    roles = {
        "layer_cut": ("Through cuts", "cut", "#1f2937"),
        "layer_engrave": ("Engraving areas", "engrave_area", "#2563eb"),
        "layer_reference": ("Reference", "reference", "#64748b"),
        "layer_unassigned": ("Unassigned", "unassigned", "#d97706"),
    }
    layer_ids = list(dict.fromkeys(path.layer_id for path in paths))
    layers = [LayerRecord(layer_id=lid, name=roles[lid][0], operation_role=roles[lid][1], color=roles[lid][2]) for lid in layer_ids]

    return VectorDocument(
        canvas_width_px=canvas_w,
        canvas_height_px=canvas_h,
        physical_width_mm=source_width_mm,
        physical_height_mm_override=height_mm if physical_units else None,
        mm_per_px_override=1.0 if physical_units else None,
        raw_svg=raw_svg,
        paths=paths,
        layers=layers,
        stats=stats,
        engine_name="svg-import",
        engine_version="",
        project_name=svg_path.stem,
    )

