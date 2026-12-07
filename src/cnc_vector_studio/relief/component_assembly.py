"""Generic Project-Driven Two-Sided Multi-Component 3D Relief Assembly Engine.

Works for any CNC project (single-sided relief-only canvases OR two-sided vector-bounded jobs):
- Reads active project canvas size (mm), stock thickness (flagging provisional values), flip axis,
  outer cut boundary (if any), and actual detected openings count (0 when none exist)
- Supports Move (X, Y mm), Resize (W, H mm), Rotate (deg), Mirror H/V, Relief Height, Base Height,
  Edge Blend, Fade (%), Tilt (deg), and Join Modes (Merge Highest, Add, Subtract, Merge Lowest)
- Clips to the project's actual cut boundary & openings (when present) and reports exact overlap warnings
- Computes Front-to-Back Remaining Wood Thickness only inside solid material, respecting the project's flip axis
- Supports saving/loading reusable `.component_set.json` presets outside generic application code
- Exports exact-parity 16-bit PNG + Binary STL meshes for active faces.
"""
from __future__ import annotations

import base64
import json
import math
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.relief.region_layers import export_composited_16bit_and_stl


@dataclass
class ReliefComponentItem:
    """One independently movable, resizable, rotatable 3D relief component on Front or Back."""

    component_id: str = field(default_factory=lambda: f"cmp_{uuid.uuid4().hex[:8]}")
    name: str = "Component"
    face: str = "front"                 # "front" | "back"
    source_png_path: str = ""
    visible: bool = True
    locked: bool = False
    center_x_mm: float = 150.0
    center_y_mm: float = 150.0
    width_mm: float = 120.0
    height_mm: float = 120.0
    rotation_deg: float = 0.0
    mirror_h: bool = False
    mirror_v: bool = False
    shape_height_mm: float = 4.0        # Physical Z relief height in mm
    base_height_mm: float = 0.0         # Optional uniform base plinth (mm) under non-zero pixels
    combine_mode: str = "merge"         # "merge" | "add" | "subtract" | "low"
    edge_feather_mm: float = 1.5        # Soft boundary blend into flat body
    fade_pct: float = 0.0               # 0..80% linear fade
    fade_angle_deg: float = 0.0
    tilt_deg: float = 0.0               # -10..+10 deg planar tilt
    tilt_angle_deg: float = 0.0
    embedded_heightmap_b64: str = ""    # Self-contained 16-bit PNG heightmap payload so projects reopen anywhere

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ReliefComponentItem":
        valid = {k: d[k] for k in cls.__dataclass_fields__ if k in d}
        return cls(**valid)


