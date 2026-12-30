"""Automatic Sentinel-2 L2A acquisition from Google Earth Engine.

Search: every candidate scene in the date window is scored over the *actual AOI* from its Scene
Classification Layer (SCL), using the same invalid classes the MNDWI pipeline will mask.
Download: B3, B11 and SCL are exported as three single-band GeoTIFFs on B11's native 20 m grid
(B3 area-averaged from 10 m, SCL nearest neighbour) and then handed to the existing
``load_scene`` / ``run_analysis``. No MNDWI or masking logic lives here.

Collection: COPERNICUS/S2_SR_HARMONIZED. Its DNs already have the processing-baseline-04.00
+1000 offset removed, so the scene is always loaded with ``boa_offset=0``.
"""

import re
import threading
import time
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from config import ProcessingConfig
from gee_client import get_ee
from image_preprocessing import Scene, SceneSpec, load_scene
from satellite_validation import SatelliteInputError

COLLECTION = "COPERNICUS/S2_SR_HARMONIZED"
IMAGE_ID = re.compile(r"^COPERNICUS/S2_SR_HARMONIZED/[0-9A-Za-z_]{20,60}$")

TARGET_RESOLUTION_M = 20
MAX_AOI_SIDE_KM = 25.0          # direct download (getDownloadURL) only; larger AOIs need an export task
MAX_DOWNLOAD_BYTES = 48 * 1024 * 1024
DEFAULT_WINDOW_DAYS = 5
MAX_WINDOW_DAYS = 15
MAX_CANDIDATES = 40
RETURNED_CANDIDATES = 5
DAY_PENALTY = 0.5               # ranking: usable% minus 0.5 per day away from the requested date
CACHE_TTL_S = 600

_cache: dict = {}
_cache_lock = threading.Lock()


# ------------------------------------------------------------------ AOI and dates (pure python)

@dataclass(frozen=True)
class Aoi:
    geometry: dict  # GeoJSON Polygon / MultiPolygon, lon/lat
    bounds: tuple   # (west, south, east, north)
    width_km: float
    height_km: float


def _iter_positions(coords):
    if coords and isinstance(coords[0], (int, float)):
        yield coords
    else:
        for item in coords:
            yield from _iter_positions(item)


def _polygon_from_bbox(west, south, east, north) -> dict:
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def parse_aoi(raw) -> Aoi:
    """Accept ``{"bbox": [w, s, e, n]}``, a GeoJSON geometry, Feature or one-feature FeatureCollection."""
    if not isinstance(raw, dict):
        raise SatelliteInputError("The study area must be a bounding box or a GeoJSON polygon.")
    if "bbox" in raw and "type" not in raw:
        try:
            west, south, east, north = [float(v) for v in raw["bbox"]]
        except (TypeError, ValueError) as error:
            raise SatelliteInputError("bbox must be four numbers: west, south, east, north.") from error
        geometry = _polygon_from_bbox(west, south, east, north)
    else:
        geometry = raw
        if geometry.get("type") == "FeatureCollection":
            features = geometry.get("features") or []
            if len(features) != 1:
                raise SatelliteInputError("Provide exactly one polygon feature as the study area.")
            geometry = features[0]
        if geometry.get("type") == "Feature":
            geometry = geometry.get("geometry") or {}
        if geometry.get("type") not in ("Polygon", "MultiPolygon") or not geometry.get("coordinates"):
            raise SatelliteInputError("The study area must be a GeoJSON Polygon or MultiPolygon.")

    try:
        positions = [(float(p[0]), float(p[1])) for p in _iter_positions(geometry["coordinates"])]
    except (TypeError, ValueError, IndexError) as error:
        raise SatelliteInputError("The study area coordinates are not valid numbers.") from error
    if len(positions) < 4:
        raise SatelliteInputError("The study area polygon needs at least three distinct corners.")
    lons, lats = [p[0] for p in positions], [p[1] for p in positions]
    west, east, south, north = min(lons), max(lons), min(lats), max(lats)
    if not (-180 <= west < east <= 180 and -90 <= south < north <= 90):
        raise SatelliteInputError(
            "The study area must be in longitude/latitude (WGS84) with west < east and south < north."
        )
    import math

    mid_lat = (south + north) / 2
    width_km = (east - west) * 111.32 * math.cos(math.radians(mid_lat))
    height_km = (north - south) * 110.57
    if width_km > MAX_AOI_SIDE_KM or height_km > MAX_AOI_SIDE_KM:
        raise SatelliteInputError(
            f"The study area is about {width_km:.0f} x {height_km:.0f} km; direct download supports at most "
            f"{MAX_AOI_SIDE_KM:g} x {MAX_AOI_SIDE_KM:g} km. Draw a smaller area (larger areas need an Earth "
            "Engine export task, which is not enabled)."
        )
    if width_km < 0.1 or height_km < 0.1:
        raise SatelliteInputError("The study area is too small (under 100 m).")
    return Aoi(geometry, (west, south, east, north), width_km, height_km)


