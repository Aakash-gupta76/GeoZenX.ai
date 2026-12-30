# Methodology: Sentinel-2 MNDWI water detection (Phase 1)

## Scope
Water detection and water masking with **MNDWI only**. No NDWI, SAR, land-cover, or flood
forecasting. Output is *potential water*; it is not confirmed flood detection.

## Input
Sentinel-2 **Level-2A** GeoTIFFs for the same study area at two dates:

| Band | Role | Native res. | Required |
|---|---|---|---|
| B03 (Green) | MNDWI numerator/denominator | 10 m | yes |
| B11 (SWIR-1) | MNDWI numerator/denominator | 20 m | yes |
| SCL | cloud / shadow / NoData mask | 20 m | yes (can be waived explicitly) |
| B04, B02 | optional true-colour display | 10 m | no |

Alternatively, one file per date:
* **Copernicus L2A `.SAFE` zip**: B03 (10 m, else 20 m), B11, SCL, optional B04/B02 are located inside the zip; date,
  product ID, quantification value and `BOA_ADD_OFFSET` come from `MTD_MSIL2A.xml` (no inference).
* **Multi-band GeoTIFF** (e.g. Google Earth Engine): bands are matched by name (B3/B03, B11, SCL, B4, B2); if the
  file has no band names the user must give band numbers (never guessed). The file cannot say whether values are
  raw DN with the +1000 offset, harmonized DN (Earth Engine `S2_SR_HARMONIZED`, offset already removed) or
  reflectance, so the user chooses. Stacks finer than 20 m are reduced to 20 m by area average, and a 20 m cell is
  invalid if any sub-pixel is invalid in SCL.

8-bit RGB images, screenshots and renders are rejected: they contain no B11 and cannot yield MNDWI.
The existing change-detection uploads are RGB, so they cannot be reused as MNDWI input.

## Steps
1. **Read & validate**: CRS, transform, size, band count, dtype, nominal resolution.
2. **Reflectance**: `reflectance = (DN + BOA_ADD_OFFSET) / 10000`. DN 0 is NoData (NaN), never reflectance 0.
   Processing baseline 04.00 (acquisitions from 2022-01-25) uses offset -1000. The offset is taken
   from the user if given, else inferred from the acquisition date and flagged in the result.
3. **Common grid**: B11's native 20 m grid.
   * B3 10 m -> 20 m by **area average**; a 20 m cell is valid only if all four 10 m pixels are valid.
   * B11 is not resampled. SCL uses nearest neighbour.
   * If the two dates differ in CRS/extent/grid, the after scene is reprojected to the before grid
     (bilinear for reflectance, nearest for SCL); cells outside its footprint become invalid.
4. **Masking**: SCL 0 (NoData), 1 (saturated/defective), 3 (cloud shadow), 8, 9 (cloud), 10 (thin
   cirrus) are invalid; 11 (snow/ice) optionally. SCL class 6 (water) is *not* used to build the mask.
5. **MNDWI** `= (B3 - B11) / (B3 + B11)`. Pixels with non-finite bands, `B3 + B11 <= 1e-6`, or a
   result outside [-1, 1] are invalid (NaN). Computed values are never clipped or rescaled.
6. **Classification** with a configurable threshold `t`:
   * valid and MNDWI >= t -> potential water (1)
   * valid and MNDWI < t -> potential non-water (0)
   * invalid -> unclassified (255)
   The default `t = 0.0` is only a starting value. The same `t` is applied to both dates.
7. **Comparison** over the **jointly valid** pixels only: persistent water, water gained, water lost.
   If the jointly valid fraction is below `min_valid_fraction` (default 0.5) no numbers are reported.

## Flood inundation: comparison with historical water
Runs after steps 1-7, for automatic acquisition only. Code: `flood_classification.py`; settings: `flood_config.py`.

**Data** (Earth Engine, Landsat, 30 m, 1984-2021):
* `JRC/GSW1_4/GlobalSurfaceWater`: occurrence, seasonality, recurrence. Seasonality describes **2021 only** (its
  12-month pixel count equals the 2021 yearly permanent class at both test sites).
* `JRC/GSW1_4/YearlyHistory`: share of recent valid years classed permanent (3) or seasonal (2).
* `JRC/GSW1_4/Metadata`: number of valid observations. Never-water pixels are masked in the main dataset, so a mask
  does not mean missing data; a low observation count does.

**Grid.** JRC is sampled with nearest neighbour directly onto the before-scene 20 m grid, and a response on any other
grid is rejected. This adds no spatial detail: class edges can be off by about one pixel.

**Historical classes** (defaults; all configurable, none calibrated):
* Permanent: occurrence >= 75 % and >= 10 months of water in 2021, **or** permanent in >= 80 % of valid years 2012-2021.
* Seasonal/recurrent: not permanent, and recurrence >= 50 % with occurrence >= 5 %, **or** water in >= 50 % of valid years.
* Yearly rules need at least 5 valid years. Fewer than 20 observations counts as missing history.

**One class per pixel, first match wins:**
1. Uncertain: invalid on either date.
2. Permanent water.
3. Uncertain: water gained, but history is missing or MNDWI is within 0.05 of the threshold on either date.
4. New inundation on seasonal ground.
5. New inundation outside seasonal zones.
6. Seasonal zone, not newly inundated.
7. Other water present on both dates.
8. No water detected after the event.

Inclusive extent = 4 + 5. Strict extent = 5. Both are always reported.

**Areas** are pixel count x pixel area (UTM) inside the exact study area, including drawn polygons. The exclusive
classes add up to the study area. Flood areas are withheld below `min_valid_fraction`.

**Sensitivity.** The seasonal threshold can change the strict extent a lot, so every result lists the strict extent at
30, 50 and 70 %.

## MNDWI interpretation
Range -1..+1. Near +1: stronger likelihood of water. Near -1: stronger likelihood of non-water.
Around 0: ambiguous (mixed pixels, wet soil, shallow/turbid water, shadow). Positive does not mean
"confirmed water".

## Threshold validation (Prayagraj Sangam)
Use `threshold_validation.py`: histogram, threshold sweep (water extent vs threshold), advisory Otsu
value, and `accuracy_against_reference` for a digitised reference water mask or an independent
water layer. Report accuracy only if such a reference exists. The Ganga-Yamuna confluence is
sediment-laden and strongly seasonal: turbid water can have a lower MNDWI than clear water, so test
several thresholds and inspect them visually on the actual scenes.

## Limits
See the "Data quality and limitations" section of every report. In short: MNDWI is a water-likeness
index; shadows, built-up surfaces and wet soil can be misclassified; SCL masking is imperfect; the
20 m grid cannot resolve narrow channels; "water gained" is not a verified flood extent.
