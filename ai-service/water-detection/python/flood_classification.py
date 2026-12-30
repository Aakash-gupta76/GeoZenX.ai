"""Flood-inundation classification from the existing water masks plus JRC history (numpy only).

Input masks are the three-state MNDWI masks of ``water_mask.classify_water``; the before/after change
comes from ``comparison.change_categories``. Nothing here recomputes MNDWI or cloud masking.
"""

from dataclasses import dataclass, replace

import numpy as np

from comparison import CHG_INVALID, CHG_PERSISTENT_WATER, CHG_WATER_GAINED, change_categories
from config import WATER
from flood_config import (
    FC_DRY, FC_NEW, FC_NEW_ON_SEASONAL, FC_OTHER_WATER, FC_OUTSIDE, FC_PERMANENT, FC_SEASONAL, FC_UNCERTAIN, FloodConfig,
)

CLASS_NAMES = {
    "permanentWater": FC_PERMANENT,
    "seasonalZone": FC_SEASONAL,
    "newInundation": FC_NEW,
    "newInundationOnSeasonal": FC_NEW_ON_SEASONAL,
    "otherPreEventWater": FC_OTHER_WATER,
    "dry": FC_DRY,
    "uncertain": FC_UNCERTAIN,
}
SENSITIVITY_PCT = (30.0, 50.0, 70.0)


@dataclass
class JrcLayers:
    """JRC history on the analysis grid. Yearly counts cover the configured recent window."""

    occurrence: np.ndarray   # %, 0 where water was never detected
    seasonality: np.ndarray  # months with water in 2021
    recurrence: np.ndarray   # %
    valid_years: np.ndarray
    permanent_years: np.ndarray
    seasonal_years: np.ndarray
    observations: np.ndarray  # valid Landsat observations 1984-2021


@dataclass
class HistoricalWater:
    permanent: np.ndarray
    seasonal: np.ndarray  # never overlaps permanent
    missing: np.ndarray   # too few JRC observations to say anything


@dataclass
class FloodMaps:
    classes: np.ndarray
    history: HistoricalWater
    ambiguous: np.ndarray        # uncertain because MNDWI is close to the threshold
    history_missing: np.ndarray  # uncertain because the JRC record is too thin
    joint_valid: np.ndarray      # valid on both dates, inside the study area

    @property
    def inclusive(self) -> np.ndarray:
        return np.isin(self.classes, (FC_NEW, FC_NEW_ON_SEASONAL))

    @property
    def strict(self) -> np.ndarray:
        return self.classes == FC_NEW


def historical_water(jrc: JrcLayers, cfg: FloodConfig) -> HistoricalWater:
    years = jrc.valid_years.astype(np.float32)
    enough_years = years >= cfg.min_valid_years
    divisor = np.maximum(years, 1)
    permanent_share = 100.0 * jrc.permanent_years / divisor
    wet_share = 100.0 * (jrc.permanent_years.astype(np.float32) + jrc.seasonal_years) / divisor

    missing = jrc.observations < cfg.min_observations
    permanent = ~missing & (
        ((jrc.occurrence >= cfg.permanent_min_occurrence_pct) & (jrc.seasonality >= cfg.permanent_min_months))
        | (enough_years & (permanent_share >= cfg.permanent_min_year_share_pct))
    )
    seasonal = ~missing & ~permanent & (
        ((jrc.recurrence >= cfg.seasonal_min_recurrence_pct) & (jrc.occurrence >= cfg.seasonal_min_occurrence_pct))
        | (enough_years & (wet_share >= cfg.seasonal_min_year_share_pct))
    )
    return HistoricalWater(permanent, seasonal, missing)


