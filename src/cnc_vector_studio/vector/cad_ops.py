"""Aspire-Style 2D Vector CAD Operations (Pure NumPy + OpenCV — Zero Extra Dependencies).

Provides:
- Offset Curves (Outward +, Inward −) in physical mm on any closed PathRecord
- Boolean Operations on closed PathRecords: Weld (Union), Subtract (A − B), Intersect (A ∩ B)
- Vector Validator: detects open contours, zero-length/degenerate spans, duplicate/overlapping paths,
  and tiny uncarvable fragments (< min_feature_mm).
"""
from __future__ import annotations

import uuid
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.domain.models import ContourClosure, PathRecord, PathSegment, SubpathRecord


def _sample_path_polylines_px(pr: PathRecord) -> list[np.ndarray]:
    """Sample all subpaths of a PathRecord into float32 (N, 2) pixel polylines."""
    polys: list[np.ndarray] = []
    for sp in getattr(pr, "subpaths", ()) or ():
        pts: list[tuple[float, float]] = []
        for seg in getattr(sp, "segments", ()) or ():
            st = getattr(seg, "start", None)
            en = getattr(seg, "end", None)
            if st is None or en is None:
                continue
            x0, y0 = float(st[0]), float(st[1])
            x3, y3 = float(en[0]), float(en[1])
            if not pts:
                pts.append((x0, y0))
            c1 = getattr(seg, "ctrl1", None)
            c2 = getattr(seg, "ctrl2", None)
            if c1 is not None and c2 is not None:
                x1, y1, x2, y2 = float(c1[0]), float(c1[1]), float(c2[0]), float(c2[1])
                for k in range(1, 7):
                    t = k / 6.0
                    mt = 1.0 - t
                    pts.append((
                        mt**3 * x0 + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3,
                        mt**3 * y0 + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3,
                    ))
            elif c1 is not None:
                x1, y1 = float(c1[0]), float(c1[1])
                for k in range(1, 5):
                    t = k / 4.0
                    mt = 1.0 - t
                    pts.append((
                        mt**2 * x0 + 2 * mt * t * x1 + t**2 * x3,
                        mt**2 * y0 + 2 * mt * t * y1 + t**2 * y3,
                    ))
            else:
                pts.append((x3, y3))
        if len(pts) >= 3:
            polys.append(np.array(pts, dtype=np.float32))
    return polys


def _contours_to_path_record(
    contours: list[np.ndarray],
    *,
    layer_id: str = "layer_main",
    geometry_kind: str = "cad_op",
    scale_back: float = 1.0,
    ox: float = 0.0,
    oy: float = 0.0,
) -> PathRecord | None:
    subpaths: list[SubpathRecord] = []
    d_parts: list[str] = []
    for cnt in contours:
        if len(cnt) < 3:
            continue
        peri = float(cv2.arcLength(cnt, True))
        approx = cv2.approxPolyDP(cnt, max(0.35, peri * 0.0018), True)
        if len(approx) < 3:
            continue
        pts = [(float(pt[0][0]) / scale_back + ox, float(pt[0][1]) / scale_back + oy) for pt in approx]
        segs: list[PathSegment] = []
        n = len(pts)
        for i in range(n):
            segs.append(PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % n]))
        subpaths.append(SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True))
        d_parts.append("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z")
    if not subpaths:
        return None
    return PathRecord(
        path_id=f"cad_{uuid.uuid4().hex[:8]}",
        subpaths=tuple(subpaths),
        fill="none",
        stroke="#0284c7",
        d_normalized=" ".join(d_parts),
        layer_id=layer_id,
        geometry_kind=geometry_kind,
    )