def parse_request_dates(start, end, label: str, window_days) -> tuple[date, date, int]:
    """Return ``(start, end, window)``. ``end`` defaults to ``start`` (a single requested date)."""
    try:
        first = date.fromisoformat(str(start).strip()[:10])
        last = date.fromisoformat(str(end).strip()[:10]) if end else first
    except ValueError as error:
        raise SatelliteInputError(f"{label} date must be ISO formatted (YYYY-MM-DD).") from error
    if last < first:
        raise SatelliteInputError(f"{label} end date is before its start date.")
    if (last - first).days > 31:
        raise SatelliteInputError(f"{label} date range may not exceed 31 days.")
    if first > datetime.now(timezone.utc).date():
        raise SatelliteInputError(f"{label} date is in the future.")
    try:
        window = int(window_days)
    except (TypeError, ValueError) as error:
        raise SatelliteInputError("The search window must be a whole number of days.") from error
    if not 0 <= window <= MAX_WINDOW_DAYS:
        raise SatelliteInputError(f"The search window must be between 0 and {MAX_WINDOW_DAYS} days.")
    return first, last, window


def day_distance(acquired: date, first: date, last: date) -> int:
    if acquired < first:
        return (first - acquired).days
    if acquired > last:
        return (acquired - last).days
    return 0


# ------------------------------------------------------------------ scoring (pure python)

def scene_quality(counts: dict, min_valid_fraction: float) -> dict:
    """Turn SCL pixel counts over the AOI into percentages.

    ``cloudPct``/``shadowPct``/``validPct`` are over pixels that have data (SCL != 0), matching the
    pipeline's statistics; ``usablePct`` is clear pixels over the WHOLE AOI, so a scene covering only
    part of the AOI cannot look better than it is.
    """
    total = float(counts.get("total") or 0)
    covered = float(counts.get("covered") or 0)

    def pct(value, base):
        return round(100.0 * float(value or 0) / base, 2) if base > 0 else None

    usable = pct(counts.get("valid"), total) or 0.0
    return {
        "aoiCoveragePct": pct(covered, total) or 0.0,
        "cloudPct": pct(counts.get("cloud"), covered),
        "shadowPct": pct(counts.get("shadow"), covered),
        "otherInvalidPct": pct(counts.get("other"), covered),
        "validPct": pct(counts.get("valid"), covered),
        "usablePct": usable,
        "tooCloudy": usable / 100.0 < min_valid_fraction,
    }


def rank_candidates(candidates: list[dict]) -> list[dict]:
    """Best first: usable coverage minus a small penalty per day away from the requested date."""
    for c in candidates:
        c["score"] = round(c["usablePct"] - DAY_PENALTY * c["daysFromRequest"], 2)
    ranked = sorted(candidates, key=lambda c: (-c["score"], c["daysFromRequest"], c["acquisitionDate"]))
    for index, c in enumerate(ranked):
        c["recommended"] = index == 0
    return ranked


# ------------------------------------------------------------------ Earth Engine calls

def _ee_geometry(ee, aoi: Aoi):
    return ee.Geometry(aoi.geometry, None, False)


