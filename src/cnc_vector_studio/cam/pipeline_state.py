"""
Unified revisioned Project-to-CAM pipeline state, invalidation, probe, and comparison helpers.

Keeps artwork vectors, 3D assembly components, relief region edits, CAM setup/operations,
and volumetric toolpath simulation synchronized through explicit monotonic revisions.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import re
from typing import Any
import numpy as np


PIPELINE_STAGES = ("geometry", "assembly", "regions", "setup")

RELIEF_OP_KEYWORDS = (
    "3d",
    "rough",
    "finish",
    "rest",
    "relief",
    "vcarve",
    "sculpture",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _safe_int(val: Any, default: int = 1) -> int:
    try:
        v = int(val)
        return max(1, v)
    except Exception:
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except Exception:
        return default


def ensure_pipeline_revisions(doc: Any) -> dict[str, Any]:
    """Ensure `doc.relief_model['pipeline_revisions']` exists with valid integer revisions."""
    rm = getattr(doc, "relief_model", None)
    if not isinstance(rm, dict):
        rm = {}
        try:
            doc.relief_model = rm
        except Exception:
            pass

    revs = rm.get("pipeline_revisions")
    if not isinstance(revs, dict):
        revs = {}
        rm["pipeline_revisions"] = revs

    revs["geometry_rev"] = _safe_int(revs.get("geometry_rev", 1), 1)
    revs["assembly_rev"] = _safe_int(revs.get("assembly_rev", 1), 1)
    revs["regions_rev"] = _safe_int(revs.get("regions_rev", 1), 1)
    revs["setup_rev"] = _safe_int(revs.get("setup_rev", 1), 1)
    if not revs.get("updated_at"):
        revs["updated_at"] = _utc_now_iso()
    if not revs.get("last_stage"):
        revs["last_stage"] = "init"
    return revs


def get_pipeline_revisions(doc: Any) -> dict[str, Any]:
    """Return a copy of the document's pipeline revisions."""
    return dict(ensure_pipeline_revisions(doc))


def is_relief_operation(op: Any) -> bool:
    """Return True if an operation depends on 3D relief heightmaps (assembly/regions)."""
    if isinstance(op, dict):
        op_type = str(op.get("op_kind") or op.get("op_type") or "").lower()
        name = str(op.get("name", "") or "").lower()
        role = str(op.get("role", "") or "").lower()
        proj3d = bool(op.get("project_onto_3d", False))
    else:
        op_type = str(getattr(op, "op_kind", "") or getattr(op, "op_type", "") or "").lower()
        name = str(getattr(op, "name", "") or "").lower()
        role = str(getattr(op, "role", "") or "").lower()
        proj3d = bool(getattr(op, "project_onto_3d", False))

    if proj3d:
        return True
    # Prefer the operation kind.  Do not use unrestricted substring matching:
    # "through" contains "rough" and previously caused ordinary through-hole
    # cuts to be classified as 3D roughing operations.
    if op_type.startswith("3d") or op_type.startswith(("relief", "vcarve", "sculpture")):
        return True
    words = set(re.findall(r"[a-z0-9]+", f"{name} {role}"))
    return bool(words & {
        "3d", "rough", "roughing", "finish", "finishing", "rest",
        "relief", "vcarve", "sculpture",
    })


