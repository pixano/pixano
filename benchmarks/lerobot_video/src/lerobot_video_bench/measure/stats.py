# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Summaries of repeated samples: median, spread, p95 and a bootstrap interval for it."""

import numpy as np


def summarize(values: list[float], *, seed: int = 0, bootstrap: int = 2000) -> dict[str, float]:
    """Return n, median, IQR, p95 (with a 95% bootstrap interval), min, max and mean."""
    data = np.asarray([v for v in values if v is not None], dtype=np.float64)
    if data.size == 0:
        return {"n": 0}
    result = {
        "n": int(data.size),
        "median": float(np.median(data)),
        "iqr": float(np.percentile(data, 75) - np.percentile(data, 25)),
        "p95": float(np.percentile(data, 95)),
        "min": float(data.min()),
        "max": float(data.max()),
        "mean": float(data.mean()),
    }
    if data.size >= 5:
        rng = np.random.default_rng(seed)
        resampled = rng.choice(data, size=(bootstrap, data.size), replace=True)
        p95s = np.percentile(resampled, 95, axis=1)
        result["p95_ci_low"] = float(np.percentile(p95s, 2.5))
        result["p95_ci_high"] = float(np.percentile(p95s, 97.5))
    return result
