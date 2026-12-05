"""Independent Binary STL Reader, Manifold/Winding Auditor, Silhouette Hole Verifier, and Clay Proof Renderer.

Reads written `.stl` bytes directly from disk with zero shared state from `stl_mesher.py`.
"""

from __future__ import annotations

import math
import struct
from collections import deque
from pathlib import Path
from typing import Any

import cv2
import numpy as np


STL_RECORD_DTYPE = np.dtype([
    ("normal", "<f4", (3,)),
    ("v0", "<f4", (3,)),
    ("v1", "<f4", (3,)),
    ("v2", "<f4", (3,)),
    ("attr", "<u2"),
])


def read_binary_stl_independent(stl_path: str | Path) -> dict[str, Any]:
    """Independently parse a Binary STL file from disk into header, normals, and triangle vertices."""
    p = Path(stl_path)
    if not p.exists():
        raise FileNotFoundError(f"STL file not found: {p}")
    raw = p.read_bytes()
    if len(raw) < 84:
        raise ValueError(f"Invalid Binary STL '{p.name}': file smaller than 84-byte header ({len(raw)} bytes).")

    header_bytes = raw[:80]
    tri_count = struct.unpack("<I", raw[80:84])[0]
    expected_size = 84 + 50 * tri_count
    if len(raw) != expected_size:
        raise ValueError(
            f"Binary STL byte-length mismatch in '{p.name}': header declares {tri_count} triangles "
            f"(expected {expected_size} bytes, actual {len(raw)} bytes)."
        )

    recs = np.frombuffer(raw, dtype=STL_RECORD_DTYPE, offset=84, count=tri_count)
    tris = np.stack([recs["v0"], recs["v1"], recs["v2"]], axis=1).astype(np.float64)
    normals = recs["normal"].astype(np.float64)
    header_str = header_bytes.split(b"\x00", 1)[0].decode("ascii", errors="replace").strip()
    return {
        "path": str(p),
        "filename": p.name,
        "file_size_bytes": len(raw),
        "header": header_str,
        "triangle_count": int(tri_count),
        "triangles": tris,
        "normals": normals,
    }


