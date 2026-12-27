// Run: node --test src/flood-detection/aoiGeometry.test.js
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  aoiSignature, aoiSizeIssue, bboxArray, bboxToStrings, boundsOfGeometry, boundsToPolygon, cleanGeometry,
  parseBbox, parseGeoJsonText, polygonGeometry, sizeKm, wrapLon, DEFAULT_BBOX
} from './aoiGeometry.js';

const L_SHAPE = {
  type: 'Polygon',
  coordinates: [[[81.80, 25.40], [81.90, 25.40], [81.90, 25.44], [81.84, 25.44], [81.84, 25.48], [81.80, 25.48], [81.80, 25.40]]]
};

test('bbox order is [west, south, east, north]', () => {
  const b = parseBbox(DEFAULT_BBOX);
  assert.deepEqual(bboxArray(b), [81.8, 25.4, 81.9, 25.48]);
});

test('bounds of a polygon are its extremes, not its first corner', () => {
  assert.deepEqual(boundsOfGeometry(L_SHAPE), { west: 81.8, south: 25.4, east: 81.9, north: 25.48 });
});

test('a polygon is not replaced by a rectangle', () => {
  const kept = polygonGeometry({ type: 'Feature', properties: {}, geometry: L_SHAPE });
  assert.deepEqual(kept, L_SHAPE);
  assert.equal(kept.coordinates[0].length, 7);
});

test('parseBbox rejects blank, non-numeric, reversed and out-of-range values', () => {
  const ok = { west: '81.8', south: '25.4', east: '81.9', north: '25.48' };
  assert.ok(parseBbox(ok));
  for (const patch of [{ west: '' }, { east: 'x' }, { west: '82' }, { south: '26' }, { north: '91' }, { west: '-181' }]) {
    assert.equal(parseBbox({ ...ok, ...patch }), null, JSON.stringify(patch));
  }
  assert.equal(parseBbox(null), null);
});

test('bounds -> strings -> bounds round trip', () => {
  const b = { west: 81.8, south: 25.4, east: 81.9, north: 25.48 };
  assert.deepEqual(parseBbox(bboxToStrings(b)), b);
});

test('boundsToPolygon is closed and counter-clockwise from the south-west', () => {
  const ring = boundsToPolygon({ west: 1, south: 2, east: 3, north: 4 }).coordinates[0];
  assert.deepEqual(ring[0], ring[4]);
  assert.deepEqual(ring.slice(0, 4), [[1, 2], [3, 2], [3, 4], [1, 4]]);
});

test('GeoJSON text parsing', () => {
  assert.deepEqual(parseGeoJsonText(JSON.stringify(L_SHAPE)), L_SHAPE);
  assert.deepEqual(parseGeoJsonText(JSON.stringify({ type: 'FeatureCollection', features: [{ type: 'Feature', geometry: L_SHAPE }] })), L_SHAPE);
  for (const bad of ['', '   ', '{', 'null', '{"type":"Point","coordinates":[1,2]}', '{"type":"Polygon","coordinates":[[[1,2],[3,4]]]}',
    '{"type":"FeatureCollection","features":[]}']) {
    assert.equal(parseGeoJsonText(bad), null, bad);
  }
});

test('size check mirrors the backend 25 km limit', () => {
  assert.equal(aoiSizeIssue(parseBbox(DEFAULT_BBOX)), null);
  assert.match(aoiSizeIssue({ west: 80, south: 24, east: 83, north: 27 }), /at most 25/);
  assert.match(aoiSizeIssue({ west: 81, south: 25, east: 81.0005, north: 25.0005 }), /under 100 m/);
  assert.equal(aoiSizeIssue(null), null);
  const { widthKm, heightKm } = sizeKm(parseBbox(DEFAULT_BBOX));
  assert.ok(widthKm > 9 && widthKm < 11 && heightKm > 8 && heightKm < 9.5);
});

test('longitudes from a panned world copy are wrapped', () => {
  assert.equal(wrapLon(261.5), -98.5);
  assert.equal(wrapLon(-200), 160);
  assert.equal(wrapLon(180), 180);
  const g = cleanGeometry({ type: 'Polygon', coordinates: [[[261.123456789, 25.1], [262, 25.1], [262, 25.2], [261.123456789, 25.1]]] });
  assert.equal(g.coordinates[0][0][0], -98.876543);
});

test('signature is stable for the same shape and differs otherwise', () => {
  const b = parseBbox(DEFAULT_BBOX);
  assert.equal(aoiSignature({ kind: 'rect', bounds: b }), aoiSignature({ kind: 'rect', bounds: { ...b, west: b.west + 1e-9 } }));
  assert.notEqual(aoiSignature({ kind: 'rect', bounds: b }), aoiSignature({ kind: 'rect', bounds: { ...b, west: 81.7 } }));
  assert.equal(aoiSignature({ kind: 'polygon', geometry: L_SHAPE }), aoiSignature({ kind: 'polygon', geometry: structuredClone(L_SHAPE) }));
  assert.equal(aoiSignature(null), 'none');
});
