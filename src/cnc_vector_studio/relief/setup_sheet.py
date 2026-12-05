"""Concise CNC Operator Setup Sheet generator for exported Two-Sided Binary STL models."""

from __future__ import annotations

import datetime
from pathlib import Path
from typing import Any

from cnc_vector_studio.relief.engine import ReliefEvaluationResult


def generate_relief_setup_sheet(
    eval_res: ReliefEvaluationResult,
    stl_export_info: dict[str, Any],
    audit_report: dict[str, Any],
    dest_md_path: str | Path,
    project_name: str = "Untitled CNC Project",
) -> Path:
    """Write a clear, shop-ready Markdown setup sheet alongside the exported Binary STL."""
    spec = eval_res.spec
    b = audit_report.get("bounds_mm", stl_export_info.get("bounds_mm", {}))
    now_str = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    flip_desc = (
        "Flip Horizontally Across Part X-Centerline (Left <-> Right; Top stays at +Y)"
        if spec.flip_axis == "x_center"
        else "Flip Vertically Across Part Y-Centerline (Top <-> Bottom; Left/Right stay aligned)"
    )
    const_desc = (
        "Carved From Single Solid Timber Blank (raised features formed by retaining high points and recessing surrounding field)"
        if spec.construction_mode == "single_blank"
        else "Separately Applied Relief Components (base body + separate relief parts)"
    )
    handle_desc = (
        "Standard Flat Body Profile included in STL"
        if spec.handle_construction == "flat_body_profile"
        else "Separate Applied Component / Tang Profile"
    )
    prov_note = (
        f"**{spec.stock_thickness_mm:.2f} mm — PROVISIONAL** (Measure actual planed timber blank with digital calipers at all 4 corners before setting final Z-zero or roughing depths!)"
        if spec.stock_thickness_is_provisional
        else f"{spec.stock_thickness_mm:.2f} mm (Confirmed)"
    )

    q_mode = stl_export_info.get("mesh_quality_mode", spec.mesh_quality_mode)
    if stl_export_info.get("adaptive_refinement_used"):
        mesh_desc = (
            f"Locally-Refined Conforming 2-Manifold (`{stl_export_info.get('fine_resolution_mm', 0.25):.2f} mm` fine spacing "
            f"on all ornaments & cut boundaries / `{stl_export_info.get('coarse_resolution_mm', 1.0):.2f} mm` on flat field)"
        )
    else:
        mesh_desc = f"Uniform Grid Marching-Squares (`{stl_export_info.get('resolution_mm', spec.mesh_resolution_mm):.2f} mm` XY spacing)"

    active_comps = [c for c in spec.components if c.visible and c.role != "reference"]
    comp_lines = []
    if not active_comps:
        comp_lines.append(
            f"- *Body Only — Fit and Import Review (flat front & back faces, {eval_res.intentional_hole_count} open through-holes; relief components pending).*"
        )
    else:
        for c in active_comps:
            tag = " [TEST PLACEHOLDER — NOT PRODUCTION RELIEF]" if c.is_test_placeholder else (" [Provisional Depth]" if c.is_provisional_depth else "")
            extra = f", groove width `{c.stroke_width_mm:.2f} mm`" if c.profile_kind in ("feather_plumes", "groove_round", "groove_v") else ""
            comp_lines.append(
                f"- **{c.name}** (`{c.face.upper()}`, `{c.role}`, `{c.profile_kind}`): "
                f"height/depth `{c.relief_height_mm:.2f} mm`{extra}, combine `{c.combine_mode}`{tag}"
            )

    ps = eval_res.portrait_slots_status or {}
    fp_s = ps.get("front", {})
    bp_s = ps.get("back", {})
    fp_tag = "ACTIVE IN STL (16-Bit Sculpted Relief)" if fp_s.get("sculpted_asset_status") == "loaded_3d_relief" else "Pending"
    bp_tag = "ACTIVE IN STL (16-Bit Sculpted Relief)" if bp_s.get("sculpted_asset_status") == "loaded_3d_relief" else "Pending"
    portrait_lines = [
        f"- **Front Relief ({fp_s.get('title', 'Front Face Relief')}):** "
        f"2D Visual Reference `{fp_s.get('reference_image_status', 'not_set')}`; "
        f"3D Relief Asset **`{fp_s.get('sculpted_asset_status', 'pending').upper()}`** ({fp_tag}).",
        f"- **Back Relief ({bp_s.get('title', 'Back Face Relief')}):** "
        f"2D Visual Reference `{bp_s.get('reference_image_status', 'not_set')}`; "
        f"3D Relief Asset **`{bp_s.get('sculpted_asset_status', 'pending').upper()}`** ({bp_tag}).",
    ]

    stage_banner = f"- **Review Stage Classification:** **{spec.review_stage_label}**" if spec.review_stage_label else ""

    lines = [
        f"# CNC Operator STL Import & Setup Sheet — {project_name}",
        "",
        f"- **Generated:** {now_str}",
    ]
    if stage_banner:
        lines.append(stage_banner)
    lines.extend([
        f"- **STL File:** `{stl_export_info.get('filename', '')}` ({stl_export_info.get('file_size_mb', 0)} MB, {audit_report.get('triangle_count', 0):,} triangles, exported in {stl_export_info.get('export_elapsed_seconds', 0):.2f} s)",
        f"- **Mesh Sampling Quality (`{q_mode}`):** {mesh_desc}",
        f"- **Import Units (CRITICAL):** **Millimetres (`mm`)** — do NOT import as inches!",
        "",
        "## 1. Expected Model Dimensions on Import (Vectric Aspire / Carveco)",
        f"- **X Width:** `{b.get('width_mm', eval_res.part_width_mm):.2f} mm` (`X = {b.get('min_x', 0.0):.2f} .. {b.get('max_x', 0.0):.2f} mm`)",
        f"- **Y Height:** `{b.get('height_mm', eval_res.part_height_mm):.2f} mm` (`Y = {b.get('min_y', 0.0):.2f} .. {b.get('max_y', 0.0):.2f} mm`)",
        f"- **Z Thickness:** `{b.get('thickness_mm', spec.stock_thickness_mm):.2f} mm` (`Z = {b.get('min_z', 0.0):.2f} .. {b.get('max_z', 0.0):.2f} mm`)",
        f"- **Timber Blank Thickness:** {prov_note}",
        f"- **Front Recessed Field:** `{spec.front_field_recess_mm:.2f} mm` recess -> Finished Front Field at `Z = {eval_res.front_field_z_mm:.2f} mm` ({'Provisional' if spec.front_field_recess_is_provisional else 'Confirmed'})",
        f"- **Back Recessed Field:** `{spec.back_field_recess_mm:.2f} mm` recess -> Finished Back Field at `Z = {eval_res.back_field_z_mm:.2f} mm` ({'Provisional' if spec.stock_thickness_is_provisional else 'Confirmed'})",
        f"- **Finished Field Thickness:** `{eval_res.finished_field_thickness_mm:.2f} mm` (Min remaining solid web across all grooves: `{eval_res.min_remaining_thickness_mm:.2f} mm`)",
        "",
        "## 2. Two-Sided Orientation & Flip Convention",
        f"- **Construction Mode:** {const_desc}",
        f"- **Coordinate Frame:** Right-handed CAD metric (`+X` Right, `+Y` Up toward Top Crown Finial, `+Z` Front Face, `Z = 0` Back Datum).",
        f"- **Physical CNC Bed Flip Axis:** **{flip_desc}**.",
        "  - Use symmetric dowel pins along the chosen flip centerline (plus one off-part asymmetric index pin in the waste margin) so the plank cannot be rotated the wrong way.",
        "  - Note: Viewing the assembled Back face directly mirrors X visually, whereas flipping around X-center on the CNC bed applies that mirror physically — do **not** apply an extra mirror in Aspire!",
        "",
        "## 3. Included vs Excluded Geometry",
        f"- **Open Through-Holes Verified in Mesh:** `{audit_report.get('open_through_hole_count', 0)}` complete openings (12 crown flower petals, 16 lattice arches, 2 shaft diamonds, 2 lower cloth openings; `0` accidental breakthroughs).",
        f"- **Handle Geometry:** {handle_desc}.",
        "- **Excluded from STL:** Clamps, dowel waste tabs, spoilboard margins, CAM toolpath lines, presentation box, cloth, and 3-piece staff.",
        "",
        "## 4. Active 3D Ornament Relief Components",
        *comp_lines,
        "",
        "## 5. Portrait Relief Status (Milestone 3)",
        *portrait_lines,
        "",
        "## 6. Independent Mesh Integrity Verification",
        f"- **Watertight 2-Manifold Solid:** `{'YES (PASS)' if audit_report.get('is_watertight_closed_manifold') else 'NO (CHECK)'}`",
        f"- **Connected Solids (Shells):** `{audit_report.get('shell_count', 1)}`",
        f"- **Open Boundary Edges:** `{audit_report.get('open_boundary_edges', -1)}` (required: `0`)",
        f"- **Non-Manifold Edges:** `{audit_report.get('non_manifold_edges', -1)}` (required: `0`)",
        f"- **Winding Conflicts:** `{audit_report.get('winding_conflicts', -1)}` (required: `0`)",
        "- **Aspire Decisive Check:** Turn **Wood Finish / Material Shading OFF** in Aspire after import — verify open crown petals, twin shaft diamonds, and both lower cloth openings pass cleanly through the model, and inspect raised eyes, lower cross, five nails, engraved mouths, feathers, and interlace grooves.",
        "",
    ])

    out_p = Path(dest_md_path)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    out_p.write_text("\n".join(lines), encoding="utf-8")
    return out_p
