"""JRC alignment, study-area masking and the flood stage on synthetic runs.

Unit tests need rasterio but no network. Live tests run only with GEE_LIVE_TESTS=1 and an Earth Engine login.
"""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "reports"))

try:
    import rasterio
    from rasterio.crs import CRS
    from rasterio.transform import Affine
    from rasterio.warp import transform_geom
    HAVE_RASTERIO = True
except ImportError:  # pragma: no cover
    HAVE_RASTERIO = False

if HAVE_RASTERIO:
    import flood_stage  # noqa: E402
    import gee_acquisition as ga  # noqa: E402
    import jrc_history as jh  # noqa: E402
    from config import ProcessingConfig  # noqa: E402
    from flood_classification import JrcLayers  # noqa: E402
    from flood_config import FloodConfig  # noqa: E402
    from gee_client import GeeUnavailableError  # noqa: E402
    from image_preprocessing import Grid, Scene  # noqa: E402
    from pipeline import rethreshold, run_analysis  # noqa: E402
    from satellite_validation import SatelliteInputError  # noqa: E402

SIZE = 20


def utm_grid(epsg=32644, x0=580400.0):
    return Grid(CRS.from_epsg(epsg).to_wkt(), (20.0, 0.0, x0, 0.0, -20.0, 2818420.0), SIZE, SIZE)


def lonlat_box(grid, cols):
    """The first ``cols`` columns of the grid as a lon/lat polygon."""
    x0, y0 = grid.transform[2], grid.transform[5]
    x1, y1 = x0 + 20 * cols, y0 - 20 * grid.height
    ring = [[x0, y0], [x1, y0], [x1, y1], [x0, y1], [x0, y0]]
    return transform_geom(CRS.from_wkt(grid.crs_wkt), "EPSG:4326", {"type": "Polygon", "coordinates": [ring]}, precision=9)


def tiff(grid, bands=len(jh.BANDS) if HAVE_RASTERIO else 7):
    data = np.stack([np.full((grid.height, grid.width), i, np.int16) for i in range(bands)])
    with rasterio.MemoryFile() as memory:
        with memory.open(driver="GTiff", height=grid.height, width=grid.width, count=bands, dtype="int16",
                         crs=CRS.from_wkt(grid.crs_wkt), transform=Affine(*grid.transform)) as ds:
            ds.write(data)
        return memory.read()


def synthetic_jrc(*_):
    """Columns 0-4 river, 5-7 recurrent wetland, rest never water."""
    zeros = lambda: np.zeros((SIZE, SIZE), np.int16)  # noqa: E731
    occ, sea, rec, perm, seas = zeros(), zeros(), zeros(), zeros(), zeros()
    occ[:, :5], sea[:, :5], rec[:, :5], perm[:, :5] = 95, 12, 100, 10
    occ[:, 5:8], sea[:, 5:8], rec[:, 5:8], seas[:, 5:8] = 30, 4, 90, 9
    return JrcLayers(occ, sea, rec, np.full((SIZE, SIZE), 10, np.int16), perm, seas, np.full((SIZE, SIZE), 400, np.int16))


def make_run(out):
    """Before: water in columns 0-4. After: columns 0-9, with cloud over the last 5 rows."""
    grid = utm_grid()

    def scene(label, wet, cloud_rows):
        green, swir = np.full((SIZE, SIZE), 0.10, np.float32), np.full((SIZE, SIZE), 0.30, np.float32)
        green[:, :wet], swir[:, :wet] = 0.20, 0.05
        scl = np.full((SIZE, SIZE), 4, np.uint8)
        if cloud_rows:
            scl[-cloud_rows:] = 9
        return Scene(label, green, swir, scl, None, grid,
                     meta={"acquisitionDate": "2024-06-01", "productId": None, "boaOffset": 0.0, "boaOffsetNote": "test"})

    result = run_analysis(scene("before", 5, 0), scene("after", 10, 5), ProcessingConfig(), "AOI", out)
    return grid, result


