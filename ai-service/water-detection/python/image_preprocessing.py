"""Reading Sentinel-2 bands, reflectance scaling, SCL masking and grid alignment.

The array helpers (``dn_to_reflectance``, ``block_mean_2x``, ``scl_invalid_mask``) are pure
numpy. Everything that touches files or reprojection imports rasterio lazily, so the numeric
core stays importable without a geospatial stack.

Resampling policy (documented in documentation/methodology.md):
* B3 (10 m) -> 20 m grid: area-average. A 20 m cell is valid only if every contributing 10 m
  pixel is valid, so cloud edges are not diluted into valid-looking values.
* B11 (20 m) is never resampled when it defines the grid.
* SCL (20 m) and masks: nearest neighbour (categorical data must never be interpolated).
"""

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from config import ProcessingConfig
from satellite_validation import (
    SatelliteInputError,
    check_resolution,
    parse_acquisition_date,
    resolve_boa_offset,
    validate_raster_info,
)


@dataclass(frozen=True)
class Grid:
    crs_wkt: str
    transform: tuple  # affine (a, b, c, d, e, f)
    width: int
    height: int

    @property
    def pixel_size(self) -> tuple[float, float]:
        return abs(self.transform[0]), abs(self.transform[4])

    @property
    def pixel_area_m2(self) -> float:
        return abs(self.transform[0] * self.transform[4] - self.transform[1] * self.transform[3])


@dataclass
class SceneSpec:
    """File locations (plus metadata) for one acquisition date."""

    label: str
    green_path: str  # B03
    swir_path: str  # B11
    scl_path: str | None = None
    red_path: str | None = None  # B04, optional (true-colour display only)
    blue_path: str | None = None  # B02, optional (true-colour display only)
    acquisition_date: str | None = None
    product_id: str | None = None
    boa_offset: float | str | None = None
    green_band: int = 1
    swir_band: int = 1


@dataclass
class Scene:
    label: str
    green: np.ndarray  # surface reflectance, float32, NaN where NoData
    swir: np.ndarray
    scl: np.ndarray | None
    rgb: np.ndarray | None  # HxWx3 reflectance, or None
    grid: Grid
    meta: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)


# ---------------------------------------------------------------- pure numpy helpers

def dn_to_reflectance(dn: np.ndarray, scale: float = 10000.0, offset: float = 0.0,
                      nodata_dn: float | None = 0) -> np.ndarray:
    """Convert Level-2A digital numbers to reflectance: ``(DN + offset) / scale``.

    DN equal to ``nodata_dn`` (Sentinel-2 uses 0) becomes NaN, never a real reflectance of 0.
    """
    dn = np.asarray(dn)
    reflectance = (dn.astype(np.float32) + np.float32(offset)) / np.float32(scale)
    if nodata_dn is not None:
        reflectance[dn == nodata_dn] = np.nan
    return reflectance


def scl_invalid_mask(scl: np.ndarray, invalid_classes) -> np.ndarray:
    """True where the Scene Classification Layer marks NoData, cloud, shadow, cirrus, etc."""
    return np.isin(np.asarray(scl), list(invalid_classes))