def offset_path_mm(
    pr: PathRecord,
    offset_mm: float,
    mm_per_px: float,
) -> PathRecord | None:
    """Create an outward (+mm) or inward (-mm) offset curve of a closed PathRecord."""
    polys = _sample_path_polylines_px(pr)
    if not polys or abs(offset_mm) < 1e-4 or mm_per_px <= 1e-6:
        return None
    all_pts = np.vstack(polys)
    off_px = abs(float(offset_mm)) / float(mm_per_px)
    pad = off_px + 8.0
    x0, y0 = float(all_pts[:, 0].min()) - pad, float(all_pts[:, 1].min()) - pad
    x1, y1 = float(all_pts[:, 0].max()) + pad, float(all_pts[:, 1].max()) + pad
    w_px, h_px = max(4.0, x1 - x0), max(4.0, y1 - y0)

    # High-res raster space (up to 1600 px) for crisp sub-millimeter offset curves
    sc = min(4.0, 1600.0 / max(w_px, h_px))
    gw, gh = max(16, int(np.ceil(w_px * sc))), max(16, int(np.ceil(h_px * sc)))
    mask = np.zeros((gh, gw), dtype=np.uint8)
    for poly in polys:
        ip = np.round((poly - np.array([x0, y0], dtype=np.float32)) * sc).astype(np.int32)
        cv2.fillPoly(mask, [ip], 255)

    r_grid = max(1, int(round(off_px * sc)))
    k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r_grid * 2 + 1, r_grid * 2 + 1))
    res = cv2.dilate(mask, k) if offset_mm > 0 else cv2.erode(mask, k)
    cnts, _ = cv2.findContours(res, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    return _contours_to_path_record(cnts, layer_id=pr.layer_id, geometry_kind="offset", scale_back=sc, ox=x0, oy=y0)


def boolean_paths_op(
    paths: list[PathRecord],
    op: str,
) -> PathRecord | None:
    """Boolean operation on 2+ closed PathRecords: 'weld' (Union), 'subtract' (First - Rest), 'intersect' (All)."""
    if len(paths) < 2:
        return None
    groups = [_sample_path_polylines_px(p) for p in paths]
    if any(not g for g in groups):
        return None
    all_pts = np.vstack([pt for g in groups for pt in g])
    pad = 8.0
    x0, y0 = float(all_pts[:, 0].min()) - pad, float(all_pts[:, 1].min()) - pad
    x1, y1 = float(all_pts[:, 0].max()) + pad, float(all_pts[:, 1].max()) + pad
    w_px, h_px = max(4.0, x1 - x0), max(4.0, y1 - y0)

    sc = min(4.0, 1600.0 / max(w_px, h_px))
    gw, gh = max(16, int(np.ceil(w_px * sc))), max(16, int(np.ceil(h_px * sc)))

    masks: list[np.ndarray] = []
    for g in groups:
        m = np.zeros((gh, gw), dtype=np.uint8)
        for poly in g:
            ip = np.round((poly - np.array([x0, y0], dtype=np.float32)) * sc).astype(np.int32)
            cv2.fillPoly(m, [ip], 255)
        masks.append(m)

    op_l = op.lower()
    acc = masks[0].copy()
    for nxt in masks[1:]:
        if op_l == "subtract":
            acc = cv2.bitwise_and(acc, cv2.bitwise_not(nxt))
        elif op_l == "intersect":
            acc = cv2.bitwise_and(acc, nxt)
        else:  # "weld"
            acc = cv2.bitwise_or(acc, nxt)

    cnts, _ = cv2.findContours(acc, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    return _contours_to_path_record(cnts, layer_id=paths[0].layer_id, geometry_kind=f"bool_{op_l}", scale_back=sc, ox=x0, oy=y0)


def validate_vectors(paths: list[PathRecord], mm_per_px: float, *, min_feature_mm: float = 1.0) -> dict[str, Any]:
    """Aspire-style Vector Validator: finds open contours, zero-length spans, tiny fragments, and duplicates."""
    open_contours = 0
    zero_spans = 0
    tiny_contours = 0
    seen_bboxes: set[tuple[int, int, int, int]] = set()
    duplicate_contours = 0

    for pr in paths:
        for sp in getattr(pr, "subpaths", ()) or ():
            if not getattr(sp, "closed_explicitly", True) and getattr(sp, "closure", None) == "open":
                open_contours += 1
            segs = getattr(sp, "segments", ()) or ()
            pts: list[tuple[float, float]] = []
            for seg in segs:
                st, en = getattr(seg, "start", None), getattr(seg, "end", None)
                if st is None or en is None:
                    continue
                if np.hypot(float(en[0]) - float(st[0]), float(en[1]) - float(st[1])) * mm_per_px < 0.01:
                    zero_spans += 1
                pts.append((float(st[0]), float(st[1])))
            if len(pts) >= 2:
                arr = np.array(pts, dtype=np.float32)
                bw = float(arr[:, 0].max() - arr[:, 0].min()) * mm_per_px
                bh = float(arr[:, 1].max() - arr[:, 1].min()) * mm_per_px
                if max(bw, bh) < float(min_feature_mm):
                    tiny_contours += 1
                key = (
                    int(round(float(arr[:, 0].min()) * 2)),
                    int(round(float(arr[:, 1].min()) * 2)),
                    int(round(float(arr[:, 0].max()) * 2)),
                    int(round(float(arr[:, 1].max()) * 2)),
                )
                if key in seen_bboxes:
                    duplicate_contours += 1
                else:
                    seen_bboxes.add(key)

    issues = open_contours + zero_spans + tiny_contours + duplicate_contours
    return {
        "passed": issues == 0,
        "total_paths": len(paths),
        "open_contours": open_contours,
        "zero_length_spans": zero_spans,
        "tiny_fragments": tiny_contours,
        "duplicate_contours": duplicate_contours,
        "summary": (
            f"PASS — {len(paths)} vector(s) clean (0 open, 0 zero-spans, 0 duplicates)."
            if issues == 0
            else f"{issues} finding(s): {open_contours} open, {zero_spans} zero-spans, {tiny_contours} tiny (<{min_feature_mm}mm), {duplicate_contours} duplicate."
        ),
    }


def _transform_path_record(
    pr: PathRecord,
    fn,
    *,
    geometry_kind: str = "cad_transform",
) -> PathRecord:
    """Apply a point transform fn(x, y) -> (nx, ny) to every segment endpoint & control point."""
    new_sps: list[SubpathRecord] = []
    d_parts: list[str] = []
    for sp in getattr(pr, "subpaths", ()) or ():
        segs: list[PathSegment] = []
        pts_d: list[tuple[float, float]] = []
        for seg in getattr(sp, "segments", ()) or ():
            st = fn(float(seg.start[0]), float(seg.start[1]))
            en = fn(float(seg.end[0]), float(seg.end[1]))
            c1 = fn(float(seg.ctrl1[0]), float(seg.ctrl1[1])) if seg.ctrl1 is not None else None
            c2 = fn(float(seg.ctrl2[0]), float(seg.ctrl2[1])) if seg.ctrl2 is not None else None
            segs.append(PathSegment(kind=seg.kind, start=st, end=en, ctrl1=c1, ctrl2=c2))
            if not pts_d:
                pts_d.append(st)
            pts_d.append(en)
        if segs:
            new_sps.append(
                SubpathRecord(
                    segments=tuple(segs),
                    closure=sp.closure,
                    closed_explicitly=sp.closed_explicitly,
                )
            )
            d_parts.append("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts_d) + (" Z" if sp.closed_explicitly else ""))
    return PathRecord(
        path_id=f"cad_{uuid.uuid4().hex[:8]}",
        subpaths=tuple(new_sps),
        fill=pr.fill,
        stroke=pr.stroke,
        d_normalized=" ".join(d_parts),
        layer_id=pr.layer_id,
        geometry_kind=geometry_kind,
        text_meta=dict(pr.text_meta) if getattr(pr, "text_meta", None) else None,
    )


def _path_bbox_px(pr: PathRecord) -> tuple[float, float, float, float]:
    polys = _sample_path_polylines_px(pr)
    if not polys:
        return (0.0, 0.0, 0.0, 0.0)
    arr = np.vstack(polys)
    return float(arr[:, 0].min()), float(arr[:, 1].min()), float(arr[:, 0].max()), float(arr[:, 1].max())


def mirror_path_record(
    pr: PathRecord,
    axis: str = "h",
    pivot_px: tuple[float, float] | None = None,
) -> PathRecord:
    """Mirror a PathRecord horizontally ('h') or vertically ('v') around its own center or a pivot."""
    x0, y0, x1, y1 = _path_bbox_px(pr)
    cx = pivot_px[0] if pivot_px is not None else 0.5 * (x0 + x1)
    cy = pivot_px[1] if pivot_px is not None else 0.5 * (y0 + y1)
    if axis.lower().startswith("v"):
        return _transform_path_record(pr, lambda x, y: (x, 2.0 * cy - y), geometry_kind="mirror_v")
    return _transform_path_record(pr, lambda x, y: (2.0 * cx - x, y), geometry_kind="mirror_h")


def array_linear_paths(
    paths: list[PathRecord],
    *,
    rows: int,
    cols: int,
    dx_mm: float,
    dy_mm: float,
    mm_per_px: float,
) -> list[PathRecord]:
    """Create a Linear Grid Array of copies (excluding the original 0,0 cell)."""
    if not paths or (rows <= 1 and cols <= 1) or mm_per_px <= 1e-6:
        return []
    dx_px = float(dx_mm) / float(mm_per_px)
    dy_px = float(dy_mm) / float(mm_per_px)
    created: list[PathRecord] = []
    for r in range(max(1, int(rows))):
        for c in range(max(1, int(cols))):
            if r == 0 and c == 0:
                continue
            ox, oy = c * dx_px, r * dy_px
            for pr in paths:
                created.append(_transform_path_record(pr, lambda x, y, _ox=ox, _oy=oy: (x + _ox, y + _oy), geometry_kind="array_linear"))
    return created


def array_circular_paths(
    paths: list[PathRecord],
    *,
    count: int,
    center_px: tuple[float, float],
    rotate_items: bool = True,
) -> list[PathRecord]:
    """Create a Circular Array of `count - 1` rotated/orbiting copies around `center_px`."""
    if not paths or count < 2:
        return []
    cx, cy = float(center_px[0]), float(center_px[1])
    created: list[PathRecord] = []
    for k in range(1, int(count)):
        ang = 2.0 * np.pi * k / float(count)
        ca, sa = float(np.cos(ang)), float(np.sin(ang))
        for pr in paths:
            if rotate_items:
                created.append(
                    _transform_path_record(
                        pr,
                        lambda x, y, _ca=ca, _sa=sa: (
                            cx + (x - cx) * _ca - (y - cy) * _sa,
                            cy + (x - cx) * _sa + (y - cy) * _ca,
                        ),
                        geometry_kind="array_circular",
                    )
                )
            else:
                x0, y0, x1, y1 = _path_bbox_px(pr)
                pcx, pcy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
                ncx = cx + (pcx - cx) * ca - (pcy - cy) * sa
                ncy = cy + (pcx - cx) * sa + (pcy - cy) * ca
                ox, oy = ncx - pcx, ncy - pcy
                created.append(
                    _transform_path_record(
                        pr,
                        lambda x, y, _ox=ox, _oy=oy: (x + _ox, y + _oy),
                        geometry_kind="array_circular",
                    )
                )
    return created


def create_text_path_record(
    text: str,
    *,
    center_mm: tuple[float, float],
    height_mm: float,
    mm_per_px: float,
    font_family: str = "",
    bold: bool = False,
    italic: bool = False,
    align: str = "center",
    letter_spacing_pct: float = 0.0,
    line_spacing_pct: float = 125.0,
    layer_id: str = "layer_cut",
    fill: str = "#0f172a",
    stroke: str = "#0284c7",
) -> PathRecord | None:
    """Convert any single- or multi-line Unicode string (Latin, Ethiopic/Ge'ez, etc.) into an editable CNC vector text PathRecord."""
    from PySide6.QtGui import QFont, QFontMetricsF, QPainterPath

    raw = (text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = [ln for ln in raw.split("\n")]
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if not lines or not any(ln.strip() for ln in lines) or height_mm <= 0.5 or mm_per_px <= 1e-6:
        return None

    align_norm = (align or "center").strip().lower()
    if align_norm not in ("left", "center", "right"):
        align_norm = "center"

    font = QFont(font_family) if font_family else QFont()
    font.setPointSizeF(72.0)
    font.setBold(bool(bold))
    font.setItalic(bool(italic))
    if abs(float(letter_spacing_pct)) > 0.1:
        font.setLetterSpacing(QFont.SpacingType.PercentageSpacing, max(50.0, 100.0 + float(letter_spacing_pct)))

    fm = QFontMetricsF(font)
    line_step = max(24.0, float(fm.height()) * max(0.6, float(line_spacing_pct) / 100.0))

    line_paths: list[tuple[QPainterPath, float]] = []
    max_w = 0.0
    for ln in lines:
        p_ln = QPainterPath()
        if ln.strip():
            p_ln.addText(0.0, 0.0, font, ln)
        br_ln = p_ln.boundingRect()
        w_ln = float(br_ln.width())
        max_w = max(max_w, w_ln)
        line_paths.append((p_ln, w_ln))

    pp = QPainterPath()
    for idx_ln, (p_ln, w_ln) in enumerate(line_paths):
        if p_ln.isEmpty():
            continue
        br_ln = p_ln.boundingRect()
        if align_norm == "left":
            dx = -float(br_ln.left())
        elif align_norm == "right":
            dx = max_w - float(br_ln.right())
        else:
            dx = (max_w - w_ln) * 0.5 - float(br_ln.left())
        dy = idx_ln * line_step
        p_ln.translate(dx, dy)
        pp.addPath(p_ln)

    br = pp.boundingRect()
    if br.width() < 1e-3 or br.height() < 1e-3:
        return None

    # Height_mm is per-line cap height when multi-line, or total height for single line
    if len(lines) == 1:
        ref_h = float(br.height())
    else:
        single_ref = max(float(fm.ascent()) * 0.72, 1.0)
        ref_h = single_ref
    target_h_px = float(height_mm) / float(mm_per_px)
    scale = target_h_px / max(1e-3, ref_h)
    cx_px = float(center_mm[0]) / float(mm_per_px)
    cy_px = float(center_mm[1]) / float(mm_per_px)
    b_cx = float(br.left() + br.width() * 0.5)
    b_cy = float(br.top() + br.height() * 0.5)

    subpaths: list[SubpathRecord] = []
    d_parts: list[str] = []
    for qpoly in pp.toSubpathPolygons():
        if qpoly.count() < 3:
            continue
        pts = [
            ((float(qpoly.at(i).x()) - b_cx) * scale + cx_px, (float(qpoly.at(i).y()) - b_cy) * scale + cy_px)
            for i in range(qpoly.count())
        ]
        if len(pts) >= 2 and np.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-3:
            pts.pop()
        if len(pts) < 3:
            continue
        n = len(pts)
        segs = [PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % n]) for i in range(n)]
        subpaths.append(SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True))
        d_parts.append("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z")
    if not subpaths:
        return None
    return PathRecord(
        path_id=f"txt_{uuid.uuid4().hex[:8]}",
        subpaths=tuple(subpaths),
        fill=fill,
        stroke=stroke,
        d_normalized=" ".join(d_parts),
        layer_id=layer_id,
        geometry_kind="vector_text",
        text_meta={
            "text": "\n".join(lines),
            "font_family": font.family(),
            "height_mm": round(float(height_mm), 2),
            "bold": bool(bold),
            "italic": bool(italic),
            "align": align_norm,
            "letter_spacing_pct": round(float(letter_spacing_pct), 1),
            "line_spacing_pct": round(float(line_spacing_pct), 1),
        },
    )


def convert_text_to_vectors(pr: PathRecord) -> PathRecord:
    """Convert an Editable Text PathRecord into plain vector curves (clears text_meta)."""
    from dataclasses import replace as _dc_replace
    return _dc_replace(pr, text_meta=None, geometry_kind="vector_curves")


def _combined_bbox_px(paths: list[PathRecord]) -> tuple[float, float, float, float]:
    boxes = [_path_bbox_px(p) for p in paths]
    if not boxes:
        return (0.0, 0.0, 0.0, 0.0)
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def resize_paths_mm(
    paths: list[PathRecord],
    *,
    target_w_mm: float,
    target_h_mm: float,
    mm_per_px: float,
    keep_aspect: bool = True,
) -> list[PathRecord]:
    """Scale selected PathRecord(s) around their combined center to exact physical W x H mm."""
    if not paths or mm_per_px <= 1e-6:
        return []
    x0, y0, x1, y1 = _combined_bbox_px(paths)
    cur_w = max(1e-3, x1 - x0)
    cur_h = max(1e-3, y1 - y0)
    cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)

    sx = (float(target_w_mm) / float(mm_per_px)) / cur_w
    sy = (float(target_h_mm) / float(mm_per_px)) / cur_h
    if keep_aspect:
        s = sx if abs(sx - 1.0) >= abs(sy - 1.0) else sy
        sx = sy = max(1e-3, s)
    else:
        sx = max(1e-3, sx)
        sy = max(1e-3, sy)

    return [
        _transform_path_record(
            p,
            lambda x, y, _cx=cx, _cy=cy, _sx=sx, _sy=sy: (_cx + (x - _cx) * _sx, _cy + (y - _cy) * _sy),
            geometry_kind=p.geometry_kind or "resized",
        )
        for p in paths
    ]


