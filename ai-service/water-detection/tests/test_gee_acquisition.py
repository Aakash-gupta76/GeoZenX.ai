"""Tests for automatic Sentinel-2 acquisition (Google Earth Engine).

Unit tests need no network. The live test runs only with GEE_LIVE_TESTS=1 and a valid Earth Engine login:

    $env:GEE_LIVE_TESTS = "1"; ..\\.venv-water\\Scripts\\python.exe -m unittest tests.test_gee_acquisition -v
"""

import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import MagicMock

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    import rasterio
    from rasterio.transform import from_origin
    HAVE_RASTERIO = True
except ImportError:  # pragma: no cover
    HAVE_RASTERIO = False

import gee_acquisition as ga  # noqa: E402
from config import ProcessingConfig  # noqa: E402
from satellite_validation import SatelliteInputError  # noqa: E402

BBOX = {"bbox": [81.80, 25.40, 81.90, 25.48]}


class AoiTests(unittest.TestCase):
    def test_bbox_and_geojson_forms(self):
        a = ga.parse_aoi(BBOX)
        self.assertEqual(a.bounds, (81.80, 25.40, 81.90, 25.48))
        poly = {"type": "Feature", "geometry": a.geometry, "properties": {}}
        self.assertEqual(ga.parse_aoi(poly).bounds, a.bounds)
        self.assertEqual(ga.parse_aoi({"type": "FeatureCollection", "features": [poly]}).bounds, a.bounds)

    def test_rejects_bad_input(self):
        for bad in ("x", {}, {"bbox": [1, 2, 3]}, {"bbox": [82, 25, 81, 26]}, {"bbox": [181, 0, 182, 1]},
                    {"type": "Point", "coordinates": [1, 2]}, {"bbox": ["a", 1, 2, 3]}):
            with self.assertRaises(SatelliteInputError, msg=str(bad)):
                ga.parse_aoi(bad)

    def test_size_limit(self):
        with self.assertRaises(SatelliteInputError):
            ga.parse_aoi({"bbox": [80, 24, 83, 27]})
        with self.assertRaises(SatelliteInputError):
            ga.parse_aoi({"bbox": [81.0, 25.0, 81.0005, 25.0005]})


class DateTests(unittest.TestCase):
    def test_single_date_and_range(self):
        self.assertEqual(ga.parse_request_dates("2024-03-10", None, "Before", 5), (date(2024, 3, 10), date(2024, 3, 10), 5))
        self.assertEqual(ga.parse_request_dates("2024-03-10", "2024-03-12", "Before", 0)[1], date(2024, 3, 12))

    def test_rejects(self):
        for args in (("nope", None, 5), ("2024-03-10", "2024-03-01", 5), ("2024-03-10", None, 99),
                     ("2024-03-10", None, "x"), ("2999-01-01", None, 5), ("2024-01-01", "2024-06-01", 5)):
            with self.assertRaises(SatelliteInputError, msg=str(args)):
                ga.parse_request_dates(args[0], args[1], "Before", args[2])

    def test_day_distance(self):
        first, last = date(2024, 3, 10), date(2024, 3, 12)
        self.assertEqual([ga.day_distance(date(2024, 3, d), first, last) for d in (7, 10, 11, 12, 16)], [3, 0, 0, 0, 4])


class QualityAndRankingTests(unittest.TestCase):
    def test_quality_is_over_the_aoi_not_the_scene(self):
        # scene covers only 50% of the AOI, and that half is perfectly clear
        q = ga.scene_quality({"total": 1000, "covered": 500, "cloud": 0, "shadow": 0, "other": 0, "valid": 500}, 0.6)
        self.assertEqual(q["validPct"], 100.0)
        self.assertEqual(q["usablePct"], 50.0)
        self.assertEqual(q["aoiCoveragePct"], 50.0)
        self.assertTrue(q["tooCloudy"])  # 50% usable < 60% required

    def test_cloud_shadow_breakdown(self):
        q = ga.scene_quality({"total": 100, "covered": 100, "cloud": 30, "shadow": 10, "other": 5, "valid": 55}, 0.5)
        self.assertEqual((q["cloudPct"], q["shadowPct"], q["otherInvalidPct"], q["validPct"]), (30.0, 10.0, 5.0, 55.0))
        self.assertFalse(q["tooCloudy"])

    def test_empty_footprint(self):
        q = ga.scene_quality({"total": 100, "covered": 0, "cloud": 0, "shadow": 0, "other": 0, "valid": 0}, 0.5)
        self.assertEqual(q["usablePct"], 0.0)
        self.assertIsNone(q["cloudPct"])
        self.assertTrue(q["tooCloudy"])

    def test_ranking_prefers_clear_then_near(self):
        def c(date_, usable, days):
            return {"acquisitionDate": date_, "usablePct": usable, "daysFromRequest": days}
        ranked = ga.rank_candidates([c("2024-03-05", 99.0, 5), c("2024-03-10", 98.0, 0), c("2024-03-08", 20.0, 2)])
        self.assertEqual([r["acquisitionDate"] for r in ranked], ["2024-03-10", "2024-03-05", "2024-03-08"])
        self.assertEqual([r["recommended"] for r in ranked], [True, False, False])


