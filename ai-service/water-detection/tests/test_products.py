"""Tests for single-file inputs: Copernicus .SAFE zip and multi-band GeoTIFF (needs rasterio).

Products are synthetic but follow the real layout (GRANULE/.../IMG_DATA/R10m|R20m/*_B03_10m.jp2,
MTD_MSIL2A.xml with BOA_ADD_OFFSET). The band files are GeoTIFFs named *.jp2: GDAL detects the
format from the content. This tests our discovery/metadata/scaling logic, not the JPEG2000 codec.
"""

import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "python"))

try:
    import rasterio
    from rasterio.transform import from_origin
    HAVE_RASTERIO = True
except ImportError:  # pragma: no cover
    HAVE_RASTERIO = False

from config import ProcessingConfig  # noqa: E402
from image_preprocessing import block_mean, reduce_scl_conservative  # noqa: E402
from satellite_validation import SatelliteInputError  # noqa: E402

if HAVE_RASTERIO:
    from pipeline import run_analysis  # noqa: E402
    from product_inputs import (  # noqa: E402
        detect_stack_bands, load_safe_scene, load_stack_scene, parse_safe_metadata,
    )


def xml(offset=True, start="2024-06-01T05:02:09.024Z", uri="S2B_MSIL2A_20240601T050209_TEST.SAFE", extra=""):
    offsets = ('<BOA_ADD_OFFSET_VALUES_LIST>' + "".join(
        f'<BOA_ADD_OFFSET band_id="{i}">-1000</BOA_ADD_OFFSET>' for i in range(13)) + '</BOA_ADD_OFFSET_VALUES_LIST>') if offset else ""
    return (f'<?xml version="1.0"?><n1:Level-2A_User_Product xmlns:n1="https://psd.example/x.xsd">'
            f'<n1:General_Info><Product_Info><PRODUCT_START_TIME>{start}</PRODUCT_START_TIME>'
            f'<PRODUCT_URI>{uri}</PRODUCT_URI></Product_Info><Product_Image_Characteristics>'
            f'<QUANTIFICATION_VALUES_LIST><BOA_QUANTIFICATION_VALUE unit="none">10000</BOA_QUANTIFICATION_VALUE>'
            f'</QUANTIFICATION_VALUES_LIST>{offsets}</Product_Image_Characteristics></n1:General_Info>{extra}'
            f'</n1:Level-2A_User_Product>').encode()


def write_tif(path, arrays, res, descriptions=None, dtype="uint16", x0=500000.0, y0=2800000.0):
    data = np.stack(arrays) if isinstance(arrays, (list, tuple)) else arrays[None]
    with rasterio.open(path, "w", driver="GTiff", height=data.shape[1], width=data.shape[2], count=data.shape[0],
                       dtype=dtype, crs="EPSG:32644", transform=from_origin(x0, y0, res, res)) as dst:
        dst.write(data.astype(dtype))
        if descriptions:
            dst.descriptions = descriptions


def band_arrays(water_cols, size20=20, offset=1000, cloud=False):
    n10 = size20 * 2
    green10 = np.full((n10, n10), 0.10)
    swir20 = np.full((size20, size20), 0.30)
    c0, c1 = water_cols
    green10[:, c0 * 2:c1 * 2] = 0.20
    swir20[:, c0:c1] = 0.05
    scl = np.full((size20, size20), 4, np.uint8)
    if cloud:
        scl[-5:, :] = 9
    dn = lambda r: (r * 10000 + offset).astype(np.uint16)  # noqa: E731
    return dn(green10), dn(swir20), scl