def align_paths_mm(
    paths: list[PathRecord],
    mode: str,
    *,
    canvas_w_mm: float,
    canvas_h_mm: float,
    mm_per_px: float,
    ref_path: PathRecord | None = None,
) -> list[PathRecord]:
    """Align selected PathRecord(s) to Job Canvas (or to `ref_path` when provided).
    Modes: 'center_job', 'left', 'right', 'top', 'bottom', 'center_h', 'center_v'.
    """
    if not paths or mm_per_px <= 1e-6:
        return []
    if ref_path is not None:
        rx0, ry0, rx1, ry1 = _path_bbox_px(ref_path)
    else:
        rx0, ry0 = 0.0, 0.0
        rx1, ry1 = float(canvas_w_mm) / float(mm_per_px), float(canvas_h_mm) / float(mm_per_px)
    rcx, rcy = 0.5 * (rx0 + rx1), 0.5 * (ry0 + ry1)

    m = mode.lower()
    out: list[PathRecord] = []
    if m == "center_job" and len(paths) > 1 and ref_path is None:
        # Move entire selection as a rigid group to job center
        bx0, by0, bx1, by1 = _combined_bbox_px(paths)
        dx = rcx - 0.5 * (bx0 + bx1)
        dy = rcy - 0.5 * (by0 + by1)
        for p in paths:
            out.append(_transform_path_record(p, lambda x, y, _dx=dx, _dy=dy: (x + _dx, y + _dy), geometry_kind=p.geometry_kind or "aligned"))
        return out

    for p in paths:
        px0, py0, px1, py1 = _path_bbox_px(p)
        pcx, pcy = 0.5 * (px0 + px1), 0.5 * (py0 + py1)
        dx, dy = 0.0, 0.0
        if m == "center_job":
            dx, dy = rcx - pcx, rcy - pcy
        elif m == "left":
            dx = rx0 - px0
        elif m == "right":
            dx = rx1 - px1
        elif m == "top":
            dy = ry0 - py0
        elif m == "bottom":
            dy = ry1 - py1
        elif m == "center_h":
            dx = rcx - pcx
        elif m == "center_v":
            dy = rcy - pcy
        out.append(_transform_path_record(p, lambda x, y, _dx=dx, _dy=dy: (x + _dx, y + _dy), geometry_kind=p.geometry_kind or "aligned"))
    return out


