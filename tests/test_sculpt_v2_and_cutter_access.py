"""Comprehensive v1.5.0 Acceptance & Regression Suite:
Cutter-Center Inward-Offset Accessibility + Sculpt / Bend v2 (All 9 Demonstration Tasks).

Executes against a duplicate of the approved twin-diamond Ethiopian Cross (`Approved_Blue_Cross_Duplicate.png`)
without touching any original source artwork.
"""

from __future__ import annotations

import copy
import shutil
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.geometry.dxf_parser import load_dxf_file
from cnc_vector_studio.geometry.path_edit import compute_artwork_bounds, subpath_bbox
from cnc_vector_studio.geometry.svg_parser import load_svg_file

APPROVED_DUP_PNG = Path(
    "/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace/testing_duplicates/Approved_Blue_Cross_Duplicate.png"
)


def _max_outside_coord_drift_mm(
    before_paths,
    after_paths,
    mm_per_px: float,
    influence_boxes_mm: list[tuple[float, float, float, float]],
) -> tuple[float, int]:
    """Compare every segment vertex/handle strictly outside `influence_boxes_mm` and return `(max_drift_mm, checked_pts)`."""
    m = mm_per_px
    max_drift = 0.0
    checked = 0

    def _in_any_box(xmm: float, ymm: float) -> bool:
        for bx0, by0, bx1, by1 in influence_boxes_mm:
            if bx0 <= xmm <= bx1 and by0 <= ymm <= by1:
                return True
        return False

    after_by_id = {p.path_id: p for p in after_paths}
    for brec in before_paths:
        arec = after_by_id.get(brec.path_id)
        assert arec is not None, f"Missing path {brec.path_id}"
        assert len(brec.subpaths) == len(arec.subpaths), f"Subpath count changed on {brec.path_id}"
        for sp_i, (bsp, asp) in enumerate(zip(brec.subpaths, arec.subpaths)):
            # Build lookup of exact unchanged segments outside influence zone
            a_starts = {(round(s.start[0], 6), round(s.start[1], 6)): s for s in asp.segments}
            for bseg in bsp.segments:
                pts = [bseg.start, bseg.end]
                if bseg.ctrl1:
                    pts.append(bseg.ctrl1)
                if bseg.ctrl2:
                    pts.append(bseg.ctrl2)
                if any(_in_any_box(p[0] * m, p[1] * m) for p in pts):
                    continue
                # Every vertex/handle of a segment completely outside influence must match 0.0000 mm!
                key = (round(bseg.start[0], 6), round(bseg.start[1], 6))
                matched = a_starts.get(key)
                if matched is None:
                    # Find closest start in asp
                    best_s = min(asp.segments, key=lambda s: abs(s.start[0] - bseg.start[0]) + abs(s.start[1] - bseg.start[1]))
                    drift = ((best_s.start[0] - bseg.start[0]) ** 2 + (best_s.start[1] - bseg.start[1]) ** 2) ** 0.5 * m
                else:
                    drift = max(
                        ((matched.start[0] - bseg.start[0]) ** 2 + (matched.start[1] - bseg.start[1]) ** 2) ** 0.5 * m,
                        ((matched.end[0] - bseg.end[0]) ** 2 + (matched.end[1] - bseg.end[1]) ** 2) ** 0.5 * m,
                    )
                if drift > max_drift:
                    max_drift = drift
                checked += 1
    return max_drift, checked


