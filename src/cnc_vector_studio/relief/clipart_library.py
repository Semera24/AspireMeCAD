"""Reusable Built-In & Persistent User Clipart / 16-bit Height Map Library.

- Built-in CC0 samples live inside the application package (`assets/clipart_library/`) and are read-only.
- User-added STL, OBJ, and 16-bit PNG/TIFF height maps live in `~/.cnc_vector_studio/user_clipart_library/`,
  surviving app restarts and app updates, with `.zip` Export/Import for cross-machine backup.
"""
from __future__ import annotations

import json
import shutil
import sys
import uuid
import zipfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Literal

import cv2
import numpy as np
from PIL import Image

from cnc_vector_studio.relief.component_assembly import _parse_obj_triangles, _parse_stl_triangles


@dataclass
class ClipartLibraryEntry:
    entry_id: str
    name: str
    category: str
    source: Literal["builtin", "user"]
    filename: str
    asset_relpath: str
    thumb_relpath: str
    source_url: str = ""
    license_text: str = ""
    file_format: str = "PNG"
    bit_depth: str = "16-bit"
    dimensions_px: list[int] | None = None
    default_width_mm: float = 120.0
    default_height_mm: float = 120.0
    default_relief_height_mm: float = 4.0
    mesh_units: str = "mm"
    mesh_up_axis: str = "Z"
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any], *, source: Literal["builtin", "user"]) -> "ClipartLibraryEntry":
        return cls(
            entry_id=str(d.get("entry_id") or f"usr_{uuid.uuid4().hex[:8]}"),
            name=str(d.get("name") or "Clipart"),
            category=str(d.get("category") or "My Clipart"),
            source=source,
            filename=str(d.get("filename") or ""),
            asset_relpath=str(d.get("asset_relpath") or ""),
            thumb_relpath=str(d.get("thumb_relpath") or ""),
            source_url=str(d.get("source_url") or ""),
            license_text=str(d.get("license_text") or ""),
            file_format=str(d.get("file_format") or "PNG"),
            bit_depth=str(d.get("bit_depth") or "16-bit"),
            dimensions_px=list(d["dimensions_px"]) if isinstance(d.get("dimensions_px"), list) else None,
            default_width_mm=float(d.get("default_width_mm", 120.0)),
            default_height_mm=float(d.get("default_height_mm", 120.0)),
            default_relief_height_mm=float(d.get("default_relief_height_mm", 4.0)),
            mesh_units=str(d.get("mesh_units") or "mm"),
            mesh_up_axis=str(d.get("mesh_up_axis") or "Z"),
            notes=str(d.get("notes") or ""),
        )


