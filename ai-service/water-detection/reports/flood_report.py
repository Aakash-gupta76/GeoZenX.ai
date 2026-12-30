"""Flood Detection PDF (separate from the existing change-detection report).

The report is built only from ``result.json`` and the PNGs the pipeline wrote, so every number
and image comes from the actual processing run. Requires matplotlib (lazy import).
"""

import textwrap
from pathlib import Path

PAGE = (8.27, 11.69)  # A4 portrait, inches
INK, MUTED, ACCENT = "#1f2937", "#64748b", "#0b3d91"
FLOOD_KEYS = ["floodNew", "floodNewOnSeasonal", "floodPermanent", "floodSeasonal", "floodOtherWater", "floodUncertain"]
BREAKDOWN_LABELS = [
    ("newInundation", "New inundation outside seasonal zones"),
    ("newInundationOnSeasonal", "New inundation on seasonal ground"),
    ("permanentWater", "Permanent water"),
    ("seasonalZone", "Seasonal zone, not newly inundated"),
    ("otherPreEventWater", "Other water present on both dates"),
    ("dry", "No water detected after the event"),
    ("uncertain", "Uncertain / no data"),
]


def _fmt(value, digits=2, suffix=""):
    if value is None:
        return "Not available"
    return f"{value:.{digits}f}{suffix}"


def _pct(value):
    return "Not available" if value is None else f"{value * 100:.2f}%"


def _page(plt, title, subject="Phase 1: Sentinel-2 MNDWI water detection"):
    fig = plt.figure(figsize=PAGE)
    fig.text(0.07, 0.955, title, fontsize=15, fontweight="bold", color=ACCENT)
    fig.add_artist(plt.Line2D([0.07, 0.93], [0.945, 0.945], color=ACCENT, lw=1.2))
    fig.text(0.07, 0.02, f"GeoZenX.ai • Flood Detection ({subject})",
             fontsize=7, color=MUTED)
    return fig


class _Cursor:
    """Top-to-bottom text writer for a figure."""

    def __init__(self, fig, y=0.915):
        self.fig, self.y = fig, y

    def heading(self, text):
        self.y -= 0.012
        self.fig.text(0.07, self.y, text, fontsize=10.5, fontweight="bold", color=INK)
        self.y -= 0.022

    def para(self, text, width=100, size=8.3, color=INK):
        for line in textwrap.wrap(text, width) or [""]:
            self.fig.text(0.07, self.y, line, fontsize=size, color=color)
            self.y -= 0.0165
        self.y -= 0.004

    def bullets(self, items, width=96):
        for item in items:
            lines = textwrap.wrap(item, width)
            self.fig.text(0.08, self.y, "•", fontsize=8.3, color=INK)
            for line in lines:
                self.fig.text(0.095, self.y, line, fontsize=8.3, color=INK)
                self.y -= 0.0165
            self.y -= 0.003

    def table(self, rows, col=0.40):
        for left, right in rows:
            self.fig.text(0.08, self.y, left, fontsize=8.3, color=MUTED)
            lines = textwrap.wrap(str(right), 62) or [""]
            for i, line in enumerate(lines):
                self.fig.text(0.07 + col, self.y, line, fontsize=8.3, color=INK)
                if i < len(lines) - 1:
                    self.y -= 0.0165
            self.y -= 0.0185


def _image(plt, fig, path, rect, caption):
    import matplotlib.image as mpimg

    ax = fig.add_axes(rect)
    ax.imshow(mpimg.imread(path), interpolation="nearest")
    ax.set_xticks([])
    ax.set_yticks([])
    for spine in ax.spines.values():
        spine.set_edgecolor("#cbd5e1")
    ax.set_title(caption, fontsize=8, color=INK, pad=4)
    return ax


def _legend_handles(legend, keys):
    from matplotlib.patches import Patch

    return [
        Patch(facecolor=tuple(c / 255 for c in legend[k]["rgb"]), edgecolor="#94a3b8", label=legend[k]["label"])
        for k in keys
    ]


def _legend_strip(plt, fig, legend, keys, y):
    handles = _legend_handles(legend, keys)
    fig.legend(handles=handles, loc="center", bbox_to_anchor=(0.5, y), ncol=len(handles) if len(handles) < 3 else 2,
               fontsize=7, frameon=False)


