"""Convert Unicode system-font text (including Ethiopic/Ge'ez & Latin) into pure CNC Bézier PathRecords.

Inspired by PhysCAD's embedded-geometry text workflow:
- Uses Qt's native QPainterPath.addText so every glyph (Amharic/Ge'ez, English, numerals)
  is converted immediately into exact cubic/line vector contours.
- Zero external font dependencies when opening .cncvector, .svg, .dxf, or generating Mach3 G-code
  on another computer.
"""

from __future__ import annotations

import uuid
from dataclasses import replace

from PySide6.QtCore import QPointF
from PySide6.QtGui import QFont, QFontDatabase, QFontMetricsF, QGuiApplication, QPainterPath

from cnc_vector_studio.domain.models import PathRecord, PathSegment, SubpathRecord, VectorDocument
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds
from cnc_vector_studio.geometry.svg_parser import segments_to_d


RECOMMENDED_CNC_FONTS: list[str] = [
    "Kefa",               # Built-in macOS Ethiopic / Amharic / Ge'ez serif font!
    "Georgia",
    "Times New Roman",
    "Helvetica Neue",
    "Arial",
    "Courier New",
]


def list_available_cnc_fonts() -> list[str]:
    """Return curated + installed font families suitable for CNC engraving."""
    if QGuiApplication.instance() is None:
        return list(RECOMMENDED_CNC_FONTS)
    families = set(QFontDatabase.families())
    ordered = [f for f in RECOMMENDED_CNC_FONTS if f in families]
    for f in sorted(families):
        if f not in ordered and not f.startswith("."):
            ordered.append(f)
    return ordered or list(RECOMMENDED_CNC_FONTS)


def _qpainterpath_to_subpaths(qp: QPainterPath) -> list[SubpathRecord]:
    """Extract exact cubic/line SubpathRecords from a QPainterPath."""
    subpaths: list[SubpathRecord] = []
    cur_segs: list[PathSegment] = []
    start_pt: tuple[float, float] | None = None
    cur_pt: tuple[float, float] = (0.0, 0.0)

    def _flush() -> None:
        nonlocal cur_segs, start_pt
        if not cur_segs:
            start_pt = None
            return
        if start_pt is not None:
            ex, ey = cur_segs[-1].end
            sx, sy = start_pt
            if abs(ex - sx) > 1e-4 or abs(ey - sy) > 1e-4:
                cur_segs.append(PathSegment(kind="line", start=(ex, ey), end=(sx, sy)))
        subpaths.append(
            SubpathRecord(
                segments=tuple(cur_segs),
                closure="explicit_closed",
                closed_explicitly=True,
            )
        )
        cur_segs = []
        start_pt = None

    count = qp.elementCount()
    i = 0
    while i < count:
        el = qp.elementAt(i)
        etype = el.type
        # MoveToElement == 0, LineToElement == 1, CurveToElement == 2
        if etype == QPainterPath.ElementType.MoveToElement:
            _flush()
            cur_pt = (float(el.x), float(el.y))
            start_pt = cur_pt
            i += 1
        elif etype == QPainterPath.ElementType.LineToElement:
            nxt = (float(el.x), float(el.y))
            if abs(nxt[0] - cur_pt[0]) > 1e-5 or abs(nxt[1] - cur_pt[1]) > 1e-5:
                cur_segs.append(PathSegment(kind="line", start=cur_pt, end=nxt))
                cur_pt = nxt
            i += 1
        elif etype == QPainterPath.ElementType.CurveToElement and i + 2 < count:
            e1 = qp.elementAt(i + 1)
            e2 = qp.elementAt(i + 2)
            c1 = (float(el.x), float(el.y))
            c2 = (float(e1.x), float(e1.y))
            end = (float(e2.x), float(e2.y))
            cur_segs.append(PathSegment(kind="cubic", start=cur_pt, end=end, ctrl1=c1, ctrl2=c2))
            cur_pt = end
            i += 3
        else:
            i += 1
    _flush()
    return subpaths


