"""JRC Global Surface Water v1.4 history, sampled onto the Sentinel-2 analysis grid.

Uses the existing Earth Engine login (``gee_client.get_ee``). Pixels are requested on the exact grid of
the water masks with nearest-neighbour sampling, so classes are never interpolated. The 20 m output
still carries 30 m information: resampling adds no spatial detail.

Masking: Earth Engine masks never-water pixels in every GlobalSurfaceWater band except ``max_extent``, so a
masked value means "never detected as water", not "no data". Missing history is taken from the number of
valid Landsat observations (``Metadata/valid_obs``) instead.
"""

import numpy as np

from flood_classification import JrcLayers
from flood_config import JRC_LAST_YEAR, FloodConfig
from gee_acquisition import _translate
from gee_client import GeeUnavailableError, get_ee
from image_preprocessing import Grid
from satellite_validation import SatelliteInputError

SUMMARY = "JRC/GSW1_4/GlobalSurfaceWater"
YEARLY = "JRC/GSW1_4/YearlyHistory"
METADATA = "JRC/GSW1_4/Metadata"
NATIVE_RESOLUTION_M = 30
MAX_REQUEST_BYTES = 48 * 1024 * 1024  # Earth Engine computePixels limit

# Order of the bands in the request; names match JrcLayers.
BANDS = ("occurrence", "seasonality", "recurrence", "valid_years", "permanent_years", "seasonal_years", "observations")


def _image(ee, cfg: FloodConfig):
    summary = ee.Image(SUMMARY)
    yearly = (
        ee.ImageCollection(YEARLY)
        .filter(ee.Filter.rangeContains("year", cfg.first_recent_year, JRC_LAST_YEAR))
        .map(lambda image: image.select("waterClass").unmask(0))
    )

    def years(test):
        return yearly.map(test).sum()

    # unmask(0) also drops the fractional mask weights that the occurrence band carries.
    return ee.Image.cat([
        summary.select("occurrence").unmask(0),
        summary.select("seasonality").unmask(0),
        summary.select("recurrence").unmask(0),
        years(lambda image: image.neq(0)),
        years(lambda image: image.eq(3)),
        years(lambda image: image.eq(2)),
        ee.Image(METADATA).select("valid_obs").unmask(0),
    ]).rename(list(BANDS)).toInt16()


def _pixel_grid(grid: Grid) -> dict:
    from rasterio.crs import CRS

    a, b, c, d, e, f = grid.transform
    epsg = CRS.from_wkt(grid.crs_wkt).to_epsg()
    return {
        "dimensions": {"width": grid.width, "height": grid.height},
        "affineTransform": {"scaleX": a, "shearX": b, "translateX": c, "shearY": d, "scaleY": e, "translateY": f},
        **({"crsCode": f"EPSG:{epsg}"} if epsg else {"crsWkt": grid.crs_wkt}),
    }


def read_layers(data: bytes, grid: Grid) -> JrcLayers:
    """Decode the GeoTIFF and reject anything that is not exactly on ``grid``."""
    import rasterio
    from rasterio.crs import CRS

    try:
        with rasterio.MemoryFile(data) as memory, memory.open() as dataset:
            aligned = (
                dataset.count == len(BANDS)
                and (dataset.width, dataset.height) == (grid.width, grid.height)
                and np.allclose(tuple(dataset.transform)[:6], grid.transform, rtol=0, atol=1e-6)
                and dataset.crs == CRS.from_wkt(grid.crs_wkt)
            )
            if not aligned:
                raise SatelliteInputError("The JRC layers are not on the Sentinel-2 analysis grid.")
            bands = dataset.read()
    except rasterio.errors.RasterioIOError as error:
        raise GeeUnavailableError("Earth Engine did not return a readable JRC raster.") from error
    return JrcLayers(**dict(zip(BANDS, bands)))


def fetch_jrc_layers(grid: Grid, cfg: FloodConfig) -> JrcLayers:
    if grid.width * grid.height * len(BANDS) * 2 > MAX_REQUEST_BYTES:
        raise SatelliteInputError("The study area is too large for a direct JRC request. Draw a smaller area.")
    ee = get_ee()
    try:
        data = ee.data.computePixels({
            "expression": _image(ee, cfg), "fileFormat": "GEO_TIFF", "grid": _pixel_grid(grid),
        })
    except Exception as error:  # ee.EEException, network errors
        if "not found" in str(error).lower():
            raise GeeUnavailableError("The JRC Global Surface Water v1.4 dataset was not found in Earth Engine.") from error
        raise _translate(error) from error
    return read_layers(data, grid)


def aoi_mask(geometry: dict, grid: Grid) -> np.ndarray:
    """True for pixels whose centre lies inside the lon/lat study-area geometry."""
    from rasterio.crs import CRS
    from rasterio.features import geometry_mask
    from rasterio.transform import Affine
    from rasterio.warp import transform_geom

    projected = transform_geom("EPSG:4326", CRS.from_wkt(grid.crs_wkt), geometry)
    inside = geometry_mask([projected], (grid.height, grid.width), Affine(*grid.transform), invert=True)
    if not inside.any():
        raise SatelliteInputError("The study area does not overlap the Sentinel-2 analysis grid.")
    return inside


def source_metadata(cfg: FloodConfig) -> dict:
    return {
        "datasets": [SUMMARY, YEARLY, METADATA],
        "period": "1984-2021 (Landsat)",
        "recentYears": [cfg.first_recent_year, JRC_LAST_YEAR],
        "nativeResolutionM": NATIVE_RESOLUTION_M,
        "resampling": "nearest neighbour onto the Sentinel-2 grid; the information content stays 30 m",
        "attribution": "Source: EC JRC/Google",
    }
