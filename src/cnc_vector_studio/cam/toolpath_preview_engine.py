"""Aspire-Grade Progressive Two-Sided Toolpath Preview & Material-Removal Engine.

Features:
- Persistent two-sided dexel wood blank (`z_front`, `z_back`) with real Undo stack & Reset.
- Progressive segment-by-segment carving from real Mach3/Mach4 G-code for smooth animated playback + live moving cutter.
- Realistic procedural wood grain (`Light Birch`, `Warm Maple`, `Dark Walnut`, `Mahogany`, `Matte Clay`) + 3D shaded walls.
- Machined Area Color modes: `Material Color`, `Global Fill Color`, and per-operation `Toolpath Color`.
- Connected-component waste-material removal (double-click any scrap region or click Hide Waste).
"""
from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import cv2
import numpy as np

from cnc_vector_studio.cam.production_cam import _generate_op_gcode_lines
from cnc_vector_studio.cam.two_sided_setup import CAMOperationSpec, ToolEntry, TwoSidedSetupSpec
from cnc_vector_studio.cam.volumetric_sim import _build_cutter_kernel_mm
from cnc_vector_studio.domain.models import VectorDocument
from cnc_vector_studio.relief.engine import ReliefEvaluationResult, evaluate_relief_model

_WORD_RE = re.compile(r"([A-Za-z])\s*([-+]?\d*\.?\d+)")

WOOD_STYLES: dict[str, tuple[str, tuple[int, int, int], tuple[int, int, int]]] = {
    # key -> (display label, base RGB, grain stripe RGB)
    "light_birch": ("Light Birch", (228, 200, 166), (206, 174, 136)),
    "warm_maple": ("Warm Maple", (218, 178, 128), (192, 148, 96)),
    "mahogany": ("Warm Mahogany", (158, 92, 58), (124, 66, 38)),
    "dark_walnut": ("Dark Walnut", (112, 80, 56), (82, 56, 38)),
    "matte_clay": ("Matte Clay", (188, 184, 176), (174, 170, 162)),
}


@dataclass
class GCodeSegment:
    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float
    is_rapid: bool


def parse_gcode_segments(
    lines: list[str],
    *,
    face: str,
    z_zero_ref: str,
    stock_w_mm: float,
    stock_h_mm: float,
    stock_th_mm: float,
    flip_axis: str,
) -> list[GCodeSegment]:
    """Parse Mach3/Mach4 G-code lines into stock-coordinate 3D segments (mm)."""
    segs: list[GCodeSegment] = []
    cur_x, cur_y, cur_z = 0.0, 0.0, stock_th_mm + 15.0
    motion_mode = 0

    def _to_stock(gx: float, gy: float, gz: float) -> tuple[float, float, float]:
        sx = gx
        sy = gy
        if face == "back":
            if flip_axis == "x_center":
                sx = stock_w_mm - gx
            else:
                sy = stock_h_mm - gy
            # Store the cut surface as depth measured upward from the original
            # back face.  Posted back-side G-code is expressed in the flipped
            # setup: with spoilboard zero, stock_th - G-code Z is the cut
            # depth; with stock-top zero, -G-code Z is the cut depth.
            if z_zero_ref == "spoilboard":
                sz = stock_th_mm - gz
            else:
                sz = -gz
        else:
            if z_zero_ref == "stock_top":
                sz = stock_th_mm + gz
            else:
                sz = gz
        return sx, sy, sz

    for raw in lines:
        code = raw.split("(", 1)[0].split(";", 1)[0].strip()
        if not code:
            continue
        words = {k.upper(): float(v) for k, v in _WORD_RE.findall(code)}
        if "G" in words:
            gv = int(round(words["G"]))
            if gv in (0, 1):
                motion_mode = gv
        if not any(k in words for k in ("X", "Y", "Z")):
            continue
        nx = words.get("X", cur_x)
        ny = words.get("Y", cur_y)
        nz = words.get("Z", cur_z)
        x0, y0, z0 = _to_stock(cur_x, cur_y, cur_z)
        x1, y1, z1 = _to_stock(nx, ny, nz)
        if abs(x1 - x0) + abs(y1 - y0) + abs(z1 - z0) > 1e-4:
            segs.append(GCodeSegment(x0, y0, z0, x1, y1, z1, is_rapid=(motion_mode == 0)))
        cur_x, cur_y, cur_z = nx, ny, nz
    return segs