def op_revision_signature(doc: Any, op: Any) -> str:
    """
    Build a deterministic revision signature for a single CAM operation.
    Any change to relevant project stages or key op parameters invalidates this signature.
    """
    revs = ensure_pipeline_revisions(doc)
    if isinstance(op, dict):
        face = str(op.get("face", "front") or "front").lower()
        op_type = str(op.get("op_kind") or op.get("op_type") or "")
        depth = _safe_float(op.get("target_depth_mm", op.get("cut_depth_mm", 0.0)), 0.0)
        start_d = _safe_float(op.get("start_depth_mm", 0.0), 0.0)
        tool_id = str(op.get("tool_id") or op.get("tool_number") or "T1")
        stepover = _safe_float(op.get("stepover_pct", 0.0), 0.0)
        stepdown = _safe_float(op.get("pass_depth_mm", op.get("stepdown_mm", 0.0)), 0.0)
        sel_ids = ",".join(str(x) for x in (op.get("selected_path_ids") or []))
    else:
        face = str(getattr(op, "face", "front") or "front").lower()
        op_type = str(getattr(op, "op_kind", "") or getattr(op, "op_type", "") or "")
        depth = _safe_float(getattr(op, "target_depth_mm", getattr(op, "cut_depth_mm", 0.0)), 0.0)
        start_d = _safe_float(getattr(op, "start_depth_mm", 0.0), 0.0)
        tool_id = str(getattr(op, "tool_id", getattr(op, "tool_number", "T1")) or "T1")
        stepover = _safe_float(getattr(op, "stepover_pct", 0.0), 0.0)
        stepdown = _safe_float(getattr(op, "pass_depth_mm", getattr(op, "stepdown_mm", 0.0)), 0.0)
        sel_ids = ",".join(str(x) for x in (getattr(op, "selected_path_ids", []) or []))

    parts = [
        f"g={revs['geometry_rev']}",
        f"s={revs['setup_rev']}",
        f"f={face}",
        f"t={op_type}",
        f"d={depth:.3f}",
        f"sd0={start_d:.3f}",
        f"tool={tool_id}",
        f"so={stepover:.2f}",
        f"pd={stepdown:.3f}",
    ]
    if is_relief_operation(op):
        parts.insert(1, f"a={revs['assembly_rev']}")
        parts.insert(2, f"r={revs['regions_rev']}")
    if sel_ids:
        parts.append("sel=" + hashlib.sha1(sel_ids.encode("utf-8")).hexdigest()[:8])
    return "|".join(parts)


def is_operation_stale(doc: Any, op: Any) -> bool:
    """Return True if an already-calculated operation is stale relative to current revisions."""
    if isinstance(op, dict):
        status = str(op.get("status", "pending") or "pending").lower()
        calc_rev = str(op.get("calculated_rev", "") or "")
    else:
        status = str(getattr(op, "status", "pending") or "pending").lower()
        calc_rev = str(getattr(op, "calculated_rev", "") or "")
    if status == "stale":
        return True
    if status in ("calculated", "sim_pass", "sim_issues"):
        if not calc_rev:
            return False
        return calc_rev != op_revision_signature(doc, op)
    return False


def mark_dependent_operations_stale(doc: Any, stage: str) -> int:
    """
    Mark existing calculated/simulated CAM operations as `stale` when `stage` changes.
    Checks both `doc.relief_model['two_sided_setup']` and legacy `doc.two_sided_setup`.
    Returns count of operations invalidated.
    """
    stage_norm = str(stage or "").strip().lower()
    if stage_norm not in PIPELINE_STAGES:
        return 0

    candidates: list[Any] = []
    rm = getattr(doc, "relief_model", None)
    if isinstance(rm, dict) and rm.get("two_sided_setup") is not None:
        candidates.append(rm.get("two_sided_setup"))
    if getattr(doc, "two_sided_setup", None) is not None:
        candidates.append(getattr(doc, "two_sided_setup"))

    changed = 0
    for raw_setup in candidates:
        ops = raw_setup.get("operations", []) if isinstance(raw_setup, dict) else getattr(raw_setup, "operations", [])
        if not isinstance(ops, list):
            continue
        for op in ops:
            if stage_norm in ("assembly", "regions") and not is_relief_operation(op):
                continue
            if isinstance(op, dict):
                st = str(op.get("status", "pending") or "pending").lower()
                if st in ("calculated", "sim_pass", "sim_issues"):
                    op["status"] = "stale"
                    changed += 1
            else:
                st = str(getattr(op, "status", "pending") or "pending").lower()
                if st in ("calculated", "sim_pass", "sim_issues"):
                    op.status = "stale"
                    changed += 1
    return changed


