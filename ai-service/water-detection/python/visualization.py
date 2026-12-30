"""Rendering of originals, water masks, MNDWI and change maps (numpy + Pillow only).

Every coloured pixel is derived from the computed arrays; nothing is painted by hand.
Colour contract (also drawn in the legend):
  water          dark blue
  non-water      light neutral
  invalid        grey diagonal hatch (cloud, shadow, NoData): never the non-water colour
"""

import numpy as np
from PIL import Image

from comparison import (
    CHG_INVALID, CHG_NON_WATER, CHG_PERSISTENT_WATER, CHG_WATER_GAINED, CHG_WATER_LOST,
)
from config import INVALID, NON_WATER, WATER
from flood_config import (
    FC_DRY, FC_NEW, FC_NEW_ON_SEASONAL, FC_OTHER_WATER, FC_OUTSIDE, FC_PERMANENT, FC_SEASONAL, FC_UNCERTAIN,
)

WATER_RGB = (0, 51, 160)  # dark blue
NON_WATER_RGB = (238, 234, 222)
HATCH_RGB = ((110, 110, 110), (205, 205, 205))
CLOUD_RGB = (255, 255, 255)
SHADOW_RGB = (90, 90, 100)
OTHER_INVALID_RGB = (200, 120, 160)
GAINED_RGB = (0, 200, 255)
LOST_RGB = (232, 120, 20)
# Flood-inundation stage (red always means "new inundation outside seasonal zones", i.e. the strict extent)
PERMANENT_RGB = (8, 29, 110)
SEASONAL_RGB = (250, 210, 40)
NEW_FLOOD_RGB = (215, 25, 28)
NEW_ON_SEASONAL_RGB = (245, 130, 32)
OTHER_WATER_RGB = (90, 180, 235)
UNCERTAIN_RGB = (140, 140, 140)
FLOOD_CLASS_RGB = {
    FC_DRY: NON_WATER_RGB, FC_PERMANENT: PERMANENT_RGB, FC_SEASONAL: SEASONAL_RGB, FC_NEW: NEW_FLOOD_RGB,
    FC_NEW_ON_SEASONAL: NEW_ON_SEASONAL_RGB, FC_OTHER_WATER: OTHER_WATER_RGB, FC_UNCERTAIN: UNCERTAIN_RGB,
}

TRUE_COLOUR_REFLECTANCE_MAX = 0.3  # fixed stretch (as in Sentinel-2 TCI) so both dates are comparable

LEGEND = {
    "water": {"label": "Potential water (MNDWI ≥ threshold)", "rgb": WATER_RGB},
    "nonWater": {"label": "Valid non-water (MNDWI < threshold)", "rgb": NON_WATER_RGB},
    "invalid": {"label": "Invalid / masked (cloud, shadow, NoData)", "rgb": HATCH_RGB[0]},
    "cloud": {"label": "Cloud / cirrus (SCL 8, 9, 10)", "rgb": CLOUD_RGB},
    "shadow": {"label": "Cloud shadow (SCL 3)", "rgb": SHADOW_RGB},
    "otherInvalid": {"label": "Other masked (saturated, unclassified, snow/ice)", "rgb": OTHER_INVALID_RGB},
    "gained": {"label": "Water gained (non-water → water)", "rgb": GAINED_RGB},
    "lost": {"label": "Water lost (water → non-water)", "rgb": LOST_RGB},
    "persistent": {"label": "Water in both dates", "rgb": WATER_RGB},
    "floodPermanent": {"label": "Historical permanent water (JRC)", "rgb": PERMANENT_RGB},
    "floodSeasonal": {"label": "Historical seasonal/recurrent water zone (JRC)", "rgb": SEASONAL_RGB},
    "floodNew": {"label": "New inundation outside seasonal zones (strict extent)", "rgb": NEW_FLOOD_RGB},
    "floodNewOnSeasonal": {"label": "New inundation on seasonal ground (inclusive only)", "rgb": NEW_ON_SEASONAL_RGB},
    "floodOtherWater": {"label": "Other water present on both dates", "rgb": OTHER_WATER_RGB},
    "floodUncertain": {"label": "Uncertain / no data", "rgb": UNCERTAIN_RGB},
    "floodDry": {"label": "No water detected after the event", "rgb": NON_WATER_RGB},
}


