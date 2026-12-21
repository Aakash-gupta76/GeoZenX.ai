"""Tests for SCL cloud / cloud-shadow masking (synthetic arrays only).

They check the logic, not accuracy on real imagery; no accuracy improvement is claimed.
"""

import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from cloud_mask import (  # noqa: E402
    CM_CLOUD, CM_NODATA, CM_SHADOW, CloudMaskConfig, apply_validity_mask, build_scl_masks, category_raster,
    cloud_statistics, validate_alignment,
)
from config import INVALID, NON_WATER, WATER, ProcessingConfig  # noqa: E402
from mndwi import compute_mndwi  # noqa: E402
from pipeline import _process_scene, run_analysis  # noqa: E402
from satellite_validation import SatelliteInputError  # noqa: E402
from test_core import _scene  # noqa: E402
from visualization import cloud_mask_image, cloud_masked_image  # noqa: E402


def masks_for(scl, **kw):
    return build_scl_masks(np.asarray(scl, dtype=np.uint8), CloudMaskConfig.from_processing(ProcessingConfig(**kw)))


class MaskTests(unittest.TestCase):
    def test_class_treatment_table(self):
        m = masks_for(np.arange(12).reshape(1, 12))
        self.assertEqual([i for i, v in enumerate(m.valid[0]) if not v], [0, 1, 3, 7, 8, 9, 10, 11])
        for kept in (2, 4, 5, 6):
            self.assertTrue(m.valid[0, kept])

    def test_cloud_and_shadow_categories_are_disjoint(self):
        m = masks_for([[3, 8, 9, 10, 4]])
        self.assertEqual(m.shadow[0].tolist(), [True, False, False, False, False])
        self.assertEqual(m.cloud[0].tolist(), [False, True, True, True, False])
        self.assertFalse((m.cloud & m.shadow).any())

    def test_nodata_is_not_cloud(self):
        m = masks_for([[0, 0, 9, 4]])
        self.assertEqual(int(m.cloud.sum()), 1)
        self.assertEqual(int(m.nodata.sum()), 2)
        self.assertFalse(m.valid[0, 0])
        self.assertFalse(m.other_invalid[0, 0])

    def test_unclassified_and_snow_and_dark_configurable(self):
        self.assertFalse(masks_for([[7]]).valid[0, 0])  # conservative default
        self.assertTrue(masks_for([[7]], mask_unclassified=False).valid[0, 0])
        self.assertFalse(masks_for([[11]]).valid[0, 0])
        self.assertTrue(masks_for([[11]], mask_snow_ice=False).valid[0, 0])
        self.assertTrue(masks_for([[2]]).valid[0, 0])
        self.assertFalse(masks_for([[2]], mask_dark_area=True).valid[0, 0])

    def test_validity_applied_to_both_bands_and_shape_kept(self):
        green = np.full((1, 4), 0.2, np.float32)
        swir = np.full((1, 4), 0.1, np.float32)
        g, s = apply_validity_mask(green, swir, np.array([[True, False, True, False]]))
        self.assertEqual(g.shape, green.shape)
        self.assertTrue(np.isnan(g[0, [1, 3]]).all() and np.isnan(s[0, [1, 3]]).all())
        self.assertTrue((g[0, [0, 2]] == 0.2).all() and np.allclose(s[0, [0, 2]], 0.1))
        self.assertFalse(np.isnan(green).any())  # inputs untouched

    def test_alignment_mismatch_raises(self):
        with self.assertRaises(SatelliteInputError):
            validate_alignment(np.zeros((2, 2)), np.zeros((2, 2)), np.zeros((3, 3)))

    def test_statistics(self):
        scl = np.array([[0, 0, 0, 0, 4, 4, 6, 6, 8, 9], [3, 3, 7, 1, 4, 4, 4, 4, 4, 10]], dtype=np.uint8)
        st = cloud_statistics(masks_for(scl))
        self.assertEqual((st["totalPixels"], st["noDataPixels"], st["studyAreaPixels"]), (20, 4, 16))
        self.assertEqual((st["cloudPixels"], st["cloudShadowPixels"], st["otherInvalidPixels"]), (3, 2, 2))
        self.assertEqual(st["validPixels"], 9)
        self.assertAlmostEqual(st["cloudAndShadowCoveragePercent"], 100 * 5 / 16)
        self.assertAlmostEqual(st["validCoveragePercent"], 100 * 9 / 16)

    def test_all_nodata_has_no_percentages(self):
        st = cloud_statistics(masks_for(np.zeros((2, 2))))
        self.assertIsNone(st["validCoveragePercent"])

    def test_category_raster_codes(self):
        r = category_raster(masks_for([[0, 8, 3, 4]]))[0]
        self.assertEqual(r.tolist(), [CM_NODATA, CM_CLOUD, CM_SHADOW, 0])