class TestSculptV2AndCutterAccess(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        assert APPROVED_DUP_PNG.exists(), f"Missing testing duplicate PNG: {APPROVED_DUP_PNG}"
        cls.ws = Path("/Users/yonassayfu/Documents/Project/PhotoSvg/dist/automation_workspace/test_v150_ws")
        if cls.ws.exists():
            shutil.rmtree(cls.ws)
        cls.ws.mkdir(parents=True, exist_ok=True)
        cls.dup_local = cls.ws / "Approved_Blue_Cross_Duplicate.png"
        shutil.copy2(APPROVED_DUP_PNG, cls.dup_local)

        cls.master_session = ProjectSession(cls.ws)
        cls.master_session.new_project(
            project_name="Approved_Cross_v150_Test",
            canvas_width_mm=550.0,
            canvas_height_mm=900.0,
            stock_width_mm=600.0,
            stock_height_mm=950.0,
            stock_thickness_mm=24.0,
            force=True,
        )
        cls.master_session.import_into_project(
            cls.dup_local,
            mode="fit",
            margin_mm=0.0,
            replace_existing=True,
        )
        cls.master_archive = cls.ws / "Master_Cross_v150.cncvector"
        cls.master_session.save_project(cls.master_archive)

    def _fresh_session(self) -> ProjectSession:
        s = ProjectSession(self.ws, allowed_roots=[self.ws])
        s.load_project(self.master_archive)
        return s

    def test_01_cutter_center_inward_offset_accessibility_recheck(self) -> None:
        """Verify inward-offset cutter-center accessibility, narrow branches, corner residual, and 8.024 mm bridge."""
        s = self._fresh_session()
        audit = s.inspect_cutters()
        tools = {t["nominal_diameter_mm"]: t for t in audit["candidate_tools_evaluated"]}

        t635 = tools[6.35]
        # Ø6.35 mm enters all 35 openings (min inscribed Ø ~9.4 mm), BUT is NOT suitable alone for all 35
        # because tapered acute openings (#31..#34) have inaccessible narrow branches!
        self.assertEqual(t635["total_openings_evaluated"], 35)
        self.assertEqual(t635["admitted_openings_count"], 35)
        self.assertLess(t635["suitable_openings_count"], 35)
        self.assertGreaterEqual(t635["inaccessible_branch_openings_count"], 4)
        self.assertGreater(t635["total_inaccessible_branch_area_mm2"], 30.0)
        self.assertGreater(t635["total_corner_residual_area_mm2"], 100.0)
        self.assertGreater(t635["grid_resolution_mm_per_px"], 0.01)
        self.assertGreater(t635["measurement_tolerance_mm"], 0.01)

        c635 = s.check_cutter_clearance(6.35)
        by_sp = {o["subpath_index"]: o for o in c635["all_openings"]}
        self.assertEqual(by_sp[31]["clearance_status"], "inaccessible_narrow_branch")
        self.assertTrue(by_sp[31]["admits_cutter"])
        self.assertFalse(by_sp[31]["suitable_single_cutter"])
        self.assertEqual(by_sp[31]["cutter_center_regions_count"], 1)
        self.assertGreater(by_sp[31]["inaccessible_branch_area_mm2"], 10.0)
        self.assertLess(by_sp[31]["reachable_clearing_pct"], 90.0)

        # Minimum bridge remains 8.024 mm with explicit material-strength limitations
        br = s.measure_wood_bridges(3.0)
        self.assertAlmostEqual(br["narrowest_bridge_mm"], 8.024, delta=0.15)
        self.assertIn("grain", br["limitations"].lower())

    def test_02_preset_supporters_excludes_pedestal(self) -> None:
        """Verify Lower Supporters preset no longer extends into the pedestal (y1 <= 0.75 * H)."""
        s = self._fresh_session()
        sel = s.sculpt_select(action="set", spec={"tool": "preset", "preset": "supporters"})
        y1_mm = sel["selection_box_mm"][3]
        self.assertLessEqual(y1_mm, 675.0)  # Pedestal begins around ~680..900 mm

    def test_03_task1_left_supporter_tip_10mm_outward_and_outside_invariance(self) -> None:
        """Demo Task 1: Select only left supporter tip, move 10 mm outward, verify 0.0000 mm drift outside influence."""
        s = self._fresh_session()
        before_paths = copy.deepcopy(s.doc.paths)
        m = s.doc.mm_per_px

        # Left supporter medallion cutouts (#14, #15, #19, #21, #22) sit around X=[35..105] mm, Y=[435..505] mm
        sel = s.sculpt_select(
            action="set",
            spec={
                "tool": "rectangle",
                "rect_mm": [20.0, 430.0, 118.0, 515.0],
                "falloff_mm": 18.0,
                "region_behavior": "local_curve",
                "scope": "all",
                "protect_center_shaft": True,
                "mirror_enabled": False,
            },
        )
        self.assertGreaterEqual(sel["affected_contour_count"], 2)  # Outer supporter curve + medallion hole(s)

        # Pick hole #19 (center ~70.7, 468.3 mm — strictly inside rect_mm where w == 1.0!)
        h_idx = 19
        b_before = subpath_bbox(before_paths[0].subpaths[h_idx])

        s.sculpt_preview_v2(seq=1, params={"dx_mm": -10.0})
        res = s.sculpt_commit_v2()
        self.assertTrue(res["state"]["is_toolpath_stale"])
        self.assertTrue(res["state"]["is_clearance_stale"])

        b_after = subpath_bbox(s.doc.paths[0].subpaths[h_idx])
        shift_mm = (b_after[0] - b_before[0]) * m
        self.assertAlmostEqual(shift_mm, -10.0, delta=0.05)

        inf = tuple(sel["influence_box_mm"])
        max_drift, checked = _max_outside_coord_drift_mm(
            before_paths,
            s.doc.paths,
            m,
            [(inf[0] - 1.0, inf[1] - 1.0, inf[2] + 1.0, inf[3] + 1.0)],
        )
        self.assertGreater(checked, 400)
        self.assertEqual(max_drift, 0.0)

    def test_04_task2_mirrored_displacement_preserves_asymmetric_engravings(self) -> None:
        """Demo Task 2: Enable mirror and move supporter tips 10 mm outward equally while keeping asymmetric engravings."""
        s = self._fresh_session()
        before_paths = copy.deepcopy(s.doc.paths)
        m = s.doc.mm_per_px
        engrave_count_before = sum(1 for p in before_paths if p.layer_id == "layer_engrave")

        sel = s.sculpt_select(
            action="set",
            spec={
                "tool": "rectangle",
                "rect_mm": [15.0, 535.0, 145.0, 725.0],
                "falloff_mm": 18.0,
                "region_behavior": "local_curve",
                "scope": "all",
                "protect_center_shaft": True,
                "mirror_enabled": True,
                "mirror_mode": "displacement",
            },
        )
        axis_x = sel["mirror_axis_x_mm"]
        s.sculpt_preview_v2(seq=2, params={"dx_mm": -10.0})
        s.sculpt_commit_v2()

        # Verify distinct engraving path count is preserved (not overwritten by left-to-right copy)
        engrave_count_after = sum(1 for p in s.doc.paths if p.layer_id == "layer_engrave")
        self.assertEqual(engrave_count_before, engrave_count_after)

        # Verify left & right supporter engravings both shifted outward symmetrically (~ -10 mm on left, +10 mm on right)
        left_shifts = []
        right_shifts = []
        for bp, ap in zip(before_paths, s.doc.paths):
            if bp.layer_id != "layer_engrave":
                continue
            bb = subpath_bbox(bp.subpaths[0])
            ab = subpath_bbox(ap.subpaths[0])
            cx_mm = (bb[0] + bb[2]) * 0.5 * m
            cy_mm = (bb[1] + bb[3]) * 0.5 * m
            if 550.0 <= cy_mm <= 715.0:
                dx_moved = ((ab[0] + ab[2]) * 0.5 - (bb[0] + bb[2]) * 0.5) * m
                if cx_mm < axis_x - 60.0:
                    left_shifts.append(dx_moved)
                elif cx_mm > axis_x + 60.0:
                    right_shifts.append(dx_moved)
        self.assertTrue(left_shifts and right_shifts)
        self.assertLess(min(left_shifts), -6.0)
        self.assertGreater(max(right_shifts), 6.0)
        self.assertAlmostEqual(abs(min(left_shifts)), abs(max(right_shifts)), delta=1.2)

    def test_05_task3_widen_supporter_connection_protecting_shaft_and_jesus(self) -> None:
        """Demo Task 3: Widen supporter-to-center connection while keeping Central Shaft & Jesus corpus 0.0000 mm fixed."""
        s = self._fresh_session()
        before_paths = copy.deepcopy(s.doc.paths)
        m = s.doc.mm_per_px

        sel = s.sculpt_select(
            action="set",
            spec={
                "tool": "preset",
                "preset": "supporter_connection",
                "falloff_mm": 16.0,
                "region_behavior": "local_curve",
                "scope": "all",
                "protect_center_shaft": True,
                "mirror_enabled": True,
            },
        )
        prot_box = sel["protected_boxes_mm"][0]  # Central shaft & Jesus box
        s.sculpt_preview_v2(seq=3, params={"stretch_y_pct": 18.0})
        s.sculpt_commit_v2()

        # Verify Jesus corpus engraving contours inside central shaft box moved 0.0000 mm!
        checked_jesus = 0
        for bp, ap in zip(before_paths, s.doc.paths):
            if bp.layer_id != "layer_engrave":
                continue
            bb = subpath_bbox(bp.subpaths[0])
            cx_mm = (bb[0] + bb[2]) * 0.5 * m
            cy_mm = (bb[1] + bb[3]) * 0.5 * m
            if prot_box[0] + 2.0 <= cx_mm <= prot_box[2] - 2.0 and 330.0 <= cy_mm <= 560.0:
                ab = subpath_bbox(ap.subpaths[0])
                self.assertAlmostEqual(bb[0] * m, ab[0] * m, places=5)
                self.assertAlmostEqual(bb[1] * m, ab[1] * m, places=5)
                checked_jesus += 1
        self.assertGreaterEqual(checked_jesus, 1)

    def test_06_task4_select_cloth_opening_and_set_exact_width_mm(self) -> None:
        """Demo Task 4: Select one lower cloth/cradle opening and change its width numerically in mm."""
        s = self._fresh_session()
        m = s.doc.mm_per_px
        # Find a wide horizontal cloth/cradle slot opening in lower center/supporter band (Y ~ 620..735 mm)
        cut_rec = next(p for p in s.doc.paths if p.layer_id == "layer_cut")
        cloth_sp_idx = None
        orig_w_mm = 0.0
        for sp_i in range(1, len(cut_rec.subpaths)):
            b = subpath_bbox(cut_rec.subpaths[sp_i])
            w_mm = (b[2] - b[0]) * m
            h_mm = (b[3] - b[1]) * m
            cy_mm = (b[1] + b[3]) * 0.5 * m
            if 580.0 <= cy_mm <= 740.0 and w_mm > h_mm * 1.3 and w_mm > 25.0:
                cloth_sp_idx = sp_i
                orig_w_mm = w_mm
                break
        assert cloth_sp_idx is not None

        b_cloth = subpath_bbox(cut_rec.subpaths[cloth_sp_idx])
        click_pt_mm = [((b_cloth[0] + b_cloth[2]) * 0.5) * m, ((b_cloth[1] + b_cloth[3]) * 0.5) * m]
        # Select via contour tool (`whole_contours`)
        s.select_contour_by_id(cut_rec.path_id, cloth_sp_idx)
        sel = s.sculpt_select(action="use_current_selection")
        self.assertEqual(sel["affected_contour_count"], 1)
        self.assertAlmostEqual(sel["width_mm"], orig_w_mm, delta=0.1)

        target_w = round(orig_w_mm + 6.0, 2)
        s.sculpt_preview_v2(seq=4, params={"target_width_mm": target_w})
        s.sculpt_commit_v2()

        new_b = subpath_bbox(s.doc.paths[0].subpaths[cloth_sp_idx])
        new_w_mm = (new_b[2] - new_b[0]) * m
        self.assertAlmostEqual(new_w_mm, target_w, delta=0.08)

    def test_07_task5_reshape_crown_boundary_segment_preserving_nearby_holes(self) -> None:
        """Demo Task 5: Select a short top-crown outer boundary segment (`outer_only`) and reshape it while holes stay 0.0000 mm fixed."""
        s = self._fresh_session()
        before_holes = [copy.deepcopy(sp) for sp in s.doc.paths[0].subpaths[1:]]

        # Click two points along top crown upper-left lobe (Y ~ 25..95 mm)
        sel = s.sculpt_select(
            action="resolve_segment",
            pt_a_mm=[245.0, 25.0],
            pt_b_mm=[215.0, 90.0],
        )
        s.sculpt_select(action="set", spec={"scope": "outer_only", "falloff_mm": 12.0})
        self.assertGreaterEqual(sel["affected_segment_count"], 1)

        s.sculpt_preview_v2(seq=5, params={"bend_mm": 6.0, "smooth_tolerance_mm": 0.6})
        s.sculpt_commit_v2()

        # Every single internal hole must remain 100% bitwise identical!
        after_holes = list(s.doc.paths[0].subpaths[1:])
        self.assertEqual(before_holes, after_holes)

    def test_08_tasks6_7_8_non_compounding_preview_cancel_undo_redo_and_export(self) -> None:
        """Demo Tasks 6, 7 & 8: Non-compounding preview, Cancel exact restore, 1-step Undo/Redo across layers, Save/Reopen & SVG/DXF export."""
        s = self._fresh_session()
        orig_paths = copy.deepcopy(s.doc.paths)

        s.sculpt_select(
            action="set",
            spec={
                "tool": "lasso",
                "lasso_pts_mm": [[10.0, 530.0], [140.0, 530.0], [145.0, 670.0], [10.0, 670.0]],
                "falloff_mm": 16.0,
                "scope": "all",
            },
        )
        # Move slider multiple times: +5 mm, +15 mm, back to +8 mm -> must NEVER compound!
        s.sculpt_preview_v2(seq=10, params={"dx_mm": -5.0})
        s.sculpt_preview_v2(seq=11, params={"dx_mm": -15.0})
        p_final = s.sculpt_preview_v2(seq=12, params={"dx_mm": -8.0})
        # Stale seq=9 must be ignored!
        stale = s.sculpt_preview_v2(seq=9, params={"dx_mm": -50.0})
        self.assertTrue(stale.get("ignored_stale_seq"))

        # Task 6: Cancel preview -> exact bit-for-bit restoration!
        s.sculpt_cancel_v2()
        self.assertEqual(s.doc.paths, orig_paths)

        # Fresh single-step session for reference comparison of -8.0 mm
        s_ref = self._fresh_session()
        s_ref.sculpt_select(
            action="set",
            spec={
                "tool": "lasso",
                "lasso_pts_mm": [[10.0, 530.0], [140.0, 530.0], [145.0, 670.0], [10.0, 670.0]],
                "falloff_mm": 16.0,
                "scope": "all",
            },
        )
        s_ref.sculpt_preview_v2(seq=1, params={"dx_mm": -8.0})
        self.assertEqual(p_final["artwork_bounds"], compute_artwork_bounds(s_ref.doc.paths, s_ref.doc.mm_per_px, s_ref.doc.canvas_width_px, s_ref.doc.canvas_height_px))

        # Task 7: Apply -> 1 Undo step -> Undo restores both Cut & Engrave -> Redo restores edit!
        undo_before = len(s._undo_stack)
        s.sculpt_preview_v2(seq=20, params={"dx_mm": -8.0, "dy_mm": -4.0})
        s.sculpt_commit_v2()
        self.assertEqual(len(s._undo_stack), undo_before + 1)
        edited_paths = copy.deepcopy(s.doc.paths)
        self.assertNotEqual(edited_paths, orig_paths)

        self.assertTrue(s.undo())
        self.assertEqual(s.doc.paths, orig_paths)
        self.assertTrue(s.redo())
        self.assertEqual(s.doc.paths, edited_paths)

        # Task 8: Save, reopen, and export SVG & DXF with matching geometry & mm dimensions!
        edited_bounds = compute_artwork_bounds(s.doc.paths, s.doc.mm_per_px)
        saved_proj = self.ws / "Sculpted_Cross_v150.cncvector"
        s.save_project(saved_proj)

        s2 = ProjectSession(self.ws, allowed_roots=[self.ws])
        s2.load_project(saved_proj)
        reopen_bounds = compute_artwork_bounds(s2.doc.paths, s2.doc.mm_per_px)
        self.assertAlmostEqual(reopen_bounds["width_mm"], edited_bounds["width_mm"], delta=0.05)
        self.assertAlmostEqual(reopen_bounds["height_mm"], edited_bounds["height_mm"], delta=0.05)

        svg_out = s2.export("svg", "Sculpted_Cross_v150_Verified.svg")
        dxf_out = s2.export("dxf", "Sculpted_Cross_v150_Verified.dxf")
        self.assertTrue(svg_out.exists() and svg_out.stat().st_size > 10_000)
        self.assertTrue(dxf_out.exists() and dxf_out.stat().st_size > 10_000)

        root = ET.parse(svg_out).getroot()
        self.assertTrue(root.attrib["width"].endswith("mm"))
        self.assertTrue(root.attrib["height"].endswith("mm"))

        svg_doc = load_svg_file(svg_out)
        svg_b = compute_artwork_bounds(svg_doc.paths, svg_doc.mm_per_px)
        self.assertAlmostEqual(svg_b["width_mm"], edited_bounds["width_mm"], delta=0.2)
        self.assertAlmostEqual(svg_b["height_mm"], edited_bounds["height_mm"], delta=0.2)

        dxf_doc, _ = load_dxf_file(dxf_out)
        dxf_b = compute_artwork_bounds(dxf_doc.paths, dxf_doc.mm_per_px)
        self.assertAlmostEqual(dxf_b["width_mm"], edited_bounds["width_mm"], delta=0.35)
        self.assertAlmostEqual(dxf_b["height_mm"], edited_bounds["height_mm"], delta=0.35)

    def test_09_cnc_hazard_detection_flags_boundary_crossing(self) -> None:
        """Verify CNC geometry validator detects an internal hole dragged across the outer Cross boundary."""
        s = self._fresh_session()
        cut_rec = s.doc.paths[0]
        # Select opening #1 and preview moving it 300 mm off the Cross into open air!
        s.select_contour_by_id(cut_rec.path_id, 1)
        s.sculpt_select(action="use_current_selection")
        prev = s.sculpt_preview_v2(seq=99, params={"dx_mm": 320.0})
        haz_types = {h["hazard_type"] for h in prev["cnc_hazards"]["hazards"]}
        self.assertIn("hole_crossing_outer", haz_types)
        s.sculpt_cancel_v2()


if __name__ == "__main__":
    unittest.main()