def _counts_feature(ee, geometry, invalid_classes):
    def per_image(image):
        # sameFootprint=False: ground outside the tile must count as "no data" (0). The default only fills
        # holes inside the footprint, so a tile covering half the AOI would report 100 % coverage.
        scl = image.select("SCL").unmask(0, False)
        invalid = ee.Image(0)
        for code in invalid_classes:
            invalid = invalid.Or(scl.eq(code))
        covered = scl.neq(0)
        cloud = invalid.And(scl.eq(8).Or(scl.eq(9)).Or(scl.eq(10)))
        shadow = invalid.And(scl.eq(3))
        nodata = scl.eq(0)
        other = invalid.And(cloud.Not()).And(shadow.Not()).And(nodata.Not())
        valid = invalid.Not()
        stack = ee.Image.cat([
            scl.gte(0), covered, cloud, shadow, other, valid,
        ]).rename(["total", "covered", "cloud", "shadow", "other", "valid"])
        sums = stack.reduceRegion(
            reducer=ee.Reducer.sum(), geometry=geometry, scale=TARGET_RESOLUTION_M,
            maxPixels=int(1e9), tileScale=2,
        )
        info = ee.Dictionary({
            "id": ee.String(COLLECTION + "/").cat(image.id()), "time": image.get("system:time_start"),
            "mgrsTile": image.get("MGRS_TILE"), "baseline": image.get("PROCESSING_BASELINE"),
            "sceneCloudPct": image.get("CLOUDY_PIXEL_PERCENTAGE"),
        })
        return ee.Feature(None, ee.Dictionary(sums).combine(info))

    return per_image


def _candidate(props: dict, first: date, last: date, min_valid_fraction: float) -> dict:
    acquired = datetime.fromtimestamp(props["time"] / 1000.0, tz=timezone.utc)
    counts = {k: props.get(k) for k in ("total", "covered", "cloud", "shadow", "other", "valid")}
    quality = scene_quality(counts, min_valid_fraction)
    return {
        "imageId": props["id"],
        "sceneId": props["id"].rsplit("/", 1)[-1],
        "acquisitionDate": acquired.date().isoformat(),
        "acquisitionTime": acquired.isoformat(),
        "daysFromRequest": day_distance(acquired.date(), first, last),
        "mgrsTile": props.get("mgrsTile"),
        "processingBaseline": props.get("baseline"),
        "sceneCloudPct": None if props.get("sceneCloudPct") is None else round(float(props["sceneCloudPct"]), 2),
        **quality,
    }


def search_images(aoi: Aoi, start, end, label: str, window_days, cfg: ProcessingConfig) -> dict:
    """Score every scene in ``[start - window, end + window]`` over the AOI. One Earth Engine call."""
    first, last, window = parse_request_dates(start, end, label, window_days)
    classes = tuple(cfg.invalid_scl_classes())
    key = (str(aoi.geometry), first, last, window, classes, cfg.min_valid_fraction)
    with _cache_lock:
        hit = _cache.get(key)
        if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
            return hit[1]

    ee = get_ee()
    geometry = _ee_geometry(ee, aoi)
    begin = first - timedelta(days=window)
    finish = last + timedelta(days=window + 1)  # filterDate end is exclusive
    collection = (
        ee.ImageCollection(COLLECTION).filterBounds(geometry)
        .filterDate(begin.isoformat(), finish.isoformat())
        .sort("system:time_start").limit(MAX_CANDIDATES)
    )
    try:
        features = ee.FeatureCollection(collection.map(_counts_feature(ee, geometry, classes))).getInfo()["features"]
    except Exception as error:  # ee.EEException, network errors
        raise _translate(error) from error

    candidates = [_candidate(f["properties"], first, last, cfg.min_valid_fraction) for f in features]
    candidates = [c for c in candidates if c["aoiCoveragePct"] > 0]
    ranked = rank_candidates(candidates)
    result = {
        "label": label,
        "requested": {"start": first.isoformat(), "end": last.isoformat(), "windowDays": window},
        "searched": {"from": begin.isoformat(), "to": (finish - timedelta(days=1)).isoformat()},
        "candidateCount": len(ranked),
        "candidates": ranked[:RETURNED_CANDIDATES],
        "selected": ranked[0] if ranked else None,
    }
    if not ranked:
        result["warning"] = (
            f"No Sentinel-2 Level-2A image covers this area between {begin} and {finish - timedelta(days=1)}. "
            "Choose another date or widen the search window; no image from another period is substituted."
        )
    elif ranked[0]["tooCloudy"]:
        result["warning"] = (
            f"The best available image ({ranked[0]['acquisitionDate']}) has only {ranked[0]['usablePct']:.1f}% "
            f"clear pixels over the study area (minimum {cfg.min_valid_fraction * 100:g}%). Pick another "
            "acquisition or date, or widen the window."
        )
    with _cache_lock:
        _cache[key] = (time.monotonic(), result)
    return result