def bump_revision(doc: Any, stage: str, invalidate_ops: bool = True) -> dict[str, Any]:
    """
    Increment one of (`geometry`, `assembly`, `regions`, `setup`) and optionally mark
    dependent CAM operations stale.
    """
    revs = ensure_pipeline_revisions(doc)
    stage_norm = str(stage or "setup").strip().lower()
    if stage_norm not in PIPELINE_STAGES:
        stage_norm = "setup"
    key = f"{stage_norm}_rev"
    revs[key] = _safe_int(revs.get(key, 1), 1) + 1
    revs["updated_at"] = _utc_now_iso()
    revs["last_stage"] = stage_norm
    if invalidate_ops:
        mark_dependent_operations_stale(doc, stage_norm)
    return dict(revs)


def composite_revision_tag(doc: Any) -> str:
    """Short human-readable revision string, e.g. `G1 · A2 · R1 · S1`."""
    revs = ensure_pipeline_revisions(doc)
    return (
        f"G{revs['geometry_rev']} · "
        f"A{revs['assembly_rev']} · "
        f"R{revs['regions_rev']} · "
        f"S{revs['setup_rev']}"
    )


def preview_cache_key(doc: Any, setup: Any = None) -> str:
    """
    Composite cache key for `ToolpathPreviewSession.ensure_initialized` covering
    stock dimensions, geometry/assembly/regions/setup revisions, and baked asset hashes.
    """
    sw = _safe_float(getattr(doc, "stock_width_mm", 0.0) or getattr(doc, "physical_width_mm", 400.0), 400.0)
    sh = _safe_float(getattr(doc, "stock_height_mm", 0.0) or getattr(doc, "physical_height_mm", 400.0), 400.0)
    sth = _safe_float(getattr(doc, "stock_thickness_mm", 25.0), 25.0)

    revs = ensure_pipeline_revisions(doc)
    rm = getattr(doc, "relief_model", {}) or {}
    if not isinstance(rm, dict):
        rm = {}
    asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
    f_sha = str(asm_meta.get("front_sha256", "") or "")[:8]
    b_sha = str(asm_meta.get("back_sha256", "") or "")[:8]

    reg_meta = rm.get("pro_depth_regions") if isinstance(rm.get("pro_depth_regions"), dict) else {}
    reg_sig = str(reg_meta.get("updated_at", "") or reg_meta.get("regions_sha256", "") or "")[:12]

    flip_ax = str(getattr(setup, "flip_axis", "x") or "x") if setup is not None else "x"
    return (
        f"{sw:.2f}x{sh:.2f}x{sth:.2f}|flip={flip_ax}|"
        f"g={revs['geometry_rev']}|a={revs['assembly_rev']}|"
        f"r={revs['regions_rev']}|s={revs['setup_rev']}|"
        f"fs={f_sha}|bs={b_sha}|rg={reg_sig}"
    )


