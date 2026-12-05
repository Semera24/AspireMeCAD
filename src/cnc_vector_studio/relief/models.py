"""Data schema for two-sided metric CNC relief modeling, sculpted ornaments, and portrait slots.

All physical dimensions are strictly in millimetres (mm).
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Literal


ReliefFace = Literal["front", "back"]
ReliefRole = Literal["raise", "recess", "engrave", "reference"]
ReliefSourceType = Literal[
    "closed_vector",
    "curve_stroke",
    "heightmap_16bit",
    "imported_stl",
    "hand_sculpt",
    "reference_image",
]
ReliefProfileKind = Literal[
    "flat",
    "dome",
    "bevel",
    "round_shape",
    "trough_u",
    "nail_head_shaft",
    "feather_plumes",
    "groove_round",
    "groove_v",
    "ridge",
    "heightmap",
    "sculpt_delta",
    "mesh",
    "none",
]
ReliefCombineMode = Literal["add", "subtract", "merge_high", "merge_low", "replace"]
ConstructionMode = Literal["single_blank", "applied_relief"]
FlipAxisMode = Literal["x_center", "y_center"]
HandleConstructionMode = Literal["flat_body_profile", "separate_turned_grip"]
OriginMode = Literal["part_lower_left_z0_back", "part_center_z_mid", "canvas_g54_lower_left"]
MeshQualityMode = Literal["adaptive_detail", "uniform"]


@dataclass
class PartScaleDecision:
    """Records how finished-part dimensions were resolved from the master profile."""

    mode: Literal[
        "native_unconfirmed",
        "preserve_proportions_fit_550x900",
        "preserve_proportions_height_900",
        "exact_550x900",
        "custom_dimensions",
    ] = "native_unconfirmed"
    source_master_name: str = ""
    source_revision: str = "R01"
    native_width_mm: float = 0.0
    native_height_mm: float = 0.0
    finished_width_mm: float = 0.0
    finished_height_mm: float = 0.0
    applied_scale_x: float = 1.0
    applied_scale_y: float = 1.0
    confirmed_by_user: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> PartScaleDecision:
        if not isinstance(data, dict):
            return cls()
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        clean = {k: v for k, v in data.items() if k in allowed}
        return cls(**clean)


@dataclass
class PortraitSlotSpec:
    """Milestone 3 Front/Back Portrait Relief Asset Slot (separating 2D reference image from 3D sculpted asset)."""

    face: ReliefFace = "front"
    title: str = ""
    reference_image_path: str = ""
    sculpted_asset_path: str = ""
    fit_box_cad_mm: dict[str, float] = field(
        default_factory=lambda: {"x0_mm": 175.0, "y0_mm": 450.0, "x1_mm": 375.0, "y1_mm": 660.0}
    )
    lock_aspect: bool = True
    z_scale_mm: float = 2.0
    zero_level: float = 0.0
    clip_to_solid_wood: bool = True
    enabled: bool = False
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None, default_face: ReliefFace = "front") -> PortraitSlotSpec:
        if not isinstance(data, dict):
            return cls(face=default_face)
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        clean = {k: v for k, v in data.items() if k in allowed}
        if "face" not in clean:
            clean["face"] = default_face
        if isinstance(clean.get("fit_box_cad_mm"), dict):
            fb = {"x0_mm": 175.0, "y0_mm": 450.0, "x1_mm": 375.0, "y1_mm": 660.0}
            for k in fb:
                if k in clean["fit_box_cad_mm"]:
                    fb[k] = float(clean["fit_box_cad_mm"][k])
            clean["fit_box_cad_mm"] = fb
        return cls(**clean)


@dataclass
class ReliefComponent:
    """Editable 3D relief component on either the Front or Back face of the cross."""

    component_id: str
    name: str
    face: ReliefFace = "front"
    role: ReliefRole = "raise"
    source_type: ReliefSourceType = "closed_vector"
    contour_refs: list[dict[str, Any]] = field(default_factory=list)
    mask_refs: list[dict[str, Any]] = field(default_factory=list)
    asset_path: str = ""
    archive_asset_entry: str = ""
    fit_box_part_mm: dict[str, float] | None = None
    region_polygon_mm: list[list[float]] = field(default_factory=list)
    is_test_placeholder: bool = False
    is_provisional_depth: bool = True
    ornament_group: str = ""
    xy_transform_mm: dict[str, float] = field(
        default_factory=lambda: {
            "dx_mm": 0.0,
            "dy_mm": 0.0,
            "scale_x": 1.0,
            "scale_y": 1.0,
            "rotation_deg": 0.0,
        }
    )
    profile_kind: ReliefProfileKind = "dome"
    stroke_width_mm: float = 2.0
    bevel_angle_deg: float = 45.0
    base_elevation_mm: float = 0.0
    relief_height_mm: float = 2.0
    shaft_height_ratio: float = 0.68
    ridge_height_mm: float = 0.85
    height_limit_mm: float | None = None
    zero_level: float = 0.0
    black_level: float = 0.0
    white_level: float = 1.0
    invert: bool = False
    smooth_mm: float = 0.20
    combine_mode: ReliefCombineMode = "merge_high"
    visible: bool = True
    level_id: str = ""
    shape_params: dict[str, Any] = field(default_factory=dict)
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ReliefComponent:
        allowed = {f.name for f in cls.__dataclass_fields__.values()}
        clean = {k: v for k, v in data.items() if k in allowed}
        if "contour_refs" in clean and isinstance(clean["contour_refs"], list):
            clean["contour_refs"] = [
                {"path_id": str(r.get("path_id", "")), "subpath_index": int(r.get("subpath_index", 0))}
                for r in clean["contour_refs"]
                if isinstance(r, dict)
            ]
        if "mask_refs" in clean and isinstance(clean["mask_refs"], list):
            clean["mask_refs"] = [
                {"path_id": str(r.get("path_id", "")), "subpath_index": int(r.get("subpath_index", 0))}
                for r in clean["mask_refs"]
                if isinstance(r, dict)
            ]
        default_tf = {"dx_mm": 0.0, "dy_mm": 0.0, "scale_x": 1.0, "scale_y": 1.0, "rotation_deg": 0.0}
        if isinstance(clean.get("xy_transform_mm"), dict):
            merged_tf = dict(default_tf)
            for k in default_tf:
                if k in clean["xy_transform_mm"]:
                    merged_tf[k] = float(clean["xy_transform_mm"][k])
            clean["xy_transform_mm"] = merged_tf
        else:
            clean["xy_transform_mm"] = default_tf
        if clean.get("height_limit_mm") is not None:
            clean["height_limit_mm"] = float(clean["height_limit_mm"])
        if isinstance(clean.get("fit_box_part_mm"), dict):
            fb_raw = clean["fit_box_part_mm"]
            clean["fit_box_part_mm"] = {
                "center_x_mm": float(fb_raw.get("center_x_mm", fb_raw.get("x_center_mm", 0.0))),
                "center_y_mm": float(fb_raw.get("center_y_mm", fb_raw.get("y_center_mm", 0.0))),
                "width_mm": float(fb_raw.get("width_mm", 0.0)),
                "height_mm": float(fb_raw.get("height_mm", 0.0)),
                "lock_aspect": float(1.0 if fb_raw.get("lock_aspect", True) else 0.0),
            }
        else:
            clean["fit_box_part_mm"] = None
        return cls(**clean)


@dataclass
class ReliefModelSpec:
    """Complete two-sided relief model specification persisted inside `.cncvector`."""

    schema_version: int = 2
    review_stage_label: str = ""
    stock_thickness_mm: float = 24.0
    stock_thickness_is_provisional: bool = True
    construction_mode: ConstructionMode = "single_blank"
    front_field_recess_mm: float = 0.0
    front_field_recess_is_provisional: bool = True
    back_field_recess_mm: float = 0.0
    min_web_warning_mm: float = 4.0
    flip_axis: FlipAxisMode = "x_center"
    include_asymmetric_registration_mark: bool = False
    handle_construction: HandleConstructionMode = "flat_body_profile"
    mesh_quality_mode: MeshQualityMode = "adaptive_detail"
    mesh_resolution_mm: float = 1.0
    fine_feature_resolution_mm: float = 0.25
    coarse_field_resolution_mm: float = 1.0
    origin_mode: OriginMode = "part_lower_left_z0_back"
    section_line_mm: dict[str, float] = field(
        default_factory=lambda: {"x0_mm": 0.0, "y0_mm": 450.0, "x1_mm": 550.0, "y1_mm": 450.0}
    )
    front_portrait_slot: PortraitSlotSpec = field(
        default_factory=lambda: PortraitSlotSpec(
            face="front",
            title="Front Relief Region",
            fit_box_cad_mm={},
            notes="",
        )
    )
    back_portrait_slot: PortraitSlotSpec = field(
        default_factory=lambda: PortraitSlotSpec(
            face="back",
            title="Back Relief Region",
            fit_box_cad_mm={},
            notes="",
        )
    )
    components: list[ReliefComponent] = field(default_factory=list)
    protected_regions: list[dict[str, Any]] = field(default_factory=list)
    front_depth_controls: dict[str, float] = field(
        default_factory=lambda: {
            "overall_form": 1.0,
            "fine_detail": 1.0,
            "midtone_gamma": 1.0,
            "smooth_strength": 0.0,
            "base_level_mm": 0.0,
        }
    )
    back_depth_controls: dict[str, float] = field(
        default_factory=lambda: {
            "overall_form": 1.0,
            "fine_detail": 1.0,
            "midtone_gamma": 1.0,
            "smooth_strength": 0.0,
            "base_level_mm": 0.0,
        }
    )
    # Physical 3D centerline engraving grooves carved directly into the STL surface
    carve_centerlines_in_stl: bool = True
    centerline_groove_width_mm: float = 2.0
    centerline_groove_depth_mm: float = 0.8
    engraved_grooves: list[dict[str, Any]] = field(default_factory=list)
    # Finished-part size lock (catches height/scale drift before operator handoff)
    approved_finished_width_mm: float | None = None
    approved_finished_height_mm: float | None = None
    approved_size_locked: bool = False

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["front_portrait_slot"] = self.front_portrait_slot.to_dict()
        d["back_portrait_slot"] = self.back_portrait_slot.to_dict()
        d["components"] = [c.to_dict() for c in self.components]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> ReliefModelSpec:
        if not isinstance(data, dict):
            return cls()
        skip = {"components", "front_portrait_slot", "back_portrait_slot"}
        allowed = {f.name for f in cls.__dataclass_fields__.values() if f.name not in skip}
        clean = {k: v for k, v in data.items() if k in allowed}
        raw_comps = data.get("components", [])
        comps = [ReliefComponent.from_dict(c) for c in raw_comps if isinstance(c, dict)]
        fps = PortraitSlotSpec.from_dict(data.get("front_portrait_slot"), default_face="front")
        bps = PortraitSlotSpec.from_dict(data.get("back_portrait_slot"), default_face="back")
        return cls(**clean, front_portrait_slot=fps, back_portrait_slot=bps, components=comps)