def nudge_paths_mm(
    paths: list[PathRecord],
    dx_mm: float,
    dy_mm: float,
    mm_per_px: float,
) -> list[PathRecord]:
    """Translate selected PathRecord(s) by (dx_mm, dy_mm)."""
    if not paths or mm_per_px <= 1e-6:
        return []
    dx = float(dx_mm) / float(mm_per_px)
    dy = float(dy_mm) / float(mm_per_px)
    return [
        _transform_path_record(p, lambda x, y, _dx=dx, _dy=dy: (x + _dx, y + _dy), geometry_kind=p.geometry_kind or "nudged")
        for p in paths
    ]


def duplicate_paths_mm(
    paths: list[PathRecord],
    offset_mm: float,
    mm_per_px: float,
) -> list[PathRecord]:
    """Duplicate selected PathRecord(s) with a clean slight offset."""
    return nudge_paths_mm(paths, offset_mm, offset_mm, mm_per_px)


def scale_paths_from_anchor_px(
    paths: list[PathRecord],
    anchor_px: tuple[float, float],
    sx: float,
    sy: float,
) -> list[PathRecord]:
    """Scale PathRecord(s) around an explicit pixel anchor (used by interactive 8-handle 2D resizing)."""
    if not paths:
        return []
    ax, ay = float(anchor_px[0]), float(anchor_px[1])
    fsx = float(sx) if abs(sx) > 0.02 else (0.02 if sx >= 0 else -0.02)
    fsy = float(sy) if abs(sy) > 0.02 else (0.02 if sy >= 0 else -0.02)
    return [
        _transform_path_record(
            p,
            lambda x, y, _ax=ax, _ay=ay, _sx=fsx, _sy=fsy: (_ax + (x - _ax) * _sx, _ay + (y - _ay) * _sy),
            geometry_kind=p.geometry_kind or "scaled",
        )
        for p in paths
    ]


def rotate_paths_deg(
    paths: list[PathRecord],
    angle_deg: float,
    center_px: tuple[float, float] | None = None,
) -> list[PathRecord]:
    """Rotate PathRecord(s) by `angle_deg` around `center_px` (or their combined bbox center)."""
    if not paths or abs(angle_deg) < 1e-4:
        return list(paths)
    if center_px is None:
        x0, y0, x1, y1 = _combined_bbox_px(paths)
        cx, cy = 0.5 * (x0 + x1), 0.5 * (y0 + y1)
    else:
        cx, cy = float(center_px[0]), float(center_px[1])
    rad = float(np.radians(angle_deg))
    ca, sa = float(np.cos(rad)), float(np.sin(rad))
    return [
        _transform_path_record(
            p,
            lambda x, y, _cx=cx, _cy=cy, _ca=ca, _sa=sa: (
                _cx + (x - _cx) * _ca - (y - _cy) * _sa,
                _cy + (x - _cx) * _sa + (y - _cy) * _ca,
            ),
            geometry_kind=p.geometry_kind or "rotated",
        )
        for p in paths
    ]