def _sample_subpath_cad_points(
    sp: Any,
    *,
    mm_per_px: float,
    min_x_c: float,
    max_y_c: float,
    bezier_steps: int = 8,
) -> tuple[list[tuple[float, float]], bool]:
    """Convert a `SubpathRecord` into part-local Y-up CAD points `(x_mm, y_mm)` and closed flag."""
    segs = list(getattr(sp, "segments", []) or [])
    if not segs:
        # Support simple polygon objects if passed in tests
        pts_raw = list(getattr(sp, "points", []) or [])
        pts = [(float(pt[0]), float(pt[1])) for pt in pts_raw]
        is_c = bool(getattr(sp, "closed", False)) or (
            len(pts) >= 3
            and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-2
        )
        return pts, is_c

    pts: list[tuple[float, float]] = []
    for idx, seg in enumerate(segs):
        sx = float(seg.start[0]) * mm_per_px - min_x_c
        sy = max_y_c - float(seg.start[1]) * mm_per_px
        ex = float(seg.end[0]) * mm_per_px - min_x_c
        ey = max_y_c - float(seg.end[1]) * mm_per_px
        if idx == 0:
            pts.append((sx, sy))
        kind = str(getattr(seg, "kind", "line") or "line").lower()
        c1 = getattr(seg, "ctrl1", None)
        c2 = getattr(seg, "ctrl2", None)
        if kind in ("cubic", "bezier", "c") and c1 is not None and c2 is not None:
            c1x = float(c1[0]) * mm_per_px - min_x_c
            c1y = max_y_c - float(c1[1]) * mm_per_px
            c2x = float(c2[0]) * mm_per_px - min_x_c
            c2y = max_y_c - float(c2[1]) * mm_per_px
            for k in range(1, bezier_steps + 1):
                t = k / float(bezier_steps)
                mt = 1.0 - t
                px = mt**3 * sx + 3 * mt**2 * t * c1x + 3 * mt * t**2 * c2x + t**3 * ex
                py = mt**3 * sy + 3 * mt**2 * t * c1y + 3 * mt * t**2 * c2y + t**3 * ey
                pts.append((px, py))
        elif kind in ("quad", "q") and c1 is not None:
            c1x = float(c1[0]) * mm_per_px - min_x_c
            c1y = max_y_c - float(c1[1]) * mm_per_px
            for k in range(1, bezier_steps + 1):
                t = k / float(bezier_steps)
                mt = 1.0 - t
                px = mt**2 * sx + 2 * mt * t * c1x + t**2 * ex
                py = mt**2 * sy + 2 * mt * t * c1y + t**2 * ey
                pts.append((px, py))
        else:
            pts.append((ex, ey))

    closure_val = str(getattr(sp, "closure", "") or "").lower()
    is_closed = (
        bool(getattr(sp, "closed_explicitly", False))
        or "closed" in closure_val
        or (len(pts) >= 3 and ((pts[0][0] - pts[-1][0]) ** 2 + (pts[0][1] - pts[-1][1]) ** 2) ** 0.5 < 0.05)
    )
    return pts, is_closed


def _doc_artwork_transform(doc: Any) -> tuple[float, float, float, float, float]:
    """Return `(mm_per_px, min_x_c, max_y_c, part_w_mm, part_h_mm)` safely for any doc."""
    mp = max(1e-6, _safe_float(getattr(doc, "mm_per_px", 1.0), 1.0))
    paths = list(getattr(doc, "paths", []) or [])
    if paths:
        try:
            from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds

            ab = compute_artwork_bounds(
                paths,
                mp,
                getattr(doc, "canvas_width_px", None),
                getattr(doc, "canvas_height_px", None),
            )
            min_x = float(ab["min_x_mm"])
            max_y = float(ab["max_y_mm"])
            pw = max(1.0, float(ab["max_x_mm"]) - min_x)
            ph = max(1.0, max_y - float(ab["min_y_mm"]))
            return mp, min_x, max_y, pw, ph
        except Exception:
            pass
    pw = max(1.0, _safe_float(getattr(doc, "physical_width_mm", 400.0), 400.0))
    ph = max(1.0, _safe_float(getattr(doc, "physical_height_mm", 400.0), 400.0))
    return mp, 0.0, ph, pw, ph


