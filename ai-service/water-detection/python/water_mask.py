"""Three-state water mask: water / valid non-water / invalid."""

import numpy as np

from config import INVALID, NON_WATER, WATER


def classify_water(mndwi: np.ndarray, threshold: float, valid: np.ndarray | None = None) -> np.ndarray:
    """Classify pixels by ``MNDWI >= threshold``.

    * valid and MNDWI >= threshold -> WATER (1), "potential water"
    * valid and MNDWI <  threshold -> NON_WATER (0), "potential non-water"
    * everything else (NaN, cloud, shadow, NoData) -> INVALID (255), never counted as non-water.
    """
    mndwi = np.asarray(mndwi)
    usable = np.isfinite(mndwi)
    if valid is not None:
        usable &= np.asarray(valid, dtype=bool)

    mask = np.full(mndwi.shape, INVALID, dtype=np.uint8)
    with np.errstate(invalid="ignore"):
        is_water = usable & (mndwi >= threshold)
        is_land = usable & (mndwi < threshold)
    mask[is_land] = NON_WATER
    mask[is_water] = WATER
    return mask


def mask_statistics(mask: np.ndarray, pixel_area_m2: float) -> dict:
    """Counts, fractions and areas for a three-state mask (all derived from the mask)."""
    total = int(mask.size)
    water = int(np.count_nonzero(mask == WATER))
    non_water = int(np.count_nonzero(mask == NON_WATER))
    invalid = total - water - non_water
    valid = water + non_water
    km2 = pixel_area_m2 / 1e6
    return {
        "totalPixels": total,
        "validPixels": valid,
        "invalidPixels": invalid,
        "validFraction": valid / total if total else 0.0,
        "invalidFraction": invalid / total if total else 0.0,
        "waterPixels": water,
        "nonWaterPixels": non_water,
        "waterFractionOfValid": water / valid if valid else None,
        "waterAreaKm2": water * km2,
        "validAreaKm2": valid * km2,
    }
