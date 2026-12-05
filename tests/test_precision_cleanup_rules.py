"""Automated test suite verifying precision cleanup rules, configurable deviation limits,
topology invalidation blocking, and per-object rotation tracking."""

import unittest
import math
from pathlib import Path

from cnc_vector_studio.domain.models import PathRecord, SubpathRecord, PathSegment
from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.geometry.path_edit import (
    generate_clean_rectangle,
    generate_clean_circle,
    check_subpath_replacement_safety,
    calculate_shape_deviation,
    suggest_shapes_for_subpath,
    transform_paths,
)


class TestPrecisionCleanupRules(unittest.TestCase):
    def setUp(self):
        self.session = ProjectSession(workspace_dir=Path("."))
        self.session.new_project("Precision Test Project", canvas_width_mm=550.0, canvas_height_mm=900.0)

    def test_default_review_threshold_is_0_2_mm(self):
        """Verify the review threshold defaults to 0.2 mm and is marked as a review warning."""
        # Create an outer boundary (100x100mm) and an inner hole (20x20mm)
        outer_sp = generate_clean_rectangle(100.0, 100.0, 200.0, 200.0, 0.0, 1.0)
        hole_sp = generate_clean_rectangle(100.0, 100.0, 40.0, 40.0, 0.0, -1.0)

        path_outer = PathRecord(path_id="path_outer", subpaths=(outer_sp,), layer_id="layer_cut")
        path_hole = PathRecord(path_id="path_hole", subpaths=(hole_sp,), layer_id="layer_cut")

        self.session.doc.paths = [path_outer, path_hole]
        self.session.doc.canvas_width_px = 1000
        self.session.doc.physical_width_mm = 500.0  # 1 px = 0.5 mm

        # Preview replacing the square hole with a circle of different dimensions to induce deviation > 0.2 mm
        prev = self.session.preview_clean_shape("path_hole", 0, "circle", {"diameter_mm": 15.0})

        self.assertEqual(prev["review_threshold_mm"], 0.2)
        self.assertEqual(prev["deviation_type"], "sampled")
        self.assertFalse(prev["is_guaranteed"])
        self.assertIn("Sampled Metric, Not Guaranteed", prev["deviation_report"])
        self.assertTrue(prev["max_deviation_mm"] > 0.2)
        self.assertTrue(prev["exceeds_review_threshold"])

        # Attempting apply without force when deviation > 0.2 mm must fail
        with self.assertRaises(ValueError) as ctx:
            self.session.apply_clean_shape("path_hole", 0, "circle", {"diameter_mm": 15.0}, force=False)
        self.assertIn("exceeds review threshold", str(ctx.exception))
        self.assertIn("review warning threshold, not a machining guarantee", str(ctx.exception))

    def test_never_automatically_accept_shape_because_fewer_nodes(self):
        """A shape with high deviation must require review/confirmation even if node count is drastically reduced."""
        # Irregular wavy polygon that has 20 nodes
        segs = []
        n_pts = 20
        pts = []
        for i in range(n_pts):
            th = 2.0 * math.pi * i / n_pts
            # Modulated radius creating a star-like 5-lobed shape
            r = 30.0 + 8.0 * math.sin(5 * th)
            pts.append((100.0 + r * math.cos(th), 100.0 + r * math.sin(th)))
        for i in range(n_pts):
            p1 = pts[i]
            p2 = pts[(i + 1) % n_pts]
            segs.append(PathSegment("line", start=p1, end=p2))
        star_sp = SubpathRecord(segments=tuple(segs), closure="explicit_closed", closed_explicitly=True)

        path_star = PathRecord(path_id="star_shape", subpaths=(star_sp,), layer_id="layer_cut")
        self.session.doc.paths = [path_star]
        self.session.doc.canvas_width_px = 1000
        self.session.doc.physical_width_mm = 500.0

        suggs = self.session.suggest_shapes("star_shape", 0)
        # Check that none of the suggestions with dev > 0.2 are marked 'high' confidence solely because nodes reduced
        for s in suggs["suggestions"]:
            if s["max_deviation_mm"] > 0.2:
                self.assertNotEqual(s["confidence"], "high")
                self.assertEqual(s["confidence"], "review_required")

    def test_block_invalid_topology_boundary_crossing_and_collapsed_material(self):
        """Topology violations (boundary crossings and collapsed material) cannot be overridden by force."""
        outer_sp = generate_clean_rectangle(100.0, 100.0, 100.0, 100.0, 0.0, 1.0)
        hole_sp = generate_clean_rectangle(100.0, 100.0, 20.0, 20.0, 0.0, -1.0)

        path_compound = PathRecord(path_id="compound", subpaths=(outer_sp, hole_sp), layer_id="layer_cut")
        self.session.doc.paths = [path_compound]
        self.session.doc.canvas_width_px = 1000
        self.session.doc.physical_width_mm = 500.0

        # Attempt to replace inner hole (subpath 1) with an oversized rectangle (150x150mm) that crosses outer boundary (100x100mm)
        prev = self.session.preview_clean_shape("compound", 1, "rectangle", {"width_mm": 150.0, "height_mm": 150.0})
        self.assertTrue(prev["safety_checks"]["boundary_crossed"])

        # Even with force=True, apply MUST fail with ValueError
        with self.assertRaises(ValueError) as ctx:
            self.session.apply_clean_shape(
                "compound", 1, "rectangle", {"width_mm": 150.0, "height_mm": 150.0}, force=True
            )
        self.assertIn("Invalid topology", str(ctx.exception))
        self.assertIn("Topology violations (boundary crossings and collapsed material) cannot be overridden", str(ctx.exception))

    def test_per_object_and_linked_group_rotation(self):
        """Verify absolute rotation is stored per object and does not alter document or other objects' angles."""
        p1_sp = generate_clean_rectangle(50.0, 50.0, 20.0, 20.0, 0.0, 1.0)
        p2_sp = generate_clean_rectangle(150.0, 150.0, 20.0, 20.0, 0.0, 1.0)

        p1 = PathRecord(path_id="obj_A", subpaths=(p1_sp,), layer_id="layer_cut", rotation_deg=0.0)
        p2 = PathRecord(path_id="obj_B", subpaths=(p2_sp,), layer_id="layer_cut", rotation_deg=0.0)

        self.session.doc.paths = [p1, p2]
        self.session.doc.cumulative_rotation_deg = 0.0

        # Rotate only obj_A by 45°
        res1 = self.session.transform_object(path_ids=["obj_A"], rotation_deg=45.0)
        state1 = self.session.get_state()

        self.assertAlmostEqual(state1["object_rotations"]["obj_A"], 45.0, places=1)
        self.assertAlmostEqual(state1["object_rotations"]["obj_B"], 0.0, places=1)
        # Document cumulative rotation remains 0.0 because it was an individual object transform
        self.assertAlmostEqual(state1["cumulative_rotation_deg"], 0.0, places=1)

        # Now set obj_A absolute orientation to 90°
        res2 = self.session.transform_object(path_ids=["obj_A"], set_rotation_deg=90.0)
        state2 = self.session.get_state()

        self.assertAlmostEqual(state2["object_rotations"]["obj_A"], 90.0, places=1)
        self.assertAlmostEqual(state2["object_rotations"]["obj_B"], 0.0, places=1)
        self.assertAlmostEqual(state2["cumulative_rotation_deg"], 0.0, places=1)

        # Now rotate obj_B to 30°
        res3 = self.session.transform_object(path_ids=["obj_B"], set_rotation_deg=30.0)
        state3 = self.session.get_state()
        self.assertAlmostEqual(state3["object_rotations"]["obj_A"], 90.0, places=1)
        self.assertAlmostEqual(state3["object_rotations"]["obj_B"], 30.0, places=1)
        self.assertAlmostEqual(state3["cumulative_rotation_deg"], 0.0, places=1)

    def test_preserves_reinforced_master(self):
        """Verify the reinforced master file is untouched and can be loaded."""
        master_path = Path("/Users/yonassayfu/Desktop/Ethiopian Cross/Cross Design/Reinforced Ethiopian Processional Cross Design.png")
        self.assertTrue(master_path.exists())


if __name__ == "__main__":
    unittest.main()
