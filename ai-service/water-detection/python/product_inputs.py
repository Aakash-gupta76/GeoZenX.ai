"""Single-file inputs, one per date:

* a Copernicus Sentinel-2 **L2A .SAFE zip**: bands, acquisition date, product ID, reflectance scale
  and BOA offset are all read from the product itself (nothing is guessed);
* a **multi-band GeoTIFF** (e.g. a Google Earth Engine export): bands are identified from their
  band names; if they have none, the caller must give band numbers (we never guess a band).

Both produce the same ``Scene`` as the manual per-band upload, so everything downstream
(MNDWI, masks, comparison, report) is shared.
"""

import re
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

import numpy as np

from config import ProcessingConfig
from image_preprocessing import (
    Grid, Scene, SceneSpec, _grid_from_info, _rasterio, block_mean, dn_to_reflectance, load_scene,
    raster_info, read_band, reduce_scl_conservative,
)
from satellite_validation import SatelliteInputError, parse_acquisition_date, validate_raster_info

MAX_XML_BYTES = 20 * 1024 * 1024
# Index of a band in the product's BOA_ADD_OFFSET_VALUES_LIST (B1 = 0 ... B8A = 8, B9 = 9, B11 = 10).
BAND_ID_B3, BAND_ID_B11 = "2", "10"


# --------------------------------------------------------------------------- .SAFE zip

def parse_safe_metadata(xml_bytes: bytes) -> dict:
    """Read date, product URI, quantification value and per-band BOA offsets from MTD_MSIL2A.xml."""
    if b"<!ENTITY" in xml_bytes or b"<!DOCTYPE" in xml_bytes.upper():
        raise SatelliteInputError("The product metadata XML contains a DTD/entity declaration and was rejected.")
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError as error:
        raise SatelliteInputError("The product metadata (MTD_MSIL2A.xml) could not be parsed.") from error

    found = {"startTime": None, "productUri": None, "quantification": None, "offsets": {}}
    for element in root.iter():
        tag = element.tag.rsplit("}", 1)[-1]
        text = (element.text or "").strip()
        if tag == "PRODUCT_START_TIME" and text:
            found["startTime"] = text
        elif tag == "PRODUCT_URI" and text:
            found["productUri"] = text
        elif tag == "BOA_QUANTIFICATION_VALUE" and text:
            found["quantification"] = float(text)
        elif tag == "BOA_ADD_OFFSET" and text:
            found["offsets"][element.get("band_id")] = float(text)
    return found


def _find_in_zip(names, band: str, resolutions):
    for resolution in resolutions:
        pattern = re.compile(rf"(^|/)IMG_DATA/R{resolution}/[^/]*_{band}_{resolution}\.jp2$", re.IGNORECASE)
        hits = sorted(n for n in names if pattern.search(n))
        if hits:
            return hits, resolution
    return [], None


def build_safe_spec(zip_path: str, label: str, cfg: ProcessingConfig) -> tuple[SceneSpec, dict]:
    """Locate the bands inside the zip (no extraction) and read the metadata. Returns ``(spec, info)``."""
    role = label.capitalize()
    try:
        archive = zipfile.ZipFile(zip_path)
    except zipfile.BadZipFile as error:
        raise SatelliteInputError(f"{role}: the file is not a valid zip archive.") from error

    with archive:
        names = archive.namelist()
        metadata = [n for n in names if re.search(r"(^|/)MTD_MSIL2A\.xml$", n, re.IGNORECASE)]
        if not metadata:
            if any(re.search(r"(^|/)MTD_MSIL1C\.xml$", n, re.IGNORECASE) for n in names):
                raise SatelliteInputError(
                    f"{role}: this is a Level-1C product (top-of-atmosphere). Level-2A surface "
                    "reflectance is required."
                )
            raise SatelliteInputError(f"{role}: no MTD_MSIL2A.xml found; this is not a Sentinel-2 L2A .SAFE product.")
        info = archive.getinfo(metadata[0])
        if info.file_size > MAX_XML_BYTES:
            raise SatelliteInputError(f"{role}: the product metadata file is unreasonably large.")
        meta = parse_safe_metadata(archive.read(metadata[0]))

    quantification = meta["quantification"] or 10000.0
    if abs(quantification - cfg.reflectance_scale) > 1e-6:
        raise SatelliteInputError(
            f"{role}: the product's quantification value is {quantification:g}, not {cfg.reflectance_scale:g}."
        )
    if not meta["startTime"]:
        raise SatelliteInputError(f"{role}: the product metadata has no acquisition time.")

    offsets = meta["offsets"]
    offset_b3, offset_b11 = offsets.get(BAND_ID_B3), offsets.get(BAND_ID_B11)
    if offset_b3 is None and offset_b11 is None:
        offset, note = 0.0, "No BOA_ADD_OFFSET in the product metadata (processing baseline before 04.00): offset 0."
    elif offset_b3 != offset_b11:
        raise SatelliteInputError(f"{role}: B3 and B11 have different BOA offsets in the metadata; not supported.")
    else:
        offset, note = offset_b3, f"BOA_ADD_OFFSET {offset_b3:g} read from the product metadata (MTD_MSIL2A.xml)."

    warnings = []
    chosen = {}
    for key, band, resolutions in (
        ("green", "B03", ("10m", "20m")), ("swir", "B11", ("20m",)), ("scl", "SCL", ("20m",)),
        ("red", "B04", ("10m",)), ("blue", "B02", ("10m",)),
    ):
        hits, resolution = _find_in_zip(names, band, resolutions)
        if not hits:
            if key in ("green", "swir"):
                if any(re.search(r"IMG_DATA/[^/]*_B03\.jp2$", n, re.IGNORECASE) for n in names):
                    raise SatelliteInputError(f"{role}: this looks like a Level-1C product; Level-2A is required.")
                raise SatelliteInputError(f"{role}: band {band} was not found in the product.")
            continue
        if len(hits) > 1:
            warnings.append(f"{role}: {len(hits)} granules found for {band}; the first ({hits[0].split('/')[-3] if hits[0].count('/') >= 3 else hits[0]}) was used.")
        if key == "green" and resolution != "10m":
            warnings.append(f"{role}: B03 was only available at {resolution}; it is used as-is.")
        chosen[key] = "/vsizip/" + Path(zip_path).resolve().as_posix() + "/" + hits[0]

    spec = SceneSpec(
        label=label, green_path=chosen["green"], swir_path=chosen["swir"], scl_path=chosen.get("scl"),
        red_path=chosen.get("red"), blue_path=chosen.get("blue"),
        acquisition_date=meta["startTime"][:10], product_id=meta["productUri"], boa_offset=offset,
    )
    return spec, {"offsetNote": note, "warnings": warnings}