class CoverageTests(unittest.TestCase):
    def test_ground_outside_the_tile_is_counted_as_no_data(self):
        ee, image = MagicMock(), MagicMock()
        ga._counts_feature(ee, MagicMock(), (0, 3, 8, 9, 10))(image)
        image.select.assert_called_with("SCL")
        image.select.return_value.unmask.assert_called_once_with(0, False)  # sameFootprint=False


class SafetyTests(unittest.TestCase):
    def test_image_id_pattern(self):
        good = "COPERNICUS/S2_SR_HARMONIZED/20240919T050649_20240919T051647_T44RNP"
        self.assertTrue(ga.IMAGE_ID.match(good))
        for bad in ("COPERNICUS/S2_SR/20240919T050649_20240919T051647_T44RNP", "../" + good, good + "/../x", "", "x"):
            self.assertFalse(ga.IMAGE_ID.match(bad), bad)
        for fn in (lambda: ga.download_scene_bands(ga.parse_aoi(BBOX), "../x", Path("."), "b"),
                   lambda: ga.describe_image(ga.parse_aoi(BBOX), "../x", (date.today(), date.today()), ProcessingConfig())):
            with self.assertRaises(SatelliteInputError):
                fn()


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class SceneHandOffTests(unittest.TestCase):
    """GEE exports -> existing load_scene: harmonized DN must NOT get a date-inferred -1000 offset."""

    def _write(self, path, array, dtype):
        with rasterio.open(path, "w", driver="GTiff", height=array.shape[0], width=array.shape[1], count=1, dtype=dtype,
                           crs="EPSG:32644", transform=from_origin(580400, 2818420, 20, 20)) as ds:
            ds.write(array.astype(dtype), 1)

    def test_offset_is_zero_and_values_scale_by_10000(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            green = np.full((10, 10), 2000, "float32"); swir = np.full((10, 10), 1000, "uint16")
            scl = np.full((10, 10), 6, "uint8"); scl[0, 0] = 9
            paths = {}
            for role, arr, dt in (("green", green, "float32"), ("swir", swir, "uint16"), ("scl", scl, "uint8")):
                paths[role] = str(tmp / f"{role}.tif"); self._write(paths[role], arr, dt)
            ga.verify_alignment(paths)
            cand = {"acquisitionDate": "2024-09-19", "sceneId": "S", "imageId": "I", "score": 1, "recommended": True}
            scene = ga.load_gee_scene("after", paths, cand, ProcessingConfig())  # date is after 2022-01-25
            self.assertEqual(scene.meta["boaOffset"], 0.0)
            self.assertAlmostEqual(float(scene.green[5, 5]), 0.2, places=5)
            self.assertAlmostEqual(float(scene.swir[5, 5]), 0.1, places=5)
            self.assertEqual(scene.meta["inputKind"], "google_earth_engine")
            self.assertEqual(scene.meta["productId"], "S")
            self.assertFalse([w for w in scene.warnings if "pixel size" in w])

    def test_misaligned_exports_are_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            self._write(tmp / "a.tif", np.ones((10, 10)), "float32")
            self._write(tmp / "b.tif", np.ones((9, 10)), "float32")
            with self.assertRaises(SatelliteInputError):
                ga.verify_alignment({"green": str(tmp / "a.tif"), "swir": str(tmp / "b.tif")})


@unittest.skipUnless(os.getenv("GEE_LIVE_TESTS") == "1" and HAVE_RASTERIO, "set GEE_LIVE_TESTS=1 for live Earth Engine tests")
class LiveTests(unittest.TestCase):
    def test_prayagraj_before_after(self):
        from pipeline import run_analysis

        cfg = ProcessingConfig()
        aoi = ga.parse_aoi(BBOX)
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            scenes = []
            for label, day in (("before", "2024-03-10"), ("after", "2024-09-15")):
                found = ga.search_images(aoi, day, None, label, 5, cfg)
                self.assertTrue(found["selected"] and not found["selected"]["tooCloudy"])
                paths = ga.download_scene_bands(aoi, found["selected"]["imageId"], tmp, label[0])
                ga.verify_alignment(paths)
                scenes.append(ga.load_gee_scene(label, paths, found["selected"], cfg))
            self.assertEqual(scenes[0].grid, scenes[1].grid)
            result = run_analysis(scenes[0], scenes[1], cfg, "live test", tmp / "run")
            self.assertEqual(result["overallStatus"], "ok")
            self.assertGreater(result["scenes"]["after"]["stats"]["waterAreaKm2"],
                               result["scenes"]["before"]["stats"]["waterAreaKm2"])  # monsoon > dry season

    def test_tile_covering_part_of_the_aoi_reports_partial_coverage(self):
        aoi = ga.parse_aoi({"bbox": [87.15, 21.60, 87.35, 21.78]})  # straddles tiles 45QWD and 45QWE
        found = ga.search_images(aoi, "2024-09-20", None, "after", 2, ProcessingConfig())
        south = next(c for c in found["candidates"] if c["mgrsTile"] == "45QWD")
        self.assertAlmostEqual(south["aoiCoveragePct"], 57, delta=3)
        self.assertLess(south["usablePct"], south["aoiCoveragePct"] + 0.01)

    def test_no_images_is_reported_not_substituted(self):
        found = ga.search_images(ga.parse_aoi(BBOX), "2015-01-01", None, "before", 5, ProcessingConfig())
        self.assertIsNone(found["selected"])
        self.assertIn("warning", found)


if __name__ == "__main__":
    unittest.main()
