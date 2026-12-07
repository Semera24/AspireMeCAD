"""Portable .cncvector ZIP archive save and load with schema & traversal checks."""

from __future__ import annotations

import json
import os
import zipfile
from dataclasses import asdict
from pathlib import Path

from cnc_vector_studio import __version__ as APP_VERSION
from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    PrepSettings,
    SubpathRecord,
    TraceSettings,
    VectorDocument,
)
from cnc_vector_studio.exporting.svg_exporter import build_export_svg
from cnc_vector_studio.geometry.path_edit import compute_stats

SCHEMA_VERSION = 1
MAX_EXTRACT_BYTES = 250_000_000


class ProjectArchiveError(Exception):
    """Raised when a .cncvector archive cannot be saved or safely opened."""


def save_project_archive(
    dest_path: Path,
    source_image_path: Path,
    doc: VectorDocument,
) -> Path:
    """Atomically save a portable .cncvector ZIP archive."""
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "engine_name": doc.engine_name,
        "engine_version": doc.engine_version,
        "canvas_width_px": doc.canvas_width_px,
        "canvas_height_px": doc.canvas_height_px,
        "physical_width_mm": doc.physical_width_mm,
        "physical_height_mm_override": doc.physical_height_mm_override,
        "mm_per_px_override": doc.mm_per_px_override,
        "project_name": getattr(doc, "project_name", "Untitled Project"),
        "stock_width_mm": getattr(doc, "stock_width_mm", 0.0),
        "stock_height_mm": getattr(doc, "stock_height_mm", 0.0),
        "stock_thickness_mm": getattr(doc, "stock_thickness_mm", 24.0),
        "groups": getattr(doc, "groups", []),
        "cam_settings": getattr(doc, "cam_settings", {}),
        "is_toolpath_stale": getattr(doc, "is_toolpath_stale", True),
        "has_generated_toolpaths": getattr(doc, "has_generated_toolpaths", False),
        "toolpath_revision": getattr(doc, "toolpath_revision", 1),
        "release_state": getattr(doc, "release_state", "draft"),
        "scale_decision": getattr(doc, "scale_decision", {}),
        "relief_model": getattr(doc, "relief_model", {}),
        "project_memory": getattr(doc, "project_memory", {}),
        "source_art_box_norm": list(doc.source_art_box_norm) if getattr(doc, "source_art_box_norm", None) else None,
        "prep_settings": asdict(doc.prep_settings),
        "trace_settings": asdict(doc.trace_settings),
        "layers": [asdict(ly) for ly in doc.layers],
        "paths": [
            {
                "path_id": p.path_id,
                "fill": p.fill,
                "stroke": p.stroke,
                "fill_rule": p.fill_rule,
                "d_normalized": p.d_normalized,
                "layer_id": p.layer_id,
                "group_id": p.group_id,
                "geometry_kind": p.geometry_kind,
                "subpaths": [
                    {
                        "closure": sp.closure,
                        "closed_explicitly": sp.closed_explicitly,
                        "segments": [asdict(s) for s in sp.segments],
                    }
                    for sp in p.subpaths
                ],
            }
            for p in doc.paths
        ],
    }

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            # Bundle any referenced relief heightmap assets inside relief_assets/ so the archive is 100% portable
            rm_copy = json.loads(json.dumps(manifest.get("relief_model", {}) or {}))
            comps_list = rm_copy.get("components", []) if isinstance(rm_copy, dict) else []
            for idx, comp_d in enumerate(comps_list):
                if not isinstance(comp_d, dict):
                    continue
                ap_str = str(comp_d.get("asset_path", "") or "").strip()
                if ap_str:
                    ap_path = Path(ap_str).expanduser()
                    if ap_path.exists() and ap_path.is_file():
                        cid_safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in str(comp_d.get("component_id", f"c{idx}")))
                        fname_safe = "".join(c if (c.isalnum() or c in ".-_") else "_" for c in ap_path.name)
                        arc_entry = f"relief_assets/{cid_safe}_{fname_safe}"
                        zf.write(ap_path, arcname=arc_entry)
                        comp_d["archive_asset_entry"] = arc_entry
            # Also bundle the resulting 16-bit relief heightmap(s) from Relief Regions if present
            for rk, default_arc in (
                ("pro_depth_result_16bit", "relief_assets/pro_depth_result_16bit.png"),
                ("pro_depth_result_16bit_front", "relief_assets/pro_depth_result_front_16bit.png"),
                ("pro_depth_result_16bit_back", "relief_assets/pro_depth_result_back_16bit.png"),
            ):
                res16 = rm_copy.get(rk) if isinstance(rm_copy, dict) else None
                if isinstance(res16, dict):
                    lp_str = str(res16.get("local_path", "") or "").strip()
                    if lp_str:
                        lp_path = Path(lp_str).expanduser()
                        if lp_path.exists() and lp_path.is_file():
                            zf.write(lp_path, arcname=default_arc)
                            res16["archive_entry"] = default_arc

            # Bundle authoritative assembled Front & Back 16-bit heightmaps if present
            asm_meta = rm_copy.get("assembled_relief") if isinstance(rm_copy, dict) else None
            if isinstance(asm_meta, dict):
                for face_k, lp_key, arc_key in (
                    ("front", "front_local_path", "front_archive_entry"),
                    ("back", "back_local_path", "back_archive_entry"),
                ):
                    lp_str = str(asm_meta.get(lp_key, "") or "").strip()
                    if lp_str:
                        lp_path = Path(lp_str).expanduser()
                        if lp_path.exists() and lp_path.is_file():
                            arc_name = f"relief_assets/assembled_{face_k}_16bit.png"
                            zf.write(lp_path, arcname=arc_name)
                            asm_meta[arc_key] = arc_name
            manifest["relief_model"] = rm_copy

            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            if source_image_path and source_image_path.exists():
                zf.write(source_image_path, arcname="source_normalized.png")
            else:
                # 1x1 transparent PNG placeholder for vector-only projects
                zf.writestr(
                    "source_normalized.png",
                    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
                    b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82",
                )
            zf.writestr("raw_trace.svg", doc.raw_svg)
            zf.writestr("clean.svg", build_export_svg(doc))
        os.replace(tmp_path, dest_path)
    except Exception as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise ProjectArchiveError(f"Could not save project: {exc}") from exc
    return dest_path