def make_safe(directory, name, water_cols, *, offset=1000, with_scl=True, level1c=False, cloud=False, meta=None):
    """Write a synthetic L2A .SAFE zip; returns its path."""
    g10, s20, scl = band_arrays(water_cols, offset=offset, cloud=cloud)
    base = f"{name}.SAFE/GRANULE/L2A_T44RLR_A000_N0510/IMG_DATA"
    files = {f"{base}/R10m/T44RLR_20240601T050209_B03_10m.jp2": (g10, 10),
             f"{base}/R20m/T44RLR_20240601T050209_B11_20m.jp2": (s20, 20)}
    if with_scl:
        files[f"{base}/R20m/T44RLR_20240601T050209_SCL_20m.jp2"] = (scl, 20)
    zip_path = Path(directory) / f"{name}.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{name}.SAFE/{'MTD_MSIL1C.xml' if level1c else 'MTD_MSIL2A.xml'}", meta or xml(offset=bool(offset)))
        for inner, (array, res) in files.items():
            tmp = Path(directory) / "tmp.tif"
            write_tif(tmp, array, res, dtype=str(array.dtype))
            archive.write(tmp, inner)
    return str(zip_path)


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class SafeZipTests(unittest.TestCase):
    cfg = ProcessingConfig()

    def test_everything_is_read_from_the_product(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = load_safe_scene(make_safe(tmp, "A", (0, 5)), "before", self.cfg)
            self.assertEqual(scene.meta["acquisitionDate"], "2024-06-01")  # from the metadata, not the user
            self.assertEqual(scene.meta["productId"], "S2B_MSIL2A_20240601T050209_TEST.SAFE")
            self.assertEqual(scene.meta["boaOffset"], -1000.0)
            self.assertIn("MTD_MSIL2A.xml", scene.meta["boaOffsetNote"])
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)  # offset removed, B3 averaged to 20 m
            self.assertAlmostEqual(float(scene.swir[0, 10]), 0.30, places=3)
            self.assertEqual(scene.grid.pixel_size, (20.0, 20.0))

    def test_pre_2022_product_without_offset_uses_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = make_safe(tmp, "OLD", (0, 5), offset=0, meta=xml(offset=False, start="2021-06-01T05:00:00Z"))
            scene = load_safe_scene(path, "before", self.cfg)
            self.assertEqual(scene.meta["boaOffset"], 0.0)
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)

    def test_end_to_end_two_safe_zips(self):
        with tempfile.TemporaryDirectory() as tmp:
            before = load_safe_scene(make_safe(tmp, "B", (0, 5)), "before", self.cfg)
            after = load_safe_scene(make_safe(tmp, "A", (0, 10), cloud=True), "after", self.cfg)
            result = run_analysis(before, after, self.cfg, "AOI", Path(tmp) / "run")
            self.assertEqual(result["scenes"]["before"]["stats"]["waterPixels"], 5 * 20)
            self.assertEqual(result["scenes"]["after"]["stats"]["waterPixels"], 10 * 15)
            self.assertEqual(result["comparison"]["waterGainedPixels"], 5 * 15)

    def test_rejections(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(SatelliteInputError, "Level-1C"):
                load_safe_scene(make_safe(tmp, "L1", (0, 5), level1c=True), "before", self.cfg)
            with self.assertRaisesRegex(SatelliteInputError, "SCL"):
                load_safe_scene(make_safe(tmp, "NS", (0, 5), with_scl=False), "before", self.cfg)
            not_zip = Path(tmp) / "x.zip"
            not_zip.write_bytes(b"nope")
            with self.assertRaisesRegex(SatelliteInputError, "valid zip"):
                load_safe_scene(str(not_zip), "before", self.cfg)
            other = Path(tmp) / "other.zip"
            with zipfile.ZipFile(other, "w") as z:
                z.writestr("readme.txt", "hello")
            with self.assertRaisesRegex(SatelliteInputError, "not a Sentinel-2 L2A"):
                load_safe_scene(str(other), "before", self.cfg)

    def test_metadata_parser_rejects_entities_and_garbage(self):
        with self.assertRaises(SatelliteInputError):
            parse_safe_metadata(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>')
        with self.assertRaises(SatelliteInputError):
            parse_safe_metadata(b"<not xml")
        self.assertEqual(parse_safe_metadata(xml())["startTime"], "2024-06-01T05:02:09.024Z")


class HelperTests(unittest.TestCase):
    def test_block_mean_factor(self):
        out = block_mean(np.arange(16, dtype=np.float32).reshape(4, 4), 4)
        self.assertEqual(out.shape, (1, 1))
        self.assertAlmostEqual(float(out[0, 0]), 7.5)

    def test_scl_reduction_is_conservative(self):
        scl = np.full((4, 4), 4, np.uint8)
        scl[0, 1] = 9  # one cloudy sub-pixel in the top-left 2x2 block
        scl[2, 2] = 3  # one shadow sub-pixel in the bottom-right block
        out = reduce_scl_conservative(scl, 2, (0, 1, 3, 8, 9, 10))
        self.assertEqual(out.tolist(), [[9, 4], [4, 3]])


@unittest.skipUnless(HAVE_RASTERIO, "rasterio not installed")
class StackTests(unittest.TestCase):
    cfg = ProcessingConfig()

    @staticmethod
    def _stack(tmp, names=("B2", "B3", "B4", "B8", "B11", "SCL"), res=10, offset=0, water_cols=(0, 10), cloud_px=None,
               dtype="uint16", name="stack.tif"):
        n = 40
        base = {"B2": 0.08, "B3": 0.10, "B4": 0.09, "B8": 0.3, "B11": 0.30}
        arrays = []
        for band in names:
            if band == "SCL":
                scl = np.full((n, n), 4, np.uint8)
                if cloud_px:
                    scl[cloud_px] = 9
                arrays.append(scl.astype(dtype))
                continue
            plane = np.full((n, n), base[band])
            plane[:, water_cols[0]:water_cols[1]] = {"B3": 0.20, "B11": 0.05}.get(band, base[band])
            arrays.append((plane * 10000 + offset).astype(dtype))
        path = Path(tmp) / name
        write_tif(path, arrays, res, descriptions=list(names) if names else None, dtype=dtype)
        return str(path)

    def test_bands_found_by_name_and_reduced_to_20m(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = load_stack_scene(self._stack(tmp), "before", self.cfg, "2024-06-01", "GEE_1")
            self.assertEqual(scene.green.shape, (20, 20))
            self.assertEqual(scene.grid.pixel_size, (20.0, 20.0))
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)
            self.assertAlmostEqual(float(scene.swir[0, 15]), 0.30, places=3)
            self.assertIsNotNone(scene.rgb)  # B4 and B2 present -> true colour
            self.assertEqual(scene.meta["acquisitionDate"], "2024-06-01")
            self.assertTrue(any("reduced to the 20 m grid" in w for w in scene.warnings))

    def test_cloud_in_one_subpixel_masks_the_20m_cell(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = load_stack_scene(self._stack(tmp, cloud_px=(1, 1)), "before", self.cfg)
            self.assertEqual(int(scene.scl[0, 0]), 9)

    def test_value_types(self):
        with tempfile.TemporaryDirectory() as tmp:
            raw = self._stack(tmp, offset=1000)
            scene = load_stack_scene(raw, "before", self.cfg, value_type="raw_1000")
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)
            self.assertEqual(scene.meta["boaOffset"], -1000.0)
            wrong = load_stack_scene(raw, "before", self.cfg, value_type="harmonized")  # offset left in: inflated
            self.assertAlmostEqual(float(wrong.green[0, 0]), 0.30, places=3)
            refl = Path(tmp) / "refl.tif"
            write_tif(refl, [np.full((40, 40), 0.2, np.float32)] * 2 + [np.full((40, 40), 4, np.float32)], 20,
                      descriptions=["B3", "B11", "SCL"], dtype="float32")
            scene = load_stack_scene(str(refl), "after", self.cfg, value_type="reflectance")
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.2, places=4)
            with self.assertRaises(SatelliteInputError):
                load_stack_scene(raw, "before", self.cfg, value_type="bogus")

    def test_implausible_scaling_is_warned(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = load_stack_scene(self._stack(tmp), "before", self.cfg, value_type="reflectance")
            self.assertTrue(any("too high" in w for w in scene.warnings))

    def test_unnamed_bands_need_numbers_and_never_guess(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._stack(tmp, names=("B2", "B3", "B4", "B8", "B11", "SCL"))
            with rasterio.open(path, "r+") as ds:
                ds.descriptions = [None] * 6
            with self.assertRaisesRegex(SatelliteInputError, "enter the band numbers"):
                load_stack_scene(path, "before", self.cfg)
            scene = load_stack_scene(path, "before", self.cfg, band_overrides={"green": 2, "swir": 5, "scl": 6})
            self.assertAlmostEqual(float(scene.green[0, 0]), 0.20, places=3)
            with self.assertRaisesRegex(SatelliteInputError, "between 1 and 6"):
                load_stack_scene(path, "before", self.cfg, band_overrides={"green": 9, "swir": 5})

    def test_missing_scl_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = self._stack(tmp, names=("B3", "B11"))
            with self.assertRaisesRegex(SatelliteInputError, "SCL"):
                load_stack_scene(path, "before", self.cfg)
            scene = load_stack_scene(path, "before", ProcessingConfig(allow_missing_scl=True))
            self.assertTrue(any("NOT masked" in w for w in scene.warnings))

    def test_rgb_render_and_corrupt_files_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            rgb = Path(tmp) / "rgb.tif"
            write_tif(rgb, [np.zeros((10, 10))] * 3, 10, descriptions=["B4", "B3", "B2"], dtype="uint8")
            with self.assertRaisesRegex(SatelliteInputError, "RGB"):
                load_stack_scene(str(rgb), "before", self.cfg)
            junk = Path(tmp) / "junk.tif"
            junk.write_bytes(b"not a tiff")
            with self.assertRaisesRegex(SatelliteInputError, "readable"):
                load_stack_scene(str(junk), "before", self.cfg)

    def test_native_20m_stack_is_not_resampled(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = load_stack_scene(self._stack(tmp, res=20), "before", self.cfg)
            self.assertEqual(scene.green.shape, (40, 40))
            self.assertFalse(any("reduced" in w for w in scene.warnings))


class DetectBandsTests(unittest.TestCase):
    @unittest.skipUnless(HAVE_RASTERIO, "needs product_inputs import chain")
    def test_name_variants_and_duplicates(self):
        self.assertEqual(detect_stack_bands(["B03", "b11", "SCL"], 3), {"green": 1, "swir": 2, "scl": 3})
        self.assertEqual(detect_stack_bands(["B2", "B3", "B4", "B11"], 4), {"blue": 1, "green": 2, "red": 3, "swir": 4})
        with self.assertRaisesRegex(SatelliteInputError, "appears 2 times"):
            detect_stack_bands(["B3", "B3", "B11"], 3)
        with self.assertRaisesRegex(SatelliteInputError, "same band number"):
            detect_stack_bands([None] * 3, 3, {"green": 1, "swir": 1})


if __name__ == "__main__":
    unittest.main()
