# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Raw measurements: one JSON object per line, one number per object.

Every summary is recomputed from these lines, so a report can always be traced back to the
samples it came from. Each line carries the context that tells two samples apart: the run, the
scenario, the representation (``mode``), the corpus, the repeat and the concurrency.
"""

import json
import threading
import time
from pathlib import Path
from typing import Any, Iterator


#: The keys of every line, in this order.
FIELDS = ("run_id", "scenario", "mode", "corpus", "repeat", "concurrency", "metric", "phase", "value", "unit")


class MeasurementWriter:
    """Append measurements to a JSONL file, safe to share between threads."""

    def __init__(self, path: Path, **context: Any) -> None:
        """Open ``path`` for appending; ``context`` fills the fields every line carries."""
        unknown = set(context) - set(FIELDS)
        if unknown:
            raise ValueError(f"unknown context fields: {sorted(unknown)}")
        self.path = path
        self.context = {key: context.get(key) for key in FIELDS[:6]}
        self._lock = threading.Lock()
        path.parent.mkdir(parents=True, exist_ok=True)

    def emit(self, metric: str, value: float | int | None, unit: str, *, phase: str | None = None, **labels: Any):
        """Write one measurement; ``labels`` holds anything else that qualifies it."""
        line = {
            **self.context,
            "metric": metric,
            "phase": phase,
            "value": value,
            "unit": unit,
            "labels": labels,
            "ts": time.time(),
        }
        with self._lock, self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, default=str) + "\n")


def read_measurements(path: Path) -> Iterator[dict[str, Any]]:
    """Read the measurements of a JSONL file (or of every ``measurements.jsonl`` under a folder)."""
    files = sorted(path.rglob("measurements.jsonl")) if path.is_dir() else [path]
    for file in files:
        with file.open(encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    yield json.loads(line)
