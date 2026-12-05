"""VTracer 0.6.15 binary and color tracing adapter."""

from __future__ import annotations

from importlib.metadata import version as pkg_version
from pathlib import Path

import vtracer

from cnc_vector_studio.domain.models import TraceSettings


class TracingError(Exception):
    """Raised when the tracing engine fails to produce valid vector output."""


def get_vtracer_version() -> str:
    """Return installed vtracer package version."""
    try:
        return pkg_version("vtracer")
    except Exception:
        return "unknown"


def trace_image(
    prepared_image_path: Path,
    output_svg_path: Path,
    settings: TraceSettings,
) -> str:
    """Trace a prepared PNG into raw SVG using VTracer 0.6.15 (binary or color)."""
    if not prepared_image_path.exists():
        raise TracingError(f"Prepared image not found: {prepared_image_path}")

    output_svg_path.parent.mkdir(parents=True, exist_ok=True)
    kwargs = {
        "colormode": settings.colormode,
        "mode": "spline",
        "filter_speckle": int(settings.filter_speckle),
        "corner_threshold": int(settings.corner_threshold),
        "length_threshold": float(settings.length_threshold),
        "splice_threshold": int(settings.splice_threshold),
        "path_precision": int(settings.path_precision),
    }
    if settings.colormode == "color":
        kwargs["color_precision"] = int(settings.color_precision)
        kwargs["layer_difference"] = int(settings.layer_difference)

    try:
        vtracer.convert_image_to_svg_py(
            str(prepared_image_path),
            str(output_svg_path),
            **kwargs,
        )
    except Exception as exc:
        raise TracingError(f"VTracer failed: {exc}") from exc

    if not output_svg_path.exists():
        raise TracingError("VTracer did not produce an SVG output file.")

    raw_svg = output_svg_path.read_text(encoding="utf-8")
    if "<svg" not in raw_svg:
        raise TracingError("VTracer output is not a valid SVG document.")
    return raw_svg


def trace_binary_image(
    prepared_image_path: Path,
    output_svg_path: Path,
    settings: TraceSettings,
) -> str:
    """Backward-compatible wrapper for tracing."""
    return trace_image(prepared_image_path, output_svg_path, settings)