def classify_flood(mask_before, mask_after, mndwi_before, mndwi_after, threshold: float,
                   jrc: JrcLayers, inside: np.ndarray, cfg: FloodConfig) -> FloodMaps:
    """Assign one class per pixel. Later assignments below have higher precedence."""
    change = change_categories(mask_before, mask_after)
    history = historical_water(jrc, cfg)
    if history.permanent.shape != change.shape or inside.shape != change.shape:
        raise ValueError("JRC layers, study-area mask and water masks must share a grid.")

    gained = change == CHG_WATER_GAINED
    if cfg.ambiguity_margin > 0:
        with np.errstate(invalid="ignore"):
            near = (np.abs(mndwi_before - threshold) < cfg.ambiguity_margin) | (
                np.abs(mndwi_after - threshold) < cfg.ambiguity_margin)
    else:
        near = np.zeros(change.shape, dtype=bool)
    candidate = gained & ~history.permanent & inside
    history_missing = candidate & history.missing
    ambiguous = candidate & near & ~history.missing

    classes = np.full(change.shape, FC_DRY, dtype=np.uint8)
    classes[change == CHG_PERSISTENT_WATER] = FC_OTHER_WATER
    classes[history.seasonal] = FC_SEASONAL
    classes[gained] = FC_NEW
    classes[gained & history.seasonal] = FC_NEW_ON_SEASONAL
    classes[history_missing | ambiguous] = FC_UNCERTAIN
    classes[history.permanent] = FC_PERMANENT
    classes[change == CHG_INVALID] = FC_UNCERTAIN
    classes[~inside] = FC_OUTSIDE
    return FloodMaps(classes, history, ambiguous, history_missing, (change != CHG_INVALID) & inside)


def flood_statistics(maps: FloodMaps, mask_before, mask_after, inside, pixel_area_m2: float,
                     min_valid_fraction: float) -> dict:
    """Areas inside the study area. ``layers`` may overlap; ``breakdown`` is exclusive and sums to the AOI."""
    km2 = pixel_area_m2 / 1e6
    aoi = int(np.count_nonzero(inside))
    joint = int(np.count_nonzero(maps.joint_valid))
    fraction = joint / aoi if aoi else 0.0
    sufficient = joint > 0 and fraction >= min_valid_fraction

    def area(flags):
        return int(np.count_nonzero(flags & inside)) * km2

    def pct(value, base):
        return 100.0 * value / base if base else None

    inclusive, strict = area(maps.inclusive), area(maps.strict)
    change_only = {
        "waterBeforeKm2": area(mask_before == WATER),
        "waterAfterKm2": area(mask_after == WATER),
        "newInundationInclusiveKm2": inclusive,
        "newInundationOnSeasonalKm2": area(maps.classes == FC_NEW_ON_SEASONAL),
        "strictFloodKm2": strict,
        "inclusivePercentOfAoi": pct(inclusive, aoi * km2),
        "strictPercentOfAoi": pct(strict, aoi * km2),
        "inclusivePercentOfValid": pct(inclusive, joint * km2),
        "strictPercentOfValid": pct(strict, joint * km2),
    }
    if not sufficient:  # same convention as comparison.compare_masks: withhold, do not estimate
        change_only = dict.fromkeys(change_only)
    breakdown = {name: int(np.count_nonzero(maps.classes == code)) for name, code in CLASS_NAMES.items()}
    return {
        "status": "ok" if sufficient else "insufficient_valid_data",
        "aoiPixels": aoi,
        "aoiAreaKm2": aoi * km2,
        "jointValidPixels": joint,
        "jointValidAreaKm2": joint * km2,
        "jointValidFraction": fraction,
        "minValidFraction": min_valid_fraction,
        "layers": {
            **change_only,
            "historicalPermanentKm2": area(maps.history.permanent),
            "historicalSeasonalKm2": area(maps.history.seasonal),
            "uncertainKm2": area(maps.classes == FC_UNCERTAIN),
            "uncertainInvalidObservationKm2": (aoi - joint) * km2,
            "uncertainAmbiguousKm2": area(maps.ambiguous),
            "uncertainMissingHistoryKm2": area(maps.history_missing),
        },
        "breakdown": {
            name: {"pixels": count, "km2": count * km2, "percentOfAoi": pct(count, aoi)}
            for name, count in breakdown.items()
        } if sufficient else None,
    }


def seasonal_sensitivity(classify, cfg: FloodConfig, pixel_area_m2: float) -> list[dict]:
    """Flood areas when the recurrence and wet-year thresholds are moved together.

    ``classify`` maps a ``FloodConfig`` to ``FloodMaps``.
    """
    km2 = pixel_area_m2 / 1e6
    rows = []
    for level in SENSITIVITY_PCT:
        maps = classify(replace(cfg, seasonal_min_recurrence_pct=level, seasonal_min_year_share_pct=level))
        rows.append({
            "seasonalThresholdPercent": level,
            "historicalSeasonalKm2": int(np.count_nonzero(maps.history.seasonal & (maps.classes != FC_OUTSIDE))) * km2,
            "inclusiveKm2": int(np.count_nonzero(maps.inclusive)) * km2,
            "strictKm2": int(np.count_nonzero(maps.strict)) * km2,
        })
    return rows
