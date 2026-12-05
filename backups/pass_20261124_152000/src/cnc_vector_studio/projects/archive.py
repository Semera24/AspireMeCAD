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
    if not source_image_path.exists():
        raise ProjectArchiveError("Normalized source image is missing; cannot save project.")

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "app_version": APP_VERSION,
        "engine_name": doc.engine_name,
        "engine_version": doc.engine_version,
        "canvas_width_px": doc.canvas_width_px,
        "canvas_height_px": doc.canvas_height_px,
        "physical_width_mm": doc.physical_width_mm,
        "project_name": getattr(doc, "project_name", "Untitled Project"),
        "stock_width_mm": getattr(doc, "stock_width_mm", 0.0),
        "stock_height_mm": getattr(doc, "stock_height_mm", 0.0),
        "stock_thickness_mm": getattr(doc, "stock_thickness_mm", 19.0),
        "groups": getattr(doc, "groups", []),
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
            zf.writestr("manifest.json", json.dumps(manifest, indent=2))
            zf.write(source_image_path, arcname="source_normalized.png")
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
                    )
                )

            doc = VectorDocument(
                canvas_width_px=int(manifest["canvas_width_px"]),
                canvas_height_px=int(manifest["canvas_height_px"]),
                physical_width_mm=float(manifest["physical_width_mm"]),
                raw_svg=raw_svg,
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
                stock_thickness_mm=float(manifest.get("stock_thickness_mm", 19.0)),
                groups=list(manifest.get("groups", [])),
            )
            return doc, source_out
    except ProjectArchiveError:
        raise
    except Exception as exc:
        raise ProjectArchiveError(f"Could not open project '{archive_path.name}': {exc}") from exc