def analyze_project_cam_readiness(doc: Any) -> dict[str, Any]:
    """
    Generically inspect document paths, openings, and 3D relief state on both faces
    without assuming any specific project type or fixed physical dimensions.
    """
    paths = list(getattr(doc, "paths", []) or [])
    mp, min_x_c, max_y_c, _pw, _ph = _doc_artwork_transform(doc)
    total_subpaths = 0
    open_subpaths = 0
    closed_subpaths = 0
    areas: list[float] = []

    for p in paths:
        subs = list(getattr(p, "subpaths", []) or [])
        for sp in subs:
            total_subpaths += 1
            pts, is_closed = _sample_subpath_cad_points(sp, mm_per_px=mp, min_x_c=min_x_c, max_y_c=max_y_c, bezier_steps=4)
            if is_closed:
                closed_subpaths += 1
                if len(pts) >= 3:
                    xs = np.array([pt[0] for pt in pts], dtype=np.float64)
                    ys = np.array([pt[1] for pt in pts], dtype=np.float64)
                    area = 0.5 * abs(float(np.dot(xs, np.roll(ys, -1)) - np.dot(ys, np.roll(xs, -1))))
                    areas.append(area)
            else:
                open_subpaths += 1

    # Largest closed contour is normally outer boundary; smaller closed contours are potential openings
    inner_closed_count = max(0, closed_subpaths - 1) if closed_subpaths > 1 else 0

    rm = getattr(doc, "relief_model", None)
    if not isinstance(rm, dict):
        rm = {}
    asm_meta = rm.get("assembled_relief") if isinstance(rm.get("assembled_relief"), dict) else {}
    asm_comps = list(rm.get("assembly_components", []) or [])
    legacy_comps = list(rm.get("components", []) or [])

    front_max = _safe_float(asm_meta.get("front_max_z_mm", rm.get("assembled_front_max_z_mm", 0.0)), 0.0)
    back_max = _safe_float(asm_meta.get("back_max_z_mm", rm.get("assembled_back_max_z_mm", 0.0)), 0.0)

    # Check assembly components if not baked yet
    for c in asm_comps:
        if not isinstance(c, dict) or not c.get("visible", True):
            continue
        face = str(c.get("face", "front") or "front").lower()
        rh = max(0.0, _safe_float(c.get("shape_height_mm", c.get("relief_height_mm", 0.0)), 0.0)) + max(
            0.0, _safe_float(c.get("base_height_mm", 0.0), 0.0)
        )
        if face == "back":
            back_max = max(back_max, rh)
        else:
            front_max = max(front_max, rh)

    for c in legacy_comps:
        if not isinstance(c, dict) or not c.get("visible", True):
            continue
        face = str(c.get("face", "front") or "front").lower()
        rh = max(0.0, _safe_float(c.get("relief_height_mm", 0.0), 0.0))
        if face == "back":
            back_max = max(back_max, rh)
        else:
            front_max = max(front_max, rh)

    # Check Relief Regions saved result
    for rk in ("pro_depth_result_16bit_front", "pro_depth_result_16bit_back", "pro_depth_result_16bit"):
        pro_reg = rm.get(rk)
        if isinstance(pro_reg, dict) and str(pro_reg.get("local_path", "")).strip():
            reg_face = str(pro_reg.get("face") or ("back" if rk.endswith("_back") else "front")).lower()
            reg_z = _safe_float(pro_reg.get("max_z_mm", 0.0), 0.0)
            if reg_face == "back":
                back_max = max(back_max, reg_z)
            else:
                front_max = max(front_max, reg_z)

    revs = ensure_pipeline_revisions(doc)
    return {
        "total_paths": len(paths),
        "total_subpaths": total_subpaths,
        "closed_subpaths": closed_subpaths,
        "open_subpaths": open_subpaths,
        "inner_openings_est": inner_closed_count,
        "front_relief_max_z_mm": round(front_max, 3),
        "back_relief_max_z_mm": round(back_max, 3),
        "has_front_relief": front_max > 0.05,
        "has_back_relief": back_max > 0.05,
        "assembly_component_count": len(asm_comps),
        "legacy_component_count": len(legacy_comps),
        "has_baked_relief": bool(
            asm_meta.get("front_archive_entry")
            or asm_meta.get("front_local_path")
            or asm_meta.get("back_archive_entry")
            or asm_meta.get("back_local_path")
        ),
        "revisions": revs,
    }


