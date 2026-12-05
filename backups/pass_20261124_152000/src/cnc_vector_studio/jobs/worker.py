"""Isolated spawn worker process for image preparation and tracing.

IMPORTANT: Keep this module's worker entrypoint free of PySide6 imports so
macOS/Windows `spawn` workers start fast and stay decoupled from the GUI.
"""

from __future__ import annotations

import multiprocessing
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

from cnc_vector_studio.domain.models import PrepSettings, TraceSettings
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

        prepared_path = work_dir / "prepared_image.png"
        prepare_image_for_tracing(rgba_path, prepared_path, prep)

        raw_svg_path = work_dir / "raw_trace.svg"
        raw_svg = trace_image(prepared_path, raw_svg_path, trace)
        paths, _ = parse_svg_to_records(raw_svg)
        # Gentle lossless collinear cleanup for CNC-minimalist node counts
        paths = [
            rebuild_path_record(
                rec, tuple(remove_redundant_collinear(sp, eps_px=0.25) for sp in rec.subpaths)
            )
            for rec in paths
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
