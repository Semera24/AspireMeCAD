"""Localhost-only HTTP automation API server for CNC Vector Studio.

Binds strictly to 127.0.0.1 to prevent external network exposure.
Serves the 1:1 Desktop-twin studio UI at / and REST JSON endpoints for automation.
"""

from __future__ import annotations

import base64
import json
import os
import tempfile
import threading
from dataclasses import asdict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from PySide6.QtCore import QBuffer, QIODevice, QRectF, Qt
from PySide6.QtGui import QBrush, QColor, QImage, QPainter, QPainterPath, QPen

from cnc_vector_studio import BUILD_ID, __version__ as APP_VERSION
from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.automation.web_ui_template import CONTROL_PAGE_HTML
from cnc_vector_studio.domain.models import VectorDocument


def _parse_hex_rgb(hex_str: str) -> tuple[int, int, int] | None:
    cleaned = (hex_str or "").strip().lstrip("#")
    if len(cleaned) != 6:
        return None
    try:
        return (int(cleaned[0:2], 16), int(cleaned[2:4], 16), int(cleaned[4:6], 16))
    except ValueError:
        return None


def _render_preview_png(
    doc: VectorDocument,
    mode: str = "filled",
    layer_filter: str = "both",
    max_edge_px: int = 1400,
    cam_job: Any = None,
) -> bytes:
    """Render high-resolution offscreen PNG matching Desktop VectorPreviewView."""
    from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds

    w = max(1, doc.canvas_width_px)
    h = max(1, doc.canvas_height_px)
    min_x, min_y, max_x, max_y = 0.0, 0.0, float(w), float(h)
    has_outside_art = False
    if doc.paths:
        ab = compute_artwork_bounds(doc.paths, doc.mm_per_px, w, h)
        ax0, ay0 = float(ab.get("min_x_px", 0.0)), float(ab.get("min_y_px", 0.0))
        ax1, ay1 = float(ab.get("max_x_px", w)), float(ab.get("max_y_px", h))
        if ax0 < -4.0 or ay0 < -4.0 or ax1 > w + 4.0 or ay1 > h + 4.0:
            has_outside_art = True
            pad = max(w, h) * 0.04
            min_x = min(0.0, ax0) - pad
            min_y = min(0.0, ay0) - pad
            max_x = max(float(w), ax1) + pad
            max_y = max(float(h), ay1) + pad

    scene_w = max(1.0, max_x - min_x)
    scene_h = max(1.0, max_y - min_y)
    scale = min(max_edge_px / scene_w, max_edge_px / scene_h, 2.0)
    img_w = max(100, int(round(scene_w * scale)))
    img_h = max(100, int(round(scene_h * scale)))

    img = QImage(img_w, img_h, QImage.Format.Format_ARGB32_Premultiplied)
    is_dark = mode in ("wireframe", "node", "toolpaths")
    if is_dark:
        img.fill(QColor("#0a0f1d"))
    elif has_outside_art:
        img.fill(QColor("#e2e8f0"))
    else:
        img.fill(QColor("#ffffff"))

    painter = QPainter(img)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.scale(scale, scale)
    painter.translate(-min_x, -min_y)

    if not is_dark and has_outside_art:
        painter.fillRect(QRectF(0.0, 0.0, float(w), float(h)), QColor("#ffffff"))

    role_by_id = {ly.layer_id: ly.operation_role for ly in doc.layers}
    target_layers = set()
    for ly in doc.layers:
        if not ly.visible:
            continue
        if layer_filter == "cut" and ly.operation_role == "cut":
            target_layers.add(ly.layer_id)
        elif layer_filter == "engrave" and ly.operation_role.startswith("engrave"):
            target_layers.add(ly.layer_id)
        elif layer_filter == "both":
            target_layers.add(ly.layer_id)

    for rec in doc.paths:
        if rec.layer_id not in target_layers:
            continue
        role = role_by_id.get(rec.layer_id, "unassigned")
        is_engrave = role.startswith("engrave") or (rec.layer_id == "layer_engrave")
        is_unassigned = role == "unassigned" or (rec.layer_id == "layer_unassigned")

        qp = QPainterPath()
        qp.setFillRule(Qt.FillRule.OddEvenFill if rec.fill_rule == "evenodd" else Qt.FillRule.WindingFill)
        for sp in rec.subpaths:
            if not sp.segments:
                continue
            qp.moveTo(sp.segments[0].start[0], sp.segments[0].start[1])
            for seg in sp.segments:
                if seg.kind == "line":
                    qp.lineTo(seg.end[0], seg.end[1])
                elif seg.kind == "quad" and seg.ctrl1 is not None:
                    qp.quadTo(seg.ctrl1[0], seg.ctrl1[1], seg.end[0], seg.end[1])
                elif seg.kind == "cubic" and seg.ctrl1 is not None and seg.ctrl2 is not None:
                    qp.cubicTo(seg.ctrl1[0], seg.ctrl1[1], seg.ctrl2[0], seg.ctrl2[1], seg.end[0], seg.end[1])
            if sp.closed_explicitly:
                qp.closeSubpath()

        if mode == "filled":
            if is_engrave:
                has_fill = bool(rec.fill and rec.fill != "none")
                painter.setBrush(QBrush(QColor("#2563eb")) if has_fill else Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(QColor("#1d4ed8"), max(0.8, 1.5 / scale)))
            elif is_unassigned:
                painter.setBrush(QBrush(QColor(217, 119, 6, 90)))
                painter.setPen(QPen(QColor("#d97706"), max(1.0, 1.8 / scale)))
            else:
                painter.setBrush(QBrush(QColor("#1a1a1a")))
                painter.setPen(QPen(Qt.PenStyle.NoPen))
            painter.drawPath(qp)

        elif mode == "wireframe":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            if is_engrave:
                painter.setPen(QPen(QColor("#00e5ff"), 1.8))
            else:
                painter.setPen(QPen(QColor("#10b981"), 1.2))
            painter.drawPath(qp)

        elif mode == "node":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#475569"), 1.0))
            painter.drawPath(qp)

            node_brush = QBrush(QColor("#00e5ff") if is_engrave else QColor("#f43f5e"))
            node_pen = QPen(QColor("#ffffff"), 0.8)
            painter.setBrush(node_brush)
            painter.setPen(node_pen)
            node_r = max(2.0, 3.2 / scale)
            for sp in rec.subpaths:
                for seg in sp.segments:
                    painter.drawEllipse(QRectF(seg.start[0] - node_r, seg.start[1] - node_r, node_r * 2, node_r * 2))

        elif mode == "toolpaths":
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor("#334155"), 0.9))
            painter.drawPath(qp)

    # Draw subtle perimeter hold-down tab markers in 2D filled/wireframe modes (matches Desktop VectorPreviewView)
    if cam_job is not None and mode in ("filled", "wireframe"):
        mm_px = doc.mm_per_px if doc.mm_per_px > 0 else 0.2
        painter.setBrush(QBrush(QColor(245, 158, 11, 215)))
        painter.setPen(QPen(QColor("#b45309"), max(0.8, 1.4 / scale)))
        for op in getattr(cam_job, "operations", []):
            for t_info in getattr(op, "tabs_placed", []) or []:
                tx = float(t_info.get("x", 0.0)) / mm_px
                ty = float(t_info.get("y", 0.0)) / mm_px
                r_px = max(3.5 / scale, (float(t_info.get("width_mm", 8.0)) / mm_px) * 0.5)
                painter.drawEllipse(QRectF(tx - r_px, ty - r_px, r_px * 2, r_px * 2))

    # Render Toolpaths Overlay
    if mode == "toolpaths" and cam_job is not None:
        mm_px = doc.mm_per_px if doc.mm_per_px > 0 else 0.2
        op_colors = {
            "OP01_ENGRAVE": QColor("#00e5ff"),
            "OP02_CUTOUTS": QColor("#f43f5e"),
            "OP03_PERIMETER": QColor("#10b981"),
        }
        for op in getattr(cam_job, "operations", []):
            op_obj = getattr(op, "operation", op)
            op_id = getattr(op_obj, "operation_id", getattr(op, "operation_id", ""))
            base_col = op_colors.get(op_id, QColor("#fbbf24"))
            tool_d = getattr(op, "tool_diameter_mm", 3.0)
            pen_w = max(1.2, (tool_d / mm_px) * 0.35)
            cut_pen = QPen(base_col, pen_w, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            tab_pen = QPen(QColor("#facc15"), max(3.0, pen_w * 1.4), Qt.PenStyle.SolidLine)
            ramp_pen = QPen(QColor("#c084fc"), pen_w, Qt.PenStyle.DashLine)

            for t_pass in getattr(op, "passes", []):
                for seg in getattr(t_pass, "segments", []):
                    m_type = getattr(seg, "move_type", "cut")
                    if m_type == "rapid":
                        continue
                    sx_px = seg.start_x / mm_px
                    sy_px = seg.start_y / mm_px
                    ex_px = seg.end_x / mm_px
                    ey_px = seg.end_y / mm_px
                    if m_type == "tab":
                        painter.setPen(tab_pen)
                    elif m_type == "ramp":
                        painter.setPen(ramp_pen)
                    else:
                        painter.setPen(cut_pen)
                    painter.drawLine(sx_px, sy_px, ex_px, ey_px)

    # Crisp Desktop-matching sheet border in filled mode
    if mode == "filled":
        painter.setBrush(Qt.BrushStyle.NoBrush)
        border_w = max(1.0, 2.0 / scale)
        painter.setPen(QPen(QColor("#2563eb"), border_w))
        half = border_w * 0.5
        painter.drawRect(QRectF(half, half, max(1.0, w - border_w), max(1.0, h - border_w)))

    painter.end()

    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


class LocalhostAutomationHandler(BaseHTTPRequestHandler):
    """HTTP request handler restricted strictly to localhost."""

    server_version = "CNCVectorStudioAutomation/1.2.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Silence per-request stdout noise in embedded/background mode
        return

    def session(self) -> ProjectSession:
        return self.server.session  # type: ignore[attr-defined]

    def _send_json(self, data: Any, status: int = 200) -> None:
        raw = json.dumps(data, indent=2).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        content_length = int(self.headers.get("Content-Length", 0))
        if content_length <= 0:
            return {}
        raw = self.rfile.read(content_length).decode("utf-8")
        return json.loads(raw)

    def do_HEAD(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")
        query = parse_qs(parsed.query)

        if path in ("", "/"):
            raw_html = CONTROL_PAGE_HTML.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw_html)))
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
            self.end_headers()
            self.wfile.write(raw_html)
            return

        if path.startswith("/static/"):
            static_dir = Path(__file__).parent / "static"
            file_name = path[len("/static/"):]
            file_path = (static_dir / file_name).resolve()
            if file_path.exists() and file_path.is_file() and static_dir in file_path.parents:
                content = file_path.read_bytes()
                mime = "application/javascript" if file_path.suffix == ".js" else "application/octet-stream"
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", f"{mime}; charset=utf-8")
                self.send_header("Content-Length", str(len(content)))
                self.send_header("Cache-Control", "public, max-age=86400")
                self.end_headers()
                self.wfile.write(content)
                return

        if path in ("/health", "/capabilities"):
            self._send_json({
                "status": "ready",
                "version": APP_VERSION,
                "build_id": BUILD_ID,
                "bound_interface": "127.0.0.1 (localhost-only)",
                "capabilities": [
                    "desktop_twin_web_ui",
                    "new_project_canvas_stock",
                    "resize_canvas_preserve_artwork",
                    "import_into_active_project",
                    "finder_file_upload_and_archive_download",
                    "fit_and_align_commands",
                    "move_rotate_resize_transforms",
                    "clean_shape_replacement",
                    "suggest_shapes_analysis",
                    "import_file",
                    "import_dxf_with_layers",
                    "import_dual_channel_raster",
                    "get_state",
                    "size_artwork_not_page",
                    "fit_inside_envelope",
                    "selected_contour_cleanup",
                    "cutter_clearance_inspection",
                    "retained_wood_bridges",
                    "matching_crown_workflow",
                    "cam_3d_polished_preview_pdf_stl",
                    "mach3_split_and_full_usb_export",
                    "engineering_handoff_zip",
                    "operator_usb_package",
                ],
                "active_document": bool(self.session().doc is not None),
            })
            return

        if path == "/project/presets":
            from cnc_vector_studio.domain.presets import PROJECT_PRESETS, load_project_defaults
            self._send_json({
                "presets": [
                    {
                        "name": p.name,
                        "description": p.description,
                        "canvas_width_mm": p.canvas_width_mm,
                        "canvas_height_mm": p.canvas_height_mm,
                        "stock_width_mm": p.stock_width_mm,
                        "stock_height_mm": p.stock_height_mm,
                        "stock_thickness_mm": p.stock_thickness_mm,
                        "orientation": p.orientation,
                    }
                    for p in PROJECT_PRESETS.values()
                ],
                "defaults": load_project_defaults(),
            })
            return

        if path == "/state":
            try:
                state = self.session().get_state(include_cnc_report=True)
                self._send_json(state)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/preview":
            if self.session().doc is None:
                self._send_json({"error": "No document loaded to preview."}, status=400)
                return
            mode = query.get("mode", ["filled"])[0]
            layers = query.get("layers", ["both"])[0]
            try:
                cam_job = getattr(self.session(), "_cam_job", None)
                png_bytes = _render_preview_png(self.session().doc, mode=mode, layer_filter=layers, cam_job=cam_job)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                self.wfile.write(png_bytes)
            except Exception as exc:
                self._send_json({"error": f"Failed to generate preview: {exc}"}, status=500)
            return

        if path == "/project/download_cncvector":
            doc = self.session().doc
            if doc is None:
                self._send_json({"error": "No active project to save."}, status=400)
                return
            try:
                proj_slug = (doc.project_name or "Cross_Project").replace(" ", "_")
                fname = f"{proj_slug}.cncvector"
                out_path = self.session().export("cncvector", fname)
                raw = out_path.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/project/fonts":
            from cnc_vector_studio.geometry.text_vectors import list_available_cnc_fonts
            self._send_json({"fonts": list_available_cnc_fonts()})
            return

        if path == "/sculpt/region":
            try:
                preset = query.get("preset", ["supporters"])[0]
                cbox_str = query.get("cbox", [""])[0]
                cbox_mm = [float(v) for v in cbox_str.split(",") if v.strip()] if cbox_str else None
                self._send_json(self.session().get_sculpt_region_info(preset, cbox_mm))
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)
            return

        if path == "/sculpt/selection":
            try:
                self._send_json(self.session().get_sculpt_selection())
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=400)
            return

        if path == "/raster_source":
            try:
                info = getattr(self.session(), "image_info", None)
                kind = query.get("kind", ["original"])[0]
                src_p = None
                if info is not None:
                    if kind == "original":
                        for cand in (getattr(info, "source_path", None), getattr(info, "normalized_rgba_path", None), getattr(info, "preview_path", None)):
                            if cand and Path(cand).exists() and Path(cand).suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}:
                                src_p = Path(cand)
                                break
                    else:
                        cand = getattr(info, "preview_path", None) or getattr(info, "normalized_rgba_path", None)
                        if cand and Path(cand).exists():
                            src_p = Path(cand)
                if src_p is None:
                    # Fallback: render clean filled 2D reference image so Raster Split View always works
                    png_bytes = self.session().get_preview_png(mode="filled", layer_filter="both", max_edge_px=1200)
                else:
                    png_bytes = src_p.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(png_bytes)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path in ("/preview_3d", "/export_3d/pdf", "/export_3d/drawing_pdf", "/export_3d/gif", "/export_3d/stl"):
            doc = self.session().doc
            if doc is None:
                self._send_json({"error": "No document loaded for 3D preview."}, status=400)
                return
            try:
                from PySide6.QtWidgets import QApplication
                from cnc_vector_studio.ui.cam_preview_3d import Cam3DPreviewWidget

                if QApplication.instance() is None:
                    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
                    QApplication([])

                w3d = getattr(self.server, "_web_3d_widget", None)
                if w3d is None:
                    w3d = Cam3DPreviewWidget()
                    setattr(self.server, "_web_3d_widget", w3d)

                wood = query.get("wood", ["wanza"])[0]
                custom_wood_rgb = _parse_hex_rgb(query.get("custom_wood", [""])[0])
                finish = query.get("finish", ["satin_varnish"])[0]
                fill = query.get("fill", ["natural"])[0]
                custom_fill_rgb = _parse_hex_rgb(query.get("custom_fill", [""])[0])
                remove_scrap = query.get("remove_scrap", ["1"])[0] == "1"
                show_tp = query.get("show_tp", ["0"])[0] == "1"
                show_clamps = query.get("clamps", ["0"])[0] == "1"
                sim_stage = query.get("stage", ["final"])[0]
                backdrop = query.get("backdrop", ["dark_studio"])[0]
                zscale = float(query.get("zscale", ["1.0"])[0])
                az = float(query.get("az", ["-28.0"])[0])
                el = float(query.get("el", ["48.0"])[0])
                zoom_3d = max(0.35, min(6.0, float(query.get("zoom", ["1.0"])[0])))
                pan_x = float(query.get("pan_x", ["0.0"])[0])
                pan_y = float(query.get("pan_y", ["0.0"])[0])
                vw = max(320, min(2560, int(float(query.get("vw", ["1280"])[0]))))
                vh = max(240, min(1800, int(float(query.get("vh", ["800"])[0]))))
                dpr = max(1.0, min(2.0, float(query.get("dpr", ["1.0"])[0])))
                stock_th = float(query.get("stock_th", [str(getattr(doc, "stock_thickness_mm", 24.0) or 24.0)])[0])
                eng_depth = float(query.get("eng_depth", ["1.5"])[0])
                eng_mode = query.get("eng_mode", ["engrave_follow"])[0]
                lay_mode = query.get("layers", ["both"])[0]
                is_fast = query.get("fast", ["0"])[0] == "1"

                vis_ids = {
                    ly.layer_id for ly in doc.layers
                    if ly.visible and (
                        lay_mode == "both"
                        or (lay_mode == "cut" and ly.operation_role == "cut")
                        or (lay_mode == "engrave" and ly.operation_role.startswith("engrave"))
                    )
                }

                cam_cfg = {
                    "stock_thickness_mm": stock_th,
                    "operations": [
                        {"operation_id": "OP01_ENGRAVE", "operation_type": eng_mode, "target_depth_mm": eng_depth},
                        {"operation_id": "OP02_CUTOUTS", "operation_type": "profile_inside", "target_depth_mm": stock_th},
                        {"operation_id": "OP03_PERIMETER", "operation_type": "profile_outside", "target_depth_mm": stock_th},
                    ],
                }
                w3d.set_visible_layers(vis_ids)
                w3d.remove_scrap = remove_scrap
                w3d.show_toolpaths = show_tp
                w3d.show_clamps_and_datum = show_clamps
                w3d.sim_stage = sim_stage
                w3d.finish_preset_id = finish
                w3d.set_project_state(doc, cam_cfg, getattr(self.session(), "_cam_job", None))
                if custom_wood_rgb is not None:
                    w3d.custom_wood_rgb = custom_wood_rgb
                if custom_fill_rgb is not None:
                    w3d.custom_engrave_rgb = custom_fill_rgb
                w3d.wood_preset_id = wood
                w3d.finish_preset_id = finish
                w3d.engrave_fill_id = fill
                w3d.backdrop_id = backdrop
                w3d.depth_scale_factor = zscale
                w3d.azimuth_deg = az
                w3d.elevation_deg = el
                w3d.zoom_factor = zoom_3d
                w3d.pan_x_px = pan_x
                w3d.pan_y_px = pan_y

                proj_slug = (doc.project_name or "Cross").replace(" ", "_")

                if path == "/preview_3d":
                    is_download = query.get("download", ["0"])[0] == "1"
                    if is_download:
                        img = w3d.render_to_image(1600, 1200, high_quality=True, device_pixel_ratio=1.0)
                    else:
                        eff_dpr = 1.0 if is_fast else dpr
                        img = w3d.render_to_image(vw, vh, high_quality=not is_fast, device_pixel_ratio=eff_dpr)
                    buf = QBuffer()
                    buf.open(QIODevice.OpenModeFlag.WriteOnly)
                    img.save(buf, "PNG")
                    png_bytes = bytes(buf.data())
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/png")
                    if query.get("download", ["0"])[0] == "1":
                        self.send_header("Content-Disposition", f'attachment; filename="{proj_slug}_3D_{finish}.png"')
                    self.send_header("Content-Length", str(len(png_bytes)))
                    self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                    self.end_headers()
                    self.wfile.write(png_bytes)
                    return

                if path == "/export_3d/pdf":
                    fmt = query.get("fmt", ["pdf"])[0].lower()
                    ext = "png" if fmt == "png" else "pdf"
                    ctype = "image/png" if ext == "png" else "application/pdf"
                    with tempfile.TemporaryDirectory() as td:
                        out_sheet = Path(td) / f"{proj_slug}_3D_Presentation_Sheet.{ext}"
                        w3d.export_presentation_sheet(out_sheet)
                        raw_sheet = out_sheet.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Disposition", f'attachment; filename="{proj_slug}_3D_Presentation_Sheet.{ext}"')
                    self.send_header("Content-Length", str(len(raw_sheet)))
                    self.end_headers()
                    self.wfile.write(raw_sheet)
                    return

                if path == "/export_3d/drawing_pdf":
                    fmt = query.get("fmt", ["pdf"])[0].lower()
                    ext = "png" if fmt == "png" else "pdf"
                    ctype = "image/png" if ext == "png" else "application/pdf"
                    with tempfile.TemporaryDirectory() as td:
                        out_dwg = Path(td) / f"{proj_slug}_Shop_Drawing_Dimensioned.{ext}"
                        w3d.export_shop_drawing_pdf(out_dwg)
                        raw_dwg = out_dwg.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", ctype)
                    self.send_header("Content-Disposition", f'attachment; filename="{proj_slug}_Shop_Drawing_Dimensioned.{ext}"')
                    self.send_header("Content-Length", str(len(raw_dwg)))
                    self.end_headers()
                    self.wfile.write(raw_dwg)
                    return

                if path == "/export_3d/gif":
                    with tempfile.TemporaryDirectory() as td:
                        out_gif = Path(td) / f"{proj_slug}_360_Turntable.gif"
                        w3d.export_turntable_gif(out_gif)
                        raw_gif = out_gif.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "image/gif")
                    self.send_header("Content-Disposition", f'attachment; filename="{proj_slug}_360_Turntable.gif"')
                    self.send_header("Content-Length", str(len(raw_gif)))
                    self.end_headers()
                    self.wfile.write(raw_gif)
                    return

                if path == "/export_3d/stl":
                    res_stl = self.session().export_cnc_relief_stl(export_mode="two_sided_solid")
                    out_stl = Path(res_stl["stl_path"])
                    raw_stl = out_stl.read_bytes()
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "application/sla")
                    self.send_header("Content-Disposition", f'attachment; filename="{out_stl.name}"')
                    self.send_header("Content-Length", str(len(raw_stl)))
                    self.end_headers()
                    self.wfile.write(raw_stl)
                    return
            except Exception as exc:
                self._send_json({"error": f"3D render/export error: {exc}"}, status=500)
                return

        if path == "/relief/state":
            try:
                self._send_json(self.session().get_relief_state())
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/relief/openings":
            try:
                self._send_json(self.session().get_detected_openings())
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/relief/scale_choices":
            try:
                self._send_json(self.session().get_part_scale_choices())
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/relief/depth_map":
            try:
                vw = int(float(query.get("w", ["860"])[0]))
                vh = int(float(query.get("h", ["860"])[0]))
                face = query.get("face", ["front"])[0]
                png_bytes = self.session().render_depth_map_bytes(width=vw, height=vh, face=face)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                self.wfile.write(png_bytes)
            except Exception as exc:
                self._send_json({"error": f"Depth map error: {exc}"}, status=500)
            return

        if path == "/relief/preview":
            try:
                vmode = query.get("view", ["finished_solid"])[0]
                vw = int(float(query.get("w", ["920"])[0]))
                vh = int(float(query.get("h", ["920"])[0]))
                az = float(query.get("az", ["-26.0"])[0])
                el = float(query.get("el", ["46.0"])[0])
                crop_s = query.get("crop", [""])[0].strip()
                crop_box = None
                if crop_s:
                    parts = [float(x) for x in crop_s.split(",") if x.strip()]
                    if len(parts) == 4:
                        crop_box = (parts[0], parts[1], parts[2], parts[3])
                photo_op = float(query.get("photo_op", ["0.0"])[0])
                zoom_f = float(query.get("zoom", ["1.0"])[0])
                pan_x_n = float(query.get("pan_x", ["0.0"])[0])
                pan_y_n = float(query.get("pan_y", ["0.0"])[0])
                png_bytes = self.session().render_relief_preview_bytes(
                    view_mode=vmode,
                    width=vw,
                    height=vh,
                    azimuth_deg=az,
                    elevation_deg=el,
                    crop_box_cad_mm=crop_box,
                    photo_overlay_opacity=photo_op if vmode == "front" else 0.0,
                    zoom_factor=zoom_f if vmode == "finished_solid" else 1.0,
                    pan_x_norm=pan_x_n if vmode == "finished_solid" else 0.0,
                    pan_y_norm=pan_y_n if vmode == "finished_solid" else 0.0,
                )
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "image/png")
                self.send_header("Content-Length", str(len(png_bytes)))
                self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
                self.end_headers()
                self.wfile.write(png_bytes)
            except Exception as exc:
                self._send_json({"error": f"Relief preview error: {exc}"}, status=500)
            return

        if path == "/relief/export_stl":
            try:
                emode = query.get("mode", ["two_sided_solid"])[0]
                res_q = query.get("res", [""])[0]
                res_mm = float(res_q) if res_q else None
                res_stl = self.session().export_cnc_relief_stl(
                    export_mode=emode,
                    resolution_mm=res_mm,
                    run_audit=True,
                )
                out_stl = Path(res_stl["stl_path"])
                raw_stl = out_stl.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/sla")
                self.send_header("Content-Disposition", f'attachment; filename="{out_stl.name}"')
                self.send_header("Content-Length", str(len(raw_stl)))
                self.end_headers()
                self.wfile.write(raw_stl)
            except Exception as exc:
                self._send_json({"error": f"Relief STL export error: {exc}"}, status=500)
            return

        if path == "/cam/settings":
            try:
                from cnc_vector_studio.domain.models import get_standard_tool_library
                res = {
                    "settings": self.session().get_cam_settings(),
                    "standard_tools": [asdict(t) for t in get_standard_tool_library()],
                    "release_state": getattr(self.session().doc, "release_state", "draft") if self.session().doc else "no_document",
                    "is_toolpath_stale": getattr(self.session().doc, "is_toolpath_stale", True) if self.session().doc else True,
                }
                self._send_json(res)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        if path == "/download":
            fname = query.get("file", [""])[0]
            if not fname:
                self._send_json({"error": "Missing 'file' parameter"}, status=400)
                return
            try:
                fpath = self.session().safe_resolve_path(self.session().workspace_dir / fname, must_exist=True)
                data = fpath.read_bytes()
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fpath.name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
            except PermissionError as exc:
                self._send_json({"error": str(exc)}, status=403)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=404)
            return

        if path == "/profiles":
            try:
                ops = self.session().list_operator_profiles()
                macs = self.session().list_machine_profiles()
                self._send_json({"operators": ops, "machines": macs})
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=500)
            return

        self._send_json({"error": f"Endpoint not found: {self.path}"}, status=404)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/")

        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=400)
            return

        try:
            if path == "/admin/shutdown":
                if self.client_address[0] not in ("127.0.0.1", "::1"):
                    self._send_json({"error": "Forbidden"}, status=403)
                    return
                self._send_json({"success": True, "status": "shutting_down"})
                threading.Thread(target=self.server.shutdown, daemon=True).start()
                return

            if path == "/project/upload_file":
                raw_name = Path(str(body.get("filename", "uploaded.svg"))).name
                safe_name = "".join(c for c in raw_name if c.isalnum() or c in "._- ") or "uploaded.svg"
                data_b64 = str(body.get("data_b64", ""))
                if not data_b64:
                    self._send_json({"error": "Missing 'data_b64'."}, status=400)
                    return
                action = str(body.get("action", "import"))
                uploads_dir = self.session().workspace_dir / "uploads"
                uploads_dir.mkdir(parents=True, exist_ok=True)
                saved_path = uploads_dir / safe_name
                saved_path.write_bytes(base64.b64decode(data_b64))

                if saved_path.suffix.lower() == ".cncvector" or action == "open":
                    st = self.session().load_project(saved_path)
                    self._send_json({"success": True, "state": st})
                else:
                    if self.session().doc is None:
                        self.session().new_project(
                            project_name=saved_path.stem,
                            canvas_width_mm=550.0,
                            canvas_height_mm=900.0,
                            stock_width_mm=600.0,
                            stock_height_mm=950.0,
                            stock_thickness_mm=24.0,
                            force=True,
                        )
                    is_raster = saved_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
                    imp_mode = str(body.get("mode", "fit" if is_raster else "keep"))
                    rep_flag = bool(body.get("replace_existing", True))
                    res = self.session().import_into_project(
                        file_path=saved_path,
                        mode=imp_mode,
                        margin_mm=float(body.get("margin_mm", 10.0)),
                        replace_existing=rep_flag,
                    )
                    self._send_json(res)
                return

            if path == "/project/retrace":
                sp_val = int(body.get("filter_speckle", 4))
                m_mm = float(body.get("margin_mm", 10.0))
                res = self.session().retrace_active_raster(filter_speckle=sp_val, margin_mm=m_mm)
                self._send_json(res)
                return

            if path == "/project/add_text":
                txt = str(body.get("text", "")).strip()
                if not txt:
                    self._send_json({"error": "Missing 'text'."}, status=400)
                    return
                res = self.session().add_engraving_text(
                    txt,
                    font_family=str(body.get("font_family", "Kefa")),
                    height_mm=float(body.get("height_mm", 18.0)),
                    bold=bool(body.get("bold", True)),
                    placement=str(body.get("placement", "pedestal")),
                    center_x_mm=float(body["center_x_mm"]) if body.get("center_x_mm") is not None else None,
                    center_y_mm=float(body["center_y_mm"]) if body.get("center_y_mm") is not None else None,
                    layer_id=str(body.get("layer_id", "layer_engrave")),
                )
                self._send_json(res)
                return

            if path == "/sculpt/select":
                res = self.session().sculpt_select(
                    action=str(body.get("action", "set")),
                    spec=body.get("spec"),
                    pt_mm=body.get("pt_mm"),
                    pt_a_mm=body.get("pt_a_mm"),
                    pt_b_mm=body.get("pt_b_mm"),
                    additive=bool(body.get("additive", False)),
                    dx_mm=float(body.get("dx_mm", 0.0)),
                    dy_mm=float(body.get("dy_mm", 0.0)),
                    new_rect_mm=body.get("new_rect_mm"),
                    pin_box_mm=body.get("pin_box_mm"),
                    on_active_preview=str(body.get("on_active_preview", "prompt")),
                )
                self._send_json(res)
                return

            if path == "/sculpt/preview":
                res = self.session().sculpt_preview_v2(
                    seq=int(body.get("seq", 0)),
                    selection=body.get("selection"),
                    params=body.get("params") or body,
                )
                self._send_json(res)
                return

            if path == "/sculpt/commit":
                res = self.session().sculpt_commit_v2(
                    selection=body.get("selection"),
                    params=body.get("params"),
                    min_bridge_mm=float(body.get("min_bridge_mm", 3.0)),
                )
                self._send_json(res)
                return

            if path == "/sculpt/cancel":
                res = self.session().sculpt_cancel_v2()
                self._send_json(res)
                return

            if path == "/sculpt/apply":
                res = self.session().sculpt_artwork(
                    mode=str(body.get("mode", "regional")),
                    region_preset=str(body.get("region_preset", "supporters")),
                    custom_box_mm=body.get("custom_box_mm"),
                    stretch_x_pct=float(body.get("stretch_x_pct", 0.0)),
                    bend_arch_mm=float(body.get("bend_arch_mm", 0.0)),
                    tip_flare_pct=float(body.get("tip_flare_pct", 0.0)),
                    vertical_scale_pct=float(body.get("vertical_scale_pct", 0.0)),
                    taper_x_pct=float(body.get("taper_x_pct", 0.0)),
                    falloff_mm=float(body.get("falloff_mm", 28.0)),
                    mirror_symmetry=bool(body.get("mirror_symmetry", True)),
                    pin_center_stem=bool(body.get("pin_center_stem", True)),
                    start_mm=body.get("start_mm"),
                    delta_mm=body.get("delta_mm"),
                    radius_mm=float(body.get("radius_mm", 65.0)),
                    preview=bool(body.get("preview", False)),
                    commit_preview=bool(body.get("commit_preview", False)),
                    cancel_preview=bool(body.get("cancel_preview", False)),
                )
                self._send_json(res)
                return

            if path == "/project/new":
                res = self.session().new_project(
                    project_name=body.get("project_name", "Untitled Project"),
                    preset_name=body.get("preset_name"),
                    canvas_width_mm=float(body.get("canvas_width_mm", 550.0)),
                    canvas_height_mm=float(body.get("canvas_height_mm", 900.0)),
                    stock_width_mm=float(body.get("stock_width_mm", 600.0)),
                    stock_height_mm=float(body.get("stock_height_mm", 950.0)),
                    stock_thickness_mm=float(body.get("stock_thickness_mm", 25.0)),
                    orientation=body.get("orientation", "portrait"),
                    save_as_default=bool(body.get("save_as_default", False)),
                    force=bool(body.get("force", False)),
                )
                self._send_json(res)
                return

            if path == "/project/resize_canvas":
                cw = float(body.get("canvas_width_mm"))
                ch = float(body.get("canvas_height_mm"))
                sw = float(body["stock_width_mm"]) if "stock_width_mm" in body and body["stock_width_mm"] is not None else None
                sh = float(body["stock_height_mm"]) if "stock_height_mm" in body and body["stock_height_mm"] is not None else None
                st = float(body["stock_thickness_mm"]) if "stock_thickness_mm" in body and body["stock_thickness_mm"] is not None else None
                anchor = body.get("anchor", "center")
                res = self.session().resize_canvas(
                    canvas_width_mm=cw,
                    canvas_height_mm=ch,
                    stock_width_mm=sw,
                    stock_height_mm=sh,
                    stock_thickness_mm=st,
                    anchor=anchor,
                )
                self._send_json(res)
                return

            if path == "/project/import_preview":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path'."}, status=400)
                    return
                res = self.session().preview_svg_import(f_path)
                self._send_json(res)
                return

            if path == "/project/save":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path'."}, status=400)
                    return
                res = self.session().save_project(f_path)
                self._send_json(res)
                return

            if path == "/project/open":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path'."}, status=400)
                    return
                res = self.session().load_project(f_path)
                self._send_json({"success": True, "state": res})
                return

            if path == "/layers/update":
                lid = body.get("layer_id")
                if not lid:
                    self._send_json({"error": "Missing 'layer_id'."}, status=400)
                    return
                res = self.session().update_layer(
                    lid,
                    visible=body.get("visible"),
                    locked=body.get("locked"),
                    export_enabled=body.get("export_enabled"),
                    operation_role=body.get("operation_role"),
                    name=body.get("name"),
                )
                self._send_json(res)
                return

            if path == "/layers/assign":
                target_lid = body.get("target_layer_id")
                if not target_lid:
                    self._send_json({"error": "Missing 'target_layer_id'."}, status=400)
                    return
                res = self.session().assign_paths_to_layer(
                    path_ids=body.get("path_ids"),
                    target_layer_id=target_lid,
                    path_index=body.get("path_index"),
                )
                self._send_json(res)
                return

            if path == "/project/import":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path'."}, status=400)
                    return
                mode = body.get("mode", "keep")
                m_mm = float(body.get("margin_mm", 10.0))
                cw_mm = float(body["custom_width_mm"]) if "custom_width_mm" in body and body["custom_width_mm"] else None
                target_ly = body.get("target_layer")
                link_grp = bool(body.get("link_as_group", True))
                rep_flag = bool(body.get("replace_existing", False))
                res = self.session().import_into_project(
                    file_path=f_path,
                    mode=mode,
                    margin_mm=m_mm,
                    custom_width_mm=cw_mm,
                    target_layer=target_ly,
                    link_as_group=link_grp,
                    replace_existing=rep_flag,
                )
                self._send_json(res)
                return

            if path == "/project/align":
                mode = body.get("mode", "center")
                pids = body.get("path_ids")
                m_mm = float(body.get("margin_mm", 10.0))
                res = self.session().align_artwork(mode=mode, path_ids=pids, margin_mm=m_mm)
                self._send_json(res)
                return

            if path == "/project/fit_all":
                m_mm = float(body.get("margin_mm", 10.0))
                lock = bool(body.get("lock_aspect", True))
                res = self.session().fit_all_to_canvas(margin_mm=m_mm, lock_aspect=lock)
                self._send_json(res)
                return

            if path == "/project/fit_selection":
                pids = body.get("path_ids", [])
                m_mm = float(body.get("margin_mm", 10.0))
                lock = bool(body.get("lock_aspect", True))
                res = self.session().fit_selection_to_canvas(path_ids=pids, margin_mm=m_mm, lock_aspect=lock)
                self._send_json(res)
                return

            if path == "/project/transform":
                pids = body.get("path_ids")
                dx = float(body.get("dx_mm", 0.0))
                dy = float(body.get("dy_mm", 0.0))
                sx = float(body.get("scale_x", 1.0))
                sy = float(body.get("scale_y", 1.0))
                spct = float(body["scale_pct"]) if "scale_pct" in body and body["scale_pct"] is not None else None
                rot = float(body.get("rotation_deg", 0.0))
                set_rot = float(body["set_rotation_deg"]) if "set_rotation_deg" in body and body["set_rotation_deg"] is not None else None
                fh = bool(body.get("flip_h", False))
                fv = bool(body.get("flip_v", False))
                piv = body.get("pivot", "center")
                cpiv = body.get("custom_pivot_mm")
                tw = float(body["target_w_mm"]) if "target_w_mm" in body and body["target_w_mm"] is not None else None
                th = float(body["target_h_mm"]) if "target_h_mm" in body and body["target_h_mm"] is not None else None
                tx = float(body["target_x_mm"]) if "target_x_mm" in body and body["target_x_mm"] is not None else None
                ty = float(body["target_y_mm"]) if "target_y_mm" in body and body["target_y_mm"] is not None else None
                lock = bool(body.get("lock_aspect", True))
                res = self.session().transform_object(
                    path_ids=pids,
                    dx_mm=dx,
                    dy_mm=dy,
                    scale_x=sx,
                    scale_y=sy,
                    scale_pct=spct,
                    rotation_deg=rot,
                    set_rotation_deg=set_rot,
                    flip_h=fh,
                    flip_v=fv,
                    pivot=piv,
                    custom_pivot_mm=cpiv,
                    target_w_mm=tw,
                    target_h_mm=th,
                    target_x_mm=tx,
                    target_y_mm=ty,
                    lock_aspect=lock,
                )
                self._send_json(res)
                return

            if path == "/shape/suggest":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                res = self.session().suggest_shapes(path_id=pid, subpath_index=sp_idx)
                self._send_json(res)
                return

            if path == "/shape/preview":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                stype = body.get("shape_type", "circle")
                params = body.get("parameters") or body.get("params")
                res = dict(self.session().preview_clean_shape(path_id=pid, subpath_index=sp_idx, shape_type=stype, params=params))
                res.pop("candidate_subpath", None)
                self._send_json(res)
                return

            if path == "/shape/apply":
                pid = body.get("path_id")
                sp_idx = int(body.get("subpath_index", 0))
                stype = body.get("shape_type", "circle")
                params = body.get("parameters") or body.get("params")
                force = bool(body.get("force", False))
                max_tol = float(body.get("max_deviation_tolerance_mm", 0.2))
                res = self.session().apply_clean_shape(
                    path_id=pid,
                    subpath_index=sp_idx,
                    shape_type=stype,
                    params=params,
                    force=force,
                    max_deviation_tolerance_mm=max_tol,
                )
                if isinstance(res, dict) and "preview" in res and isinstance(res["preview"], dict):
                    res["preview"].pop("candidate_subpath", None)
                self._send_json(res)
                return

            if path == "/import":
                f_path = body.get("file_path")
                if not f_path:
                    self._send_json({"error": "Missing 'file_path' in request body."}, status=400)
                    return
                w_mm = body.get("physical_width_mm")
                res = self.session().import_file(f_path, physical_width_mm=float(w_mm) if w_mm else None)
                self._send_json({"success": True, "document": res})
                return

            if path == "/artwork/size":
                w_mm = body.get("width_mm")
                h_mm = body.get("height_mm")
                lock = bool(body.get("lock_aspect", True))
                apply_flag = bool(body.get("apply", True))
                res = self.session().set_artwork_dimensions(
                    target_width_mm=float(w_mm) if w_mm else None,
                    target_height_mm=float(h_mm) if h_mm else None,
                    lock_aspect=lock,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/artwork/fit_550_900":
                m_mm = float(body.get("margin_mm", 5.0))
                apply_flag = bool(body.get("apply", True))
                res = self.session().fit_artwork_inside_envelope(
                    max_width_mm=550.0,
                    max_height_mm=900.0,
                    margin_mm=m_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/cleanup/select":
                pt = body.get("point_px", [0, 0])
                res = self.session().select_contour((float(pt[0]), float(pt[1])))
                self._send_json(res)
                return

            if path == "/cleanup/select_id":
                pid = body.get("path_id", 0)
                sp_idx = int(body.get("subpath_index", 0))
                res = self.session().select_contour_by_id(pid, sp_idx)
                self._send_json(res)
                return

            if path == "/cross/size_choice":
                ch = str(body.get("choice", "A"))
                res = self.session().apply_cross_size_choice(ch)
                self._send_json(res)
                return

            if path == "/contour/simplify_bezier":
                pid = str(body.get("path_id", "0"))
                sp_idx = int(body.get("subpath_index", 0))
                tol_mm = float(body.get("tolerance_mm", 0.15))
                apply_flag = bool(body.get("apply", True))
                res = self.session().simplify_bezier_subpath(
                    path_id=pid,
                    subpath_index=sp_idx,
                    tolerance_mm=tol_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/cleanup/action":
                p_idx = int(body.get("path_index", 0))
                sp_idx = int(body.get("subpath_index", 0))
                action = body.get("action", "simplify")
                tol_mm = float(body.get("tolerance_mm", 0.5))
                apply_flag = bool(body.get("apply", False))
                res = self.session().cleanup_contour(
                    path_index=p_idx,
                    subpath_index=sp_idx,
                    action=action,
                    tolerance_mm=tol_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/inspection/cutter_clearance":
                d_mm = float(body.get("cutter_diameter_mm", 3.175))
                res = self.session().check_cutter_clearance(cutter_diameter_mm=d_mm)
                self._send_json(res)
                return

            if path == "/inspection/cutters_audit":
                res = self.session().inspect_cutters()
                self._send_json(res)
                return

            if path == "/inspection/wood_bridges":
                min_b = float(body.get("min_acceptable_bridge_mm", 3.0))
                res = self.session().measure_wood_bridges(min_acceptable_bridge_mm=min_b)
                self._send_json(res)
                return

            if path == "/crown/workflow":
                master = body.get("master_crown", "top")
                apply_flag = bool(body.get("apply", False))
                res = self.session().matching_crown_workflow(master_crown=master, apply=apply_flag)
                self._send_json(res)
                return

            if path == "/regularize":
                action = body.get("action", "regularize_shapes")
                region = body.get("region_px")
                factor = float(body.get("factor", 2.0))
                reg_tuple = tuple(region) if isinstance(region, list) and len(region) == 4 else None
                res = self.session().regularize(action=action, region_px=reg_tuple, factor=factor)
                self._send_json({"success": True, "result": res})
                return

            if path == "/checkpoint":
                label = body.get("label", "")
                chk_id = self.session().create_checkpoint(label=label)
                self._send_json({"success": True, "checkpoint_id": chk_id})
                return

            if path == "/undo":
                ok = self.session().undo()
                self._send_json({"success": ok, "state": self.session().get_state(include_cnc_report=False)})
                return

            if path == "/redo":
                ok = self.session().redo()
                self._send_json({"success": ok, "state": self.session().get_state(include_cnc_report=False)})
                return

            if path == "/export":
                fmt = body.get("format", "svg")
                filename = body.get("filename")
                if not filename:
                    self._send_json({"error": "Missing 'filename' parameter."}, status=400)
                    return
                layer_ids = body.get("layer_ids")
                curve_tol = float(body.get("curve_tolerance_mm", 0.05))
                out_path = self.session().export(
                    format_type=fmt,
                    filename=filename,
                    layer_ids=layer_ids,
                    curve_tolerance_mm=curve_tol,
                )
                if not out_path.exists() or out_path.stat().st_size == 0:
                    self._send_json({"error": f"Export failed to write nonempty output for '{filename}'."}, status=500)
                    return
                dl_rel = str(out_path.relative_to(self.session().workspace_dir))
                self._send_json({
                    "success": True,
                    "exported_path": str(out_path),
                    "download_rel": dl_rel,
                    "filename": out_path.name,
                    "file_size_bytes": out_path.stat().st_size,
                    "format": fmt,
                })
                return

            if path == "/handoff/engineering":
                fname = body.get("filename", "Reinforced_Cross_Engineering_Handoff.zip")
                res = self.session().create_engineering_handoff_zip(zip_filename=fname)
                self._send_json(res)
                return

            if path == "/handoff/operator":
                op_id = body.get("operator_id", "OP_LEAD_01")
                mac_id = body.get("machine_id", "shop_router_01")
                stock_th = float(body.get("stock_thickness_mm", 19.0))
                res = self.session().create_operator_handoff_package(
                    operator_id=op_id,
                    machine_id=mac_id,
                    stock_thickness_mm=stock_th,
                )
                self._send_json(res)
                return

            if path == "/cross/size_choice":
                choice = body.get("choice", "A")
                res = self.session().apply_cross_size_choice(choice=choice)
                self._send_json(res)
                return

            if path == "/contour/simplify_bezier":
                p_id = str(body.get("path_id", body.get("path_index", 0)))
                sp_idx = int(body.get("subpath_index", 0))
                tol_mm = float(body.get("tolerance_mm", 0.05))
                apply_flag = bool(body.get("apply", False))
                res = self.session().simplify_bezier_subpath(
                    path_id=p_id,
                    subpath_index=sp_idx,
                    tolerance_mm=tol_mm,
                    apply=apply_flag,
                )
                self._send_json(res)
                return

            if path == "/inspection/cutters_audit":
                res = self.session().inspect_cutters()
                self._send_json(res)
                return

            if path == "/cam/settings":
                res = self.session().update_cam_settings(body)
                self._send_json({"success": True, "cam_settings": res})
                return

            if path == "/cam/release_state":
                new_st = str(body.get("release_state", "draft"))
                res = self.session().update_release_state(new_st)
                self._send_json(res)
                return

            if path == "/cam/generate":
                stock_th = float(body.get("stock_thickness_mm", 24.0))
                cam_settings = body.get("cam_settings")
                job = self.session().generate_cam_job(
                    stock_thickness_mm=stock_th,
                    cam_settings=cam_settings,
                )
                self._send_json({"success": True, "cam_job": job})
                return

            if path == "/cam/simulate":
                margin = float(body.get("clamp_margin_mm", 25.0))
                res = self.session().simulate_cam_job(clamp_margin_mm=margin)
                self._send_json(res)
                return

            if path == "/cam/postprocess":
                dialect = body.get("dialect", "grbl")
                op_idx = body.get("operation_index")
                op_idx_int = int(op_idx) if op_idx is not None else None
                res = self.session().postprocess_cam_job(dialect_id=dialect, single_op_idx=op_idx_int)
                self._send_json(res)
                return

            if path == "/cam/export_operator_usb":
                dialect = body.get("dialect", "mach3")
                op_id = body.get("operator_id", "OP_LEAD_01")
                mac_id = body.get("machine_id", "shop_router_01")
                stock_th = float(body.get("stock_thickness_mm", 24.0))
                assigned_ops = body.get("assigned_operation_ids")
                inc_vecs = bool(body.get("include_stage_vectors", False))
                res = self.session().export_operator_usb_package(
                    dialect_id=dialect,
                    operator_id=op_id,
                    machine_id=mac_id,
                    stock_thickness_mm=stock_th,
                    assigned_operation_ids=assigned_ops,
                    include_stage_vectors=inc_vecs,
                )
                try:
                    zp = Path(res["zip_path"])
                    res["download_rel"] = str(zp.relative_to(self.session().workspace_dir))
                except Exception:
                    pass
                self._send_json(res)
                return

            if path == "/cam/export_owner_package":
                dialect = body.get("dialect", "mach3")
                res = self.session().export_owner_package(dialect_id=dialect)
                try:
                    zp = Path(res["zip_path"])
                    res["download_rel"] = str(zp.relative_to(self.session().workspace_dir))
                except Exception:
                    pass
                self._send_json(res)
                return

            if path == "/project/load_r01_working_copy":
                src_p = body.get("source_path")
                res = self.session().load_r01_master_working_copy(source_path=src_p)
                self._send_json(res)
                return

            if path == "/relief/scale_apply":
                mode = str(body.get("mode", "preserve_proportions_height_900"))
                cw = float(body["custom_w_mm"]) if body.get("custom_w_mm") else None
                ch = float(body["custom_h_mm"]) if body.get("custom_h_mm") else None
                sw = float(body["stock_w_mm"]) if body.get("stock_w_mm") else None
                sh = float(body["stock_h_mm"]) if body.get("stock_h_mm") else None
                res = self.session().apply_part_scale_choice(
                    mode=mode,
                    custom_w_mm=cw,
                    custom_h_mm=ch,
                    stock_w_mm=sw,
                    stock_h_mm=sh,
                )
                self._send_json(res)
                return

            if path == "/relief/settings":
                res = self.session().update_relief_settings(body)
                self._send_json(res)
                return

            if path == "/relief/component/upsert":
                res = self.session().upsert_relief_component(body)
                self._send_json(res)
                return

            if path == "/relief/contour_action":
                role_val = str(body.get("role") or body.get("action") or body.get("action_mode") or "raise")
                res = self.session().assign_contour_relief_action(
                    path_id=body.get("path_id"),
                    subpath_index=int(body.get("subpath_index", 0)),
                    role=role_val,
                    face=str(body.get("face", "front")),
                    profile_kind=str(body.get("profile_kind", "dome")),
                    relief_height_mm=float(body.get("relief_height_mm", 2.0)),
                    base_elevation_mm=float(body.get("base_elevation_mm", 0.0)),
                    stroke_width_mm=float(body.get("stroke_width_mm", 2.0)),
                    bevel_angle_deg=float(body.get("bevel_angle_deg", 45.0)),
                    shaft_height_ratio=float(body.get("shaft_height_ratio", 0.68)),
                    ridge_height_mm=float(body.get("ridge_height_mm", 0.90)),
                    smooth_mm=float(body.get("smooth_mm", 0.18)),
                    combine_mode=str(body.get("combine_mode", "merge_high")),
                    component_id=body.get("component_id"),
                    name=str(body.get("name", "")),
                    section_after=bool(body.get("section_after", True)),
                )
                self._send_json(res)
                return

            if path == "/relief/heightmap/upsert":
                data_b64 = body.get("data_b64") or body.get("file_base64")
                res = self.session().upsert_heightmap_relief_component(
                    file_path=body.get("file_path") or body.get("asset_path"),
                    filename=body.get("filename"),
                    data_b64=data_b64,
                    component_id=body.get("component_id"),
                    name=str(body.get("name", "")),
                    face=str(body.get("face", "front")),
                    role=str(body.get("role", "raise")),
                    relief_height_mm=float(body.get("relief_height_mm", 2.0)),
                    base_elevation_mm=float(body.get("base_elevation_mm", 0.0)),
                    zero_level=float(body.get("zero_level", 0.0)),
                    invert=bool(body.get("invert", False)),
                    smooth_mm=float(body.get("smooth_mm", 0.20)),
                    center_x_mm=float(body["center_x_mm"]) if body.get("center_x_mm") is not None else None,
                    center_y_mm=float(body["center_y_mm"]) if body.get("center_y_mm") is not None else None,
                    width_mm=float(body["width_mm"]) if body.get("width_mm") is not None else None,
                    height_mm=float(body["height_mm"]) if body.get("height_mm") is not None else None,
                    lock_aspect=bool(body.get("lock_aspect", True)),
                    fit_to_selected_contour=bool(body.get("fit_to_selected_contour", False)),
                    clip_to_selected_contour=bool(body.get("clip_to_selected_contour", False)),
                    combine_mode=str(body.get("combine_mode", "add")),
                )
                self._send_json(res)
                return

            if path == "/relief/create_from_image":
                crop_px = body.get("crop_box_px")
                if crop_px and isinstance(crop_px, (list, tuple)) and len(crop_px) == 4:
                    crop_px = tuple(int(v) for v in crop_px)
                else:
                    crop_px = None

                crop_mm = body.get("crop_box_mm")
                if crop_mm and isinstance(crop_mm, (list, tuple)) and len(crop_mm) == 4:
                    crop_mm = tuple(float(v) for v in crop_mm)
                else:
                    crop_mm = None

                restore_region_box = body.get("restore_region_box_mm")
                if restore_region_box and isinstance(restore_region_box, (list, tuple)) and len(restore_region_box) == 4:
                    restore_region_box = tuple(float(v) for v in restore_region_box)
                else:
                    restore_region_box = None

                res = self.session().create_3d_relief_from_image(
                    image_path=body.get("image_path"),
                    crop_box_px=crop_px,
                    crop_box_mm=crop_mm,
                    face=str(body.get("face", "front")),
                    role=str(body.get("role", "raise")),
                    relief_height_mm=float(body.get("relief_height_mm", 2.5)),
                    name=str(body.get("name", "Sculpted Image Relief")),
                    center_x_mm=float(body["center_x_mm"]) if body.get("center_x_mm") is not None else None,
                    center_y_mm=float(body["center_y_mm"]) if body.get("center_y_mm") is not None else None,
                    width_mm=float(body["width_mm"]) if body.get("width_mm") is not None else None,
                    height_mm=float(body["height_mm"]) if body.get("height_mm") is not None else None,
                    restore_solid_wood=bool(body.get("restore_solid_wood", True)),
                    restore_region_box_mm=restore_region_box,
                )
                self._send_json(res)
                return

            if path == "/relief/component/delete":
                cid = str(body.get("component_id", ""))
                res = self.session().delete_relief_component(cid)
                self._send_json(res)
                return

            if path == "/relief/section":
                x0 = float(body["x0_mm"]) if body.get("x0_mm") is not None else None
                y0 = float(body["y0_mm"]) if body.get("y0_mm") is not None else None
                x1 = float(body["x1_mm"]) if body.get("x1_mm") is not None else None
                y1 = float(body["y1_mm"]) if body.get("y1_mm") is not None else None
                res = self.session().sample_relief_cross_section(x0_mm=x0, y0_mm=y0, x1_mm=x1, y1_mm=y1)
                self._send_json(res)
                return

            if path == "/relief/section_contour":
                pid = str(body.get("path_id", ""))
                sidx = int(body.get("subpath_index", 0))
                ax = str(body.get("axis", "horizontal"))
                res = self.session().section_across_contour(path_id=pid, subpath_index=sidx, axis=ax)
                self._send_json(res)
                return

            if path == "/relief/openings/toggle":
                opening_id = str(body.get("opening_id", ""))
                target_status = body.get("target_status")
                res = self.session().toggle_detected_opening(opening_id, target_status)
                self._send_json(res)
                return

            if path == "/relief/openings/bulk_set":
                assignments = body.get("assignments", [])
                res = self.session().bulk_set_openings(assignments)
                self._send_json(res)
                return

            if path == "/relief/pick_region":
                x_mm = float(body.get("x_mm", 0.0))
                y_mm = float(body.get("y_mm", 0.0))
                face = str(body.get("face", "front"))
                tol = float(body.get("tolerance_lab", 24.0))
                res = self.session().pick_photo_or_relief_region(x_mm, y_mm, face=face, tolerance_lab=tol)
                self._send_json(res)
                return

            if path == "/relief/local_edit":
                sel = body.get("selection") or {}
                action = str(body.get("action", "keep_solid_and_raise"))
                amount_mm = float(body.get("amount_mm", 1.0))
                smooth_mm = float(body.get("smooth_mm", 0.6))
                face = str(body.get("face", "front"))
                res = self.session().apply_relief_local_edit(
                    sel,
                    action=action,
                    amount_mm=amount_mm,
                    smooth_mm=smooth_mm,
                    face=face,
                )
                chk = self.session().inspect_selection_backing_and_rise(sel, face=face)
                res["backing_check"] = chk
                res["relief_state"] = self.session().get_relief_state()
                self._send_json(res)
                return

            if path == "/relief/inspect_selection":
                sel = body.get("selection") or {}
                face = str(body.get("face", "front"))
                chk = self.session().inspect_selection_backing_and_rise(sel, face=face)
                self._send_json({"success": True, "backing_check": chk})
                return

            if path == "/relief/repair_openings":
                prev_only = bool(body.get("preview_only", False))
                res = self.session().repair_openings_from_source_photo(preview_only=prev_only)
                self._send_json(res)
                return

            if path == "/artwork/check":
                self._send_json(self.session().check_artwork())
                return
            if path == "/artwork/repair":
                self._send_json(self.session().repair_artwork(path_id=body.get("path_id")))
                return
            if path == "/artwork/centerlines":
                self._send_json(self.session().extract_centerlines())
                return
            if path == "/artwork/set_role":
                self._send_json(self.session().set_region_role(float(body.get("x_mm", 0.0)), float(body.get("y_mm", 0.0)), str(body.get("role", "surface_relief"))))
                return
            if path == "/relief/depth_controls":
                self._send_json(self.session().set_depth_controls(
                    face=str(body.get("face", "front")),
                    overall_form=body.get("overall_form"),
                    fine_detail=body.get("fine_detail"),
                    midtone_gamma=body.get("midtone_gamma"),
                    smooth_strength=body.get("smooth_strength"),
                    base_level_mm=body.get("base_level_mm"),
                    reset=bool(body.get("reset", False)),
                ))
                return
            if path == "/relief/protect":
                self._send_json(self.session().toggle_protect_region(
                    cx_mm=body.get("cx_mm"),
                    cy_mm=body.get("cy_mm"),
                    radius_mm=float(body.get("radius_mm", 24.0)),
                    face=str(body.get("face", "front")),
                    clear_all=bool(body.get("clear_all", False)),
                    label=str(body.get("label", "Protected Area")),
                ))
                return
            if path == "/relief/shape_region":
                self._send_json(self.session().apply_click_to_shape(
                    cx_mm=float(body.get("cx_mm", 275.0)),
                    cy_mm=float(body.get("cy_mm", 500.0)),
                    width_mm=float(body.get("width_mm", 48.0)),
                    height_mm=float(body.get("height_mm", 48.0)),
                    profile=str(body.get("profile", "rounded")),
                    rise_mm=float(body.get("rise_mm", 2.0)),
                    taper_ends=bool(body.get("taper_ends", False)),
                    face=str(body.get("face", "front")),
                    name=str(body.get("name", "Shaped Ornament")),
                ))
                return
            if path == "/relief/measure":
                self._send_json(self.session().measure_relief(
                    float(body.get("x0_mm", 275.0)),
                    float(body.get("y0_mm", 500.0)),
                    body.get("x1_mm"),
                    body.get("y1_mm"),
                ))
                return
            if path == "/relief/export_heightmap16":
                self._send_json(self.session().export_16bit_heightmap_file(face=str(body.get("face", "front"))))
                return
            if path == "/relief/check_flip":
                self._send_json(self.session().check_flip_alignment(flip_axis=str(body.get("flip_axis", "x")), back_image_path=body.get("back_image_path")))
                return
            if path == "/relief/size_lock":
                self._send_json(self.session().set_approved_finished_size(
                    target_height_mm=body.get("target_height_mm"),
                    lock=bool(body.get("lock", True)),
                    apply_scale=bool(body.get("apply_scale", False)),
                ))
                return
            if path == "/relief/import_to_face":
                self._send_json(self.session().import_relief_to_face(
                    file_path=str(body.get("file_path", "")),
                    face=str(body.get("face", "front")),
                    scope=str(body.get("scope", "whole")),
                    units=str(body.get("units", "mm")),
                    outward_axis=str(body.get("outward_axis", "+z")),
                    base_clip_pct=float(body.get("base_clip_pct", 0.0)),
                    relief_height_mm=body.get("relief_height_mm"),
                    invert=bool(body.get("invert", False)),
                ))
                return
            if path == "/relief/compare_import":
                self._send_json(self.session().toggle_import_relief_compare(mode=str(body.get("mode", "imported"))))
                return
            if path == "/cam/export_mach_gcode":
                self._send_json(self.session().export_mach_gcode_package(
                    post_dialect=str(body.get("post_dialect", "mach3")),
                    designation=str(body.get("designation", "TEST")),
                    z_zero=str(body.get("z_zero", "stock_top")),
                ))
                return
            if path == "/relief/export_operator_handoff":
                tol_raw = body.get("tolerance_mm")
                tol_v = float(tol_raw) if (tol_raw is not None and str(tol_raw).strip() != "") else None
                self._send_json(self.session().export_operator_handoff_package(
                    designation=str(body.get("designation", "TEST")),
                    resolution_mm=float(body.get("resolution_mm", 0.35)),
                    tolerance_mm=tol_v,
                ))
                return
            if path == "/relief/audit_stl":
                self._send_json(self.session().audit_last_exported_stl(stl_path=body.get("stl_path")))
                return
            if path == "/cleanup/review":
                try:
                    mode = str(body.get("mode", "after"))
                    pid = body.get("path_id")
                    res = self.session().set_cleanup_review_mode(mode=mode, path_id=pid)
                    self._send_json(res)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=400)
                return
            if path == "/relief/tighten_shadow_outline":
                try:
                    act = str(body.get("action", "preview"))
                    res = self.session().tighten_shadow_outline(action=act)
                    self._send_json(res)
                except Exception as exc:
                    self._send_json({"error": str(exc)}, status=400)
                return
            if path == "/relief/overall_height":
                h_val = float(body.get("relief_height_mm", 2.5))
                res = self.session().set_overall_relief_height(h_val)
                self._send_json(res)
                return

            if path == "/relief/load_r01_m2_ornaments":
                f_rec = float(body.get("front_recess_mm", 2.00))
                save_arc = bool(body.get("save_archive", True))
                res = self.session().configure_r01_milestone2_feature_reliefs(
                    front_recess_mm=f_rec,
                    save_archive=save_arc,
                )
                self._send_json(res)
                return

            if path == "/relief/portrait_slot":
                face = str(body.get("face", "front"))
                patch = body.get("patch") if isinstance(body.get("patch"), dict) else body
                res = self.session().update_portrait_slot(face=face, patch=patch)
                self._send_json(res)
                return

            if path == "/relief/export_stl":
                fname = body.get("filename")
                emode = str(body.get("export_mode", "two_sided_solid"))
                qmode = body.get("mesh_quality_mode")
                res_mm = float(body["resolution_mm"]) if body.get("resolution_mm") else None
                audit_flag = bool(body.get("run_audit", True))
                res = self.session().export_cnc_relief_stl(
                    filename=fname,
                    export_mode=emode,
                    resolution_mm=res_mm,
                    mesh_quality_mode=qmode,
                    run_audit=audit_flag,
                )
                self._send_json(res)
                return

            self._send_json({"error": f"Unknown action endpoint: '{path}'"}, status=404)

        except PermissionError as exc:
            self._send_json({"error": str(exc)}, status=403)
        except Exception as exc:
            self._send_json({"error": str(exc)}, status=500)


class LocalAutomationServer(HTTPServer):
    """Specialized HTTPServer maintaining a ProjectSession instance."""
    allow_reuse_address = True

    def __init__(
        self,
        *args: Any,
        **kwargs: Any,
    ) -> None:
        if args and isinstance(args[0], ProjectSession):
            session = args[0]
            host = kwargs.get("host", "127.0.0.1")
            port = kwargs.get("port", 8765)
            server_address = (host, port)
        elif len(args) >= 2 and isinstance(args[1], ProjectSession):
            server_address = args[0]
            session = args[1]
        elif "session" in kwargs:
            session = kwargs["session"]
            host = kwargs.get("host", "127.0.0.1")
            port = kwargs.get("port", 8765)
            server_address = kwargs.get("server_address", (host, port))
        else:
            server_address = args[0] if args else ("127.0.0.1", 8765)
            session = args[1] if len(args) > 1 else None

        super().__init__(server_address, LocalhostAutomationHandler)
        self.session = session


if __name__ == "__main__":
    import sys
    from cnc_vector_studio.automation.cli import main
    sys.exit(main())