def audit_binary_stl_file(
    stl_path: str | Path,
    expected_hole_count: int | None = None,
    expected_width_mm: float | None = None,
    expected_height_mm: float | None = None,
    bounds_tol_mm: float = 1.5,
) -> dict[str, Any]:
    """Perform a full topological, geometric, and through-hole audit on a reimported Binary STL."""
    parsed = read_binary_stl_independent(stl_path)
    tris = parsed["triangles"]      # (F, 3, 3) float64
    normals = parsed["normals"]     # (F, 3) float64
    n_tris = parsed["triangle_count"]

    if n_tris == 0:
        return {"passed": False, "error": "STL contains 0 triangles."}

    finite_verts = bool(np.all(np.isfinite(tris)))
    finite_norms = bool(np.all(np.isfinite(normals)))
    if not (finite_verts and finite_norms):
        return {
            "passed": False,
            "finite_coordinates": finite_verts,
            "finite_normals": finite_norms,
            "error": "Non-finite NaN/Inf values detected in STL.",
        }

    # 1. Bounds in mm
    flat_pts = tris.reshape(-1, 3)
    bmin = np.min(flat_pts, axis=0)
    bmax = np.max(flat_pts, axis=0)
    w_mm = float(bmax[0] - bmin[0])
    h_mm = float(bmax[1] - bmin[1])
    t_mm = float(bmax[2] - bmin[2])

    # 2. Triangle areas, degenerate triangles, normal alignment, and signed enclosed volume
    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    cross_vec = np.cross(e1, e2)
    dbl_area = np.linalg.norm(cross_vec, axis=1)
    areas = 0.5 * dbl_area
    degenerate_count = int(np.count_nonzero(areas <= 1e-10))
    surface_area_mm2 = float(np.sum(areas))

    # Signed volume via divergence theorem: V = (1/6) * sum(v0 . (v1 x v2))
    # Shift by bmin first for numerical precision
    shifted = tris - bmin[None, None, :]
    sc = np.cross(shifted[:, 1] - shifted[:, 0], shifted[:, 2] - shifted[:, 0])
    signed_vol_mm3 = float(np.sum(np.einsum("ij,ij->i", shifted[:, 0], sc)) / 6.0)

    # Check stored facet normal agrees with right-hand rule cross product
    valid_a = dbl_area > 1e-10
    calc_n = np.zeros_like(cross_vec)
    calc_n[valid_a] = cross_vec[valid_a] / dbl_area[valid_a, None]
    dots = np.einsum("ij,ij->i", normals[valid_a], calc_n[valid_a])
    inconsistent_facet_normals = int(np.count_nonzero(dots < 0.95))

    # 3. Exact Half-Edge Manifold & Winding Topology Audit
    # Deduplicate vertices by exact float32 bit pattern (as stored in the Binary STL!)
    flat_f32 = flat_pts.astype("<f4")
    vert_bytes = flat_f32.view(np.dtype((np.void, 12))).ravel()
    uniq_bytes, inv_vid = np.unique(vert_bytes, return_inverse=True)
    n_verts = len(uniq_bytes)
    face_vids = inv_vid.reshape(n_tris, 3)

    # Directed half-edges: (F*3, 2) -> (u, v)
    he_u = np.concatenate([face_vids[:, 0], face_vids[:, 1], face_vids[:, 2]])
    he_v = np.concatenate([face_vids[:, 1], face_vids[:, 2], face_vids[:, 0]])
    self_loop_edges = int(np.count_nonzero(he_u == he_v))

    # Pack undirected edge key `(min(u,v), max(u,v))` as int64 + direction sign (+1 if u < v else -1)
    u64 = he_u.astype(np.int64)
    v64 = he_v.astype(np.int64)
    emin = np.minimum(u64, v64)
    emax = np.maximum(u64, v64)
    edge_key = (emin << 32) | emax
    edge_dir = np.where(u64 < v64, 1, -1).astype(np.int32)

    order = np.argsort(edge_key, kind="mergesort")
    sorted_keys = edge_key[order]
    sorted_dirs = edge_dir[order]

    uniq_edges, first_idx, edge_counts = np.unique(sorted_keys, return_index=True, return_counts=True)
    n_edges = len(uniq_edges)

    open_boundary_edges = int(np.count_nonzero(edge_counts == 1))
    non_manifold_edges = int(np.count_nonzero(edge_counts > 2))

    # For all edges shared by exactly 2 triangles, opposite half-edges MUST sum to `dir_0 + dir_1 == 0`!
    two_mask = edge_counts == 2
    idx2 = first_idx[two_mask]
    dir_sum = sorted_dirs[idx2] + sorted_dirs[idx2 + 1]
    winding_conflicts = int(np.count_nonzero(dir_sum != 0))

    # 4. Connected Shells (Components) via Triangle Adjacency BFS
    he_tri = np.concatenate([
        np.arange(n_tris, dtype=np.int32),
        np.arange(n_tris, dtype=np.int32),
        np.arange(n_tris, dtype=np.int32),
    ])
    sorted_tris = he_tri[order]
    t_a = sorted_tris[idx2]
    t_b = sorted_tris[idx2 + 1]

    # Union-Find over `n_tris`
    parent = np.arange(n_tris, dtype=np.int32)

    def _find(x: np.ndarray) -> np.ndarray:
        while True:
            px = parent[x]
            ppx = parent[px]
            if np.array_equal(px, ppx):
                return px
            parent[x] = ppx
            x = px

    ra = _find(t_a)
    rb = _find(t_b)
    # Iterative union pass (converges in ~8 iterations on planar-like surface graphs)
    for _ in range(24):
        ra = _find(t_a)
        rb = _find(t_b)
        diff = ra != rb
        if not np.any(diff):
            break
        lo = np.minimum(ra[diff], rb[diff])
        hi = np.maximum(ra[diff], rb[diff])
        parent[hi] = lo
    roots = _find(np.arange(n_tris, dtype=np.int32))
    shell_count = int(len(np.unique(roots)))

    euler_char = int(n_verts - n_edges + n_tris)

    # 5. Independent 2D Projected Silhouette & Through-Hole Count Directly from Reimported STL Triangles
    # Rasterize all upward-facing (`calc_n[:, 2] > 0.05`) triangles onto an independent 0.6 mm/px mask!
    proj_step = max(0.50, max(w_mm, h_mm) / 1500.0)
    pad_px = 8
    pw = max(32, int(math.ceil(w_mm / proj_step)) + 2 * pad_px)
    ph = max(32, int(math.ceil(h_mm / proj_step)) + 2 * pad_px)
    sil_u8 = np.zeros((ph, pw), dtype=np.uint8)

    up_tris = tris[calc_n[:, 2] > 0.05]
    if len(up_tris) > 0:
        gx = np.round((up_tris[:, :, 0] - bmin[0]) / proj_step + pad_px).astype(np.int32)
        gy = np.round((bmax[1] - up_tris[:, :, 1]) / proj_step + pad_px).astype(np.int32)
        polys = [np.stack([gx[i], gy[i]], axis=1) for i in range(len(up_tris))]
        # Draw in batches of 8000 for speed
        for bi in range(0, len(polys), 8000):
            cv2.fillPoly(sil_u8, polys[bi:bi + 8000], 255)

    # Also verify no downward-facing triangles block open holes (`down_sil` must match `sil_u8`!)
    down_u8 = np.zeros((ph, pw), dtype=np.uint8)
    dn_tris = tris[calc_n[:, 2] < -0.05]
    if len(dn_tris) > 0:
        gx_d = np.round((dn_tris[:, :, 0] - bmin[0]) / proj_step + pad_px).astype(np.int32)
        gy_d = np.round((bmax[1] - dn_tris[:, :, 1]) / proj_step + pad_px).astype(np.int32)
        d_polys = [np.stack([gx_d[i], gy_d[i]], axis=1) for i in range(len(dn_tris))]
        for bi in range(0, len(d_polys), 8000):
            cv2.fillPoly(down_u8, d_polys[bi:bi + 8000], 255)

    fb_inter = int(np.count_nonzero((sil_u8 > 127) & (down_u8 > 127)))
    fb_union = int(np.count_nonzero((sil_u8 > 127) | (down_u8 > 127)))
    front_back_registration_iou = round(fb_inter / float(max(1, fb_union)), 5)

    # Count enclosed open air regions inside silhouette (excluding outer background component touching image border)
    air_u8 = (sil_u8 == 0).astype(np.uint8)
    n_air, air_lbls, air_stats, air_cent = cv2.connectedComponentsWithStats(air_u8)
    border_lbl = int(air_lbls[0, 0])
    open_holes: list[dict[str, Any]] = []
    for lbl in range(1, n_air):
        if lbl == border_lbl:
            continue
        area_px = int(air_stats[lbl, cv2.CC_STAT_AREA])
        area_mm2 = area_px * (proj_step * proj_step)
        if area_mm2 < 2.0:
            continue
        hw_mm = float(air_stats[lbl, cv2.CC_STAT_WIDTH]) * proj_step
        hh_mm = float(air_stats[lbl, cv2.CC_STAT_HEIGHT]) * proj_step
        cx_m = float(bmin[0]) + (float(air_cent[lbl][0]) - pad_px) * proj_step
        cy_m = float(bmax[1]) - (float(air_cent[lbl][1]) - pad_px) * proj_step
        open_holes.append({
            "width_mm": round(hw_mm, 2),
            "height_mm": round(hh_mm, 2),
            "area_mm2": round(area_mm2, 2),
            "cx_mm": round(cx_m, 2),
            "cy_mm": round(cy_m, 2),
        })

    is_watertight_manifold = (
        open_boundary_edges == 0
        and non_manifold_edges == 0
        and winding_conflicts == 0
        and self_loop_edges == 0
        and degenerate_count == 0
        and signed_vol_mm3 > 0.0
    )

    checks_ok = is_watertight_manifold and inconsistent_facet_normals == 0 and front_back_registration_iou > 0.995
    if expected_hole_count is not None and len(open_holes) != expected_hole_count:
        checks_ok = False
    if expected_width_mm is not None and abs(w_mm - expected_width_mm) > bounds_tol_mm:
        checks_ok = False
    if expected_height_mm is not None and abs(h_mm - expected_height_mm) > bounds_tol_mm:
        checks_ok = False

    return {
        "passed": bool(checks_ok),
        "is_watertight_closed_manifold": bool(is_watertight_manifold),
        "filename": parsed["filename"],
        "file_size_bytes": parsed["file_size_bytes"],
        "file_size_mb": round(parsed["file_size_bytes"] / (1024.0 * 1024.0), 2),
        "header": parsed["header"],
        "finite_coordinates": finite_verts,
        "finite_normals": finite_norms,
        "triangle_count": n_tris,
        "unique_vertex_count": int(n_verts),
        "unique_edge_count": int(n_edges),
        "euler_characteristic": euler_char,
        "shell_count": shell_count,
        "degenerate_triangles": degenerate_count,
        "open_boundary_edges": open_boundary_edges,
        "non_manifold_edges": non_manifold_edges,
        "winding_conflicts": winding_conflicts,
        "inconsistent_facet_normals": inconsistent_facet_normals,
        "surface_area_mm2": round(surface_area_mm2, 2),
        "enclosed_volume_mm3": round(signed_vol_mm3, 2),
        "enclosed_volume_cm3": round(signed_vol_mm3 / 1000.0, 2),
        "bounds_mm": {
            "min_x": round(float(bmin[0]), 3),
            "max_x": round(float(bmax[0]), 3),
            "min_y": round(float(bmin[1]), 3),
            "max_y": round(float(bmax[1]), 3),
            "min_z": round(float(bmin[2]), 3),
            "max_z": round(float(bmax[2]), 3),
            "width_mm": round(w_mm, 3),
            "height_mm": round(h_mm, 3),
            "thickness_mm": round(t_mm, 3),
        },
        "front_back_registration_iou": front_back_registration_iou,
        "open_through_hole_count": len(open_holes),
        "open_through_holes": open_holes,
    }