def fillet_path_corners_mm(
    pr: PathRecord,
    radius_mm: float,
    mm_per_px: float,
    *,
    kind: str = "round",
) -> PathRecord | None:
    """Apply Round, Dog-Bone, or T-Bone corner fillets (radius_mm) to polygonal corners of a closed PathRecord."""
    r_px = abs(float(radius_mm)) / max(1e-6, float(mm_per_px))
    if r_px < 0.5:
        return None
    polys = _sample_path_polylines_px(pr)
    if not polys:
        return None

    k_l = kind.lower()
    subpaths: list[SubpathRecord] = []
    d_parts: list[str] = []

    for poly in polys:
        # Simplify nearly-collinear points so we fillet true geometric corners
        pts_raw = [(float(p[0]), float(p[1])) for p in poly]
        if len(pts_raw) >= 2 and np.hypot(pts_raw[0][0] - pts_raw[-1][0], pts_raw[0][1] - pts_raw[-1][1]) < 1e-2:
            pts_raw.pop()
        if len(pts_raw) < 3:
            continue
        n = len(pts_raw)
        new_pts: list[tuple[float, float]] = []
        for i in range(n):
            p_prev = np.array(pts_raw[(i - 1) % n], dtype=np.float64)
            p_curr = np.array(pts_raw[i], dtype=np.float64)
            p_next = np.array(pts_raw[(i + 1) % n], dtype=np.float64)
            v1 = p_prev - p_curr
            v2 = p_next - p_curr
            l1, l2 = float(np.linalg.norm(v1)), float(np.linalg.norm(v2))
            if l1 < 1e-3 or l2 < 1e-3:
                new_pts.append((float(p_curr[0]), float(p_curr[1])))
                continue
            u1, u2 = v1 / l1, v2 / l2
            dot = float(np.clip(np.dot(u1, u2), -0.999, 0.999))
            ang = float(np.arccos(dot))
            # Only fillet distinct corners (< 165 deg)
            if ang > np.radians(165.0) or ang < np.radians(10.0):
                new_pts.append((float(p_curr[0]), float(p_curr[1])))
                continue

            if k_l == "dog_bone":
                # Dog-bone circular relief pocket centered along the outward corner bisector
                bis = u1 + u2
                bn = float(np.linalg.norm(bis))
                if bn < 1e-4:
                    new_pts.append((float(p_curr[0]), float(p_curr[1])))
                    continue
                bis /= bn
                # Center shifted inward by r_px along bisector; relief notch extends out past corner by r_px
                c_db = p_curr - bis * (r_px * 0.45)
                a_start = float(np.arctan2(u1[1], u1[0]))
                a_end = float(np.arctan2(u2[1], u2[0]))
                # Sample 7-point circular relief notch
                t_cut = min(r_px * 0.85, l1 * 0.35, l2 * 0.35)
                p_a = p_curr + u1 * t_cut
                p_b = p_curr + u2 * t_cut
                mid = c_db - bis * (r_px * 0.65)
                new_pts.append((float(p_a[0]), float(p_a[1])))
                for t in np.linspace(0.15, 0.85, 5):
                    # Smooth quadratic relief bulge past corner
                    q = (1 - t) ** 2 * p_a + 2 * (1 - t) * t * mid + t ** 2 * p_b
                    new_pts.append((float(q[0]), float(q[1])))
                new_pts.append((float(p_b[0]), float(p_b[1])))
            elif k_l == "t_bone":
                # T-bone relief pocket offset along the first edge u1
                t_cut = min(r_px * 0.9, l1 * 0.35, l2 * 0.35)
                p_a = p_curr + u1 * t_cut
                p_b = p_curr + u2 * t_cut
                bulge = p_curr - u1 * (r_px * 0.95) + u2 * (r_px * 0.25)
                new_pts.append((float(p_a[0]), float(p_a[1])))
                for t in np.linspace(0.2, 0.8, 5):
                    q = (1 - t) ** 2 * p_a + 2 * (1 - t) * t * bulge + t ** 2 * p_b
                    new_pts.append((float(q[0]), float(q[1])))
                new_pts.append((float(p_b[0]), float(p_b[1])))
            else:
                # Standard smooth circular corner fillet
                tan_half = float(np.tan(ang * 0.5))
                dist_t = min(r_px / max(1e-3, tan_half), l1 * 0.45, l2 * 0.45)
                r_eff = dist_t * tan_half
                p_a = p_curr + u1 * dist_t
                p_b = p_curr + u2 * dist_t
                bis = u1 + u2
                bn = float(np.linalg.norm(bis))
                if bn < 1e-4 or r_eff < 0.2:
                    new_pts.append((float(p_curr[0]), float(p_curr[1])))
                    continue
                bis /= bn
                center = p_curr + bis * (r_eff / max(1e-3, float(np.sin(ang * 0.5))))
                a0 = float(np.arctan2(p_a[1] - center[1], p_a[0] - center[0]))
                a1 = float(np.arctan2(p_b[1] - center[1], p_b[0] - center[0]))
                da = a1 - a0
                while da > np.pi:
                    da -= 2.0 * np.pi
                while da < -np.pi:
                    da += 2.0 * np.pi
                for k_s in range(7):
                    th = a0 + da * (k_s / 6.0)
                    new_pts.append((float(center[0] + r_eff * np.cos(th)), float(center[1] + r_eff * np.sin(th))))

        if len(new_pts) < 3:
            continue
        m_n = len(new_pts)
        segs = [PathSegment(kind="line", start=new_pts[j], end=new_pts[(j + 1) % m_n]) for j in range(m_n)]
        subpaths.append(SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True))
        d_parts.append("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in new_pts) + " Z")

    if not subpaths:
        return None
    return PathRecord(
        path_id=f"fil_{uuid.uuid4().hex[:8]}",
        subpaths=tuple(subpaths),
        fill=pr.fill,
        stroke=pr.stroke,
        d_normalized=" ".join(d_parts),
        layer_id=pr.layer_id,
        geometry_kind=f"fillet_{k_l}",
    )


def create_star_path_record(
    cx_mm: float,
    cy_mm: float,
    outer_r_mm: float,
    *,
    points: int = 5,
    inner_pct: float = 42.0,
    mm_per_px: float = 1.0,
    layer_id: str = "layer_cut",
) -> PathRecord:
    """Create a closed Star PathRecord with `points` outer tips and `inner_pct`% inner radius."""
    n_pts = max(3, min(24, int(points)))
    ro = max(1.0, float(outer_r_mm)) / max(1e-6, float(mm_per_px))
    ri = ro * float(np.clip(inner_pct, 15.0, 90.0)) / 100.0
    cx = float(cx_mm) / max(1e-6, float(mm_per_px))
    cy = float(cy_mm) / max(1e-6, float(mm_per_px))
    verts: list[tuple[float, float]] = []
    for i in range(n_pts * 2):
        r = ro if (i % 2 == 0) else ri
        ang = -0.5 * np.pi + (np.pi * i / float(n_pts))
        verts.append((float(cx + r * np.cos(ang)), float(cy + r * np.sin(ang))))
    n = len(verts)
    segs = [PathSegment(kind="line", start=verts[i], end=verts[(i + 1) % n]) for i in range(n)]
    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in verts) + " Z"
    return PathRecord(
        path_id=f"star_{uuid.uuid4().hex[:8]}",
        subpaths=(sp,),
        fill="none",
        stroke="#0284c7",
        d_normalized=d_str,
        layer_id=layer_id,
        geometry_kind="star",
    )


def create_polygon_path_record(
    cx_mm: float,
    cy_mm: float,
    radius_mm: float,
    *,
    sides: int = 6,
    mm_per_px: float = 1.0,
    layer_id: str = "layer_cut",
) -> PathRecord:
    """Create a closed regular Polygon PathRecord (3=triangle, 5=pentagon, 6=hexagon, 8=octagon, etc.)."""
    n_s = max(3, min(24, int(sides)))
    r = max(1.0, float(radius_mm)) / max(1e-6, float(mm_per_px))
    cx = float(cx_mm) / max(1e-6, float(mm_per_px))
    cy = float(cy_mm) / max(1e-6, float(mm_per_px))
    verts = [
        (float(cx + r * np.cos(-0.5 * np.pi + 2.0 * np.pi * i / float(n_s))),
         float(cy + r * np.sin(-0.5 * np.pi + 2.0 * np.pi * i / float(n_s))))
        for i in range(n_s)
    ]
    segs = [PathSegment(kind="line", start=verts[i], end=verts[(i + 1) % n_s]) for i in range(n_s)]
    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in verts) + " Z"
    return PathRecord(
        path_id=f"poly_{uuid.uuid4().hex[:8]}",
        subpaths=(sp,),
        fill="none",
        stroke="#0284c7",
        d_normalized=d_str,
        layer_id=layer_id,
        geometry_kind="polygon",
    )