def _point_in_polygon(x: float, y: float, pts: list[tuple[float, float]]) -> bool:
    """Standard ray-casting point-in-polygon check."""
    n = len(pts)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = float(pts[i][0]), float(pts[i][1])
        xj, yj = float(pts[j][0]), float(pts[j][1])
        intersect = ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi)
        if intersect:
            inside = not inside
        j = i
    return inside


def classify_cad_point_geometry(doc: Any, cad_x_mm: float, cad_y_mm: float) -> dict[str, Any]:
    """
    Classify a part-local Y-up CAD coordinate `(cad_x_mm, cad_y_mm)` using closed/open contour topology:
    - `outside_artwork`: outside all closed contours
    - `through_opening`: inside an even number of nested closed contours (hole/pocket opening)
    - `artwork_body`: inside an odd number of nested closed contours (solid part body)
    """
    paths = list(getattr(doc, "paths", []) or [])
    mp, min_x_c, max_y_c, _pw, _ph = _doc_artwork_transform(doc)
    closed_polys: list[tuple[float, list[tuple[float, float]], str]] = []
    open_count = 0

    for idx, p in enumerate(paths):
        pid = str(getattr(p, "path_id", getattr(p, "id", f"path_{idx}")) or f"path_{idx}")
        for sp in list(getattr(p, "subpaths", []) or []):
            pts, is_closed = _sample_subpath_cad_points(sp, mm_per_px=mp, min_x_c=min_x_c, max_y_c=max_y_c, bezier_steps=8)
            if len(pts) < 2:
                continue
            if not is_closed:
                open_count += 1
                continue
            xs = [pt[0] for pt in pts]
            ys = [pt[1] for pt in pts]
            if cad_x_mm < min(xs) or cad_x_mm > max(xs) or cad_y_mm < min(ys) or cad_y_mm > max(ys):
                continue
            x_arr = np.asarray(xs, dtype=np.float64)
            y_arr = np.asarray(ys, dtype=np.float64)
            area = 0.5 * abs(float(np.dot(x_arr, np.roll(y_arr, -1)) - np.dot(y_arr, np.roll(x_arr, -1))))
            if _point_in_polygon(cad_x_mm, cad_y_mm, pts):
                closed_polys.append((area, pts, pid))

    closed_polys.sort(key=lambda item: item[0], reverse=True)
    hits = len(closed_polys)
    if hits == 0:
        region_kind = "outside_artwork"
    elif hits % 2 == 0:
        region_kind = "through_opening"
    else:
        region_kind = "artwork_body"

    return {
        "region_kind": region_kind,
        "nesting_depth": hits,
        "containing_path_ids": [item[2] for item in closed_polys],
        "open_contours_count": open_count,
        "all_contours_closed": (open_count == 0),
    }


