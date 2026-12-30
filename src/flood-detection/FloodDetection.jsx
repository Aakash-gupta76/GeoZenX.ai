import React, { useState } from 'react';
import { Droplets, Download, RefreshCw, Play, Upload } from 'lucide-react';
import AutoAcquisition from './AutoAcquisition';
import FloodInundation from './FloodInundation';
import { SCENE_FILES, analyzeProducts, analyzeWater, changeThreshold, fileUrl, reportUrl } from './floodApi';

const emptyScene = () => ({ files: {}, date: '', productId: '', boaOffset: '' });
const DARK_BLUE = 'rgb(0, 51, 160)';

const pct = (value) => (value === null || value === undefined ? 'n/a' : `${(value * 100).toFixed(2)}%`);
const pctNum = (value) => (value === null || value === undefined ? 'n/a' : `${value.toFixed(2)}%`);
const km2 = (value) => (value === null || value === undefined ? 'n/a' : `${value.toFixed(3)} km²`);

function ScenePicker({ title, scene, onChange, disabled }) {
  const setField = (field, value) => onChange({ ...scene, [field]: value });
  const setFile = (key, file) => onChange({ ...scene, files: { ...scene.files, [key]: file || undefined } });
  const input = 'w-full rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200';

  return (
    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-4">
      <h3 className="mb-3 font-mono text-xs font-semibold text-[#8be0c1]">{title}</h3>
      <div className="mb-3 grid grid-cols-2 gap-2">
        <label className="text-[11px] text-slate-400">Acquisition date
          <input type="date" className={input} value={scene.date} disabled={disabled}
            onChange={(e) => setField('date', e.target.value)} />
        </label>
        <label className="text-[11px] text-slate-400">BOA offset (blank = infer from date)
          <input type="number" className={input} placeholder="-1000 or 0" value={scene.boaOffset} disabled={disabled}
            onChange={(e) => setField('boaOffset', e.target.value)} />
        </label>
        <label className="col-span-2 text-[11px] text-slate-400">Product ID (optional)
          <input type="text" className={input} value={scene.productId} disabled={disabled}
            onChange={(e) => setField('productId', e.target.value)} />
        </label>
      </div>
      {SCENE_FILES.map(({ key, label, required }) => (
        <label key={key} className="mb-2 flex items-center justify-between gap-3 text-[11px] text-slate-300">
          <span>{label}{required && <span className="text-red-300"> *</span>}</span>
          <span className="flex items-center gap-2">
            <span className="max-w-[140px] truncate font-mono text-slate-500">{scene.files[key]?.name || 'no file'}</span>
            <span className="inline-flex cursor-pointer items-center gap-1 rounded border border-white/10 px-2 py-1 hover:border-[#8be0c1]/50">
              <Upload className="h-3 w-3" /> Choose
              <input type="file" accept=".tif,.tiff" className="hidden" disabled={disabled}
                onChange={(e) => setFile(key, e.target.files?.[0])} />
            </span>
          </span>
        </label>
      ))}
    </div>
  );
}