def nest_paths_on_sheet(
    paths: list[PathRecord],
    *,
    sheet_w_mm: float,
    sheet_h_mm: float,
    mm_per_px: float,
    gap_mm: float = 6.0,
    margin_mm: float = 10.0,
    allow_rotation_90: bool = True,
) -> tuple[list[PathRecord], dict[str, Any]]:
    """True-Shape Nesting using fast OpenCV silhouette correlation (packs arbitrary shapes tightly onto sheet)."""
    if not paths or sheet_w_mm <= 10.0 or sheet_h_mm <= 10.0 or mm_per_px <= 1e-6:
        return list(paths), {"placed": 0, "unplaced": len(paths), "utilization_pct": 0.0, "summary": "Nothing to nest."}

    usable_w = max(10.0, float(sheet_w_mm) - 2.0 * float(margin_mm))
    usable_h = max(10.0, float(sheet_h_mm) - 2.0 * float(margin_mm))
    cell_mm = max(1.0, max(usable_w, usable_h) / 360.0)
    gw = max(16, int(np.floor(usable_w / cell_mm)))
    gh = max(16, int(np.floor(usable_h / cell_mm)))

    occ = np.zeros((gh, gw), dtype=np.float32)
    pad_cells = max(1, int(np.ceil((float(gap_mm) * 0.5) / cell_mm)))
    k_dil = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (pad_cells * 2 + 1, pad_cells * 2 + 1))

    # Measure areas & sort largest-first (preserving original indices for output ordering)
    indexed: list[tuple[int, PathRecord, float]] = []
    for idx, pr in enumerate(paths):
        x0, y0, x1, y1 = _path_bbox_px(pr)
        area = max(1.0, (x1 - x0) * (y1 - y0))
        indexed.append((idx, pr, area))
    indexed.sort(key=lambda t: t[2], reverse=True)

    def _rasterize_part(pr: PathRecord) -> tuple[np.ndarray, float, float, float, float]:
        polys = _sample_path_polylines_px(pr)
        x0, y0, x1, y1 = _path_bbox_px(pr)
        w_mm = max(cell_mm, (x1 - x0) * mm_per_px)
        h_mm = max(cell_mm, (y1 - y0) * mm_per_px)
        pw = max(2, int(np.ceil(w_mm / cell_mm)))
        ph = max(2, int(np.ceil(h_mm / cell_mm)))
        m = np.zeros((ph + 2 * pad_cells, pw + 2 * pad_cells), dtype=np.uint8)
        for poly in polys:
            pts_c = np.round((poly - np.array([x0, y0], dtype=np.float32)) * (mm_per_px / cell_mm)).astype(np.int32)
            pts_c[:, 0] += pad_cells
            pts_c[:, 1] += pad_cells
            cv2.fillPoly(m, [pts_c], 255)
        m_dil = cv2.dilate(m, k_dil)
        return (m_dil > 0).astype(np.float32), x0, y0, x1, y1

    out_paths: list[PathRecord] = list(paths)
    placed = 0
    unplaced = 0
    total_part_cells = 0

    for orig_idx, pr, _ in indexed:
        candidates = [(0.0, pr)]
        if allow_rotation_90:
            candidates.append((90.0, rotate_paths_deg([pr], 90.0)[0]))

        best_choice = None  # (score_y, score_x, deg, cand_pr, mask, x0, y0)
        for deg, c_pr in candidates:
            pmask, x0, y0, x1, y1 = _rasterize_part(c_pr)
            mh, mw = pmask.shape[:2]
            if mh > gh or mw > gw:
                continue
            corr = cv2.matchTemplate(occ, pmask, cv2.TM_CCORR)
            free_ys, free_xs = np.where(corr < 0.5)
            if len(free_ys) == 0:
                continue
            # Bottom-left (lowest Y, then lowest X)
            fy = int(free_ys[0])
            fx = int(free_xs[0])
            key = (fy, fx)
            if best_choice is None or key < (best_choice[0], best_choice[1]):
                best_choice = (fy, fx, deg, c_pr, pmask, x0, y0)

        if best_choice is None:
            unplaced += 1
            continue

        fy, fx, deg, c_pr, pmask, x0, y0 = best_choice
        mh, mw = pmask.shape[:2]
        occ[fy:fy + mh, fx:fx + mw] = np.maximum(occ[fy:fy + mh, fx:fx + mw], pmask)
        total_part_cells += int(np.count_nonzero(pmask))

        # Translate `c_pr` so its bbox top-left (x0, y0) lands at (margin + (fx + pad)*cell_mm, margin + (fy + pad)*cell_mm)
        target_x_px = (float(margin_mm) + (fx + pad_cells) * cell_mm) / float(mm_per_px)
        target_y_px = (float(margin_mm) + (fy + pad_cells) * cell_mm) / float(mm_per_px)
        dx_px = target_x_px - x0
        dy_px = target_y_px - y0
        out_paths[orig_idx] = _transform_path_record(
            c_pr,
            lambda x, y, _dx=dx_px, _dy=dy_px: (x + _dx, y + _dy),
            geometry_kind=c_pr.geometry_kind or "nested",
        )
        placed += 1

    util_pct = round(100.0 * total_part_cells / max(1, gw * gh), 1)
    summary = (
        f"Nested {placed}/{len(paths)} part(s) (gap {gap_mm:.1f} mm, margin {margin_mm:.1f} mm) · Sheet use: {util_pct:.1f}%."
        if unplaced == 0
        else f"Nested {placed}/{len(paths)} part(s) ({unplaced} did not fit on sheet) · Sheet use: {util_pct:.1f}%."
    )
    return out_paths, {
        "placed": placed,
        "unplaced": unplaced,
        "utilization_pct": util_pct,
        "summary": summary,
    }


def create_scalloped_rectangle_path_record(
    cx_mm: float,
    cy_mm: float,
    width_mm: float,
    height_mm: float,
    corner_radius_mm: float = 10.0,
    *,
    corner_style: str = "internal",
    mm_per_px: float = 1.0,
    layer_id: str = "layer_cut",
) -> PathRecord:
    """Create a Rectangle with Square, External-Rounded, or Internal-Scalloped (concave) corners."""
    m = max(1e-6, float(mm_per_px))
    cx = float(cx_mm) / m
    cy = float(cy_mm) / m
    w = max(2.0, float(width_mm) / m)
    h = max(2.0, float(height_mm) / m)
    x0, y0 = cx - w * 0.5, cy - h * 0.5
    x1, y1 = cx + w * 0.5, cy + h * 0.5
    style = (corner_style or "internal").strip().lower()
    r = min(max(0.0, float(corner_radius_mm) / m), w * 0.45, h * 0.45)

    verts: list[tuple[float, float]] = []
    if style == "square" or r < 0.5:
        verts = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    elif style == "external":
        # 4 outward quarter-circle arcs clockwise (TL, TR, BR, BL)
        corners = [
            (x0 + r, y0 + r, np.pi, 1.5 * np.pi),
            (x1 - r, y0 + r, 1.5 * np.pi, 2.0 * np.pi),
            (x1 - r, y1 - r, 0.0, 0.5 * np.pi),
            (x0 + r, y1 - r, 0.5 * np.pi, np.pi),
        ]
        for ccx, ccy, a0, a1 in corners:
            for k in range(10):
                th = a0 + (a1 - a0) * (k / 9.0)
                verts.append((float(ccx + r * np.cos(th)), float(ccy + r * np.sin(th))))
    else:
        # Internal (concave scalloped) corners: circle centered at the 4 box corners!
        corners = [
            (x0, y0, 0.5 * np.pi, 0.0),            # TL corner: (x0, y0+r) -> (x0+r, y0)
            (x1, y0, np.pi, 0.5 * np.pi),          # TR corner: (x1-r, y0) -> (x1, y0+r)
            (x1, y1, 1.5 * np.pi, np.pi),          # BR corner: (x1, y1-r) -> (x1-r, y1)
            (x0, y1, 2.0 * np.pi, 1.5 * np.pi),    # BL corner: (x0+r, y1) -> (x0, y1-r)
        ]
        for ccx, ccy, a0, a1 in corners:
            for k in range(10):
                th = a0 + (a1 - a0) * (k / 9.0)
                verts.append((float(ccx + r * np.cos(th)), float(ccy + r * np.sin(th))))

    n = len(verts)
    segs = [PathSegment(kind="line", start=verts[i], end=verts[(i + 1) % n]) for i in range(n)]
    sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
    d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in verts) + " Z"
    return PathRecord(
        path_id=f"rect_{uuid.uuid4().hex[:8]}",
        subpaths=(sp,),
        fill="none",
        stroke="#0284c7",
        d_normalized=d_str,
        layer_id=layer_id,
        geometry_kind=f"rect_{style}",
    )


def create_polyline_path_record(
    points_px: list[tuple[float, float]],
    *,
    closed: bool = False,
    layer_id: str = "layer_cut",
    stroke: str = "#0284c7",
) -> PathRecord | None:
    """Create an open or closed polyline PathRecord from canvas pixel points."""
    pts = [(float(x), float(y)) for x, y in points_px]
    if len(pts) < 2:
        return None
    if closed and len(pts) >= 3:
        if np.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-2:
            pts.pop()
        n = len(pts)
        segs = [PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % n]) for i in range(n)]
        sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)
        d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z"
    else:
        segs = [PathSegment(kind="line", start=pts[i], end=pts[i + 1]) for i in range(len(pts) - 1)]
        sp = SubpathRecord(segments=tuple(segs), closure="open", closed_explicitly=False)
        d_str = "M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts)
    return PathRecord(
        path_id=f"pline_{uuid.uuid4().hex[:8]}",
        subpaths=(sp,),
        fill="none",
        stroke=stroke,
        d_normalized=d_str,
        layer_id=layer_id,
        geometry_kind="polyline",
    )


