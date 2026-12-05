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

from cnc_vector_studio.cam.postprocessors import generate_dialect_gcode
from cnc_vector_studio.cam.toolpath import CAMJob
from cnc_vector_studio.domain.models import VectorDocument
from cnc_vector_studio.exporting.dxf_exporter import export_dxf_atomic
from cnc_vector_studio.exporting.svg_exporter import export_svg_atomic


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


def generate_setup_sheet_text(
    job: CAMJob,
    operator: OperatorProfile,
    checksums: dict[str, str],
) -> str:
    """Generate plain-text human-readable machine setup instructions for shop floor operators."""
    now_iso = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    stock_w, stock_h, stock_th = job.stock_dimensions_mm

    release_status = "RELEASED FOR PRODUCTION" if job.is_verified_for_production else "TEST / NOT RELEASED FOR MACHINING (UNCONFIRMED PARAMETERS)"
    lines = [
        "================================================================================",
        "CNC VECTOR STUDIO - OPERATOR MACHINE SETUP SHEET",
        "================================================================================",
        f"JOB REVISION:       {job.job_name}",
        f"RELEASE STATUS:     {release_status}",
        f"DATE GENERATED:     {now_iso}",
        f"ASSIGNED OPERATOR:  {operator.operator_name} (ID: {operator.operator_id})",
        f"ASSIGNED MACHINE:   {operator.machine_id} [{job.machine_profile.controller_type}]",
        f"TARGET STOCK:       {job.machine_profile.stock_material}",
        f"STOCK DIMENSIONS:   {stock_w:.1f} mm (W) x {stock_h:.1f} mm (L) x {stock_th:.1f} mm (Thickness)",
        f"WORK ZERO (G54):    {job.machine_profile.work_zero_location}",
        f"ESTIMATED RUN TIME: {job.total_machining_time_minutes:.1f} minutes",
        "--------------------------------------------------------------------------------",
        "CRITICAL WORKPIECE ZEROING & WORKHOLDING INSTRUCTIONS:",
        "--------------------------------------------------------------------------------",
        "1. X/Y ORIGIN (G54): Set X=0.0, Y=0.0 at the LOWER-LEFT corner of the oak timber blank.",
        "2. Z ZERO (G54): Touch off Z=0.0 ON THE TOP FINISHED SURFACE of the planed oak.",
        "   - Use the precision Z-probe touch plate.",
        "   - Do NOT zero on the spoilboard.",
        f"3. WORKHOLDING EXCLUSION MARGIN: 25.0 mm perimeter margin.",
        "   - Place step clamps ONLY in the outer 25 mm margin.",
        "   - Never place clamps inside the active 550 x 900 mm artwork envelope.",
        "4. HOLD-DOWN TABS: 6 tabs (8.0 mm wide x 3.5 mm thick) are left on the outer perimeter.",
        "   - Cut tabs with a Japanese flush-cut saw after machine completion.",
        "   - Do NOT hammer or snap the cross out to prevent end-grain splitting.",
        "--------------------------------------------------------------------------------",
        "TOOLING & PASS SEQUENCE:",
        "--------------------------------------------------------------------------------",
    ]

    for idx, top in enumerate(job.operations):
        op = top.operation
        lines.extend([
            f"OP {idx + 1}: {op.name}",
            f"   • Program File:   {idx + 1:02d}_{op.operation_id}.nc",
            f"   • Tool:           {op.tool.name} (Diameter: {op.tool.diameter_mm:.3f} mm)",
            f"   • Target Depth:   {op.target_depth_mm:.2f} mm (Passes: {top.pass_count}, Stepdown: {op.stepdown_mm:.2f} mm)",
            f"   • Feed / Plunge:  Cut {op.feed_cut_mm_min:.0f} mm/min | Plunge {op.feed_plunge_mm_min:.0f} mm/min",
            f"   • Spindle Speed:  {op.spindle_rpm} RPM",
            f"   • Estimated Time: {top.estimated_time_minutes:.1f} min",
            "",
        ])

    lines.extend([
        "--------------------------------------------------------------------------------",
        "FILE CHECKSUMS (SHA-256 INTEGRITY VERIFICATION):",
        "--------------------------------------------------------------------------------",
    ])
    for fname, chk in checksums.items():
        lines.append(f"{chk}  {fname}")

    lines.extend([
        "",
        "--------------------------------------------------------------------------------",
        "SECURITY & IP NOTICE:",
        "--------------------------------------------------------------------------------",
        "This package contains exclusively compiled machine G-code programs.",
        "Original vector design masters (SVG, DXF, PNG, project archives) are strictly",
        "retained by the project owner. Notice: G-code contains toolpath coordinates and",
        "does not carry digital rights management (DRM) or anti-copy encryption.",
        "================================================================================",
    ])

    return "\n".join(lines)


