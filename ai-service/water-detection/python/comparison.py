"""Before/after water-mask comparison over the jointly valid area only."""

import numpy as np

from config import INVALID, WATER

# Change-category codes
CHG_NON_WATER = 0
CHG_PERSISTENT_WATER = 1
CHG_WATER_GAINED = 2
CHG_WATER_LOST = 3
CHG_INVALID = 255


def change_categories(mask_before: np.ndarray, mask_after: np.ndarray) -> np.ndarray:
    if mask_before.shape != mask_after.shape:
        raise ValueError("Before and after masks must share a grid.")
    joint = (mask_before != INVALID) & (mask_after != INVALID)
    wb = mask_before == WATER
    wa = mask_after == WATER
    out = np.full(mask_before.shape, CHG_INVALID, dtype=np.uint8)
    out[joint] = CHG_NON_WATER
    out[joint & wb & wa] = CHG_PERSISTENT_WATER
    out[joint & ~wb & wa] = CHG_WATER_GAINED
    out[joint & wb & ~wa] = CHG_WATER_LOST
    return out


def compare_masks(mask_before, mask_after, pixel_area_m2: float, min_valid_fraction: float) -> dict:
    """Water-extent change statistics.

    Reported as *water-extent change*, not confirmed flooding: it needs a suitable seasonal
    baseline, a reviewed threshold and validation. Numbers are withheld (None) when the jointly
    valid area is too small to be meaningful.
    """
    categories = change_categories(mask_before, mask_after)
    total = int(categories.size)
    joint = int(np.count_nonzero(categories != CHG_INVALID))
    fraction = joint / total if total else 0.0
    sufficient = fraction >= min_valid_fraction and joint > 0

    result = {
        "status": "ok" if sufficient else "insufficient_valid_data",
        "jointValidPixels": joint,
        "jointValidFraction": fraction,
        "minValidFraction": min_valid_fraction,
        "wording": "water-extent change (not confirmed flood detection)",
    }
    names = {
        "persistentWater": CHG_PERSISTENT_WATER,
        "waterGained": CHG_WATER_GAINED,
        "waterLost": CHG_WATER_LOST,
    }
    km2 = pixel_area_m2 / 1e6
    for name, code in names.items():
        count = int(np.count_nonzero(categories == code))
        result[f"{name}Pixels"] = count if sufficient else None
        result[f"{name}Km2"] = count * km2 if sufficient else None
    if sufficient:
        result["jointValidAreaKm2"] = joint * km2
        result["netWaterChangeKm2"] = result["waterGainedKm2"] - result["waterLostKm2"]
    else:
        result["jointValidAreaKm2"] = None
        result["netWaterChangeKm2"] = None
    return result