function QuickFile({ title, state, onChange, mode, disabled }) {
  const input = 'w-full rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200';
  const accept = mode === 'safe' ? '.zip' : '.tif,.tiff';
  return (
    <div className="rounded-xl border border-white/10 bg-white/[0.02] p-4">
      <h4 className="mb-3 font-mono text-xs font-semibold text-[#8be0c1]">{title}</h4>
      <label className="flex items-center justify-between gap-3 text-[11px] text-slate-300">
        <span>{mode === 'safe' ? 'Sentinel-2 L2A product (.zip of the .SAFE folder)' : 'Multi-band GeoTIFF (B3, B11, SCL…)'}</span>
        <span className="flex items-center gap-2">
          <span className="max-w-[160px] truncate font-mono text-slate-500">{state.file?.name || 'no file'}</span>
          <span className="inline-flex cursor-pointer items-center gap-1 rounded border border-white/10 px-2 py-1 hover:border-[#8be0c1]/50">
            <Upload className="h-3 w-3" /> Choose
            <input type="file" accept={accept} className="hidden" disabled={disabled}
              onChange={(e) => onChange({ ...state, file: e.target.files?.[0] || null })} />
          </span>
        </span>
      </label>
      {mode === 'safe' ? (
        <p className="mt-3 text-[11px] text-slate-500">
          Acquisition date, product ID, reflectance scale and BOA offset are read from the product's own metadata.
        </p>
      ) : (
        <div className="mt-3 grid grid-cols-2 gap-2">
          <label className="text-[11px] text-slate-400">Acquisition date (for the report)
            <input type="date" className={input} value={state.date} disabled={disabled}
              onChange={(e) => onChange({ ...state, date: e.target.value })} />
          </label>
          <label className="text-[11px] text-slate-400">Product ID (optional)
            <input type="text" className={input} value={state.productId} disabled={disabled}
              onChange={(e) => onChange({ ...state, productId: e.target.value })} />
          </label>
        </div>
      )}
    </div>
  );
}

function Panel({ title, src, alt }) {
  return (
    <figure className="rounded-lg border border-white/10 bg-black/20 p-2">
      <figcaption className="mb-1 font-mono text-[11px] text-slate-300">{title}</figcaption>
      <img src={src} alt={alt} className="w-full" style={{ imageRendering: 'pixelated' }} />
    </figure>
  );
}