def describe_image(aoi: Aoi, image_id: str, requested: tuple, cfg: ProcessingConfig) -> dict:
    """Quality metrics for one chosen image (used when processing, so the result records what was used)."""
    if not IMAGE_ID.match(image_id or ""):
        raise SatelliteInputError("Unknown image id; it must be a COPERNICUS/S2_SR_HARMONIZED scene.")
    ee = get_ee()
    geometry = _ee_geometry(ee, aoi)
    image = ee.Image(image_id)
    try:
        props = _counts_feature(ee, geometry, tuple(cfg.invalid_scl_classes()))(image)
        props = ee.Feature(props).getInfo()["properties"]
    except Exception as error:
        raise _translate(error) from error
    if props.get("time") is None:
        raise SatelliteInputError("That Sentinel-2 image could not be found.")
    return _candidate(props, requested[0], requested[1], cfg.min_valid_fraction)


def _translate(error: Exception) -> Exception:
    from gee_client import AUTH_COMMAND, GeeUnavailableError

    text = str(error)
    lowered = text.lower()
    if "not found" in lowered and "asset" in lowered:
        return SatelliteInputError("That Sentinel-2 image could not be found in Earth Engine.")
    if any(token in lowered for token in ("quota", "rate limit", "too many requests", "429")):
        return GeeUnavailableError("Earth Engine is rate-limiting requests. Wait a minute and try again.")
    if any(token in lowered for token in ("credentials", "authenticat", "permission", "403", "401")):
        return GeeUnavailableError(f"Earth Engine rejected the request (authentication/permission). Run: {AUTH_COMMAND}")
    if "too many pixels" in lowered or "user memory limit" in lowered:
        return SatelliteInputError("The study area is too large for a direct request. Draw a smaller area.")
    return GeeUnavailableError(f"Earth Engine request failed: {type(error).__name__}")


# ------------------------------------------------------------------ download

