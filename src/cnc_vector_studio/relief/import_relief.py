"""Offline 'Import Relief to Face' Engine (Binary/ASCII STL + 16-bit PNG/TIFF Heightmap).

Supports importing external 3D reliefs (e.g., SculptOK, EasyCreate, artist STL/heightmaps) onto
Front or Back face (Whole artwork or Selected region) while strictly preserving the approved
master outer contour, 27 shared through-holes, stock origin, and flip alignment.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import Image


def inspect_external_relief_file(file_path: str | Path) -> dict[str, Any]:
    """Inspect an STL or 16-bit PNG/TIFF file and report its bounds, format, and JSON sidecar if present."""
    p = Path(file_path)
    if not p.exists():
        raise FileNotFoundError(f"Relief file not found: {p}")
    suf = p.suffix.lower()
    if suf == ".stl":
        verts = _load_stl_vertices(p)
        mn = verts.reshape(-1, 3).min(axis=0)
        mx = verts.reshape(-1, 3).max(axis=0)
        sz = mx - mn
        return {
            "kind": "stl",
            "path": str(p),
            "filename": p.name,
            "triangles": int(len(verts)),
            "bounds_min": [round(float(x), 3) for x in mn],
            "bounds_max": [round(float(x), 3) for x in mx],
            "size_raw": [round(float(x), 3) for x in sz],
            "suggested_units": "in" if float(max(sz[0], sz[1])) < 40.0 else "mm",
            "has_sidecar": False,
        }

    # 16-bit or 8-bit PNG / TIFF heightmap
    with Image.open(p) as im:
        w, h = im.size
        mode = im.mode
    sidecar = p.with_suffix(".json")
    meta = {}
    if sidecar.exists():
        try:
            meta = json.loads(sidecar.read_text(encoding="utf-8"))
        except Exception:
            meta = {}
    return {
        "kind": "heightmap",
        "path": str(p),
        "filename": p.name,
        "width_px": int(w),
        "height_px": int(h),
        "image_mode": mode,
        "has_sidecar": bool(meta),
        "sidecar": meta,
        "width_mm": float(meta.get("width_mm", 0.0)),
        "height_mm": float(meta.get("height_mm", 0.0)),
        "z_range_mm": float(meta.get("z_range_mm", 4.0)),
    }


def _load_stl_vertices(stl_path: Path) -> np.ndarray:
    """Load binary or ASCII STL into `(N, 3, 3)` float32 triangle vertices."""
    raw = stl_path.read_bytes()
    if len(raw) >= 84:
        n_tris = struct.unpack_from("<I", raw, 80)[0]
        if 84 + 50 * n_tris == len(raw):
            dt = np.dtype([("n", "<f4", 3), ("v", "<f4", (3, 3)), ("attr", "<u2")])
            return np.frombuffer(raw, dtype=dt, offset=84, count=n_tris)["v"].copy()
    # Fallback ASCII STL parser
    tris: list[list[list[float]]] = []
    cur: list[list[float]] = []
    for line in raw.decode("utf-8", errors="ignore").splitlines():
        ls = line.strip()
        if ls.startswith("vertex "):
            parts = ls.split()
            if len(parts) >= 4:
                cur.append([float(parts[1]), float(parts[2]), float(parts[3])])
                if len(cur) == 3:
                    tris.append(cur)
                    cur = []
    if not tris:
        raise ValueError(f"Could not parse triangles from STL: {stl_path.name}")
    return np.array(tris, dtype=np.float32)


def rasterize_stl_to_heightmap16(
    stl_path: str | Path,
    dest_png_path: str | Path,
    *,
    units: str = "mm",
    outward_axis: str = "+z",
    base_clip_pct: float = 0.0,
    grid_res: int = 768,
) -> dict[str, Any]:
    """Rasterize an STL mesh into a clean 16-bit PNG heightmap with optional rectangular-plaque base clipping."""
    p = Path(stl_path)
    verts = _load_stl_vertices(p).astype(np.float32)
    scale = 25.4 if str(units).lower() in ("in", "inch", "inches") else 1.0
    verts *= scale
    if str(outward_axis).lower() == "-z":
        verts[:, :, 2] = -verts[:, :, 2]

    all_v = verts.reshape(-1, 3)
    x0, y0, z0 = float(all_v[:, 0].min()), float(all_v[:, 1].min()), float(all_v[:, 2].min())
    x1, y1, z1 = float(all_v[:, 0].max()), float(all_v[:, 1].max()), float(all_v[:, 2].max())
    w_mm = max(1e-3, x1 - x0)
    h_mm = max(1e-3, y1 - y0)
    z_span = max(1e-3, z1 - z0)

    aspect = w_mm / h_mm
    if aspect >= 1.0:
        gw = int(grid_res)
        gh = max(32, int(round(grid_res / aspect)))
    else:
        gh = int(grid_res)
        gw = max(32, int(round(grid_res * aspect)))

    # Project triangle vertices + centroids into a fast max-Z buffer (flipped Y so row 0 = top)
    zbuf = np.full((gh, gw), -1e9, dtype=np.float32)
    centroids = verts.mean(axis=1)
    pts = np.vstack([all_v, centroids])
    px = np.clip(np.rint(((pts[:, 0] - x0) / w_mm) * (gw - 1)), 0, gw - 1).astype(np.int32)
    py = np.clip(np.rint(((y1 - pts[:, 1]) / h_mm) * (gh - 1)), 0, gh - 1).astype(np.int32)
    np.maximum.at(zbuf, (py, px), pts[:, 2])

    valid = zbuf > -1e8
    if not np.any(valid):
        raise ValueError("STL produced empty heightmap.")
    # Fill tiny 1-2px gaps between sparse triangle vertices cleanly
    z_clean = np.where(valid, zbuf, z0).astype(np.float32)
    k3 = np.ones((3, 3), np.uint8)
    closed_v = cv2.morphologyEx(valid.astype(np.uint8), cv2.MORPH_CLOSE, k3) > 0
    pin = closed_v & (~valid)
    if np.any(pin):
        z_dil = cv2.dilate(z_clean, k3)
        z_clean[pin] = z_dil[pin]
        valid = closed_v

    # Optional rectangular-plaque base clipping (clips flat plaque base to 0 so openings are never filled!)
    z_base = z0 + z_span * max(0.0, min(0.85, float(base_clip_pct) / 100.0))
    z_rel = np.where(valid, np.maximum(0.0, z_clean - z_base), 0.0)
    z_max_rel = max(1e-4, float(z_rel.max()))
    u16 = np.rint(np.clip(z_rel / z_max_rel, 0.0, 1.0) * 65535.0).astype(np.uint16)

    out_p = Path(dest_png_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(u16).save(out_p)
    return {
        "png_path": str(out_p),
        "width_mm": round(w_mm, 3),
        "height_mm": round(h_mm, 3),
        "z_range_mm": round(z_max_rel, 3),
        "base_clip_pct": float(base_clip_pct),
        "triangles": int(len(verts)),
    }


def crop_photo_to_wood_silhouette(
    src_path: str | Path,
    dest_path: str | Path,
) -> dict[str, Any]:
    """Detect the wooden carving silhouette against a studio border (alpha, white, or warm-beige)
    and crop tightly to the wood bounds while preserving exact photo proportions.
    """
    p = Path(src_path)
    raw = cv2.imread(str(p), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ValueError(f"Could not read image: {p}")

    # Leave 16-bit grayscale heightmaps untouched
    if raw.dtype == np.uint16 or raw.ndim == 2:
        out_p = Path(dest_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        cv2.imwrite(str(out_p), raw)
        h, w = raw.shape[:2]
        return {"cropped": False, "png_path": str(out_p), "orig_size": (w, h), "crop_size": (w, h), "bbox_px": (0, 0, w, h)}

    h, w = raw.shape[:2]
    if raw.shape[2] == 4 and int(np.sum(raw[:, :, 3] < 20)) > int(0.02 * h * w):
        fg = raw[:, :, 3] > 20
        bgr = raw[:, :, :3]
    else:
        bgr = raw[:, :, :3]
        # Compute LAB distance from the 4 corner studio backdrop patches
        lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
        c_sz = max(8, min(24, h // 40, w // 40))
        corners = np.vstack([
            lab[:c_sz, :c_sz].reshape(-1, 3),
            lab[:c_sz, -c_sz:].reshape(-1, 3),
            lab[-c_sz:, :c_sz].reshape(-1, 3),
            lab[-c_sz:, -c_sz:].reshape(-1, 3),
        ])
        bg_lab = np.median(corners, axis=0)
        dist = np.linalg.norm(lab - bg_lab, axis=2)
        # Studio backdrop is low-distance from corner median; flood-fill from image border so interior bright spots stay solid
        bg_cand = (dist < 22.0).astype(np.uint8)
        ff = bg_cand.copy()
        ff_mask = np.zeros((h + 2, w + 2), np.uint8)
        for sx, sy in ((0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1), (w // 2, 0), (w // 2, h - 1)):
            if ff[sy, sx] == 1:
                cv2.floodFill(ff, ff_mask, (sx, sy), 2)
        bg_connected = (ff == 2)
        fg = ~bg_connected
        fg = cv2.morphologyEx(fg.astype(np.uint8), cv2.MORPH_OPEN, np.ones((7, 7), np.uint8)) > 0

    ys, xs = np.where(fg)
    if len(xs) < 100 or len(ys) < 100:
        x0, y0, x1, y1 = 0, 0, w, h
    else:
        x0, y0, x1, y1 = int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1

    cropped_img = bgr[y0:y1, x0:x1]
    out_p = Path(dest_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    cv2.imwrite(str(out_p), cropped_img)
    return {
        "cropped": bool(x0 > 2 or y0 > 2 or x1 < w - 2 or y1 < h - 2),
        "png_path": str(out_p),
        "orig_size": (w, h),
        "crop_size": (x1 - x0, y1 - y0),
        "bbox_px": (x0, y0, x1, y1),
    }