def probe_preview_pixel(
    doc: Any,
    session: Any,
    stock_x_mm: float | None = None,
    stock_y_mm: float | None = None,
    face: str = "front",
    setup: Any = None,
    *,
    u: float | None = None,
    v: float | None = None,
) -> dict[str, Any]:
    """
    Inspect the exact geometric + volumetric + target-relief state at either displayed preview
    UV `(u, v)` (`u in [0..1]` L->R, `v in [0..1]` Top->Bottom) OR Front-aligned stock `(stock_x_mm, stock_y_mm)`.
    """
    face_norm = str(face or "front").lower()
    sw = float(getattr(session, "stock_w_mm", 0.0) or getattr(session, "stock_w", 0.0) or 0.0)
    sh = float(getattr(session, "stock_h_mm", 0.0) or getattr(session, "stock_h", 0.0) or 0.0)
    sth = float(getattr(session, "stock_th_mm", 0.0) or getattr(session, "stock_th", 25.0) or 25.0)
    flip_ax = str(getattr(setup, "flip_axis", "x_center") or "x_center").lower() if setup is not None else "x_center"

    if u is not None and v is not None and sw > 0.0 and sh > 0.0:
        sx_disp = float(u) * sw
        sy_front = (1.0 - float(v)) * sh
        sx_front = (sw - sx_disp) if (face_norm == "back" and not flip_ax.startswith("y")) else sx_disp
        stock_x_mm = sx_front
        stock_y_mm = sy_front

    sx_f = float(stock_x_mm or 0.0)
    sy_f = float(stock_y_mm or 0.0)

    if sw <= 0.0 or sh <= 0.0 or sx_f < 0.0 or sx_f > sw or sy_f < 0.0 or sy_f > sh:
        return {
            "in_stock": False,
            "classification": "Outside Stock",
            "detail": "Cursor outside material stock boundary.",
            "stock_x_mm": round(sx_f, 2),
            "stock_y_mm": round(sy_f, 2),
            "cut_depth_mm": 0.0,
            "target_depth_mm": 0.0,
            "remaining_wood_mm": sth,
            "gouge_mm": 0.0,
        }

    # Session z_front/z_back use iy=0 at BOTTOM (y=0), ix=0 at LEFT (x=0)
    ny, nx = session.z_front.shape
    c = int(np.clip((sx_f / max(sw, 1e-6)) * (nx - 1), 0, nx - 1))
    r = int(np.clip((sy_f / max(sh, 1e-6)) * (ny - 1), 0, ny - 1))

    z_f = float(session.z_front[r, c])
    z_b = float(session.z_back[r, c])
    rem_wood = max(0.0, min(sth, z_f - z_b))
    cut_f = max(0.0, sth - z_f)
    cut_b = max(0.0, z_b)
    active_cut = cut_b if face_norm == "back" else cut_f
    gouge = float(session.gouge_map[r, c]) if hasattr(session, "gouge_map") and session.gouge_map.shape == (ny, nx) else 0.0

    target_cut = 0.0
    if face_norm == "back":
        if hasattr(session, "target_cut_back") and getattr(session.target_cut_back, "shape", ()) == (ny, nx):
            target_cut = float(session.target_cut_back[r, c])
    else:
        if hasattr(session, "target_cut_front") and getattr(session.target_cut_front, "shape", ()) == (ny, nx):
            target_cut = float(session.target_cut_front[r, c])

    _mp, _mx, _my, part_w, part_h = _doc_artwork_transform(doc)
    off_x = (sw - part_w) * 0.5
    off_y = (sh - part_h) * 0.5
    cad_x = sx_f - off_x
    cad_y = sy_f - off_y
    topo = classify_cad_point_geometry(doc, cad_x, cad_y)
    region_kind = topo["region_kind"]
    all_closed = topo["all_contours_closed"]

    through_cut = rem_wood <= 0.22
    tol = 0.25

    if gouge > 0.05:
        cls = "Gouge Detected"
        detail = f"Overcut beyond stock/safety threshold by {gouge:.2f} mm."
    elif region_kind == "through_opening":
        cls = "Intentional Through-Opening (Closed)" if all_closed else "Opening Near Open Contour"
        if through_cut:
            detail = (
                f"Closed interior vector opening (all contours closed={all_closed}); "
                f"material cut cleanly through ({rem_wood:.2f} mm remaining)."
            )
        else:
            detail = (
                f"Closed interior opening in artwork; not yet pierced through "
                f"({rem_wood:.2f} mm wood remaining — run Inside/Through-Hole Cut)."
            )
    elif region_kind == "outside_artwork":
        cls = "Outside Artwork / Scrap Margin"
        if through_cut:
            detail = "Cut-through waste perimeter / scrap region outside artwork."
        else:
            detail = f"Surrounding stock outside artwork boundary ({rem_wood:.2f} mm remaining)."
    else:
        if target_cut > 0.05:
            diff = active_cut - target_cut
            if active_cut < 0.03:
                cls = "Unmachined Target Relief"
                detail = f"Target {face_norm} carve depth is {target_cut:.2f} mm; operation not simulated yet."
            elif diff > tol:
                cls = "Overcut vs Target Relief"
                detail = f"Cut {active_cut:.2f} mm exceeds target {target_cut:.2f} mm by {diff:.2f} mm."
            elif diff < -tol:
                cls = "Leftover Stock (Needs Finishing)"
                detail = f"Cut {active_cut:.2f} mm vs target {target_cut:.2f} mm ({-diff:.2f} mm stock remaining)."
            else:
                cls = "Machined to Target Relief"
                detail = f"Simulated depth {active_cut:.2f} mm matches target {target_cut:.2f} mm."
        else:
            if active_cut < 0.03:
                cls = "Unmachined Part Surface"
                detail = f"Full thickness {rem_wood:.2f} mm (flat/zero target depth on {face_norm})."
            else:
                cls = "Machined Part Surface"
                detail = f"Cut {active_cut:.2f} mm; remaining wood {rem_wood:.2f} mm."

    return {
        "in_stock": True,
        "classification": cls,
        "detail": detail,
        "region_kind": region_kind,
        "all_contours_closed": all_closed,
        "open_contours_count": topo["open_contours_count"],
        "stock_x_mm": round(sx_f, 2),
        "stock_y_mm": round(sy_f, 2),
        "cad_x_mm": round(cad_x, 2),
        "cad_y_mm": round(cad_y, 2),
        "cut_depth_mm": round(active_cut, 2),
        "target_depth_mm": round(target_cut, 2),
        "remaining_wood_mm": round(rem_wood, 2),
        "gouge_mm": round(gouge, 2),
    }