def _download(url: str, destination: Path, what: str) -> None:
    import requests

    try:
        with requests.get(url, stream=True, timeout=(10, 180)) as response:
            if response.status_code != 200:
                raise SatelliteInputError(
                    f"Earth Engine could not export {what} (HTTP {response.status_code}). "
                    "The area may be too large; try a smaller one."
                )
            written = 0
            with destination.open("wb") as handle:
                for chunk in response.iter_content(1024 * 1024):
                    written += len(chunk)
                    if written > MAX_DOWNLOAD_BYTES:
                        raise SatelliteInputError(f"The {what} export is too large; draw a smaller study area.")
                    handle.write(chunk)
    except requests.RequestException as error:
        from gee_client import GeeUnavailableError

        raise GeeUnavailableError(f"Downloading {what} from Earth Engine failed ({type(error).__name__}).") from error

    with destination.open("rb") as handle:
        head = handle.read(4)
    if head[:2] == b"PK":  # some responses are zipped even for GEO_TIFF
        with zipfile.ZipFile(destination) as archive:
            names = [n for n in archive.namelist() if n.lower().endswith((".tif", ".tiff"))]
            if len(names) != 1:
                raise SatelliteInputError(f"Unexpected Earth Engine response for {what}.")
            data = archive.read(names[0])
        destination.write_bytes(data)
    elif head[:4] not in (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+"):
        raise SatelliteInputError(f"Earth Engine returned an error instead of a GeoTIFF for {what}.")


def download_scene_bands(aoi: Aoi, image_id: str, directory: Path, tag: str) -> dict:
    """Export B3, B11, SCL for ``image_id`` onto B11's native 20 m grid. Returns ``{"green","swir","scl"}`` paths."""
    if not IMAGE_ID.match(image_id or ""):
        raise SatelliteInputError("Unknown image id; it must be a COPERNICUS/S2_SR_HARMONIZED scene.")
    ee = get_ee()
    image = ee.Image(image_id)
    b11 = image.select("B11")
    projection = b11.projection()
    try:
        info = projection.getInfo()
    except Exception as error:
        raise _translate(error) from error
    crs, transform = info["crs"], info["transform"]
    if abs(transform[0]) != TARGET_RESOLUTION_M:
        raise SatelliteInputError("Unexpected B11 grid from Earth Engine (not 20 m).")

    west, south, east, north = aoi.bounds
    region = ee.Geometry.Rectangle([west, south, east, north], "EPSG:4326", False)

    b3 = image.select("B3")
    b3 = b3.updateMask(b3.gt(0))
    b3_valid = b3.mask().reduceResolution(ee.Reducer.min(), maxPixels=64).reproject(projection)
    b3_20m = (
        b3.reduceResolution(ee.Reducer.mean(), maxPixels=64).reproject(projection)
        .updateMask(b3_valid.gte(1)).unmask(0).toFloat()   # cell valid only if all four 10 m pixels are
    )
    bands = {
        "green": ("B3", b3_20m),
        "swir": ("B11", b11.unmask(0).toUint16()),
        "scl": ("SCL", image.select("SCL").unmask(0).toUint8()),   # nearest neighbour (native 20 m grid)
    }
    paths = {}
    for role, (name, band) in bands.items():
        path = directory / f"{tag}_{name.lower()}.tif"
        try:
            url = band.getDownloadURL({
                "region": region, "crs": crs, "crs_transform": transform, "format": "GEO_TIFF",
            })
        except Exception as error:
            raise _translate(error) from error
        _download(url, path, name)
        paths[role] = str(path)
    verify_alignment(paths)
    return paths


def verify_alignment(paths: dict) -> None:
    """All three exports must share CRS, transform and shape (same pixel grid)."""
    import rasterio

    signatures = {}
    for role, path in paths.items():
        with rasterio.open(path) as dataset:
            if dataset.count != 1:
                raise SatelliteInputError(f"{role}: expected a single-band GeoTIFF from Earth Engine.")
            signatures[role] = (dataset.crs.to_wkt(), tuple(round(v, 6) for v in tuple(dataset.transform)[:6]),
                                dataset.width, dataset.height)
    if len(set(signatures.values())) != 1:
        raise SatelliteInputError("The Earth Engine exports are not on the same pixel grid.")


# ------------------------------------------------------------------ hand-off to the existing pipeline

def load_gee_scene(label: str, paths: dict, candidate: dict, cfg: ProcessingConfig) -> Scene:
    spec = SceneSpec(
        label=label, green_path=paths["green"], swir_path=paths["swir"], scl_path=paths["scl"],
        acquisition_date=candidate["acquisitionDate"], product_id=candidate["sceneId"],
        boa_offset=0,  # S2_SR_HARMONIZED already removed the +1000 offset; never infer it from the date
    )
    scene = load_scene(spec, cfg)
    # B3 was exported at 20 m on purpose (area-averaged in Earth Engine), so the 10 m nominal-size warning is moot.
    scene.warnings = [w for w in scene.warnings if "B3: pixel size is" not in w]
    scene.meta["boaOffsetNote"] = (
        "BOA offset 0: COPERNICUS/S2_SR_HARMONIZED already removes the +1000 processing-baseline offset."
    )
    scene.meta["inputKind"] = "google_earth_engine"
    scene.meta["acquisition"] = {k: v for k, v in candidate.items() if k not in ("score", "recommended")}
    scene.warnings.append(
        f"{label.capitalize()}: B3 was averaged from 10 m to the 20 m B11 grid by Earth Engine "
        "(a cell is valid only if all four 10 m pixels are)."
    )
    return scene
