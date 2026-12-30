"""Historical-water / flood-inundation stage, run on a finished water-detection run.

Reads the saved MNDWI state, adds JRC history and writes ``floodInundation`` into ``result.json``. The
water masks and their statistics are never changed. JRC layers are cached in the run folder, so changing
a threshold does not contact Earth Engine again.
"""

import json
import logging
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from config import ProcessingConfig
from flood_classification import (
    CLASS_NAMES, JrcLayers, classify_flood, flood_statistics, seasonal_sensitivity,
)
from flood_config import FC_OUTSIDE, FloodConfig
from gee_client import GeeUnavailableError
from image_preprocessing import Grid, write_geotiff
from jrc_history import aoi_mask, fetch_jrc_layers, source_metadata
from pipeline import _clean, _write_json
from satellite_validation import SatelliteInputError
from visualization import (
    PERMANENT_RGB, SEASONAL_RGB, UNCERTAIN_RGB, flood_class_image, flood_layer_image, flood_overlay_image, save_png,
)
from water_mask import classify_water

logger = logging.getLogger("geozenx.water")

AOI_FILE = "aoi.json"
CONFIG_FILE = "flood_config.json"
JRC_CACHE = "jrc_layers.npz"

FLOOD_LIMITATIONS = [
    "JRC Global Surface Water v1.4 is based on Landsat observations from 1984 to 2021. It describes historical water "
    "patterns, not current conditions.",
    "River channels, reservoirs, dams, diversions and land use may have changed since 2021, so older classes can be wrong.",
    "Seasonal or recurrent water is not automatically non-flood water: a flood can also cover seasonally wet ground.",
    "Newly inundated water is a potential flood indicator, not proof of a flood. Irrigated or flooded crops and "
    "aquaculture ponds can look the same.",
    "The strict extent depends strongly on the seasonal-water thresholds; see the sensitivity table.",
    "JRC detail is 30 m. Sampling it onto the 20 m grid adds no detail, and class edges can be off by about one pixel.",
    "No reference flood map was used, so no accuracy figure is claimed.",
]


def save_aoi(run_dir: Path, geometry: dict) -> None:
    _write_json(Path(run_dir) / AOI_FILE, geometry)


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _jrc_layers(run_dir: Path, grid: Grid, cfg: FloodConfig) -> JrcLayers:
    cache = run_dir / JRC_CACHE
    if cache.is_file():
        with np.load(cache) as archive:
            if int(archive["recent_years"]) == cfg.recent_years:  # yearly counts depend on the window
                return JrcLayers(**{name: archive[name] for name in JrcLayers.__dataclass_fields__})
    layers = fetch_jrc_layers(grid, cfg)
    np.savez_compressed(cache, recent_years=cfg.recent_years, **asdict(layers))
    return layers


def run_flood_stage(run_dir: Path, cfg: FloodConfig) -> dict:
    """Classify, write the layers and return the updated result. Raises if JRC data is unavailable."""
    run_dir = Path(run_dir)
    try:
        result = _read_json(run_dir / "result.json")
        geometry = _read_json(run_dir / AOI_FILE)
        with np.load(run_dir / "state.npz") as archive:
            state = {name: archive[name] for name in archive.files}
    except FileNotFoundError as error:
        raise SatelliteInputError(
            "Flood classification needs a run made with automatic acquisition. Re-run the analysis."
        ) from error

    info, threshold = result["grid"], result["threshold"]
    grid = Grid(info["crsWkt"], tuple(info["transform"]), info["width"], info["height"])
    inside = aoi_mask(geometry, grid)
    jrc = _jrc_layers(run_dir, grid, cfg)
    masks = [classify_water(state[f"mndwi_{key}"], threshold, state[f"valid_{key}"]) for key in ("before", "after")]

    def classify(config):
        return classify_flood(*masks, state["mndwi_before"], state["mndwi_after"], threshold, jrc, inside, config)

    maps = classify(cfg)
    pixel_area = grid.pixel_area_m2
    min_valid = ProcessingConfig.from_dict(result["config"]).min_valid_fraction
    stats = flood_statistics(maps, *masks, inside, pixel_area, min_valid)
    sufficient = stats["status"] == "ok"

    images = {
        "flood_map": flood_class_image(maps.classes),
        "flood_overlay": flood_overlay_image(state["bg_after"], maps.classes),
        "flood_permanent": flood_layer_image(maps.history.permanent & inside, PERMANENT_RGB),
        "flood_seasonal": flood_layer_image(maps.history.seasonal & inside, SEASONAL_RGB),
        "flood_inclusive": flood_class_image(maps.classes, maps.inclusive),
        "flood_strict": flood_class_image(maps.classes, maps.strict),
        "flood_uncertain": flood_layer_image(maps.classes == CLASS_NAMES["uncertain"], UNCERTAIN_RGB),
    }
    for name, image in images.items():
        save_png(image, run_dir / f"{name}.png")
        result["files"][name] = f"{name}.png"
    # 255 (uncertain) is a real class, so only "outside the study area" is declared NoData.
    write_geotiff(str(run_dir / "flood_classification.tif"), maps.classes, grid, nodata=FC_OUTSIDE)

    strict = cfg.strict_seasonal_exclusion
    layers = stats["layers"]
    result["floodInundation"] = {
        "status": stats["status"],
        "config": cfg.to_dict(),
        "jrc": source_metadata(cfg),
        "statistics": stats,
        "headline": {
            "mode": "strict" if strict else "inclusive",
            "areaKm2": layers["strictFloodKm2" if strict else "newInundationInclusiveKm2"],
            "percentOfAoi": layers["strictPercentOfAoi" if strict else "inclusivePercentOfAoi"],
        },
        "sensitivity": seasonal_sensitivity(classify, cfg, pixel_area) if sufficient else [],
        "classCodes": {**CLASS_NAMES, "outsideStudyArea": FC_OUTSIDE},
        "areaMethod": f"pixel count x {pixel_area:g} m2 on the projected Sentinel-2 grid, inside the exact study area",
        "limitations": FLOOD_LIMITATIONS,
    }
    result["generatedAt"] = datetime.now(timezone.utc).isoformat()  # image URLs are cache-busted with it
    _write_json(run_dir / CONFIG_FILE, cfg.to_dict())
    _write_json(run_dir / "result.json", result)
    (run_dir / "flood_report.pdf").unlink(missing_ok=True)
    return _clean(result)


def attach_flood_stage(run_dir: Path, result: dict, cfg: FloodConfig | None = None) -> dict:
    """Like ``run_flood_stage`` but a failure keeps the water result and records why flood data is missing."""
    run_dir = Path(run_dir)
    if not (run_dir / AOI_FILE).is_file():  # manual uploads have no study-area geometry
        return result
    if cfg is None:
        path = run_dir / CONFIG_FILE
        cfg = FloodConfig.from_dict(_read_json(path)) if path.is_file() else FloodConfig()
    else:
        _write_json(run_dir / CONFIG_FILE, cfg.to_dict())
    try:
        return run_flood_stage(run_dir, cfg)
    except (SatelliteInputError, GeeUnavailableError) as error:
        reason = str(error)
    except Exception:
        logger.exception("Flood classification failed; the water result is kept.")
        reason = "Flood classification failed. See the service log."
    result = {**result, "floodInundation": {"status": "unavailable", "reason": reason, "config": cfg.to_dict()}}
    _write_json(run_dir / "result.json", result)
    return _clean(result)