def load_component_set_json(json_path: str | Path) -> list[ReliefComponentItem]:
    """Load an external reusable `.component_set.json` preset file (paths may be relative to JSON file)."""
    p = Path(json_path)
    data = json.loads(p.read_text(encoding="utf-8"))
    raw_items = data.get("components", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    out: list[ReliefComponentItem] = []
    for raw in raw_items:
        if not isinstance(raw, dict):
            continue
        d = dict(raw)
        d.pop("component_id", None)
        sp = str(d.get("source_png_path") or "")
        if sp and not Path(sp).is_absolute():
            d["source_png_path"] = str((p.parent / sp).resolve())
        out.append(ReliefComponentItem.from_dict(d))
    return out


def save_component_set_json(json_path: str | Path, components: list[ReliefComponentItem], *, set_name: str = "") -> Path:
    """Save a list of components as a reusable `.component_set.json` preset."""
    p = Path(json_path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "format": "cnc_vector_studio_component_set_v1",
        "name": set_name or p.stem,
        "components": [c.to_dict() for c in components],
    }
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return p


def _parse_stl_triangles(path: Path) -> np.ndarray | None:
    """Parse Binary or ASCII STL into float32 array of shape (N, 3, 3) vertices."""
    data = path.read_bytes()
    if len(data) >= 84:
        n_tris = int.from_bytes(data[80:84], "little", signed=False)
        if 84 + n_tris * 50 == len(data) and n_tris > 0:
            dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
            arr = np.frombuffer(data, dtype=dt, count=n_tris, offset=84)
            return np.ascontiguousarray(arr["v"], dtype=np.float32)
    # Fallback: ASCII STL
    verts: list[list[float]] = []
    for line in data.decode("utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s.startswith("vertex "):
            parts = s.split()
            if len(parts) >= 4:
                verts.append([float(parts[1]), float(parts[2]), float(parts[3])])
    if len(verts) >= 3:
        n = (len(verts) // 3) * 3
        return np.array(verts[:n], dtype=np.float32).reshape(-1, 3, 3)
    return None


def _parse_obj_triangles(path: Path) -> np.ndarray | None:
    """Parse Wavefront OBJ vertices & faces (triangles or convex quads/polygons) into (N, 3, 3)."""
    vs: list[list[float]] = []
    tris: list[list[list[float]]] = []
    for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        s = line.strip()
        if s.startswith("v "):
            p = s.split()
            if len(p) >= 4:
                vs.append([float(p[1]), float(p[2]), float(p[3])])
        elif s.startswith("f "):
            idxs: list[int] = []
            for tok in s.split()[1:]:
                vi = int(tok.split("/")[0])
                idxs.append(vi - 1 if vi > 0 else len(vs) + vi)
            for k in range(1, len(idxs) - 1):
                i0, i1, i2 = idxs[0], idxs[k], idxs[k + 1]
                if 0 <= i0 < len(vs) and 0 <= i1 < len(vs) and 0 <= i2 < len(vs):
                    tris.append([vs[i0], vs[i1], vs[i2]])
    if not tris:
        return None
    return np.array(tris, dtype=np.float32)


def rasterize_mesh_to_heightmap_01(path: Path, max_dim: int = 768) -> tuple[np.ndarray, float, float, float] | None:
    """Project an STL or OBJ 3D mesh top-down (+Z) into a crisp normalized [0..1] heightmap + (w_mm, h_mm, z_mm)."""
    ext = path.suffix.lower()
    tris = _parse_stl_triangles(path) if ext == ".stl" else (_parse_obj_triangles(path) if ext == ".obj" else None)
    if tris is None or len(tris) == 0:
        return None

    xs, ys, zs = tris[:, :, 0], tris[:, :, 1], tris[:, :, 2]
    xmin, xmax = float(xs.min()), float(xs.max())
    ymin, ymax = float(ys.min()), float(ys.max())
    zmin, zmax = float(zs.min()), float(zs.max())
    w_mm = max(1e-3, xmax - xmin)
    h_mm = max(1e-3, ymax - ymin)
    z_mm = max(1e-3, zmax - zmin)

    if w_mm >= h_mm:
        gw = max_dim
        gh = max(32, int(round(max_dim * (h_mm / w_mm))))
    else:
        gh = max_dim
        gw = max(32, int(round(max_dim * (w_mm / h_mm))))

    # Fast vectorized vertex & centroid Z-buffer + gentle hole-fill for sparse meshes
    u = np.clip(((xs - xmin) / w_mm) * (gw - 1), 0, gw - 1)
    v = np.clip(((ymax - ys) / h_mm) * (gh - 1), 0, gh - 1)
    zn = np.clip((zs - zmin) / z_mm, 0.0, 1.0)

    zbuf = np.full((gh, gw), -1.0, dtype=np.float32)
    # Sample 3 vertices + 3 edge midpoints + centroid per triangle (7x coverage, super fast in pure NumPy!)
    bary = [(1, 0, 0), (0, 1, 0), (0, 0, 1), (0.5, 0.5, 0), (0, 0.5, 0.5), (0.5, 0, 0.5), (1/3, 1/3, 1/3)]
    for w0, w1, w2 in bary:
        px = np.round(u[:, 0] * w0 + u[:, 1] * w1 + u[:, 2] * w2).astype(np.int32)
        py = np.round(v[:, 0] * w0 + v[:, 1] * w1 + v[:, 2] * w2).astype(np.int32)
        pz = (zn[:, 0] * w0 + zn[:, 1] * w1 + zn[:, 2] * w2).astype(np.float32)
        np.maximum.at(zbuf, (py, px), pz)

    valid = zbuf >= 0.0
    if not np.any(valid):
        return None
    # Fill tiny 1-2 px gaps inside the projected silhouette
    mask_u8 = valid.astype(np.uint8)
    k3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    closed_m = cv2.morphologyEx(mask_u8, cv2.MORPH_CLOSE, k3) > 0
    z_clean = np.where(valid, zbuf, 0.0).astype(np.float32)
    gaps = closed_m & (~valid)
    if np.any(gaps):
        z_dil = cv2.dilate(z_clean, k3)
        z_clean[gaps] = z_dil[gaps]
    z_clean[~closed_m] = 0.0
    return np.clip(z_clean, 0.0, 1.0), w_mm, h_mm, z_mm


def load_heightmap_norm_01(file_path: str | Path) -> np.ndarray | None:
    """Load a 16-bit/8-bit PNG/TIFF heightmap OR an STL/OBJ 3D mesh as float32 normalized to [0.0 .. 1.0]."""
    p = Path(file_path)
    if not p.exists():
        return None
    ext = p.suffix.lower()
    if ext in (".stl", ".obj"):
        res = rasterize_mesh_to_heightmap_01(p)
        return res[0] if res is not None else None
    raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None:
        return None
    if raw.ndim == 3:
        raw = raw[:, :, 0]
    if raw.dtype == np.uint16:
        arr = raw.astype(np.float32) / 65535.0
    else:
        arr = raw.astype(np.float32) / 255.0
    return np.clip(arr, 0.0, 1.0)


def encode_heightmap_01_b64(hm_01: np.ndarray, max_dim: int = 1024) -> str:
    """Encode a normalized [0..1] heightmap as a lossless 16-bit PNG base64 string for self-contained .cncvector files."""
    if hm_01 is None or hm_01.size == 0:
        return ""
    h, w = hm_01.shape[:2]
    arr = hm_01
    if max(h, w) > max_dim:
        sc = float(max_dim) / float(max(h, w))
        arr = cv2.resize(arr, (max(1, int(round(w * sc))), max(1, int(round(h * sc)))), interpolation=cv2.INTER_AREA)
    u16 = np.clip(np.round(arr * 65535.0), 0, 65535).astype(np.uint16)
    ok, buf = cv2.imencode(".png", u16)
    if not ok:
        return ""
    return base64.b64encode(buf.tobytes()).decode("ascii")


def decode_heightmap_b64(b64_str: str) -> np.ndarray | None:
    """Decode a base64 16-bit/8-bit PNG payload back to normalized [0..1] float32 heightmap."""
    if not b64_str:
        return None
    try:
        raw_bytes = base64.b64decode(b64_str)
        arr_buf = np.frombuffer(raw_bytes, dtype=np.uint8)
        raw = cv2.imdecode(arr_buf, cv2.IMREAD_UNCHANGED)
        if raw is None:
            return None
        if raw.ndim == 3:
            raw = raw[:, :, 0]
        if raw.dtype == np.uint16:
            return np.clip(raw.astype(np.float32) / 65535.0, 0.0, 1.0)
        return np.clip(raw.astype(np.float32) / 255.0, 0.0, 1.0)
    except Exception:
        return None


def load_component_heightmap_01(comp: ReliefComponentItem) -> np.ndarray | None:
    """Load component heightmap from source_png_path if available, else fall back to embedded_heightmap_b64."""
    if comp.source_png_path:
        hm = load_heightmap_norm_01(comp.source_png_path)
        if hm is not None:
            return hm
    if getattr(comp, "embedded_heightmap_b64", ""):
        return decode_heightmap_b64(comp.embedded_heightmap_b64)
    return None


def _sample_subpath_mm(sp: Any, mm_per_px: float) -> list[tuple[float, float]]:
    """Sample a SubpathRecord (lines + quadratic/cubic Beziers) into a smooth mm polyline."""
    pts: list[tuple[float, float]] = []
    segs = getattr(sp, "segments", None) or ()
    for seg in segs:
        st = getattr(seg, "start", None)
        en = getattr(seg, "end", None)
        if st is None or en is None:
            continue
        x0, y0 = float(st[0]) * mm_per_px, float(st[1]) * mm_per_px
        x3, y3 = float(en[0]) * mm_per_px, float(en[1]) * mm_per_px
        if not pts:
            pts.append((x0, y0))
        c1 = getattr(seg, "ctrl1", None)
        c2 = getattr(seg, "ctrl2", None)
        if c1 is not None and c2 is not None:
            x1, y1 = float(c1[0]) * mm_per_px, float(c1[1]) * mm_per_px
            x2, y2 = float(c2[0]) * mm_per_px, float(c2[1]) * mm_per_px
            for step in range(1, 7):
                t = step / 6.0
                mt = 1.0 - t
                px = mt**3 * x0 + 3 * mt**2 * t * x1 + 3 * mt * t**2 * x2 + t**3 * x3
                py = mt**3 * y0 + 3 * mt**2 * t * y1 + 3 * mt * t**2 * y2 + t**3 * y3
                pts.append((px, py))
        elif c1 is not None:
            x1, y1 = float(c1[0]) * mm_per_px, float(c1[1]) * mm_per_px
            for step in range(1, 5):
                t = step / 4.0
                mt = 1.0 - t
                px = mt**2 * x0 + 2 * mt * t * x1 + t**2 * x3
                py = mt**2 * y0 + 2 * mt * t * y1 + t**2 * y3
                pts.append((px, py))
        else:
            pts.append((x3, y3))
    return pts


def rasterize_project_geometry_masks(
    doc: Any,
    grid_w: int,
    grid_h: int,
) -> dict[str, Any]:
    """Rasterize the active project's actual outer cut boundary and openings (if any).

    When a project has no closed cut vectors (e.g., a relief-only component project), returns
    `has_vector_boundary=False`, `openings_count=0`, and a full-canvas solid mask for bounded relief preview.
    """
    cw = max(1.0, float(getattr(doc, "physical_width_mm", 300.0) or 300.0))
    ch = max(1.0, float(getattr(doc, "physical_height_mm", 300.0) or 300.0))
    sx = (grid_w - 1) / cw
    sy = (grid_h - 1) / ch

    layer_names = {
        str(getattr(lr, "layer_id", "")): str(getattr(lr, "name", "")).lower()
        for lr in (getattr(doc, "layers", None) or [])
    }

    outer_polys_mm: list[list[tuple[float, float]]] = []
    hole_polys_mm: list[list[tuple[float, float]]] = []

    paths = getattr(doc, "paths", None) or []
    mm_per_px = float(getattr(doc, "mm_per_px", 1.0) or 1.0)
    for pr in paths:
        lid = str(getattr(pr, "layer_id", "") or "")
        lname = layer_names.get(lid, lid).lower()
        gkind = str(getattr(pr, "geometry_kind", "") or "").lower()
        if any(k in lname for k in ("engrav", "score", "pin", "stock", "ref", "guide")):
            continue
        is_hole_layer = ("hole" in lname) or ("inner" in lname) or ("opening" in lname) or ("hole" in gkind)
        subpaths = getattr(pr, "subpaths", None) or ()
        for sp in subpaths:
            pts_mm = _sample_subpath_mm(sp, mm_per_px)
            if len(pts_mm) < 3:
                continue
            if is_hole_layer:
                hole_polys_mm.append(pts_mm)
            else:
                outer_polys_mm.append(pts_mm)

    if outer_polys_mm and len(outer_polys_mm) > 1:
        areas = [float(cv2.contourArea(np.array(p, dtype=np.float32))) for p in outer_polys_mm]
        max_i = int(np.argmax(areas))
        main_outer = outer_polys_mm[max_i]
        for i, p in enumerate(outer_polys_mm):
            if i != max_i and areas[i] >= 15.0:
                hole_polys_mm.append(p)
        outer_polys_mm = [main_outer]

    has_vector_boundary = len(outer_polys_mm) > 0
    outer_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)
    holes_mask = np.zeros((grid_h, grid_w), dtype=np.uint8)

    if has_vector_boundary:
        for poly in outer_polys_mm:
            ipts = np.array([[int(round(x * sx)), int(round(y * sy))] for x, y in poly], dtype=np.int32)
            cv2.fillPoly(outer_mask, [ipts], 1)
        for poly in hole_polys_mm:
            ipts = np.array([[int(round(x * sx)), int(round(y * sy))] for x, y in poly], dtype=np.int32)
            cv2.fillPoly(holes_mask, [ipts], 1)
    else:
        outer_mask[:, :] = 1

    body_bool = (outer_mask > 0) & (holes_mask == 0)
    return {
        "has_vector_boundary": has_vector_boundary,
        "openings_count": len(hole_polys_mm),
        "body_mask": body_bool,
        "outer_mask": outer_mask > 0,
        "holes_mask": holes_mask > 0,
        "outer_polys_mm": outer_polys_mm,
        "hole_polys_mm": hole_polys_mm,
        "canvas_w_mm": cw,
        "canvas_h_mm": ch,
    }


def _flip_array_by_axis(arr: np.ndarray, flip_axis: str) -> np.ndarray:
    """Mirror an array across the project's flip axis ('x' = Left<->Right, 'y' = Top<->Bottom)."""
    return arr[::-1, :] if str(flip_axis).lower().startswith("y") else arr[:, ::-1]


def _warp_component_to_canvas(
    comp: ReliefComponentItem,
    hmap_01: np.ndarray,
    canvas_w_mm: float,
    canvas_h_mm: float,
    grid_w: int,
    grid_h: int,
) -> tuple[np.ndarray, np.ndarray]:
    """Warp one component heightmap into canvas grid -> returns (z_mm, alpha_weight_01)."""
    src = hmap_01.astype(np.float32).copy()
    if comp.mirror_h:
        src = np.ascontiguousarray(src[:, ::-1])
    if comp.mirror_v:
        src = np.ascontiguousarray(src[::-1, :])

    sh, sw = src.shape[:2]
    fg = (src > 1e-4).astype(np.float32)

    if abs(comp.fade_pct) > 0.1 or abs(comp.tilt_deg) > 0.05:
        yy, xx = np.mgrid[0:sh, 0:sw].astype(np.float32)
        u = (xx / max(1.0, float(sw - 1))) - 0.5
        v = (yy / max(1.0, float(sh - 1))) - 0.5
        if abs(comp.fade_pct) > 0.1:
            ang = math.radians(float(comp.fade_angle_deg))
            proj = u * math.cos(ang) + v * math.sin(ang) + 0.5
            fade_f = 1.0 - (float(np.clip(comp.fade_pct, 0.0, 85.0)) / 100.0) * np.clip(proj, 0.0, 1.0)
            src = src * fade_f.astype(np.float32)
        z_local = np.where(fg > 0.5, src * float(comp.shape_height_mm) + float(comp.base_height_mm), 0.0).astype(np.float32)
        if abs(comp.tilt_deg) > 0.05:
            ang_t = math.radians(float(comp.tilt_angle_deg))
            dist_mm = (u * float(comp.width_mm)) * math.cos(ang_t) + (v * float(comp.height_mm)) * math.sin(ang_t)
            tilt_z = dist_mm * math.tan(math.radians(float(np.clip(comp.tilt_deg, -12.0, 12.0))))
            z_local = np.where(fg > 0.5, np.maximum(0.0, z_local + tilt_z), 0.0).astype(np.float32)
    else:
        z_local = np.where(fg > 0.5, src * float(comp.shape_height_mm) + float(comp.base_height_mm), 0.0).astype(np.float32)

    if comp.edge_feather_mm > 0.1 and np.any(fg > 0.5):
        px_c = max(1e-3, float(comp.width_mm) / max(1.0, float(sw)))
        fpx = max(1.0, float(comp.edge_feather_mm) / px_c)
        kf = max(3, int(round(fpx * 2.5)) | 1)
        alpha = cv2.GaussianBlur(fg, (min(51, kf), min(51, kf)), sigmaX=max(0.6, fpx * 0.6))
        alpha = np.where(fg > 0.5, np.clip(alpha, 0.0, 1.0), 0.0).astype(np.float32)
    else:
        alpha = fg

    sx_grid = (float(comp.width_mm) / max(1.0, canvas_w_mm)) * float(grid_w) / max(1.0, float(sw))
    sy_grid = (float(comp.height_mm) / max(1.0, canvas_h_mm)) * float(grid_h) / max(1.0, float(sh))
    cx_grid = (float(comp.center_x_mm) / max(1.0, canvas_w_mm)) * float(grid_w)
    cy_grid = (float(comp.center_y_mm) / max(1.0, canvas_h_mm)) * float(grid_h)

    rad = math.radians(float(comp.rotation_deg))
    c_r, s_r = math.cos(rad), math.sin(rad)

    a00 = c_r * sx_grid
    a01 = -s_r * sy_grid
    a10 = s_r * sx_grid
    a11 = c_r * sy_grid
    tx = cx_grid - (a00 * (sw * 0.5) + a01 * (sh * 0.5))
    ty = cy_grid - (a10 * (sw * 0.5) + a11 * (sh * 0.5))
    M = np.array([[a00, a01, tx], [a10, a11, ty]], dtype=np.float32)

    z_warped = cv2.warpAffine(z_local, M, (grid_w, grid_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
    a_warped = cv2.warpAffine(alpha, M, (grid_w, grid_h), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
    return np.clip(z_warped, 0.0, 50.0).astype(np.float32), np.clip(a_warped, 0.0, 1.0).astype(np.float32)


def compose_two_sided_assembly(
    components: list[ReliefComponentItem],
    *,
    canvas_w_mm: float,
    canvas_h_mm: float,
    stock_thickness_mm: float = 25.0,
    stock_is_provisional: bool = False,
    flip_axis: str = "x",
    has_vector_boundary: bool = False,
    openings_count: int = 0,
    body_mask: np.ndarray | None = None,
    holes_mask: np.ndarray | None = None,
    grid_w: int = 720,
    grid_h: int = 720,
    heightmap_cache: dict[str, np.ndarray] | None = None,
) -> dict[str, Any]:
    """Composite all visible Front & Back components onto the active project geometry and compute remaining wood."""
    if body_mask is None:
        body_bool = np.ones((grid_h, grid_w), dtype=bool)
    else:
        body_bool = body_mask.astype(bool)
        grid_h, grid_w = body_bool.shape[:2]

    holes_bool = holes_mask.astype(bool) if holes_mask is not None else np.zeros((grid_h, grid_w), dtype=bool)
    cache = heightmap_cache if heightmap_cache is not None else {}

    front_z = np.zeros((grid_h, grid_w), dtype=np.float32)
    back_z = np.zeros((grid_h, grid_w), dtype=np.float32)
    front_has_any = False
    back_has_any = False
    hole_overlaps: list[str] = []

    for comp in components:
        if not comp.visible or (not comp.source_png_path and not comp.embedded_heightmap_b64):
            continue
        cache_key = comp.source_png_path or f"emb:{comp.component_id}"
        hm = cache.get(cache_key)
        if hm is None:
            hm = load_component_heightmap_01(comp)
            if hm is None:
                continue
            cache[cache_key] = hm

        zw, aw = _warp_component_to_canvas(comp, hm, canvas_w_mm, canvas_h_mm, grid_w, grid_h)
        if np.any(holes_bool):
            hcheck = _flip_array_by_axis(holes_bool, flip_axis) if comp.face == "back" else holes_bool
            ov_px = int(np.count_nonzero((aw > 0.25) & hcheck))
            if ov_px > 25:
                hole_overlaps.append(f"{comp.name} ({comp.face.upper()}): overlaps opening ({ov_px} px)")

        active = aw > 1e-3
        if not np.any(active):
            continue
        if comp.face == "front":
            front_has_any = True
            target = front_z
        else:
            back_has_any = True
            target = back_z

        cmode = str(comp.combine_mode or "merge").lower()
        if cmode == "add":
            target[active] = target[active] + zw[active] * aw[active]
        elif cmode == "subtract":
            target[active] = np.maximum(0.0, target[active] - zw[active] * aw[active])
        elif cmode == "low":
            low_v = np.where(target > 1e-3, np.minimum(target, zw), zw)
            target[active] = target[active] * (1.0 - aw[active]) + low_v[active] * aw[active]
        else:  # "merge"
            hi_v = np.maximum(target, zw)
            target[active] = target[active] * (1.0 - aw[active]) + hi_v[active] * aw[active]

    back_body_bool = _flip_array_by_axis(body_bool, flip_axis)
    front_z[~body_bool] = 0.0
    back_z[~back_body_bool] = 0.0

    # Remaining wood thickness inside solid material only; compute overlap web where Front & Back overlap!
    front_max = float(front_z[body_bool].max()) if (front_has_any and np.any(body_bool)) else 0.0
    back_max = float(back_z[back_body_bool].max()) if (back_has_any and np.any(back_body_bool)) else 0.0

    front_cut = np.where(body_bool & (front_max > 0.0), np.maximum(0.0, front_max - front_z), 0.0)
    back_z_aligned = _flip_array_by_axis(back_z, flip_axis)
    back_cut_aligned = np.where(body_bool & (back_max > 0.0), np.maximum(0.0, back_max - back_z_aligned), 0.0)
    remaining_wood_mm = np.where(body_bool, float(stock_thickness_mm) - front_cut - back_cut_aligned, 0.0).astype(np.float32)

    overlap_mask = body_bool & (front_z > 1e-3) & (back_z_aligned > 1e-3)
    has_two_sided_overlap = bool(np.any(overlap_mask))
    eval_mask = overlap_mask if has_two_sided_overlap else (body_bool if (front_has_any or back_has_any) else np.zeros_like(body_bool))

    if np.any(eval_mask):
        min_rem_mm = float(remaining_wood_mm[eval_mask].min())
        min_idx_flat = int(np.argmin(np.where(eval_mask, remaining_wood_mm, 1e6)))
        min_r, min_c = divmod(min_idx_flat, grid_w)
        min_x_mm = round((min_c / max(1.0, float(grid_w - 1))) * canvas_w_mm, 1)
        min_y_mm = round((min_r / max(1.0, float(grid_h - 1))) * canvas_h_mm, 1)
    else:
        min_rem_mm, min_x_mm, min_y_mm = float(stock_thickness_mm), 0.0, 0.0

    return {
        "front_z_mm": front_z,
        "back_z_mm": back_z,
        "front_has_any": front_has_any,
        "back_has_any": back_has_any,
        "has_any_component": front_has_any or back_has_any,
        "has_two_sided_overlap": has_two_sided_overlap,
        "has_vector_boundary": has_vector_boundary,
        "openings_count": int(openings_count),
        "flip_axis": flip_axis,
        "body_mask": body_bool,
        "back_body_mask": back_body_bool,
        "holes_mask": holes_bool,
        "remaining_wood_mm": remaining_wood_mm,
        "front_max_z_mm": round(front_max, 3),
        "back_max_z_mm": round(back_max, 3),
        "stock_thickness_mm": round(float(stock_thickness_mm), 2),
        "stock_is_provisional": bool(stock_is_provisional),
        "min_remaining_wood_mm": round(min_rem_mm, 2),
        "min_remaining_xy_mm": (min_x_mm, min_y_mm),
        "safe_web_passed": min_rem_mm >= 6.0,
        "hole_overlaps": hole_overlaps,
        "canvas_w_mm": canvas_w_mm,
        "canvas_h_mm": canvas_h_mm,
    }


def render_thickness_xray_rgb(
    remaining_wood_mm: np.ndarray,
    body_mask: np.ndarray,
    stock_thickness_mm: float,
) -> np.ndarray:
    """Render Front-to-Back Remaining Wood Thickness X-Ray heatmap (Red < 6 mm, Amber 6–10 mm, Green > 10 mm)."""
    h, w = remaining_wood_mm.shape[:2]
    norm = np.clip((remaining_wood_mm - 4.0) / max(1.0, float(stock_thickness_mm) - 4.0), 0.0, 1.0)
    cmap = cv2.applyColorMap((norm * 255).astype(np.uint8), cv2.COLORMAP_TURBO)[:, :, ::-1]
    bg = np.full((h, w, 3), (38, 46, 58), dtype=np.uint8)
    out = np.where(body_mask[..., None], cmap, bg)
    return out.astype(np.uint8)


def export_assembled_faces(
    assembly: dict[str, Any],
    out_dir: Path,
    stem: str = "Assembled_Project",
) -> dict[str, Any]:
    """Export assembled 16-bit PNGs + watertight Binary STLs for every face that has components."""
    out_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = "".join(c if (c.isalnum() or c in ("_", "-")) else "_" for c in (stem or "Assembled_Project")).strip("_") or "Assembled_Project"
    cw = float(assembly["canvas_w_mm"])
    ch = float(assembly["canvas_h_mm"])
    out: dict[str, Any] = {
        "min_remaining_wood_mm": assembly["min_remaining_wood_mm"],
        "safe_web_passed": assembly["safe_web_passed"],
        "hole_overlaps": assembly["hole_overlaps"],
    }
    if assembly.get("front_has_any"):
        fmax = max(0.5, float(assembly["front_max_z_mm"]))
        out["front"] = export_composited_16bit_and_stl(
            assembly["front_z_mm"],
            width_mm=cw,
            height_mm=ch,
            max_z_mm=fmax,
            out_png_path=out_dir / f"{safe_stem}_FRONT_16bit.png",
            out_stl_path=out_dir / f"{safe_stem}_FRONT.stl",
            sample_uvs=[("Front Center", 0.50, 0.50), ("Outside", 0.03, 0.03)],
        )
    if assembly.get("back_has_any"):
        bmax = max(0.5, float(assembly["back_max_z_mm"]))
        out["back"] = export_composited_16bit_and_stl(
            assembly["back_z_mm"],
            width_mm=cw,
            height_mm=ch,
            max_z_mm=bmax,
            out_png_path=out_dir / f"{safe_stem}_BACK_16bit.png",
            out_stl_path=out_dir / f"{safe_stem}_BACK.stl",
            sample_uvs=[("Back Center", 0.50, 0.50), ("Outside", 0.03, 0.03)],
        )
    return out


def generate_two_rail_sweep_png(
    out_png_path: Path,
    *,
    sweep_shape: str = "ring",
    profile_kind: str = "half_round",
    width_mm: float = 120.0,
    height_mm: float = 120.0,
    band_width_mm: float = 18.0,
    grid_px: int = 512,
) -> Path:
    """Aspire-style Two-Rail Sweep generator: sweeps a cross-section profile along a closed/open rail pair into a 16-bit PNG."""
    w_mm = max(10.0, float(width_mm))
    h_mm = max(10.0, float(height_mm))
    bw_mm = max(2.0, min(min(w_mm, h_mm) * 0.48, float(band_width_mm)))

    aspect = w_mm / max(1e-3, h_mm)
    if aspect >= 1.0:
        gw = int(grid_px)
        gh = max(64, int(round(grid_px / aspect)))
    else:
        gh = int(grid_px)
        gw = max(64, int(round(grid_px * aspect)))

    xs = np.linspace(-w_mm * 0.5, w_mm * 0.5, gw, dtype=np.float32)
    ys = np.linspace(-h_mm * 0.5, h_mm * 0.5, gh, dtype=np.float32)
    xx, yy = np.meshgrid(xs, ys)

    half_bw = bw_mm * 0.5
    sh = sweep_shape.lower()
    if sh == "frame":
        # Rectangular border rails
        rx = w_mm * 0.5 - half_bw
        ry = h_mm * 0.5 - half_bw
        dx = np.abs(xx) - rx
        dy = np.abs(yy) - ry
        # Signed distance to rectangle perimeter
        sd_out = np.hypot(np.maximum(dx, 0.0), np.maximum(dy, 0.0))
        sd_in = np.minimum(np.maximum(dx, dy), 0.0)
        dist = np.abs(sd_out + sd_in)
        inside = dist <= half_bw
        u = np.clip((dist / max(1e-3, half_bw)), 0.0, 1.0)  # 0 at rail centerline, 1 at rail edges
    elif sh == "arch":
        # Curved arch ribbon (upper semicircle)
        r_mid = min(w_mm * 0.5, h_mm) - half_bw
        cy = h_mm * 0.5 - half_bw * 0.5
        rad = np.hypot(xx, yy - cy)
        dist = np.abs(rad - r_mid)
        inside = (dist <= half_bw) & (yy <= cy)
        u = np.clip(dist / max(1e-3, half_bw), 0.0, 1.0)
    elif sh == "bar":
        # Straight molding bar across width
        dist = np.abs(yy)
        inside = (dist <= half_bw) & (np.abs(xx) <= (w_mm * 0.5 - 1.0))
        u = np.clip(dist / max(1e-3, half_bw), 0.0, 1.0)
    else:
        # "ring": Circular/elliptical wreath / halo
        rx = max(2.0, w_mm * 0.5 - half_bw)
        ry = max(2.0, h_mm * 0.5 - half_bw)
        # Approximate Euclidean distance to ellipse perimeter
        en = np.hypot(xx / rx, yy / ry)
        dist = np.abs(en - 1.0) * (0.5 * (rx + ry))
        inside = dist <= half_bw
        u = np.clip(dist / max(1e-3, half_bw), 0.0, 1.0)

    pk = profile_kind.lower()
    if pk == "bevel":
        prof = 1.0 - u
    elif pk == "ogee":
        # Smooth architectural S-curve ogee
        prof = 0.5 * (1.0 + np.cos(np.pi * u)) * (0.75 + 0.25 * np.cos(2.0 * np.pi * u))
    elif pk == "cove":
        # Concave flute rising to crisp rim edges
        prof = 0.25 + 0.75 * (u ** 1.6)
    else:
        # "half_round": smooth semicircular arch
        prof = np.sqrt(np.clip(1.0 - u * u, 0.0, 1.0))

    hmap = np.where(inside, np.clip(prof, 0.0, 1.0), 0.0).astype(np.float32)
    hmap_u16 = np.round(hmap * 65535.0).astype(np.uint16)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_png_path), hmap_u16)
    return out_png_path


def generate_extrude_weave_png(
    out_png_path: Path,
    *,
    pattern: str = "basketweave",
    width_mm: float = 160.0,
    height_mm: float = 160.0,
    pitch_mm: float = 20.0,
    strand_width_mm: float = 9.0,
    weave_depth_pct: float = 65.0,
    grid_px: int = 512,
) -> Path:
    """Aspire-style Extrude & Weave generator with true over/under Z weaving at strand intersections."""
    w_mm = max(20.0, float(width_mm))
    h_mm = max(20.0, float(height_mm))
    pitch = max(4.0, float(pitch_mm))
    sw_mm = max(2.0, min(pitch * 0.92, float(strand_width_mm)))
    half_sw = sw_mm * 0.5
    amp = float(np.clip(weave_depth_pct, 10.0, 90.0)) / 100.0

    aspect = w_mm / max(1e-3, h_mm)
    gw = int(grid_px) if aspect >= 1.0 else max(64, int(round(grid_px * aspect)))
    gh = max(64, int(round(grid_px / aspect))) if aspect >= 1.0 else int(grid_px)

    xs = np.linspace(-w_mm * 0.5, w_mm * 0.5, gw, dtype=np.float32)
    ys = np.linspace(-h_mm * 0.5, h_mm * 0.5, gh, dtype=np.float32)
    xx, yy = np.meshgrid(xs, ys)

    pat = pattern.lower()
    if pat == "rope_braid":
        # Classic 2-strand sinusoidal rope border along X
        k = 2.0 * np.pi / pitch
        amp_y = max(3.0, min(h_mm * 0.28, pitch * 0.42))
        y1 = amp_y * np.sin(k * xx)
        y2 = -amp_y * np.sin(k * xx)
        d1 = np.abs(yy - y1)
        d2 = np.abs(yy - y2)
        p1 = np.where(d1 <= half_sw, np.sqrt(np.clip(1.0 - (d1 / half_sw) ** 2, 0.0, 1.0)), 0.0)
        p2 = np.where(d2 <= half_sw, np.sqrt(np.clip(1.0 - (d2 / half_sw) ** 2, 0.0, 1.0)), 0.0)
        # Over/under modulation at crossings
        w1 = 1.0 - amp * 0.5 * (1.0 - np.cos(k * xx))
        w2 = 1.0 - amp * 0.5 * (1.0 + np.cos(k * xx))
        hmap = np.maximum(p1 * w1, p2 * w2).astype(np.float32)
    else:
        if pat == "fishnet":
            # 45-degree diagonal rope fishnet (like Video 1's rope background!)
            c45 = 0.70710678
            u_coord = xx * c45 + yy * c45
            v_coord = -xx * c45 + yy * c45
        else:
            # "basketweave" or "cross_interlace"
            u_coord = xx
            v_coord = yy

        # Strand A runs along u (repeating along v), Strand B runs along v (repeating along u)
        iu = np.floor((u_coord + pitch * 0.5) / pitch)
        iv = np.floor((v_coord + pitch * 0.5) / pitch)
        du = np.abs(u_coord - iu * pitch)
        dv = np.abs(v_coord - iv * pitch)

        prof_a = np.where(dv <= half_sw, np.sqrt(np.clip(1.0 - (dv / half_sw) ** 2, 0.0, 1.0)), 0.0)
        prof_b = np.where(du <= half_sw, np.sqrt(np.clip(1.0 - (du / half_sw) ** 2, 0.0, 1.0)), 0.0)

        # True over/under alternating phase at every intersection
        parity = np.where(((iu.astype(np.int32) + iv.astype(np.int32)) & 1) == 0, 1.0, -1.0)
        phase_a = np.cos(np.pi * (u_coord / pitch)) * np.cos(np.pi * (v_coord / pitch))
        if pat == "cross_interlace":
            # Tighter ornamental double-strand modulation
            z_a = prof_a * (1.0 - amp * 0.5 * (1.0 - phase_a))
            z_b = prof_b * (1.0 - amp * 0.5 * (1.0 + phase_a))
        else:
            z_a = prof_a * (1.0 - amp * 0.5 * (1.0 - parity * np.cos(np.pi * (u_coord - iu * pitch) / pitch)))
            z_b = prof_b * (1.0 - amp * 0.5 * (1.0 + parity * np.cos(np.pi * (v_coord - iv * pitch) / pitch)))
        hmap = np.maximum(z_a, z_b).astype(np.float32)

    hmap = np.clip(hmap, 0.0, 1.0)
    hmap_u16 = np.round(hmap * 65535.0).astype(np.uint16)
    out_png_path.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_png_path), hmap_u16)
    return out_png_path


def extract_component_vector_boundary(
    comp: ReliefComponentItem,
    *,
    width_mm: float,
    height_mm: float,
    mm_per_px: float,
    layer_id: str = "layer_cut",
    grid_res: int = 512,
) -> Any | None:
    """1-Click Create Vector Boundary Around 3D Component (#14): traces exact outer silhouette as a closed PathRecord."""
    from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord

    w_mm = max(1.0, float(width_mm))
    h_mm = max(1.0, float(height_mm))
    mpp = max(1e-6, float(mm_per_px))
    aspect = h_mm / w_mm
    gw = max(64, int(grid_res))
    gh = max(64, int(round(gw * aspect)))

    hmap_01 = load_component_heightmap_01(comp)
    if hmap_01 is None:
        return None
    warped, wmask = _warp_component_to_canvas(comp, hmap_01, w_mm, h_mm, gw, gh)
    if warped is None or wmask is None:
        return None
    bin_mask = ((warped > 0.05) & (wmask > 0.25)).astype(np.uint8) * 255
    if int(np.count_nonzero(bin_mask)) < 16:
        return None

    contours, _ = cv2.findContours(bin_mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return None
    contours = sorted(contours, key=cv2.contourArea, reverse=True)

    sx_px = (w_mm / mpp) / float(gw)
    sy_px = (h_mm / mpp) / float(gh)
    subpaths: list[SubpathRecord] = []
    d_parts: list[str] = []
    for cnt in contours[:4]:
        if cv2.contourArea(cnt) < 16.0:
            continue
        eps = max(1.0, 0.0025 * cv2.arcLength(cnt, True))
        approx = cv2.approxPolyDP(cnt, eps, True).reshape(-1, 2)
        if len(approx) < 3:
            continue
        pts = [(float(p[0]) * sx_px, float(p[1]) * sy_px) for p in approx]
        n = len(pts)
        segs = [PathSegment(kind="line", start=pts[i], end=pts[(i + 1) % n]) for i in range(n)]
        subpaths.append(SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True))
        d_parts.append("M " + " L ".join(f"{x:.2f},{y:.2f}" for x, y in pts) + " Z")
    if not subpaths:
        return None
    return PathRecord(
        path_id=f"bnd3d_{uuid.uuid4().hex[:8]}",
        subpaths=tuple(subpaths),
        fill="none",
        stroke="#0284c7",
        d_normalized=" ".join(d_parts),
        layer_id=layer_id,
        geometry_kind="component_boundary_3d",
    )


def compute_z_clipping_report(
    z_mm: np.ndarray | None,
    board_thickness_mm: float,
) -> dict[str, Any]:
    """Check 3D relief heightmap against board thickness (#15) and return clipping mask + stats."""
    if z_mm is None or z_mm.size == 0:
        return {"max_z_mm": 0.0, "min_z_mm": 0.0, "board_mm": float(board_thickness_mm), "clipped_px": 0, "clipped_mask": None}
    arr = np.asarray(z_mm, dtype=np.float32)
    b_mm = max(0.5, float(board_thickness_mm))
    clipped = arr > (b_mm + 1e-3)
    return {
        "max_z_mm": round(float(np.max(arr)), 3),
        "min_z_mm": round(float(np.min(arr)), 3),
        "board_mm": round(b_mm, 2),
        "clipped_px": int(np.count_nonzero(clipped)),
        "clipped_mask": clipped,
    }


def render_clipart_thumbnail_rgb(file_path: str | Path, size: int = 96) -> np.ndarray | None:
    """Render a fast clay-shaded RGB thumbnail for any local .stl / .obj / 16-bit .png / .tif 3D clipart file (#16)."""
    h01 = load_heightmap_norm_01(file_path)
    if h01 is None or h01.size == 0:
        return None
    th = cv2.resize(h01.astype(np.float32), (size, size), interpolation=cv2.INTER_AREA)
    gx = cv2.Sobel(th, cv2.CV_32F, 1, 0, ksize=3) * 3.5
    gy = cv2.Sobel(th, cv2.CV_32F, 0, 1, ksize=3) * 3.5
    nz = np.ones_like(th)
    norm = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
    lx, ly, lz = -0.45, -0.55, 0.70
    shade = np.clip((-gx * lx - gy * ly + nz * lz) / norm, 0.18, 1.0)
    mask = th > 0.015
    rgb = np.full((size, size, 3), 241, dtype=np.uint8)
    # Warm clay bronze shading on foreground
    r = np.clip(shade * 224.0, 0, 255).astype(np.uint8)
    g = np.clip(shade * 172.0, 0, 255).astype(np.uint8)
    b = np.clip(shade * 124.0, 0, 255).astype(np.uint8)
    rgb[mask, 0] = r[mask]
    rgb[mask, 1] = g[mask]
    rgb[mask, 2] = b[mask]
    return rgb


def slice_relief_into_z_layers(
    z_mm: np.ndarray,
    *,
    width_mm: float,
    height_mm: float,
    slice_thickness_mm: float,
    out_dir: str | Path,
    base_name: str = "relief_slice",
) -> list[Path]:
    """Slice a thick 3D relief heightmap into stackable horizontal Z-layers (#17) saved as 16-bit PNGs."""
    arr = np.asarray(z_mm, dtype=np.float32)
    z_max = float(np.max(arr))
    s_th = max(1.0, float(slice_thickness_mm))
    if z_max <= 1e-3:
        return []
    n_slices = max(1, int(np.ceil(z_max / s_th)))
    out_root = Path(out_dir)
    out_root.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for k in range(n_slices):
        z0 = k * s_th
        z1 = (k + 1) * s_th
        sl = np.clip(arr - z0, 0.0, s_th)
        sl_norm = np.clip(sl / s_th, 0.0, 1.0)
        sl_u16 = np.round(sl_norm * 65535.0).astype(np.uint16)
        p = out_root / f"{base_name}_{k + 1:02d}_z{z0:.1f}-{min(z1, z_max):.1f}mm.png"
        cv2.imwrite(str(p), sl_u16)
        written.append(p)
    return written


def compose_assembly_for_doc(
    doc: Any,
    components: list[ReliefComponentItem] | None = None,
    *,
    grid_max_dim: int = 560,
    flip_axis: str | None = None,
) -> dict[str, Any]:
    """Convenience helper to rasterize `doc` geometry masks and compose Front/Back assembly."""
    rm = getattr(doc, "relief_model", None)
    if not isinstance(rm, dict):
        rm = {}
    if components is None:
        raw = rm.get("assembly_components") or []
        components = [ReliefComponentItem.from_dict(c) for c in raw if isinstance(c, dict)]

    cw = max(10.0, float(getattr(doc, "physical_width_mm", 0.0) or getattr(doc, "stock_width_mm", 400.0) or 400.0))
    ch = max(10.0, float(getattr(doc, "physical_height_mm", 0.0) or getattr(doc, "stock_height_mm", 400.0) or 400.0))
    sth = max(1.0, float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0))
    ts = rm.get("two_sided_setup") if isinstance(rm.get("two_sided_setup"), dict) else {}
    fa = str(flip_axis or ts.get("flip_axis") or rm.get("flip_axis") or "x").lower()

    if cw >= ch:
        grid_w = max(120, int(grid_max_dim))
        grid_h = max(80, int(round(grid_w * (ch / cw))))
    else:
        grid_h = max(120, int(grid_max_dim))
        grid_w = max(80, int(round(grid_h * (cw / ch))))

    masks = rasterize_project_geometry_masks(doc, grid_w, grid_h)
    return compose_two_sided_assembly(
        components,
        canvas_w_mm=cw,
        canvas_h_mm=ch,
        stock_thickness_mm=sth,
        stock_is_provisional=bool(ts.get("stock_is_provisional", False)),
        flip_axis=fa,
        has_vector_boundary=bool(masks.get("has_vector_boundary", False)),
        openings_count=int(masks.get("openings_count", 0) or 0),
        body_mask=masks.get("body_mask"),
        holes_mask=masks.get("holes_mask"),
        grid_w=grid_w,
        grid_h=grid_h,
    )


