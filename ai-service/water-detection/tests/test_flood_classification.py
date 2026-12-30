"""Flood classification rules on hand-built pixels (numpy only, no network)."""

import sys
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "python"))

from config import INVALID, NON_WATER, WATER  # noqa: E402
from flood_classification import (  # noqa: E402
    JrcLayers, classify_flood, flood_statistics, historical_water, seasonal_sensitivity,
)
from flood_config import (  # noqa: E402
    FC_DRY, FC_NEW, FC_NEW_ON_SEASONAL, FC_OTHER_WATER, FC_OUTSIDE, FC_PERMANENT, FC_SEASONAL, FC_UNCERTAIN, FloodConfig,
)
from satellite_validation import SatelliteInputError  # noqa: E402
from water_mask import classify_water  # noqa: E402

NEVER = dict(occ=0, sea=0, rec=0, years=10, perm=0, seas=0, obs=400)
RIVER = dict(occ=95, sea=12, rec=100, years=10, perm=10, seas=0, obs=400)
WETLAND = dict(occ=30, sea=4, rec=90, years=10, perm=0, seas=9, obs=400)
UNSEEN = dict(NEVER, years=0, obs=3)
WET, DRY, CLOUD = 0.5, -0.5, None


def jrc_of(pixels):
    col = lambda key: np.array([[p[key] for p in pixels]], dtype=np.int16)  # noqa: E731
    return JrcLayers(col("occ"), col("sea"), col("rec"), col("years"), col("perm"), col("seas"), col("obs"))


def run(rows, cfg=FloodConfig(), threshold=0.0, inside=None):
    """rows: (mndwi before, mndwi after, JRC pixel)."""
    mndwi = [np.array([[np.nan if r[i] is None else r[i] for r in rows]], dtype=np.float32) for i in (0, 1)]
    masks = [classify_water(m, threshold) for m in mndwi]
    inside = np.ones(masks[0].shape, bool) if inside is None else np.array([inside])
    maps = classify_flood(*masks, *mndwi, threshold, jrc_of([r[2] for r in rows]), inside, cfg)
    return maps, masks, inside


def classes(rows, **kw):
    return run(rows, **kw)[0].classes[0].tolist()


class RuleTests(unittest.TestCase):
    def test_each_class(self):
        self.assertEqual(
            classes([(DRY, WET, NEVER), (DRY, WET, WETLAND), (DRY, WET, RIVER), (WET, WET, RIVER), (DRY, DRY, WETLAND),
                     (WET, WET, WETLAND), (WET, WET, NEVER), (DRY, DRY, NEVER), (WET, DRY, NEVER)]),
            [FC_NEW, FC_NEW_ON_SEASONAL, FC_PERMANENT, FC_PERMANENT, FC_SEASONAL,
             FC_SEASONAL, FC_OTHER_WATER, FC_DRY, FC_DRY])

    def test_invalid_on_either_date_is_uncertain_even_over_a_river(self):
        self.assertEqual(classes([(CLOUD, WET, NEVER), (DRY, CLOUD, NEVER), (CLOUD, WET, RIVER)]), [FC_UNCERTAIN] * 3)

    def test_missing_history_is_never_flood(self):
        maps, _, _ = run([(DRY, WET, UNSEEN), (DRY, DRY, UNSEEN), (DRY, WET, dict(RIVER, obs=3))])
        self.assertEqual(maps.classes[0].tolist(), [FC_UNCERTAIN, FC_DRY, FC_UNCERTAIN])
        self.assertFalse(maps.history.permanent.any())

    def test_ambiguity_margin_applies_to_either_date_and_follows_the_threshold(self):
        rows = [(DRY, 0.03, NEVER), (-0.03, WET, NEVER), (DRY, 0.06, NEVER)]
        self.assertEqual(classes(rows), [FC_UNCERTAIN, FC_UNCERTAIN, FC_NEW])
        self.assertEqual(classes(rows, cfg=FloodConfig(ambiguity_margin=0)), [FC_NEW] * 3)
        self.assertEqual(classes([(DRY, 0.22, NEVER), (DRY, 0.30, NEVER)], threshold=0.2), [FC_UNCERTAIN, FC_NEW])

    def test_strict_is_inclusive_without_seasonal_ground(self):
        maps, _, _ = run([(DRY, WET, NEVER), (DRY, WET, WETLAND), (DRY, WET, RIVER)])
        self.assertEqual(maps.inclusive[0].tolist(), [True, True, False])
        self.assertEqual(maps.strict[0].tolist(), [True, False, False])

    def test_outside_polygon(self):
        self.assertEqual(classes([(DRY, WET, NEVER)] * 2, inside=[True, False]), [FC_NEW, FC_OUTSIDE])

    def test_grid_mismatch_is_rejected(self):
        with self.assertRaises(ValueError):
            run([(DRY, WET, NEVER)] * 2, inside=[True])