def load_safe_scene(zip_path: str, label: str, cfg: ProcessingConfig) -> Scene:
    spec, info = build_safe_spec(zip_path, label, cfg)
    scene = load_scene(spec, cfg)
    scene.meta["boaOffsetNote"] = info["offsetNote"]
    scene.meta["inputKind"] = "copernicus_safe_zip"
    scene.warnings = info["warnings"] + scene.warnings
    return scene


# --------------------------------------------------------------------------- multi-band GeoTIFF

# value_type -> (BOA offset to add before scaling, divisor, explanation)
VALUE_TYPES = {
    "harmonized": (0.0, 10000.0, "Digital numbers with no offset (e.g. Google Earth Engine COPERNICUS/S2_SR_HARMONIZED): reflectance = DN / 10000."),
    "raw_1000": (-1000.0, 10000.0, "Digital numbers that still include the +1000 baseline-04.00 offset: reflectance = (DN - 1000) / 10000."),
    "reflectance": (0.0, 1.0, "Values are already surface reflectance (0-1); no scaling applied."),
}

_ROLE_CODES = {"green": "3", "swir": "11", "red": "4", "blue": "2", "scl": "SCL"}


def _band_code(description) -> str | None:
    if not description:
        return None
    text = str(description).strip().upper().replace(" ", "_")
    if text in ("SCL", "SCENE_CLASSIFICATION", "SCENE_CLASSIFICATION_LAYER"):
        return "SCL"
    match = re.fullmatch(r"B0?(\d{1,2}A?)", text)
    return match.group(1) if match else None


def detect_stack_bands(descriptions, count: int, overrides: dict | None = None) -> dict:
    """Map roles (green, swir, scl, red, blue) to 1-based band indices.

    Uses band names (B3 / B03, B11, SCL, B4, B2); user-given numbers override names. Never guesses.
    """
    overrides = {k: v for k, v in (overrides or {}).items() if v is not None}
    by_code: dict[str, list[int]] = {}
    for index, description in enumerate(descriptions or (), start=1):
        code = _band_code(description)
        if code:
            by_code.setdefault(code, []).append(index)

    result = {}
    for role, code in _ROLE_CODES.items():
        if role in overrides:
            number = overrides[role]
            if not isinstance(number, int) or not 1 <= number <= count:
                raise SatelliteInputError(f"Band number for {role} must be between 1 and {count}.")
            result[role] = number
            continue
        hits = by_code.get(code, [])
        if len(hits) > 1:
            raise SatelliteInputError(
                f"Band name for {role} (B{code}) appears {len(hits)} times (bands {hits}); enter the band number."
            )
        if hits:
            result[role] = hits[0]

    missing = [r for r in ("green", "swir") if r not in result]
    if missing:
        names = [str(d) for d in (descriptions or ()) if d] or ["(no band names stored in the file)"]
        raise SatelliteInputError(
            "Could not identify " + " and ".join("B3 (Green)" if r == "green" else "B11 (SWIR-1)" for r in missing)
            + f" from the band names. Names found: {', '.join(names)}. File has {count} band(s): "
            "enter the band numbers manually."
        )
    numbers = list(result.values())
    if len(set(numbers)) != len(numbers):
        raise SatelliteInputError("The same band number was assigned to two different roles.")
    return result


