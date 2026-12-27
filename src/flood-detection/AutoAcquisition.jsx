import React, { Suspense, lazy, useMemo, useState } from 'react';
import { Play, RefreshCw, Search } from 'lucide-react';
import { analyzeGee, searchGee } from './floodApi';
import {
  DEFAULT_BBOX, EMPTY_BBOX, aoiSizeIssue, bboxArray, bboxToStrings, boundsOfGeometry, boundsToPolygon,
  parseBbox, parseGeoJsonText, polygonGeometry
} from './aoiGeometry';

// Leaflet is loaded only when the automatic mode is opened (keeps it out of the main bundle).
const AoiMap = lazy(() => import('./AoiMap'));

const input = 'w-full rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200';
const num = (v) => (v === null || v === undefined ? 'n/a' : `${v.toFixed(1)}%`);

function Candidates({ title, search, selected, onSelect, disabled }) {
  return (
    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-4">
      <h4 className="mb-1 font-mono text-xs font-semibold text-[#8be0c1]">{title}</h4>
      <p className="mb-2 text-[11px] text-slate-500">
        Searched {search.searched.from} → {search.searched.to} · {search.candidateCount} image(s) over the study area
      </p>
      {search.warning && (
        <p className="mb-2 rounded border border-amber-400/30 bg-amber-400/10 p-2 text-[11px] text-amber-200">{search.warning}</p>
      )}
      {search.candidates.map((c) => (
        <label key={c.imageId}
          className={`mb-2 block cursor-pointer rounded-lg border p-2 text-[11px] ${selected === c.imageId ? 'border-[#8be0c1]/60 bg-white/[0.04]' : 'border-white/10'}`}>
          <span className="flex items-start gap-2">
            <input type="radio" name={title} checked={selected === c.imageId} disabled={disabled}
              onChange={() => onSelect(c.imageId)} className="mt-0.5" />
            <span className="text-slate-300">
              <span className="font-semibold text-slate-100">{c.acquisitionDate}</span>
              {c.daysFromRequest > 0 && <span className="text-slate-500"> ({c.daysFromRequest} d from requested)</span>}
              {c.recommended && <span className="ml-2 rounded bg-[#8be0c1]/20 px-1.5 py-0.5 text-[10px] text-[#8be0c1]">best</span>}
              {c.tooCloudy && <span className="ml-2 rounded bg-red-400/20 px-1.5 py-0.5 text-[10px] text-red-300">too cloudy</span>}
              <br />
              Clear over study area: <b>{num(c.usablePct)}</b> · Cloud {num(c.cloudPct)} · Shadow {num(c.shadowPct)} ·
              Other masked {num(c.otherInvalidPct)} · Image covers {num(c.aoiCoveragePct)} of area
              <br />
              <span className="font-mono text-slate-500">{c.sceneId}</span>
            </span>
          </span>
        </label>
      ))}
    </div>
  );
}

