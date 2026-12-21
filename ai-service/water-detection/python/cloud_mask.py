"""SCL-based cloud / cloud-shadow masking for Sentinel-2 Level-2A scenes (numpy only).

No model is involved: validity comes entirely from the Sentinel-2 Scene Classification Layer.
Which SCL classes are masked lives in ``CloudMaskConfig`` (built from ``ProcessingConfig``), and
every result records the configuration used.

Array shapes, dtype and pixel positions are never changed; masked pixels become NaN in the band
arrays (NoData), so CRS/transform/alignment of the grid are untouched.

Categories (disjoint):
  cloud          SCL 8, 9, 10 (medium/high probability cloud, thin cirrus)
  shadow         SCL 3
  nodata         SCL 0 (outside the footprint / no data): NEVER counted as cloud
  other_invalid  any other masked class (1 saturated, 7 unclassified, 11 snow/ice, 2 if enabled)
"""

from dataclasses import asdict, dataclass

import numpy as np

from config import (
    SCL_CLOUD_HIGH, SCL_CLOUD_MEDIUM, SCL_CLOUD_SHADOW, SCL_NO_DATA, SCL_THIN_CIRRUS, ProcessingConfig,
)
from satellite_validation import SatelliteInputError

CLOUD_CLASSES = (SCL_CLOUD_MEDIUM, SCL_CLOUD_HIGH, SCL_THIN_CIRRUS)
SHADOW_CLASSES = (SCL_CLOUD_SHADOW,)

# Codes of the categorical cloud-mask raster written by the pipeline.
CM_VALID = 0
CM_CLOUD = 1
CM_SHADOW = 2
CM_OTHER = 3
CM_NODATA = 255

SCL_TREATMENT_NOTES = {
    0: "No data: masked", 1: "Saturated/defective: masked", 2: "Dark area pixels: kept by default",
    3: "Cloud shadow: masked", 4: "Vegetation: kept", 5: "Bare soil: kept", 6: "Water: kept",
    7: "Unclassified: masked by default (configurable)", 8: "Medium-probability cloud: masked",
    9: "High-probability cloud: masked", 10: "Thin cirrus: masked", 11: "Snow/ice: masked by default (configurable)",
}


@dataclass(frozen=True)
class CloudMaskConfig:
    invalid_classes: tuple
    cloud_classes: tuple = CLOUD_CLASSES
    shadow_classes: tuple = SHADOW_CLASSES
    nodata_classes: tuple = (SCL_NO_DATA,)

    @classmethod
    def from_processing(cls, cfg: ProcessingConfig) -> "CloudMaskConfig":
        return cls(invalid_classes=tuple(cfg.invalid_scl_classes()))

    def to_dict(self) -> dict:
        return {k: list(v) for k, v in asdict(self).items()}


@dataclass
class SclMasks:
    valid: np.ndarray  # True = usable pixel
    cloud: np.ndarray
    shadow: np.ndarray
    nodata: np.ndarray
    other_invalid: np.ndarray


def validate_alignment(green, swir, scl=None) -> None:
    """B3, B11 and SCL must already share one grid (same array shape)."""
    shapes = {"B3": green.shape, "B11": swir.shape}
    if scl is not None:
        shapes["SCL"] = scl.shape
    if len(set(shapes.values())) != 1:
        detail = ", ".join(f"{k} {v}" for k, v in shapes.items())
        raise SatelliteInputError(f"B3, B11 and SCL are not aligned to one grid ({detail}).")


def build_scl_masks(scl: np.ndarray, cfg: CloudMaskConfig) -> SclMasks:
    scl = np.asarray(scl)
    invalid = np.isin(scl, cfg.invalid_classes)
    nodata = np.isin(scl, cfg.nodata_classes)
    cloud = invalid & np.isin(scl, cfg.cloud_classes)
    shadow = invalid & np.isin(scl, cfg.shadow_classes)
    other = invalid & ~cloud & ~shadow & ~nodata
    return SclMasks(valid=~invalid, cloud=cloud, shadow=shadow, nodata=nodata, other_invalid=other)


def apply_validity_mask(green: np.ndarray, swir: np.ndarray, valid: np.ndarray):
    """Return copies of B3 and B11 (reflectance) with invalid pixels set to NaN."""
    valid = np.asarray(valid, dtype=bool)
    if green.shape != valid.shape or swir.shape != valid.shape:
        raise SatelliteInputError("Validity mask and bands must have the same shape.")
    return np.where(valid, green, np.nan).astype(green.dtype), np.where(valid, swir, np.nan).astype(swir.dtype)


def cloud_statistics(masks: SclMasks) -> dict:
    """Pixel counts and percentages. Percentages are over the study area, i.e. all raster pixels
    that are not SCL NoData, so empty margins of the exported scene are not measured as clear/cloud."""
    total = int(masks.valid.size)
    nodata = int(np.count_nonzero(masks.nodata))
    cloud = int(np.count_nonzero(masks.cloud))
    shadow = int(np.count_nonzero(masks.shadow))
    other = int(np.count_nonzero(masks.other_invalid))
    valid = int(np.count_nonzero(masks.valid))
    study = total - nodata

    def pct(count):
        return 100.0 * count / study if study > 0 else None

    return {
        "totalPixels": total,
        "noDataPixels": nodata,
        "studyAreaPixels": study,
        "validPixels": valid,
        "cloudPixels": cloud,
        "cloudShadowPixels": shadow,
        "otherInvalidPixels": other,
        "cloudCoveragePercent": pct(cloud),
        "cloudShadowCoveragePercent": pct(shadow),
        "cloudAndShadowCoveragePercent": pct(cloud + shadow),
        "validCoveragePercent": pct(valid),
        "percentBasis": "study area = raster pixels excluding SCL NoData (class 0)",
    }


def category_raster(masks: SclMasks) -> np.ndarray:
    """uint8 raster: 0 valid, 1 cloud, 2 shadow, 3 other invalid, 255 NoData."""
    out = np.full(masks.valid.shape, CM_VALID, dtype=np.uint8)
    out[masks.other_invalid] = CM_OTHER
    out[masks.shadow] = CM_SHADOW
    out[masks.cloud] = CM_CLOUD
    out[masks.nodata] = CM_NODATA
    return out
