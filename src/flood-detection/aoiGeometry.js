// Pure helpers for the study-area (AOI) map. No DOM, no Leaflet: unit-testable in Node.
// Coordinates are WGS84 longitude/latitude. Bounds are always {west, south, east, north}.

// Mirrors MAX_AOI_SIDE_KM in ai-service/water-detection/python/gee_acquisition.py.
export const MAX_AOI_SIDE_KM = 25;
export const MIN_AOI_SIDE_KM = 0.1;
export const BBOX_KEYS = ['west', 'south', 'east', 'north'];
export const DEFAULT_BBOX = { west: '81.80', south: '25.40', east: '81.90', north: '25.48' }; // Prayagraj Sangam
export const EMPTY_BBOX = { west: '', south: '', east: '', north: '' };

export const round6 = (value) => Math.round(value * 1e6) / 1e6;

// Wrap a longitude into [-180, 180] (Leaflet reports e.g. 261 when the user pans onto a world copy).
export const wrapLon = (lon) => (lon > 180 || lon < -180 ? ((((lon + 180) % 360) + 360) % 360) - 180 : lon);

function* positions(coordinates) {
  if (Array.isArray(coordinates) && typeof coordinates[0] === 'number') {
    yield coordinates;
  } else if (Array.isArray(coordinates)) {
    for (const item of coordinates) yield* positions(item);
  }
}

// Accepts a GeoJSON Polygon/MultiPolygon, a Feature, or a one-feature FeatureCollection.
// Returns the bare geometry, or null when the input is not a usable polygon.
export function polygonGeometry(value) {
  let geometry = value;
  if (geometry?.type === 'FeatureCollection') {
    if (geometry.features?.length !== 1) return null;
    geometry = geometry.features[0];
  }
  if (geometry?.type === 'Feature') geometry = geometry.geometry;
  if (!geometry || !['Polygon', 'MultiPolygon'].includes(geometry.type) || !Array.isArray(geometry.coordinates)) return null;
  const points = [...positions(geometry.coordinates)];
  if (points.length < 4 || points.some((p) => p.length < 2 || !Number.isFinite(p[0]) || !Number.isFinite(p[1]))) return null;
  return geometry;
}

export function parseGeoJsonText(text) {
  if (!text || !text.trim()) return null;
  try {
    return polygonGeometry(JSON.parse(text));
  } catch {
    return null;
  }
}

export function boundsOfGeometry(geometry) {
  const geo = polygonGeometry(geometry);
  if (!geo) return null;
  const points = [...positions(geo.coordinates)];
  const lons = points.map((p) => p[0]);
  const lats = points.map((p) => p[1]);
  return { west: Math.min(...lons), south: Math.min(...lats), east: Math.max(...lons), north: Math.max(...lats) };
}

// Strings from the four inputs -> numeric bounds, or null if anything is blank, non-numeric or out of order.
export function parseBbox(bbox) {
  if (!bbox || BBOX_KEYS.some((k) => String(bbox[k] ?? '').trim() === '')) return null;
  const [west, south, east, north] = BBOX_KEYS.map((k) => Number(bbox[k]));
  if (![west, south, east, north].every(Number.isFinite)) return null;
  if (!(west >= -180 && east <= 180 && south >= -90 && north <= 90 && west < east && south < north)) return null;
  return { west, south, east, north };
}

export const bboxToStrings = (bounds) =>
  Object.fromEntries(BBOX_KEYS.map((k) => [k, String(round6(bounds[k]))]));

// Backend order: [west, south, east, north].
export const bboxArray = (bounds) => [bounds.west, bounds.south, bounds.east, bounds.north];

export function boundsToPolygon({ west, south, east, north }) {
  return { type: 'Polygon', coordinates: [[[west, south], [east, south], [east, north], [west, north], [west, south]]] };
}

export function sizeKm({ west, south, east, north }) {
  const midLat = (south + north) / 2;
  return {
    widthKm: (east - west) * 111.32 * Math.cos((midLat * Math.PI) / 180),
    heightKm: (north - south) * 110.57,
  };
}

export function aoiSizeIssue(bounds) {
  if (!bounds) return null;
  const { widthKm, heightKm } = sizeKm(bounds);
  if (widthKm > MAX_AOI_SIDE_KM || heightKm > MAX_AOI_SIDE_KM) {
    return `This area is about ${widthKm.toFixed(1)} × ${heightKm.toFixed(1)} km. Direct download supports at most ${MAX_AOI_SIDE_KM} × ${MAX_AOI_SIDE_KM} km; draw a smaller area.`;
  }
  if (widthKm < MIN_AOI_SIDE_KM || heightKm < MIN_AOI_SIDE_KM) return 'This area is under 100 m across; draw a larger area.';
  return null;
}

// Round-trip a Leaflet-drawn geometry into what we store/send: wrapped longitudes, 6-decimal coordinates.
export function cleanGeometry(geometry) {
  const walk = (node) =>
    typeof node[0] === 'number' ? [round6(wrapLon(node[0])), round6(node[1])] : node.map(walk);
  return { type: geometry.type, coordinates: walk(geometry.coordinates) };
}

// Stable identity for "is this the same shape?" so map <-> inputs updates cannot loop.
export function aoiSignature(aoi) {
  if (!aoi) return 'none';
  if (aoi.kind === 'rect') return `R:${BBOX_KEYS.map((k) => round6(aoi.bounds[k])).join(',')}`;
  return `P:${JSON.stringify(cleanGeometry(aoi.geometry).coordinates)}`;
}
