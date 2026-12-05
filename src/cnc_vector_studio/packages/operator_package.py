"""Private Owner Archive and Operator USB Package generator.

Strictly separates owner intellectual property (editable vector masters, DXF/SVG, history)
from machine operator execution packages (G-code machine programs, setup sheet, checksums).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import shutil
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cnc_vector_studio.cam.postprocessors import POSTPROCESSORS, generate_dialect_gcode
from cnc_vector_studio.cam.toolpath import CAMJob
from cnc_vector_studio.domain.models import (
    LayerRecord,
    PathRecord,
    PathSegment,
    SubpathRecord,
    VectorDocument,
)
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.exporting.svg_exporter import export_svg_atomic
from cnc_vector_studio.geometry.path_edit import segments_to_d, subpath_signed_area


@dataclass
class OperatorProfile:
    """Designated operator credentials and assigned machine operations."""

    operator_id: str
    operator_name: str = "Lead CNC Operator"
    machine_id: str = "shop_router_01"
    assigned_operation_ids: list[str] = field(default_factory=lambda: ["OP01_ENGRAVE", "OP02_CUTOUTS", "OP03_PERIMETER"])
    allow_master_vectors: bool = False  # Strictly False by default


def _compute_sha256(file_path: Path) -> str:
    """Compute standard SHA-256 checksum of a file."""
    h = hashlib.sha256()
    with open(file_path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()


def _build_stage_filtered_doc_with_datum(
    doc: VectorDocument,
    job: CAMJob,
    assigned_op_ids: list[str],
) -> VectorDocument:
    """Create a filtered VectorDocument containing ONLY the assigned stage contours plus a locked Stock Datum Frame."""
    import copy

    assigned_set = set(assigned_op_ids)
    assigned_ops = [
        top.operation for top in job.operations if top.operation.operation_id in assigned_set
    ]
    want_engrave = any(
        op.operation_type in ("engrave_follow", "engrave_pocket", "engrave_vcarve", "pocket_clearing", "engrave")
        or "ENGRAVE" in op.operation_id.upper()
        for op in assigned_ops
    )
    want_inner = any(
        op.operation_type in ("profile_inside", "finishing_inside", "cutout")
        or "CUTOUT" in op.operation_id.upper()
        or "DETAIL" in op.operation_id.upper()
        for op in assigned_ops
    )
    want_outer = any(
        op.operation_type in ("profile_outside", "perimeter")
        or "PERIMETER" in op.operation_id.upper()
        for op in assigned_ops
    )

    role_map = {ly.layer_id: ly.operation_role for ly in doc.layers}
    filtered_paths: list[PathRecord] = []

    for rec in doc.paths:
        role = role_map.get(rec.layer_id, "")
        is_eng = role.startswith("engrave") or "engrav" in rec.layer_id.lower()
        is_cut = role == "cut" or "cut" in rec.layer_id.lower()

        if is_eng:
            if want_engrave:
                filtered_paths.append(rec)
        elif is_cut:
            if want_inner and want_outer:
                filtered_paths.append(rec)
            elif want_inner or want_outer:
                kept_sps: list[SubpathRecord] = []
                for sp_idx, sp in enumerate(rec.subpaths):
                    area_val = subpath_signed_area(sp)
                    if len(rec.subpaths) > 1:
                        is_outer_sp = (sp_idx == 0) or (area_val > 0)
                    else:
                        is_outer_sp = area_val > 0
                    if want_outer and is_outer_sp:
                        kept_sps.append(sp)
                    elif want_inner and not is_outer_sp:
                        kept_sps.append(sp)
                if kept_sps:
                    sps_tuple = tuple(kept_sps)
                    filtered_paths.append(
                        PathRecord(
                            path_id=f"{rec.path_id}_{'outer' if want_outer else 'inner'}",
                            subpaths=sps_tuple,
                            fill="none",
                            stroke="#dc2626",
                            fill_rule=rec.fill_rule,
                            d_normalized=segments_to_d(sps_tuple),
                            layer_id=rec.layer_id,
                            group_id=rec.group_id,
                            rotation_deg=rec.rotation_deg,
                            geometry_kind="boundary",
                        )
                    )

    # Add non-machined Stock/Canvas Datum Frame anchored at (0, 0) so split files never shift in VCarve/Fusion/Mach3
    w_px = float(doc.canvas_width_px)
    h_px = float(doc.canvas_height_px)
    datum_segs = (
        PathSegment("line", (0.0, 0.0), (w_px, 0.0)),
        PathSegment("line", (w_px, 0.0), (w_px, h_px)),
        PathSegment("line", (w_px, h_px), (0.0, h_px)),
        PathSegment("line", (0.0, h_px), (0.0, 0.0)),
    )
    datum_sp = (SubpathRecord(segments=datum_segs, closure="explicit_closed", closed_explicitly=True),)
    datum_rec = PathRecord(
        path_id="stock_datum_frame_0_0",
        subpaths=datum_sp,
        fill="none",
        stroke="#64748b",
        fill_rule="nonzero",
        d_normalized=segments_to_d(datum_sp),
        layer_id="layer_reference",
        geometry_kind="reference",
    )
    filtered_paths.append(datum_rec)

    kept_layer_ids = {p.layer_id for p in filtered_paths}
    new_layers = [ly for ly in doc.layers if ly.layer_id in kept_layer_ids]
    if not any(ly.layer_id == "layer_reference" for ly in new_layers):
        new_layers.append(
            LayerRecord(
                layer_id="layer_reference",
                name="STOCK_ORIGIN_DATUM_REFERENCE",
                visible=True,
                export_enabled=True,
                locked=True,
                operation_role="reference",
                color="#64748b",
            )
        )

    filtered_doc = copy.copy(doc)
    filtered_doc.paths = filtered_paths
    filtered_doc.layers = new_layers
    return filtered_doc


def generate_setup_sheet_text(
    job: CAMJob,
    operator: OperatorProfile,
    checksums: dict[str, str],
    dialect_ext: str = ".nc",
    is_split_stage: bool = False,
) -> str:
    """Generate plain-text human-readable machine setup instructions for shop floor operators."""
    now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stock_w, stock_h, stock_th = job.stock_dimensions_mm

    assigned_set = set(operator.assigned_operation_ids)
    assigned_indexed_ops = [
        (idx, top) for idx, top in enumerate(job.operations)
        if top.operation.operation_id in assigned_set
    ]
    assigned_time_min = sum(top.estimated_time_minutes for _, top in assigned_indexed_ops)

    rel_state = getattr(job, "release_state", "draft")
    is_released = (rel_state == "released_for_production" or job.is_verified_for_production)
    release_banner = (
        f"RELEASE STATUS: RELEASED FOR PRODUCTION ON {operator.machine_id.upper()}"
        if is_released
        else f"RELEASE STATUS: TEST / NOT RELEASED FOR PRODUCTION ({rel_state.upper()}) - PHYSICAL SETUP CONFIRMATION REQUIRED"
    )

    z_zero_ref = getattr(job.machine_profile, "z_zero_reference", "stock_top")
    z_zero_desc = (
        "Z-ZERO REFERENCE: TOP FINISHED SURFACE OF TIMBER BLANK (G54 Z=0.0)"
        if z_zero_ref == "stock_top"
        else "Z-ZERO REFERENCE: SPOILBOARD SURFACE (G54 Z=0.0 on spoilboard, stock top at Z=+thickness)"
    )
    scope_label = (
        "SPLIT-STAGE OPERATOR ASSIGNMENT (ASSIGNED STAGE ONLY — SHARED G54 ORIGIN)"
        if is_split_stage
        else "FULL MULTI-STAGE PRODUCTION PACKAGE (ALL ASSIGNED OPERATIONS)"
    )

    lines = [
        "================================================================================",
        "CNC VECTOR STUDIO - OPERATOR MACHINE SETUP SHEET",
        "================================================================================",
        f"JOB REVISION:       {job.job_name} (Rev {getattr(job, 'toolpath_revision', 1)})",
        f"PACKAGE SCOPE:      {scope_label}",
        f"{release_banner}",
        f"DATE GENERATED:     {now_iso}",
        f"ASSIGNED OPERATOR:  {operator.operator_name} (ID: {operator.operator_id})",
        f"ASSIGNED MACHINE:   {operator.machine_id} [{job.machine_profile.controller_type}]",
        f"TARGET MATERIAL:    {job.machine_profile.stock_material}",
        f"STOCK ENVELOPE:     {stock_w:.1f} mm (Width) x {stock_h:.1f} mm (Length) x {stock_th:.1f} mm (Thickness)",
        f"WORK UNITS:         Metric (G21 - Millimetres)",
        f"WORK ZERO (G54):    {job.machine_profile.work_zero_location}",
        f"{z_zero_desc}",
        f"SAFE CLEARANCE Z:   {job.machine_profile.safe_z_clearance_mm:.1f} mm above stock",
        f"ESTIMATED RUN TIME: {assigned_time_min:.1f} minutes",
        "================================================================================",
        "",
    ]

    if is_split_stage:
        lines.extend([
            "********************************************************************************",
            "SPLIT-SHOP REGISTRATION DIRECTIVE (CRITICAL FOR MULTI-OPERATOR ALIGNMENT):",
            "********************************************************************************",
            f"1. Exact Stock Blank Size: {stock_w:.1f} x {stock_h:.1f} x {stock_th:.1f} mm.",
            "2. Lock G54 X=0.000, Y=0.000 strictly to the LOWER-LEFT CORNER of the timber blank.",
            "3. DO NOT re-center, offset, or scale coordinates on the controller or in CAM.",
            "   All split stages share this exact (0, 0) datum so multi-shop cuts align.",
            "4. BOARD ORIENTATION GUARD: Mark 'FRONT EDGE / G54 (0,0)' on the lower-left wood edge",
            "   before cutting! Operator 2 MUST NOT rotate 180 deg or flip the plank!",
            "5. CLAMP KEEP-OUT ZONE: Place perimeter screw/toggle clamps within outer 22 mm stock",
            "   margins and verify >= 15 mm clearance from the outer profile toolpath.",
            "",
        ])
    else:
        lines.extend([
            "********************************************************************************",
            "CRITICAL PROGRAM EXECUTION DIRECTIVE:",
            "DO NOT RUN BOTH THE COMBINED PROGRAM AND THE INDIVIDUAL OPERATION PROGRAMS!",
            "********************************************************************************",
            "This package provides machine files in TWO distinct formats. Choose ONE workflow:",
            "",
            "OPTION A (AUTOMATIC TOOL CHANGER ROUTERS ONLY):",
            f"  Run ONLY '00_ALL_OPERATIONS_COMBINED{dialect_ext}'.",
            "  The machine controller executes automatic M6 tool changes and height offsets.",
            "",
            "OPTION B (MANUAL TOOL CHANGE ROUTERS - MACH3 / DSP / GRBL / SHOP ROUTERS):",
            "  Run the individual operation files SEQUENTIALLY. Do NOT run the combined file!",
            f"    1. Mount Tool 1 -> Zero Z at reference -> Run '01_OP01_ENGRAVE{dialect_ext}'",
            f"    2. Mount Tool 2 -> Re-zero Z with touch probe -> Run '02_OP02_CUTOUTS{dialect_ext}'",
            f"    3. Mount Tool 3 -> Re-zero Z with touch probe -> Run '03_OP03_PERIMETER{dialect_ext}'",
            "  WARNING: Running both Option A and Option B will double-cut the part and cause collisions!",
            "",
        ])

    lines.extend([
        "--------------------------------------------------------------------------------",
        "WORKHOLDING & RETENTION INSTRUCTIONS:",
        "--------------------------------------------------------------------------------",
        "1. X/Y ORIGIN (G54): Set X=0.0, Y=0.0 at the LOWER-LEFT corner of the timber blank.",
        "2. Z ZERO (G54): Touch off Z=0.0 according to reference specified above.",
        "   - Use the precision Z-probe touch plate.",
        "3. WORKHOLDING EXCLUSION MARGIN: 25.0 mm perimeter margin.",
        "   - Place step clamps ONLY in the outer 25 mm margin.",
        "   - Never place clamps inside the active 550 x 900 mm artwork envelope.",
        "4. HOLD-DOWN TABS: Perimeter cuts retain tabs on straight/smooth outer edges.",
        "   - Cut tabs with a flush-cut saw after machine completion; never hammer or snap.",
        "",
        "--------------------------------------------------------------------------------",
        "ASSIGNED TOOLING & OPERATION SEQUENCE:",
        "--------------------------------------------------------------------------------",
    ])

    for idx, top in assigned_indexed_ops:
        op = top.operation
        reach_note = ""
        if top.tool_reach_conflict:
            flute_def = top.tool_reach_conflict.get("flute_deficit_mm", 0.0)
            reach_note = f" [FLUTE LENGTH CAVEAT: Flute LOC {op.tool.cutting_length_mm:.1f} mm vs Depth {op.target_depth_mm:.1f} mm. Deficit: {flute_def:.1f} mm. Relieved-shank cutter required!]"

        lines.extend([
            f"OPERATION {idx + 1}: {op.name}",
            f"   • Program File:   {idx + 1:02d}_{op.operation_id}{dialect_ext}",
            f"   • Tool:           {op.tool.name} (Diameter: {op.tool.diameter_mm:.3f} mm, Flute LOC: {op.tool.cutting_length_mm:.1f} mm){reach_note}",
            f"   • Target Depth:   {op.target_depth_mm:.2f} mm (Passes: {top.pass_count}, Stepdown: {op.stepdown_mm:.2f} mm)",
            f"   • Feed Rates:     Cut {op.feed_cut_mm_min:.0f} mm/min | Plunge {op.feed_plunge_mm_min:.0f} mm/min | Ramp {op.feed_ramp_mm_min:.0f} mm/min",
            f"   • Spindle Speed:  {op.spindle_rpm} RPM",
            f"   • Estimated Time: {top.estimated_time_minutes:.1f} min",
            "",
        ])

    lines.extend([
        "--------------------------------------------------------------------------------",
        "OUTSTANDING PHYSICAL CONFIRMATIONS CHECKLIST (CONFIRM BEFORE PHYSICAL CUTTING):",
        "--------------------------------------------------------------------------------",
        "[ ] 1. MEASURED STOCK THICKNESS: Measure timber blank thickness with digital calipers at all 4 corners.",
        f"       Nominal programmed thickness: {stock_th:.2f} mm. Actual measured: _________ mm.",
        "[ ] 2. TIMBER GRAIN ORIENTATION: Ensure long axis (900 mm) aligns PARALLEL with primary wood grain.",
        "       Visual inspection confirms zero knots across internal finial bridges.",
        "[ ] 3. RELIEVED-SHANK CUTTER ON OP02: Verify 1/8\" cutter has relieved shank or LOC >= 24 mm to prevent rubbing.",
        "[ ] 4. CLAMP POSITION CLEARANCE: Confirm all physical step clamps are positioned strictly outside the artwork perimeter.",
        "[ ] 5. CONTROLLER DIALECT & DRY RUN: Verify controller dialect matches physical CNC controller.",
        "       Perform an air-cut / dry run at Z=+20 mm above workpiece to verify motion.",
        "",
        "--------------------------------------------------------------------------------",
        "FILE CHECKSUMS (SHA-256 INTEGRITY VERIFICATION):",
        "--------------------------------------------------------------------------------",
    ])
    for fname, chk in checksums.items():
        lines.append(f"{chk}  {fname}")

    lines.extend([
        "",
        "--------------------------------------------------------------------------------",
        "SECURITY & PROPRIETARY DESIGN NOTICE:",
        "--------------------------------------------------------------------------------",
        "This package contains exclusively compiled machine G-code programs for execution.",
        "Original editable vector design masters (SVG, DXF, PNG, and .cncvector archives)",
        "are strictly retained by the project owner. Notice: G-code contains toolpath coordinates",
        "and does not carry digital rights management (DRM) or anti-copy encryption.",
        "================================================================================",
    ])

    return "\n".join(lines)


def build_operator_usb_package(
    job: CAMJob,
    operator: OperatorProfile,
    output_dir: Path,
    dialect_id: str = "grbl",
    dest_zip_path: Path | None = None,
    include_stage_vectors: bool = False,
    doc: VectorDocument | None = None,
) -> dict[str, Any]:
    """Generate a clean, standalone USB package containing assigned machine G-code, setup docs, and optional stage-isolated vectors."""
    dialect = POSTPROCESSORS.get(dialect_id.lower(), POSTPROCESSORS["grbl"])
    ext = dialect.extension

    all_op_ids = [top.operation.operation_id for top in job.operations]
    assigned_set = set(operator.assigned_operation_ids) if operator.assigned_operation_ids else set(all_op_ids)
    matched_indices = [idx for idx, top in enumerate(job.operations) if top.operation.operation_id in assigned_set]
    is_split_stage = len(matched_indices) < len(job.operations)

    scope_slug = "FULL_ALL_OPS" if not is_split_stage else "_".join(job.operations[i].operation.operation_id for i in matched_indices)
    pkg_folder_name = f"CNC_USB_{scope_slug}_{dialect.dialect_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    counter = 1
    while (output_dir / f"{pkg_folder_name}.zip").exists():
        pkg_folder_name = f"CNC_USB_{scope_slug}_{dialect.dialect_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}_{counter}"
        counter += 1
    pkg_dir = output_dir / pkg_folder_name
    gcode_dir = pkg_dir / "GCODE"
    gcode_dir.mkdir(parents=True, exist_ok=True)

    generated_files: list[Path] = []
    gcode_filenames: list[str] = []
    checksums: dict[str, str] = {}

    # 1. Output individual G-code program ONLY for each assigned operation
    for idx in matched_indices:
        op = job.operations[idx].operation
        gcode_content = generate_dialect_gcode(job, dialect_id=dialect.dialect_id, single_operation_idx=idx)
        gcode_fname = f"{idx + 1:02d}_{op.operation_id}{ext}"
        gcode_path = gcode_dir / gcode_fname
        gcode_path.write_text(gcode_content, encoding="utf-8")
        generated_files.append(gcode_path)
        gcode_filenames.append(gcode_fname)
        checksums[f"GCODE/{gcode_fname}"] = _compute_sha256(gcode_path)

    # 2. Output combined multi-tool program ONLY when FULL job is assigned (never leak unassigned stages!)
    if not is_split_stage and len(matched_indices) > 1:
        combined_content = generate_dialect_gcode(job, dialect_id=dialect.dialect_id, single_operation_idx=None)
        combined_fname = f"00_ALL_OPERATIONS_COMBINED{ext}"
        combined_path = gcode_dir / combined_fname
        combined_path.write_text(combined_content, encoding="utf-8")
        generated_files.append(combined_path)
        gcode_filenames.append(combined_fname)
        checksums[f"GCODE/{combined_fname}"] = _compute_sha256(combined_path)

    # 3. Optional stage-isolated vectors (ONLY assigned stage contours + locked (0,0) Stock Datum Frame)
    stage_vector_files: list[str] = []
    if include_stage_vectors and doc is not None:
        vec_dir = pkg_dir / "STAGE_VECTORS_WITH_DATUM"
        vec_dir.mkdir(parents=True, exist_ok=True)
        stage_doc = _build_stage_filtered_doc_with_datum(doc, job, list(assigned_set))
        vec_stem = "Full_Cross_With_Stock_Datum" if not is_split_stage else f"Stage_{scope_slug}_With_Stock_Datum"
        dxf_stage_path = vec_dir / f"{vec_stem}.dxf"
        svg_stage_path = vec_dir / f"{vec_stem}.svg"
        export_dxf_atomic(stage_doc, dxf_stage_path)
        export_svg_atomic(stage_doc, svg_stage_path)
        for vp in (dxf_stage_path, svg_stage_path):
            generated_files.append(vp)
            stage_vector_files.append(vp.name)
            checksums[f"STAGE_VECTORS_WITH_DATUM/{vp.name}"] = _compute_sha256(vp)

    # 4. Generate plain-text setup sheet
    txt_setup = generate_setup_sheet_text(
        job,
        operator,
        checksums,
        dialect_ext=ext,
        is_split_stage=is_split_stage,
    )
    setup_txt_path = pkg_dir / "SETUP_INSTRUCTIONS.txt"
    setup_txt_path.write_text(txt_setup, encoding="utf-8")
    generated_files.append(setup_txt_path)
    checksums["SETUP_INSTRUCTIONS.txt"] = _compute_sha256(setup_txt_path)

    # 5. Generate sha256sums.txt
    sums_lines = [f"{h}  {fn}" for fn, h in checksums.items()]
    sums_path = pkg_dir / "sha256sums.txt"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    generated_files.append(sums_path)

    # 6. Assert strict vector exclusion when include_stage_vectors is False (default)
    if not include_stage_vectors:
        for f in generated_files:
            f_ext = f.suffix.lower()
            if f_ext in (".svg", ".dxf", ".png", ".jpg", ".jpeg", ".cncvector", ".py", ".md", ".json"):
                if f.name != "sha256sums.txt":
                    f.unlink()
                    raise RuntimeError(f"SECURITY BREACH: Disallowed file {f.name} detected in operator package!")
    else:
        for f in generated_files:
            if f.suffix.lower() in (".png", ".jpg", ".jpeg", ".cncvector"):
                f.unlink()
                raise RuntimeError(f"SECURITY BREACH: Full project archive {f.name} disallowed in stage package!")

    # 7. Build ZIP archive (to user-chosen USB path if provided, else output_dir)
    zip_path = Path(dest_zip_path) if dest_zip_path is not None else (output_dir / f"{pkg_folder_name}.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in generated_files:
            rel = f.relative_to(pkg_dir)
            zf.write(f, arcname=str(rel))

    # 8. Record private delivery log
    audit_log = output_dir / "deliveries_audit.jsonl"
    record = {
        "timestamp": datetime.datetime.now().isoformat(),
        "job_name": job.job_name,
        "operator_id": operator.operator_id,
        "machine_id": operator.machine_id,
        "dialect": dialect.dialect_id,
        "is_split_stage": is_split_stage,
        "assigned_operations": list(assigned_set),
        "include_stage_vectors": include_stage_vectors,
        "package_folder": str(pkg_dir),
        "zip_path": str(zip_path),
        "gcode_files_count": len(gcode_filenames),
        "checksums": checksums,
        "vectors_excluded": not include_stage_vectors,
    }
    with open(audit_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    return {
        "success": True,
        "package_folder": str(pkg_dir),
        "zip_path": str(zip_path),
        "zip_filename": zip_path.name,
        "filename": zip_path.name,
        "is_split_stage": is_split_stage,
        "assigned_operations": [job.operations[i].operation.operation_id for i in matched_indices],
        "files_count": len(generated_files),
        "total_files": len(generated_files),
        "gcode_files": gcode_filenames,
        "stage_vector_files": stage_vector_files,
        "checksums": checksums,
        "security_verification": (
            "Stage-isolated DXF/SVG + G54 Stock Datum Frame included (unassigned stages stripped)."
            if include_stage_vectors
            else "Verified 0 editable vector masters included."
        ),
    }


def build_owner_package(
    job: CAMJob,
    doc: VectorDocument,
    output_dir: Path,
    source_image_copy: Path | None = None,
    dialect_id: str = "mach3",
    dest_zip_path: Path | None = None,
) -> dict[str, Any]:
    """Generate complete Full Handover / Owner Master package with vectors, G-code, setup sheet, and .cncvector archive."""
    dialect = POSTPROCESSORS.get(dialect_id.lower(), POSTPROCESSORS["mach3"])
    ext = dialect.extension

    owner_folder_name = f"FULL_MASTER_HANDOVER_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    owner_dir = output_dir / owner_folder_name
    gcode_dir = owner_dir / "GCODE"
    gcode_dir.mkdir(parents=True, exist_ok=True)

    # 1. Export full SVG & DXF masters
    svg_path = owner_dir / "Master_Cross_Artwork.svg"
    export_svg_atomic(doc, svg_path)

    dxf_path = owner_dir / "Master_Cross_Artwork.dxf"
    export_dxf_atomic(doc, dxf_path)

    # 2. Export all G-code programs + setup sheet in chosen dialect
    checksums: dict[str, str] = {}
    for idx, top in enumerate(job.operations):
        op = top.operation
        gc = generate_dialect_gcode(job, dialect_id=dialect.dialect_id, single_operation_idx=idx)
        fn = f"{idx + 1:02d}_{op.operation_id}{ext}"
        gp = gcode_dir / fn
        gp.write_text(gc, encoding="utf-8")
        checksums[f"GCODE/{fn}"] = _compute_sha256(gp)

    if len(job.operations) > 1:
        comb = generate_dialect_gcode(job, dialect_id=dialect.dialect_id, single_operation_idx=None)
        cfn = f"00_ALL_OPERATIONS_COMBINED{ext}"
        cp = gcode_dir / cfn
        cp.write_text(comb, encoding="utf-8")
        checksums[f"GCODE/{cfn}"] = _compute_sha256(cp)

    full_op_prof = OperatorProfile(
        operator_id="TRUSTED_PARTNER_FULL",
        operator_name="Trusted Full Production Partner",
        machine_id="trusted_shop_router",
        assigned_operation_ids=[top.operation.operation_id for top in job.operations],
    )
    setup_txt = generate_setup_sheet_text(job, full_op_prof, checksums, dialect_ext=ext, is_split_stage=False)
    (owner_dir / "SETUP_INSTRUCTIONS.txt").write_text(setup_txt, encoding="utf-8")

    # 3. Save full CAM Job definition
    cam_json_path = owner_dir / "cam_job_specification.json"
    cam_json_path.write_text(json.dumps(job.to_dict(), indent=2), encoding="utf-8")

    # 4. Copy source image if provided and always save portable .cncvector archive
    img_arg: Path | None = None
    if source_image_copy and source_image_copy.exists():
        shutil.copy2(source_image_copy, owner_dir / source_image_copy.name)
        img_arg = source_image_copy
    try:
        from cnc_vector_studio.projects.archive import save_project_archive
        save_project_archive(owner_dir / "Master_Cross_Project.cncvector", img_arg, doc)
    except Exception:
        pass

    # 5. Zip full package (to user-chosen path if provided)
    zip_path = Path(dest_zip_path) if dest_zip_path is not None else (output_dir / f"{owner_folder_name}.zip")
    zip_path.parent.mkdir(parents=True, exist_ok=True)
    total_files = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for root_p, _, files in os.walk(owner_dir):
            for fn in files:
                fp = Path(root_p) / fn
                zf.write(fp, arcname=str(fp.relative_to(owner_dir)))
                total_files += 1

    return {
        "success": True,
        "owner_folder": str(owner_dir),
        "zip_path": str(zip_path),
        "zip_filename": zip_path.name,
        "svg_master": str(svg_path),
        "dxf_master": str(dxf_path),
        "total_files": total_files,
        "cam_spec": str(cam_json_path),
    }
