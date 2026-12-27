import React, { useCallback, useEffect, useRef, useState } from 'react';
import { MapContainer, TileLayer, useMap } from 'react-leaflet';
import L from 'leaflet';
import 'leaflet/dist/leaflet.css';
import './leafletGlobal';
import '@geoman-io/leaflet-geoman-free';
import '@geoman-io/leaflet-geoman-free/dist/leaflet-geoman.css';
import { Crosshair, RotateCcw, Search, Trash2 } from 'lucide-react';
import { aoiSignature, boundsOfGeometry, cleanGeometry } from './aoiGeometry';

// OpenStreetMap standard tiles: attribution is mandatory and the usage policy allows light use only
// (https://operations.osmfoundation.org/policies/tiles/). For production traffic replace TILE_URL with a
// hosted provider; any key would be a public VITE_* value and should be domain-restricted.
const TILE_URL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png';
const TILE_ATTRIBUTION = '&copy; <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noreferrer">OpenStreetMap</a> contributors';
// Nominatim policy (https://operations.osmfoundation.org/policies/nominatim/): max 1 request/second,
// no search-as-you-type, results cached. Searches run only when the user submits.
const NOMINATIM_URL = 'https://nominatim.openstreetmap.org/search';
const MIN_SEARCH_GAP_MS = 1100;

const WORLD = [[-85, -180], [85, 180]];
const styleFor = (oversize) => ({
  color: oversize ? '#fbbf24' : '#8be0c1', weight: 3, opacity: 1,
  fillColor: oversize ? '#fbbf24' : '#8be0c1', fillOpacity: 0.14,
});
const toBounds = (b) => L.latLngBounds([b.south, b.west], [b.north, b.east]);
const aoiBounds = (aoi) => (!aoi ? null : aoi.kind === 'rect' ? aoi.bounds : boundsOfGeometry(aoi.geometry));

// Lives inside <MapContainer>: owns the single AOI layer and the drawing toolbar.
function AoiEditor({ aoi, oversize, onChange }) {
  const map = useMap();
  const layerRef = useRef(null);
  const sigRef = useRef('none'); // signature of what the map currently shows
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  const emit = useCallback((layer) => {
    const geometry = cleanGeometry(layer.toGeoJSON().geometry);
    const next = layer instanceof L.Rectangle
      ? { kind: 'rect', bounds: boundsOfGeometry(geometry) }
      : { kind: 'polygon', geometry };
    sigRef.current = aoiSignature(next); // our own change: do not redraw when it comes back as a prop
    onChangeRef.current(next);
  }, []);

  const adopt = useCallback((layer) => {
    layerRef.current = layer;
    layer.on('pm:edit', () => emit(layer));
  }, [emit]);

  useEffect(() => {
    map.pm.addControls({
      position: 'topleft',
      drawMarker: false, drawCircleMarker: false, drawPolyline: false, drawCircle: false, drawText: false,
      drawRectangle: true, drawPolygon: true, editMode: true, removalMode: true,
      dragMode: false, cutPolygon: false, rotateMode: false,
    });
    map.pm.setGlobalOptions({ allowSelfIntersection: false, snappable: false, pathOptions: styleFor(false) });

    const onCreate = (event) => {
      if (layerRef.current && layerRef.current !== event.layer) layerRef.current.remove(); // one AOI at a time
      event.layer.setStyle(styleFor(false));
      adopt(event.layer);
      emit(event.layer);
    };
    const onRemove = (event) => {
      if (event.layer !== layerRef.current) return;
      layerRef.current = null;
      sigRef.current = 'none';
      onChangeRef.current(null);
    };
    map.on('pm:create', onCreate);
    map.on('pm:remove', onRemove);
    return () => {
      map.off('pm:create', onCreate);
      map.off('pm:remove', onRemove);
      map.pm.removeControls();
    };
  }, [map, adopt, emit]);

  // Show whatever the inputs say, unless the map itself just produced it.
  useEffect(() => {
    const signature = aoiSignature(aoi);
    if (signature === sigRef.current) {
      layerRef.current?.setStyle(styleFor(oversize));
      return;
    }
    layerRef.current?.remove();
    layerRef.current = null;
    sigRef.current = signature;
    if (!aoi) return;
    const layer = aoi.kind === 'rect'
      ? L.rectangle(toBounds(aoi.bounds), styleFor(oversize))
      : L.geoJSON(aoi.geometry).getLayers()[0];
    layer.setStyle(styleFor(oversize));
    layer.addTo(map);
    adopt(layer);
    const bounds = layer.getBounds();
    if (!map.getBounds().contains(bounds)) map.fitBounds(bounds, { padding: [30, 30], maxZoom: 15 });
  }, [aoi, oversize, map, adopt]);

  return null;
}

