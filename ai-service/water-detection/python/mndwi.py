"""MNDWI computation. MNDWI is the only water index implemented in Phase 1."""

import numpy as np


def compute_mndwi(green: np.ndarray, swir: np.ndarray, eps: float = 1e-6):
    """Return ``(mndwi, ok)`` for surface-reflectance ``green`` (B3) and ``swir`` (B11).

    MNDWI = (B3 - B11) / (B3 + B11)

    ``mndwi`` is float32 and NaN wherever the value cannot be computed. ``ok`` is the boolean
    mask of pixels with a trustworthy value. A pixel is not ok when:

    * either band is NaN/inf (NoData),
    * ``B3 + B11 <= eps`` (division by zero or a non-physical denominator),
    * the result lies outside [-1, 1] (only possible with non-physical negative reflectance).

    Actual calculated values are kept as-is; nothing is clipped or rescaled.
    """
    green = np.asarray(green, dtype=np.float32)
    swir = np.asarray(swir, dtype=np.float32)
    if green.shape != swir.shape:
        raise ValueError(
            f"B3 and B11 must share one grid; got shapes {green.shape} and {swir.shape}."
        )

    denominator = green + swir
    ok = np.isfinite(green) & np.isfinite(swir) & (denominator > eps)

    mndwi = np.full(green.shape, np.nan, dtype=np.float32)
    np.divide(green - swir, denominator, out=mndwi, where=ok)

    in_range = np.abs(mndwi) <= 1.0  # NaN compares False
    ok &= in_range
    mndwi[~ok] = np.nan
    return mndwi, ok