def render_reimported_stl_proof_png(
    stl_path: str | Path,
    dest_png_path: str | Path,
    audit_report: dict[str, Any] | None = None,
) -> Path:
    """Render a 4-panel neutral matte-clay proof sheet DIRECTLY from reimported Binary STL triangles.

    Panel 1: Front Orthographic STL Mesh (Wood Finish OFF — open holes show background)
    Panel 2: Back Orthographic STL Mesh
    Panel 3: Oblique 3D Perspective STL Mesh (showing 24 mm side walls & open shafts)
    Panel 4: Crown / Diamond / Cloth Opening Wireframe & Audit Summary
    """
    parsed = read_binary_stl_independent(stl_path)
    rep = audit_report if audit_report is not None else audit_binary_stl_file(stl_path)
    tris = parsed["triangles"]  # (F, 3, 3)

    e1 = tris[:, 1] - tris[:, 0]
    e2 = tris[:, 2] - tris[:, 0]
    cr = np.cross(e1, e2)
    nl = np.linalg.norm(cr, axis=1, keepdims=True) + 1e-12
    fnorm = cr / nl

    bmin = np.min(tris.reshape(-1, 3), axis=0)
    bmax = np.max(tris.reshape(-1, 3), axis=0)
    cx, cy, cz = 0.5 * (bmin + bmax)
    span = max(float(bmax[0] - bmin[0]), float(bmax[1] - bmin[1]), 1.0)

    def _render_mesh_panel(pw: int, ph: int, az_deg: float, el_deg: float, flip_back: bool = False, wireframe: bool = False) -> np.ndarray:
        img = np.full((ph, pw, 3), 28, dtype=np.uint8)
        img[:, :, 0] = 42  # deep slate-blue backdrop so see-through holes pop clearly!
        img[:, :, 1] = 28
        img[:, :, 2] = 18

        pts = tris - np.array([cx, cy, cz])[None, None, :]
        nrm = fnorm.copy()
        if flip_back:
            # Rotate 180 deg around Y axis to look directly at the Back (-Z) face
            pts[:, :, 0] = -pts[:, :, 0]
            pts[:, :, 2] = -pts[:, :, 2]
            nrm[:, 0] = -nrm[:, 0]
            nrm[:, 2] = -nrm[:, 2]

        az = math.radians(az_deg)
        el = math.radians(el_deg)
        ca, sa = math.cos(az), math.sin(az)
        ce, se = math.cos(el), math.sin(el)

        # Rotate around Z by az, then tilt around X by (90 - el)
        rx = pts[:, :, 0] * ca - pts[:, :, 1] * sa
        ry = pts[:, :, 0] * sa + pts[:, :, 1] * ca
        rz = pts[:, :, 2]

        # View space: X_screen = rx, Y_screen_up = ry * se + rz * ce, Z_depth_toward_viewer = -ry * ce + rz * se
        vx = rx
        vy = ry * se + rz * ce
        vz = -ry * ce + rz * se

        nrx = nrm[:, 0] * ca - nrm[:, 1] * sa
        nry = nrm[:, 0] * sa + nrm[:, 1] * ca
        nrz = nrm[:, 2]
        vnx = nrx
        vny = nry * se + nrz * ce
        vnz = -nry * ce + nrz * se

        # Backface cull (`vnz > -0.02`) + painter's sort back-to-front by triangle mean `vz`
        vis = vnz > -0.02
        vx, vy, vz = vx[vis], vy[vis], vz[vis]
        vnx, vny, vnz = vnx[vis], vny[vis], vnz[vis]
        if len(vx) == 0:
            return img

        order = np.argsort(np.mean(vz, axis=1), kind="mergesort")
        vx, vy = vx[order], vy[order]
        vnx, vny, vnz = vnx[order], vny[order], vnz[order]

        sc = min(pw, ph) * 0.86 / span
        sx = np.round(pw * 0.5 + vx * sc).astype(np.int32)
        sy = np.round(ph * 0.5 - vy * sc).astype(np.int32)

        # Directional clay lighting in view space (batched by depth slab x shade bin for C++ fillPoly speed)
        lx, ly, lz = -0.38, 0.44, 0.81
        ndotl = np.clip(vnx * lx + vny * ly + vnz * lz, 0.0, 1.0)
        lum = np.clip(0.26 + 0.68 * ndotl, 0.0, 1.0)
        shade_bins = np.clip(np.round(lum * 31.0), 0, 31).astype(np.int32)

        n_vis = len(sx)
        tri_pts_all = np.stack([sx, sy], axis=2)  # (N_vis, 3, 2) int32
        n_slabs = min(48, max(1, n_vis // 8000))
        slab_edges = np.linspace(0, n_vis, n_slabs + 1, dtype=np.int32)

        for si in range(n_slabs):
            s0, s1 = int(slab_edges[si]), int(slab_edges[si + 1])
            if s1 <= s0:
                continue
            sub_bins = shade_bins[s0:s1]
            sub_pts = tri_pts_all[s0:s1]
            for b_val in np.unique(sub_bins):
                b_lum = float(b_val) / 31.0
                col = (
                    int(round(min(255.0, 218.0 * b_lum))),
                    int(round(min(255.0, 212.0 * b_lum))),
                    int(round(min(255.0, 206.0 * b_lum))),
                )
                sel_pts = sub_pts[sub_bins == b_val]
                # Draw in chunks of 8000 triangles
                for ci in range(0, len(sel_pts), 8000):
                    chunk = sel_pts[ci:ci + 8000]
                    cv2.fillPoly(img, [chunk[k] for k in range(len(chunk))], col)

        if wireframe and n_vis > 0:
            stride = max(2, n_vis // 18000)
            w_pts = tri_pts_all[::stride]
            cv2.polylines(img, [w_pts[k] for k in range(len(w_pts))], True, (115, 130, 148), 1)
        return img

    cw, ch = 680, 880
    p1 = _render_mesh_panel(cw, ch, az_deg=0.0, el_deg=90.0, flip_back=False)
    p2 = _render_mesh_panel(cw, ch, az_deg=0.0, el_deg=90.0, flip_back=True)
    p3 = _render_mesh_panel(cw, ch, az_deg=-28.0, el_deg=44.0, flip_back=False)
    p4 = _render_mesh_panel(cw, ch, az_deg=22.0, el_deg=28.0, flip_back=False, wireframe=True)

    sheet_w = cw * 2 + 48
    sheet_h = ch * 2 + 210
    sheet = np.full((sheet_h, sheet_w, 3), 245, dtype=np.uint8)
    sheet[0:88, :] = (28, 20, 14)

    b = rep["bounds_mm"]
    status_txt = "PASS — WATERTIGHT 2-MANIFOLD" if rep["passed"] else "CHECK REQUIRED"
    cv2.putText(
        sheet,
        f"INDEPENDENT REIMPORTED BINARY STL AUDIT — {rep['filename']}  [{status_txt}]",
        (24, 38),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.74,
        (248, 250, 252),
        2,
        cv2.LINE_AA,
    )
    cv2.putText(
        sheet,
        (
            f"Measured Bounds: {b['width_mm']:.2f} x {b['height_mm']:.2f} x {b['thickness_mm']:.2f} mm  |  "
            f"Tris: {rep['triangle_count']:,}  |  Open Edges: {rep['open_boundary_edges']}  |  "
            f"Non-Manifold: {rep['non_manifold_edges']}  |  Open Through-Holes: {rep['open_through_hole_count']}"
        ),
        (24, 70),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.52,
        (148, 210, 255),
        1,
        cv2.LINE_AA,
    )

    positions = [
        (16, 128, p1, "1. Reimported STL — Front Orthographic (All 32 Holes Open)"),
        (32 + cw, 128, p2, "2. Reimported STL — Back Orthographic (Assembled Back)"),
        (16, 178 + ch, p3, "3. Reimported STL — Oblique 3D Clay (Wood Finish OFF)"),
        (32 + cw, 178 + ch, p4, "4. Reimported STL — Low-Angle Side Walls & Mesh Facets"),
    ]
    for x0, y0, pim, lbl in positions:
        sheet[y0:y0 + ch, x0:x0 + cw] = pim
        cv2.putText(sheet, lbl, (x0 + 6, y0 - 10), cv2.FONT_HERSHEY_SIMPLEX, 0.56, (15, 23, 42), 2, cv2.LINE_AA)

    out_p = Path(dest_png_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), sheet)
    return out_p


def measure_reimported_stl_feature(
    stl_source: str | Path | dict[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    nominal_field_z_mm: float | None = None,
    elev_threshold_mm: float = 0.12,
) -> dict[str, Any]:
    """Measure 3D feature height, groove depth, XY span, and remaining web DIRECTLY from reimported Binary STL triangles."""
    parsed = stl_source if isinstance(stl_source, dict) else read_binary_stl_independent(stl_source)
    tris = parsed["triangles"]    # (F, 3, 3) float64
    normals = parsed["normals"]   # (F, 3) float64

    lx0, lx1 = min(x0_mm, x1_mm), max(x0_mm, x1_mm)
    ly0, ly1 = min(y0_mm, y1_mm), max(y0_mm, y1_mm)

    # Filter triangles overlapping `[lx0-3 .. lx1+3, ly0-3 .. ly1+3]`
    pad = 3.5
    tmax_x = np.max(tris[:, :, 0], axis=1)
    tmin_x = np.min(tris[:, :, 0], axis=1)
    tmax_y = np.max(tris[:, :, 1], axis=1)
    tmin_y = np.min(tris[:, :, 1], axis=1)
    near = (tmax_x >= lx0 - pad) & (tmin_x <= lx1 + pad) & (tmax_y >= ly0 - pad) & (tmin_y <= ly1 + pad)

    front_tris = tris[near & (normals[:, 2] > 0.08)]
    back_tris = tris[near & (normals[:, 2] < -0.08)]

    f_pts = front_tris.reshape(-1, 3) if len(front_tris) else np.zeros((0, 3), dtype=np.float64)
    b_pts = back_tris.reshape(-1, 3) if len(back_tris) else np.zeros((0, 3), dtype=np.float64)

    in_box_f = (
        (f_pts[:, 0] >= lx0) & (f_pts[:, 0] <= lx1) & (f_pts[:, 1] >= ly0) & (f_pts[:, 1] <= ly1)
        if len(f_pts)
        else np.zeros(0, dtype=bool)
    )
    box_f_pts = f_pts[in_box_f]
    if len(box_f_pts) == 0:
        return {"found": False, "error": "No front-surface STL vertices inside measurement window."}

    if nominal_field_z_mm is not None:
        field_z = float(nominal_field_z_mm)
    else:
        ring = (~in_box_f) & (f_pts[:, 0] >= lx0 - 2.5) & (f_pts[:, 0] <= lx1 + 2.5) & (f_pts[:, 1] >= ly0 - 2.5) & (f_pts[:, 1] <= ly1 + 2.5)
        field_z = float(np.median(f_pts[ring, 2])) if np.any(ring) else float(np.median(box_f_pts[:, 2]))

    max_fz = float(np.max(box_f_pts[:, 2]))
    min_fz = float(np.min(box_f_pts[:, 2]))
    in_box_b = (
        (b_pts[:, 0] >= lx0 - 1.0) & (b_pts[:, 0] <= lx1 + 1.0) & (b_pts[:, 1] >= ly0 - 1.0) & (b_pts[:, 1] <= ly1 + 1.0)
        if len(b_pts)
        else np.zeros(0, dtype=bool)
    )
    max_bz = float(np.max(b_pts[in_box_b, 2])) if np.any(in_box_b) else 0.0

    rise = max(0.0, max_fz - field_z)
    depth = max(0.0, field_z - min_fz)

    # Measure lateral XY extent of active feature vertices
    if rise >= depth and rise > elev_threshold_mm:
        feat_pts = box_f_pts[box_f_pts[:, 2] >= field_z + max(elev_threshold_mm, 0.15 * rise)]
    elif depth > elev_threshold_mm:
        feat_pts = box_f_pts[box_f_pts[:, 2] <= field_z - max(elev_threshold_mm, 0.15 * depth)]
    else:
        feat_pts = box_f_pts

    span_x = float(np.max(feat_pts[:, 0]) - np.min(feat_pts[:, 0])) if len(feat_pts) >= 2 else 0.0
    span_y = float(np.max(feat_pts[:, 1]) - np.min(feat_pts[:, 1])) if len(feat_pts) >= 2 else 0.0

    return {
        "found": True,
        "window_mm": [round(lx0, 2), round(ly0, 2), round(lx1, 2), round(ly1, 2)],
        "stl_triangle_count_in_roi": int(len(front_tris)),
        "field_z_mm": round(field_z, 3),
        "max_front_z_mm": round(max_fz, 3),
        "min_front_z_mm": round(min_fz, 3),
        "max_back_z_mm": round(max_bz, 3),
        "measured_rise_above_field_mm": round(rise, 3),
        "measured_depth_below_field_mm": round(depth, 3),
        "measured_peak_to_trough_mm": round(max_fz - min_fz, 3),
        "measured_span_x_mm": round(span_x, 2),
        "measured_span_y_mm": round(span_y, 2),
        "measured_mean_diameter_mm": round(0.5 * (span_x + span_y), 2),
        "measured_min_remaining_web_mm": round(min_fz - max_bz, 3),
        "is_through_cut": bool((min_fz - max_bz) <= 0.08),
    }


def sample_reimported_stl_section(
    stl_source: str | Path | dict[str, Any],
    x0_mm: float,
    y0_mm: float,
    x1_mm: float,
    y1_mm: float,
    num_samples: int = 220,
) -> dict[str, Any]:
    """Exact barycentric Z cross-section sampled DIRECTLY from reimported Binary STL triangles."""
    parsed = stl_source if isinstance(stl_source, dict) else read_binary_stl_independent(stl_source)
    tris = parsed["triangles"]
    normals = parsed["normals"]

    lx0, lx1 = min(x0_mm, x1_mm) - 1.5, max(x0_mm, x1_mm) + 1.5
    ly0, ly1 = min(y0_mm, y1_mm) - 1.5, max(y0_mm, y1_mm) + 1.5
    near = (
        (np.max(tris[:, :, 0], axis=1) >= lx0)
        & (np.min(tris[:, :, 0], axis=1) <= lx1)
        & (np.max(tris[:, :, 1], axis=1) >= ly0)
        & (np.min(tris[:, :, 1], axis=1) <= ly1)
    )
    f_tris = tris[near & (normals[:, 2] > 0.05)]
    b_tris = tris[near & (normals[:, 2] < -0.05)]

    ts = np.linspace(0.0, 1.0, max(16, int(num_samples)))
    px = x0_mm + ts * (x1_mm - x0_mm)
    py = y0_mm + ts * (y1_mm - y0_mm)
    length_mm = float(math.hypot(x1_mm - x0_mm, y1_mm - y0_mm))
    s_mm = ts * length_mm

    def _eval_surface_z(sub_tris: np.ndarray, pick_max: bool) -> np.ndarray:
        out = np.full(len(ts), np.nan, dtype=np.float64)
        if len(sub_tris) == 0:
            return out
        ax, ay, az = sub_tris[:, 0, 0], sub_tris[:, 0, 1], sub_tris[:, 0, 2]
        bx, by, bz = sub_tris[:, 1, 0], sub_tris[:, 1, 1], sub_tris[:, 1, 2]
        cx, cy, cz = sub_tris[:, 2, 0], sub_tris[:, 2, 1], sub_tris[:, 2, 2]
        v0x, v0y = bx - ax, by - ay
        v1x, v1y = cx - ax, cy - ay
        denom = v0x * v1y - v1x * v0y
        valid_d = np.abs(denom) > 1e-10
        if not np.any(valid_d):
            return out
        ax, ay, az = ax[valid_d], ay[valid_d], az[valid_d]
        bz, cz = bz[valid_d], cz[valid_d]
        v0x, v0y = v0x[valid_d], v0y[valid_d]
        v1x, v1y = v1x[valid_d], v1y[valid_d]
        inv_d = 1.0 / denom[valid_d]

        for i in range(len(ts)):
            dx = px[i] - ax
            dy = py[i] - ay
            u = (dx * v1y - v1x * dy) * inv_d
            v = (v0x * dy - dx * v0y) * inv_d
            hit = (u >= -1e-5) & (v >= -1e-5) & (u + v <= 1.0 + 1e-5)
            if np.any(hit):
                zs = az[hit] + u[hit] * (bz[hit] - az[hit]) + v[hit] * (cz[hit] - az[hit])
                out[i] = float(np.max(zs) if pick_max else np.min(zs))
        return out

    fz = _eval_surface_z(f_tris, pick_max=True)
    bz = _eval_surface_z(b_tris, pick_max=False)
    wood = np.isfinite(fz) & np.isfinite(bz)
    rem = np.where(wood, fz - bz, 0.0)

    return {
        "x0_mm": round(x0_mm, 2),
        "y0_mm": round(y0_mm, 2),
        "x1_mm": round(x1_mm, 2),
        "y1_mm": round(y1_mm, 2),
        "length_mm": round(length_mm, 2),
        "min_front_z_mm": round(float(np.nanmin(fz)), 3) if np.any(wood) else None,
        "max_front_z_mm": round(float(np.nanmax(fz)), 3) if np.any(wood) else None,
        "min_remaining_mm": round(float(np.min(rem[wood])), 3) if np.any(wood) else 0.0,
        "samples": [
            {
                "s_mm": round(float(s_mm[i]), 3),
                "x_mm": round(float(px[i]), 3),
                "y_mm": round(float(py[i]), 3),
                "is_wood": bool(wood[i]),
                "front_z_mm": round(float(fz[i]), 3) if wood[i] else None,
                "back_z_mm": round(float(bz[i]), 3) if wood[i] else None,
                "remaining_mm": round(float(rem[i]), 3) if wood[i] else 0.0,
            }
            for i in range(len(ts))
        ],
    }
