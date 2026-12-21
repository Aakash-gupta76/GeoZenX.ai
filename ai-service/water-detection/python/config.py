"""Constants and processing configuration for the Sentinel-2 MNDWI module.

Everything scientifically relevant that a user may want to change lives here, so it can be
recorded verbatim in every result and in the PDF report.
"""

from dataclasses import dataclass, asdict

# Mask state codes. The three states are deliberately distinct: invalid pixels are never
# folded into "non-water".
NON_WATER = 0
WATER = 1
INVALID = 255

# Sentinel-2 L2A Scene Classification Layer (SCL) classes.
SCL_NO_DATA = 0
SCL_SATURATED = 1
SCL_DARK_AREA = 2
SCL_CLOUD_SHADOW = 3
SCL_WATER = 6  # not used to build the mask; only usable as an independent cross-check
SCL_UNCLASSIFIED = 7
SCL_CLOUD_MEDIUM = 8
SCL_CLOUD_HIGH = 9
SCL_THIN_CIRRUS = 10
SCL_SNOW_ICE = 11

DEFAULT_SCL_INVALID = (
    SCL_NO_DATA,
    SCL_SATURATED,
    SCL_CLOUD_SHADOW,
    SCL_CLOUD_MEDIUM,
    SCL_CLOUD_HIGH,
    SCL_THIN_CIRRUS,
)

# Processing baseline 04.00 (25 Jan 2022 onward) adds a +1000 DN offset to L2A bands.
BOA_OFFSET_BASELINE_04 = -1000.0
BASELINE_04_START = "2022-01-25"

MAX_UPLOAD_BYTES = 400 * 1024 * 1024  # per file, enforced by the API layer
MAX_ARCHIVE_BYTES = 1536 * 1024 * 1024  # Copernicus L2A .SAFE zip (full tiles are ~0.6-1 GB)

FORMULA = "MNDWI = (B3 - B11) / (B3 + B11)"


@dataclass(frozen=True)
class ProcessingConfig:
    # Water decision threshold. 0.0 is only a starting point; it must be validated locally.
    threshold: float = 0.0
    # Common analysis grid: the native resolution of B11.
    grid_resolution_m: float = 20.0
    reflectance_scale: float = 10000.0
    # True when the supplied bands are already surface reflectance (0..1), not DN.
    input_is_reflectance: bool = False
    # Below this valid-pixel fraction a scene (or the joint overlap) is reported as insufficient.
    min_valid_fraction: float = 0.5
    scl_invalid_classes: tuple = DEFAULT_SCL_INVALID
    # Snow/ice (SCL 11) and unclassified (SCL 7) are masked by default (conservative: both can be
    # mistaken for water/non-water). Dark-area pixels (SCL 2) are kept unless asked otherwise.
    mask_snow_ice: bool = True
    mask_unclassified: bool = True
    mask_dark_area: bool = False
    # If False, a missing SCL layer is an error (no cloud masking is not silently accepted).
    allow_missing_scl: bool = False
    # Denominator guard for the MNDWI division.
    epsilon: float = 1e-6

    def invalid_scl_classes(self) -> tuple:
        classes = set(self.scl_invalid_classes)
        if self.mask_snow_ice:
            classes.add(SCL_SNOW_ICE)
        if self.mask_unclassified:
            classes.add(SCL_UNCLASSIFIED)
        if self.mask_dark_area:
            classes.add(SCL_DARK_AREA)
        return tuple(sorted(classes))

    def to_dict(self) -> dict:
        data = asdict(self)
        data["scl_invalid_classes"] = list(self.invalid_scl_classes())
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "ProcessingConfig":
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        if "scl_invalid_classes" in known:
            known["scl_invalid_classes"] = tuple(known["scl_invalid_classes"])
        return cls(**known)