def _flood_pages(plt, pdf, result, files, legend):
    """Historical-water and flood-inundation pages. Runs without JRC data (manual uploads) have none."""
    flood = result.get("floodInundation")
    if not flood:
        return
    subject = "MNDWI change compared with JRC Global Surface Water"

    def page(title):
        return _page(plt, title, subject)

    def finish(fig):
        pdf.savefig(fig)
        plt.close(fig)

    if flood["status"] == "unavailable":
        fig = page("Flood inundation (not available)")
        _Cursor(fig).para("The comparison with historical water could not be made, so no flood extent is reported. "
                          f"The water detection on the previous pages is unaffected. Reason: {flood['reason']}")
        finish(fig)
        return

    stats, cfg, jrc = flood["statistics"], flood["config"], flood["jrc"]
    layers = stats["layers"]
    ok = flood["status"] == "ok"

    # ---- Combined map
    fig = page("Potential flood inundation")
    c = _Cursor(fig)
    if ok:
        c.para(f"Newly inundated area, inclusive: {_fmt(layers['newInundationInclusiveKm2'], 2, ' km²')} "
               f"({_fmt(layers['inclusivePercentOfAoi'], 1, '%')} of the study area). Strict, without historically seasonal "
               f"ground: {_fmt(layers['strictFloodKm2'], 2, ' km²')} ({_fmt(layers['strictPercentOfAoi'], 1, '%')}).", size=9.5, width=88)
    else:
        c.para(f"Only {_pct(stats['jointValidFraction'])} of the study area is valid on both dates (required "
               f"{_pct(stats['minValidFraction'])}), so flood areas are withheld. The map shows the usable pixels only.", size=9.5, width=88)
    c.para("These are potential flood indicators, not confirmed flooding.", color=MUTED)
    _image(plt, fig, files["flood_overlay"], [0.07, 0.20, 0.86, 0.62], "Classes over the after-event image")
    _legend_strip(plt, fig, legend, FLOOD_KEYS, 0.12)
    finish(fig)

    # ---- Separate layers
    fig = page("Water and flood layers")
    panels = [
        ("before_mask", "Before event: MNDWI water mask"), ("after_mask", "After event: MNDWI water mask"),
        ("flood_permanent", "Historical permanent water (JRC)"), ("flood_seasonal", "Historical seasonal/recurrent water (JRC)"),
        ("flood_inclusive", "New inundation, inclusive"), ("flood_strict", "New inundation, strict"),
        ("flood_uncertain", "Uncertain / no data"),
    ]
    for i, (name, caption) in enumerate(panels):
        _image(plt, fig, files[name], [0.07 + 0.46 * (i % 2), 0.725 - 0.215 * (i // 2), 0.40, 0.185], caption)
    fig.legend(handles=_legend_handles(legend, ["water", "nonWater", "invalid", "floodPermanent", "floodSeasonal", "floodNew",
                                                "floodNewOnSeasonal", "floodUncertain"]),
               loc="center", bbox_to_anchor=(0.73, 0.17), fontsize=7, frameon=False)
    finish(fig)

    # ---- Statistics
    fig = page("Flood inundation statistics")
    c = _Cursor(fig)

    def km2(name):
        return "Withheld (insufficient valid data)" if layers[name] is None else _fmt(layers[name], 3, " km²")

    c.heading("Layer areas inside the study area (layers can overlap)")
    c.table([
        ("Study area", _fmt(stats["aoiAreaKm2"], 3, " km²")),
        ("Valid on both dates", f"{_fmt(stats['jointValidAreaKm2'], 3, ' km²')} ({_pct(stats['jointValidFraction'])})"),
        ("Water before the event", km2("waterBeforeKm2")),
        ("Water after the event", km2("waterAfterKm2")),
        ("Historical permanent water", km2("historicalPermanentKm2")),
        ("Historical seasonal/recurrent water", km2("historicalSeasonalKm2")),
        ("New inundation, inclusive", km2("newInundationInclusiveKm2")),
        ("  of which on seasonal ground", km2("newInundationOnSeasonalKm2")),
        ("New inundation, strict", km2("strictFloodKm2")),
        ("Inclusive, share of study / valid area",
         f"{_fmt(layers['inclusivePercentOfAoi'], 2, '%')} / {_fmt(layers['inclusivePercentOfValid'], 2, '%')}"),
        ("Strict, share of study / valid area",
         f"{_fmt(layers['strictPercentOfAoi'], 2, '%')} / {_fmt(layers['strictPercentOfValid'], 2, '%')}"),
        ("Uncertain or invalid", km2("uncertainKm2")),
        ("  cloud, shadow or no data", km2("uncertainInvalidObservationKm2")),
        ("  MNDWI too close to the threshold", km2("uncertainAmbiguousKm2")),
        ("  too little JRC history", km2("uncertainMissingHistoryKm2")),
    ])
    if ok:
        c.heading("Exclusive classes (each pixel counted once; they add up to the study area)")
        c.table([(label, f"{_fmt(stats['breakdown'][name]['km2'], 3, ' km²')} ({_fmt(stats['breakdown'][name]['percentOfAoi'], 2, '%')})")
                 for name, label in BREAKDOWN_LABELS])
        c.heading("Sensitivity to the seasonal-water threshold (recurrence and share of wet years)")
        c.table([(f"Threshold {row['seasonalThresholdPercent']:g}%",
                  f"seasonal {row['historicalSeasonalKm2']:.2f} km², inclusive {row['inclusiveKm2']:.2f} km², "
                  f"strict {row['strictKm2']:.2f} km²") for row in flood["sensitivity"]])
    c.para("Area method: " + flood["areaMethod"] + ". For a drawn polygon these figures cover the polygon; the water "
           "statistics on page 4 cover the whole image rectangle.", color=MUTED)
    finish(fig)

    # ---- Method, settings, limitations
    fig = page("Historical water method and limitations")
    c = _Cursor(fig)
    c.heading("Historical water data")
    c.table([
        ("Datasets", ", ".join(jrc["datasets"])),
        ("Period", jrc["period"]),
        ("Resolution", f"{jrc['nativeResolutionM']} m; {jrc['resampling']}"),
        ("Attribution", jrc["attribution"]),
    ])
    c.heading("Rules and thresholds used")
    window = f"{jrc['recentYears'][0]}-{jrc['recentYears'][1]}"
    c.table([
        ("Permanent water", f"occurrence >= {cfg['permanent_min_occurrence_pct']:g}% and at least {cfg['permanent_min_months']} months "
                            f"of water in 2021; or permanent in >= {cfg['permanent_min_year_share_pct']:g}% of valid years {window}"),
        ("Seasonal/recurrent water", f"recurrence >= {cfg['seasonal_min_recurrence_pct']:g}% and occurrence >= "
                                     f"{cfg['seasonal_min_occurrence_pct']:g}%; or water in >= {cfg['seasonal_min_year_share_pct']:g}% "
                                     f"of valid years {window}"),
        ("New inundation", "non-water before, water after, valid on both dates and not permanent water"),
        ("Strict extent", "new inundation that is also not seasonal/recurrent water"),
        ("Uncertain", f"invalid on either date; or gained water with fewer than {cfg['min_observations']} JRC observations or "
                      f"MNDWI within {cfg['ambiguity_margin']:g} of the threshold"),
        ("Minimum valid years", str(cfg["min_valid_years"])),
    ], col=0.27)
    c.para("The thresholds are starting points, not values calibrated for this region.", color=MUTED)
    c.heading("Limitations")
    c.bullets(flood["limitations"])
    finish(fig)


def build_flood_report(result: dict, run_dir, output_pdf) -> Path:
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        from matplotlib.backends.backend_pdf import PdfPages
    except ImportError as error:  # pragma: no cover - environment dependent
        raise RuntimeError("matplotlib is required to generate the Flood Detection report.") from error

    run_dir, output_pdf = Path(run_dir), Path(output_pdf)
    files = {k: run_dir / v for k, v in result["files"].items()}
    scenes, comparison, legend = result["scenes"], result["comparison"], result["legend"]
    before, after = scenes["before"], scenes["after"]

    with PdfPages(output_pdf) as pdf:
        # ---- Page 1: overview and methodology
        fig = _page(plt, "Flood Detection Report")
        c = _Cursor(fig)
        c.para("Sentinel-2 MNDWI water detection and water masking (Phase 1). This report describes "
               "water-like surfaces detected with MNDWI. It does not, on its own, confirm flooding.",
               color=MUTED)
        c.heading("Study area and data")
        c.table([
            ("Study area", result["studyArea"]),
            ("Before-event acquisition", before.get("acquisitionDate") or "Not provided"),
            ("After-event acquisition", after.get("acquisitionDate") or "Not provided"),
            ("Satellite source", result["satelliteSource"]),
            ("Before product", before.get("productId") or "Not provided"),
            ("After product", after.get("productId") or "Not provided"),
            ("Bands used", f"{result['bands']['green']}, {result['bands']['swir']}, {result['bands']['cloudMask']}"),
            ("Reflectance scaling", f"(DN + offset) / {result['config']['reflectance_scale']:g}; "
                                    f"offset before {before['boaOffset']:g}, after {after['boaOffset']:g}"),
            ("Analysis grid", f"{result['grid']['pixelSizeM']:g} m, {result['grid']['width']} x {result['grid']['height']} px"),
        ])
        c.heading("Methodology")
        c.para(f"Formula: {result['formula']}  (B3 = Green, B11 = SWIR-1). MNDWI is computed per pixel from "
               "surface reflectance after cloud, cloud-shadow, cirrus and NoData masking, using the same threshold "
               "for both dates.")
        c.bullets([f"{k}: {v}" for k, v in result["resampling"].items()])
        c.heading("Interpreting MNDWI values (-1 to +1)")
        c.bullets(result["interpretation"])
        c.heading("Selected threshold and classification rule")
        c.table([
            ("Water detection threshold", f"{result['threshold']:g}"),
            ("Classification rule", result["classificationRule"]),
            ("Threshold validation", "The threshold is configurable and not assumed universal; "
                                     "validate it for the study area (see page 5)."),
        ])
        pdf.savefig(fig)
        plt.close(fig)

        # ---- Pages 2-3: before / after images
        for key, scene, label in (("before", before, "Before event"), ("after", after, "After event")):
            fig = _page(plt, f"{label}: original image and MNDWI water mask")
            kind = "true colour" if scene["displayKind"] == "true_colour" else "B3 greyscale (no RGB supplied)"
            _image(plt, fig, files[f"{key}_original"], [0.07, 0.50, 0.40, 0.38],
                   f"Original, {kind}, {scene.get('acquisitionDate') or 'date n/a'}")
            _image(plt, fig, files[f"{key}_mask"], [0.53, 0.50, 0.40, 0.38],
                   f"MNDWI water mask (threshold {result['threshold']:g})")
            _legend_strip(plt, fig, legend, ["water", "nonWater", "invalid"], 0.455)
            _image(plt, fig, files[f"{key}_overlay"], [0.07, 0.07, 0.40, 0.33], "Water (dark blue) over the original image")
            _image(plt, fig, files[f"{key}_mndwi"], [0.53, 0.07, 0.40, 0.33],
                   "Continuous MNDWI (-1 brown, 0 white, +1 blue)")
            pdf.savefig(fig)
            plt.close(fig)

        # ---- Page 4: statistics
        fig = _page(plt, "Water extent statistics and data quality")
        c = _Cursor(fig)
        for key, scene, label in (("before", before, "Before event"), ("after", after, "After event")):
            s, v = scene["stats"], scene["mndwiSummary"]
            c.heading(f"{label}  [{scene['status'].replace('_', ' ')}]")
            c.table([
                ("Valid pixels", f"{s['validPixels']:,} ({_pct(s['validFraction'])})"),
                ("Invalid / masked pixels", f"{s['invalidPixels']:,} ({_pct(s['invalidFraction'])})"),
                ("  of which SCL-masked", f"{scene['invalidBreakdown']['sclMasked']:,}"),
                ("  of which band NoData / non-physical", f"{scene['invalidBreakdown']['bandNoDataOrNonPhysical']:,}"),
                *(
                    [
                        ("Cloud / shadow coverage (study area)", f"{_fmt(cs['cloudAndShadowCoveragePercent'], 2, ' %')} "
                         f"(cloud {cs['cloudPixels']:,}, shadow {cs['cloudShadowPixels']:,}, other masked {cs['otherInvalidPixels']:,})"),
                        ("Clear-sky coverage (study area)", _fmt(cs["validCoveragePercent"], 2, " %")),
                    ] if (cs := scene.get("cloudStats")) else []
                ),
                ("Potential water pixels", "Not available (insufficient valid data)" if s["waterPixels"] is None else f"{s['waterPixels']:,}"),
                ("Potential water area", _fmt(s["waterAreaKm2"], 3, " km²")),
                ("Water share of valid area", _pct(s["waterFractionOfValid"])),
                ("MNDWI min / mean / max (valid)", f"{_fmt(v['min'], 3)} / {_fmt(v['mean'], 3)} / {_fmt(v['max'], 3)}"),
                ("MNDWI 5th / 50th / 95th percentile", f"{_fmt(v['p05'], 3)} / {_fmt(v['p50'], 3)} / {_fmt(v['p95'], 3)}"),
            ])
        c.heading("Water-extent comparison (not confirmed flood detection)")
        if comparison["status"] != "ok":
            c.para("Insufficient jointly valid data (cloud, shadow or NoData in one or both dates) for a reliable "
                   f"comparison: joint valid fraction {_pct(comparison['jointValidFraction'])}, required "
                   f"{_pct(comparison['minValidFraction'])}. No change statistics are reported.")
        else:
            c.table([
                ("Jointly valid area", _fmt(comparison["jointValidAreaKm2"], 3, " km²")),
                ("Water in both dates", _fmt(comparison["persistentWaterKm2"], 3, " km²")),
                ("Water gained (before: non-water, after: water)", _fmt(comparison["waterGainedKm2"], 3, " km²")),
                ("Water lost", _fmt(comparison["waterLostKm2"], 3, " km²")),
                ("Net water-extent change", _fmt(comparison["netWaterChangeKm2"], 3, " km²")),
            ])
            c.para("'Water gained' is a water-extent difference between two dates. It is not a verified inundation "
                   "extent: it depends on a suitable pre-event baseline, the threshold and further validation.",
                   color=MUTED)
        c.heading("Processing parameters")
        cfg = result["config"]
        c.table([
            ("Threshold", f"{result['threshold']:g}"),
            ("Grid resolution", f"{cfg['grid_resolution_m']:g} m"),
            ("Invalid SCL classes", ", ".join(str(x) for x in cfg["scl_invalid_classes"])),
            ("Min. valid fraction", f"{cfg['min_valid_fraction']:g}"),
            ("Division guard (epsilon)", f"{cfg['epsilon']:g}"),
        ])
        pdf.savefig(fig)
        plt.close(fig)

        # ---- Page 5: comparison, threshold validation, limitations
        fig = _page(plt, "Before/after comparison, threshold validation and limitations")
        _image(plt, fig, files["before_mask"], [0.07, 0.70, 0.26, 0.21], "Before: water mask")
        _image(plt, fig, files["after_mask"], [0.37, 0.70, 0.26, 0.21], "After: water mask")
        _image(plt, fig, files["change_map"], [0.67, 0.70, 0.26, 0.21], "Water-extent change")
        _legend_strip(plt, fig, legend, ["water", "nonWater", "invalid", "gained", "lost"], 0.665)

        ax = fig.add_axes([0.10, 0.45, 0.38, 0.13])
        for scene, colour, name in ((before, "#0b3d91", "Before"), (after, "#e87814", "After")):
            edges, counts = scene["histogram"]["edges"], scene["histogram"]["counts"]
            centres = [(a + b) / 2 for a, b in zip(edges[:-1], edges[1:])]
            ax.plot(centres, counts, color=colour, lw=1.2, label=name)
        ax.axvline(result["threshold"], color="k", ls="--", lw=0.9, label="threshold")
        ax.set_xlabel("MNDWI", fontsize=7)
        ax.set_ylabel("valid pixels", fontsize=7)
        ax.tick_params(labelsize=6)
        ax.legend(fontsize=6, frameon=False)
        ax.set_title("MNDWI histogram (valid pixels)", fontsize=8)

        ax = fig.add_axes([0.58, 0.45, 0.35, 0.13])
        for scene, colour, name in ((before, "#0b3d91", "Before"), (after, "#e87814", "After")):
            sweep = [r for r in scene["thresholdSweep"] if r["waterFractionOfValid"] is not None]
            ax.plot([r["threshold"] for r in sweep], [100 * r["waterFractionOfValid"] for r in sweep],
                    color=colour, lw=1.2, label=name)
        ax.axvline(result["threshold"], color="k", ls="--", lw=0.9)
        ax.set_xlabel("threshold", fontsize=7)
        ax.set_ylabel("water % of valid", fontsize=7)
        ax.tick_params(labelsize=6)
        ax.set_title("Sensitivity of water extent to the threshold", fontsize=8)

        c = _Cursor(fig, y=0.385)
        otsu = [x for x in (before.get("otsuAdvisory"), after.get("otsuAdvisory")) if x is not None]
        c.para("Threshold validation: the sweep shows how strongly the water extent depends on the threshold. "
               + (f"Otsu's method suggests {otsu[0]:.2f} (before) / {otsu[-1]:.2f} (after); this is advisory only and "
                  "assumes a bimodal histogram. " if otsu else "")
               + "No reference water mask was used, so no accuracy, precision or recall is claimed.", width=108)
        c.heading("Data quality and limitations")
        extra = [w for scene in (before, after) for w in scene.get("warnings", [])] + result.get("notes", [])
        c.bullets(result["limitations"] + (["Processing notes: " + " ".join(extra)] if extra else []), width=104)
        pdf.savefig(fig)
        plt.close(fig)

        _flood_pages(plt, pdf, result, files, legend)

    return output_pdf