export default function AutoAcquisition({ studyArea, threshold, thresholdValid, minValid, busy, run, onError }) {
  const [areaMode, setAreaMode] = useState('bbox'); // bbox | geojson
  const [bbox, setBbox] = useState(DEFAULT_BBOX);
  const [geojson, setGeojson] = useState('');
  const [dates, setDates] = useState({ before: '', after: '' });
  const [windowDays, setWindowDays] = useState('5');
  const [search, setSearch] = useState(null);
  const [selected, setSelected] = useState({ before: null, after: null });
  const [allowLow, setAllowLow] = useState(false);
  const [searching, setSearching] = useState(false);

  // The map is a view/editor of the existing inputs: its shape is derived, never stored twice.
  const parsedBox = useMemo(() => parseBbox(bbox), [bbox]);
  const parsedPolygon = useMemo(() => parseGeoJsonText(geojson), [geojson]);
  const mapAoi = areaMode === 'bbox'
    ? (parsedBox ? { kind: 'rect', bounds: parsedBox } : null)
    : (parsedPolygon ? { kind: 'polygon', geometry: parsedPolygon } : null);
  const aoiBoundsNow = mapAoi ? (mapAoi.kind === 'rect' ? mapAoi.bounds : boundsOfGeometry(mapAoi.geometry)) : null;
  const sizeIssue = aoiSizeIssue(aoiBoundsNow);

  const reset = () => { setSearch(null); setSelected({ before: null, after: null }); setAllowLow(false); };
  const edit = (setter) => (value) => { setter(value); reset(); };

  // Map -> inputs. A rectangle fills the coordinate boxes; a polygon keeps its exact GeoJSON and also fills them
  // with its bounding box.
  const fromMap = (next) => {
    reset();
    if (!next) { setBbox(EMPTY_BBOX); setGeojson(''); return; }
    if (next.kind === 'rect') {
      setAreaMode('bbox');
      setBbox(bboxToStrings(next.bounds));
    } else {
      setAreaMode('geojson');
      setGeojson(JSON.stringify(next.geometry));
      setBbox(bboxToStrings(boundsOfGeometry(next.geometry)));
    }
  };
  const resetArea = () => { reset(); setAreaMode('bbox'); setBbox(DEFAULT_BBOX); setGeojson(''); };
  const clearArea = () => { reset(); setBbox(EMPTY_BBOX); setGeojson(''); };
  const switchMode = (id) => {
    reset();
    if (id === 'geojson' && !geojson.trim() && parsedBox) setGeojson(JSON.stringify(boundsToPolygon(parsedBox)));
    setAreaMode(id);
  };
  const editCoordinate = (key, value) => { reset(); setAreaMode('bbox'); setBbox({ ...bbox, [key]: value }); };
  const editGeojson = (text) => {
    reset();
    setGeojson(text);
    const geometry = parseGeoJsonText(text);
    if (geometry) setBbox(bboxToStrings(boundsOfGeometry(geometry)));
  };

  const buildAoi = () => {
    if (areaMode === 'geojson') {
      let parsed;
      try {
        parsed = JSON.parse(geojson);
      } catch {
        throw new Error('The GeoJSON is not valid JSON.');
      }
      const geometry = polygonGeometry(parsed);
      if (!geometry) throw new Error('The study area must be a GeoJSON Polygon or MultiPolygon.');
      return geometry; // the drawn polygon, unchanged
    }
    if (!parsedBox) throw new Error('Enter west, south, east and north as numbers (west < east, south < north).');
    return { bbox: bboxArray(parsedBox) }; // [west, south, east, north]
  };

  const payload = () => ({
    aoi: buildAoi(), beforeDate: dates.before, afterDate: dates.after,
    windowDays: Number(windowDays), minValidFraction: Number(minValid)
  });

  const datesReady = dates.before && dates.after;
  const doSearch = async () => {
    onError('');
    setSearching(true);
    try {
      const data = await searchGee(payload());
      setSearch(data);
      setSelected({ before: data.before.selected?.imageId || null, after: data.after.selected?.imageId || null });
      setAllowLow(false);
    } catch (e) {
      reset();
      onError(e.message);
    } finally {
      setSearching(false);
    }
  };

  const chosen = (key) => search?.[key]?.candidates.find((c) => c.imageId === selected[key]);
  const lowQuality = ['before', 'after'].some((k) => chosen(k)?.tooCloudy);
  const canProcess = search && selected.before && selected.after && thresholdValid && (!lowQuality || allowLow);

  const process = () => {
    onError('');
    return run(() => analyzeGee({
      ...payload(), beforeImageId: selected.before, afterImageId: selected.after,
      studyArea, threshold: Number(threshold), allowLowQuality: allowLow
    }));
  };

  return (
    <div className="mb-6 rounded-xl border border-[#8be0c1]/25 bg-[#8be0c1]/[0.03] p-4">
      <h3 className="font-mono text-sm font-semibold text-[#8be0c1]">Automatic Sentinel-2 acquisition (Google Earth Engine)</h3>
      <p className="mb-3 mt-1 text-[11px] text-slate-400">
        Choose the study area and two dates. GeoZenX finds Sentinel-2 Level-2A images within the search window, scores
        clouds and shadows over <i>your</i> area, and lets you review them before processing. B3, B11 and SCL are fetched
        at 20 m and run through the same MNDWI pipeline as uploaded files. Study area name, threshold and minimum valid
        fraction below apply to this method too.
      </p>

      <div className="mb-2 flex overflow-hidden rounded-lg border border-white/10 text-xs">
        {[['bbox', 'Bounding box'], ['geojson', 'GeoJSON polygon']].map(([id, text]) => (
          <button key={id} disabled={busy || searching} onClick={() => switchMode(id)}
            className={`flex-1 px-3 py-2 ${areaMode === id ? 'bg-white/10 text-white' : 'text-slate-400'}`}>{text}</button>
        ))}
      </div>
      <Suspense fallback={<div className="mb-3 flex h-[320px] items-center justify-center rounded-xl border border-white/10 text-xs text-slate-500">Loading map…</div>}>
        <AoiMap aoi={mapAoi} oversize={Boolean(sizeIssue)} disabled={busy || searching}
          onChange={fromMap} onReset={resetArea} onClear={clearArea} />
      </Suspense>

      <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
        {[['west', 'West (lon)'], ['south', 'South (lat)'], ['east', 'East (lon)'], ['north', 'North (lat)']].map(([k, label]) => (
          <label key={k} className="text-[11px] text-slate-400">{label}
            <input type="number" step="0.001" className={input} value={bbox[k]} disabled={busy || searching}
              onChange={(e) => editCoordinate(k, e.target.value)} />
          </label>
        ))}
      </div>
      {areaMode === 'geojson' && (
        <>
          <p className="mb-2 text-[10px] text-slate-500">
            The polygon below is sent exactly as drawn; the boxes above show its bounding box. Editing a coordinate switches back to a rectangle.
          </p>
          <label className="mb-3 block text-[11px] text-slate-400">GeoJSON Polygon / Feature (WGS84 lon, lat)
            <textarea rows={4} className={`${input} font-mono`} value={geojson} disabled={busy || searching}
              placeholder='{"type":"Polygon","coordinates":[[[81.8,25.4],[81.9,25.4],[81.9,25.48],[81.8,25.48],[81.8,25.4]]]}'
              onChange={(e) => editGeojson(e.target.value)} />
          </label>
        </>
      )}
      {sizeIssue && <p role="alert" className="mb-2 text-[11px] text-amber-200">{sizeIssue}</p>}
      {!mapAoi && !sizeIssue && <p className="mb-2 text-[11px] text-slate-500">No study area selected yet: draw one on the map or enter coordinates.</p>}
      <p className="mb-3 text-[10px] text-slate-500">Direct download supports areas up to about 25 × 25 km. A polygon is used exactly for cloud scoring; the image itself is downloaded as the polygon's bounding box.</p>

      <div className="mb-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
        <label className="text-[11px] text-slate-400">Before-flood date
          <input type="date" className={input} value={dates.before} disabled={busy || searching}
            onChange={(e) => edit(setDates)({ ...dates, before: e.target.value })} />
        </label>
        <label className="text-[11px] text-slate-400">After-flood date
          <input type="date" className={input} value={dates.after} disabled={busy || searching}
            onChange={(e) => edit(setDates)({ ...dates, after: e.target.value })} />
        </label>
        <label className="text-[11px] text-slate-400">Search window (± days, 0–15)
          <input type="number" min="0" max="15" className={input} value={windowDays} disabled={busy || searching}
            onChange={(e) => edit(setWindowDays)(e.target.value)} />
        </label>
      </div>

      <div className="mb-3 flex justify-center">
        <button onClick={doSearch} disabled={busy || searching || !datesReady || !mapAoi || Boolean(sizeIssue)}
          className="flex items-center gap-2 rounded-xl border border-[#8be0c1]/50 px-6 py-2.5 text-xs font-bold text-[#8be0c1] disabled:cursor-not-allowed disabled:opacity-40">
          {searching ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Search className="h-4 w-4" />}
          <span>{searching ? 'SEARCHING…' : 'SEARCH SENTINEL-2 IMAGES'}</span>
        </button>
      </div>

      {search && (
        <>
          <div className="mb-3 grid grid-cols-1 gap-4 md:grid-cols-2">
            <Candidates title="Before event" search={search.before} selected={selected.before}
              onSelect={(id) => setSelected({ ...selected, before: id })} disabled={busy} />
            <Candidates title="After event" search={search.after} selected={selected.after}
              onSelect={(id) => setSelected({ ...selected, after: id })} disabled={busy} />
          </div>
          {lowQuality && (
            <label className="mb-3 flex items-center gap-2 text-[11px] text-amber-200">
              <input type="checkbox" checked={allowLow} onChange={(e) => setAllowLow(e.target.checked)} disabled={busy} />
              A selected image is below the minimum clear fraction. Process it anyway (results for hidden pixels are withheld, not estimated).
            </label>
          )}
          <div className="flex justify-center">
            <button onClick={process} disabled={busy || !canProcess}
              className="main-action flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-500 to-blue-600 px-8 py-3 text-sm font-bold text-space-950 disabled:cursor-not-allowed disabled:opacity-40">
              {busy ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4 fill-current" />}
              <span>{busy ? 'DOWNLOADING & PROCESSING…' : 'PROCESS SELECTED IMAGES'}</span>
            </button>
          </div>
        </>
      )}
    </div>
  );
}