export default function FloodDetection() {
  const [studyArea, setStudyArea] = useState('Prayagraj Sangam');
  const [threshold, setThreshold] = useState('0');
  const [minValid, setMinValid] = useState('0.5');
  const [before, setBefore] = useState(emptyScene());
  const [after, setAfter] = useState(emptyScene());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState(null);
  const [view, setView] = useState('mask'); // mask | overlay | mndwi
  const [quickMode, setQuickMode] = useState('safe'); // safe | stack
  const [quickBefore, setQuickBefore] = useState({ file: null, date: '', productId: '' });
  const [quickAfter, setQuickAfter] = useState({ file: null, date: '', productId: '' });
  const [valueType, setValueType] = useState('harmonized');
  const [bandNumbers, setBandNumbers] = useState({});
  const [allowMissingScl, setAllowMissingScl] = useState(false);
  const [source, setSource] = useState('auto'); // auto (Google Earth Engine) | manual (upload)

  const ready = (scene) => ['Green', 'Swir', 'Scl'].every((k) => scene.files[k]);
  const thresholdValue = Number(threshold);
  const thresholdValid = threshold !== '' && Number.isFinite(thresholdValue) && thresholdValue >= -1 && thresholdValue <= 1;

  const run = async (task) => {
    setBusy(true);
    setError('');
    try {
      setResult(await task());
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  const analyze = () => run(() => analyzeWater({
    studyArea, threshold: thresholdValue, minValidFraction: Number(minValid), before, after
  }));
  const quickReady = Boolean(quickBefore.file && quickAfter.file);
  const analyzeQuick = () => run(() => analyzeProducts({
    mode: quickMode, studyArea, threshold: thresholdValue, minValidFraction: Number(minValid),
    before: quickBefore, after: quickAfter, valueType, bandNumbers, allowMissingScl
  }));
  const reapply = () => result && run(() => changeThreshold(result.runId, thresholdValue));

  const field = 'rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200';
  const secondary = view === 'mndwi' ? 'mndwi' : view === 'overlay' ? 'overlay' : 'mask';
  const secondaryLabel = { mask: 'MNDWI water mask', overlay: 'Water over original', mndwi: 'Continuous MNDWI' }[secondary];

  return (
    <section id="flood-detection" className="mx-auto mt-4 max-w-6xl px-4 py-6">
      <div className="workspace-card relative p-5 sm:p-7">
        <div className="mb-6 border-b border-white/10 pb-4">
          <div className="flex items-center gap-2">
            <Droplets className="h-5 w-5 text-cyan-400" />
            <h2 className="text-xl font-bold tracking-tight text-white">Flood Detection</h2>
          </div>
          <p className="mt-1 text-xs text-slate-400">
            Sentinel-2 Level-2A MNDWI = (B3 − B11) / (B3 + B11). This identifies water-like surfaces; it is not
            confirmed flood detection. RGB images cannot be used: real B3 and B11 GeoTIFFs are required, and they
            are uploaded separately from the change-detection images above.
          </p>
        </div>

        <div className="mb-5 flex overflow-hidden rounded-lg border border-white/10 text-xs">
          {[['auto', 'Option A: Automatic acquisition (Sentinel-2 via Google Earth Engine)'], ['manual', 'Option B: Manual upload']].map(([id, text]) => (
            <button key={id} disabled={busy} onClick={() => setSource(id)}
              className={`flex-1 px-3 py-2 ${source === id ? 'bg-white/10 text-white' : 'text-slate-400'}`}>{text}</button>
          ))}
        </div>

        {source === 'auto' && (
          <AutoAcquisition studyArea={studyArea} threshold={thresholdValue} thresholdValid={thresholdValid}
            minValid={minValid} busy={busy} run={run} onError={setError} />
        )}

        {source === 'manual' && (<>
        {/* Quick upload: one file per date */}
        <div className="mb-6 rounded-xl border border-[#8be0c1]/25 bg-[#8be0c1]/[0.03] p-4">
          <h3 className="font-mono text-sm font-semibold text-[#8be0c1]">Quick upload: one file per date</h3>
          <p className="mb-3 mt-1 text-[11px] text-slate-400">
            Upload a Copernicus Sentinel-2 L2A product or a Google Earth Engine GeoTIFF. The bands are found
            automatically. Study area, threshold and minimum valid fraction below are used for this method too.
          </p>
          <div className="mb-3 flex overflow-hidden rounded-lg border border-white/10 text-xs">
            {[['safe', 'Copernicus .SAFE zip (Level-2A)'], ['stack', 'Google Earth Engine GeoTIFF']].map(([id, text]) => (
              <button key={id} disabled={busy}
                onClick={() => { setQuickMode(id); setQuickBefore({ ...quickBefore, file: null }); setQuickAfter({ ...quickAfter, file: null }); }}
                className={`flex-1 px-3 py-2 ${quickMode === id ? 'bg-white/10 text-white' : 'text-slate-400'}`}>{text}</button>
            ))}
          </div>

          <div className="mb-3 grid grid-cols-1 gap-4 md:grid-cols-2">
            <QuickFile title="Before event" state={quickBefore} onChange={setQuickBefore} mode={quickMode} disabled={busy} />
            <QuickFile title="After event" state={quickAfter} onChange={setQuickAfter} mode={quickMode} disabled={busy} />
          </div>

          {quickMode === 'stack' && (
            <div className="mb-3 rounded-lg border border-white/10 p-3 text-[11px] text-slate-300">
              <label className="block text-slate-400">Pixel values in the file are
                <select value={valueType} onChange={(e) => setValueType(e.target.value)} disabled={busy}
                  className="mt-1 w-full rounded-lg border border-white/10 bg-black/20 px-3 py-2 text-xs text-slate-200">
                  <option value="harmonized">Digital numbers without offset (Earth Engine S2_SR_HARMONIZED), ÷ 10000</option>
                  <option value="raw_1000">Digital numbers with the +1000 offset (non-harmonized), (DN − 1000) ÷ 10000</option>
                  <option value="reflectance">Already reflectance (0–1)</option>
                </select>
              </label>
              <p className="mt-1 text-slate-500">A file cannot tell us this. A wrong choice shifts every MNDWI value, so check how it was exported.</p>
              <details className="mt-2">
                <summary className="cursor-pointer text-slate-400">Band numbers (only needed if the file has no band names)</summary>
                <div className="mt-2 grid grid-cols-2 gap-2 sm:grid-cols-5">
                  {[['green', 'B3 Green *'], ['swir', 'B11 SWIR *'], ['scl', 'SCL *'], ['red', 'B4 Red'], ['blue', 'B2 Blue']].map(([key, label]) => (
                    <label key={key} className="text-slate-400">{label}
                      <input type="number" min="1" placeholder="auto" disabled={busy}
                        className="w-full rounded-lg border border-white/10 bg-black/20 px-2 py-1.5 text-xs text-slate-200"
                        value={bandNumbers[key] || ''} onChange={(e) => setBandNumbers({ ...bandNumbers, [key]: e.target.value })} />
                    </label>
                  ))}
                </div>
              </details>
              <label className="mt-2 flex items-center gap-2 text-slate-400">
                <input type="checkbox" checked={allowMissingScl} onChange={(e) => setAllowMissingScl(e.target.checked)} disabled={busy} />
                Proceed without an SCL band (clouds and shadows will NOT be masked; not recommended)
              </label>
            </div>
          )}

          <div className="flex justify-center">
            <button onClick={analyzeQuick} disabled={busy || !quickReady || !thresholdValid}
              className="main-action flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-500 to-blue-600 px-8 py-3 text-sm font-bold text-space-950 disabled:cursor-not-allowed disabled:opacity-40">
              {busy ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4 fill-current" />}
              <span>{busy ? 'PROCESSING…' : 'CALCULATE FROM UPLOADED PRODUCTS'}</span>
            </button>
          </div>
        </div>

        </>)}

        <h3 className="mb-2 font-mono text-xs font-semibold text-slate-400">ANALYSIS SETTINGS (used by both methods)</h3>
        <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
          <label className="text-[11px] text-slate-400">Study area
            <input className={`${field} w-full`} value={studyArea} onChange={(e) => setStudyArea(e.target.value)} disabled={busy} />
          </label>
          <label className="text-[11px] text-slate-400">MNDWI water threshold (−1 … +1)
            <input type="number" step="0.01" min="-1" max="1" className={`${field} w-full`} value={threshold}
              onChange={(e) => setThreshold(e.target.value)} disabled={busy} />
            <span className="text-[10px] text-slate-500">0 is only a starting point. Validate it for the study area.</span>
          </label>
          <label className="text-[11px] text-slate-400">Minimum valid-pixel fraction
            <input type="number" step="0.05" min="0" max="1" className={`${field} w-full`} value={minValid}
              onChange={(e) => setMinValid(e.target.value)} disabled={busy} />
          </label>
        </div>

        {source === 'manual' && (<>
        <h3 className="mb-1 font-mono text-sm font-semibold text-slate-300">Or upload each band manually</h3>
        <p className="mb-3 text-[11px] text-slate-500">Use this if you already have separate band files (B03, B11, SCL) for each date.</p>
        <div className="mb-5 grid grid-cols-1 gap-4 md:grid-cols-2">
          <ScenePicker title="Before event – Sentinel-2 L2A" scene={before} onChange={setBefore} disabled={busy} />
          <ScenePicker title="After event – Sentinel-2 L2A" scene={after} onChange={setAfter} disabled={busy} />
        </div>

        </>)}

        <div className="flex flex-col items-center gap-2">
          {source === 'manual' && <button
            onClick={analyze}
            disabled={busy || !thresholdValid || !ready(before) || !ready(after)}
            className="main-action flex items-center gap-2 rounded-xl bg-gradient-to-r from-cyan-500 to-blue-600 px-8 py-3 text-sm font-bold text-space-950 disabled:cursor-not-allowed disabled:opacity-40"
          >
            {busy ? <RefreshCw className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4 fill-current" />}
            <span>{busy ? 'PROCESSING…' : 'CALCULATE MNDWI WATER MASKS'}</span>
          </button>}
          {error && <p role="alert" className="max-w-2xl text-center text-xs text-red-300">{error}</p>}
        </div>

        {result && (
          <div className="mt-8">
            {result.overallStatus !== 'ok' && (
              <p className="mb-4 rounded-lg border border-amber-400/30 bg-amber-400/10 p-3 text-xs text-amber-200">
                Not enough valid (cloud-free, data-bearing) pixels in one or both scenes, or in their overlap, for
                reliable statistics. Affected numbers are withheld rather than estimated.
              </p>
            )}

            <div className="mb-4 grid grid-cols-1 gap-3 md:grid-cols-2">
              {['before', 'after'].map((k) => {
                const sc = result.scenes[k];
                return (
                  <div key={k} className="rounded-xl border border-white/10 p-3 text-[11px] text-slate-300">
                    <h4 className="mb-1 font-mono font-semibold capitalize text-[#8be0c1]">{k} – detected input</h4>
                    <p>Date: {sc.acquisitionDate || 'not provided'} · Product: {sc.productId || 'not provided'}</p>
                    {sc.acquisition && (
                      <p className="text-slate-400">
                        Source: Google Earth Engine (COPERNICUS/S2_SR_HARMONIZED) · tile {sc.acquisition.mgrsTile} · baseline {sc.acquisition.processingBaseline} · image covers {pctNum(sc.acquisition.aoiCoveragePct)} of the study area
                      </p>
                    )}
                    <p>Reflectance offset: {sc.boaOffset} <span className="text-slate-500">({sc.boaOffsetNote})</span></p>
                    {sc.sourceFiles && (
                      <p className="text-slate-500">
                        {Object.entries(sc.sourceFiles).filter(([, v]) => v).map(([b, v]) => `${b}: ${v}`).join(' · ')}
                      </p>
                    )}
                    {sc.cloudStats && (
                      <p className="mt-1 text-slate-200">
                        Cloud + shadow: {pctNum(sc.cloudStats.cloudAndShadowCoveragePercent)} · Valid (clear) coverage: {pctNum(sc.cloudStats.validCoveragePercent)}
                        <span className="text-slate-500"> (of study area; NoData excluded)</span>
                      </p>
                    )}
                    {sc.warnings?.length > 0 && (
                      <ul className="mt-1 list-disc pl-4 text-amber-200">
                        {sc.warnings.map((w) => <li key={w}>{w}</li>)}
                      </ul>
                    )}
                  </div>
                );
              })}
            </div>

            <div className="mb-4 flex flex-wrap items-center gap-3">
              <div className="flex overflow-hidden rounded-lg border border-white/10 text-xs">
                {[['mask', 'Water mask'], ['overlay', 'Overlay'], ['mndwi', 'MNDWI values']].map(([id, text]) => (
                  <button key={id} onClick={() => setView(id)}
                    className={`px-3 py-1.5 ${view === id ? 'bg-white/10 text-white' : 'text-slate-400'}`}>{text}</button>
                ))}
              </div>
              <button onClick={reapply} disabled={busy || !thresholdValid}
                className="rounded-lg border border-white/10 px-3 py-1.5 text-xs text-slate-200 hover:border-[#8be0c1]/50 disabled:opacity-40">
                Re-apply threshold {thresholdValid ? thresholdValue : ''} (current: {result.threshold})
              </button>
              <a href={reportUrl(result)} target="_blank" rel="noreferrer"
                className="ml-auto inline-flex items-center gap-2 rounded-lg bg-[#8be0c1] px-4 py-2 text-xs font-bold text-space-950">
                <Download className="h-4 w-4" /> Download Flood Detection Report
              </a>
            </div>

            <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
              <Panel title={`Before – original (${result.scenes.before.acquisitionDate || 'date n/a'})`}
                src={fileUrl(result, 'before_original')} alt="Before-event original satellite image" />
              <Panel title={`Before – ${secondaryLabel}`} src={fileUrl(result, `before_${secondary}`)} alt="Before-event water result" />
              <Panel title={`After – original (${result.scenes.after.acquisitionDate || 'date n/a'})`}
                src={fileUrl(result, 'after_original')} alt="After-event original satellite image" />
              <Panel title={`After – ${secondaryLabel}`} src={fileUrl(result, `after_${secondary}`)} alt="After-event water result" />
            </div>

            {result.files.before_cloud_masked && (
              <div className="mt-4">
                <h4 className="mb-2 font-mono text-xs font-semibold text-slate-400">CLOUD MASKING (SCL) – masked pixels are NoData, not non-water</h4>
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  {['before', 'after'].flatMap((k) => [
                    <Panel key={`${k}m`} title={`${k === 'before' ? 'Before' : 'After'} – cloud-masked image`}
                      src={fileUrl(result, `${k}_cloud_masked`)} alt={`${k}-event cloud-masked satellite image`} />,
                    <Panel key={`${k}c`} title={`${k === 'before' ? 'Before' : 'After'} – cloud (white) / shadow (grey) / other masked (pink)`}
                      src={fileUrl(result, `${k}_cloud_mask`)} alt={`${k}-event cloud and shadow mask`} />
                  ])}
                </div>
              </div>
            )}

            <div className="mt-4 flex flex-wrap gap-4 text-[11px] text-slate-300">
              {['water', 'nonWater', 'invalid'].map((k) => (
                <span key={k} className="flex items-center gap-1.5">
                  <span className="inline-block h-3 w-3 border border-white/30"
                    style={{ background: k === 'water' ? DARK_BLUE : `rgb(${result.legend[k].rgb.join(',')})` }} />
                  {result.legend[k].label}
                </span>
              ))}
            </div>

            <div className="mt-6 grid grid-cols-1 gap-4 md:grid-cols-2">
              {['before', 'after'].map((k) => {
                const s = result.scenes[k].stats;
                return (
                  <div key={k} className="rounded-xl border border-white/10 p-4 text-xs text-slate-300">
                    <h4 className="mb-2 font-mono font-semibold capitalize text-[#8be0c1]">{k} event</h4>
                    <p>Valid pixels: {s.validPixels.toLocaleString()} ({pct(s.validFraction)}); invalid/masked: {s.invalidPixels.toLocaleString()} ({pct(s.invalidFraction)})</p>
                    <p>Potential water area: {km2(s.waterAreaKm2)} ({pct(s.waterFractionOfValid)} of valid)</p>
                  </div>
                );
              })}
            </div>

            <div className="mt-4 rounded-xl border border-white/10 p-4 text-xs text-slate-300">
              <h4 className="mb-2 font-mono font-semibold text-[#8be0c1]">Water-extent comparison (not confirmed flood)</h4>
              {result.comparison.status === 'ok' ? (
                <>
                  <p>Jointly valid area: {km2(result.comparison.jointValidAreaKm2)}. Water gained: {km2(result.comparison.waterGainedKm2)}; water lost: {km2(result.comparison.waterLostKm2)}; persistent: {km2(result.comparison.persistentWaterKm2)}.</p>
                  <Panel title="Water gained (cyan), lost (orange), persistent (dark blue)" src={fileUrl(result, 'change_map')} alt="Water-extent change map" />
                </>
              ) : (
                <p>Insufficient jointly valid data for a reliable comparison ({pct(result.comparison.jointValidFraction)} valid overlap).</p>
              )}
              <p className="mt-2 text-slate-500">{result.classificationRule}</p>
            </div>

            {result.floodInundation && (
              <FloodInundation key={result.runId} result={result} busy={busy} run={run} />
            )}
          </div>
        )}
      </div>
    </section>
  );
}