def _plausibility_warnings(green_reflectance, role, value_type) -> list[str]:
    finite = green_reflectance[np.isfinite(green_reflectance)]
    if finite.size < 100:
        return []
    p99 = float(np.percentile(finite, 99))
    if p99 > 1.5:
        return [f"{role}: B3 reflectance looks too high (99th percentile {p99:.2f}); the 'pixel values are' choice "
                f"('{value_type}') may be wrong."]
    if p99 < 0.01:
        return [f"{role}: B3 reflectance looks too low (99th percentile {p99:.4f}); the values may already be "
                f"reflectance or scaled twice (choice: '{value_type}')."]
    return []


def load_stack_scene(path: str, label: str, cfg: ProcessingConfig, acquisition_date=None, product_id=None,
                     value_type: str = "harmonized", band_overrides: dict | None = None) -> Scene:
    role = label.capitalize()
    if value_type not in VALUE_TYPES:
        raise SatelliteInputError(f"Unknown pixel value type '{value_type}'.")
    offset, divisor, value_note = VALUE_TYPES[value_type]
    acquisition = parse_acquisition_date(acquisition_date, role)

    rasterio, _, _ = _rasterio()
    try:
        with rasterio.open(path) as dataset:
            info = raster_info(dataset)
            descriptions, count = dataset.descriptions, dataset.count
    except rasterio.errors.RasterioIOError as error:
        raise SatelliteInputError(f"{role}: the file is not a readable GeoTIFF.") from error
    validate_raster_info(info, role, allow_multiband=True)

    bands = detect_stack_bands(descriptions, count, band_overrides)
    if "scl" not in bands and not cfg.allow_missing_scl:
        raise SatelliteInputError(
            f"{role}: no SCL (cloud/shadow) band found, so clouds cannot be masked. Include the SCL band in the "
            "export or enter its band number."
        )

    nodata = info["nodata"] if info["nodata"] is not None else 0
    warnings: list[str] = []

    def reflectance(role_key: str, name: str):
        dn, band_info, w = read_band(path, bands[role_key], f"{role} {name}", allow_multiband=True)
        warnings.extend(w)
        return dn_to_reflectance(dn, divisor, offset, nodata_dn=nodata)

    green = reflectance("green", "B3")
    swir = reflectance("swir", "B11")
    warnings += _plausibility_warnings(green, role, value_type)

    scl = None
    if "scl" in bands:
        raw, _, w = read_band(path, bands["scl"], f"{role} SCL", allow_multiband=True)
        warnings += w
        scl = np.clip(np.rint(np.nan_to_num(raw.astype(np.float64), nan=0.0)), 0, 255).astype(np.uint8)
    else:
        warnings.append(f"{role}: no SCL band; clouds and shadows were NOT masked.")

    rgb = None
    if "red" in bands and "blue" in bands:
        rgb = np.stack([reflectance("red", "B4"), green, reflectance("blue", "B2")], axis=-1)
    elif "red" in bands or "blue" in bands:
        warnings.append(f"{role}: both B4 and B2 are needed for true colour; showing B3 greyscale instead.")

    grid = _grid_from_info(info)
    pixel = abs(info["transform"][0])
    target = cfg.grid_resolution_m
    factor = round(target / pixel) if pixel < target else 1
    if factor >= 2 and abs(pixel * factor - target) <= 0.01 * target:
        green, swir = block_mean(green, factor), block_mean(swir, factor)
        if rgb is not None:
            rgb = block_mean(rgb, factor)
        if scl is not None:
            scl = reduce_scl_conservative(scl, factor, cfg.invalid_scl_classes())
        t = grid.transform
        grid = Grid(grid.crs_wkt, (t[0] * factor, t[1], t[2], t[3], t[4] * factor, t[5]),
                    green.shape[1], green.shape[0])
        warnings.append(
            f"{role}: the file is {pixel:g} m; it was reduced to the {target:g} m grid by area average "
            "(a cell is valid only if all sub-pixels are valid; a cloud in any sub-pixel masks the cell). "
            "If B11 was resampled by the exporter, its native resolution is 20 m."
        )
    elif abs(pixel - target) > 0.01 * target:
        warnings.append(f"{role}: pixel size is {pixel:g} m, not {target:g} m; the file's own grid is used.")

    described = lambda key: f"band {bands[key]}" + (f" ('{descriptions[bands[key] - 1]}')" if descriptions[bands[key] - 1] else "")  # noqa: E731
    return Scene(
        label=label, green=green, swir=swir, scl=scl, rgb=rgb, grid=grid,
        meta={
            "acquisitionDate": acquisition.isoformat() if acquisition else None,
            "productId": product_id or None,
            "boaOffset": offset,
            "boaOffsetNote": f"{value_note} (chosen by the user; not stored in the file).",
            "inputKind": "multiband_geotiff",
            "sourceFiles": {
                "B03": f"{Path(path).name} {described('green')}", "B11": f"{Path(path).name} {described('swir')}",
                "SCL": f"{Path(path).name} {described('scl')}" if scl is not None else None,
            },
        },
        warnings=warnings,
    )