class IntegrationTests(unittest.TestCase):
    def test_water_class_preserved_and_mndwi_only_on_valid(self):
        green = np.full((1, 4), 0.2, np.float32)
        swir = np.full((1, 4), 0.05, np.float32)  # MNDWI 0.6 everywhere
        scene = _scene("after", green, swir, np.array([[6, 9, 3, 4]], np.uint8), "2024-09-01")
        mndwi, valid, breakdown, _, _ = _process_scene(scene, ProcessingConfig())
        self.assertEqual(valid[0].tolist(), [True, False, False, True])
        self.assertAlmostEqual(float(mndwi[0, 0]), 0.6, places=5)  # SCL water class kept
        self.assertTrue(np.isnan(mndwi[0, 1]) and np.isnan(mndwi[0, 2]))
        self.assertEqual(breakdown["sclMasked"], 2)

    def test_masked_mndwi_equals_unmasked_on_valid_pixels(self):
        rng = np.random.default_rng(1)
        green = rng.uniform(0.02, 0.4, (8, 8)).astype(np.float32)
        swir = rng.uniform(0.02, 0.4, (8, 8)).astype(np.float32)
        scl = np.full((8, 8), 4, np.uint8)
        scl[:3] = 9
        scene = _scene("x", green, swir, scl, "2024-09-01")
        mndwi, valid, *_ = _process_scene(scene, ProcessingConfig())
        ref, _ = compute_mndwi(green, swir)
        np.testing.assert_allclose(mndwi[valid], ref[valid])
        self.assertTrue(np.isnan(mndwi[~valid]).all())

    def test_cloud_pixels_stay_nodata_not_nonwater(self):
        size = 10
        green = np.full((size, size), 0.2, np.float32)
        swir = np.full((size, size), 0.05, np.float32)
        scl = np.full((size, size), 4, np.uint8)
        scl[:2] = 9  # 20% cloud, below the 50% limit
        before = _scene("before", green, swir, np.full((size, size), 4, np.uint8), "2024-06-01")
        after = _scene("after", green, swir, scl, "2024-09-01")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            result = run_analysis(before, after, ProcessingConfig(), "AOI", out)
            sc = result["scenes"]["after"]
            self.assertEqual(sc["stats"]["invalidPixels"], 20)
            self.assertEqual(sc["stats"]["nonWaterPixels"], 0)
            self.assertAlmostEqual(sc["cloudStats"]["cloudCoveragePercent"], 20.0)
            self.assertAlmostEqual(sc["cloudStats"]["validCoveragePercent"], 80.0)
            for name in ("after_cloud_mask", "after_cloud_masked", "before_cloud_mask", "after_mask", "after_mndwi"):
                self.assertTrue((out / result["files"][name]).exists(), name)
            self.assertIn("cloudMask", result)

    def test_heavy_cloud_warns_and_withholds(self):
        size = 10
        green = np.full((size, size), 0.2, np.float32)
        swir = np.full((size, size), 0.05, np.float32)
        scl = np.full((size, size), 9, np.uint8)
        scl[0, :2] = 4  # 2% clear
        before = _scene("before", green, swir, np.full((size, size), 4, np.uint8), "2024-06-01")
        after = _scene("after", green, swir, scl, "2024-09-01")
        with tempfile.TemporaryDirectory() as tmp:
            result = run_analysis(before, after, ProcessingConfig(), "AOI", Path(tmp))
            sc = result["scenes"]["after"]
            self.assertEqual(sc["status"], "insufficient_valid_data")
            self.assertIsNone(sc["stats"]["waterAreaKm2"])
            self.assertTrue(any("clear after cloud/shadow masking" in w for w in sc["warnings"]))
            self.assertEqual(result["comparison"]["status"], "insufficient_valid_data")
            self.assertIsNone(result["comparison"]["waterGainedKm2"])

    def test_visual_outputs(self):
        m = masks_for([[9, 3, 4, 0, 7]])
        img = cloud_mask_image(m)
        self.assertEqual(img[0, 0].tolist(), [255, 255, 255, 255])  # cloud white
        self.assertEqual(img[0, 1, 3], 255)  # shadow opaque, distinct from cloud
        self.assertNotEqual(img[0, 1, :3].tolist(), img[0, 0, :3].tolist())
        self.assertEqual(img[0, 2, 3], 0)  # clear -> transparent
        self.assertEqual(img[0, 3, 3], 0)  # NoData -> transparent
        bg = np.full((1, 5, 3), 100, np.uint8)
        masked = cloud_masked_image(bg, m.valid)
        self.assertEqual(masked[0, :, 3].tolist(), [0, 0, 255, 0, 0])


if __name__ == "__main__":
    unittest.main()