def digests(out):
    return {n: hashlib.sha256((out / n).read_bytes()).hexdigest()
            for n in ("before_water_mask.tif", "after_water_mask.tif", "before_mask.png", "after_mask.png", "change_map.png")}


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class AlignmentTests(unittest.TestCase):
    def test_aligned_layers_are_read_in_order(self):
        layers = jh.read_layers(tiff(utm_grid()), utm_grid())
        self.assertEqual([int(getattr(layers, n)[0, 0]) for n in jh.BANDS], list(range(len(jh.BANDS))))

    def test_wrong_origin_crs_size_or_band_count_is_rejected(self):
        g = utm_grid()
        for bad in (tiff(utm_grid(x0=580420.0)), tiff(utm_grid(epsg=32645)), tiff(g, bands=3),
                    tiff(Grid(g.crs_wkt, g.transform, SIZE, SIZE - 1))):
            with self.assertRaises(SatelliteInputError):
                jh.read_layers(bad, g)

    def test_study_area_mask_follows_the_polygon(self):
        grid = utm_grid()
        inside = jh.aoi_mask(lonlat_box(grid, 8), grid)
        self.assertTrue(inside[:, :8].all())
        self.assertFalse(inside[:, 8:].any())
        with self.assertRaises(SatelliteInputError):
            jh.aoi_mask({"type": "Polygon", "coordinates": [[[10, 10], [10.1, 10], [10.1, 10.1], [10, 10]]]}, grid)


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class StageTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name)
        self.grid, self.result = make_run(self.out)
        self.masks = digests(self.out)
        flood_stage.save_aoi(self.out, lonlat_box(self.grid, SIZE))
        fetch = patch.object(flood_stage, "fetch_jrc_layers", side_effect=synthetic_jrc)
        self.fetch = fetch.start()
        self.addCleanup(fetch.stop)

    def test_numbers_files_and_untouched_water_masks(self):
        result = flood_stage.attach_flood_stage(self.out, self.result, FloodConfig())
        flood = result["floodInundation"]
        layers = flood["statistics"]["layers"]
        px = 400 / 1e6
        self.assertEqual(flood["status"], "ok")
        self.assertAlmostEqual(layers["newInundationInclusiveKm2"], 5 * 15 * px)
        self.assertAlmostEqual(layers["strictFloodKm2"], 2 * 15 * px)
        self.assertAlmostEqual(layers["historicalPermanentKm2"], 5 * 20 * px)
        self.assertAlmostEqual(layers["historicalSeasonalKm2"], 3 * 20 * px)
        self.assertAlmostEqual(layers["uncertainKm2"], 5 * 20 * px)
        self.assertAlmostEqual(layers["inclusivePercentOfAoi"], 100 * 75 / 400)
        for name in ("flood_map", "flood_overlay", "flood_permanent", "flood_seasonal", "flood_inclusive", "flood_strict",
                     "flood_uncertain"):
            self.assertTrue((self.out / result["files"][name]).is_file(), name)
        with rasterio.open(self.out / "flood_classification.tif") as ds:
            self.assertEqual((ds.crs.to_epsg(), ds.nodata), (32644, 254))
        self.assertEqual(digests(self.out), self.masks)
        self.assertEqual(result["scenes"], self.result["scenes"])
        self.assertEqual(result["comparison"], self.result["comparison"])
        json.loads((self.out / "result.json").read_text(encoding="utf-8"))

    def test_settings_change_without_new_download_and_strict_headline(self):
        first = flood_stage.run_flood_stage(self.out, FloodConfig())
        cfg = FloodConfig(seasonal_min_recurrence_pct=95, seasonal_min_year_share_pct=95, strict_seasonal_exclusion=True)
        flood = flood_stage.run_flood_stage(self.out, cfg)["floodInundation"]
        self.assertEqual(self.fetch.call_count, 1)
        self.assertNotEqual(first["generatedAt"], self.result["generatedAt"])  # browsers must reload the images
        self.assertEqual(flood["headline"]["mode"], "strict")
        self.assertAlmostEqual(flood["headline"]["areaKm2"], 5 * 15 * 400 / 1e6)
        flood_stage.run_flood_stage(self.out, FloodConfig(recent_years=5))
        self.assertEqual(self.fetch.call_count, 2)  # yearly counts depend on the window

    def test_rethreshold_keeps_the_flood_settings(self):
        flood_stage.run_flood_stage(self.out, FloodConfig(ambiguity_margin=0.0, strict_seasonal_exclusion=True))
        again = flood_stage.attach_flood_stage(self.out, rethreshold(self.out, 0.7))  # no pixel passes 0.7
        flood = again["floodInundation"]
        self.assertTrue(flood["config"]["strict_seasonal_exclusion"])
        self.assertEqual(flood["statistics"]["layers"]["newInundationInclusiveKm2"], 0)

    def test_jrc_failure_keeps_the_water_result(self):
        self.fetch.side_effect = GeeUnavailableError("offline")
        result = flood_stage.attach_flood_stage(self.out, self.result, FloodConfig())
        self.assertEqual(result["floodInundation"]["status"], "unavailable")
        self.assertIn("offline", result["floodInundation"]["reason"])
        self.assertEqual(result["scenes"], self.result["scenes"])
        self.assertEqual(digests(self.out), self.masks)

    def test_pdf_with_and_without_flood_results(self):
        from flood_report import build_flood_report

        ok = flood_stage.run_flood_stage(self.out, FloodConfig())
        failed = {**self.result, "floodInundation": {"status": "unavailable", "reason": "offline", "config": {}}}
        pages = [build_flood_report(r, self.out, self.out / f"r{i}.pdf").read_bytes().count(b"/Type /Page ")
                 for i, r in enumerate((self.result, failed, ok))]
        self.assertEqual([p - pages[0] for p in pages], [0, 1, 4])

    def test_manual_runs_are_left_alone(self):
        (self.out / flood_stage.AOI_FILE).unlink()
        self.assertIs(flood_stage.attach_flood_stage(self.out, self.result), self.result)
        with self.assertRaises(SatelliteInputError):
            flood_stage.run_flood_stage(self.out, FloodConfig())