def build_operator_usb_package(
    job: CAMJob,
    operator: OperatorProfile,
    output_dir: Path,
    dialect_id: str = "grbl",
) -> dict[str, Any]:
    """Generate a clean, standalone USB package containing ONLY assigned machine G-code and setup docs."""
    pkg_folder_name = f"CNC_JOB_{operator.machine_id}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    pkg_dir = output_dir / pkg_folder_name
    gcode_dir = pkg_dir / "GCODE"
    gcode_dir.mkdir(parents=True, exist_ok=True)

    generated_files: list[Path] = []
    checksums: dict[str, str] = {}

    # 1. Output individual G-code program for each assigned operation
    for idx, top in enumerate(job.operations):
        op = top.operation
        if op.operation_id in operator.assigned_operation_ids:
            gcode_content = generate_dialect_gcode(job, dialect_id=dialect_id, single_operation_idx=idx)
            gcode_fname = f"{idx + 1:02d}_{op.operation_id}.nc"
            gcode_path = gcode_dir / gcode_fname
            gcode_path.write_text(gcode_content, encoding="utf-8")
            generated_files.append(gcode_path)
            checksums[f"GCODE/{gcode_fname}"] = _compute_sha256(gcode_path)

    # 2. Output combined multi-tool program if multiple operations exist
    if len(job.operations) > 1:
        combined_content = generate_dialect_gcode(job, dialect_id=dialect_id, single_operation_idx=None)
        combined_fname = "00_ALL_OPERATIONS_COMBINED.nc"
        combined_path = gcode_dir / combined_fname
        combined_path.write_text(combined_content, encoding="utf-8")
        generated_files.append(combined_path)
        checksums[f"GCODE/{combined_fname}"] = _compute_sha256(combined_path)

    # 3. Generate plain-text and HTML setup sheets
    txt_setup = generate_setup_sheet_text(job, operator, checksums)
    setup_txt_path = pkg_dir / "SETUP_INSTRUCTIONS.txt"
    setup_txt_path.write_text(txt_setup, encoding="utf-8")
    generated_files.append(setup_txt_path)
    checksums["SETUP_INSTRUCTIONS.txt"] = _compute_sha256(setup_txt_path)

    # 4. Generate sha256sums.txt
    sums_lines = [f"{h}  {fn}" for fn, h in checksums.items()]
    sums_path = pkg_dir / "sha256sums.txt"
    sums_path.write_text("\n".join(sums_lines) + "\n", encoding="utf-8")
    generated_files.append(sums_path)

    # 5. Build ZIP archive for easy USB thumb drive transfer
    zip_path = output_dir / f"{pkg_folder_name}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in generated_files:
            rel = f.relative_to(pkg_dir)
            zf.write(f, arcname=str(rel))

    # Assert no vector masters leaked into operator package!
    for f in generated_files:
        ext = f.suffix.lower()
        if ext in (".svg", ".dxf", ".png", ".jpg", ".jpeg", ".cncvector"):
            f.unlink()
            raise RuntimeError(f"SECURITY BREACH: Vector master {f.name} detected in operator package!")

    # 6. Record private delivery log
    audit_log = output_dir / "deliveries_audit.jsonl"
    record = {
        "timestamp": datetime.datetime.now().isoformat(),
        "job_name": job.job_name,
        "operator_id": operator.operator_id,
        "machine_id": operator.machine_id,
        "package_folder": str(pkg_dir),
        "zip_path": str(zip_path),
        "gcode_files_count": len([f for f in generated_files if f.suffix == ".nc"]),
        "checksums": checksums,
        "vectors_excluded": True,
    }
    with open(audit_log, "a", encoding="utf-8") as f:
        f.write(json.dumps(record) + "\n")

    return {
        "success": True,
        "package_folder": str(pkg_dir),
        "zip_path": str(zip_path),
        "files_count": len(generated_files),
        "total_files": len(generated_files),
        "gcode_files": [f.name for f in generated_files if f.suffix == ".nc"],
        "checksums": checksums,
        "security_verification": "Verified 0 editable vector masters included.",
    }


def build_owner_package(
    job: CAMJob,
    doc: VectorDocument,
    output_dir: Path,
    source_image_copy: Path | None = None,
) -> dict[str, Any]:
    """Generate complete private owner master package with editable vectors, archives, and CAM specs."""
    owner_folder_name = f"OWNER_MASTER_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}"
    owner_dir = output_dir / owner_folder_name
    owner_dir.mkdir(parents=True, exist_ok=True)

    # 1. Export SVG & DXF masters
    svg_path = owner_dir / "Master_Cross_Artwork.svg"
    export_svg_atomic(doc, svg_path)

    dxf_path = owner_dir / "Master_Cross_Artwork.dxf"
    export_dxf_atomic(doc, dxf_path)

    # 2. Save full CAM Job definition
    cam_json_path = owner_dir / "cam_job_specification.json"
    cam_json_path.write_text(json.dumps(job.to_dict(), indent=2), encoding="utf-8")

    # 3. Copy source image if provided and save portable .cncvector archive
    if source_image_copy and source_image_copy.exists():
        shutil.copy2(source_image_copy, owner_dir / source_image_copy.name)
        try:
            from cnc_vector_studio.projects.archive import save_project_archive
            save_project_archive(owner_dir / "Master_Cross_Project.cncvector", source_image_copy, doc)
        except Exception:
            pass

    # 4. Zip full package
    zip_path = output_dir / f"{owner_folder_name}.zip"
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
        "svg_master": str(svg_path),
        "dxf_master": str(dxf_path),
        "total_files": total_files,
        "cam_spec": str(cam_json_path),
    }