def get_bundled_library_dir() -> Path:
    """Return the read-only bundled clipart library directory (works in source and PyInstaller bundle)."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        p = Path(getattr(sys, "_MEIPASS")) / "cnc_vector_studio" / "assets" / "clipart_library"
        if p.exists():
            return p
    return Path(__file__).resolve().parent.parent / "assets" / "clipart_library"


def get_user_library_dir() -> Path:
    """Return the persistent user clipart library directory (~/.cnc_vector_studio/user_clipart_library)."""
    p = Path.home() / ".cnc_vector_studio" / "user_clipart_library"
    (p / "assets").mkdir(parents=True, exist_ok=True)
    (p / "thumbs").mkdir(parents=True, exist_ok=True)
    return p


def resolve_entry_asset_path(entry: ClipartLibraryEntry) -> Path:
    base = get_bundled_library_dir() if entry.source == "builtin" else get_user_library_dir()
    return base / entry.asset_relpath


def resolve_entry_thumb_path(entry: ClipartLibraryEntry) -> Path:
    base = get_bundled_library_dir() if entry.source == "builtin" else get_user_library_dir()
    return base / entry.thumb_relpath


def load_bundled_entries() -> list[ClipartLibraryEntry]:
    root = get_bundled_library_dir()
    mf = root / "manifest.json"
    if not mf.exists():
        return []
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        return [
            ClipartLibraryEntry.from_dict(raw, source="builtin")
            for raw in data.get("entries", [])
            if isinstance(raw, dict)
        ]
    except Exception:
        return []


def load_user_entries() -> list[ClipartLibraryEntry]:
    root = get_user_library_dir()
    mf = root / "manifest.json"
    if not mf.exists():
        return []
    try:
        data = json.loads(mf.read_text(encoding="utf-8"))
        return [
            ClipartLibraryEntry.from_dict(raw, source="user")
            for raw in data.get("entries", [])
            if isinstance(raw, dict)
        ]
    except Exception:
        return []


def save_user_entries(entries: list[ClipartLibraryEntry]) -> None:
    root = get_user_library_dir()
    mf = root / "manifest.json"
    payload = {
        "version": 1,
        "entries": [e.to_dict() for e in entries if e.source == "user"],
    }
    mf.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _rasterize_mesh_oriented(
    path: Path,
    *,
    mesh_units: str = "mm",
    mesh_up_axis: str = "Z",
    grid_res: int = 256,
) -> tuple[np.ndarray, float, float, float] | None:
    ext = path.suffix.lower()
    tris = _parse_stl_triangles(path) if ext == ".stl" else (_parse_obj_triangles(path) if ext == ".obj" else None)
    if tris is None or tris.shape[0] == 0:
        return None
    pts = tris.reshape(-1, 3).astype(np.float32).copy()
    if mesh_up_axis == "Y":
        # Rotate Y-up -> Z-up: (x, y, z) -> (x, z, y)
        pts = pts[:, [0, 2, 1]]
        tris = tris[:, :, [0, 2, 1]]
    elif mesh_up_axis == "X":
        # Rotate X-up -> Z-up: (x, y, z) -> (y, z, x)
        pts = pts[:, [1, 2, 0]]
        tris = tris[:, :, [1, 2, 0]]
    scale = 25.4 if mesh_units == "inch" else 1.0
    pts *= scale
    tris = tris.astype(np.float32) * scale

    min_xyz = pts.min(axis=0)
    max_xyz = pts.max(axis=0)
    dx = max(1e-3, float(max_xyz[0] - min_xyz[0]))
    dy = max(1e-3, float(max_xyz[1] - min_xyz[1]))
    dz = max(1e-3, float(max_xyz[2] - min_xyz[2]))

    gw = max(64, int(grid_res))
    gh = max(64, int(round(gw * (dy / dx))))
    z_buf = np.full((gh, gw), -1e9, dtype=np.float32)

    sx = (gw - 1) / dx
    sy = (gh - 1) / dy
    tri_xy = tris[:, :, :2]
    tri_z = tris[:, :, 2]
    px_x = (tri_xy[:, :, 0] - min_xyz[0]) * sx
    px_y = (max_xyz[1] - tri_xy[:, :, 1]) * sy

    for i in range(tris.shape[0]):
        xs = px_x[i]
        ys = px_y[i]
        zs = tri_z[i]
        x0 = max(0, int(np.floor(xs.min())))
        x1 = min(gw - 1, int(np.ceil(xs.max())))
        y0 = max(0, int(np.floor(ys.min())))
        y1 = min(gh - 1, int(np.ceil(ys.max())))
        if x1 < x0 or y1 < y0:
            continue
        denom = (ys[1] - ys[2]) * (xs[0] - xs[2]) + (xs[2] - xs[1]) * (ys[0] - ys[2])
        if abs(denom) < 1e-6:
            continue
        gx, gy = np.meshgrid(np.arange(x0, x1 + 1, dtype=np.float32), np.arange(y0, y1 + 1, dtype=np.float32))
        w0 = ((ys[1] - ys[2]) * (gx - xs[2]) + (xs[2] - xs[1]) * (gy - ys[2])) / denom
        w1 = ((ys[2] - ys[0]) * (gx - xs[2]) + (xs[0] - xs[2]) * (gy - ys[2])) / denom
        w2 = 1.0 - w0 - w1
        inside = (w0 >= -1e-4) & (w1 >= -1e-4) & (w2 >= -1e-4)
        if not np.any(inside):
            continue
        zi = w0 * zs[0] + w1 * zs[1] + w2 * zs[2]
        sub = z_buf[y0 : y1 + 1, x0 : x1 + 1]
        upd = inside & (zi > sub)
        sub[upd] = zi[upd]

    valid = z_buf > -1e8
    if not np.any(valid):
        return None
    hm = np.zeros_like(z_buf, dtype=np.float32)
    hm[valid] = np.clip((z_buf[valid] - float(min_xyz[2])) / dz, 0.0, 1.0)
    return hm, round(dx, 2), round(dy, 2), round(dz, 2)


def render_shaded_thumbnail_rgb(hm_01: np.ndarray, size: int = 128) -> np.ndarray:
    """Render a clean 3D shaded wood/clay thumbnail RGB uint8 array from normalized [0..1] heightmap."""
    h, w = hm_01.shape[:2]
    scale = min((size - 12) / max(1, w), (size - 12) / max(1, h))
    nw, nh = max(8, int(round(w * scale))), max(8, int(round(h * scale)))
    small = cv2.resize(hm_01.astype(np.float32), (nw, nh), interpolation=cv2.INTER_AREA)
    gx = cv2.Sobel(small, cv2.CV_32F, 1, 0, ksize=3) * 2.2
    gy = cv2.Sobel(small, cv2.CV_32F, 0, 1, ksize=3) * 2.2
    nz = np.ones_like(small)
    norm = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
    shade = np.clip(((-gx * 0.55 - gy * 0.55 + nz * 0.72) / norm), 0.15, 1.0)
    mask = small > 0.015
    canvas = np.full((size, size, 3), 241, dtype=np.uint8)
    ox, oy = (size - nw) // 2, (size - nh) // 2
    sub = canvas[oy : oy + nh, ox : ox + nw]
    sub[mask, 0] = np.clip(shade[mask] * 188, 0, 255).astype(np.uint8)
    sub[mask, 1] = np.clip(shade[mask] * 142, 0, 255).astype(np.uint8)
    sub[mask, 2] = np.clip(shade[mask] * 94, 0, 255).astype(np.uint8)
    return canvas


def inspect_clipart_source(
    file_path: Path,
    *,
    mesh_units: str = "mm",
    mesh_up_axis: str = "Z",
) -> dict[str, Any]:
    """Inspect a PNG/TIFF heightmap or STL/OBJ mesh and return specs + 3D thumbnail RGB."""
    ext = file_path.suffix.lower()
    if ext in (".stl", ".obj"):
        res = _rasterize_mesh_oriented(file_path, mesh_units=mesh_units, mesh_up_axis=mesh_up_axis, grid_res=200)
        if res is None:
            raise ValueError(f"Could not parse 3D mesh: {file_path.name}")
        hm, dx, dy, dz = res
        thumb = render_shaded_thumbnail_rgb(hm, size=128)
        return {
            "kind": "mesh",
            "file_format": ext.lstrip(".").upper(),
            "bit_depth": "3D Mesh",
            "channels": 1,
            "dimensions_px": None,
            "raw_min": 0,
            "raw_max": 1,
            "detected_w_mm": dx,
            "detected_h_mm": dy,
            "detected_z_mm": dz,
            "thumb_rgb": thumb,
        }

    raw = cv2.imread(str(file_path), cv2.IMREAD_UNCHANGED)
    if raw is None:
        raise ValueError(f"Could not read image height map: {file_path.name}")
    ch = 1 if raw.ndim == 2 else raw.shape[2]
    bdepth = "16-bit" if raw.dtype == np.uint16 else ("8-bit" if raw.dtype == np.uint8 else str(raw.dtype))
    gray = raw[:, :, 0] if raw.ndim == 3 else raw
    hm = (gray.astype(np.float32) / 65535.0) if raw.dtype == np.uint16 else (gray.astype(np.float32) / 255.0)
    hm = np.clip(hm, 0.0, 1.0)
    h_px, w_px = hm.shape[:2]
    thumb = render_shaded_thumbnail_rgb(hm, size=128)
    aspect = h_px / max(1.0, float(w_px))
    return {
        "kind": "heightmap",
        "file_format": ext.lstrip(".").upper(),
        "bit_depth": bdepth,
        "channels": ch,
        "dimensions_px": [int(w_px), int(h_px)],
        "raw_min": int(gray.min()),
        "raw_max": int(gray.max()),
        "detected_w_mm": 120.0,
        "detected_h_mm": round(120.0 * aspect, 2),
        "detected_z_mm": 4.0,
        "thumb_rgb": thumb,
    }


def add_file_to_user_library(
    file_path: Path,
    *,
    name: str,
    category: str,
    width_mm: float,
    height_mm: float,
    relief_height_mm: float,
    mesh_units: str = "mm",
    mesh_up_axis: str = "Z",
    notes: str = "",
) -> ClipartLibraryEntry:
    """Copy a user clipart file into ~/.cnc_vector_studio/user_clipart_library/ and save manifest."""
    info = inspect_clipart_source(file_path, mesh_units=mesh_units, mesh_up_axis=mesh_up_axis)
    root = get_user_library_dir()
    uid = uuid.uuid4().hex[:8]
    safe_stem = "".join(c if (c.isalnum() or c in "-_") else "_" for c in name.strip()) or "clipart"
    dest_name = f"{safe_stem}_{uid}{file_path.suffix.lower()}"
    dest_asset = root / "assets" / dest_name
    shutil.copy2(file_path, dest_asset)

    thumb_name = f"{safe_stem}_{uid}.png"
    dest_thumb = root / "thumbs" / thumb_name
    Image.fromarray(info["thumb_rgb"]).save(dest_thumb)

    entry = ClipartLibraryEntry(
        entry_id=f"usr_{uid}",
        name=name.strip() or file_path.stem,
        category=category.strip() or "My Clipart",
        source="user",
        filename=dest_name,
        asset_relpath=f"assets/{dest_name}",
        thumb_relpath=f"thumbs/{thumb_name}",
        source_url="Local User File",
        license_text="User-supplied asset",
        file_format=str(info["file_format"]),
        bit_depth=str(info["bit_depth"]),
        dimensions_px=info["dimensions_px"],
        default_width_mm=round(float(width_mm), 2),
        default_height_mm=round(float(height_mm), 2),
        default_relief_height_mm=round(float(relief_height_mm), 2),
        mesh_units=mesh_units,
        mesh_up_axis=mesh_up_axis,
        notes=notes,
    )
    entries = load_user_entries()
    entries.append(entry)
    save_user_entries(entries)
    return entry


def rename_or_recategorize_user_entry(entry_id: str, new_name: str, new_category: str) -> bool:
    entries = load_user_entries()
    for e in entries:
        if e.entry_id == entry_id:
            e.name = new_name.strip() or e.name
            e.category = new_category.strip() or e.category
            save_user_entries(entries)
            return True
    return False


def remove_user_entry(entry_id: str) -> bool:
    entries = load_user_entries()
    kept: list[ClipartLibraryEntry] = []
    removed: ClipartLibraryEntry | None = None
    for e in entries:
        if e.entry_id == entry_id:
            removed = e
        else:
            kept.append(e)
    if removed is None:
        return False
    save_user_entries(kept)
    try:
        ap = resolve_entry_asset_path(removed)
        if ap.exists():
            ap.unlink()
        tp = resolve_entry_thumb_path(removed)
        if tp.exists():
            tp.unlink()
    except Exception:
        pass
    return True


def export_user_library_zip(zip_path: Path) -> int:
    """Export all user library entries, assets, and thumbnails to a portable .zip archive."""
    root = get_user_library_dir()
    entries = load_user_entries()
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps({"version": 1, "entries": [e.to_dict() for e in entries]}, indent=2))
        for e in entries:
            ap = root / e.asset_relpath
            tp = root / e.thumb_relpath
            if ap.exists():
                zf.write(ap, e.asset_relpath)
            if tp.exists():
                zf.write(tp, e.thumb_relpath)
    return len(entries)


def import_user_library_zip(zip_path: Path) -> int:
    """Import user clipart entries from a portable .zip archive into the persistent user library."""
    root = get_user_library_dir()
    existing = load_user_entries()
    existing_ids = {e.entry_id for e in existing}
    added = 0
    with zipfile.ZipFile(zip_path, "r") as zf:
        if "manifest.json" not in zf.namelist():
            raise ValueError("Invalid clipart library archive: missing manifest.json")
        data = json.loads(zf.read("manifest.json").decode("utf-8"))
        for raw in data.get("entries", []):
            if not isinstance(raw, dict):
                continue
            e = ClipartLibraryEntry.from_dict(raw, source="user")
            if e.entry_id in existing_ids:
                e.entry_id = f"usr_{uuid.uuid4().hex[:8]}"
            # Extract asset & thumb safely
            if e.asset_relpath in zf.namelist():
                target_a = root / "assets" / f"{e.entry_id}_{Path(e.asset_relpath).name}"
                target_a.write_bytes(zf.read(e.asset_relpath))
                e.asset_relpath = f"assets/{target_a.name}"
                e.filename = target_a.name
            if e.thumb_relpath in zf.namelist():
                target_t = root / "thumbs" / f"{e.entry_id}_{Path(e.thumb_relpath).name}"
                target_t.write_bytes(zf.read(e.thumb_relpath))
                e.thumb_relpath = f"thumbs/{target_t.name}"
            existing.append(e)
            existing_ids.add(e.entry_id)
            added += 1
    save_user_entries(existing)
    return added

