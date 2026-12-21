"""Core tests (numpy + Pillow only). Run from ai-service/water-detection:

    ..\\.venv\\Scripts\\python.exe -m unittest discover -s tests -v

These use synthetic arrays with hand-computed expectations. They verify the code does what
the methodology says; they say nothing about accuracy on real Sentinel-2 scenes.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from comparison import (  # noqa: E402
    CHG_INVALID, CHG_PERSISTENT_WATER, CHG_WATER_GAINED, CHG_WATER_LOST, change_categories, compare_masks,
)
from config import INVALID, NON_WATER, WATER, ProcessingConfig  # noqa: E402
from image_preprocessing import Grid, Scene, block_mean_2x, dn_to_reflectance, scl_invalid_mask  # noqa: E402
from mndwi import compute_mndwi  # noqa: E402
from pipeline import rethreshold, run_analysis  # noqa: E402
from satellite_validation import (  # noqa: E402
    SatelliteInputError, check_resolution, parse_acquisition_date, resolve_boa_offset,
    validate_raster_info, validate_threshold,
)
from threshold_validation import accuracy_against_reference, otsu_threshold, threshold_sweep  # noqa: E402
from visualization import NON_WATER_RGB, WATER_RGB, mask_image, overlay_image  # noqa: E402
from water_mask import classify_water, mask_statistics  # noqa: E402


class MndwiTests(unittest.TestCase):
    def test_formula_known_values(self):
        green = np.array([[0.30, 0.10, 0.20]], dtype=np.float32)
        swir = np.array([[0.10, 0.30, 0.20]], dtype=np.float32)
        mndwi, ok = compute_mndwi(green, swir)
        np.testing.assert_allclose(mndwi, [[0.5, -0.5, 0.0]], atol=1e-6)
        self.assertTrue(ok.all())

    def test_division_by_zero_is_invalid_not_water_or_land(self):
        mndwi, ok = compute_mndwi(np.array([[0.0, 0.2]]), np.array([[0.0, 0.1]]))
        self.assertTrue(np.isnan(mndwi[0, 0]))
        self.assertFalse(ok[0, 0])
        self.assertTrue(ok[0, 1])

    def test_nan_and_nonphysical_values_are_invalid(self):
        green = np.array([[np.nan, 0.01, 0.2]])
        swir = np.array([[0.1, -0.005, 0.1]])  # second pixel: ratio 3.0 -> outside [-1, 1]
        mndwi, ok = compute_mndwi(green, swir)
        self.assertEqual(ok.tolist(), [[False, False, True]])
        self.assertTrue(np.isnan(mndwi[0, :2]).all())

    def test_values_stay_within_range_and_are_not_rescaled(self):
        rng = np.random.default_rng(0)
        green, swir = rng.uniform(0.001, 0.6, (50, 50)), rng.uniform(0.001, 0.6, (50, 50))
        mndwi, ok = compute_mndwi(green, swir)
        self.assertTrue(ok.all())
        self.assertLessEqual(float(np.abs(mndwi).max()), 1.0)
        np.testing.assert_allclose(mndwi, (green - swir) / (green + swir), atol=1e-5)

    def test_shape_mismatch_raises(self):
        with self.assertRaises(ValueError):
            compute_mndwi(np.zeros((2, 2)), np.zeros((3, 3)))


class MaskTests(unittest.TestCase):
    def test_threshold_rule_inclusive_and_configurable(self):
        mndwi = np.array([[-0.2, 0.0, 0.2, 0.6]], dtype=np.float32)
        self.assertEqual(classify_water(mndwi, 0.0).tolist(), [[NON_WATER, WATER, WATER, WATER]])
        self.assertEqual(classify_water(mndwi, 0.3).tolist(), [[NON_WATER, NON_WATER, NON_WATER, WATER]])
        self.assertEqual(classify_water(mndwi, -0.5).tolist(), [[WATER] * 4])

    def test_three_states_invalid_never_becomes_nonwater(self):
        mndwi = np.array([[0.5, -0.5, 0.5, np.nan]], dtype=np.float32)
        valid = np.array([[True, True, False, True]])
        mask = classify_water(mndwi, 0.0, valid)
        self.assertEqual(mask.tolist(), [[WATER, NON_WATER, INVALID, INVALID]])

    def test_statistics_separate_valid_and_invalid(self):
        mask = np.array([[WATER, NON_WATER, INVALID, INVALID]], dtype=np.uint8)
        stats = mask_statistics(mask, pixel_area_m2=400.0)
        self.assertEqual((stats["validPixels"], stats["invalidPixels"]), (2, 2))
        self.assertAlmostEqual(stats["waterFractionOfValid"], 0.5)
        self.assertAlmostEqual(stats["waterAreaKm2"], 400.0 / 1e6)

    def test_all_invalid_has_no_water_fraction(self):
        stats = mask_statistics(np.full((2, 2), INVALID, np.uint8), 400.0)
        self.assertIsNone(stats["waterFractionOfValid"])


class PreprocessingTests(unittest.TestCase):
    def test_reflectance_scaling_offset_and_nodata(self):
        dn = np.array([[0, 1000, 2000, 11000]], dtype=np.uint16)
        np.testing.assert_allclose(dn_to_reflectance(dn, 10000, 0)[0, 1:], [0.1, 0.2, 1.1], atol=1e-6)
        refl = dn_to_reflectance(dn, 10000, -1000)
        self.assertTrue(np.isnan(refl[0, 0]))  # DN 0 is NoData, not reflectance
        np.testing.assert_allclose(refl[0, 1:], [0.0, 0.1, 1.0], atol=1e-6)

    def test_block_mean_2x_and_nan_propagation(self):
        fine = np.array([[1, 3, 5, 7], [1, 3, 5, np.nan]], dtype=np.float32)
        out = block_mean_2x(fine)
        self.assertEqual(out.shape, (1, 2))
        self.assertAlmostEqual(float(out[0, 0]), 2.0)
        self.assertTrue(np.isnan(out[0, 1]))  # any invalid contributor -> invalid

    def test_scl_masking_classes(self):
        scl = np.arange(12, dtype=np.uint8).reshape(1, 12)
        cfg = ProcessingConfig()
        masked = scl_invalid_mask(scl, cfg.invalid_scl_classes())[0]
        self.assertEqual([i for i, m in enumerate(masked) if m], [0, 1, 3, 7, 8, 9, 10, 11])
        self.assertFalse(masked[6])  # SCL water is not masked
        relaxed = ProcessingConfig(mask_snow_ice=False, mask_unclassified=False)
        self.assertEqual(relaxed.invalid_scl_classes(), (0, 1, 3, 8, 9, 10))


class ValidationTests(unittest.TestCase):
    good = {"crs": "WKT", "transform": (20, 0, 0, 0, -20, 0), "width": 10, "height": 10,
            "count": 1, "dtype": "uint16", "resolution": (20, 20)}

    def test_threshold_bounds(self):
        self.assertEqual(validate_threshold("0.1"), 0.1)
        for bad in (1.5, -1.01, "abc", None, float("nan")):
            with self.assertRaises(SatelliteInputError):
                validate_threshold(bad)

    def test_rgb_render_rejected(self):
        with self.assertRaisesRegex(SatelliteInputError, "RGB"):
            validate_raster_info({**self.good, "count": 3, "dtype": "uint8"}, "Before B3")

    def test_missing_crs_and_multiband_rejected(self):
        with self.assertRaisesRegex(SatelliteInputError, "CRS"):
            validate_raster_info({**self.good, "crs": None}, "x")
        with self.assertRaisesRegex(SatelliteInputError, "bands"):
            validate_raster_info({**self.good, "count": 4, "dtype": "uint16"}, "x")
        validate_raster_info({**self.good, "count": 4, "dtype": "uint16"}, "x", allow_multiband=True)

    def test_resolution_warning(self):
        self.assertTrue(check_resolution({"resolution": (60, 60)}, 20.0, "B11"))
        self.assertFalse(check_resolution({"resolution": (20, 20)}, 20.0, "B11"))

    def test_dates_and_boa_offset(self):
        self.assertIsNone(parse_acquisition_date("", "Before"))
        with self.assertRaises(SatelliteInputError):
            parse_acquisition_date("12/03/2024", "Before")
        self.assertEqual(resolve_boa_offset(parse_acquisition_date("2024-06-01", "x"), None)[0], -1000.0)
        self.assertEqual(resolve_boa_offset(parse_acquisition_date("2021-06-01", "x"), None)[0], 0.0)
        self.assertEqual(resolve_boa_offset(None, "0")[0], 0.0)
        with self.assertRaises(SatelliteInputError):  # neither date nor explicit offset
            resolve_boa_offset(None, None)


class ComparisonTests(unittest.TestCase):
    def test_categories_and_joint_valid_only(self):
        before = np.array([[WATER, WATER, NON_WATER, NON_WATER, INVALID]], dtype=np.uint8)
        after = np.array([[WATER, NON_WATER, WATER, NON_WATER, WATER]], dtype=np.uint8)
        cats = change_categories(before, after)[0].tolist()
        self.assertEqual(cats, [CHG_PERSISTENT_WATER, CHG_WATER_LOST, CHG_WATER_GAINED, 0, CHG_INVALID])

    def test_compare_statistics(self):
        before = np.array([[WATER, WATER, NON_WATER, NON_WATER, INVALID]], dtype=np.uint8)
        after = np.array([[WATER, NON_WATER, WATER, NON_WATER, WATER]], dtype=np.uint8)
        result = compare_masks(before, after, 1e6, min_valid_fraction=0.5)
        self.assertEqual(result["status"], "ok")
        self.assertEqual((result["persistentWaterPixels"], result["waterGainedPixels"], result["waterLostPixels"]), (1, 1, 1))
        self.assertAlmostEqual(result["jointValidFraction"], 0.8)

    def test_insufficient_joint_overlap_withholds_numbers(self):
        before = np.array([[WATER, INVALID, INVALID, INVALID]], dtype=np.uint8)
        after = np.array([[WATER, WATER, WATER, INVALID]], dtype=np.uint8)
        result = compare_masks(before, after, 400.0, min_valid_fraction=0.5)
        self.assertEqual(result["status"], "insufficient_valid_data")
        self.assertIsNone(result["waterGainedKm2"])


class ThresholdValidationTests(unittest.TestCase):
    def test_sweep_is_monotonic_non_increasing(self):
        rng = np.random.default_rng(1)
        rows = threshold_sweep(rng.uniform(-1, 1, (100, 100)))
        fractions = [r["waterFractionOfValid"] for r in rows]
        self.assertEqual(fractions, sorted(fractions, reverse=True))

    def test_otsu_on_bimodal_data(self):
        rng = np.random.default_rng(2)
        data = np.concatenate([rng.normal(-0.5, 0.05, 5000), rng.normal(0.5, 0.05, 5000)])
        self.assertAlmostEqual(otsu_threshold(data), 0.0, delta=0.1)
        self.assertIsNone(otsu_threshold(np.zeros(500)))

    def test_accuracy_metrics_exact(self):
        mask = np.array([[WATER, WATER, NON_WATER, NON_WATER, INVALID]], dtype=np.uint8)
        reference = np.array([[True, False, True, False, True]])
        m = accuracy_against_reference(mask, reference)
        self.assertEqual((m["truePositive"], m["falsePositive"], m["falseNegative"], m["trueNegative"]), (1, 1, 1, 1))
        self.assertAlmostEqual(m["f1"], 0.5)
        self.assertEqual(m["scoredPixels"], 4)  # invalid pixel excluded


class VisualizationTests(unittest.TestCase):
    def test_water_is_dark_blue_and_invalid_is_not_nonwater_colour(self):
        mask = np.array([[WATER, NON_WATER, INVALID]], dtype=np.uint8).repeat(8, axis=0).repeat(8, axis=1)
        image = mask_image(mask)
        self.assertTrue((image[mask == WATER] == WATER_RGB).all())
        self.assertTrue((image[mask == NON_WATER] == NON_WATER_RGB).all())
        invalid_pixels = image[mask == INVALID]
        self.assertFalse((invalid_pixels == NON_WATER_RGB).all(axis=1).any())

    def test_overlay_leaves_non_water_untouched(self):
        background = np.full((4, 4, 3), 100, dtype=np.uint8)
        mask = np.zeros((4, 4), np.uint8)
        mask[0, 0] = WATER
        out = overlay_image(background, mask)
        self.assertTrue((out[1:, 1:] == 100).all())
        self.assertTrue(out[0, 0, 2] > out[0, 0, 0])  # blue dominates


def _scene(label, green, swir, scl, date):
    try:  # a real CRS when rasterio is present, so GeoTIFF outputs can be written
        from rasterio.crs import CRS
        wkt = CRS.from_epsg(32644).to_wkt()
    except ImportError:
        wkt = "WKT"
    grid = Grid(wkt, (20.0, 0.0, 500000.0, 0.0, -20.0, 2800000.0), green.shape[1], green.shape[0])
    return Scene(label, green.astype(np.float32), swir.astype(np.float32), scl, None, grid,
                 meta={"acquisitionDate": date, "productId": None, "boaOffset": 0.0, "boaOffsetNote": "test"})


class PipelineTests(unittest.TestCase):
    def setUp(self):
        size = 20
        green = np.full((size, size), 0.10, np.float32)
        swir = np.full((size, size), 0.30, np.float32)  # MNDWI -0.5 (land)
        green[:, :5], swir[:, :5] = 0.20, 0.05  # permanent water, MNDWI 0.6
        before = (green.copy(), swir.copy())
        green2, swir2 = green.copy(), swir.copy()
        green2[:, 5:10], swir2[:, 5:10] = 0.20, 0.05  # new water
        self.scl_b = np.full((size, size), 4, np.uint8)
        self.scl_a = np.full((size, size), 4, np.uint8)
        self.scl_a[15:, :] = 9  # cloud over the bottom rows of the after image
        self.before = _scene("before", *before, self.scl_b, "2024-06-01")
        self.after = _scene("after", green2, swir2, self.scl_a, "2024-09-01")

    def test_end_to_end_numbers_are_derived_from_the_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            result = run_analysis(self.before, self.after, ProcessingConfig(threshold=0.0), "Test AOI", out)
            self.assertEqual(result["scenes"]["before"]["stats"]["waterPixels"], 5 * 20)
            self.assertEqual(result["scenes"]["after"]["stats"]["waterPixels"], 10 * 15)  # cloud rows excluded
            self.assertEqual(result["scenes"]["after"]["stats"]["invalidPixels"], 5 * 20)
            cmp = result["comparison"]
            self.assertEqual(cmp["status"], "ok")
            self.assertEqual(cmp["waterGainedPixels"], 5 * 15)  # cloud rows not counted as change
            self.assertEqual(cmp["waterLostPixels"], 0)
            for name in ("before_original", "before_mask", "after_mask", "change_map", "after_mndwi"):
                self.assertTrue((out / result["files"][name]).exists(), name)
            json.loads((out / "result.json").read_text())  # strict JSON

    def test_rethreshold_changes_result_not_mndwi(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            run_analysis(self.before, self.after, ProcessingConfig(threshold=0.0), "AOI", out)
            strict = rethreshold(out, 0.7)  # MNDWI of water is 0.6 -> nothing passes
            self.assertEqual(strict["threshold"], 0.7)
            self.assertEqual(strict["scenes"]["before"]["stats"]["waterPixels"], 0)
            with self.assertRaises(SatelliteInputError):
                rethreshold(out, 3)

    def test_mostly_cloudy_scene_is_flagged_not_reported(self):
        self.scl_a[:] = 9
        scene = _scene("after", self.after.green, self.after.swir, self.scl_a, "2024-09-01")
        with tempfile.TemporaryDirectory() as tmp:
            result = run_analysis(self.before, scene, ProcessingConfig(), "AOI", Path(tmp))
            self.assertEqual(result["scenes"]["after"]["status"], "insufficient_valid_data")
            self.assertIsNone(result["scenes"]["after"]["stats"]["waterAreaKm2"])
            self.assertEqual(result["comparison"]["status"], "insufficient_valid_data")
            self.assertEqual(result["overallStatus"], "insufficient_valid_data")


if __name__ == "__main__":
    unittest.main()
