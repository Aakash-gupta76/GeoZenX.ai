"""End-to-end orchestration: scenes -> MNDWI -> water masks -> comparison -> files.

Two stages so the threshold can be re-tuned without re-reading any rasters:

* ``prepare`` is threshold independent: reflectance -> MNDWI + validity, displays, histograms.
* ``render``  applies a threshold: masks, statistics, comparison, images, result JSON.
"""

import copy
import json
import math
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from comparison import change_categories, compare_masks
from cloud_mask import (
    CloudMaskConfig, SCL_TREATMENT_NOTES, apply_validity_mask, build_scl_masks, category_raster,
    cloud_statistics, validate_alignment,
)
from config import FORMULA, INVALID, ProcessingConfig
from image_preprocessing import Scene, align_scene_to_grid, write_geotiff, Grid
from mndwi import compute_mndwi
from satellite_validation import SatelliteInputError, validate_threshold
from threshold_validation import mndwi_histogram, mndwi_value_summary, otsu_threshold, threshold_sweep
from visualization import (
    LEGEND, change_map_image, cloud_mask_image, cloud_masked_image, mask_image, mndwi_image, overlay_image, save_png, true_colour,
)
from water_mask import classify_water, mask_statistics

INTERPRETATION = [
    "MNDWI ranges from -1 to +1 and is computed from the actual Sentinel-2 Green (B3) and SWIR-1 (B11) reflectance.",
    "Values closer to +1 generally indicate a stronger likelihood of open water.",
    "Values closer to -1 generally indicate a stronger likelihood of non-water surfaces (vegetation, soil, built-up).",
    "Values around 0 are ambiguous: mixed pixels, wet soil, shallow or turbid water, shadows or other cover.",
    "Pixels are classified as potential water when MNDWI is greater than or equal to the selected threshold, "
    "and as potential non-water when it is below it. The threshold is not universal and must be validated locally.",
    "Cloud, cloud-shadow, cirrus, saturated and NoData pixels stay unclassified; they are not counted as non-water.",
]

LIMITATIONS = [
    "MNDWI identifies water-like surfaces. It is not, by itself, confirmed flood detection.",
    "Determining newly inundated area needs a suitable pre-event baseline (seasonal and permanent water differ) "
    "and additional validation; 'water gained' below is a water-extent change, not a verified flood extent.",
    "No ground-truth or reference water mask was used unless explicitly stated; no accuracy figure is claimed.",
    "Shadows (terrain, cloud, buildings), turbid or shallow water, wet soil and built-up surfaces can be confused with water.",
    "Sentinel-2 SCL cloud/shadow masking is imperfect; thin cloud and haze may remain in 'valid' pixels. "
    "No accuracy improvement from masking is claimed without validation data.",
    "B3 (10 m) was averaged to the 20 m grid of B11; features smaller than one 20 m pixel are not resolved.",
    "The same threshold was applied to both dates. Atmospheric and illumination differences between dates are not corrected beyond Level-2A processing.",
]


