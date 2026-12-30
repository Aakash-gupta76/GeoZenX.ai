// Client for the standalone water-detection service (ai-service/water-detection, port 8100).
// Independent of src/api.js and the Express server.

const WATER_API_URL = (import.meta.env.VITE_WATER_API_URL || 'http://127.0.0.1:8100').replace(/\/$/, '');

const readJson = async (response) => {
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    throw new Error(body?.detail || body?.error || `Request failed with status ${response.status}`);
  }
  return body;
};

const unreachable = () => new Error(
  'The water-detection service is unreachable. Start it on port 8100 (see ai-service/water-detection/README.md).'
);

export const SCENE_FILES = [
  { key: 'Green', label: 'B03 – Green (10 m)', required: true },
  { key: 'Swir', label: 'B11 – SWIR-1 (20 m)', required: true },
  { key: 'Scl', label: 'SCL – cloud/shadow mask (20 m)', required: true },
  { key: 'Red', label: 'B04 – Red (optional, true colour)', required: false },
  { key: 'Blue', label: 'B02 – Blue (optional, true colour)', required: false }
];

export const analyzeWater = async ({ studyArea, threshold, minValidFraction, before, after }) => {
  const form = new FormData();
  form.append('studyArea', studyArea || '');
  form.append('threshold', String(threshold));
  form.append('minValidFraction', String(minValidFraction));

  for (const [prefix, scene] of [['before', before], ['after', after]]) {
    for (const { key } of SCENE_FILES) {
      const file = scene.files[key];
      if (file) form.append(`${prefix}${key}`, file, file.name);
    }
    form.append(`${prefix}Date`, scene.date || '');
    form.append(`${prefix}ProductId`, scene.productId || '');
    form.append(`${prefix}BoaOffset`, scene.boaOffset ?? '');
  }

  let response;
  try {
    response = await fetch(`${WATER_API_URL}/analyze`, { method: 'POST', body: form });
  } catch {
    throw unreachable();
  }
  return (await readJson(response)).data;
};

// Single-file mode: one Copernicus L2A .SAFE zip ("safe") or one multi-band GeoTIFF ("stack") per date.
export const analyzeProducts = async ({
  mode, studyArea, threshold, minValidFraction, before, after, valueType, bandNumbers, allowMissingScl
}) => {
  const form = new FormData();
  form.append('mode', mode);
  form.append('studyArea', studyArea || '');
  form.append('threshold', String(threshold));
  form.append('minValidFraction', String(minValidFraction));
  form.append('allowMissingScl', String(Boolean(allowMissingScl)));
  form.append('beforeProduct', before.file, before.file.name);
  form.append('afterProduct', after.file, after.file.name);
  form.append('beforeDate', before.date || '');
  form.append('afterDate', after.date || '');
  form.append('beforeProductId', before.productId || '');
  form.append('afterProductId', after.productId || '');
  if (mode === 'stack') {
    form.append('valueType', valueType);
    const fields = { green: 'stackGreenBand', swir: 'stackSwirBand', scl: 'stackSclBand', red: 'stackRedBand', blue: 'stackBlueBand' };
    for (const [key, field] of Object.entries(fields)) form.append(field, bandNumbers[key] || '');
  }

  let response;
  try {
    response = await fetch(`${WATER_API_URL}/analyze-product`, { method: 'POST', body: form });
  } catch {
    throw unreachable();
  }
  return (await readJson(response)).data;
};

// Automatic acquisition (Google Earth Engine). Credentials stay in the Python service; the browser only
// sends the study area, dates and chosen scene ids.
const postJson = async (path, payload) => {
  let response;
  try {
    response = await fetch(`${WATER_API_URL}${path}`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload)
    });
  } catch {
    throw unreachable();
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = Array.isArray(body?.detail) ? 'The request was not valid. Check the area and dates.' : body?.detail;
    throw new Error(detail || `Request failed with status ${response.status}`);
  }
  return body.data;
};

export const searchGee = (payload) => postJson('/gee/search', payload);
export const analyzeGee = (payload) => postJson('/gee/analyze', payload);
export const changeFloodSettings = (runId, settings) => postJson(`/runs/${runId}/flood`, settings);

export const changeThreshold = async (runId, threshold) => {
  const form = new FormData();
  form.append('threshold', String(threshold));
  let response;
  try {
    response = await fetch(`${WATER_API_URL}/runs/${runId}/threshold`, { method: 'POST', body: form });
  } catch {
    throw unreachable();
  }
  return (await readJson(response)).data;
};

// Cache-bust with the generation time so a re-thresholded image is never served stale.
export const fileUrl = (result, key) =>
  `${WATER_API_URL}/runs/${result.runId}/files/${result.files[key]}?v=${encodeURIComponent(result.generatedAt)}`;

export const reportUrl = (result) => `${WATER_API_URL}/runs/${result.runId}/report?v=${encodeURIComponent(result.generatedAt)}`;
