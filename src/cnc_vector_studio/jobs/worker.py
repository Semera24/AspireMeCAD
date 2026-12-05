"""Isolated spawn worker process for image preparation and tracing.

IMPORTANT: Keep this module's worker entrypoint free of PySide6 imports so
macOS/Windows `spawn` workers start fast and stay decoupled from the GUI.
"""

from __future__ import annotations

import multiprocessing
import time
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from cnc_vector_studio.domain.models import LayerRecord, PrepSettings, TraceSettings
from cnc_vector_studio.geometry.path_edit import compute_stats, rebuild_path_record, remove_redundant_collinear
from cnc_vector_studio.geometry.svg_parser import parse_svg_to_records
from cnc_vector_studio.imaging.preprocess import prepare_image_for_tracing
from cnc_vector_studio.tracing.vtracer_adapter import get_vtracer_version, trace_image


def _worker_entrypoint(
    rgba_path_str: str,
    work_dir_str: str,
    prep_dict: dict[str, Any],
    trace_dict: dict[str, Any],
    out_queue: multiprocessing.Queue,
) -> None:
    """Execute preparation, VTracer, and SVG parsing inside a child process."""
    t0 = time.perf_counter()
    try:
        rgba_path = Path(rgba_path_str)
        work_dir = Path(work_dir_str)
        prep = PrepSettings(**prep_dict)
        trace = TraceSettings(**trace_dict)

        # Check for dual-layer engraving (blue pixels)
        pil_im = Image.open(rgba_path).convert("RGB")
        arr = np.array(pil_im)
        r, g, b = arr[:, :, 0].astype(int), arr[:, :, 1].astype(int), arr[:, :, 2].astype(int)
        blue_mask = (b > 100) & (b - r > 25) & (b - g > 25)
        blue_px_count = int(np.sum(blue_mask))
        has_engraving = blue_px_count > 200

        if has_engraving:
            white_bg = (r > 200) & (g > 200) & (b > 200)
            cut_binary = np.where(white_bg, 255, 0).astype(np.uint8)
            engrave_binary = np.where(blue_mask, 0, 255).astype(np.uint8)

            prepared_path = work_dir / f"{rgba_path.stem}_cut_prep.png"
            engrave_png = work_dir / f"{rgba_path.stem}_engrave_prep.png"
            Image.fromarray(cut_binary, mode="L").save(prepared_path)
            Image.fromarray(engrave_binary, mode="L").save(engrave_png)

            ts_cut = TraceSettings(
                colormode="binary",
                filter_speckle=trace.filter_speckle,
                corner_threshold=trace.corner_threshold,
                path_precision=trace.path_precision,
            )
            ts_engrave = TraceSettings(
                colormode="binary",
                filter_speckle=4,
                corner_threshold=50,
                path_precision=3,
            )

            cut_svg = work_dir / f"{rgba_path.stem}_cut.svg"
            engrave_svg = work_dir / f"{rgba_path.stem}_engrave.svg"

            raw_cut = trace_image(prepared_path, cut_svg, ts_cut)
            raw_engrave = trace_image(engrave_png, engrave_svg, ts_engrave)

            p_cut, _ = parse_svg_to_records(raw_cut)
            p_engrave, _ = parse_svg_to_records(raw_engrave)

            paths_cut = [replace(p, layer_id="layer_cut", fill="#000000", stroke="none") for p in p_cut]
            paths_engrave = [
                replace(p, path_id=f"engrave_{i+1}", layer_id="layer_engrave", fill="none", stroke="#0000f7")
                for i, p in enumerate(p_engrave)
            ]

            raw_paths = paths_cut + paths_engrave
            raw_svg = raw_cut
            layers = [
                LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True),
                LayerRecord(layer_id="layer_engrave", name="Shallow Engraving", visible=True, export_enabled=True),
            ]
        else:
            prepared_path = work_dir / "prepared_image.png"
            prepare_image_for_tracing(rgba_path, prepared_path, prep)

            raw_svg_path = work_dir / "raw_trace.svg"
            raw_svg = trace_image(prepared_path, raw_svg_path, trace)
            p_traced, _ = parse_svg_to_records(raw_svg)
            raw_paths = [replace(p, layer_id="layer_cut") for p in p_traced]
            layers = [
                LayerRecord(layer_id="layer_cut", name="Through Cuts / Retained Body", visible=True, export_enabled=True)
            ]

        # Gentle lossless collinear cleanup for CNC-minimalist node counts
        paths = [
            rebuild_path_record(
                rec, tuple(remove_redundant_collinear(sp, eps_px=0.25) for sp in rec.subpaths)
            )
            for rec in raw_paths
        ]
        stats = compute_stats(paths)
        elapsed = time.perf_counter() - t0

        out_queue.put(
            (
                "ok",
                {
                    "prepared_path": str(prepared_path),
                    "raw_svg": raw_svg,
                    "paths": paths,
                    "layers": layers,
                    "has_engraving": has_engraving,
                    "stats": stats,
                    "engine_version": get_vtracer_version(),
                    "elapsed_sec": elapsed,
                },
            )
        )
    except Exception as exc:
        out_queue.put(("error", str(exc)))


class TraceJobRunner:
    """Manages a single cancellable spawn worker process per active trace."""

    def __init__(self) -> None:
        self._ctx = multiprocessing.get_context("spawn")
        self._process: multiprocessing.process.BaseProcess | None = None
        self._queue: multiprocessing.Queue | None = None
        self._active_job_id: int = 0

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.is_alive()

    @property
    def active_job_id(self) -> int:
        return self._active_job_id

    def start(
        self,
        rgba_path: Path,
        work_dir: Path,
        prep: PrepSettings,
        trace: TraceSettings,
    ) -> int:
        """Terminate any existing job and start a new trace worker. Returns job_id."""
        self.cancel()
        self._active_job_id += 1
        job_id = self._active_job_id

        q: multiprocessing.Queue = self._ctx.Queue(maxsize=1)
        proc = self._ctx.Process(
            target=_worker_entrypoint,
            args=(str(rgba_path), str(work_dir), asdict(prep), asdict(trace), q),
            daemon=True,
        )
        proc.start()
        self._queue = q
        self._process = proc
        return job_id

    def poll(self) -> tuple[int, str, Any] | None:
        """Check if the active job has finished. Returns (job_id, status, payload) or None."""
        if self._process is None or self._queue is None:
            return None

        if not self._queue.empty():
            status, payload = self._queue.get_nowait()
            job_id = self._active_job_id
            self._cleanup_process()
            return (job_id, status, payload)

        if not self._process.is_alive():
            exit_code = self._process.exitcode
            job_id = self._active_job_id
            self._cleanup_process()
            return (
                job_id,
                "error",
                f"Tracing worker exited unexpectedly (exit code {exit_code}).",
            )
        return None

    def cancel(self) -> None:
        """Terminate only this runner's worker process and discard its queue."""
        if self._process is not None:
            if self._process.is_alive():
                self._process.terminate()
                self._process.join(timeout=1.0)
                if self._process.is_alive():
                    self._process.kill()
                    self._process.join(timeout=0.5)
            self._cleanup_process()

    def _cleanup_process(self) -> None:
        if self._process is not None:
            try:
                self._process.close()
            except Exception:
                pass
            self._process = None
        if self._queue is not None:
            try:
                self._queue.close()
                self._queue.join_thread()
            except Exception:
                pass
            self._queue = None