@unittest.skipUnless(os.getenv("GEE_LIVE_TESTS") == "1" and HAVE_RASTERIO, "set GEE_LIVE_TESTS=1 for live Earth Engine tests")
class LiveSiteTests(unittest.TestCase):
    """Real scenes. Ranges come from an independent prototype run; they check logic, not flood accuracy."""

    def _site(self, bbox, before, after, tile):
        cfg = ProcessingConfig()
        aoi = ga.parse_aoi({"bbox": bbox})
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)

            def acquire(label, day):
                found = ga.search_images(aoi, day, None, label, 0, cfg)
                chosen = next(c for c in found["candidates"] if tile in c["mgrsTile"])
                return ga.load_gee_scene(label, ga.download_scene_bands(aoi, chosen["imageId"], tmp, label[0]), chosen, cfg)

            with ThreadPoolExecutor(2) as pool:
                scenes = list(pool.map(acquire, ("before", "after"), (before, after)))
            result = run_analysis(*scenes, cfg, "live", tmp / "run")
            flood_stage.save_aoi(tmp / "run", aoi.geometry)
            return flood_stage.run_flood_stage(tmp / "run", FloodConfig())["floodInundation"]

    def _check(self, flood, inclusive, strict):
        layers = flood["statistics"]["layers"]
        self.assertEqual(flood["status"], "ok")
        self.assertAlmostEqual(layers["newInundationInclusiveKm2"], inclusive, delta=0.05 * inclusive)
        self.assertAlmostEqual(layers["strictFloodKm2"], strict, delta=0.1 * strict)
        self.assertAlmostEqual(sum(b["percentOfAoi"] for b in flood["statistics"]["breakdown"].values()), 100, places=6)

    def test_prayagraj(self):
        self._check(self._site([81.80, 25.40, 81.90, 25.48], "2024-03-08", "2024-09-19", ""), 15.7, 5.3)

    def test_subarnarekha(self):
        self._check(self._site([87.15, 21.52, 87.35, 21.69], "2024-05-03", "2024-09-20", "45QWD"), 89.5, 70.0)


if __name__ == "__main__":
    unittest.main()
