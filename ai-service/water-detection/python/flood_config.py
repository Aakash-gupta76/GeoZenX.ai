"""Settings and class codes for the JRC historical-water / flood-inundation stage.

Every threshold lives here and is recorded in each result, so regional tuning never needs a change to
the classification code. The defaults are starting points, not calibrated values.
"""

import math
from dataclasses import asdict, dataclass, fields

from satellite_validation import SatelliteInputError

# Exclusive classes: every pixel inside the study area has exactly one.
FC_DRY = 0
FC_PERMANENT = 1
FC_SEASONAL = 2
FC_NEW = 3
FC_NEW_ON_SEASONAL = 4
FC_OTHER_WATER = 5
FC_OUTSIDE = 254  # outside a drawn polygon: in no statistic
FC_UNCERTAIN = 255

JRC_FIRST_YEAR = 1984
JRC_LAST_YEAR = 2021

# name: (minimum, maximum, label)
_LIMITS = {
    "permanent_min_occurrence_pct": (1, 100, "Permanent water occurrence"),
    "permanent_min_months": (1, 12, "Permanent water seasonality (months)"),
    "permanent_min_year_share_pct": (1, 100, "Permanent water share of years"),
    "seasonal_min_recurrence_pct": (1, 100, "Seasonal water recurrence"),
    "seasonal_min_occurrence_pct": (0, 100, "Seasonal water occurrence"),
    "seasonal_min_year_share_pct": (1, 100, "Seasonal water share of years"),
    "recent_years": (1, JRC_LAST_YEAR - JRC_FIRST_YEAR + 1, "Recent-years window"),
    "min_valid_years": (1, JRC_LAST_YEAR - JRC_FIRST_YEAR + 1, "Minimum valid years"),
    "min_observations": (1, 1000, "Minimum JRC observations"),
    "ambiguity_margin": (0, 1, "MNDWI ambiguity margin"),
}
_INTEGERS = ("permanent_min_months", "recent_years", "min_valid_years", "min_observations")


@dataclass(frozen=True)
class FloodConfig:
    # Permanent water: (occurrence AND seasonality) OR share of recent valid years classed permanent.
    permanent_min_occurrence_pct: float = 75.0
    permanent_min_months: int = 10  # JRC "seasonality" describes the year 2021 only
    permanent_min_year_share_pct: float = 80.0
    # Seasonal/recurrent water: (recurrence AND occurrence) OR share of recent valid years with water.
    seasonal_min_recurrence_pct: float = 50.0
    seasonal_min_occurrence_pct: float = 5.0
    seasonal_min_year_share_pct: float = 50.0
    # Yearly classification window ending in 2021; a short window limits errors from migrated channels.
    recent_years: int = 10
    min_valid_years: int = 5
    # Fewer valid Landsat observations than this: the pixel's history counts as missing.
    min_observations: int = 20
    # Gained water with MNDWI this close to the threshold on either date is uncertain. 0 disables it.
    ambiguity_margin: float = 0.05
    # Selects the headline extent only; the inclusive and strict extents are always both produced.
    strict_seasonal_exclusion: bool = False

    def __post_init__(self):
        for name, (low, high, label) in _LIMITS.items():
            try:
                value = float(getattr(self, name))
            except (TypeError, ValueError) as error:
                raise SatelliteInputError(f"{label} must be a number.") from error
            if not math.isfinite(value) or not low <= value <= high:
                raise SatelliteInputError(f"{label} must be between {low:g} and {high:g}.")
            if name in _INTEGERS:
                if value != int(value):
                    raise SatelliteInputError(f"{label} must be a whole number.")
                value = int(value)
            object.__setattr__(self, name, value)
        if self.min_valid_years > self.recent_years:
            raise SatelliteInputError("Minimum valid years cannot exceed the recent-years window.")
        object.__setattr__(self, "strict_seasonal_exclusion", bool(self.strict_seasonal_exclusion))

    @property
    def first_recent_year(self) -> int:
        return JRC_LAST_YEAR - self.recent_years + 1

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict | None) -> "FloodConfig":
        known = {f.name for f in fields(cls)}
        unknown = set(data or {}) - known
        if unknown:
            raise SatelliteInputError(f"Unknown flood setting: {', '.join(sorted(unknown))}.")
        return cls(**(data or {}))