def _clean(value):
    """Make a structure JSON-safe (numpy scalars -> python, NaN/inf -> None)."""
    if isinstance(value, dict):
        return {k: _clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _write_json(path: Path, data) -> None:
    path.write_text(json.dumps(_clean(data), indent=2, allow_nan=False), encoding="utf-8")


def _process_scene(scene: Scene, cfg: ProcessingConfig):
    """SCL validity -> mask B3/B11 -> MNDWI on the remaining pixels.

    Returns ``(mndwi, valid, breakdown, scl_masks, cloud_stats)``; the last two are None without SCL.
    """
    validate_alignment(scene.green, scene.swir, scene.scl)
    if scene.scl is not None:
        masks = build_scl_masks(scene.scl, CloudMaskConfig.from_processing(cfg))
        green, swir = apply_validity_mask(scene.green, scene.swir, masks.valid)
        scl_masked = ~masks.valid
        stats = cloud_statistics(masks)
    else:
        masks, stats = None, None
        green, swir = scene.green, scene.swir
        scl_masked = np.zeros(green.shape, dtype=bool)
    mndwi, ok = compute_mndwi(green, swir, cfg.epsilon)
    valid = ok & ~scl_masked
    breakdown = {
        "bandNoDataOrNonPhysical": int(np.count_nonzero(~ok & ~scl_masked)),
        "sclMasked": int(np.count_nonzero(scl_masked)),
        "invalidTotal": int(np.count_nonzero(~valid)),
        "note": "sclMasked pixels are counted once there; bandNoDataOrNonPhysical covers the remaining invalid pixels.",
    }
    return mndwi, valid, breakdown, masks, stats


def prepare(before: Scene, after: Scene, cfg: ProcessingConfig, study_area: str, out_dir: Path):
    """Threshold-independent processing. Returns ``(state_arrays, base_result)``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    notes: list[str] = []

    if before.grid != after.grid:
        after = align_scene_to_grid(after, before.grid)
        notes.append("The after-event scene was aligned to the before-event grid.")
    grid: Grid = before.grid
    pixel_area = grid.pixel_area_m2
    if abs(grid.pixel_size[0] - cfg.grid_resolution_m) > 0.5:
        notes.append(
            f"Analysis grid is {grid.pixel_size[0]:g} m, not the configured {cfg.grid_resolution_m:g} m "
            "(it follows the B11 grid)."
        )

    state, scenes = {}, {}
    for key, scene in (("before", before), ("after", after)):
        mndwi, valid, breakdown, scl_masks, cloud_stats = _process_scene(scene, cfg)
        warnings = list(scene.warnings)
        if cloud_stats is not None:
            vcp = cloud_stats["validCoveragePercent"]
            if vcp is None or vcp / 100.0 < cfg.min_valid_fraction:
                warnings.append(
                    f"Only {'0' if vcp is None else f'{vcp:.1f}'}% of the study area is clear after cloud/shadow masking "
                    f"(minimum {cfg.min_valid_fraction * 100:g}%). Water results are withheld; masked pixels are "
                    "NoData, not flooded and not dry."
                )
        background, kind = true_colour(scene.rgb, scene.green)
        state[f"mndwi_{key}"] = mndwi
        state[f"valid_{key}"] = valid
        state[f"bg_{key}"] = background

        save_png(background, out_dir / f"{key}_original.png")
        save_png(mndwi_image(mndwi, valid), out_dir / f"{key}_mndwi.png")
        write_geotiff(str(out_dir / f"{key}_mndwi.tif"), mndwi, grid, nodata=float("nan"))
        if scl_masks is not None:
            save_png(cloud_mask_image(scl_masks), out_dir / f"{key}_cloud_mask.png")
            save_png(cloud_masked_image(background, valid), out_dir / f"{key}_cloud_masked.png")
            write_geotiff(str(out_dir / f"{key}_cloud_mask.tif"), category_raster(scl_masks), grid, nodata=255)

        scenes[key] = {
            "label": scene.label,
            **scene.meta,
            "displayKind": kind,
            "warnings": warnings,
            "cloudStats": cloud_stats,
            "invalidBreakdown": breakdown,
            "mndwiSummary": mndwi_value_summary(mndwi, valid),
            "histogram": mndwi_histogram(mndwi, valid),
            "thresholdSweep": threshold_sweep(mndwi, valid, pixel_area_m2=pixel_area),
            "otsuAdvisory": otsu_threshold(mndwi, valid),
        }

    base = {
        "studyArea": study_area or "Not provided",
        "formula": FORMULA,
        "satelliteSource": "Sentinel-2 MSI Level-2A (surface reflectance)",
        "bands": {"green": "B3 (10 m)", "swir": "B11 (SWIR-1, 20 m)", "cloudMask": "SCL (20 m)"},
        "config": cfg.to_dict(),
        "cloudMask": {
            **CloudMaskConfig.from_processing(cfg).to_dict(),
            "classTreatment": {str(k): v for k, v in SCL_TREATMENT_NOTES.items()},
            "method": "Sentinel-2 L2A Scene Classification Layer (no additional model)",
        },
        "grid": {
            "crsWkt": grid.crs_wkt, "transform": list(grid.transform),
            "width": grid.width, "height": grid.height,
            "pixelSizeM": grid.pixel_size[0], "pixelAreaM2": pixel_area,
        },
        "resampling": {
            "B3": "10 m -> 20 m, area average (cell valid only if all contributing pixels are valid)",
            "B11": "native 20 m (defines the grid)",
            "SCL": "nearest neighbour",
        },
        "scenes": scenes,
        "interpretation": INTERPRETATION,
        "limitations": LIMITATIONS,
        "notes": notes,
    }
    return state, base


def render(state: dict, base: dict, threshold, cfg: ProcessingConfig, out_dir: Path) -> dict:
    """Apply ``threshold`` and write masks, comparison, images and the result."""
    threshold = validate_threshold(threshold)
    result = copy.deepcopy(base)
    pixel_area = result["grid"]["pixelAreaM2"]
    grid = Grid(
        result["grid"]["crsWkt"], tuple(result["grid"]["transform"]),
        result["grid"]["width"], result["grid"]["height"],
    )

    result["threshold"] = threshold
    result["classificationRule"] = (
        f"MNDWI >= {threshold:g}: potential water; MNDWI < {threshold:g}: potential non-water; "
        "invalid pixels (cloud, shadow, NoData) remain unclassified."
    )
    files = {}
    masks = {}
    for key in ("before", "after"):
        mask = classify_water(state[f"mndwi_{key}"], threshold, state[f"valid_{key}"])
        masks[key] = mask
        stats = mask_statistics(mask, pixel_area)
        scene = result["scenes"][key]
        enough = stats["validFraction"] >= cfg.min_valid_fraction and stats["validPixels"] > 0
        scene["status"] = "ok" if enough else "insufficient_valid_data"
        if not enough:
            for name in ("waterPixels", "nonWaterPixels", "waterFractionOfValid", "waterAreaKm2"):
                stats[name] = None
        scene["stats"] = stats

        save_png(mask_image(mask), out_dir / f"{key}_mask.png")
        save_png(overlay_image(state[f"bg_{key}"], mask), out_dir / f"{key}_overlay.png")
        write_geotiff(str(out_dir / f"{key}_water_mask.tif"), mask, grid, nodata=INVALID)
        for suffix in ("original", "mndwi", "mask", "overlay", "cloud_mask", "cloud_masked"):
            if (out_dir / f"{key}_{suffix}.png").is_file():
                files[f"{key}_{suffix}"] = f"{key}_{suffix}.png"

    comparison = compare_masks(masks["before"], masks["after"], pixel_area, cfg.min_valid_fraction)
    save_png(change_map_image(change_categories(masks["before"], masks["after"])), out_dir / "change_map.png")
    files["change_map"] = "change_map.png"
    result["comparison"] = comparison
    result["legend"] = {k: {"label": v["label"], "rgb": list(v["rgb"])} for k, v in LEGEND.items()}
    result["files"] = files
    result["generatedAt"] = datetime.now(timezone.utc).isoformat()
    result["overallStatus"] = (
        "ok" if all(result["scenes"][k]["status"] == "ok" for k in ("before", "after")) and comparison["status"] == "ok"
        else "insufficient_valid_data"
    )
    _write_json(out_dir / "result.json", result)
    return _clean(result)


def run_analysis(before: Scene, after: Scene, cfg: ProcessingConfig, study_area: str, out_dir: Path) -> dict:
    out_dir = Path(out_dir)
    state, base = prepare(before, after, cfg, study_area, out_dir)
    np.savez_compressed(out_dir / "state.npz", **state)
    _write_json(out_dir / "base.json", base)
    return render(state, base, cfg.threshold, cfg, out_dir)


def rethreshold(out_dir: Path, threshold) -> dict:
    """Re-apply a different threshold to a finished run (no raster re-reading)."""
    out_dir = Path(out_dir)
    try:
        base = json.loads((out_dir / "base.json").read_text(encoding="utf-8"))
        cfg = ProcessingConfig.from_dict(base["config"])
        with np.load(out_dir / "state.npz") as archive:
            state = {name: archive[name] for name in archive.files}
    except FileNotFoundError as error:
        raise SatelliteInputError("This run no longer exists. Re-run the analysis.") from error
    return render(state, base, threshold, cfg, out_dir)
