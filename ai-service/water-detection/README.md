# Water detection (Sentinel-2 MNDWI), Phase 1

Independent module. It does not import or modify the existing change-detection code in
`ai-service/` (`main.py`, `inference.py`, `model.py`) and does not load PyTorch.

See `documentation/methodology.md` for the scientific method.

## Layout

```
water-detection/
  python/       config, mndwi, water_mask, satellite_validation, image_preprocessing,
                comparison, threshold_validation, visualization, pipeline, api,
                gee_client, gee_acquisition,
                flood_config, jrc_history, flood_classification, flood_stage   (historical water / flood)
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
`GET /runs/{id}/files/{name}`, `GET /runs/{id}/report` (Flood Detection PDF),
`POST /gee/search` and `POST /gee/analyze` (automatic Sentinel-2 acquisition, see below).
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

## Automatic Sentinel-2 acquisition (Google Earth Engine)

Users pick a study area and before/after dates; the service finds `COPERNICUS/S2_SR_HARMONIZED` scenes within
the search window (default +-5 days, max 15), scores clouds/shadows over the actual area from the SCL, and, once
the user confirms, exports B3, B11 and SCL on B11's 20 m grid and runs the unchanged MNDWI pipeline.
Manual upload keeps working as before.

One-time setup (already done on the dev machine): `GEE_PROJECT_ID` in `.env` (see `.env.example`), then once:

```powershell
.\.venv-water\Scripts\python.exe -c "import ee; ee.Authenticate()"
```

If Earth Engine login is missing or expired the API answers 503 with this command. Credentials live in your
user profile only; they are never sent to the browser or Express.

- `POST /gee/search` `{aoi, beforeDate, [beforeDateEnd], afterDate, [afterDateEnd], windowDays, minValidFraction}`
  returns ranked candidates per date (scene id, date, cloud/shadow/valid %, AOI coverage, `tooCloudy`). Nothing is downloaded.
- `POST /gee/analyze` same fields plus `beforeImageId`, `afterImageId`, `studyArea`, `threshold`, `allowLowQuality`
  returns the normal result plus `acquisition` and `source`. 422 for too-cloudy (unless allowed), out-of-window
  or unknown images; 503 for Earth Engine auth/quota problems.
- `aoi` is `{"bbox": [west, south, east, north]}` or a GeoJSON Polygon/Feature. Direct download is limited to about
  25 x 25 km (`MAX_AOI_SIDE_KM`); larger areas would need an Earth Engine export task with Cloud Storage (not built).
- Harmonized DNs have no +1000 offset, so scenes are loaded with `boa_offset=0` regardless of date.
- Live tests: `$env:GEE_LIVE_TESTS = "1"; .\.venv-water\Scripts\python.exe -m unittest tests.test_gee_acquisition -v`

## Flood inundation with JRC historical water

After an automatic (Earth Engine) run, `/gee/analyze` compares the before/after water masks with JRC Global Surface
Water v1.4 and adds `floodInundation` to the result: inclusive and strict flood extents, permanent and seasonal water,
uncertain pixels, statistics and a sensitivity table. The water masks themselves are not changed. Manual uploads skip
this stage. If JRC data cannot be fetched, the water result is still returned and `floodInundation.status` is
`unavailable` with the reason.

- Settings and defaults: `python/flood_config.py`. Send any of them as `flood: {...}` in `/gee/analyze`.
- `POST /runs/{id}/flood` with a JSON object of settings reclassifies a finished run, or retries after a JRC failure.
  Only changing `recent_years` contacts Earth Engine again.
- Outputs per run: `flood_map.png`, `flood_overlay.png`, `flood_permanent.png`, `flood_seasonal.png`,
  `flood_inclusive.png`, `flood_strict.png`, `flood_uncertain.png` and `flood_classification.tif`
  (codes are in `floodInundation.classCodes`; 255 is "uncertain", 254 is outside the study area).
- Live tests: `$env:GEE_LIVE_TESTS = "1"; .\.venv-water\Scripts\python.exe -m unittest tests.test_jrc_history -v`

### Study-area map (frontend)

Automatic mode includes a Leaflet map (React-Leaflet 4 for React 18, Leaflet-Geoman for drawing) on OpenStreetMap
tiles with Nominatim place search (submit-only, max 1 request/second, results cached; no API keys). Rectangles fill
the W/S/E/N inputs and are sent as `[west, south, east, north]`; polygons are sent to `/gee/search` and
`/gee/analyze` exactly as drawn and also fill the inputs with their bounding box. Cloud scoring uses the exact
polygon; the image itself is downloaded and processed for the polygon's bounding box. OSM tiles/Nominatim are for
light use: switch `TILE_URL` in `src/flood-detection/AoiMap.jsx` to a hosted provider for production traffic.
Helper tests: `node --test src/flood-detection/aoiGeometry.test.js`.
