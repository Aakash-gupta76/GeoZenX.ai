# Test results (Phase 1)

Environment: Windows 11. Dedicated `ai-service/water-detection/.venv-water` (Python 3.13; numpy 2.5.5,
rasterio 1.5.2, matplotlib 3.11.2, Pillow 12.3.0, FastAPI 0.168.3, uvicorn 0.58.0). The existing
`ai-service/.venv` was not modified.

All data used in these tests is **synthetic** (generated GeoTIFFs with known values). They check that the
code follows the documented method. They are **not** an accuracy validation and say nothing about
performance on real Sentinel-2 / Prayagraj scenes.

## Automated: 50 tests, all passing

Run: `.venv-water\Scripts\python.exe -m unittest discover -s tests -v`

`tests/test_core.py` (28; also runs with only numpy + Pillow):

| Area | Verified |
|---|---|
| MNDWI | formula on known values; B3+B11 = 0 -> invalid; NaN input; non-physical ratio outside [-1, 1] -> invalid; no clipping/rescaling; shape mismatch rejected |
| Threshold / mask | `>=` rule (inclusive) at several thresholds; three states; invalid never becomes non-water; stats separate valid/invalid |
| Reflectance / masking | `(DN+offset)/10000`; DN 0 -> NaN; 2x2 block mean with NaN propagation; SCL class set |
| Validation | threshold bounds; 8-bit RGB rejected; missing CRS; multiband; resolution warning; date parsing; BOA offset rules |
| Comparison | gained/lost/persistent over jointly valid pixels only; insufficient overlap withholds numbers |
| Threshold tools | sweep monotonic; Otsu on bimodal data (a plateau bug was found and fixed); precision/recall/F1/IoU exact |
| Visualization | water pixels exactly dark blue (0,51,160); invalid hatch never equals non-water colour |
| Pipeline | counts derive from data; cloud rows excluded from stats and change; strict JSON; re-thresholding; mostly-cloudy scene flagged and numbers withheld |

`tests/test_io.py` (6; need rasterio + matplotlib):

* GeoTIFF read; B3 10 m -> 20 m; reflectance scaling with inferred offset.
* End to end from GeoTIFFs; georeferenced GeoTIFF outputs written (EPSG preserved, MNDWI max 0.6 as constructed).
* After scene with a shifted extent is aligned to the before grid; area outside its footprint is invalid (joint valid 0.75).
* After scene in a different CRS (EPSG:32643 vs 32644) is reprojected.
* Invalid inputs: missing SCL (error, or warning when explicitly allowed), 8-bit RGB, corrupt file, missing date and offset.
* Flood PDF is generated (valid `%PDF`) for both normal and insufficient-data cases.

`tests/test_products.py` (16; single-file inputs):

* **.SAFE zip** (synthetic, real directory layout, `MTD_MSIL2A.xml`): date, product ID and BOA offset read from the
  metadata; offset removed; B3 averaged to 20 m; pre-2022 product with no offset -> 0; two zips end to end; rejects
  Level-1C, missing SCL, non-zip, zip that is not Sentinel-2 L2A, XML with entity declarations, malformed XML.
* **Multi-band GeoTIFF** (Earth-Engine-style): bands found by name (B3/B03, B11, SCL, B4, B2); 10 m -> 20 m area
  average; a cloud in ONE 10 m sub-pixel masks the 20 m cell; the three pixel-value types give the expected
  reflectance (and a wrong choice is shown to inflate values, plus a plausibility warning); unnamed bands -> error
  until numbers are given, out-of-range numbers rejected, duplicates rejected; missing SCL policy; RGB render and
  corrupt files rejected; native 20 m stack not resampled.
* The band files in the synthetic `.SAFE` are GeoTIFFs named `*.jp2` (GDAL detects by content). The JPEG2000
  codec and real Copernicus products are therefore **not** exercised.

## Manual / integration checks

* **Live HTTP service** (uvicorn, hand-built multipart): `/analyze` 200 with correct counts and CORS for localhost:3000;
  `/runs/{id}/threshold` re-applies (0.7 -> 0 water; threshold 2 -> 422); PNG files and the PDF report are served;
  `state.npz` is not downloadable; raw uploads are deleted after processing; failed runs leave no directory.
  422 responses for: corrupt TIFF, non-TIFF extension, missing SCL, missing B11, missing date and offset.
  (A found defect: the corrupt-file message leaked a server path; fixed.)
* **`/analyze-product` over HTTP** (live service): `.SAFE` zip -> 200 with date/offset from metadata; stacked GeoTIFF
  -> 200 with detected bands reported; unnamed bands -> 422 listing what was found, 200 once band numbers are
  given; wrong file type for the mode, junk zip, bad mode -> 422; raw uploads deleted afterwards.
* **Report layout reviewed visually** (pages rendered to PNG): content correct; two layout defects (clipped caption,
  overflow into footer) found and fixed. Blue water, hatched invalid areas and legends render as intended.

## Full-stack smoke test (after `src/App.jsx` mounted `<FloodDetection />`)

Started the existing AI service (8000), Express (5001), the water service (8100) and Vite (3000):

* All four health endpoints returned 200; `vite build` succeeds (output sent to a temp directory).
* Existing features still respond: `POST /api/chat` (rule-based reply) and
  `POST /api/check-image-quality` (Express -> FastAPI quality checks on two random PNGs).
  The model-inference endpoint `/api/analyze` was **not** called (it would download model weights).
* Vite serves `App.jsx` (with the new import) and both new modules without errors; the water service answers the
  CORS preflight from `http://127.0.0.1:3000`.
* No browser was driven: the page was **not** rendered or clicked through, so the UI layout and interaction are
  unverified visually.

## Not tested

* Real Sentinel-2 data of any kind (including real .SAFE products with JPEG2000 bands and real Earth Engine exports,
  whose band names are assumed to be stored in the GeoTIFF band descriptions; if not, the band-number fields are the fallback); large-scene memory and run time; real SCL behaviour (thin cloud, haze, shadows).
* Threshold choice for the Prayagraj Sangam; no reference water mask exists, so no accuracy, precision or recall
  figure is claimed.
* The React UI in a browser (files parse with esbuild; the component is not mounted in the app yet).
* Regression of existing features: no existing file was modified (`git diff` is empty), but SegFormer/AdaptFormer,
  transition matrix, existing PDF and chatbot were not re-run.