def persist_assembled_relief_to_doc(
    doc: Any,
    work_dir: str | Path | None,
    asm: dict[str, Any],
) -> dict[str, Any]:
    """
    Save lossless 16-bit Front & Back assembled heightmaps + metadata into `doc.relief_model['assembled_relief']`,
    bump `assembly_rev`, and mark dependent 3D CAM operations stale.
    """
    import hashlib
    from cnc_vector_studio.cam.pipeline_state import bump_revision

    if not isinstance(getattr(doc, "relief_model", None), dict):
        doc.relief_model = {}

    wdir = Path(work_dir) if work_dir else (Path.home() / ".cnc_vector_studio_work")
    ra_dir = wdir / "relief_assets"
    ra_dir.mkdir(parents=True, exist_ok=True)

    front_z = np.asarray(asm.get("front_z_mm"), dtype=np.float32) if asm.get("front_z_mm") is not None else None
    back_z = np.asarray(asm.get("back_z_mm"), dtype=np.float32) if asm.get("back_z_mm") is not None else None
    front_max = max(0.0, float(asm.get("front_max_z_mm", 0.0) or 0.0))
    back_max = max(0.0, float(asm.get("back_max_z_mm", 0.0) or 0.0))

    meta: dict[str, Any] = {
        "baked": True,
        "canvas_w_mm": round(float(asm.get("canvas_w_mm", 0.0) or 0.0), 3),
        "canvas_h_mm": round(float(asm.get("canvas_h_mm", 0.0) or 0.0), 3),
        "stock_thickness_mm": round(float(asm.get("stock_thickness_mm", 25.0) or 25.0), 3),
        "flip_axis": str(asm.get("flip_axis", "x") or "x").lower(),
        "front_has_any": bool(asm.get("front_has_any", False)) and front_max > 1e-4,
        "back_has_any": bool(asm.get("back_has_any", False)) and back_max > 1e-4,
        "front_max_z_mm": round(front_max, 4),
        "back_max_z_mm": round(back_max, 4),
        "min_remaining_wood_mm": round(float(asm.get("min_remaining_wood_mm", 0.0) or 0.0), 4),
        "body_bounds_mm": list(asm.get("body_bounds_mm", []) or []),
        "front_local_path": "",
        "front_archive_entry": "",
        "front_sha256": "",
        "front_shape": [],
        "back_local_path": "",
        "back_archive_entry": "",
        "back_sha256": "",
        "back_shape": [],
    }

    for face_k, arr, zmax, lp_k, arc_k, sha_k, shp_k in (
        ("front", front_z, front_max, "front_local_path", "front_archive_entry", "front_sha256", "front_shape"),
        ("back", back_z, back_max, "back_local_path", "back_archive_entry", "back_sha256", "back_shape"),
    ):
        if arr is not None and arr.ndim == 2 and zmax > 1e-4:
            u16 = np.round((np.clip(arr, 0.0, zmax) / zmax) * 65535.0).astype(np.uint16)
            out_png = ra_dir / f"assembled_{face_k}_16bit.png"
            cv2.imwrite(str(out_png), u16)
            meta[lp_k] = str(out_png.resolve())
            meta[arc_k] = f"relief_assets/assembled_{face_k}_16bit.png"
            meta[sha_k] = hashlib.sha256(out_png.read_bytes()).hexdigest()
            meta[shp_k] = [int(u16.shape[0]), int(u16.shape[1])]

    revs = bump_revision(doc, "assembly", invalidate_ops=True)
    meta["assembly_rev"] = int(revs["assembly_rev"])

    doc.relief_model["assembled_front_max_z_mm"] = round(front_max, 4)
    doc.relief_model["assembled_back_max_z_mm"] = round(back_max, 4)
    doc.relief_model["assembled_min_remaining_wood_mm"] = round(
        float(asm.get("min_remaining_wood_mm", 0.0) or 0.0), 4
    )
    doc.relief_model["assembled_relief"] = meta
    doc.is_dirty = True
    return meta
