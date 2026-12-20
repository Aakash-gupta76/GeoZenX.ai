"""Input validation. Works on plain dicts so it is testable without rasterio."""

import math
from datetime import date

from config import BASELINE_04_START, BOA_OFFSET_BASELINE_04


class SatelliteInputError(ValueError):
    """Raised for unusable or scientifically unsafe input (maps to HTTP 422)."""


def validate_threshold(value) -> float:
    try:
        threshold = float(value)
    except (TypeError, ValueError) as error:
        raise SatelliteInputError("The MNDWI threshold must be a number.") from error
    if not math.isfinite(threshold) or not -1.0 <= threshold <= 1.0:
        raise SatelliteInputError("The MNDWI threshold must be between -1 and +1.")
    return threshold


def parse_acquisition_date(value, label: str):
    """Return a ``datetime.date`` or None when not provided. Invalid text is an error."""
    if value is None or str(value).strip() == "":
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError as error:
        raise SatelliteInputError(
            f"{label} acquisition date must be ISO formatted (YYYY-MM-DD)."
        ) from error


def resolve_boa_offset(acquisition: date | None, explicit) -> tuple[float, str]:
    """Return ``(offset_dn, note)``.

    An explicit value always wins. Otherwise the offset is inferred from the acquisition date
    (processing baseline 04.00 started 2022-01-25). Reprocessed archive products can break this
    rule, so the inference is reported in the result and the report.
    """
    if explicit is not None and str(explicit).strip() != "":
        try:
            offset = float(explicit)
        except ValueError as error:
            raise SatelliteInputError("BOA offset must be a number (e.g. -1000 or 0).") from error
        return offset, "BOA offset supplied explicitly."
    if acquisition is None:
        raise SatelliteInputError(
            "Provide either the acquisition date or an explicit BOA offset: the reflectance "
            "offset depends on the Sentinel-2 processing baseline."
        )
    if acquisition >= date.fromisoformat(BASELINE_04_START):
        return BOA_OFFSET_BASELINE_04, (
            "BOA offset -1000 inferred from the acquisition date (processing baseline 04.00 "
            "or later). Confirm against the product metadata."
        )
    return 0.0, (
        "BOA offset 0 inferred from the acquisition date (before baseline 04.00). Confirm "
        "against the product metadata; reprocessed products may differ."
    )


def validate_raster_info(info: dict, role: str, allow_multiband: bool = False) -> list[str]:
    """Validate raster metadata for one band file. Returns non-fatal warnings."""
    warnings = []
    if not info.get("crs"):
        raise SatelliteInputError(f"{role}: the raster has no coordinate reference system (CRS).")
    if not info.get("transform"):
        raise SatelliteInputError(f"{role}: the raster has no georeferencing transform.")
    if info.get("width", 0) < 2 or info.get("height", 0) < 2:
        raise SatelliteInputError(f"{role}: the raster is too small to analyse.")

    count = info.get("count", 1)
    if count >= 3 and info.get("dtype") == "uint8":
        raise SatelliteInputError(
            f"{role}: this looks like an 8-bit RGB image. MNDWI needs real Sentinel-2 "
            "reflectance bands (B3 and B11); a rendered RGB image cannot be used."
        )
    if count > 1 and not allow_multiband:
        raise SatelliteInputError(
            f"{role}: the file has {count} bands. Upload the single band, or choose the band "
            "index explicitly."
        )
    return warnings


def check_resolution(info: dict, nominal_m: float, role: str) -> list[str]:
    res = info.get("resolution")
    if not res:
        return []
    if abs(res[0] - nominal_m) > 0.05 * nominal_m:
        return [
            f"{role}: pixel size is {res[0]:g} m but the nominal Sentinel-2 resolution is "
            f"{nominal_m:g} m. Check that the right band was supplied."
        ]
    return []
