"""Tools to examine and validate the MNDWI threshold for a study area (e.g. Prayagraj Sangam).

None of these functions *chooses* a threshold for the user. The Otsu value is advisory only
and assumes a bimodal histogram, which a scene with little water will not have.
"""

import numpy as np

from config import INVALID, WATER


def _valid_values(mndwi, valid):
    values = np.asarray(mndwi, dtype=np.float32)
    keep = np.isfinite(values)
    if valid is not None:
        keep &= np.asarray(valid, dtype=bool)
    return values[keep]


def mndwi_histogram(mndwi, valid=None, bins: int = 40) -> dict:
    values = _valid_values(mndwi, valid)
    counts, edges = np.histogram(values, bins=bins, range=(-1.0, 1.0))
    return {"edges": [round(float(e), 4) for e in edges], "counts": [int(c) for c in counts]}


def mndwi_value_summary(mndwi, valid=None) -> dict:
    values = _valid_values(mndwi, valid)
    if values.size == 0:
        return {"min": None, "max": None, "mean": None, "p05": None, "p50": None, "p95": None}
    p05, p50, p95 = np.percentile(values, [5, 50, 95])
    return {
        "min": float(values.min()), "max": float(values.max()), "mean": float(values.mean()),
        "p05": float(p05), "p50": float(p50), "p95": float(p95),
    }


def threshold_sweep(mndwi, valid=None, thresholds=None, pixel_area_m2: float = 400.0) -> list[dict]:
    """Water extent as a function of threshold: shows how sensitive the result is."""
    if thresholds is None:
        thresholds = np.round(np.arange(-0.30, 0.5001, 0.05), 2)
    values = _valid_values(mndwi, valid)
    rows = []
    for threshold in thresholds:
        water = int(np.count_nonzero(values >= threshold))
        rows.append({
            "threshold": float(threshold),
            "waterPixels": water,
            "waterFractionOfValid": water / values.size if values.size else None,
            "waterAreaKm2": water * pixel_area_m2 / 1e6,
        })
    return rows


def otsu_threshold(mndwi, valid=None, bins: int = 256) -> float | None:
    """Otsu's method on valid MNDWI values. Advisory only; returns None if undefined."""
    values = _valid_values(mndwi, valid)
    if values.size < 100 or np.ptp(values) == 0:
        return None
    counts, edges = np.histogram(values, bins=bins, range=(-1.0, 1.0))
    centers = (edges[:-1] + edges[1:]) / 2
    weight = counts.astype(np.float64)
    total = weight.sum()
    w0 = np.cumsum(weight)
    w1 = total - w0
    sum_all = (weight * centers).sum()
    sum0 = np.cumsum(weight * centers)
    with np.errstate(divide="ignore", invalid="ignore"):
        mean0 = sum0 / w0
        mean1 = (sum_all - sum0) / w1
        between = w0 * w1 * (mean0 - mean1) ** 2
    between[~np.isfinite(between)] = -1
    # With an empty gap between modes the criterion is flat; take the middle of that plateau.
    best = np.flatnonzero(between >= between.max() * (1 - 1e-9))
    return float(centers[int(best[len(best) // 2])])


def accuracy_against_reference(mask, reference_water, reference_valid=None) -> dict:
    """Compare a water mask with an independent reference (digitised polygon, JRC GSW, ...).

    Only pixels that are valid in the mask (and in ``reference_valid`` if given) are scored.
    Without such a reference no accuracy figure should be reported.
    """
    mask = np.asarray(mask)
    reference = np.asarray(reference_water, dtype=bool)
    if mask.shape != reference.shape:
        raise ValueError("Reference mask must be on the same grid as the water mask.")
    usable = mask != INVALID
    if reference_valid is not None:
        usable &= np.asarray(reference_valid, dtype=bool)

    predicted = (mask == WATER)[usable]
    truth = reference[usable]
    tp = int(np.count_nonzero(predicted & truth))
    fp = int(np.count_nonzero(predicted & ~truth))
    fn = int(np.count_nonzero(~predicted & truth))
    tn = int(np.count_nonzero(~predicted & ~truth))

    def ratio(numerator, denominator):
        return numerator / denominator if denominator else None

    precision = ratio(tp, tp + fp)
    recall = ratio(tp, tp + fn)
    f1 = ratio(2 * tp, 2 * tp + fp + fn)
    return {
        "scoredPixels": int(usable.sum()),
        "truePositive": tp, "falsePositive": fp, "falseNegative": fn, "trueNegative": tn,
        "precision": precision, "recall": recall, "f1": f1, "iou": ratio(tp, tp + fp + fn),
        "overallAccuracy": ratio(tp + tn, tp + fp + fn + tn),
    }
