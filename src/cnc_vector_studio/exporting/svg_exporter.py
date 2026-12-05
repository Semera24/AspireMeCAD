"""SVG export with explicit mm physical dimensions, layers, and atomic file replacement."""

from __future__ import annotations

import os
from pathlib import Path
from xml.sax.saxutils import escape

from cnc_vector_studio.domain.models import VectorDocument


class ExportError(Exception):
    """Raised when an export destination is invalid or cannot be written."""


def build_export_svg(doc: VectorDocument) -> str:
    """Serialize a VectorDocument into clean SVG with explicit mm dimensions and layers."""
    if doc.canvas_width_px <= 0 or doc.canvas_height_px <= 0:
        raise ExportError("Document canvas dimensions must be positive.")
    if doc.physical_width_mm <= 0 or doc.physical_height_mm <= 0:
        raise ExportError("Physical dimensions in mm must be positive.")

    w_mm = doc.physical_width_mm
    h_mm = doc.physical_height_mm
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        (
            f'<svg xmlns="http://www.w3.org/2000/svg" '
            f'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
            f'width="{w_mm:.4f}mm" height="{h_mm:.4f}mm" '
            f'viewBox="0 0 {w_mm / doc.mm_per_px:.6f} {h_mm / doc.mm_per_px:.6f}">'
        ),
        (
            f'  <!-- CNC Vector Studio | engine={escape(doc.engine_name)} '
            f'{escape(doc.engine_version)} | size={w_mm:.2f}x{h_mm:.2f}mm -->'
        ),
    ]

    layer_map = {ly.layer_id: ly for ly in doc.layers}
    grouped: dict[str, list] = {}
    for path in doc.paths:
        if not path.d_normalized:
            continue
        ly = layer_map.get(path.layer_id)
        if ly is not None and not ly.export_enabled:
            continue
        grouped.setdefault(path.layer_id, []).append(path)

    for layer_id, plist in grouped.items():
        ly = layer_map.get(layer_id)
        lname = ly.name if ly else "Main Design"
        lrole = ly.operation_role if ly else "unassigned"
        lines.append(
            f'  <g id="{escape(layer_id)}" data-name="{escape(lname)}" '
            f'data-operation="{escape(lrole)}" inkscape:groupmode="layer" inkscape:label="{escape(lname)}">'
        )
        for path in plist:
            fill = escape(path.fill or "none")
            stroke = escape(path.stroke or "none")
            fill_rule = escape(path.fill_rule or "nonzero")
            pid = escape(path.path_id)
            lines.append(
                f'    <path id="{pid}" d="{path.d_normalized}" '
                f'fill="{fill}" stroke="{stroke}" fill-rule="{fill_rule}" />'
            )
        lines.append("  </g>")

    lines.append("</svg>")
    return "\n".join(lines) + "\n"


def export_svg_atomic(
    doc: VectorDocument,
    dest_path: Path,
    source_image_path: Path | None = None,
) -> Path:
    """Write exported SVG to a sibling temp file and atomically replace destination."""
    if source_image_path is not None:
        try:
            if dest_path.resolve() == source_image_path.resolve():
                raise ExportError("Cannot overwrite the original source image file.")
        except OSError:
            pass

    svg_text = build_export_svg(doc)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".{dest_path.name}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as fh:
            fh.write(svg_text)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, dest_path)
    except OSError as exc:
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        raise ExportError(f"Could not write SVG to '{dest_path}': {exc}") from exc
    return dest_path