class HistoryTests(unittest.TestCase):
    def test_permanent_rules_are_alternatives(self):
        h = historical_water(jrc_of([
            dict(NEVER, occ=75, sea=10), dict(NEVER, occ=74, sea=12), dict(NEVER, occ=99, sea=9),
            dict(NEVER, occ=40, sea=12, perm=8), dict(NEVER, years=4, perm=4),
        ]), FloodConfig())
        self.assertEqual(h.permanent[0].tolist(), [True, False, False, True, False])

    def test_seasonal_rules_and_no_overlap(self):
        h = historical_water(jrc_of([
            dict(NEVER, rec=50, occ=5), dict(NEVER, rec=49, occ=50), dict(NEVER, rec=100, occ=4),
            dict(NEVER, seas=5), RIVER,
        ]), FloodConfig())
        self.assertEqual(h.seasonal[0].tolist(), [True, False, False, True, False])
        self.assertFalse((h.seasonal & h.permanent).any())

    def test_thresholds_are_configurable(self):
        rows = [(DRY, WET, dict(NEVER, rec=60, occ=20))]
        self.assertEqual(classes(rows), [FC_NEW_ON_SEASONAL])
        self.assertEqual(classes(rows, cfg=FloodConfig(seasonal_min_recurrence_pct=70)), [FC_NEW])

    def test_config_validation(self):
        for bad in ({"permanent_min_occurrence_pct": 101}, {"permanent_min_months": 13}, {"recent_years": 0},
                    {"min_valid_years": 11}, {"ambiguity_margin": "x"}, {"ambiguity_margin": float("nan")},
                    {"permanent_min_months": 2.5}, {"nope": 1}):
            with self.assertRaises(SatelliteInputError, msg=str(bad)):
                FloodConfig.from_dict(bad)
        cfg = FloodConfig(recent_years=5, strict_seasonal_exclusion=True)
        self.assertEqual(FloodConfig.from_dict(cfg.to_dict()), cfg)
        self.assertEqual(cfg.first_recent_year, 2017)


class StatisticsTests(unittest.TestCase):
    def test_exclusive_breakdown_sums_to_the_aoi_on_random_data(self):
        rng = np.random.default_rng(0)
        shape = (80, 90)
        mndwi = [np.where(rng.random(shape) < 0.1, np.nan, rng.uniform(-1, 1, shape)).astype(np.float32) for _ in "ba"]
        masks = [classify_water(m, 0.0) for m in mndwi]
        years = rng.integers(0, 11, shape)
        perm = rng.integers(0, years + 1)
        jrc = JrcLayers(rng.integers(0, 101, shape), rng.integers(0, 13, shape), rng.integers(0, 101, shape),
                        years, perm, rng.integers(0, years - perm + 1), rng.integers(0, 200, shape))
        inside = rng.random(shape) < 0.8
        maps = classify_flood(*masks, *mndwi, 0.0, jrc, inside, FloodConfig())
        s = flood_statistics(maps, *masks, inside, 400.0, 0.5)
        self.assertEqual(sum(b["pixels"] for b in s["breakdown"].values()), int(inside.sum()))
        self.assertAlmostEqual(sum(b["percentOfAoi"] for b in s["breakdown"].values()), 100.0)
        layers = s["layers"]
        self.assertAlmostEqual(layers["newInundationInclusiveKm2"],
                               layers["strictFloodKm2"] + layers["newInundationOnSeasonalKm2"])
        self.assertAlmostEqual(layers["uncertainKm2"], layers["uncertainInvalidObservationKm2"]
                               + layers["uncertainAmbiguousKm2"] + layers["uncertainMissingHistoryKm2"])
        self.assertFalse((maps.inclusive & (maps.history.permanent | maps.history.missing | ~inside)).any())
        self.assertFalse((maps.inclusive & ~((masks[0] == NON_WATER) & (masks[1] == WATER))).any())

    def test_areas_use_the_pixel_area_and_the_aoi(self):
        maps, masks, inside = run([(DRY, WET, NEVER), (WET, WET, RIVER), (DRY, DRY, NEVER), (DRY, WET, NEVER)],
                                  inside=[True, True, True, False])
        s = flood_statistics(maps, *masks, inside, 400.0, 0.5)
        self.assertAlmostEqual(s["aoiAreaKm2"], 0.0012)
        self.assertAlmostEqual(s["layers"]["newInundationInclusiveKm2"], 0.0004)
        self.assertAlmostEqual(s["layers"]["inclusivePercentOfAoi"], 100 / 3)
        self.assertAlmostEqual(s["layers"]["waterAfterKm2"], 0.0008)

    def test_mostly_invalid_withholds_flood_but_keeps_history(self):
        maps, masks, inside = run([(DRY, WET, NEVER), (CLOUD, WET, RIVER), (CLOUD, WET, NEVER)])
        s = flood_statistics(maps, *masks, inside, 400.0, 0.5)
        self.assertEqual(s["status"], "insufficient_valid_data")
        self.assertIsNone(s["layers"]["newInundationInclusiveKm2"])
        self.assertIsNone(s["breakdown"])
        self.assertAlmostEqual(s["layers"]["historicalPermanentKm2"], 0.0004)
        self.assertEqual(int(masks[0][0, 1]), INVALID)

    def test_sensitivity_strict_grows_with_the_seasonal_threshold(self):
        rows = [(DRY, WET, dict(NEVER, rec=r, occ=20)) for r in (20, 40, 60, 80)]
        out = seasonal_sensitivity(lambda c: run(rows, cfg=c)[0], FloodConfig(), 1e6)
        self.assertEqual([r["strictKm2"] for r in out], [1, 2, 3])
        self.assertEqual([r["inclusiveKm2"] for r in out], [4, 4, 4])


if __name__ == "__main__":
    unittest.main()
