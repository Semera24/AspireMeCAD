"""Offline two-sided CNC relief modeling, watertight Binary STL export, and independent mesh audit."""

from cnc_vector_studio.relief.engine import (
    ReliefEvaluationResult,
    evaluate_relief_model,
    render_relief_view_png,
    sample_relief_section,
)
from cnc_vector_studio.relief.mesh_audit import (
    audit_binary_stl_file,
    measure_reimported_stl_feature,
    read_binary_stl_independent,
    render_reimported_stl_proof_png,
    sample_reimported_stl_section,
)
from cnc_vector_studio.relief.models import (
    PartScaleDecision,
    PortraitSlotSpec,
    ReliefComponent,
    ReliefModelSpec,
)
from cnc_vector_studio.relief.setup_sheet import generate_relief_setup_sheet
from cnc_vector_studio.relief.stl_mesher import (
    estimate_relief_stl_complexity,
    export_relief_binary_stl,
)

__all__ = [
    "PartScaleDecision",
    "PortraitSlotSpec",
    "ReliefComponent",
    "ReliefEvaluationResult",
    "ReliefModelSpec",
    "audit_binary_stl_file",
    "estimate_relief_stl_complexity",
    "evaluate_relief_model",
    "export_relief_binary_stl",
    "generate_relief_setup_sheet",
    "measure_reimported_stl_feature",
    "read_binary_stl_independent",
    "render_reimported_stl_proof_png",
    "render_relief_view_png",
    "sample_reimported_stl_section",
    "sample_relief_section",
]