class ToolpathPreviewSession:
    """Interactive persistent two-sided wood blank simulator with animation, colors, undo & waste removal."""

    def __init__(self) -> None:
        self.stock_w_mm: float = 610.6
        self.stock_h_mm: float = 970.0
        self.stock_th_mm: float = 25.0
        self.quality_scale: float = 1.0
        self.step_mm: float = 1.5
        self.nx: int = 1
        self.ny: int = 1
        self.z_front: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.z_back: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        # 0 = unmachined wood; >0 = 1-based index into self.op_color_palette
        self.color_front: np.ndarray = np.zeros((2, 2), dtype=np.int16)
        self.color_back: np.ndarray = np.zeros((2, 2), dtype=np.int16)
        self.gouge_map: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.target_cut_front: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.target_cut_back: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.target_gouge_limit_front: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.target_gouge_limit_back: np.ndarray = np.zeros((2, 2), dtype=np.float32)
        self.wood_mask_stock: np.ndarray = np.ones((2, 2), dtype=bool)
        self.hidden_waste_mask: np.ndarray = np.zeros((2, 2), dtype=bool)
        self.wood_tex_rgb: np.ndarray = np.zeros((2, 2, 3), dtype=np.uint8)

        self.wood_style: str = "light_birch"
        self.color_mode: str = "material"  # "material" | "global_fill" | "toolpath_color" | "comparison"
        self.global_fill_rgb: tuple[int, int, int] = (24, 24, 28)  # Deep matte black like Aspire sign
        self.per_op_colors: dict[str, tuple[int, int, int]] = {}
        self.op_color_palette: list[tuple[int, int, int]] = [(24, 24, 28)]
        self._op_id_to_cidx: dict[str, int] = {}

        self._undo_stack: list[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[dict[str, Any]]]] = []
        self._eval_res: ReliefEvaluationResult | None = None
        self._doc_key: str = ""
        self._source_rev_tag: str = ""
        self._last_op_times_min: dict[str, float] = {}

        # Active progressive animation queue (list of pending operations to carve)
        self._queue: list[dict[str, Any]] = []
        self._active_task: dict[str, Any] | None = None
        self._drawn_paths: list[dict[str, Any]] = []  # [{"face": str, "segs": list[GCodeSegment], "upto": int}]
        self.current_tool_state: dict[str, Any] | None = None  # live tool tip for Draw Tool

    def ensure_initialized(self, doc: VectorDocument, setup: TwoSidedSetupSpec, force_reset: bool = False) -> None:
        from cnc_vector_studio.cam.pipeline_state import composite_revision_tag, preview_cache_key

        sw = float(doc.stock_width_mm or doc.physical_width_mm or 400.0)
        sh = float(doc.stock_height_mm or doc.physical_height_mm or 400.0)
        sth = float(getattr(doc, "stock_thickness_mm", 25.0) or 25.0)
        q_scale = float(getattr(self, "quality_scale", 1.0) or 1.0)
        key = f"{preview_cache_key(doc, setup)}|q={q_scale:.2f}"
        self._source_rev_tag = composite_revision_tag(doc)
        if not force_reset and key == self._doc_key and self.z_front.shape[0] > 4:
            return
        self._doc_key = key
        self.stock_w_mm = sw
        self.stock_h_mm = sh
        self.stock_th_mm = sth
        # Choose crisp resolution (~420–560 px on long edge) so carving & animation stay silky fast (<40ms/frame!)
        max_dim = max(sw, sh)
        target_px = max(240.0, 460.0 * q_scale)
        self.step_mm = max(0.35, round(max_dim / target_px, 2))
        self.nx = max(24, int(round(sw / self.step_mm)))
        self.ny = max(24, int(round(sh / self.step_mm)))
        self.reset_blank()
        self._eval_res = None

    def reset_blank(self) -> None:
        self.z_front = np.full((self.ny, self.nx), float(self.stock_th_mm), dtype=np.float32)
        self.z_back = np.zeros((self.ny, self.nx), dtype=np.float32)
        self.color_front = np.zeros((self.ny, self.nx), dtype=np.int16)
        self.color_back = np.zeros((self.ny, self.nx), dtype=np.int16)
        self.gouge_map = np.zeros((self.ny, self.nx), dtype=np.float32)
        if self.target_cut_front.shape != (self.ny, self.nx):
            self.target_cut_front = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_cut_back = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_gouge_limit_front = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_gouge_limit_back = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.wood_mask_stock = np.ones((self.ny, self.nx), dtype=bool)
        self.hidden_waste_mask = np.zeros((self.ny, self.nx), dtype=bool)
        self._undo_stack.clear()
        self._queue.clear()
        self._active_task = None
        self._drawn_paths.clear()
        self.current_tool_state = None
        self._build_wood_texture()

    def _build_wood_texture(self) -> None:
        _, base_rgb, grain_rgb = WOOD_STYLES.get(self.wood_style, WOOD_STYLES["light_birch"])
        y = np.linspace(0.0, 1.0, self.ny, dtype=np.float32)[:, None]
        x = np.linspace(0.0, 1.0, self.nx, dtype=np.float32)[None, :]
        # Smooth organic wood grain running along the long axis
        if self.ny >= self.nx:
            wave = np.sin(x * 38.0 + 1.8 * np.sin(y * 7.0) + 0.6 * np.sin(x * 11.0 + y * 15.0))
            fine = np.sin(x * 130.0 + 0.7 * np.sin(y * 23.0))
        else:
            wave = np.sin(y * 38.0 + 1.8 * np.sin(x * 7.0) + 0.6 * np.sin(y * 11.0 + x * 15.0))
            fine = np.sin(y * 130.0 + 0.7 * np.sin(x * 23.0))
        t = np.clip(0.5 + 0.34 * wave + 0.14 * fine, 0.0, 1.0)[..., None]
        b = np.array(base_rgb, dtype=np.float32)[None, None, :]
        g = np.array(grain_rgb, dtype=np.float32)[None, None, :]
        self.wood_tex_rgb = np.clip(b * (1.0 - t) + g * t, 0, 255).astype(np.uint8)

    def set_wood_style(self, style_key: str) -> None:
        if style_key in WOOD_STYLES:
            self.wood_style = style_key
            if self.ny > 4 and self.nx > 4:
                self._build_wood_texture()

    def set_op_color(self, op_id: str, rgb: tuple[int, int, int]) -> None:
        self.per_op_colors[op_id] = rgb
        if op_id in self._op_id_to_cidx:
            cidx = self._op_id_to_cidx[op_id]
            self.op_color_palette[cidx - 1] = rgb

    def _get_or_alloc_color_idx(self, op_id: str) -> int:
        if op_id in self._op_id_to_cidx:
            return self._op_id_to_cidx[op_id]
        rgb = self.per_op_colors.get(op_id, self.global_fill_rgb)
        self.op_color_palette.append(rgb)
        cidx = len(self.op_color_palette)
        self._op_id_to_cidx[op_id] = cidx
        return cidx

    def push_undo_snapshot(self) -> None:
        paths_copy = [{"face": p["face"], "segs": p["segs"], "upto": p["upto"]} for p in self._drawn_paths]
        self._undo_stack.append(
            (
                self.z_front.copy(),
                self.z_back.copy(),
                self.color_front.copy(),
                self.color_back.copy(),
                self.gouge_map.copy(),
                self.hidden_waste_mask.copy(),
                paths_copy,
            )
        )
        if len(self._undo_stack) > 15:
            self._undo_stack.pop(0)

    def can_undo(self) -> bool:
        return len(self._undo_stack) > 0

    def undo_last(self) -> bool:
        if not self._undo_stack:
            return False
        self._queue.clear()
        self._active_task = None
        self.current_tool_state = None
        zf, zb, cf, cb, gm, wm, paths = self._undo_stack.pop()
        self.z_front = zf
        self.z_back = zb
        self.color_front = cf
        self.color_back = cb
        self.gouge_map = gm
        self.hidden_waste_mask = wm
        self._drawn_paths = paths
        return True

    def sync_target_relief(
        self,
        doc: VectorDocument,
        setup: TwoSidedSetupSpec,
        eval_res: ReliefEvaluationResult | None = None,
    ) -> None:
        """Populate `target_cut_front`, `target_cut_back`, and `wood_mask_stock` from `eval_res`."""
        self.ensure_initialized(doc, setup)
        if eval_res is not None:
            self._eval_res = eval_res
        elif self._eval_res is None and getattr(doc, "paths", None):
            self._eval_res = evaluate_relief_model(doc, resolution_override_mm=1.0, respect_level_visibility=False)

        ev = self._eval_res
        if ev is None:
            self.target_cut_front = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_cut_back = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_gouge_limit_front = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.target_gouge_limit_back = np.zeros((self.ny, self.nx), dtype=np.float32)
            self.wood_mask_stock = np.ones((self.ny, self.nx), dtype=bool)
            return

        sth = float(self.stock_th_mm)
        raw_cf = np.where(ev.wood_mask, np.maximum(0.0, sth - ev.z_front_mm), 0.0).astype(np.float32)
        raw_cb = np.where(ev.wood_mask, np.maximum(0.0, ev.z_back_mm), 0.0).astype(np.float32)

        pw = max(1.0, float(ev.part_width_mm))
        ph = max(1.0, float(ev.part_height_mm))
        ox = (self.stock_w_mm - pw) * 0.5
        oy = (self.stock_h_mm - ph) * 0.5

        sx_1d = np.arange(self.nx, dtype=np.float32) * float(self.step_mm)
        sy_1d = np.arange(self.ny, dtype=np.float32) * float(self.step_mm)
        ev_ox, ev_oy = getattr(ev, "origin_offset_xy_mm", (0.0, 0.0))
        cad_x = (sx_1d - ox) + float(ev_ox)
        cad_y = (sy_1d - oy) + float(ev_oy)
        ev_step = max(1e-4, float(ev.step_mm))
        ev_x0 = float(ev.x_cad_1d[0])
        ev_y0 = float(ev.y_cad_1d[0])
        map_x = np.broadcast_to((cad_x - ev_x0) / ev_step, (self.ny, self.nx)).astype(np.float32)
        map_y = np.broadcast_to(((cad_y - ev_y0) / ev_step)[:, None], (self.ny, self.nx)).astype(np.float32)

        self.target_cut_front = cv2.remap(raw_cf, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
        self.target_cut_back = cv2.remap(raw_cb, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
        # The interactive preview grid is intentionally coarser than the CAM
        # evaluation grid.  Compare a carved cell against its 3x3 local target
        # envelope so a steep edge shifted by one preview cell is not reported
        # as a gouge.  Posted G-code verification remains the authoritative
        # full-resolution safety check.
        compare_kernel = np.ones((3, 3), dtype=np.uint8)
        self.target_gouge_limit_front = cv2.dilate(self.target_cut_front, compare_kernel)
        self.target_gouge_limit_back = cv2.dilate(self.target_cut_back, compare_kernel)
        wm_rs = cv2.remap(ev.wood_mask.astype(np.float32), map_x, map_y, cv2.INTER_NEAREST, borderMode=cv2.BORDER_CONSTANT, borderValue=0.0)
        self.wood_mask_stock = wm_rs > 0.5

    def enqueue_operations(
        self,
        doc: VectorDocument,
        setup: TwoSidedSetupSpec,
        ops: list[CAMOperationSpec],
        *,
        eval_res: ReliefEvaluationResult | None = None,
    ) -> dict[str, Any]:
        """Generate G-code for `ops` and queue them for progressive or immediate carving."""
        from cnc_vector_studio.cam.pipeline_state import is_relief_operation

        self.sync_target_relief(doc, setup, eval_res=eval_res)
        self.push_undo_snapshot()
        self._queue.clear()
        self._active_task = None
        total_segs = 0
        self._last_op_times_min = {}
        for op in ops:
            tool = setup.get_tool(op.tool_id)
            lines = _generate_op_gcode_lines(
                op,
                tool,
                setup,
                doc,
                self._eval_res,
                self.stock_w_mm,
                self.stock_h_mm,
                self.stock_th_mm,
                str(getattr(doc, "project_name", "CNC_Project") or "CNC_Project"),
            )
            z_ref = setup.front_z_zero if op.face == "front" else setup.back_z_zero
            segs = parse_gcode_segments(
                lines,
                face=op.face,
                z_zero_ref=z_ref,
                stock_w_mm=self.stock_w_mm,
                stock_h_mm=self.stock_h_mm,
                stock_th_mm=self.stock_th_mm,
                flip_axis=setup.flip_axis,
            )
            k_mask, k_zoff = _build_cutter_kernel_mm(tool, self.step_mm)
            cidx = self._get_or_alloc_color_idx(op.op_id)
            path_rec = {"face": op.face, "segs": segs, "upto": 0}
            self._drawn_paths.append(path_rec)
            cut_dist = sum(
                math.hypot(s.x1 - s.x0, s.y1 - s.y0)
                for s in segs
                if not s.is_rapid
            )
            est_m = round(cut_dist / max(100.0, float(op.feed_rate_mm_min)), 1) if cut_dist > 0.05 else 0.0
            self._last_op_times_min[op.op_id] = est_m
            self._queue.append(
                {
                    "op": op,
                    "tool": tool,
                    "segs": segs,
                    "idx": 0,
                    "k_mask": k_mask,
                    "k_zoff": k_zoff,
                    "cidx": cidx,
                    "path_rec": path_rec,
                    "est_min": est_m,
                    "is_3d_relief": is_relief_operation(op),
                }
            )
            total_segs += len(segs)

        return {"queued_ops": len(self._queue), "total_segments": total_segs}

    def has_pending_work(self) -> bool:
        return self._active_task is not None or len(self._queue) > 0

    def progress_fraction(self) -> float:
        if not self.has_pending_work():
            return 1.0
        cur = self._active_task or (self._queue[0] if self._queue else None)
        if not cur:
            return 1.0
        n = max(1, len(cur["segs"]))
        return min(1.0, float(cur["idx"]) / float(n))

    def active_op_name(self) -> str:
        t = self._active_task or (self._queue[0] if self._queue else None)
        return str(t["op"].name) if t else ""

    def active_op_face(self) -> str:
        t = self._active_task or (self._queue[0] if self._queue else None)
        return str(t["op"].face) if t else "front"

    def step_carve(self, max_segments: int = 24) -> dict[str, Any]:
        """Carve up to `max_segments` G-code moves into the wood blank and update live tool tip."""
        carved = 0
        while carved < max_segments:
            if self._active_task is None:
                if not self._queue:
                    self.current_tool_state = None
                    break
                self._active_task = self._queue.pop(0)

            task = self._active_task
            segs: list[GCodeSegment] = task["segs"]
            idx = int(task["idx"])
            if idx >= len(segs):
                self._active_task = None
                continue

            seg = segs[idx]
            task["idx"] = idx + 1
            task["path_rec"]["upto"] = idx + 1
            carved += 1

            face = str(task["op"].face)
            tool: ToolEntry = task["tool"]
            self.current_tool_state = {
                "face": face,
                "x_mm": seg.x1,
                "y_mm": seg.y1,
                "z_mm": seg.z1,
                "dia_mm": float(tool.diameter_mm),
                "tool_type": str(tool.tool_type),
                "is_rapid": seg.is_rapid,
            }

            if seg.is_rapid:
                continue

            self._carve_segment(
                seg,
                face=face,
                k_mask=task["k_mask"],
                k_zoff=task["k_zoff"],
                cidx=int(task["cidx"]),
                is_3d_relief=bool(task.get("is_3d_relief", False)),
            )

        done = not self.has_pending_work()
        if done:
            self.current_tool_state = None
        return {
            "carved": carved,
            "done": done,
            "progress": self.progress_fraction(),
            "active_op": self.active_op_name(),
            "active_face": self.active_op_face(),
        }

    def finish_all_pending(self) -> None:
        while self.has_pending_work():
            self.step_carve(max_segments=2000)

    def _carve_segment(
        self,
        seg: GCodeSegment,
        *,
        face: str,
        k_mask: np.ndarray,
        k_zoff: np.ndarray,
        cidx: int,
        is_3d_relief: bool = False,
    ) -> None:
        dx = seg.x1 - seg.x0
        dy = seg.y1 - seg.y0
        dist = math.hypot(dx, dy)
        steps = max(1, int(math.ceil(dist / max(0.35, self.step_mm * 0.7))))
        kr = k_mask.shape[0] // 2
        z_arr = self.z_front if face == "front" else self.z_back
        c_arr = self.color_front if face == "front" else self.color_back
        t_arr = self.target_gouge_limit_front if face == "front" else self.target_gouge_limit_back
        has_target = (t_arr.shape == z_arr.shape) and (self.wood_mask_stock.shape == z_arr.shape)
        ny, nx = z_arr.shape

        for s in range(steps + 1):
            t = float(s) / float(steps)
            px = seg.x0 + dx * t
            py = seg.y0 + dy * t
            pz = seg.z0 + (seg.z1 - seg.z0) * t
            ix = int(round(px / self.step_mm))
            iy = int(round(py / self.step_mm))
            x0 = max(0, ix - kr)
            x1 = min(nx, ix + kr + 1)
            y0 = max(0, iy - kr)
            y1 = min(ny, iy + kr + 1)
            if x0 >= x1 or y0 >= y1:
                continue
            kx0 = x0 - (ix - kr)
            kx1 = kx0 + (x1 - x0)
            ky0 = y0 - (iy - kr)
            ky1 = ky0 + (y1 - y0)
            km = k_mask[ky0:ky1, kx0:kx1]
            kz = k_zoff[ky0:ky1, kx0:kx1]

            patch_z = z_arr[y0:y1, x0:x1]
            patch_c = c_arr[y0:y1, x0:x1]
            if face == "front":
                cut_z = np.clip(pz + kz, 0.0, self.stock_th_mm)
                removed = km & (cut_z < patch_z - 0.02)
                if np.any(removed):
                    patch_z[removed] = cut_z[removed]
                    patch_c[removed] = cidx
                    if is_3d_relief and has_target:
                        patch_w = self.wood_mask_stock[y0:y1, x0:x1]
                        patch_t = t_arr[y0:y1, x0:x1]
                        cut_d = self.stock_th_mm - patch_z
                        excess = np.where(removed & patch_w, np.maximum(0.0, cut_d - (patch_t + 0.35)), 0.0)
                        if np.any(excess > 0.0):
                            patch_g = self.gouge_map[y0:y1, x0:x1]
                            patch_g[:] = np.maximum(patch_g, excess)
            else:
                # Back face carves upward from Z=0 towards stock_th
                cut_z = np.clip(pz - kz, 0.0, self.stock_th_mm)
                removed = km & (cut_z > patch_z + 0.02)
                if np.any(removed):
                    patch_z[removed] = cut_z[removed]
                    patch_c[removed] = cidx
                    if is_3d_relief and has_target:
                        patch_w = self.wood_mask_stock[y0:y1, x0:x1]
                        patch_t = t_arr[y0:y1, x0:x1]
                        excess = np.where(removed & patch_w, np.maximum(0.0, patch_z - (patch_t + 0.35)), 0.0)
                        if np.any(excess > 0.0):
                            patch_g = self.gouge_map[y0:y1, x0:x1]
                            patch_g[:] = np.maximum(patch_g, excess)

    # =========================================================================
    # WASTE MATERIAL REMOVAL (Double-Click or Hide Outer Waste)
    # =========================================================================

    def _remaining_wood(self) -> np.ndarray:
        return np.maximum(0.0, self.z_front - self.z_back)

    def remove_waste_at_uv(self, u: float, v: float, face: str = "front") -> bool:
        """Flood-fill hide the disconnected wood region at normalized (u, v) in [0, 1]."""
        rem = self._remaining_wood()
        solid = (rem > 0.25) & (~self.hidden_waste_mask)
        ix = max(0, min(self.nx - 1, int(round(u * (self.nx - 1)))))
        iy = max(0, min(self.ny - 1, int(round((1.0 - v) * (self.ny - 1)))))
        if face == "back":
            ix = (self.nx - 1) - ix
        if not solid[iy, ix]:
            return False
        n_lbl, labels = cv2.connectedComponents(solid.astype(np.uint8), connectivity=4)
        if n_lbl <= 2:
            # Only 1 solid component exists (cutout hasn't separated waste from part yet)
            return False
        target_lbl = int(labels[iy, ix])
        if target_lbl <= 0:
            return False
        self.push_undo_snapshot()
        self.hidden_waste_mask |= (labels == target_lbl)
        return True

    def remove_outer_waste(self) -> bool:
        """
        Automatically hide disconnected outer scrap AND detached interior hole slugs,
        never hiding the main artwork body even when hold-down tabs bridge the cutout kerf.
        """
        rem = self._remaining_wood()
        solid = (rem > 0.25) & (~self.hidden_waste_mask)
        has_art_mask = self.wood_mask_stock.shape == solid.shape and bool(np.any(self.wood_mask_stock))
        if not has_art_mask:
            n_lbl, labels = cv2.connectedComponents(solid.astype(np.uint8), connectivity=4)
            if n_lbl <= 2:
                return False
            border_lbls = set(int(x) for x in labels[0, :] if x > 0)
            border_lbls |= set(int(x) for x in labels[-1, :] if x > 0)
            border_lbls |= set(int(x) for x in labels[:, 0] if x > 0)
            border_lbls |= set(int(x) for x in labels[:, -1] if x > 0)
            all_lbls = set(range(1, n_lbl))
            if not (all_lbls - border_lbls) or not border_lbls:
                return False
            self.push_undo_snapshot()
            for bl in border_lbls:
                self.hidden_waste_mask |= (labels == bl)
            return True

        # With authoritative artwork mask: NEVER hide artwork body! Only hide scrap outside `wood_mask_stock`
        # once at least some profile/cutout machining has occurred (`max_cut > 0.5 * stock_th` or disconnected regions).
        cut_through = rem <= 0.25
        if not np.any(cut_through):
            return False

        # Dilate `wood_mask_stock` by ~1.5px so boundary kerfs stay clean, and keep only outer border + hole slugs
        scrap_candidates = solid & (~self.wood_mask_stock)
        if not np.any(scrap_candidates):
            return False
        self.push_undo_snapshot()
        self.hidden_waste_mask |= scrap_candidates
        return True

    # =========================================================================
    # 3D SHADED WOOD + COLOR + TOOLPATH + LIVE CUTTER RENDERER
    # =========================================================================

    def render_png(
        self,
        face: str = "front",
        *,
        show_paths: bool = True,
        show_material: bool = True,
        draw_tool: bool = True,
        bg_rgb: tuple[int, int, int] = (238, 242, 247),
        target_long_edge_px: int = 860,
    ) -> bytes:
        rem = self._remaining_wood()
        if face == "front":
            h_map = self.z_front
            c_map = self.color_front
            cut_depth = np.maximum(0.0, float(self.stock_th_mm) - self.z_front)
        else:
            h_map = float(self.stock_th_mm) - self.z_back
            c_map = self.color_back
            cut_depth = np.maximum(0.0, self.z_back)

        # Flip vertically so Y=0 is at bottom (standard CNC Cartesian view); mirror X for Back view
        def _orient(arr: np.ndarray) -> np.ndarray:
            out = arr[::-1, ...]
            return out[:, ::-1, ...] if face == "back" else out

        h_o = _orient(h_map)
        c_o = _orient(c_map)
        d_o = _orient(cut_depth)
        rem_o = _orient(rem)
        waste_o = _orient(self.hidden_waste_mask)
        wood_o = _orient(self.wood_tex_rgb).astype(np.float32)

        # 3D directional lighting from heightfield gradient (gives crisp Aspire-like bevel & pocket walls!)
        gy, gx = np.gradient(h_o, self.step_mm)
        nz = np.ones_like(gx, dtype=np.float32)
        norm = np.sqrt(gx * gx + gy * gy + nz * nz) + 1e-6
        nx_v, ny_v, nz_v = -gx / norm, -gy / norm, nz / norm
        # Upper-left studio key light + soft fill
        lx, ly, lz = -0.45, -0.50, 0.74
        shade = np.clip(0.36 + 0.68 * np.maximum(0.0, nx_v * lx + ny_v * ly + nz_v * lz), 0.25, 1.12)
        # Subtle ambient occlusion darkening in deeper pockets
        ao = np.clip(1.0 - 0.18 * (d_o / max(1.0, self.stock_th_mm)), 0.72, 1.0)
        light = (shade * ao)[..., None]

        if not show_material:
            # Material Block Hidden (#4): clean blueprint slate backdrop so raw toolpath lines & tabs stand out
            img_rgb = np.full((h_o.shape[0], h_o.shape[1], 3), (24, 34, 48), dtype=np.uint8)
            show_paths = True
        else:
            # Base color: unmachined wood vs. machined area color (or Comparison mode)
            machined = c_o > 0
            rgb = wood_o.copy()
            if self.color_mode == "comparison":
                from cnc_vector_studio.cam.pipeline_state import compute_comparison_rgb

                tgt_arr = self.target_cut_back if face == "back" else self.target_cut_front
                tgt_o = _orient(tgt_arr) if tgt_arr.shape == h_map.shape else None
                gm_o = _orient(self.gouge_map) if self.gouge_map.shape == h_map.shape else np.zeros_like(d_o)
                rgb = compute_comparison_rgb(d_o, tgt_o, gm_o, wood_o, tol_mm=0.25).astype(np.float32)
            elif self.color_mode == "material":
                # Slightly richer/warmer inner wood tone where carved
                rgb[machined] = rgb[machined] * np.array([0.86, 0.80, 0.72], dtype=np.float32)
            elif self.color_mode == "painted_surface":
                # Laminated / Painted Top-Coat: uncut top shows coat color, carved areas reveal natural wood
                coat = np.array(self.global_fill_rgb, dtype=np.float32)
                rgb[~machined] = coat
                rgb[machined] = wood_o[machined] * np.array([0.88, 0.82, 0.74], dtype=np.float32)
            elif self.color_mode == "global_fill":
                fill = np.array(self.global_fill_rgb, dtype=np.float32)
                rgb[machined] = fill
            elif self.color_mode == "toolpath_color":
                for cidx, col_rgb in enumerate(self.op_color_palette, start=1):
                    m = c_o == cidx
                    if np.any(m):
                        rgb[m] = np.array(col_rgb, dtype=np.float32)

            img_rgb = np.clip(rgb * light, 0, 255).astype(np.uint8)

            # Cut-through holes & hidden waste show clean studio background with subtle drop shadow
            through_cut = (rem_o <= 0.22) | waste_o
            bg_arr = np.array(bg_rgb, dtype=np.uint8)
            img_rgb[through_cut] = bg_arr

            # Crisp dark inner edge rim around carved-through cutouts for instant depth readability
            if np.any(through_cut):
                dil = cv2.dilate(through_cut.astype(np.uint8), np.ones((3, 3), np.uint8), iterations=1).astype(bool)
                rim = dil & (~through_cut)
                img_rgb[rim] = np.clip(img_rgb[rim].astype(np.float32) * 0.65, 0, 255).astype(np.uint8)

        # Upscale cleanly to target preview resolution
        scale = float(target_long_edge_px) / max(1.0, float(max(self.nx, self.ny)))
        out_w = max(120, int(round(self.nx * scale)))
        out_h = max(120, int(round(self.ny * scale)))
        img_bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
        canvas = cv2.resize(img_bgr, (out_w, out_h), interpolation=cv2.INTER_LINEAR)

        def _mm_to_px(x_mm: float, y_mm: float) -> tuple[int, int]:
            u = x_mm / max(1e-4, self.stock_w_mm)
            if face == "back":
                u = 1.0 - u
            v = 1.0 - (y_mm / max(1e-4, self.stock_h_mm))
            return int(round(u * (out_w - 1))), int(round(v * (out_h - 1)))

        # Optional toolpath lines (Green = G1 Cut, Orange = Plunge, Cyan = G0 Rapid)
        if show_paths:
            for rec in self._drawn_paths:
                if rec["face"] != face:
                    continue
                upto = min(len(rec["segs"]), int(rec["upto"]))
                segs = rec["segs"][:upto]
                step_draw = max(1, len(segs) // 3500)
                for seg in segs[::step_draw]:
                    p0 = _mm_to_px(seg.x0, seg.y0)
                    p1 = _mm_to_px(seg.x1, seg.y1)
                    if seg.is_rapid:
                        cv2.line(canvas, p0, p1, (235, 210, 40), 1, cv2.LINE_AA)
                    elif math.hypot(seg.x1 - seg.x0, seg.y1 - seg.y0) < 0.25 and abs(seg.z1 - seg.z0) > 0.15:
                        cv2.line(canvas, p0, p1, (0, 140, 255), 1, cv2.LINE_AA)
                    else:
                        cv2.line(canvas, p0, p1, (40, 215, 70), 1, cv2.LINE_AA)

        # Live 3D-styled spinning cutter overlay when Draw Tool is checked & animating!
        if draw_tool and self.current_tool_state and self.current_tool_state["face"] == face:
            ts = self.current_tool_state
            cx, cy = _mm_to_px(float(ts["x_mm"]), float(ts["y_mm"]))
            rad_px = max(6, int(round((float(ts["dia_mm"]) * 0.5 / max(1e-4, self.stock_w_mm)) * out_w)))
            # Metallic silver cutter body + cyan/orange flute ring + crosshair
            cv2.circle(canvas, (cx, cy), rad_px + 3, (30, 41, 59), 2, cv2.LINE_AA)
            cv2.circle(canvas, (cx, cy), rad_px, (226, 232, 240), -1, cv2.LINE_AA)
            ring_col = (245, 158, 11) if ts["is_rapid"] else (14, 165, 233)
            cv2.circle(canvas, (cx, cy), rad_px, ring_col, 2, cv2.LINE_AA)
            cv2.line(canvas, (cx - rad_px, cy), (cx + rad_px, cy), (51, 65, 85), 1, cv2.LINE_AA)
            cv2.line(canvas, (cx, cy - rad_px), (cx, cy + rad_px), (51, 65, 85), 1, cv2.LINE_AA)
            # Cutter shank extending slightly upward for 3D visual cue
            shank_h = max(16, rad_px * 2)
            cv2.rectangle(canvas, (cx - max(3, rad_px // 2), max(0, cy - shank_h)), (cx + max(3, rad_px // 2), cy), (148, 163, 184), -1)
            cv2.rectangle(canvas, (cx - max(3, rad_px // 2), max(0, cy - shank_h)), (cx + max(3, rad_px // 2), cy), (51, 65, 85), 1)

        ok, buf = cv2.imencode(".png", canvas)
        return buf.tobytes() if ok else b""

    def get_statistics(self) -> dict[str, Any]:
        """Compute live material removal, remaining wood, gouge, and estimated time stats."""
        if self.z_front.shape != (self.ny, self.nx):
            return {
                "material_removed_pct": 0.0,
                "min_remaining_wood_mm": float(self.stock_th_mm),
                "max_gouge_mm": 0.0,
                "front_cut_max_mm": 0.0,
                "back_cut_max_mm": 0.0,
                "est_total_time_min": 0.0,
                "source_rev_tag": self._source_rev_tag,
            }
        sth = max(1e-4, float(self.stock_th_mm))
        rem = self._remaining_wood()
        solid_wood = self.wood_mask_stock if self.wood_mask_stock.shape == rem.shape else np.ones_like(rem, dtype=bool)
        # Exclude the one-cell profile boundary from the web statistic.  A
        # deliberate through-cut has zero remaining stock at its contour and
        # must not be presented as a zero-thickness structural web.
        if solid_wood.shape == rem.shape and min(rem.shape) >= 3:
            web_mask = cv2.erode(solid_wood.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) > 0
            if np.any(web_mask):
                solid_wood = web_mask
        if np.any(solid_wood):
            min_rem = float(np.min(rem[solid_wood]))
        else:
            min_rem = float(np.min(rem))
        removed_vol = np.maximum(0.0, sth - rem)
        removed_pct = 100.0 * float(np.mean(removed_vol) / sth)
        f_cut = float(np.max(np.maximum(0.0, sth - self.z_front)))
        b_cut = float(np.max(np.maximum(0.0, self.z_back)))
        max_gouge = float(np.max(self.gouge_map)) if self.gouge_map.shape == rem.shape else 0.0
        est_total = sum(float(v) for v in self._last_op_times_min.values())
        return {
            "material_removed_pct": round(removed_pct, 1),
            "min_remaining_wood_mm": round(min_rem, 2),
            "max_gouge_mm": round(max_gouge, 2),
            "front_cut_max_mm": round(f_cut, 2),
            "back_cut_max_mm": round(b_cut, 2),
            "est_total_time_min": round(est_total, 1),
            "source_rev_tag": self._source_rev_tag,
        }

    def render_section_png(
        self,
        axis: str = "x",
        pos_frac: float = 0.5,
        width: int = 760,
        height: int = 240,
    ) -> bytes:
        """
        Render a crisp 2D cross-section thickness slice across X (`axis='x'`, constant Y)
        or Y (`axis='y'`, constant X), showing Front & Back cut surfaces and target relief.
        """
        if self.z_front.shape != (self.ny, self.nx):
            return b""
        frac = max(0.0, min(1.0, float(pos_frac)))
        if str(axis).lower().startswith("y"):
            col = int(round(frac * (self.nx - 1)))
            zf = self.z_front[:, col]
            zb = self.z_back[:, col]
            tf = self.target_cut_front[:, col] if self.target_cut_front.shape == self.z_front.shape else None
            tb = self.target_cut_back[:, col] if self.target_cut_back.shape == self.z_front.shape else None
            span_mm = float(self.stock_h_mm)
            slice_label = f"Y-Slice at X = {frac * self.stock_w_mm:.1f} mm"
        else:
            row = int(round(frac * (self.ny - 1)))
            zf = self.z_front[row, :]
            zb = self.z_back[row, :]
            tf = self.target_cut_front[row, :] if self.target_cut_front.shape == self.z_front.shape else None
            tb = self.target_cut_back[row, :] if self.target_cut_back.shape == self.z_front.shape else None
            span_mm = float(self.stock_w_mm)
            slice_label = f"X-Slice at Y = {frac * self.stock_h_mm:.1f} mm"

        sth = max(1.0, float(self.stock_th_mm))
        img = np.full((height, width, 3), (248, 250, 252), dtype=np.uint8)
        pad_l, pad_r, pad_t, pad_b = 52, 24, 36, 32
        plot_w = max(40, width - pad_l - pad_r)
        plot_h = max(40, height - pad_t - pad_b)

        def _xy(idx_f: float, z_val: float) -> tuple[int, int]:
            px = int(round(pad_l + idx_f * plot_w))
            py = int(round(pad_t + (1.0 - np.clip(z_val / sth, 0.0, 1.0)) * plot_h))
            return px, py

        # Original stock outline
        cv2.rectangle(img, (pad_l, pad_t), (pad_l + plot_w, pad_t + plot_h), (203, 213, 225), 1)
        n = len(zf)
        top_pts = [_xy(i / max(1, n - 1), float(zf[i])) for i in range(n)]
        bot_pts = [_xy(i / max(1, n - 1), float(zb[i])) for i in range(n)]
        # Clip intersecting openings so wood fill stops cleanly
        poly_pts = np.array(top_pts + list(reversed(bot_pts)), dtype=np.int32)
        cv2.fillPoly(img, [poly_pts], (180, 205, 222))
        cv2.polylines(img, [np.array(top_pts, dtype=np.int32)], False, (15, 118, 110), 2, cv2.LINE_AA)
        cv2.polylines(img, [np.array(bot_pts, dtype=np.int32)], False, (180, 83, 9), 2, cv2.LINE_AA)

        # Target overlays
        if tf is not None and float(np.max(tf)) > 0.05:
            t_pts = [_xy(i / max(1, n - 1), sth - float(tf[i])) for i in range(n)]
            cv2.polylines(img, [np.array(t_pts[::max(1, n // 240)], dtype=np.int32)], False, (37, 99, 235), 1, cv2.LINE_AA)
        if tb is not None and float(np.max(tb)) > 0.05:
            b_pts = [_xy(i / max(1, n - 1), float(tb[i])) for i in range(n)]
            cv2.polylines(img, [np.array(b_pts[::max(1, n // 240)], dtype=np.int32)], False, (220, 38, 38), 1, cv2.LINE_AA)

        rem = np.maximum(0.0, zf - zb)
        pos_rem = rem[rem > 0.05]
        min_web = float(np.min(pos_rem)) if pos_rem.size else 0.0
        cv2.putText(
            img,
            f"{slice_label} | Span {span_mm:.0f}mm x {sth:.1f}mm | Min Solid Web: {min_web:.2f} mm",
            (pad_l, 22),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.46,
            (15, 23, 42),
            1,
            cv2.LINE_AA,
        )
        ok, buf = cv2.imencode(".png", img)
        return buf.tobytes() if ok else b""


def estimate_acceleration_aware_time_sec(
    segment_lengths_mm: list[float],
    feed_mm_min: float,
    accel_mm_s2: float = 500.0,
) -> float:
    """Estimate realistic machining time using trapezoidal velocity profiles (acceleration-aware)."""
    v_max = max(0.5, float(feed_mm_min) / 60.0)
    a = max(10.0, float(accel_mm_s2))
    total_s = 0.0
    d_ramp = (v_max * v_max) / a  # distance needed to accel to v_max and decel to 0
    for seg in segment_lengths_mm:
        d = max(0.0, float(seg))
        if d <= 1e-6:
            continue
        if d >= d_ramp:
            total_s += (2.0 * v_max / a) + (d - d_ramp) / v_max
        else:
            total_s += 2.0 * float(np.sqrt(d / a))
    return float(total_s)


def optimize_pocket_link_retracts(
    paths: list[list[tuple[float, float]]],
    stepover_mm: float,
) -> tuple[list[list[tuple[float, float]]], int]:
    """Order pocket rings by nearest neighbor and count avoided Z-retracts within 1.5x stepover."""
    if len(paths) <= 1:
        return list(paths), 0
    remaining = [p for p in paths if len(p) >= 2]
    if not remaining:
        return [], 0
    ordered = [remaining.pop(0)]
    avoided_retracts = 0
    link_thresh = max(0.5, float(stepover_mm) * 1.5)
    while remaining:
        end_x, end_y = ordered[-1][-1]
        best_i = 0
        best_d = float("inf")
        for idx, cand in enumerate(remaining):
            sx, sy = cand[0]
            d = float(np.hypot(sx - end_x, sy - end_y))
            if d < best_d:
                best_d = d
                best_i = idx
        nxt = remaining.pop(best_i)
        if best_d <= link_thresh:
            avoided_retracts += 1
        ordered.append(nxt)
    return ordered, avoided_retracts


def compute_peck_drill_cycles(
    z_top_mm: float,
    z_bottom_mm: float,
    peck_depth_mm: float,
    retract_clearance_mm: float = 2.0,
) -> list[dict[str, float]]:
    """Compute step-by-step peck drilling Z cycles for simulation visualization."""
    peck = max(0.2, abs(float(peck_depth_mm)))
    z_cur = float(z_top_mm)
    z_end = float(z_bottom_mm)
    cycles: list[dict[str, float]] = []
    step_num = 1
    while z_cur > z_end + 1e-5:
        z_next = max(z_end, z_cur - peck)
        cycles.append({
            "peck": float(step_num),
            "plunge_from_mm": round(z_cur, 3),
            "plunge_to_mm": round(z_next, 3),
            "retract_to_mm": round(float(z_top_mm) + float(retract_clearance_mm), 3),
        })
        z_cur = z_next
        step_num += 1
    return cycles