def compute_comparison_rgb(
    cut_depth: np.ndarray,
    target_depth: np.ndarray | None,
    gouge_map: np.ndarray,
    wood_rgb: np.ndarray,
    tol_mm: float = 0.25,
) -> np.ndarray:
    """
    Compute Comparison Coloring RGB image (uint8 HxWx3):
    - Red (`[220, 62, 62]`): Gouge (`gouge_map > 0.05` or `cut_depth > target_depth + tol_mm`)
    - Green (`[62, 185, 102]`): On Target (`|cut_depth - target_depth| <= tol_mm` where cut > 0.03 or target > 0.03)
    - Amber (`[232, 168, 56]`): Leftover Stock (`target_depth > tol_mm` and `cut_depth < target_depth - tol_mm`)
    - Neutral Wood: Uncut areas with zero target depth
    """
    rgb = wood_rgb.astype(np.float32).copy()
    cut = np.asarray(cut_depth, dtype=np.float32)

    if target_depth is None or target_depth.shape != cut.shape:
        # Without target map, highlight machined depth vs untouched stock
        machined = cut > 0.03
        rgb[machined] = rgb[machined] * 0.35 + np.array([62.0, 185.0, 102.0], dtype=np.float32) * 0.65
    else:
        tgt = np.asarray(target_depth, dtype=np.float32)
        diff = cut - tgt
        has_work = (tgt > 0.03) | (cut > 0.03)

        on_target = has_work & (np.abs(diff) <= tol_mm)
        leftover = has_work & (diff < -tol_mm)
        overcut = has_work & (diff > tol_mm)

        rgb[on_target] = rgb[on_target] * 0.28 + np.array([62.0, 185.0, 102.0], dtype=np.float32) * 0.72
        rgb[leftover] = rgb[leftover] * 0.28 + np.array([232.0, 168.0, 56.0], dtype=np.float32) * 0.72
        rgb[overcut] = rgb[overcut] * 0.25 + np.array([220.0, 62.0, 62.0], dtype=np.float32) * 0.75

    gouged = np.asarray(gouge_map, dtype=np.float32) > 0.05
    if np.any(gouged):
        rgb[gouged] = np.array([225.0, 48.0, 48.0], dtype=np.float32)

    return np.clip(rgb, 0, 255).astype(np.uint8)
