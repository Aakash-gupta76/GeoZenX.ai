"""Raster I/O, alignment, PDF and API tests on synthetic GeoTIFFs.

Needs requirements-water.txt (rasterio, matplotlib). Run with the water environment:

    .venv-water\\Scripts\\python.exe -m unittest discover -s tests -v
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))
sys.path.insert(0, str(ROOT / "reports"))

try:
    import rasterio
    from rasterio.transform import from_origin
    HAVE_RASTERIO = True
except ImportError:  # pragma: no cover
    HAVE_RASTERIO = False

from config import ProcessingConfig  # noqa: E402
from satellite_validation import SatelliteInputError  # noqa: E402

if HAVE_RASTERIO:
    from image_preprocessing import SceneSpec, align_scene_to_grid, load_scene  # noqa: E402
    from pipeline import run_analysis  # noqa: E402


def write_tif(path, array, res, x0=500000.0, y0=2800000.0, epsg=32644, dtype="uint16", nodata=None, count=1):
    data = array if array.ndim == 3 else array[None]
    with rasterio.open(
        path, "w", driver="GTiff", height=data.shape[1], width=data.shape[2], count=data.shape[0],
        dtype=dtype, crs=f"EPSG:{epsg}", transform=from_origin(x0, y0, res, res), nodata=nodata,
    ) as dst:
        dst.write(data.astype(dtype))


def make_scene(directory, tag, water_cols, cloud_rows=0, size20=20, x0=500000.0, y0=2800000.0, offset=1000):
    """B03 at 10 m (2x size), B11 and SCL at 20 m. DN include the +1000 baseline-04 offset."""
    n10 = size20 * 2
    green10 = np.full((n10, n10), 0.10)
    swir20 = np.full((size20, size20), 0.30)
    for c0, c1 in [water_cols]:
        green10[:, c0 * 2:c1 * 2] = 0.20
        swir20[:, c0:c1] = 0.05
    scl = np.full((size20, size20), 4, np.uint8)
    if cloud_rows:
        scl[-cloud_rows:, :] = 9
    to_dn = lambda refl: (refl * 10000 + offset).astype(np.uint16)  # noqa: E731
    paths = {}
    for name, arr, res, dtype in (
        ("b03", to_dn(green10), 10, "uint16"), ("b11", to_dn(swir20), 20, "uint16"), ("scl", scl, 20, "uint8"),
    ):
        paths[name] = str(Path(directory) / f"{tag}_{name}.tif")
        write_tif(paths[name], arr, res, x0, y0, dtype=dtype)
    return paths


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class RasterTests(unittest.TestCase):
    def test_load_scene_resamples_b3_to_20m_and_scales_reflectance(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = make_scene(tmp, "b", (0, 5))
            scene = load_scene(SceneSpec("before", p["b03"], p["b11"], p["scl"], acquisition_date="2024-06-01"), ProcessingConfig())
            self.assertEqual(scene.green.shape, scene.swir.shape)
            self.assertEqual(scene.grid.pixel_size, (20.0, 20.0))
            self.assertEqual(scene.meta["boaOffset"], -1000.0)  # inferred from date
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)
            self.assertAlmostEqual(float(scene.swir[0, 10]), 0.30, places=3)

    def test_end_to_end_from_geotiffs(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb = make_scene(tmp, "b", (0, 5))
            pa = make_scene(tmp, "a", (0, 10), cloud_rows=5)
            before = load_scene(SceneSpec("before", pb["b03"], pb["b11"], pb["scl"], acquisition_date="2024-06-01"), ProcessingConfig())
            after = load_scene(SceneSpec("after", pa["b03"], pa["b11"], pa["scl"], acquisition_date="2024-09-01"), ProcessingConfig())
            out = Path(tmp) / "run"
            result = run_analysis(before, after, ProcessingConfig(), "AOI", out)
            self.assertEqual(result["scenes"]["before"]["stats"]["waterPixels"], 5 * 20)
            self.assertEqual(result["scenes"]["after"]["stats"]["waterPixels"], 10 * 15)
            self.assertEqual(result["comparison"]["waterGainedPixels"], 5 * 15)
            with rasterio.open(out / "before_water_mask.tif") as ds:  # georeferenced output
                self.assertEqual(ds.crs.to_epsg(), 32644)
                self.assertEqual(ds.read(1).dtype, np.uint8)
            with rasterio.open(out / "before_mndwi.tif") as ds:
                self.assertAlmostEqual(float(np.nanmax(ds.read(1))), 0.6, places=2)

    def test_after_scene_with_shifted_extent_is_aligned_and_outside_is_invalid(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb = make_scene(tmp, "b", (0, 5))
            pa = make_scene(tmp, "a", (0, 5), x0=500000.0 + 20 * 5)  # shifted 5 columns east
            cfg = ProcessingConfig()
            before = load_scene(SceneSpec("before", pb["b03"], pb["b11"], pb["scl"], acquisition_date="2024-06-01"), cfg)
            after = load_scene(SceneSpec("after", pa["b03"], pa["b11"], pa["scl"], acquisition_date="2024-09-01"), cfg)
            self.assertNotEqual(before.grid, after.grid)
            aligned = align_scene_to_grid(after, before.grid)
            self.assertEqual(aligned.green.shape, before.green.shape)
            self.assertTrue(np.isnan(aligned.green[:, :5]).all())  # west of the after footprint
            result = run_analysis(before, after, cfg, "AOI", Path(tmp) / "run")
            self.assertAlmostEqual(result["comparison"]["jointValidFraction"], 0.75, places=2)

    def test_different_crs_is_reprojected(self):
        with tempfile.TemporaryDirectory() as tmp:
            pb = make_scene(tmp, "b", (0, 5))
            cfg = ProcessingConfig()
            before = load_scene(SceneSpec("before", pb["b03"], pb["b11"], pb["scl"], acquisition_date="2024-06-01"), cfg)
            # same area expressed in the neighbouring UTM zone (EPSG:32643)
            from rasterio.warp import transform_bounds
            left, bottom, right, top = transform_bounds("EPSG:32644", "EPSG:32643", 500000, 2799600, 500400, 2800000)
            pa = make_scene(tmp, "a", (0, 5))
            for name, res in (("b03", 10), ("b11", 20), ("scl", 20)):
                with rasterio.open(pa[name]) as src:
                    arr, dtype = src.read(1), src.dtypes[0]
                write_tif(pa[name], arr, res, x0=left, y0=top, epsg=32643, dtype=dtype)
            after = load_scene(SceneSpec("after", pa["b03"], pa["b11"], pa["scl"], acquisition_date="2024-09-01"), cfg)
            aligned = align_scene_to_grid(after, before.grid)
            self.assertEqual(aligned.green.shape, before.green.shape)
            self.assertGreater(int(np.isfinite(aligned.green).sum()), 0)

    def test_invalid_inputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = make_scene(tmp, "b", (0, 5))
            spec = lambda **kw: SceneSpec("before", p["b03"], p["b11"], kw.pop("scl", p["scl"]), acquisition_date="2024-06-01", **kw)  # noqa: E731
            with self.assertRaisesRegex(SatelliteInputError, "SCL"):  # missing SCL
                load_scene(spec(scl=None), ProcessingConfig())
            scene = load_scene(spec(scl=None), ProcessingConfig(allow_missing_scl=True))
            self.assertTrue(any("NOT masked" in w for w in scene.warnings))
            rgb = Path(tmp) / "rgb.tif"
            write_tif(str(rgb), np.zeros((3, 8, 8)), 10, dtype="uint8", count=3)
            with self.assertRaisesRegex(SatelliteInputError, "RGB"):
                load_scene(SceneSpec("before", str(rgb), p["b11"], p["scl"], acquisition_date="2024-06-01"), ProcessingConfig())
            junk = Path(tmp) / "junk.tif"
            junk.write_bytes(b"not a tiff")
            with self.assertRaisesRegex(SatelliteInputError, "readable"):
                load_scene(SceneSpec("before", str(junk), p["b11"], p["scl"], acquisition_date="2024-06-01"), ProcessingConfig())
            with self.assertRaises(SatelliteInputError):  # neither date nor offset
                load_scene(SceneSpec("before", p["b03"], p["b11"], p["scl"]), ProcessingConfig())


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class ReportTests(unittest.TestCase):
    def _result(self, tmp, after_cloud):
        pb = make_scene(tmp, "b", (0, 5))
        pa = make_scene(tmp, "a", (0, 10), cloud_rows=after_cloud)
        cfg = ProcessingConfig()
        before = load_scene(SceneSpec("before", pb["b03"], pb["b11"], pb["scl"], acquisition_date="2024-06-01", product_id="S2_TEST_B"), cfg)
        after = load_scene(SceneSpec("after", pa["b03"], pa["b11"], pa["scl"], acquisition_date="2024-09-01"), cfg)
        out = Path(tmp) / "run"
        return run_analysis(before, after, cfg, "Prayagraj Sangam (synthetic)", out), out

    def test_pdf_is_generated_for_ok_and_insufficient_data(self):
        from flood_report import build_flood_report

        for cloud in (5, 20):  # 20 rows = fully cloudy after scene
            with tempfile.TemporaryDirectory() as tmp:
                result, out = self._result(tmp, cloud)
                pdf = build_flood_report(result, out, Path(tmp) / "r.pdf")
                data = pdf.read_bytes()
                self.assertTrue(data.startswith(b"%PDF"))
                self.assertGreater(len(data), 20_000)
                self.assertEqual(data.count(b"/Type /Page\n") + data.count(b"/Type /Page "), data.count(b"/Type /Page\n") + data.count(b"/Type /Page "))
                if cloud == 20:
                    self.assertEqual(result["comparison"]["status"], "insufficient_valid_data")