def _hatch(shape) -> np.ndarray:
    yy, xx = np.indices(shape)
    stripe = ((xx + yy) // 3) % 2 == 0
    out = np.empty((*shape, 3), dtype=np.uint8)
    out[stripe] = HATCH_RGB[0]
    out[~stripe] = HATCH_RGB[1]
    return out


def true_colour(rgb_reflectance=None, green_reflectance=None) -> tuple[np.ndarray, str]:
    """Display image from actual reflectance. Returns ``(uint8 HxWx3, kind)``."""
    if rgb_reflectance is not None:
        source, kind = rgb_reflectance, "true_colour"
    elif green_reflectance is not None:
        source, kind = np.stack([green_reflectance] * 3, axis=-1), "green_band_greyscale"
    else:
        raise ValueError("No imagery available for display.")
    scaled = np.clip(np.nan_to_num(source, nan=0.0) / TRUE_COLOUR_REFLECTANCE_MAX, 0, 1)
    return (scaled ** (1 / 1.4) * 255).astype(np.uint8), kind


def mask_image(mask: np.ndarray) -> np.ndarray:
    out = np.empty((*mask.shape, 3), dtype=np.uint8)
    out[:] = _hatch(mask.shape)
    out[mask == NON_WATER] = NON_WATER_RGB
    out[mask == WATER] = WATER_RGB
    return out


def overlay_image(background: np.ndarray, mask: np.ndarray, alpha: float = 0.85) -> np.ndarray:
    """Water drawn dark blue over the real image; invalid pixels get a faint hatch tint."""
    out = background.astype(np.float32).copy()
    water = mask == WATER
    out[water] = (1 - alpha) * out[water] + alpha * np.array(WATER_RGB, dtype=np.float32)
    invalid = mask == INVALID
    hatch = _hatch(mask.shape).astype(np.float32)
    out[invalid] = 0.5 * out[invalid] + 0.5 * hatch[invalid]
    return out.astype(np.uint8)


def mndwi_image(mndwi: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """Diverging ramp: -1 brown, 0 near-white, +1 deep blue. Invalid pixels hatched."""
    stops = np.array([-1.0, 0.0, 1.0])
    ramp = np.array([[140, 81, 10], [245, 245, 245], [8, 48, 107]], dtype=np.float32)
    values = np.clip(np.nan_to_num(mndwi, nan=0.0), -1, 1)
    out = np.stack([np.interp(values, stops, ramp[:, c]) for c in range(3)], axis=-1).astype(np.uint8)
    show = np.isfinite(mndwi) & valid
    out[~show] = _hatch(mndwi.shape)[~show]
    return out


def cloud_mask_image(masks) -> np.ndarray:
    """RGBA: cloud white, shadow grey, other masked pink; clear and NoData pixels fully transparent."""
    out = np.zeros((*masks.valid.shape, 4), dtype=np.uint8)
    for flag, rgb in ((masks.other_invalid, OTHER_INVALID_RGB), (masks.shadow, SHADOW_RGB), (masks.cloud, CLOUD_RGB)):
        out[flag] = (*rgb, 255)
    return out


def cloud_masked_image(background: np.ndarray, valid: np.ndarray) -> np.ndarray:
    """RGBA copy of the satellite image; masked pixels are transparent (NoData), never painted as land."""
    out = np.zeros((*background.shape[:2], 4), dtype=np.uint8)
    out[..., :3] = background
    out[..., 3] = np.where(valid, 255, 0)
    return out


def change_map_image(categories: np.ndarray) -> np.ndarray:
    out = _hatch(categories.shape)
    out[categories == CHG_NON_WATER] = NON_WATER_RGB
    out[categories == CHG_PERSISTENT_WATER] = WATER_RGB
    out[categories == CHG_WATER_GAINED] = GAINED_RGB
    out[categories == CHG_WATER_LOST] = LOST_RGB
    return out


def flood_layer_image(flags: np.ndarray, rgb) -> np.ndarray:
    """RGBA single-colour layer; everything else is transparent so layers can be stacked."""
    out = np.zeros((*flags.shape, 4), dtype=np.uint8)
    out[flags] = (*rgb, 255)
    return out


def flood_class_image(classes: np.ndarray, only: np.ndarray | None = None) -> np.ndarray:
    """RGBA map of the exclusive flood classes. Pixels outside the study area (or not in ``only``) are transparent."""
    out = np.zeros((*classes.shape, 4), dtype=np.uint8)
    for code, rgb in FLOOD_CLASS_RGB.items():
        out[classes == code] = (*rgb, 255)
    if only is not None:
        out[~only] = 0
    return out


def flood_overlay_image(background: np.ndarray, classes: np.ndarray, alpha: float = 0.8) -> np.ndarray:
    """Flood classes over the satellite image; dry ground stays visible, outside the study area is dimmed."""
    out = background.astype(np.float32).copy()
    for code, rgb in FLOOD_CLASS_RGB.items():
        if code != FC_DRY:
            here = classes == code
            out[here] = (1 - alpha) * out[here] + alpha * np.array(rgb, dtype=np.float32)
    out[classes == FC_OUTSIDE] *= 0.35
    return out.astype(np.uint8)


def save_png(array: np.ndarray, path, max_side: int | None = 2000) -> tuple[int, int]:
    """Save for display. Downscaling (display only; statistics use the full array) is nearest-neighbour."""
    image = Image.fromarray(array)
    if max_side and max(image.size) > max_side:
        scale = max_side / max(image.size)
        image = image.resize(
            (max(1, round(image.width * scale)), max(1, round(image.height * scale))),
            Image.Resampling.NEAREST,
        )
    image.save(path, format="PNG", optimize=True)
    return image.size
