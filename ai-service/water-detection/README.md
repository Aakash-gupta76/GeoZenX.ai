# Water detection (Sentinel-2 MNDWI), Phase 1

Independent module. It does not import or modify the existing change-detection code in
`ai-service/` (`main.py`, `inference.py`, `model.py`) and does not load PyTorch.

See `documentation/methodology.md` for the scientific method.

## Layout

```
water-detection/
  python/       config, mndwi, water_mask, satellite_validation, image_preprocessing,
                comparison, threshold_validation, visualization, pipeline, api
  reports/      flood_report.py   (PDF, matplotlib)
  tests/        test_core.py      (unittest, synthetic data)
  documentation/methodology.md
  requirements-water.txt
  outputs/      per-run results (git-ignored, created at runtime)
```

## Run (after you approve installing dependencies)

```powershell
cd ai-service\water-detection
# dedicated environment, separate from ai-service\.venv
py -m venv .venv-water
.\.venv-water\Scripts\Activate.ps1
python -m pip install -r requirements-water.txt
python -m uvicorn api:app --app-dir python --host 127.0.0.1 --port 8100
```

Endpoints: `GET /health`, `POST /analyze` (one GeoTIFF per band), `POST /analyze-product` (one Copernicus L2A `.SAFE`
zip or one multi-band GeoTIFF per date, bands detected automatically), `POST /runs/{id}/threshold`,
`GET /runs/{id}/files/{name}`, `GET /runs/{id}/report` (Flood Detection PDF).
The frontend calls this service directly (default `http://127.0.0.1:8100`, override with
`VITE_WATER_API_URL`); no change to the existing Express server is needed.

## Tests

```powershell
cd ai-service\water-detection
..\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The numeric core needs only numpy and Pillow. Rasterio-based reading/reprojection and the
matplotlib PDF need `requirements-water.txt`; see `documentation/test_results.md` for what has
and has not been exercised.