export default function AoiMap({ aoi, oversize, disabled, onChange, onReset, onClear }) {
  const [map, setMap] = useState(null);
  const [query, setQuery] = useState('');
  const [results, setResults] = useState(null); // null = no search yet
  const [status, setStatus] = useState('');
  const [searching, setSearching] = useState(false);
  const cache = useRef(new Map());
  const lastRequest = useRef(0);

  const goTo = (box) => {
    if (!map) return;
    const [south, north, west, east] = box.map(Number);
    map.fitBounds([[south, west], [north, east]], { padding: [20, 20], maxZoom: 15 });
  };

  const submit = async (event) => {
    event.preventDefault();
    const text = query.trim();
    if (text.length < 3) {
      setStatus('Type at least 3 characters (a city, village, river or other place).');
      return;
    }
    setStatus('');
    if (cache.current.has(text.toLowerCase())) {
      setResults(cache.current.get(text.toLowerCase()));
      return;
    }
    setSearching(true);
    try {
      const wait = MIN_SEARCH_GAP_MS - (Date.now() - lastRequest.current);
      if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
      lastRequest.current = Date.now();
      const response = await fetch(`${NOMINATIM_URL}?format=jsonv2&limit=5&q=${encodeURIComponent(text)}`, {
        headers: { Accept: 'application/json' },
      });
      if (!response.ok) throw new Error(String(response.status));
      const places = (await response.json()).map((p) => ({ id: p.place_id, name: p.display_name, box: p.boundingbox }));
      cache.current.set(text.toLowerCase(), places);
      setResults(places);
      if (!places.length) setStatus('No matching place found. Try a different spelling or a nearby town.');
      else if (places.length === 1) goTo(places[0].box);
    } catch {
      setStatus('Place search is unavailable right now. You can still pan the map or enter coordinates.');
    } finally {
      setSearching(false);
    }
  };

  const zoomToSelection = () => {
    const bounds = aoiBounds(aoi);
    if (map && bounds) map.fitBounds(toBounds(bounds), { padding: [30, 30], maxZoom: 15 });
  };

  const button = 'inline-flex items-center gap-1.5 rounded-lg border border-white/10 px-2.5 py-1.5 text-[11px] text-slate-200 hover:border-[#8be0c1]/50 disabled:opacity-40';

  return (
    <div className="mb-3">
      <form onSubmit={submit} className="mb-2 flex gap-2">
        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)} disabled={disabled}
          placeholder="Search a city, village, river or landmark…" aria-label="Search for a place"
          className="w-full rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200" />
        <button type="submit" disabled={disabled || searching} className={button}>
          <Search className="h-3.5 w-3.5" /> {searching ? 'Searching…' : 'Find'}
        </button>
      </form>
      {status && <p className="mb-2 text-[11px] text-amber-200">{status}</p>}
      {results?.length > 1 && (
        <ul className="mb-2 max-h-32 overflow-y-auto rounded-lg border border-white/10 bg-black/30 text-[11px]">
          {results.map((place) => (
            <li key={place.id}>
              <button type="button" onClick={() => { goTo(place.box); setResults(null); }}
                className="block w-full px-3 py-1.5 text-left text-slate-300 hover:bg-white/10">{place.name}</button>
            </li>
          ))}
        </ul>
      )}

      <div className="aoi-map overflow-hidden rounded-xl border border-white/10">
        <MapContainer ref={setMap} center={[25.44, 81.85]} zoom={11} minZoom={2} maxBounds={WORLD} maxBoundsViscosity={1}
          zoomControl scrollWheelZoom className="h-[320px] w-full sm:h-[420px]" style={{ background: '#0b1118' }}>
          <TileLayer url={TILE_URL} attribution={TILE_ATTRIBUTION} maxZoom={19} />
          <AoiEditor aoi={aoi} oversize={oversize} onChange={onChange} />
        </MapContainer>
      </div>

      <div className="mt-2 flex flex-wrap items-center gap-2">
        <button type="button" onClick={zoomToSelection} disabled={disabled || !aoi} className={button}>
          <Crosshair className="h-3.5 w-3.5" /> Zoom to selection
        </button>
        <button type="button" onClick={onReset} disabled={disabled} className={button}>
          <RotateCcw className="h-3.5 w-3.5" /> Reset selection
        </button>
        <button type="button" onClick={onClear} disabled={disabled || !aoi} className={button}>
          <Trash2 className="h-3.5 w-3.5" /> Clear selection
        </button>
        <span className="ml-auto text-[10px] text-slate-500">
          Draw with the rectangle / polygon tools on the map; use the edit and trash tools to change or delete it. Place search by Nominatim, © OpenStreetMap contributors.
        </span>
      </div>
    </div>
  );
}