def create_arc_3pt_path_record(
    p1: tuple[float, float],
    p2: tuple[float, float],
    p3: tuple[float, float],
    *,
    layer_id: str = "layer_cut",
    stroke: str = "#0284c7",
    samples: int = 32,
) -> PathRecord | None:
    """Create a smooth open circular arc passing through Start (p1), Through (p2), and End (p3)."""
    x1, y1 = float(p1[0]), float(p1[1])
    x2, y2 = float(p2[0]), float(p2[1])
    x3, y3 = float(p3[0]), float(p3[1])
    d = 2.0 * (x1 * (y2 - y3) + x2 * (y3 - y1) + x3 * (y1 - y2))
    if abs(d) < 1e-4:
        # Collinear: fall back to straight line p1 -> p2 -> p3
        return create_polyline_path_record([p1, p2, p3], closed=False, layer_id=layer_id, stroke=stroke)
    ux = ((x1 * x1 + y1 * y1) * (y2 - y3) + (x2 * x2 + y2 * y2) * (y3 - y1) + (x3 * x3 + y3 * y3) * (y1 - y2)) / d
    uy = ((x1 * x1 + y1 * y1) * (x3 - x2) + (x2 * x2 + y2 * y2) * (x1 - x3) + (x3 * x3 + y3 * y3) * (x2 - x1)) / d
    r = float(np.hypot(x1 - ux, y1 - uy))
    a1 = float(np.arctan2(y1 - uy, x1 - ux))
    a2 = float(np.arctan2(y2 - uy, x2 - ux))
    a3 = float(np.arctan2(y3 - uy, x3 - ux))

    def _norm(a: float) -> float:
        while a < 0.0:
            a += 2.0 * np.pi
        while a >= 2.0 * np.pi:
            a -= 2.0 * np.pi
        return a

    # Determine sweep direction (CCW vs CW) that passes through a2 between a1 and a3
    ccw_2 = _norm(a2 - a1)
    ccw_3 = _norm(a3 - a1)
    if ccw_2 <= ccw_3:
        sweep = ccw_3
    else:
        sweep = ccw_3 - 2.0 * np.pi
    n_s = max(8, int(samples))
    pts = [(float(ux + r * np.cos(a1 + sweep * (i / float(n_s)))), float(uy + r * np.sin(a1 + sweep * (i / float(n_s))))) for i in range(n_s + 1)]
    rec = create_polyline_path_record(pts, closed=False, layer_id=layer_id, stroke=stroke)
    if rec is not None:
        from dataclasses import replace as _dc_replace
        rec = _dc_replace(rec, geometry_kind="arc_3pt")
    return rec


def _seg_intersect_2d(
    a0: tuple[float, float],
    a1: tuple[float, float],
    b0: tuple[float, float],
    b1: tuple[float, float],
) -> tuple[float, float, float, float] | None:
    """Segment-segment intersection returning (t_a, t_b, ix, iy) if 1e-4 < t_a < 1-1e-4 and -1e-4 <= t_b <= 1+1e-4."""
    ax, ay = a1[0] - a0[0], a1[1] - a0[1]
    bx, by = b1[0] - b0[0], b1[1] - b0[1]
    denom = ax * by - ay * bx
    if abs(denom) < 1e-9:
        return None
    dx, dy = b0[0] - a0[0], b0[1] - a0[1]
    ta = (dx * by - dy * bx) / denom
    tb = (dx * ay - dy * ax) / denom
    if 1e-4 < ta < 1.0 - 1e-4 and -1e-4 <= tb <= 1.0 + 1e-4:
        return (ta, tb, a0[0] + ta * ax, a0[1] + ta * ay)
    return None


def _pt_seg_dist(px: float, py: float, a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """Returns (distance, param_t in [0,1]) from point to segment a->b."""
    vx, vy = b[0] - a[0], b[1] - a[1]
    l2 = vx * vx + vy * vy
    if l2 < 1e-12:
        return (float(np.hypot(px - a[0], py - a[1])), 0.0)
    t = float(np.clip(((px - a[0]) * vx + (py - a[1]) * vy) / l2, 0.0, 1.0))
    return (float(np.hypot(px - (a[0] + t * vx), py - (a[1] + t * vy))), t)


def auto_join_open_paths_px(paths: list[PathRecord], tol_px: float = 2.5) -> tuple[list[PathRecord], int]:
    """Auto-join open polylines whose endpoints meet within `tol_px`, closing loops when start==end."""
    closed_recs: list[PathRecord] = []
    open_chains: list[tuple[list[tuple[float, float]], PathRecord]] = []
    for pr in paths:
        kept_sps: list[SubpathRecord] = []
        for sp in pr.subpaths:
            if sp.closed_explicitly or str(sp.closure).endswith("closed"):
                kept_sps.append(sp)
            else:
                pts: list[tuple[float, float]] = []
                for s in sp.segments:
                    if not pts:
                        pts.append((float(s.start[0]), float(s.start[1])))
                    pts.append((float(s.end[0]), float(s.end[1])))
                if len(pts) >= 2:
                    open_chains.append((pts, pr))
        if kept_sps:
            d_parts = []
            for sp in kept_sps:
                if sp.segments:
                    p0 = sp.segments[0].start
                    d_parts.append("M " + f"{p0[0]:.2f},{p0[1]:.2f} " + " ".join(f"L {s.end[0]:.2f},{s.end[1]:.2f}" for s in sp.segments) + " Z")
            closed_recs.append(PathRecord(
                path_id=pr.path_id, subpaths=tuple(kept_sps), fill=pr.fill, stroke=pr.stroke,
                d_normalized=" ".join(d_parts), layer_id=pr.layer_id, geometry_kind=pr.geometry_kind,
                text_meta=pr.text_meta,
            ))

    joins = 0
    changed = True
    while changed and len(open_chains) > 1:
        changed = False
        for i in range(len(open_chains)):
            ci, pri = open_chains[i]
            for j in range(i + 1, len(open_chains)):
                cj, _ = open_chains[j]
                if np.hypot(ci[-1][0] - cj[0][0], ci[-1][1] - cj[0][1]) <= tol_px:
                    open_chains[i] = (ci + cj[1:], pri)
                    open_chains.pop(j)
                    joins += 1
                    changed = True
                    break
                if np.hypot(ci[-1][0] - cj[-1][0], ci[-1][1] - cj[-1][1]) <= tol_px:
                    open_chains[i] = (ci + list(reversed(cj))[1:], pri)
                    open_chains.pop(j)
                    joins += 1
                    changed = True
                    break
                if np.hypot(ci[0][0] - cj[-1][0], ci[0][1] - cj[-1][1]) <= tol_px:
                    open_chains[i] = (cj + ci[1:], pri)
                    open_chains.pop(j)
                    joins += 1
                    changed = True
                    break
                if np.hypot(ci[0][0] - cj[0][0], ci[0][1] - cj[0][1]) <= tol_px:
                    open_chains[i] = (list(reversed(cj)) + ci[1:], pri)
                    open_chains.pop(j)
                    joins += 1
                    changed = True
                    break
            if changed:
                break

    for pts, tmpl in open_chains:
        is_loop = len(pts) >= 3 and np.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) <= tol_px
        rec = create_polyline_path_record(pts, closed=is_loop, layer_id=tmpl.layer_id, stroke=tmpl.stroke or "#0284c7")
        if rec is not None:
            closed_recs.append(rec)
    return closed_recs, joins


