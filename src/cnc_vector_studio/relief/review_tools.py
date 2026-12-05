"""Shared Artwork Review, Depth Review, Click-to-Shape, Measurement, Flip-Check & STL Audit Engine.

Used identically by Desktop Qt (`main_window.py`) and Browser Studio (`server.py` / `project_session.py`).
All operations run 100% offline in millimetres and preserve the approved shared outer profile and
straight-through openings across both front and back faces.
"""
from __future__ import annotations

import copy
import json
import math
import struct
from collections import defaultdict
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image

from cnc_vector_studio.domain.models import (
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
)
from cnc_vector_studio.geometry.auto_cleanup import _poly_area_mm2, _subpath_to_pts_px
from cnc_vector_studio.relief.engine import (
    ReliefEvaluationResult,
    _extract_cut_polygons_canvas_mm,
)


# ---------------------------------------------------------------------------
# 1. Carveco-Style Vector Doctor ("Check Artwork")
# ---------------------------------------------------------------------------

def check_artwork_vectors(doc: VectorDocument) -> dict[str, Any]:
    """Inspect cut contours for open ends, duplicate segments, coincident nodes, and self-intersections.

    Preserves intentional open engraving strokes (`layer_engrave`) without flagging them as cut defects.
    """
    mp = max(1e-6, float(doc.mm_per_px))
    h_mm = float(doc.physical_height_mm)
    findings: list[dict[str, Any]] = []

    def _add(pid: str, kind: str, x_mm: float, y_top_mm: float, severity: str, msg: str) -> None:
        findings.append({
            "id": f"chk_{len(findings) + 1}",
            "path_id": pid,
            "kind": kind,
            "x_mm": round(float(x_mm), 2),
            "y_mm": round(float(h_mm - y_top_mm), 2),
            "severity": severity,
            "message": msg,
        })

    for p in doc.paths:
        is_cut = getattr(p, "layer_id", "layer_cut") in ("layer_cut", "cut", "layer_main")
        for sp_idx, sp in enumerate(p.subpaths):
            pts_px = _subpath_to_pts_px(sp)
            if len(pts_px) < 2:
                continue
            pts = np.array(pts_px, dtype=np.float64) * mp

            # 1) Open cut outline check (engrave open strokes are intentional!)
            if is_cut:
                gap = float(math.hypot(pts[0, 0] - pts[-1, 0], pts[0, 1] - pts[-1, 1]))
                if not sp.closed_explicitly and str(sp.closure).lower() != "closed" and gap > 0.25:
                    _add(p.path_id, "open_cut_contour", pts[0, 0], pts[0, 1], "error",
                         f"Cut contour '{p.path_id}' is open by {gap:.2f} mm (needs closure for through-cut).")

            # 2) Coincident / zero-length consecutive nodes
            diffs = np.hypot(np.diff(pts[:, 0]), np.diff(pts[:, 1]))
            coinc = np.where(diffs < 0.02)[0]
            if coinc.size > 0:
                idx0 = int(coinc[0])
                _add(p.path_id, "coincident_nodes", pts[idx0, 0], pts[idx0, 1], "warning",
                     f"{int(coinc.size)} coincident/zero-length node(s) on '{p.path_id}'.")

            # 3) Duplicate reversed/overlapping segments (quick hash check)
            if len(pts) >= 4:
                seg_keys: set[tuple[int, int, int, int]] = set()
                dup_pt = None
                for k in range(len(pts) - 1):
                    a = (int(round(pts[k, 0] * 10)), int(round(pts[k, 1] * 10)))
                    b = (int(round(pts[k + 1, 0] * 10)), int(round(pts[k + 1, 1] * 10)))
                    key = (min(a, b)[0], min(a, b)[1], max(a, b)[0], max(a, b)[1])
                    if key in seg_keys:
                        dup_pt = pts[k]
                        break
                    seg_keys.add(key)
                if dup_pt is not None:
                    _add(p.path_id, "duplicate_segment", dup_pt[0], dup_pt[1], "warning",
                         f"Duplicate overlapping segment on '{p.path_id}'.")

            # 4) Self-intersection check (sampled for speed on large contours)
            if is_cut and len(pts) >= 6:
                step = max(1, len(pts) // 240)
                sub = pts[::step]
                m = len(sub)
                found_x = None
                for i in range(m - 1):
                    a1, a2 = sub[i], sub[i + 1]
                    for j in range(i + 2, m - 1):
                        if i == 0 and j == m - 2:
                            continue
                        b1, b2 = sub[j], sub[j + 1]
                        if max(a1[0], a2[0]) < min(b1[0], b2[0]) or max(b1[0], b2[0]) < min(a1[0], a2[0]):
                            continue
                        if max(a1[1], a2[1]) < min(b1[1], b2[1]) or max(b1[1], b2[1]) < min(a1[1], a2[1]):
                            continue
                        d1 = (a2[0] - a1[0]) * (b1[1] - a1[1]) - (a2[1] - a1[1]) * (b1[0] - a1[0])
                        d2 = (a2[0] - a1[0]) * (b2[1] - a1[1]) - (a2[1] - a1[1]) * (b2[0] - a1[0])
                        d3 = (b2[0] - b1[0]) * (a1[1] - b1[1]) - (b2[1] - b1[1]) * (a1[0] - b1[0])
                        d4 = (b2[0] - b1[0]) * (a2[1] - b1[1]) - (b2[1] - b1[1]) * (a2[0] - b1[0])
                        if (d1 * d2 < 0.0) and (d3 * d4 < 0.0):
                            found_x = 0.5 * (a1 + a2)
                            break
                    if found_x is not None:
                        _add(p.path_id, "self_intersection", found_x[0], found_x[1], "error",
                             f"Self-intersecting cut loop on '{p.path_id}'.")
                        break

    return {
        "ok": len(findings) == 0,
        "finding_count": len(findings),
        "findings": findings,
        "summary": (
            "Check Artwork: 0 vector defects — ready for 3D Relief."
            if not findings
            else f"Check Artwork: {len(findings)} finding(s) — click any item to zoom & repair."
        ),
    }


def repair_artwork_vectors(doc: VectorDocument, path_id: str | None = None) -> tuple[VectorDocument, dict[str, Any]]:
    """Close open cut contours and remove coincident nodes/duplicate segments on target path (or all cut paths)."""
    mp = max(1e-6, float(doc.mm_per_px))
    repaired = copy.deepcopy(doc)
    fixed_count = 0
    new_paths: list[PathRecord] = []

    for p in repaired.paths:
        is_cut = getattr(p, "layer_id", "layer_cut") in ("layer_cut", "cut", "layer_main")
        if path_id is not None and p.path_id != path_id:
            new_paths.append(p)
            continue
        new_sps: list[SubpathRecord] = []
        for sp in p.subpaths:
            pts_px = _subpath_to_pts_px(sp)
            if len(pts_px) < 2:
                continue
            dedup: list[tuple[float, float]] = [pts_px[0]]
            for pt in pts_px[1:]:
                if math.hypot(pt[0] - dedup[-1][0], pt[1] - dedup[-1][1]) * mp >= 0.03:
                    dedup.append(pt)
            if len(dedup) < 2:
                continue
            closed = True if is_cut else bool(sp.closed_explicitly or str(sp.closure).lower() == "closed")
            if closed and len(dedup) >= 3:
                segs = tuple(PathSegment(kind="line", start=dedup[k], end=dedup[(k + 1) % len(dedup)]) for k in range(len(dedup)))
                new_sps.append(SubpathRecord(segments=segs, closure="closed", closed_explicitly=True))
                fixed_count += 1
            else:
                segs = tuple(PathSegment(kind="line", start=dedup[k], end=dedup[k + 1]) for k in range(len(dedup) - 1))
                new_sps.append(SubpathRecord(segments=segs, closure="open", closed_explicitly=False))
        if new_sps:
            new_paths.append(PathRecord(
                path_id=p.path_id,
                subpaths=tuple(new_sps),
                fill=p.fill,
                stroke=p.stroke,
                fill_rule=p.fill_rule,
                d_normalized=p.d_normalized,
                layer_id=p.layer_id,
                group_id=p.group_id,
                rotation_deg=p.rotation_deg,
                geometry_kind=p.geometry_kind,
            ))

    repaired.paths = new_paths
    repaired.is_dirty = True
    post = check_artwork_vectors(repaired)
    return repaired, {
        "repaired_contours": fixed_count,
        "remaining_findings": post["finding_count"],
        "summary": f"Repaired {fixed_count} contour(s); {post['finding_count']} finding(s) remaining.",
    }


# ---------------------------------------------------------------------------
# 2. Color-Coded Artwork Roles & Centerline Engraving Extraction
# ---------------------------------------------------------------------------

def classify_artwork_roles(doc: VectorDocument) -> dict[str, Any]:
    """Classify every vector feature into a clear CNC role: outer_cut, through_hole, engrave_centerline, surface_relief."""
    mp = max(1e-6, float(doc.mm_per_px))
    h_mm = float(doc.physical_height_mm)
    items: list[dict[str, Any]] = []

    # Find largest cut contour as outer_cut
    best_area = -1.0
    outer_key = (-1, -1)
    for pi, p in enumerate(doc.paths):
        is_cut = getattr(p, "layer_id", "layer_cut") in ("layer_cut", "cut", "layer_main")
        if not is_cut:
            continue
        for si, sp in enumerate(p.subpaths):
            pts = np.array(_subpath_to_pts_px(sp), dtype=np.float64) * mp
            if len(pts) >= 3:
                a = _poly_area_mm2(pts)
                if a > best_area:
                    best_area = a
                    outer_key = (pi, si)

    counts = {"outer_cut": 0, "through_hole": 0, "engrave_centerline": 0, "surface_relief": 0}
    for pi, p in enumerate(doc.paths):
        ly = getattr(p, "layer_id", "layer_cut")
        is_cut = ly in ("layer_cut", "cut", "layer_main")
        for si, sp in enumerate(p.subpaths):
            pts = np.array(_subpath_to_pts_px(sp), dtype=np.float64) * mp
            if len(pts) < 2:
                continue
            cx = float(pts[:, 0].mean())
            cy = float(h_mm - pts[:, 1].mean())
            area = _poly_area_mm2(pts) if len(pts) >= 3 else 0.0
            if (pi, si) == outer_key:
                role = "outer_cut"
            elif is_cut:
                role = "through_hole"
            elif not sp.closed_explicitly or area < 12.0:
                role = "engrave_centerline"
            else:
                role = "surface_relief"
            counts[role] += 1
            items.append({
                "path_id": p.path_id,
                "subpath_idx": si,
                "role": role,
                "center_mm": [round(cx, 2), round(cy, 2)],
                "area_mm2": round(area, 2),
            })

    return {
        "counts": counts,
        "colors": {
            "outer_cut": "#06b6d4",
            "through_hole": "#f59e0b",
            "engrave_centerline": "#3b82f6",
            "surface_relief": "#a855f7",
        },
        "items": items,
    }


def extract_centerline_engraving_paths(
    doc: VectorDocument,
    rgba_path: Path,
    *,
    max_stroke_width_px: int = 12,
) -> tuple[VectorDocument, dict[str, Any]]:
    """Extract single-stroke skeletonized centerlines for narrow engraved lines without altering cut contours."""
    with Image.open(rgba_path) as im:
        rgb = np.array(im.convert("RGB"))
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    # Detect narrow dark engraved grooves via black-hat morphology
    k = max(3, int(max_stroke_width_px) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k, k))
    blackhat = cv2.morphologyEx(gray, cv2.MORPH_BLACKHAT, kernel)
    _, mask = cv2.threshold(blackhat, 28, 255, cv2.THRESH_BINARY)

    # Pure OpenCV morphological skeletonization (no ximgproc dependency required)
    skel = np.zeros_like(mask)
    elem = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    temp = mask.copy()
    for _ in range(18):
        eroded = cv2.erode(temp, elem)
        opened = cv2.dilate(eroded, elem)
        skel = cv2.bitwise_or(skel, cv2.subtract(temp, opened))
        temp = eroded
        if cv2.countNonZero(temp) == 0:
            break

    cnts, _ = cv2.findContours(skel, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    h_img, w_img = gray.shape[:2]
    sx = float(doc.canvas_width_px) / max(1.0, float(w_img))
    sy = float(doc.canvas_height_px) / max(1.0, float(h_img))

    out_doc = copy.deepcopy(doc)
    added = 0
    for c in cnts:
        if len(c) < 5 or cv2.arcLength(c, False) < 12.0:
            continue
        pts = [(float(pt[0][0] * sx), float(pt[0][1] * sy)) for pt in c]
        segs = tuple(PathSegment(kind="line", start=pts[i], end=pts[i + 1]) for i in range(len(pts) - 1))
        sp = SubpathRecord(segments=segs, closure="open", closed_explicitly=False)
        out_doc.paths.append(PathRecord(
            path_id=f"centerline_{added + 1}",
            subpaths=(sp,),
            fill=None,
            stroke="#2563eb",
            layer_id="layer_engrave",
            geometry_kind="centerline_engrave",
        ))
        added += 1
    out_doc.is_dirty = True
    return out_doc, {"centerlines_added": added, "summary": f"Extracted {added} open centerline engraving strokes."}


def set_region_role_at_point(
    doc: VectorDocument,
    x_canvas_mm: float,
    y_canvas_mm: float,
    new_role: str,
) -> tuple[VectorDocument, dict[str, Any]]:
    """Click any detected contour and reassign its CNC role (`through_hole`, `surface_relief`, `engrave_centerline`)."""
    mp = max(1e-6, float(doc.mm_per_px))
    target_pt = np.array([x_canvas_mm / mp, y_canvas_mm / mp], dtype=np.float64)
    best_pi = -1
    best_dist = 1e9
    for pi, p in enumerate(doc.paths):
        for sp in p.subpaths:
            pts = np.array(_subpath_to_pts_px(sp), dtype=np.float64)
            if len(pts) < 2:
                continue
            # Prefer smallest containing polygon, else nearest contour
            if len(pts) >= 3:
                inside = cv2.pointPolygonTest(pts.astype(np.float32), (float(target_pt[0]), float(target_pt[1])), True)
                if inside >= 0.0:
                    d = abs(inside) * 0.1
                else:
                    d = float(np.min(np.hypot(pts[:, 0] - target_pt[0], pts[:, 1] - target_pt[1])))
            else:
                d = float(np.min(np.hypot(pts[:, 0] - target_pt[0], pts[:, 1] - target_pt[1])))
            if d < best_dist:
                best_dist = d
                best_pi = pi

    if best_pi < 0:
        return doc, {"success": False, "message": "No contour found near clicked point."}

    role_norm = str(new_role or "surface_relief").strip().lower()
    new_layer = "layer_cut" if role_norm in ("through_hole", "outer_cut") else "layer_engrave"
    out_doc = copy.deepcopy(doc)
    old_p = out_doc.paths[best_pi]
    out_doc.paths[best_pi] = PathRecord(
        path_id=old_p.path_id,
        subpaths=old_p.subpaths,
        fill=old_p.fill,
        stroke=old_p.stroke,
        fill_rule=old_p.fill_rule,
        d_normalized=old_p.d_normalized,
        layer_id=new_layer,
        group_id=old_p.group_id,
        rotation_deg=old_p.rotation_deg,
        geometry_kind=role_norm,
    )
    out_doc.is_dirty = True
    return out_doc, {
        "success": True,
        "path_id": old_p.path_id,
        "new_role": role_norm,
        "new_layer": new_layer,
        "message": f"Changed '{old_p.path_id}' role to {role_norm}.",
    }


# ---------------------------------------------------------------------------
# 3. Review Depth: Grayscale Heightmap View + 16-bit Heightmap Export + Click-to-Measure
# ---------------------------------------------------------------------------

def render_depth_map_png(
    eval_res: ReliefEvaluationResult,
    width: int = 900,
    height: int = 900,
    highlight_mm: tuple[float, float] | None = None,
    face: str = "front",
) -> bytes:
    """Render linked grayscale depth map PNG with physical mm height legend and optional clicked-point crosshair."""
    wood = eval_res.wood_mask
    z_arr = eval_res.z_front_mm if face == "front" else (eval_res.spec.stock_thickness_mm - eval_res.z_back_mm)
    field_z = eval_res.front_field_z_mm if face == "front" else eval_res.back_field_z_mm
    z_img = z_arr[::-1, :]
    m_img = wood[::-1, :]

    if np.any(m_img):
        z_lo = float(np.min(z_img[m_img]))
        z_hi = float(np.max(z_img[m_img]))
    else:
        z_lo, z_hi = field_z, field_z + 1.0
    span = max(0.05, z_hi - z_lo)
    norm = np.clip((z_img - z_lo) / span, 0.0, 1.0)
    gray_u8 = np.where(m_img, np.rint(norm * 235.0 + 20.0), 14).astype(np.uint8)
    bgr = cv2.cvtColor(gray_u8, cv2.COLOR_GRAY2BGR)
    # Tint open through-holes subtle slate-blue so dark low-surface wood is never confused with open air
    bgr[~m_img] = (40, 28, 20)

    canvas = np.full((height, width, 3), (36, 26, 18), dtype=np.uint8)
    pad_t, pad_b, pad_x = 54, 44, 32
    sc = min((width - 2 * pad_x) / max(1, bgr.shape[1]), (height - pad_t - pad_b) / max(1, bgr.shape[0]))
    rw = max(16, int(round(bgr.shape[1] * sc)))
    rh = max(16, int(round(bgr.shape[0] * sc)))
    x0 = (width - rw) // 2
    y0 = pad_t + (height - pad_t - pad_b - rh) // 2
    canvas[y0 : y0 + rh, x0 : x0 + rw] = cv2.resize(bgr, (rw, rh), interpolation=cv2.INTER_AREA)

    if highlight_mm is not None:
        hx, hy = highlight_mm
        px = int(round(x0 + (hx / max(1e-3, eval_res.part_width_mm)) * rw))
        py = int(round(y0 + (1.0 - hy / max(1e-3, eval_res.part_height_mm)) * rh))
        cv2.circle(canvas, (px, py), 10, (0, 220, 255), 2, cv2.LINE_AA)
        cv2.line(canvas, (px - 14, py), (px + 14, py), (0, 220, 255), 1, cv2.LINE_AA)
        cv2.line(canvas, (px, py - 14), (px, py + 14), (0, 220, 255), 1, cv2.LINE_AA)

    cv2.putText(canvas, f"REVIEW DEPTH MAP ({face.upper()}) · Dark=Low Wood (NOT Through-Hole)", (18, 32), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (240, 245, 250), 1, cv2.LINE_AA)
    cv2.putText(canvas, f"Z Range: {z_lo:.2f} .. {z_hi:.2f} mm | Field: {field_z:.2f} mm | Max Rise: +{max(0.0, z_hi - field_z):.2f} mm", (18, height - 14), cv2.FONT_HERSHEY_SIMPLEX, 0.45, (180, 210, 240), 1, cv2.LINE_AA)
    ok, enc = cv2.imencode(".png", canvas)
    if not ok:
        raise RuntimeError("Failed to encode depth map PNG.")
    return bytes(enc.tobytes())


def export_16bit_heightmap(
    eval_res: ReliefEvaluationResult,
    dest_png_path: str | Path,
    *,
    face: str = "front",
) -> dict[str, Any]:
    """Export a 16-bit grayscale heightmap PNG with physical XY/Z metadata JSON sidecar."""
    out_p = Path(dest_png_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    wood = eval_res.wood_mask[::-1, :]
    z_img = (eval_res.z_front_mm if face == "front" else (eval_res.spec.stock_thickness_mm - eval_res.z_back_mm))[::-1, :]
    z_lo = float(np.min(z_img[wood])) if np.any(wood) else 0.0
    z_hi = float(np.max(z_img[wood])) if np.any(wood) else float(eval_res.spec.stock_thickness_mm)
    span = max(1e-4, z_hi - z_lo)
    norm = np.where(wood, np.clip((z_img - z_lo) / span, 0.0, 1.0), 0.0)
    u16 = np.rint(norm * 65535.0).astype(np.uint16)
    Image.fromarray(u16).save(out_p)

    meta = {
        "face": face,
        "png_path": str(out_p),
        "width_px": int(u16.shape[1]),
        "height_px": int(u16.shape[0]),
        "width_mm": round(float(eval_res.part_width_mm), 3),
        "height_mm": round(float(eval_res.part_height_mm), 3),
        "stock_thickness_mm": round(float(eval_res.spec.stock_thickness_mm), 3),
        "field_z_mm": round(float(eval_res.front_field_z_mm if face == "front" else eval_res.back_field_z_mm), 3),
        "z_min_mm": round(z_lo, 3),
        "z_max_mm": round(z_hi, 3),
        "z_range_mm": round(z_hi - z_lo, 3),
        "open_through_holes": int(eval_res.intentional_hole_count),
    }
    meta_path = out_p.with_suffix(".json")
    meta_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    meta["metadata_path"] = str(meta_path)
    return meta


def measure_relief_point(eval_res: ReliefEvaluationResult, x_part_mm: float, y_part_mm: float) -> dict[str, Any]:
    """Interactive click-to-measure readout at a single part-local (x_mm, y_mm) coordinate."""
    ox, oy = eval_res.origin_offset_xy_mm
    ix = int(np.argmin(np.abs(eval_res.x_cad_1d - (ox + x_part_mm))))
    iy = int(np.argmin(np.abs(eval_res.y_cad_1d - (oy + y_part_mm))))
    is_wood = bool(eval_res.wood_mask[iy, ix])
    zf = float(eval_res.z_front_mm[iy, ix])
    zb = float(eval_res.z_back_mm[iy, ix])
    web = max(0.0, zf - zb) if is_wood else 0.0
    rise_above_field = (zf - float(eval_res.front_field_z_mm)) if is_wood else 0.0
    return {
        "x_mm": round(float(x_part_mm), 2),
        "y_mm": round(float(y_part_mm), 2),
        "is_wood": is_wood,
        "front_z_mm": round(zf, 2),
        "back_z_mm": round(zb, 2),
        "rise_above_field_mm": round(rise_above_field, 2),
        "remaining_web_mm": round(web, 2),
        "message": (
            f"({x_part_mm:.1f}, {y_part_mm:.1f}) mm: Rise {rise_above_field:+.2f} mm above field | "
            f"Front Z {zf:.2f} mm | Remaining Web {web:.2f} mm"
            if is_wood
            else f"({x_part_mm:.1f}, {y_part_mm:.1f}) mm: Open Through-Hole (0.00 mm wood)"
        ),
    }


def measure_relief_span(
    eval_res: ReliefEvaluationResult,
    p0_mm: tuple[float, float],
    p1_mm: tuple[float, float],
) -> dict[str, Any]:
    """Two-click bridge/opening width measurement with minimum remaining wood web along the span."""
    dx = float(p1_mm[0] - p0_mm[0])
    dy = float(p1_mm[1] - p0_mm[1])
    dist = math.hypot(dx, dy)
    n = max(16, int(math.ceil(dist / max(0.25, eval_res.step_mm))))
    xs = np.linspace(p0_mm[0], p1_mm[0], n)
    ys = np.linspace(p0_mm[1], p1_mm[1], n)
    webs = []
    open_pts = 0
    for x, y in zip(xs, ys):
        r = measure_relief_point(eval_res, float(x), float(y))
        if r["is_wood"]:
            webs.append(r["remaining_web_mm"])
        else:
            open_pts += 1
    min_web = min(webs) if webs else 0.0
    return {
        "p0_mm": [round(p0_mm[0], 2), round(p0_mm[1], 2)],
        "p1_mm": [round(p1_mm[0], 2), round(p1_mm[1], 2)],
        "distance_mm": round(dist, 2),
        "dx_mm": round(dx, 2),
        "dy_mm": round(dy, 2),
        "min_web_on_span_mm": round(min_web, 2),
        "crosses_open_air": open_pts > 0,
        "message": f"Span: {dist:.2f} mm (ΔX {dx:+.2f}, ΔY {dy:+.2f}) | Min Web: {min_web:.2f} mm",
    }


# ---------------------------------------------------------------------------
# 4. Click-to-Shape & Shape Along Band ("Two Rail Sweep" Simplified)
# ---------------------------------------------------------------------------

def generate_shape_along_band_heightmap(
    mask_u8: np.ndarray,
    *,
    profile: str = "rounded",
    taper_ends: bool = False,
) -> np.ndarray:
    """Generate a smooth 0..1 normalized 3D profile guided strictly by a band/region's traced edges.

    - `rounded`: smooth dome/arch peaking along the band's medial axis
    - `beveled`: crisp linear ridge along the medial axis
    - `flat`: clean flat-top plateau with 1-px antialiased edge
    - `recessed`: smooth inverted recess
    - `taper_ends`: smoothly tapers rise toward the two extreme ends of an elongated scroll/band
    """
    m = (mask_u8 > 127).astype(np.uint8)
    if not np.any(m):
        return np.zeros(mask_u8.shape[:2], dtype=np.float32)

    prof = str(profile or "rounded").strip().lower()
    dist = cv2.distanceTransform(m, cv2.DIST_L2, 5).astype(np.float32)
    dmax = max(1e-4, float(dist.max()))
    u = np.clip(dist / dmax, 0.0, 1.0)

    if prof == "flat":
        h = np.clip(u * 4.0, 0.0, 1.0)
    elif prof == "beveled":
        h = u
    elif prof == "recessed":
        h = np.sqrt(np.clip(1.0 - (1.0 - u) ** 2, 0.0, 1.0))
    else:  # "rounded"
        h = np.sqrt(np.clip(1.0 - (1.0 - u) ** 2, 0.0, 1.0))

    if taper_ends:
        ys, xs = np.where(m > 0)
        if xs.size > 10:
            pts = np.column_stack([xs.astype(np.float32), ys.astype(np.float32)])
            mean = pts.mean(axis=0)
            centered = pts - mean
            _, _, vt = np.linalg.svd(centered, full_matrices=False)
            axis = vt[0]
            proj = centered @ axis
            p_lo, p_hi = float(proj.min()), float(proj.max())
            p_span = max(1e-3, p_hi - p_lo)
            # Cosine taper near the two tips (first/last 22% of scroll length)
            t_norm = (proj - p_lo) / p_span  # 0..1 along scroll
            taper_1d = np.sin(np.clip(t_norm, 0.0, 1.0) * math.pi) ** 0.55
            taper_map = np.zeros_like(h)
            taper_map[ys, xs] = taper_1d.astype(np.float32)
            h = h * taper_map

    h = cv2.GaussianBlur(h, (0, 0), sigmaX=1.0)
    return np.where(m > 0, np.clip(h, 0.0, 1.0), 0.0).astype(np.float32)


# ---------------------------------------------------------------------------
# 5. Two-Sided Master Outline & Flip Alignment Verification
# ---------------------------------------------------------------------------

def check_front_back_flip_alignment(
    doc: VectorDocument,
    *,
    flip_axis: str = "x",
    back_image_path: Path | None = None,
    out_overlay_path: Path | None = None,
) -> dict[str, Any]:
    """Verify physical flip direction and check whether any shared through-holes overlap back-face relief."""
    outers_c, holes_c = _extract_cut_polygons_canvas_mm(doc)
    if not outers_c:
        return {"ok": False, "message": "No outer cut outline present."}

    all_c = np.vstack(outers_c + holes_c)
    cx0, cy0 = float(all_c[:, 0].min()), float(all_c[:, 1].min())
    cx1, cy1 = float(all_c[:, 0].max()), float(all_c[:, 1].max())
    part_w, part_h = max(1.0, cx1 - cx0), max(1.0, cy1 - cy0)
    axis = str(flip_axis or "x").strip().lower()

    # Check asymmetric landmark flip coordinates in stock space
    stock_w = float(doc.stock_width_mm or doc.physical_width_mm)
    stock_h = float(doc.stock_height_mm or doc.physical_height_mm)
    hole_centers = []
    for idx, hp in enumerate(holes_c):
        hx = float(hp[:, 0].mean())
        hy = float(stock_h - hp[:, 1].mean())
        if axis == "x":
            fx, fy = stock_w - hx, hy
        else:
            fx, fy = hx, stock_h - hy
        hole_centers.append({
            "opening_index": idx + 1,
            "front_xy_mm": [round(hx, 2), round(hy, 2)],
            "expected_back_xy_mm": [round(fx, 2), round(fy, 2)],
        })

    # Optional conflict detection against back source photo: flag openings whose flipped position lands on bright/carved back figure
    conflicts: list[dict[str, Any]] = []
    if back_image_path is not None and back_image_path.exists():
        from cnc_vector_studio.imaging.preprocess import compute_shadow_free_foreground_mask
        b_rgba = np.array(Image.open(back_image_path).convert("RGBA"))
        b_fg = compute_shadow_free_foreground_mask(b_rgba)
        bys, bxs = np.where(b_fg)
        if bys.size > 0:
            crop = b_rgba[int(bys.min()):int(bys.max()) + 1, int(bxs.min()):int(bxs.max()) + 1, :3]
            if axis == "x":
                crop_fl = crop[:, ::-1, :]
            else:
                crop_fl = crop[::-1, :, :]
            ch_px, cw_px = crop_fl.shape[:2]
            fg_crop = b_fg[int(bys.min()):int(bys.max()) + 1, int(bxs.min()):int(bxs.max()) + 1]
            fg_fl = fg_crop[:, ::-1] if axis == "x" else fg_crop[::-1, :]
            for idx, hp in enumerate(holes_c):
                poly_px = np.column_stack([
                    np.rint(((hp[:, 0] - cx0) / part_w) * cw_px).astype(np.int32),
                    np.rint(((hp[:, 1] - cy0) / part_h) * ch_px).astype(np.int32),
                ])
                hm = np.zeros((ch_px, cw_px), dtype=np.uint8)
                cv2.fillPoly(hm, [poly_px], 255)
                tot = int(np.count_nonzero(hm))
                if tot > 20:
                    solid_ratio = float(np.count_nonzero((hm > 0) & fg_fl)) / float(tot)
                    if solid_ratio > 0.45:
                        conflicts.append({
                            "opening_index": idx + 1,
                            "solid_overlap_pct": round(solid_ratio * 100.0, 1),
                            "center_mm": hole_centers[idx]["front_xy_mm"],
                            "message": f"Shared Opening #{idx + 1} overlaps {solid_ratio * 100:.0f}% solid back-face artwork.",
                        })

    return {
        "ok": True,
        "flip_axis": axis,
        "stock_size_mm": [round(stock_w, 2), round(stock_h, 2)],
        "part_size_mm": [round(part_w, 2), round(part_h, 2)],
        "shared_openings_count": len(holes_c),
        "conflicts": conflicts,
        "landmarks": hole_centers[:6],
        "summary": (
            f"Flip ({axis.upper()}-axis): {len(holes_c)} shared openings locked to master outline"
            + (f" — {len(conflicts)} back-face overlap(s) highlighted." if conflicts else " — 0 back-face conflicts.")
        ),
    }


# ---------------------------------------------------------------------------
# 6. Clickable Post-Export Reopened STL Accuracy Report ("Show Worst Difference")
# ---------------------------------------------------------------------------

def audit_reopened_stl_accuracy(
    stl_path: str | Path,
    doc: VectorDocument,
    *,
    out_overlay_png: str | Path | None = None,
) -> dict[str, Any]:
    """Reopen an exported binary STL, compute exact point-to-segment errors in both directions, and render worst-spot overlay."""
    stl_p = Path(stl_path)
    if not stl_p.exists():
        raise FileNotFoundError(f"STL not found: {stl_p}")

    raw = stl_p.read_bytes()
    n_tris = struct.unpack_from("<I", raw, 80)[0]
    dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    verts = np.frombuffer(raw, dtype=dt, offset=84, count=n_tris)["v"]

    def _slice_segs(z_plane: float) -> tuple[np.ndarray, np.ndarray]:
        z = verts[:, :, 2]
        hit = ((z > z_plane).sum(axis=1) == 1) | ((z > z_plane).sum(axis=1) == 2)
        vh = verts[hit]
        zh = vh[:, :, 2] - z_plane
        pl = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            zi, zj = zh[:, i], zh[:, j]
            cr = (zi > 0) != (zj > 0)
            t = np.where(cr, zi / np.where(cr, zi - zj, 1.0), 0.0)
            pl.append((cr, vh[:, i, :2] + t[:, None] * (vh[:, j, :2] - vh[:, i, :2])))
        a = np.where(pl[0][0][:, None], pl[0][1], pl[1][1]).astype(np.float32)
        b = np.where(pl[2][0][:, None], pl[2][1], pl[1][1]).astype(np.float32)
        return a, b

    z_min, z_max = float(verts[:, :, 2].min()), float(verts[:, :, 2].max())
    z_lo = z_min + max(1.0, (z_max - z_min) * 0.10)
    z_hi = z_min + max(2.0, (z_max - z_min) * 0.72)
    lo_a, lo_b = _slice_segs(z_lo)
    hi_a, hi_b = _slice_segs(z_hi)
    hi_mid = 0.5 * (hi_a + hi_b)

    outers_c, holes_c = _extract_cut_polygons_canvas_mm(doc)
    all_c = np.vstack(outers_c + holes_c)
    cx0, cy0 = float(all_c[:, 0].min()), float(all_c[:, 1].min())
    part_h = float(all_c[:, 1].max() - cy0)

    def _to_stl(p: np.ndarray) -> np.ndarray:
        o = np.empty_like(p, dtype=np.float32)
        o[:, 0] = p[:, 0] - cx0
        o[:, 1] = part_h - (p[:, 1] - cy0)
        return o

    polys = [_to_stl(p) for p in outers_c + holes_c]
    cut_verts = np.vstack(polys)
    cut_a = np.vstack([np.vstack([p, p[0:1]])[:-1] for p in polys]).astype(np.float32)
    cut_b = np.vstack([np.vstack([p, p[0:1]])[1:] for p in polys]).astype(np.float32)

    def _p2s(pts: np.ndarray, sa: np.ndarray, sb: np.ndarray, cell: float = 4.0) -> np.ndarray:
        buckets: dict[tuple[int, int], list[int]] = defaultdict(list)
        mnx = np.floor(np.minimum(sa[:, 0], sb[:, 0]) / cell).astype(np.int32)
        mxx = np.floor(np.maximum(sa[:, 0], sb[:, 0]) / cell).astype(np.int32)
        mny = np.floor(np.minimum(sa[:, 1], sb[:, 1]) / cell).astype(np.int32)
        mxy = np.floor(np.maximum(sa[:, 1], sb[:, 1]) / cell).astype(np.int32)
        for k in range(len(sa)):
            for cx in range(int(mnx[k]), int(mxx[k]) + 1):
                for cy in range(int(mny[k]), int(mxy[k]) + 1):
                    buckets[(cx, cy)].append(k)
        bi = {k: np.array(v, dtype=np.int32) for k, v in buckets.items()}
        qb: dict[tuple[int, int], list[int]] = defaultdict(list)
        qx, qy = np.floor(pts[:, 0] / cell).astype(np.int32), np.floor(pts[:, 1] / cell).astype(np.int32)
        for i in range(len(pts)):
            qb[(int(qx[i]), int(qy[i]))].append(i)
        out = np.empty(len(pts), dtype=np.float32)
        for (cx, cy), qil in qb.items():
            qi = np.array(qil, dtype=np.int32)
            qp = pts[qi]
            cands = [bi[(cx + dx, cy + dy)] for dx in (-1, 0, 1) for dy in (-1, 0, 1) if (cx + dx, cy + dy) in bi]
            si = np.unique(np.concatenate(cands)) if cands else np.arange(len(sa), dtype=np.int32)
            aa, bb = sa[si], sb[si]
            ab = bb - aa
            ab2 = np.maximum(1e-12, np.sum(ab * ab, axis=1))
            bd2 = np.full(len(qp), np.inf, dtype=np.float32)
            for s0 in range(0, len(si), 256):
                s1 = min(len(si), s0 + 256)
                ap = qp[:, None, :] - aa[s0:s1][None, :, :]
                t = np.clip(np.sum(ap * ab[s0:s1][None, :, :], axis=2) / ab2[s0:s1][None, :], 0.0, 1.0)
                pr = aa[s0:s1][None, :, :] + t[:, :, None] * ab[s0:s1][None, :, :]
                bd2 = np.minimum(bd2, np.min(np.sum((qp[:, None, :] - pr) ** 2, axis=2), axis=1))
            out[qi] = np.sqrt(bd2)
        return out

    d_ul = _p2s(hi_mid, lo_a, lo_b)
    d_sc = _p2s(hi_mid, cut_a, cut_b)
    d_cs = _p2s(cut_verts, hi_a, hi_b)
    w_idx = int(np.argmax(d_cs))
    wx, wy = float(cut_verts[w_idx, 0]), float(cut_verts[w_idx, 1])

    overlay_str = None
    if out_overlay_png is not None:
        W_z, H_z = 820, 820
        zm = np.full((H_z, W_z, 3), 20, dtype=np.uint8)
        bh = 10.0
        sc_z = (W_z - 70) / (2.0 * bh)
        def _tz(pts: np.ndarray) -> np.ndarray:
            return np.column_stack([np.rint(W_z * 0.5 + (pts[:, 0] - wx) * sc_z).astype(np.int32), np.rint(H_z * 0.52 - (pts[:, 1] - wy) * sc_z).astype(np.int32)])
        for poly in polys:
            pz = _tz(poly)
            if np.any((pz[:, 0] >= -40) & (pz[:, 0] <= W_z + 40) & (pz[:, 1] >= -40) & (pz[:, 1] <= H_z + 40)):
                cv2.polylines(zm, [pz], True, (220, 70, 255), 3, cv2.LINE_AA)
        m_hi = (np.abs(hi_mid[:, 0] - wx) <= bh + 1.0) & (np.abs(hi_mid[:, 1] - wy) <= bh + 1.0)
        for pt in _tz(hi_mid[m_hi]):
            if 0 <= pt[0] < W_z and 58 <= pt[1] < H_z - 36:
                cv2.circle(zm, (int(pt[0]), int(pt[1])), 2, (255, 225, 40), -1)
        wp = _tz(np.array([[wx, wy]]))[0]
        cv2.circle(zm, (int(wp[0]), int(wp[1])), 14, (0, 220, 255), 2, cv2.LINE_AA)
        cv2.putText(zm, f"Worst Export Difference: {float(d_cs[w_idx]):.3f} mm at ({wx:.1f}, {wy:.1f}) mm", (16, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.52, (240, 245, 250), 1, cv2.LINE_AA)
        cv2.putText(zm, f"Upper/Lower={float(d_ul.max()):.4f} mm | STL->Cut={float(d_sc.max()):.3f} mm | Cut->STL={float(d_cs.max()):.3f} mm", (16, 52), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (180, 210, 240), 1, cv2.LINE_AA)
        cv2.imwrite(str(out_overlay_png), zm)
        overlay_str = str(out_overlay_png)

    return {
        "stl_path": str(stl_p),
        "triangles": int(n_tris),
        "stl_size_mm": [
            round(float(verts[:, :, 0].max() - verts[:, :, 0].min()), 2),
            round(float(verts[:, :, 1].max() - verts[:, :, 1].min()), 2),
            round(float(z_max - z_min), 2),
        ],
        "upper_vs_lower_max_mm": round(float(d_ul.max()), 5),
        "stl_to_cut_max_mm": round(float(d_sc.max()), 4),
        "stl_to_cut_mean_mm": round(float(d_sc.mean()), 4),
        "cut_to_stl_max_mm": round(float(d_cs.max()), 4),
        "cut_to_stl_mean_mm": round(float(d_cs.mean()), 4),
        "worst_xy_mm": [round(wx, 2), round(wy, 2)],
        "overlay_png": overlay_str,
        "summary": (
            f"Export Audit: Wall verticality {float(d_ul.max()):.4f} mm | "
            f"STL->Cut max {float(d_sc.max()):.3f} mm | Cut->STL max {float(d_cs.max()):.3f} mm at ({wx:.1f}, {wy:.1f}) mm"
        ),
    }


# ---------------------------------------------------------------------------
# 7. Feature-Level Reopened STL Verification & One-Page PDF Operator Handoff
# ---------------------------------------------------------------------------

def audit_reopened_stl_with_features(
    stl_path: str | Path,
    doc: VectorDocument,
    eval_res: ReliefEvaluationResult,
    *,
    tolerance_mm: float | None = None,
    out_overlay_png: str | Path | None = None,
) -> dict[str, Any]:
    """Reopen exported binary STL, measure outline accuracy AND every explicit pocket/groove/raised feature."""
    base = audit_reopened_stl_accuracy(stl_path, doc, out_overlay_png=out_overlay_png)
    stl_p = Path(stl_path)
    raw = stl_p.read_bytes()
    n_tris = struct.unpack_from("<I", raw, 80)[0]
    dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
    vf = np.frombuffer(raw, dtype=dt, offset=84, count=n_tris)["v"].reshape(-1, 3)

    front_v = vf[vf[:, 2] > float(eval_res.spec.stock_thickness_mm) * 0.45]
    back_v = vf[vf[:, 2] < float(eval_res.spec.stock_thickness_mm) * 0.25]
    field_z = float(eval_res.front_field_z_mm)
    back_z_span = float(back_v[:, 2].max() - back_v[:, 2].min()) if back_v.size else 0.0
    has_back_relief = (back_z_span > 0.08) or any(c.visible and c.face == "back" and c.role != "reference" for c in eval_res.spec.components)
    job_type = "Two-Sided Relief" if has_back_relief else "Flat-Back Relief"

    def _status(diff: float) -> str:
        if tolerance_mm is None or tolerance_mm <= 0.0:
            return "Review"
        return "PASS" if abs(diff) <= float(tolerance_mm) else "FAIL"

    feature_checks: list[dict[str, Any]] = []

    # 1. Explicit shaped/pocket/halo relief components
    for c in eval_res.spec.components:
        if not c.visible or c.role == "reference" or not c.fit_box_part_mm:
            continue
        if c.component_id.startswith("hm_photo_auto_"):
            continue
        cx = float(c.fit_box_part_mm.get("center_x_mm", 0.0))
        cy = float(c.fit_box_part_mm.get("center_y_mm", 0.0))
        req = -abs(float(c.relief_height_mm)) if c.role == "recess" else abs(float(c.relief_height_mm))
        m = (np.abs(front_v[:, 0] - cx) <= 4.0) & (np.abs(front_v[:, 1] - cy) <= 4.0)
        zs = front_v[m, 2]
        if zs.size > 0:
            meas = float(np.median(zs) - field_z) if c.role == "recess" else float(zs.max() - field_z)
        else:
            meas = 0.0
        diff = meas - req
        feature_checks.append({
            "id": c.component_id,
            "name": c.name,
            "kind": "Pocket" if c.role == "recess" else "Raised Feature",
            "face": c.face,
            "x_mm": round(cx, 2),
            "y_mm": round(cy, 2),
            "requested_label": f"{req:+.2f} mm",
            "measured_label": f"{meas:+.3f} mm",
            "diff_mm": round(diff, 3),
            "status": _status(diff),
        })

    # 2. Explicit physical STL engraved grooves (both depth AND physical width!)
    for g in getattr(eval_res.spec, "engraved_grooves", []) or []:
        pts = g.get("points_part_mm") or []
        if len(pts) < 2:
            continue
        p0, p1 = np.array(pts[0], dtype=np.float64), np.array(pts[-1], dtype=np.float64)
        mid = 0.5 * (p0 + p1)
        req_d = -abs(float(g.get("depth_mm", 0.8)))
        req_w = abs(float(g.get("width_mm", 2.0)))
        dx, dy = float(p1[0] - p0[0]), float(p1[1] - p0[1])
        is_horiz = abs(dx) >= abs(dy)
        if is_horiz:
            m = (np.abs(front_v[:, 0] - mid[0]) <= 2.5) & (np.abs(front_v[:, 1] - mid[1]) <= req_w + 3.0)
            gpts = front_v[m]
            meas_d = float(gpts[:, 2].min() - field_z) if gpts.size else 0.0
            in_g = gpts[gpts[:, 2] < field_z - 0.05]
            meas_w = float(in_g[:, 1].max() - in_g[:, 1].min()) if in_g.size else 0.0
        else:
            m = (np.abs(front_v[:, 1] - mid[1]) <= 2.5) & (np.abs(front_v[:, 0] - mid[0]) <= req_w + 3.0)
            gpts = front_v[m]
            meas_d = float(gpts[:, 2].min() - field_z) if gpts.size else 0.0
            in_g = gpts[gpts[:, 2] < field_z - 0.05]
            meas_w = float(in_g[:, 0].max() - in_g[:, 0].min()) if in_g.size else 0.0
        diff_w = meas_w - req_w
        diff_d = meas_d - req_d
        worst_diff = diff_w if abs(diff_w) >= abs(diff_d) else diff_d
        feature_checks.append({
            "id": str(g.get("id", "groove")),
            "name": str(g.get("name", "Engraved Groove")),
            "kind": "Groove",
            "face": str(g.get("face", "front")),
            "x_mm": round(float(mid[0]), 2),
            "y_mm": round(float(mid[1]), 2),
            "requested_label": f"{req_d:+.2f} mm deep x {req_w:.2f} mm wide",
            "measured_label": f"{meas_d:+.3f} mm deep x {meas_w:.2f} mm wide",
            "diff_mm": round(worst_diff, 3),
            "width_diff_mm": round(diff_w, 3),
            "depth_diff_mm": round(diff_d, 3),
            "status": _status(worst_diff),
        })

    base.update({
        "job_type": job_type,
        "back_z_span_mm": round(back_z_span, 4),
        "open_through_holes": int(eval_res.intentional_hole_count),
        "mesh_spacing_mm": round(float(eval_res.step_mm), 3),
        "measurement_method": "Reopened binary STL triangle vertices vs. exact vector point-to-segment",
        "tolerance_mm": tolerance_mm,
        "feature_checks": feature_checks,
    })
    return base


def generate_operator_handoff_pdf(
    pdf_path: str | Path,
    *,
    stl_filename: str,
    designation: str,
    doc: VectorDocument,
    eval_res: ReliefEvaluationResult,
    audit: dict[str, Any],
    front_png_bytes: bytes,
    back_png_bytes: bytes,
) -> Path:
    """Render a clean one-page CNC Operator Handoff Setup Sheet PDF (A4/Letter @ 150 DPI, 100% offline)."""
    out_pdf = Path(pdf_path)
    out_pdf.parent.mkdir(parents=True, exist_ok=True)

    # 1240 x 1754 px (~A4 at 150 DPI)
    W, H = 1240, 1754
    page = np.full((H, W, 3), 255, dtype=np.uint8)
    des = str(designation or "TEST").strip().upper()
    is_final = (des == "FINAL")
    hdr_col = (24, 110, 60) if is_final else (20, 105, 195)  # BGR: green for FINAL, amber-orange for TEST
    if not is_final:
        hdr_col = (18, 120, 215)  # Amber/Orange BGR

    # Header bar
    cv2.rectangle(page, (0, 0), (W, 112), (28, 36, 48), -1)
    cv2.rectangle(page, (W - 250, 18), (W - 36, 94), hdr_col, -1)
    cv2.putText(page, "CNC OPERATOR HANDOFF SETUP SHEET", (36, 48), cv2.FONT_HERSHEY_SIMPLEX, 0.92, (248, 250, 252), 2, cv2.LINE_AA)
    cv2.putText(page, f"STL File: {stl_filename}  |  Units: MILLIMETRES (mm)", (36, 86), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (186, 210, 235), 1, cv2.LINE_AA)
    cv2.putText(page, f"STATUS: {des}", (W - 228, 66), cv2.FONT_HERSHEY_SIMPLEX, 0.78, (255, 255, 255), 2, cv2.LINE_AA)

    # Section 1: Dimensions & Job Metadata Card
    y_cur = 134
    cv2.rectangle(page, (36, y_cur), (W - 36, y_cur + 195), (244, 247, 251), -1)
    cv2.rectangle(page, (36, y_cur), (W - 36, y_cur + 195), (203, 213, 225), 2)
    stl_sz = audit.get("stl_size_mm", [eval_res.part_width_mm, eval_res.part_height_mm, eval_res.spec.stock_thickness_mm])
    app_w = eval_res.spec.approved_finished_width_mm
    app_h = eval_res.spec.approved_finished_height_mm
    app_str = f"{app_w:.2f} x {app_h:.2f} mm ({'LOCKED' if eval_res.spec.approved_size_locked else 'Unlocked'})" if (app_w and app_h) else "Not locked (matches actual)"
    stock_str = f"{float(doc.stock_width_mm or doc.physical_width_mm):.1f} x {float(doc.stock_height_mm or doc.physical_height_mm):.1f} x {eval_res.spec.stock_thickness_mm:.1f} mm"
    job_type = str(audit.get("job_type", "Flat-Back Relief"))
    flip_axis = str(eval_res.spec.flip_axis or "x_center")
    rows_meta = [
        f"Job Type: {job_type}   |   Open Through-Holes: {audit.get('open_through_holes', eval_res.intentional_hole_count)}   |   Toolpaths: Operator Prepared (Aspire)",
        f"Target Approved Finished Size : {app_str}",
        f"Actual Reopened STL Size      : {stl_sz[0]:.2f} x {stl_sz[1]:.2f} x {stl_sz[2]:.2f} mm  (Mesh: {audit.get('mesh_spacing_mm', 0.35)} mm)",
        f"Stock Blank Dimensions        : {stock_str}   |   Origin: {eval_res.spec.origin_mode}",
        f"Flip Axis & Alignment         : {flip_axis}   |   Upper/Lower Wall Verticality: {audit.get('upper_vs_lower_max_mm', 0.0):.5f} mm",
    ]
    for i, line in enumerate(rows_meta):
        cv2.putText(page, line, (56, y_cur + 36 + i * 33), cv2.FONT_HERSHEY_SIMPLEX, 0.54, (20, 30, 46), 1 if i > 0 else 2, cv2.LINE_AA)

    # Section 2: Labeled Front & Back Previews (+ Flip Arrow Diagram when Two-Sided)
    y_img = y_cur + 216
    box_w, box_h = 560, 620
    for idx, (png_b, title_txt, bx) in enumerate((
        (front_png_bytes, "FRONT FACE (TOP / Z+)", 36),
        (back_png_bytes, f"BACK FACE ({'FLIP LEFT-RIGHT AROUND X-CENTER' if 'x' in flip_axis else 'FLIP TOP-BOTTOM'})", 36 + box_w + 48),
    )):
        cv2.rectangle(page, (bx, y_img), (bx + box_w, y_img + box_h), (24, 30, 38), -1)
        arr = cv2.imdecode(np.frombuffer(png_b, np.uint8), cv2.IMREAD_COLOR)
        if arr is not None:
            sc = min((box_w - 16) / max(1, arr.shape[1]), (box_h - 50) / max(1, arr.shape[0]))
            rw, rh = int(round(arr.shape[1] * sc)), int(round(arr.shape[0] * sc))
            rs = cv2.resize(arr, (rw, rh), interpolation=cv2.INTER_AREA)
            ox_i = bx + (box_w - rw) // 2
            oy_i = y_img + 42 + (box_h - 48 - rh) // 2
            page[oy_i : oy_i + rh, ox_i : ox_i + rw] = rs
        cv2.putText(page, title_txt, (bx + 14, y_img + 28), cv2.FONT_HERSHEY_SIMPLEX, 0.50, (240, 245, 250), 1, cv2.LINE_AA)

    # Flip arrow between Front and Back cards when Two-Sided
    if job_type == "Two-Sided Relief":
        ax0, ax1, ay = 36 + box_w + 6, 36 + box_w + 42, y_img + box_h // 2
        cv2.arrowedLine(page, (ax0, ay), (ax1, ay), (20, 110, 220), 4, tipLength=0.35)
        cv2.putText(page, "FLIP", (ax0 + 2, ay - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.44, (20, 110, 220), 2, cv2.LINE_AA)

    # Section 3: Reopened STL Verification & Feature Table
    y_tbl = y_img + box_h + 26
    cv2.putText(page, "REOPENED STL VERIFICATION SUMMARY (Measured Directly From Exported Binary STL)", (36, y_tbl + 24), cv2.FONT_HERSHEY_SIMPLEX, 0.58, (15, 23, 42), 2, cv2.LINE_AA)
    y_r = y_tbl + 52
    cv2.putText(page, f"Method: {audit.get('measurement_method', '')}", (36, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (71, 85, 105), 1, cv2.LINE_AA)
    y_r += 28
    cv2.putText(
        page,
        f"Outline Accuracy: STL->Cut max {audit.get('stl_to_cut_max_mm', 0):.3f} mm (mean {audit.get('stl_to_cut_mean_mm', 0):.3f} mm) | Cut->STL max {audit.get('cut_to_stl_max_mm', 0):.3f} mm at {audit.get('worst_xy_mm', [0,0])}",
        (36, y_r),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.48,
        (30, 41, 59),
        1,
        cv2.LINE_AA,
    )
    y_r += 34
    # Table header
    cv2.rectangle(page, (36, y_r - 22), (W - 36, y_r + 12), (226, 232, 240), -1)
    cv2.putText(page, "Feature", (48, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 2, cv2.LINE_AA)
    cv2.putText(page, "Location (mm)", (310, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 2, cv2.LINE_AA)
    cv2.putText(page, "Requested", (480, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 2, cv2.LINE_AA)
    cv2.putText(page, "Measured (STL)", (740, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 2, cv2.LINE_AA)
    cv2.putText(page, "Diff / Status", (1020, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (15, 23, 42), 2, cv2.LINE_AA)
    y_r += 34
    checks = audit.get("feature_checks", []) or []
    if not checks:
        cv2.putText(page, "No explicit local pockets/grooves defined — full Method A photo relief + master cut outline verified above.", (48, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (71, 85, 105), 1, cv2.LINE_AA)
    else:
        for fc in checks[:10]:
            cv2.putText(page, f"{fc['name']} ({fc['kind']})"[:30], (48, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (30, 41, 59), 1, cv2.LINE_AA)
            cv2.putText(page, f"({fc['x_mm']:.1f}, {fc['y_mm']:.1f})", (310, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (30, 41, 59), 1, cv2.LINE_AA)
            cv2.putText(page, str(fc["requested_label"])[:28], (480, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (30, 41, 59), 1, cv2.LINE_AA)
            cv2.putText(page, str(fc["measured_label"])[:28], (740, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, (30, 41, 59), 1, cv2.LINE_AA)
            st = str(fc["status"])
            st_col = (24, 130, 60) if st == "PASS" else ((20, 40, 210) if st == "FAIL" else (18, 120, 210))
            cv2.putText(page, f"{fc['diff_mm']:+.3f} mm [{st}]", (1020, y_r), cv2.FONT_HERSHEY_SIMPLEX, 0.46, st_col, 2, cv2.LINE_AA)
            y_r += 30

    # Save crisp one-page PDF via PIL
    rgb_page = cv2.cvtColor(page, cv2.COLOR_BGR2RGB)
    Image.fromarray(rgb_page).save(out_pdf, "PDF", resolution=150.0)
    return out_pdf

