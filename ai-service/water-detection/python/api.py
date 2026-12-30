"""Standalone FastAPI app for the water-detection module (separate process, port 8100).

    cd ai-service/water-detection
    <venv>/python -m uvicorn api:app --app-dir python --host 127.0.0.1 --port 8100

It does not import or touch the existing change-detection service in ai-service/.
CORS is limited to the local dev origins so the browser can call it directly without
any change to the existing Express server.
"""

import asyncio
import functools
import logging
import re
import shutil
import sys
import uuid
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from config import MAX_ARCHIVE_BYTES, MAX_UPLOAD_BYTES, ProcessingConfig
from flood_config import FloodConfig
from flood_stage import attach_flood_stage, run_flood_stage, save_aoi
import gee_acquisition
from gee_client import GeeUnavailableError
import gee_client
from image_preprocessing import SceneSpec, load_scene
from pipeline import rethreshold, run_analysis
from product_inputs import load_safe_scene, load_stack_scene
from satellite_validation import SatelliteInputError, validate_threshold

MODULE_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = MODULE_ROOT / "outputs"
sys.path.insert(0, str(MODULE_ROOT / "reports"))

logger = logging.getLogger("geozenx.water")
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="GeoZenX Sentinel-2 MNDWI Water Detection", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000", "http://127.0.0.1:3000", "http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

RUN_ID = re.compile(r"^[0-9a-f]{32}$")
SERVABLE = re.compile(r"^[a-z_]+\.(png|json|tif|pdf)$")
TIF_OK = (".tif", ".tiff")


def _run_dir(run_id: str) -> Path:
    if not RUN_ID.match(run_id):
        raise HTTPException(status_code=404, detail="Unknown run.")
    path = OUTPUT_ROOT / run_id
    if not path.is_dir():
        raise HTTPException(status_code=404, detail="Unknown or expired run.")
    return path


async def _save_upload(upload: UploadFile | None, directory: Path, name: str,
                       extensions=TIF_OK, limit: int = MAX_UPLOAD_BYTES) -> str | None:
    if upload is None or not upload.filename:
        return None
    if not upload.filename.lower().endswith(tuple(extensions)):
        kinds = "/".join(extensions)
        raise SatelliteInputError(f"{upload.filename}: only {kinds} files are supported here.")
    destination = directory / name
    written = 0
    with destination.open("wb") as handle:
        while chunk := await upload.read(1024 * 1024):
            written += len(chunk)
            if written > limit:
                raise SatelliteInputError(f"{upload.filename} exceeds the {limit // 2**20} MB limit.")
            handle.write(chunk)
    if written == 0:
        raise SatelliteInputError(f"{upload.filename} is empty.")
    return str(destination)


def _process(loaders, cfg, study_area, out_dir):
    before = loaders[0]()
    after = loaders[1]()
    return run_analysis(before, after, cfg, study_area, out_dir)