def load_project_archive(archive_path: Path, work_dir: Path) -> tuple[VectorDocument, Path]:
    """Safely open a .cncvector archive into `work_dir` and reconstruct VectorDocument."""
    if not archive_path.exists():
        raise ProjectArchiveError(f"Project file not found: {archive_path}")

    try:
        with zipfile.ZipFile(archive_path, "r") as zf:
            total_uncompressed = 0
            for info in zf.infolist():
                if info.filename.startswith("/") or ".." in Path(info.filename).parts:
                    raise ProjectArchiveError(f"Unsafe archive entry rejected: {info.filename}")
                total_uncompressed += info.file_size
                if total_uncompressed > MAX_EXTRACT_BYTES:
                    raise ProjectArchiveError("Archive exceeds maximum safe uncompressed size.")

            if "manifest.json" not in zf.namelist() or "source_normalized.png" not in zf.namelist():
                raise ProjectArchiveError("Invalid .cncvector archive: missing required entries.")

            manifest = json.loads(zf.read("manifest.json").decode("utf-8"))
            schema_ver = int(manifest.get("schema_version", 0))
            if schema_ver <= 0 or schema_ver > SCHEMA_VERSION:
                raise ProjectArchiveError(
                    f"Unsupported project schema version {schema_ver} (max supported: {SCHEMA_VERSION})."
                )

            work_dir.mkdir(parents=True, exist_ok=True)
            source_out = work_dir / "source_normalized.png"
            source_out.write_bytes(zf.read("source_normalized.png"))
            raw_svg = zf.read("raw_trace.svg").decode("utf-8") if "raw_trace.svg" in zf.namelist() else ""

            # Extract any bundled relief_assets/* entries and update component asset_path references
            relief_model_dict = dict(manifest.get("relief_model", {}) or {})
            names_set = set(zf.namelist())
            relief_assets_dir = work_dir / "relief_assets"
            if isinstance(relief_model_dict.get("components"), list):
                for comp_d in relief_model_dict["components"]:
                    if not isinstance(comp_d, dict):
                        continue
                    arc_entry = str(comp_d.get("archive_asset_entry", "") or "").strip()
                    if arc_entry and arc_entry in names_set and arc_entry.startswith("relief_assets/"):
                        relief_assets_dir.mkdir(parents=True, exist_ok=True)
                        ext_file = relief_assets_dir / Path(arc_entry).name
                        ext_file.write_bytes(zf.read(arc_entry))
                        comp_d["asset_path"] = str(ext_file.resolve())
            for rk in ("pro_depth_result_16bit", "pro_depth_result_16bit_front", "pro_depth_result_16bit_back"):
                res16_load = relief_model_dict.get(rk)
                if isinstance(res16_load, dict):
                    arc16 = str(res16_load.get("archive_entry", "") or "").strip()
                    if arc16 and arc16 in names_set and arc16.startswith("relief_assets/"):
                        relief_assets_dir.mkdir(parents=True, exist_ok=True)
                        ext16 = relief_assets_dir / Path(arc16).name
                        ext16.write_bytes(zf.read(arc16))
                        res16_load["local_path"] = str(ext16.resolve())

            asm_load = relief_model_dict.get("assembled_relief")
            if isinstance(asm_load, dict):
                for lp_key, arc_key in (
                    ("front_local_path", "front_archive_entry"),
                    ("back_local_path", "back_archive_entry"),
                ):
                    arc_name = str(asm_load.get(arc_key, "") or "").strip()
                    if arc_name and arc_name in names_set and arc_name.startswith("relief_assets/"):
                        relief_assets_dir.mkdir(parents=True, exist_ok=True)
                        ext_asm = relief_assets_dir / Path(arc_name).name
                        ext_asm.write_bytes(zf.read(arc_name))
                        asm_load[lp_key] = str(ext_asm.resolve())

            layers = [LayerRecord(**ly) for ly in manifest.get("layers", [])]
            if not layers:
                layers = [LayerRecord(layer_id="layer_main", name="Main Design")]

            paths: list[PathRecord] = []
            for p in manifest.get("paths", []):
                sps: list[SubpathRecord] = []
                for sp in p.get("subpaths", []):
                    segs = tuple(
                        PathSegment(
                            kind=s["kind"],
                            start=tuple(s["start"]),
                            end=tuple(s["end"]),
                            ctrl1=tuple(s["ctrl1"]) if s.get("ctrl1") else None,
                            ctrl2=tuple(s["ctrl2"]) if s.get("ctrl2") else None,
                        )
                        for s in sp.get("segments", [])
                    )
                    sps.append(
                        SubpathRecord(
                            segments=segs,
                            closure=sp["closure"],
                            closed_explicitly=bool(sp["closed_explicitly"]),
                        )
                    )
                paths.append(
                    PathRecord(
                        path_id=p["path_id"],
                        subpaths=tuple(sps),
                        fill=p.get("fill", "#000000"),
                        stroke=p.get("stroke"),
                        fill_rule=p.get("fill_rule", "nonzero"),
                        d_normalized=p.get("d_normalized", ""),
                        layer_id=p.get("layer_id", "layer_main"),
                        group_id=p.get("group_id"),
                        geometry_kind=p.get("geometry_kind", "unknown"),
                    )
                )

            doc = VectorDocument(
                canvas_width_px=int(manifest["canvas_width_px"]),
                canvas_height_px=int(manifest["canvas_height_px"]),
                physical_width_mm=float(manifest["physical_width_mm"]),
                raw_svg=raw_svg,
                physical_height_mm_override=manifest.get("physical_height_mm_override"),
                mm_per_px_override=manifest.get("mm_per_px_override"),
                paths=paths,
                layers=layers,
                stats=compute_stats(paths),
                engine_name=manifest.get("engine_name", "vtracer"),
                engine_version=manifest.get("engine_version", ""),
                prep_settings=PrepSettings(**manifest.get("prep_settings", {})),
                trace_settings=TraceSettings(**manifest.get("trace_settings", {})),
                project_name=manifest.get("project_name", "Untitled Project"),
                stock_width_mm=float(manifest.get("stock_width_mm", 0.0)),
                stock_height_mm=float(manifest.get("stock_height_mm", 0.0)),
                stock_thickness_mm=float(manifest.get("stock_thickness_mm", 24.0)),
                groups=list(manifest.get("groups", [])),
                cam_settings=dict(manifest.get("cam_settings", {})),
                is_toolpath_stale=bool(manifest.get("is_toolpath_stale", True)),
                has_generated_toolpaths=bool(manifest.get("has_generated_toolpaths", False)),
                toolpath_revision=int(manifest.get("toolpath_revision", 1)),
                release_state=str(manifest.get("release_state", "draft")),
                scale_decision=dict(manifest.get("scale_decision", {})),
                source_art_box_norm=(
                    tuple(float(v) for v in manifest["source_art_box_norm"][:4])
                    if isinstance(manifest.get("source_art_box_norm"), (list, tuple)) and len(manifest["source_art_box_norm"]) >= 4
                    else None
                ),
                relief_model=relief_model_dict,
                project_memory=dict(manifest.get("project_memory", {})),
            )
            return doc, source_out
    except ProjectArchiveError:
        raise
    except Exception as exc:
        raise ProjectArchiveError(f"Could not open project '{archive_path.name}': {exc}") from exc

