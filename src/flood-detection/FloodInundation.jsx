import React, { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { changeFloodSettings, fileUrl } from './floodApi';

const km2 = (value) => (value === null || value === undefined ? 'withheld' : `${value.toFixed(2)} km²`);
const pct = (value) => (value === null || value === undefined ? 'n/a' : `${value.toFixed(1)}%`);

const BASES = [
  ['after_original', 'After image'], ['before_original', 'Before image'],
  ['before_mask', 'Before water mask'], ['after_mask', 'After water mask']
];
// Bottom to top. The combined map already contains every class, so it starts on and the single layers start off.
const LAYERS = [
  ['flood_map', 'Combined map', null],
  ['flood_seasonal', 'Seasonal/recurrent water', 'floodSeasonal'],
  ['flood_permanent', 'Permanent water', 'floodPermanent'],
  ['flood_inclusive', 'New inundation, inclusive', 'floodNewOnSeasonal'],
  ['flood_strict', 'New inundation, strict', 'floodNew'],
  ['flood_uncertain', 'Uncertain / no data', 'floodUncertain']
];
const LEGEND = ['floodNew', 'floodNewOnSeasonal', 'floodPermanent', 'floodSeasonal', 'floodOtherWater', 'floodUncertain', 'floodDry'];
const SETTINGS = [
  ['permanent_min_occurrence_pct', 'Permanent: occurrence ≥ (%)', 1, 100, 1],
  ['permanent_min_months', 'Permanent: months of water in 2021 ≥', 1, 12, 1],
  ['permanent_min_year_share_pct', 'Permanent: or share of years ≥ (%)', 1, 100, 1],
  ['seasonal_min_recurrence_pct', 'Seasonal: recurrence ≥ (%)', 1, 100, 1],
  ['seasonal_min_occurrence_pct', 'Seasonal: occurrence ≥ (%)', 0, 100, 1],
  ['seasonal_min_year_share_pct', 'Seasonal: or share of wet years ≥ (%)', 1, 100, 1],
  ['recent_years', 'Years considered, ending 2021', 1, 38, 1],
  ['min_valid_years', 'Minimum valid years', 1, 38, 1],
  ['min_observations', 'Minimum JRC observations', 1, 1000, 1],
  ['ambiguity_margin', 'Uncertain if MNDWI within ± of threshold', 0, 1, 0.01]
];

const Swatch = ({ rgb }) => (
  <span className="inline-block h-3 w-3 shrink-0 border border-white/30" style={{ background: `rgb(${rgb.join(',')})` }} />
);

function Rows({ rows }) {
  return (
    <table className="w-full text-left text-[11px] text-slate-300">
      <tbody>
        {rows.map(([label, ...values]) => (
          <tr key={label} className="border-b border-white/5">
            <td className="py-1 pr-3 text-slate-400">{label}</td>
            {values.map((value, i) => <td key={i} className="py-1 text-right tabular-nums">{value}</td>)}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export default function FloodInundation({ result, busy, run }) {
  const flood = result.floodInundation;
  const [base, setBase] = useState('after_original');
  const [shown, setShown] = useState({ flood_map: true });
  const [opacity, setOpacity] = useState(80);
  const [settings, setSettings] = useState(flood.config);

  const apply = () => {
    const payload = Object.fromEntries(SETTINGS.map(([key]) => [key, Number(settings[key])]));
    return run(() => changeFloodSettings(result.runId, {
      ...payload, strict_seasonal_exclusion: Boolean(settings.strict_seasonal_exclusion)
    }));
  };
  const settingsValid = SETTINGS.every(([key, , min, max]) => {
    const value = Number(settings[key]);
    return settings[key] !== '' && Number.isFinite(value) && value >= min && value <= max;
  });
  const heading = <h4 className="mb-2 font-mono text-sm font-semibold text-[#8be0c1]">Potential flood inundation (compared with JRC historical water)</h4>;

  if (flood.status === 'unavailable') {
    return (
      <div className="mt-4 rounded-xl border border-amber-400/30 p-4 text-xs text-amber-200">
        {heading}
        <p>No flood extent is available: {flood.reason} The water results above are unaffected.</p>
        <button onClick={apply} disabled={busy} className="mt-2 rounded-lg border border-white/10 px-3 py-1.5 text-slate-200 disabled:opacity-40">Try again</button>
      </div>
    );
  }

  const { statistics: stats, headline } = flood;
  const { layers, breakdown } = stats;
  const area = (name) => (breakdown ? [km2(breakdown[name].km2), pct(breakdown[name].percentOfAoi)] : ['withheld', '']);

  return (
    <div className="mt-4 rounded-xl border border-white/10 p-4 text-xs text-slate-300">
      {heading}
      {flood.status === 'ok' ? (
        <p className="mb-3 text-sm text-slate-100">
          {headline.mode === 'strict' ? 'Strict' : 'Inclusive'} new inundation: <b>{km2(headline.areaKm2)}</b> ({pct(headline.percentOfAoi)} of the study area).
          <span className="text-slate-400"> Inclusive {km2(layers.newInundationInclusiveKm2)}, strict {km2(layers.strictFloodKm2)}.</span>
        </p>
      ) : (
        <p className="mb-3 text-amber-200">
          Only {pct(stats.jointValidFraction * 100)} of the study area is valid on both dates, so flood areas are withheld.
        </p>
      )}

      <div className="grid grid-cols-1 gap-4 md:grid-cols-[1fr_230px]">
        <div className="relative self-start overflow-hidden rounded-lg border border-white/10 bg-black/40">
          <img src={fileUrl(result, base)} alt={BASES.find(([id]) => id === base)[1]} className="w-full" style={{ imageRendering: 'pixelated' }} />
          {LAYERS.filter(([id]) => shown[id]).map(([id, label]) => (
            <img key={id} src={fileUrl(result, id)} alt={label} className="absolute inset-0 h-full w-full"
              style={{ imageRendering: 'pixelated', opacity: opacity / 100 }} />
          ))}
        </div>
        <div className="space-y-3 text-[11px]">
          <label className="block text-slate-400">Background
            <select value={base} onChange={(e) => setBase(e.target.value)}
              className="mt-1 w-full rounded-lg border border-white/10 bg-black/20 px-2 py-1.5 text-slate-200">
              {BASES.map(([id, label]) => <option key={id} value={id} className="bg-slate-900">{label}</option>)}
            </select>
          </label>
          <fieldset>
            <legend className="mb-1 text-slate-400">Layers</legend>
            {LAYERS.map(([id, label, color]) => (
              <label key={id} className="flex items-center gap-2 py-0.5">
                <input type="checkbox" checked={Boolean(shown[id])} onChange={(e) => setShown({ ...shown, [id]: e.target.checked })} />
                {color && <Swatch rgb={result.legend[color].rgb} />}{label}
              </label>
            ))}
          </fieldset>
          <label className="block text-slate-400">Layer opacity {opacity}%
            <input type="range" min="10" max="100" value={opacity} onChange={(e) => setOpacity(Number(e.target.value))} className="w-full" />
          </label>
          <div className="space-y-1 border-t border-white/10 pt-2">
            {LEGEND.map((key) => (
              <span key={key} className="flex items-start gap-1.5"><Swatch rgb={result.legend[key].rgb} />{result.legend[key].label}</span>
            ))}
          </div>
        </div>
      </div>

      <div className="mt-4 grid grid-cols-1 gap-4 md:grid-cols-2">
        <div>
          <h5 className="mb-1 font-semibold text-slate-200">Layer areas (can overlap)</h5>
          <Rows rows={[
            ['Study area', km2(stats.aoiAreaKm2)],
            ['Water before', km2(layers.waterBeforeKm2)],
            ['Water after', km2(layers.waterAfterKm2)],
            ['Historical permanent water', km2(layers.historicalPermanentKm2)],
            ['Historical seasonal/recurrent water', km2(layers.historicalSeasonalKm2)],
            ['New inundation, inclusive', km2(layers.newInundationInclusiveKm2)],
            ['New inundation, strict', km2(layers.strictFloodKm2)],
            ['Uncertain: cloud, shadow, no data', km2(layers.uncertainInvalidObservationKm2)],
            ['Uncertain: MNDWI near threshold', km2(layers.uncertainAmbiguousKm2)],
            ['Uncertain: too little JRC history', km2(layers.uncertainMissingHistoryKm2)]
          ]} />
        </div>
        <div>
          <h5 className="mb-1 font-semibold text-slate-200">Each pixel counted once</h5>
          <Rows rows={[
            ['New inundation outside seasonal zones', ...area('newInundation')],
            ['New inundation on seasonal ground', ...area('newInundationOnSeasonal')],
            ['Permanent water', ...area('permanentWater')],
            ['Seasonal zone, not newly inundated', ...area('seasonalZone')],
            ['Other water on both dates', ...area('otherPreEventWater')],
            ['No water after the event', ...area('dry')],
            ['Uncertain / no data', ...area('uncertain')]
          ]} />
          {flood.sensitivity.length > 0 && (
            <>
              <h5 className="mb-1 mt-3 font-semibold text-slate-200">If the seasonal threshold were different</h5>
              <Rows rows={flood.sensitivity.map((row) => [
                `Recurrence and wet years ≥ ${row.seasonalThresholdPercent}%`, `strict ${km2(row.strictKm2)}`
              ])} />
            </>
          )}
        </div>
      </div>

      <details className="mt-4">
        <summary className="cursor-pointer text-slate-200">Classification settings</summary>
        <p className="mt-1 text-[11px] text-slate-500">Defaults are starting points and should be checked for each region. Water masks do not change.</p>
        <div className="mt-2 grid grid-cols-1 gap-2 sm:grid-cols-2">
          {SETTINGS.map(([key, label, min, max, step]) => (
            <label key={key} className="text-[11px] text-slate-400">{label}
              <input type="number" min={min} max={max} step={step} value={settings[key]} disabled={busy}
                onChange={(e) => setSettings({ ...settings, [key]: e.target.value })}
                className="w-full rounded-lg border border-white/10 bg-black/20 px-3 py-1.5 text-xs text-slate-200" />
            </label>
          ))}
        </div>
        <label className="mt-2 flex items-center gap-2 text-[11px]">
          <input type="checkbox" checked={Boolean(settings.strict_seasonal_exclusion)} disabled={busy}
            onChange={(e) => setSettings({ ...settings, strict_seasonal_exclusion: e.target.checked })} />
          Use the strict extent (without seasonal ground) as the headline figure
        </label>
        <button onClick={apply} disabled={busy || !settingsValid}
          className="mt-2 inline-flex items-center gap-2 rounded-lg border border-[#8be0c1]/50 px-3 py-1.5 text-[#8be0c1] disabled:opacity-40">
          {busy && <RefreshCw className="h-3 w-3 animate-spin" />} Reclassify
        </button>
      </details>

      <details className="mt-3" open>
        <summary className="cursor-pointer text-slate-200">Limitations</summary>
        <ul className="mt-1 list-disc space-y-0.5 pl-4 text-[11px] text-slate-400">
          {flood.limitations.map((text) => <li key={text}>{text}</li>)}
        </ul>
        <p className="mt-1 text-[11px] text-slate-500">{flood.jrc.attribution}</p>
      </details>
    </div>
  );
}