def block_mean(array: np.ndarray, factor: int) -> np.ndarray:
    """Average ``factor`` x ``factor`` blocks. NaN in any contributing pixel gives NaN."""
    height, width = array.shape[:2]
    height -= height % factor
    width -= width % factor
    trimmed = np.asarray(array[:height, :width], dtype=np.float32)
    blocks = trimmed.reshape(height // factor, factor, width // factor, factor, *trimmed.shape[2:])
    return blocks.mean(axis=(1, 3), dtype=np.float32)


def block_mean_2x(array: np.ndarray) -> np.ndarray:
    """Average 2x2 blocks (10 m -> 20 m). NaN in any contributing pixel gives NaN."""
    return block_mean(array, 2)


def reduce_scl_conservative(scl: np.ndarray, factor: int, invalid_classes) -> np.ndarray:
    """Downsample SCL by an integer factor so that a cell is invalid if ANY sub-pixel is invalid
    (a cloud edge must not be diluted into a clear-looking cell)."""
    height = scl.shape[0] - scl.shape[0] % factor
    width = scl.shape[1] - scl.shape[1] % factor
    blocks = (
        scl[:height, :width]
        .reshape(height // factor, factor, width // factor, factor)
        .transpose(0, 2, 1, 3)
        .reshape(height // factor, width // factor, factor * factor)
    )
    bad = np.isin(blocks, list(invalid_classes))
    worst = np.where(bad, blocks, 0).max(axis=2)  # an invalid class code (0 is itself invalid)
    return np.where(bad.any(axis=2), worst, blocks[:, :, 0]).astype(scl.dtype)


# ---------------------------------------------------------------- rasterio-backed I/O

def _rasterio():
    try:
        import rasterio
        from rasterio.enums import Resampling
        from rasterio.warp import reproject
    except ImportError as error:  # pragma: no cover - depends on environment
        raise RuntimeError(
            "rasterio is required for reading GeoTIFFs. Install requirements-water.txt in the "
            "water-detection environment."
        ) from error
    return rasterio, Resampling, reproject


def raster_info(dataset) -> dict:
    return {
        "crs": dataset.crs.to_wkt() if dataset.crs else None,
        "transform": tuple(dataset.transform)[:6] if dataset.transform else None,
        "width": dataset.width,
        "height": dataset.height,
        "count": dataset.count,
        "dtype": dataset.dtypes[0],
        "nodata": dataset.nodata,
        "resolution": tuple(abs(value) for value in dataset.res),
    }


def read_band(path: str, band: int, role: str, allow_multiband: bool | None = None):
    """Read one band; returns ``(array, info, warnings)`` after validation."""
    rasterio, _, _ = _rasterio()
    allow = (band != 1) if allow_multiband is None else allow_multiband
    try:
        with rasterio.open(path) as dataset:
            info = raster_info(dataset)
            warnings = validate_raster_info(info, role, allow_multiband=allow)
            if not 1 <= band <= dataset.count:
                raise SatelliteInputError(f"{role}: band {band} does not exist (file has {dataset.count}).")
            array = dataset.read(band)
    except rasterio.errors.RasterioIOError as error:
        # Do not echo the underlying GDAL message: it contains server-side file paths.
        raise SatelliteInputError(f"{role}: the file is not a readable GeoTIFF.") from error
    return array, info, warnings


def _grid_from_info(info: dict) -> Grid:
    return Grid(info["crs"], tuple(info["transform"]), info["width"], info["height"])


def _reproject_continuous(values, src_grid: Grid, dst_grid: Grid, resampling_name="average"):
    """Reproject float data so that a destination cell is valid only if fully covered by valid data."""
    rasterio, Resampling, reproject = _rasterio()
    from rasterio.crs import CRS
    from rasterio.transform import Affine

    resampling = getattr(Resampling, resampling_name)
    finite = np.isfinite(values)
    filled = np.where(finite, values, 0.0).astype(np.float32)
    weight = finite.astype(np.float32)

    def run(source):
        destination = np.zeros((dst_grid.height, dst_grid.width), dtype=np.float32)
        reproject(
            source=source, destination=destination,
            src_transform=Affine(*src_grid.transform), src_crs=CRS.from_wkt(src_grid.crs_wkt),
            dst_transform=Affine(*dst_grid.transform), dst_crs=CRS.from_wkt(dst_grid.crs_wkt),
            resampling=resampling, src_nodata=None, dst_nodata=0.0,
        )
        return destination

    value_avg = run(filled)
    weight_avg = run(weight)
    fully_valid = weight_avg >= 0.999
    out = np.full(value_avg.shape, np.nan, dtype=np.float32)
    np.divide(value_avg, weight_avg, out=out, where=fully_valid)
    return out


def _reproject_categorical(values, src_grid: Grid, dst_grid: Grid):
    rasterio, Resampling, reproject = _rasterio()
    from rasterio.crs import CRS
    from rasterio.transform import Affine

    destination = np.zeros((dst_grid.height, dst_grid.width), dtype=values.dtype)  # 0 = NoData in SCL
    reproject(
        source=values, destination=destination,
        src_transform=Affine(*src_grid.transform), src_crs=CRS.from_wkt(src_grid.crs_wkt),
        dst_transform=Affine(*dst_grid.transform), dst_crs=CRS.from_wkt(dst_grid.crs_wkt),
        resampling=Resampling.nearest, src_nodata=None, dst_nodata=0,
    )
    return destination


def _same_origin_and_half_pixel(fine: Grid, coarse: Grid) -> bool:
    return (
        fine.crs_wkt == coarse.crs_wkt
        and np.isclose(fine.transform[2], coarse.transform[2])
        and np.isclose(fine.transform[5], coarse.transform[5])
        and np.isclose(fine.transform[0] * 2, coarse.transform[0])
        and np.isclose(fine.transform[4] * 2, coarse.transform[4])
        and fine.width // 2 == coarse.width
        and fine.height // 2 == coarse.height
    )


def _to_common_grid(reflectance, src_grid: Grid, dst_grid: Grid):
    if src_grid == dst_grid:
        return reflectance
    if _same_origin_and_half_pixel(src_grid, dst_grid):
        return block_mean_2x(reflectance)
    return _reproject_continuous(reflectance, src_grid, dst_grid, "average")


def load_scene(spec: SceneSpec, cfg: ProcessingConfig) -> Scene:
    """Read B3/B11/SCL (and optional B4/B2), scale to reflectance and put everything on B11's 20 m grid."""
    role = spec.label.capitalize()
    acquisition = parse_acquisition_date(spec.acquisition_date, role)
    offset, offset_note = (
        (0.0, "Input declared as reflectance; no offset applied.")
        if cfg.input_is_reflectance
        else resolve_boa_offset(acquisition, spec.boa_offset)
    )
    scale = 1.0 if cfg.input_is_reflectance else cfg.reflectance_scale

    warnings: list[str] = []
    swir_dn, swir_info, w = read_band(spec.swir_path, spec.swir_band, f"{role} B11 (SWIR)")
    warnings += w + check_resolution(swir_info, 20.0, f"{role} B11")
    green_dn, green_info, w = read_band(spec.green_path, spec.green_band, f"{role} B3 (Green)")
    warnings += w + check_resolution(green_info, 10.0, f"{role} B3")

    grid = _grid_from_info(swir_info)
    swir = dn_to_reflectance(swir_dn, scale, offset, nodata_dn=swir_info["nodata"] if swir_info["nodata"] is not None else 0)
    green_fine = dn_to_reflectance(green_dn, scale, offset, nodata_dn=green_info["nodata"] if green_info["nodata"] is not None else 0)
    green = _to_common_grid(green_fine, _grid_from_info(green_info), grid)

    scl = None
    if spec.scl_path:
        scl_raw, scl_info, w = read_band(spec.scl_path, 1, f"{role} SCL")
        warnings += w
        scl_grid = _grid_from_info(scl_info)
        scl = scl_raw if scl_grid == grid else _reproject_categorical(scl_raw, scl_grid, grid)
    elif not cfg.allow_missing_scl:
        raise SatelliteInputError(
            f"{role}: the Scene Classification Layer (SCL) is missing, so clouds and cloud shadows "
            "cannot be masked. Provide the SCL band."
        )
    else:
        warnings.append(f"{role}: no SCL supplied; clouds and shadows were NOT masked.")

    rgb = None
    if spec.red_path and spec.blue_path:
        channels = []
        for path, name in ((spec.red_path, "B4"), (spec.green_path, "B3"), (spec.blue_path, "B2")):
            band_dn, band_info, w = read_band(path, spec.green_band if name == "B3" else 1, f"{role} {name}")
            warnings += w
            band = dn_to_reflectance(band_dn, scale, offset, nodata_dn=band_info["nodata"] if band_info["nodata"] is not None else 0)
            channels.append(_to_common_grid(band, _grid_from_info(band_info), grid))
        rgb = np.stack(channels, axis=-1)
    elif spec.red_path or spec.blue_path:
        warnings.append(f"{role}: both B4 and B2 are needed for a true-colour image; falling back to B3 greyscale.")

    return Scene(
        label=spec.label, green=green, swir=swir, scl=scl, rgb=rgb, grid=grid,
        meta={
            "acquisitionDate": acquisition.isoformat() if acquisition else None,
            "productId": spec.product_id,
            "boaOffset": offset,
            "boaOffsetNote": offset_note,
            "sourceFiles": {
                "B03": Path(spec.green_path).name, "B11": Path(spec.swir_path).name,
                "SCL": Path(spec.scl_path).name if spec.scl_path else None,
            },
        },
        warnings=warnings,
    )


def align_scene_to_grid(scene: Scene, target: Grid) -> Scene:
    """Reproject ``scene`` onto ``target``. Cells outside the scene's footprint become invalid."""
    if scene.grid == target:
        return scene
    green = _reproject_continuous(scene.green, scene.grid, target, "bilinear")
    swir = _reproject_continuous(scene.swir, scene.grid, target, "bilinear")
    scl = _reproject_categorical(scene.scl, scene.grid, target) if scene.scl is not None else None
    rgb = None
    if scene.rgb is not None:
        rgb = np.stack(
            [_reproject_continuous(scene.rgb[..., i], scene.grid, target, "bilinear") for i in range(3)],
            axis=-1,
        )
    warnings = scene.warnings + [
        f"{scene.label.capitalize()} scene was reprojected/resampled onto the before-event grid "
        "(bilinear for reflectance, nearest for SCL). Cells outside its footprint are invalid."
    ]
    return Scene(scene.label, green, swir, scl, rgb, target, scene.meta, warnings)


def write_geotiff(path: str, array: np.ndarray, grid: Grid, nodata) -> bool:
    """Write a single-band GeoTIFF. Returns False (instead of raising) if rasterio is unavailable."""
    try:
        rasterio, _, _ = _rasterio()
    except RuntimeError:
        return False
    from rasterio.crs import CRS
    from rasterio.transform import Affine

    with rasterio.open(
        path, "w", driver="GTiff", height=grid.height, width=grid.width, count=1,
        dtype=array.dtype, crs=CRS.from_wkt(grid.crs_wkt), transform=Affine(*grid.transform),
        nodata=nodata, compress="deflate",
    ) as dataset:
        dataset.write(array, 1)
    return True