def build_text_path_record(
    doc: VectorDocument,
    text: str,
    *,
    font_family: str = "Kefa",
    height_mm: float = 18.0,
    bold: bool = True,
    placement: str = "pedestal",
    center_x_mm: float | None = None,
    center_y_mm: float | None = None,
    layer_id: str = "layer_engrave",
) -> tuple[PathRecord, dict[str, float]]:
    """Convert Unicode text into a scaled, positioned PathRecord in doc pixel coordinates."""
    cleaned = (text or "").strip()
    if not cleaned:
        raise ValueError("Text string cannot be empty.")
    if QGuiApplication.instance() is None:
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        QGuiApplication([])

    font = QFont(font_family)
    font.setPixelSize(240)
    font.setBold(bool(bold))
    fm = QFontMetricsF(font)

    qp = QPainterPath()
    lines = [ln for ln in cleaned.splitlines() if ln.strip()] or [cleaned]
    line_step = max(200.0, fm.lineSpacing())
    for idx, line in enumerate(lines):
        adv = fm.horizontalAdvance(line)
        qp.addText(QPointF(-adv * 0.5, idx * line_step), font, line)

    raw_sps = _qpainterpath_to_subpaths(qp)
    if not raw_sps:
        raise ValueError(f"Font '{font_family}' produced no vector outlines for '{cleaned}'.")

    xs: list[float] = []
    ys: list[float] = []
    for sp in raw_sps:
        for seg in sp.segments:
            xs.extend([seg.start[0], seg.end[0]])
            ys.extend([seg.start[1], seg.end[1]])
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    raw_w = max(1e-4, max_x - min_x)
    raw_h = max(1e-4, max_y - min_y)
    raw_cx = 0.5 * (min_x + max_x)
    raw_cy = 0.5 * (min_y + max_y)

    mm_per_px = max(1e-6, doc.mm_per_px)
    target_h_mm = max(2.0, float(height_mm)) * max(1, len(lines))
    target_h_px = target_h_mm / mm_per_px
    scale = target_h_px / raw_h

    # Resolve target center in mm
    if placement == "custom" and center_x_mm is not None and center_y_mm is not None:
        tx_mm, ty_mm = float(center_x_mm), float(center_y_mm)
    elif placement == "pedestal" and doc.paths:
        cut_paths = [p for p in doc.paths if p.layer_id == "layer_cut"] or doc.paths
        ab = compute_artwork_bounds(cut_paths, mm_per_px, doc.canvas_width_px, doc.canvas_height_px)
        tx_mm = 0.5 * (ab["min_x_mm"] + ab["max_x_mm"])
        ty_mm = ab["min_y_mm"] + ab["height_mm"] * 0.90
    else:
        tx_mm = doc.physical_width_mm * 0.5
        ty_mm = doc.physical_height_mm * 0.5

    tx_px = tx_mm / mm_per_px
    ty_px = ty_mm / mm_per_px

    def _xform(pt: tuple[float, float]) -> tuple[float, float]:
        return (
            round((pt[0] - raw_cx) * scale + tx_px, 4),
            round((pt[1] - raw_cy) * scale + ty_px, 4),
        )

    final_sps: list[SubpathRecord] = []
    for sp in raw_sps:
        segs = tuple(
            PathSegment(
                kind=s.kind,
                start=_xform(s.start),
                end=_xform(s.end),
                ctrl1=_xform(s.ctrl1) if s.ctrl1 else None,
                ctrl2=_xform(s.ctrl2) if s.ctrl2 else None,
            )
            for s in sp.segments
        )
        final_sps.append(replace(sp, segments=segs))

    sps_tuple = tuple(final_sps)
    is_eng = "engrav" in layer_id.lower()
    rec = PathRecord(
        path_id=f"text_{uuid.uuid4().hex[:6]}",
        subpaths=sps_tuple,
        fill="#0284c7" if is_eng else "#000000",
        stroke="#1d4ed8" if is_eng else "none",
        fill_rule="evenodd",
        d_normalized=segments_to_d(sps_tuple),
        layer_id=layer_id,
        geometry_kind="area" if is_eng else "boundary",
    )
    info = {
        "width_mm": round(raw_w * scale * mm_per_px, 2),
        "height_mm": round(raw_h * scale * mm_per_px, 2),
        "center_x_mm": round(tx_mm, 2),
        "center_y_mm": round(ty_mm, 2),
        "contour_count": len(sps_tuple),
    }
    return rec, info