def _optional_int(value: str, label: str):
    value = (value or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError as error:
        raise SatelliteInputError(f"{label} band number must be a whole number.") from error


async def _execute(prepare):
    """Run one analysis: ``prepare(run_dir, input_dir)`` saves uploads and returns ``(loaders, cfg, study_area)``."""
    run_id = uuid.uuid4().hex
    run_dir = OUTPUT_ROOT / run_id
    input_dir = run_dir / "inputs"
    try:
        input_dir.mkdir(parents=True)
        loaders, cfg, study_area = await prepare(input_dir)
        result = await asyncio.to_thread(_process, loaders, cfg, study_area, run_dir)
        result["runId"] = run_id
        return {"success": True, "data": result}
    except SatelliteInputError as error:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise HTTPException(status_code=422, detail=str(error)) from error
    except GeeUnavailableError as error:
        shutil.rmtree(run_dir, ignore_errors=True)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        shutil.rmtree(run_dir, ignore_errors=True)
        logger.exception("Water-detection processing failed.")
        raise HTTPException(status_code=500, detail="Water-detection processing failed. See the service log.") from error
    finally:
        shutil.rmtree(input_dir, ignore_errors=True)  # large raw uploads are not retained


@app.get("/health")
async def health():
    return {"status": "ready", "module": "sentinel2-mndwi-water-detection", "gee": {"configured": gee_client.is_configured()}}


@app.post("/analyze")
async def analyze(
    beforeGreen: UploadFile = File(...), beforeSwir: UploadFile = File(...), beforeScl: UploadFile | None = File(None),
    beforeRed: UploadFile | None = File(None), beforeBlue: UploadFile | None = File(None),
    afterGreen: UploadFile = File(...), afterSwir: UploadFile = File(...), afterScl: UploadFile | None = File(None),
    afterRed: UploadFile | None = File(None), afterBlue: UploadFile | None = File(None),
    studyArea: str = Form(""),
    beforeDate: str = Form(""), afterDate: str = Form(""),
    beforeProductId: str = Form(""), afterProductId: str = Form(""),
    beforeBoaOffset: str = Form(""), afterBoaOffset: str = Form(""),
    threshold: float = Form(0.0),
    minValidFraction: float = Form(0.5),
    maskSnowIce: bool = Form(True),
    maskUnclassified: bool = Form(True),
):
    """Manual mode: one GeoTIFF per band."""

    async def prepare(input_dir):
        cfg = ProcessingConfig(
            threshold=validate_threshold(threshold),
            min_valid_fraction=min(max(float(minValidFraction), 0.0), 1.0),
            mask_snow_ice=bool(maskSnowIce),
            mask_unclassified=bool(maskUnclassified),
        )
        loaders = []
        for tag, label, files, date, product, offset in (
            ("b", "before", (beforeGreen, beforeSwir, beforeScl, beforeRed, beforeBlue), beforeDate, beforeProductId, beforeBoaOffset),
            ("a", "after", (afterGreen, afterSwir, afterScl, afterRed, afterBlue), afterDate, afterProductId, afterBoaOffset),
        ):
            green, swir, scl, red, blue = [
                await _save_upload(upload, input_dir, f"{tag}_{name}.tif")
                for upload, name in zip(files, ("b03", "b11", "scl", "b04", "b02"))
            ]
            spec = SceneSpec(
                label=label, green_path=green, swir_path=swir, scl_path=scl, red_path=red, blue_path=blue,
                acquisition_date=date or None, product_id=product or None, boa_offset=offset or None,
            )
            loaders.append(functools.partial(load_scene, spec, cfg))
        return loaders, cfg, studyArea.strip()

    return await _execute(prepare)


@app.post("/analyze-product")
async def analyze_product(
    mode: str = Form(...),  # "safe" (Copernicus L2A .SAFE zip) | "stack" (multi-band GeoTIFF)
    beforeProduct: UploadFile = File(...), afterProduct: UploadFile = File(...),
    studyArea: str = Form(""),
    beforeDate: str = Form(""), afterDate: str = Form(""),
    beforeProductId: str = Form(""), afterProductId: str = Form(""),
    valueType: str = Form("harmonized"),
    stackGreenBand: str = Form(""), stackSwirBand: str = Form(""), stackSclBand: str = Form(""),
    stackRedBand: str = Form(""), stackBlueBand: str = Form(""),
    threshold: float = Form(0.0),
    minValidFraction: float = Form(0.5),
    maskSnowIce: bool = Form(True),
    maskUnclassified: bool = Form(True),
    allowMissingScl: bool = Form(False),
):
    """Single-file mode: one product per date; bands and metadata are detected automatically."""
    if mode not in ("safe", "stack"):
        raise HTTPException(status_code=422, detail="mode must be 'safe' or 'stack'.")

    async def prepare(input_dir):
        cfg = ProcessingConfig(
            threshold=validate_threshold(threshold),
            min_valid_fraction=min(max(float(minValidFraction), 0.0), 1.0),
            mask_snow_ice=bool(maskSnowIce),
            mask_unclassified=bool(maskUnclassified),
            allow_missing_scl=bool(allowMissingScl),
        )
        extensions, limit = ((".zip",), MAX_ARCHIVE_BYTES) if mode == "safe" else (TIF_OK, MAX_UPLOAD_BYTES)
        overrides = {
            "green": _optional_int(stackGreenBand, "B3 (Green)"), "swir": _optional_int(stackSwirBand, "B11 (SWIR)"),
            "scl": _optional_int(stackSclBand, "SCL"), "red": _optional_int(stackRedBand, "B4 (Red)"),
            "blue": _optional_int(stackBlueBand, "B2 (Blue)"),
        }
        loaders = []
        for tag, label, upload, date, product in (
            ("b", "before", beforeProduct, beforeDate, beforeProductId),
            ("a", "after", afterProduct, afterDate, afterProductId),
        ):
            path = await _save_upload(upload, input_dir, f"{tag}_product{extensions[0]}", extensions, limit)
            if mode == "safe":
                loaders.append(functools.partial(load_safe_scene, path, label, cfg))
            else:
                loaders.append(functools.partial(
                    load_stack_scene, path, label, cfg, date or None, product or None, valueType, overrides,
                ))
        return loaders, cfg, studyArea.strip()

    return await _execute(prepare)


class GeeRequest(BaseModel):
    """Automatic acquisition: AOI + before/after dates (single date, or start/end of a range)."""

    aoi: dict
    beforeDate: str
    beforeDateEnd: str | None = None
    afterDate: str
    afterDateEnd: str | None = None
    windowDays: int = gee_acquisition.DEFAULT_WINDOW_DAYS
    minValidFraction: float = Field(0.5, ge=0.0, le=1.0)
    maskSnowIce: bool = True
    maskUnclassified: bool = True


class GeeAnalyzeRequest(GeeRequest):
    beforeImageId: str
    afterImageId: str
    studyArea: str = ""
    threshold: float = 0.0
    allowLowQuality: bool = False
    flood: dict | None = None  # FloodConfig fields; omitted fields use the defaults


def _gee_config(body: GeeRequest, threshold: float = 0.0) -> ProcessingConfig:
    return ProcessingConfig(
        threshold=validate_threshold(threshold),
        min_valid_fraction=body.minValidFraction,
        mask_snow_ice=body.maskSnowIce,
        mask_unclassified=body.maskUnclassified,
    )


@app.post("/gee/search")
async def gee_search(body: GeeRequest):
    """Find and score Sentinel-2 L2A candidates for both dates over the AOI. Nothing is downloaded."""
    try:
        cfg = _gee_config(body)
        aoi = gee_acquisition.parse_aoi(body.aoi)
        data = {}
        for key, start, end in (("before", body.beforeDate, body.beforeDateEnd), ("after", body.afterDate, body.afterDateEnd)):
            data[key] = await asyncio.to_thread(
                gee_acquisition.search_images, aoi, start, end, key.capitalize(), body.windowDays, cfg
            )
        data["aoi"] = {"bounds": list(aoi.bounds), "widthKm": round(aoi.width_km, 2), "heightKm": round(aoi.height_km, 2)}
        return {"success": True, "data": data}
    except SatelliteInputError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except GeeUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        logger.exception("Earth Engine search failed.")
        raise HTTPException(status_code=500, detail="Earth Engine search failed. See the service log.") from error


@app.post("/gee/analyze")
async def gee_analyze(body: GeeAnalyzeRequest):
    """Download the chosen B3/B11/SCL from Earth Engine, run the existing MNDWI pipeline unchanged, then
    add the JRC-based flood classification. A JRC failure never discards the water result."""
    acquisition = {}
    geometry = {}

    async def prepare(input_dir):
        cfg = _gee_config(body, body.threshold)
        FloodConfig.from_dict(body.flood)  # reject bad settings before downloading anything
        aoi = gee_acquisition.parse_aoi(body.aoi)
        geometry.update(aoi.geometry)
        loaders = []
        for key, image_id, start, end in (
            ("before", body.beforeImageId, body.beforeDate, body.beforeDateEnd),
            ("after", body.afterImageId, body.afterDate, body.afterDateEnd),
        ):
            first, last, window = gee_acquisition.parse_request_dates(start, end, key.capitalize(), body.windowDays)
            candidate = await asyncio.to_thread(gee_acquisition.describe_image, aoi, image_id, (first, last), cfg)
            if candidate["daysFromRequest"] > window:
                raise SatelliteInputError(
                    f"The chosen {key} image ({candidate['acquisitionDate']}) is outside the requested date window."
                )
            if candidate["tooCloudy"] and not body.allowLowQuality:
                raise SatelliteInputError(
                    f"The chosen {key} image ({candidate['acquisitionDate']}) has only {candidate['usablePct']:.1f}% "
                    f"clear pixels over the study area (minimum {cfg.min_valid_fraction * 100:g}%). Choose another "
                    "acquisition, or explicitly allow low-quality imagery."
                )
            paths = await asyncio.to_thread(gee_acquisition.download_scene_bands, aoi, image_id, input_dir, key[0])
            acquisition[key] = candidate
            loaders.append(functools.partial(gee_acquisition.load_gee_scene, key, paths, candidate, cfg))
        return loaders, cfg, body.studyArea.strip()

    response = await _execute(prepare)
    run_id = response["data"]["runId"]
    run_dir = OUTPUT_ROOT / run_id
    save_aoi(run_dir, geometry)
    response["data"] = await asyncio.to_thread(
        attach_flood_stage, run_dir, response["data"], FloodConfig.from_dict(body.flood)
    )
    response["data"]["runId"] = run_id
    response["data"]["acquisition"] = acquisition
    response["data"]["source"] = "google_earth_engine"
    return response


@app.post("/runs/{run_id}/threshold")
async def change_threshold(run_id: str, threshold: float = Form(...)):
    run_dir = _run_dir(run_id)
    try:
        result = await asyncio.to_thread(rethreshold, run_dir, threshold)
        result = await asyncio.to_thread(attach_flood_stage, run_dir, result)  # no-op for manual uploads
    except SatelliteInputError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    (run_dir / "flood_report.pdf").unlink(missing_ok=True)  # stale after a threshold change
    result["runId"] = run_id
    return {"success": True, "data": result}


@app.post("/runs/{run_id}/flood")
async def change_flood_settings(run_id: str, settings: dict):
    """Reclassify an automatic run with other flood settings (or retry after a JRC failure)."""
    run_dir = _run_dir(run_id)
    try:
        result = await asyncio.to_thread(run_flood_stage, run_dir, FloodConfig.from_dict(settings))
    except SatelliteInputError as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    except GeeUnavailableError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        logger.exception("Flood classification failed.")
        raise HTTPException(status_code=500, detail="Flood classification failed. See the service log.") from error
    result["runId"] = run_id
    return {"success": True, "data": result}


@app.get("/runs/{run_id}/files/{name}")
async def get_file(run_id: str, name: str):
    run_dir = _run_dir(run_id)
    if not SERVABLE.match(name) or name in ("state.npz",):
        raise HTTPException(status_code=404, detail="Unknown file.")
    path = run_dir / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Unknown file.")
    return FileResponse(path)


@app.get("/runs/{run_id}/report")
async def get_report(run_id: str):
    run_dir = _run_dir(run_id)
    pdf_path = run_dir / "flood_report.pdf"
    try:
        if not pdf_path.is_file():
            import json

            from flood_report import build_flood_report

            result = json.loads((run_dir / "result.json").read_text(encoding="utf-8"))
            await asyncio.to_thread(build_flood_report, result, run_dir, pdf_path)
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except Exception as error:
        logger.exception("Flood report generation failed.")
        raise HTTPException(status_code=500, detail="Flood report generation failed.") from error
    return FileResponse(pdf_path, media_type="application/pdf", filename="Flood_Detection_Report.pdf")
