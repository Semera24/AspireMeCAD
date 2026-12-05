"""CNC Vector Studio CAM & Toolpath Generation Package.

Provides 2D/2.5D toolpath generation (profiling with inside/outside cutter radius compensation,
pocket clearing, V-carve engraving, hold-down tabs, ramp entry), postprocessors for GRBL, LinuxCNC,
Masso, and Mach4, 3-axis simulation & collision checking, and Operator USB package exporting.
"""

from __future__ import annotations

from cnc_vector_studio.cam.toolpath import (
    CAMJob,
    HoldDownTab,
    MachiningOperation,
    OperationToolpath,
    ToolpathMove,
    generate_cam_job,
)
from cnc_vector_studio.cam.postprocessors import (
    POSTPROCESSORS,
    PostprocessorDialect,
    generate_dialect_gcode,
)
from cnc_vector_studio.cam.simulation import (
    SimulationResult,
    simulate_cam_job,
)

__all__ = [
    "CAMJob",
    "HoldDownTab",
    "MachiningOperation",
    "OperationToolpath",
    "ToolpathMove",
    "generate_cam_job",
    "POSTPROCESSORS",
    "PostprocessorDialect",
    "generate_dialect_gcode",
    "SimulationResult",
    "simulate_cam_job",
]

