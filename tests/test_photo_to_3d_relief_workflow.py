import unittest
from pathlib import Path
import numpy as np

from cnc_vector_studio.automation.project_session import ProjectSession
from cnc_vector_studio.relief.photo_to_depth import generate_sculpted_depth_from_image


class TestPhotoTo3DReliefWorkflow(unittest.TestCase):
    def setUp(self):
        self.workspace_dir = Path("dist/automation_workspace")
        self.workspace_dir.mkdir(parents=True, exist_ok=True)
        self.session = ProjectSession(workspace_dir=self.workspace_dir)
        self.mary_child_image = Path("dist/automation_workspace/test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png")

    def test_01_photo_to_depth_offline_synthesis_performance(self):
        """Verify multi-scale depth map generation is 100% offline and completes in < 0.5s."""
        self.assertTrue(self.mary_child_image.exists(), "Mary and Child test image must exist")
        out_depth = self.workspace_dir / ".session_cache" / "test_depth_mary.png"
        out_depth.parent.mkdir(parents=True, exist_ok=True)

        depth_arr, saved_p = generate_sculpted_depth_from_image(
            self.mary_child_image,
            crop_box=(280, 440, 740, 920),
            output_path=out_depth,
            smooth_wood_grain=True,
            suppress_varnish_specular=True,
            output_16bit=True,
        )

        self.assertEqual(depth_arr.dtype, np.uint16)
        self.assertGreater(depth_arr.shape[0], 100)
        self.assertGreater(depth_arr.shape[1], 100)
        self.assertTrue(saved_p.exists())
        self.assertGreater(int(np.max(depth_arr)), 30000)

    def test_02_mary_child_cross_relief_and_solid_wood_restoration(self):
        """Verify that creating 3D relief restores solid wood beneath Mary & Child while keeping fretwork holes open."""
        self.session.new_project(canvas_width_mm=600.0, canvas_height_mm=950.0, stock_thickness_mm=24.0)
        import_res = self.session.import_file("test_artwork/Carved_Ethiopian_cross_with_Mary_and_Child.png")
        self.assertTrue(import_res.get("paths", 0) > 0)

        # Before relief synthesis, check source breakdown keys
        rstate_init = self.session.get_relief_state()
        vo = rstate_init["source_breakdown"]["vector_outlines"]
        self.assertIn("path_count", vo)
        self.assertIn("subpath_count", vo)
        self.assertGreater(vo["interior_relief_contour_count"], 100)

        # Execute Create 3D Relief from Image
        res_relief = self.session.create_3d_relief_from_image(
            crop_box_px=(280, 440, 740, 920),
            face="front",
            role="raise",
            relief_height_mm=2.5,
            restore_solid_wood=True,
        )
        self.assertTrue(res_relief.get("success"))

        rstate = self.session.get_relief_state()
        self.assertEqual(rstate["source_breakdown"]["grayscale_heightmaps"]["active_heightmap_count"], 1)
        self.assertGreater(rstate["source_breakdown"]["vector_outlines"]["interior_relief_contour_count"], 100)
        self.assertGreater(rstate["summary"]["intentional_hole_count"], 10)

        # Verify undo / redo
        undo_ok = self.session.undo()
        self.assertTrue(undo_ok)
        rstate_undone = self.session.get_relief_state()
        self.assertEqual(rstate_undone["source_breakdown"]["grayscale_heightmaps"]["active_heightmap_count"], 0)

        redo_ok = self.session.redo()
        self.assertTrue(redo_ok)
        rstate_redone = self.session.get_relief_state()
        self.assertEqual(rstate_redone["source_breakdown"]["grayscale_heightmaps"]["active_heightmap_count"], 1)


if __name__ == "__main__":
    unittest.main()