def scissors_trim_at_point_px(
    paths: list[PathRecord],
    click_px: tuple[float, float],
    *,
    hit_tol_px: float = 12.0,
    auto_join: bool = True,
) -> tuple[list[PathRecord], bool, str]:
    """Interactive Scissors Trim: splits the clicked vector span at intersections with other vectors and deletes the clicked span."""
    cx, cy = float(click_px[0]), float(click_px[1])
    # Convert every subpath to sampled polyline + closed flag
    all_polys: list[tuple[int, int, list[tuple[float, float]], bool]] = []
    for p_idx, pr in enumerate(paths):
        for sp_idx, sp in enumerate(pr.subpaths):
            pts: list[tuple[float, float]] = []
            for seg in sp.segments:
                if not pts:
                    pts.append((float(seg.start[0]), float(seg.start[1])))
                pts.append((float(seg.end[0]), float(seg.end[1])))
            if len(pts) >= 2:
                is_cl = bool(sp.closed_explicitly or str(sp.closure).endswith("closed"))
                all_polys.append((p_idx, sp_idx, pts, is_cl))

    # Find closest segment to click point
    best_hit = None  # (dist, entry_idx, seg_idx, seg_t)
    for e_idx, (_, _, pts, _) in enumerate(all_polys):
        for s_idx in range(len(pts) - 1):
            d, t = _pt_seg_dist(cx, cy, pts[s_idx], pts[s_idx + 1])
            if d <= hit_tol_px and (best_hit is None or d < best_hit[0]):
                best_hit = (d, e_idx, s_idx, t)

    if best_hit is None:
        return list(paths), False, "Scissors: Click directly on a vector line to trim it."

    _, hit_e, hit_seg, hit_t = best_hit
    hit_p_idx, hit_sp_idx, hit_pts, hit_closed = all_polys[hit_e]

    # Build cumulative arc-length parameterization for hit_pts
    cum = [0.0]
    for i in range(len(hit_pts) - 1):
        cum.append(cum[-1] + float(np.hypot(hit_pts[i + 1][0] - hit_pts[i][0], hit_pts[i + 1][1] - hit_pts[i][1])))
    total_len = cum[-1]
    if total_len < 1e-3:
        return list(paths), False, "Scissors: Segment too short."
    click_s = cum[hit_seg] + hit_t * (cum[hit_seg + 1] - cum[hit_seg])

    # Collect all intersection arc-lengths along hit_pts against all OTHER subpaths
    cuts: list[tuple[float, tuple[float, float]]] = []
    for e_idx, (_, _, other_pts, _) in enumerate(all_polys):
        if e_idx == hit_e:
            continue
        for i in range(len(hit_pts) - 1):
            a0, a1 = hit_pts[i], hit_pts[i + 1]
            seg_len = cum[i + 1] - cum[i]
            for j in range(len(other_pts) - 1):
                hit = _seg_intersect_2d(a0, a1, other_pts[j], other_pts[j + 1])
                if hit is not None:
                    ta, _, ix, iy = hit
                    cuts.append((cum[i] + ta * seg_len, (ix, iy)))

    # Deduplicate cuts by arc-length
    cuts.sort(key=lambda c: c[0])
    uniq_cuts: list[tuple[float, tuple[float, float]]] = []
    for s_val, pt in cuts:
        if not uniq_cuts or abs(s_val - uniq_cuts[-1][0]) > 1e-2:
            uniq_cuts.append((s_val, pt))

    def _slice_poly(s_start: float, s_end: float) -> list[tuple[float, float]]:
        out: list[tuple[float, float]] = []
        for i in range(len(hit_pts) - 1):
            sa, sb = cum[i], cum[i + 1]
            if sb < s_start - 1e-4 or sa > s_end + 1e-4:
                continue
            seg_l = max(1e-6, sb - sa)
            t0 = max(0.0, (s_start - sa) / seg_l)
            t1 = min(1.0, (s_end - sa) / seg_l)
            if t1 <= t0 + 1e-6:
                continue
            p_a = (hit_pts[i][0] + t0 * (hit_pts[i + 1][0] - hit_pts[i][0]), hit_pts[i][1] + t0 * (hit_pts[i + 1][1] - hit_pts[i][1]))
            p_b = (hit_pts[i][0] + t1 * (hit_pts[i + 1][0] - hit_pts[i][0]), hit_pts[i][1] + t1 * (hit_pts[i + 1][1] - hit_pts[i][1]))
            if not out or np.hypot(out[-1][0] - p_a[0], out[-1][1] - p_a[1]) > 1e-2:
                out.append(p_a)
            out.append(p_b)
        return out

    kept_pieces: list[list[tuple[float, float]]] = []
    if hit_closed and len(uniq_cuts) >= 2:
        # Find the cyclic interval [c_k, c_{k+1}] containing click_s and KEEP the rest as one open chain
        cs = [c[0] for c in uniq_cuts]
        idx_hi = next((k for k, v in enumerate(cs) if v > click_s), 0)
        idx_lo = (idx_hi - 1) % len(cs)
        s_lo, s_hi = cs[idx_lo], cs[idx_hi]
        if s_lo < s_hi:
            # Remove [s_lo, s_hi]; keep [s_hi..total_len] + [0..s_lo]
            p1 = _slice_poly(s_hi, total_len)
            p2 = _slice_poly(0.0, s_lo)
            merged = p1 + (p2[1:] if (p1 and p2 and np.hypot(p1[-1][0] - p2[0][0], p1[-1][1] - p2[0][1]) < 1.0) else p2)
            if len(merged) >= 2:
                kept_pieces.append(merged)
        else:
            # Wrap-around interval removed; keep [s_hi, s_lo]
            piece = _slice_poly(s_hi, s_lo)
            if len(piece) >= 2:
                kept_pieces.append(piece)
    elif not hit_closed and len(uniq_cuts) >= 1:
        bounds = [0.0] + [c[0] for c in uniq_cuts] + [total_len]
        for k in range(len(bounds) - 1):
            a, b = bounds[k], bounds[k + 1]
            if a - 1e-4 <= click_s <= b + 1e-4:
                continue
            piece = _slice_poly(a, b)
            if len(piece) >= 2:
                kept_pieces.append(piece)
    else:
        # No intersections: delete the clicked subpath cleanly
        kept_pieces = []

    out_paths = list(paths)
    orig = out_paths[hit_p_idx]
    rem_subpaths = [sp for idx, sp in enumerate(orig.subpaths) if idx != hit_sp_idx]
    if rem_subpaths:
        out_paths[hit_p_idx] = PathRecord(
            path_id=orig.path_id, subpaths=tuple(rem_subpaths), fill=orig.fill, stroke=orig.stroke,
            d_normalized=orig.d_normalized, layer_id=orig.layer_id, geometry_kind=orig.geometry_kind,
        )
    else:
        out_paths.pop(hit_p_idx)

    for piece in kept_pieces:
        rec = create_polyline_path_record(piece, closed=False, layer_id=orig.layer_id, stroke=orig.stroke or "#0284c7")
        if rec is not None:
            out_paths.append(rec)

    joins = 0
    if auto_join:
        out_paths, joins = auto_join_open_paths_px(out_paths, tol_px=2.5)

    msg = f"Trimmed vector span ({len(uniq_cuts)} intersection(s)" + (f", auto-joined {joins} contour(s))." if joins else ").")
    return out_paths, True, msg
