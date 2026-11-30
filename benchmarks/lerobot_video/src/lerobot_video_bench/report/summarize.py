# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Summarize a run folder: statistics per configuration, and the tables of the import report.

Every number here is recomputed from ``measurements.jsonl``: the summary can be thrown away and
rebuilt, the raw lines cannot.
"""

import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from ..measure.jsonl import read_measurements
from ..measure.stats import summarize


#: Labels that tell two series apart; the others only describe a sample.
_SERIES_LABELS = ("table", "size", "kind", "lance")


def _key(line: dict[str, Any]) -> tuple:
    labels = line.get("labels") or {}
    return (
        line["scenario"],
        line["mode"],
        line["concurrency"],
        line["metric"],
        line.get("phase"),
        tuple((name, labels[name]) for name in _SERIES_LABELS if name in labels),
    )


def build_summary(run_dir: Path) -> list[dict[str, Any]]:
    """Return one entry per series (scenario, mode, concurrency, metric, phase, labels)."""
    series: dict[tuple, list[float]] = defaultdict(list)
    units: dict[tuple, str] = {}
    for line in read_measurements(run_dir):
        if isinstance(line.get("value"), (int, float)):
            key = _key(line)
            series[key].append(float(line["value"]))
            units[key] = line.get("unit", "")
    entries = []
    for key, values in sorted(series.items(), key=lambda item: tuple(str(part) for part in item[0])):
        scenario, mode, concurrency, metric, phase, labels = key
        entries.append(
            {
                "scenario": scenario,
                "mode": mode,
                "concurrency": concurrency,
                "metric": metric,
                "phase": phase,
                "labels": dict(labels),
                "unit": units[key],
                **summarize(values),
            }
        )
    return entries


def _find(entries, scenario, mode, metric, concurrency=1, phase=None, **labels):
    for entry in entries:
        if (
            entry["scenario"] == scenario
            and entry["mode"] == mode
            and entry["metric"] == metric
            and entry["concurrency"] == concurrency
            and entry["phase"] == phase
            and all(entry["labels"].get(k) == v for k, v in labels.items())
        ):
            return entry
    return None


def _fmt(entry, field: str = "median", scale: float = 1.0, digits: int = 2) -> str:
    if not entry or field not in entry:
        return "—"
    return f"{entry[field] / scale:.{digits}f}"


def render_import_tables(entries: list[dict[str, Any]]) -> str:
    """Render the import tables (headline, phases, concurrency, overhead) as Markdown.

    The candidate's imports (scenario ``candidate``) are shown with the baseline's (``import``).
    """
    entries = [dict(e, scenario="import") if e["scenario"] == "candidate" else e for e in entries]
    modes = sorted({e["mode"] for e in entries if e["scenario"] == "import"})
    lines = ["## Import, one process", ""]
    lines += [
        "| Mode | n | Wall (s), median | IQR | Camera frames/s | × real time | Peak tree RSS (MiB) "
        "| Live bytes (MB) | Stored / window | Compaction writes (MB) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for mode in modes:
        wall = _find(entries, "import", mode, "import.wall_s")
        optimize = sum(
            e["median"]
            for e in entries
            if e["scenario"] == "import"
            and e["mode"] == mode
            and e["concurrency"] == 1
            and e["metric"] == "phase.bytes_written"
        )
        lines.append(
            f"| {mode} | {wall['n'] if wall else 0} | {_fmt(wall)} | {_fmt(wall, 'iqr')} "
            f"| {_fmt(_find(entries, 'import', mode, 'throughput.camera_frames_per_s'), digits=0)} "
            f"| {_fmt(_find(entries, 'import', mode, 'throughput.realtime_x'))} "
            f"| {_fmt(_find(entries, 'import', mode, 'memory.peak_tree_rss_bytes'), scale=2**20, digits=0)} "
            f"| {_fmt(_find(entries, 'import', mode, 'storage.dataset_live_bytes'), scale=1e6, digits=0)} "
            f"| {_fmt(_find(entries, 'import', mode, 'storage.amplification_x'))} "
            f"| {optimize / 1e6:.0f} |"
        )

    lines += ["", "## Where the time goes (median own wall time, share of the median import)", ""]
    for mode in modes:
        wall = _find(entries, "import", mode, "import.wall_s")
        if not wall:
            continue
        phases = sorted(
            (
                e
                for e in entries
                if e["scenario"] == "import"
                and e["mode"] == mode
                and e["concurrency"] == 1
                and e["metric"] == "phase.self_wall_s"
            ),
            key=lambda e: -e["median"],
        )
        lines += [f"**{mode}**", "", "| Phase | Own wall (s) | Share | Calls |", "|---|---|---|---|"]
        for entry in phases[:12]:
            calls = _find(entries, "import", mode, "phase.calls", phase=entry["phase"])
            lines.append(
                f"| `{entry['phase']}` | {entry['median']:.3f} | {100 * entry['median'] / wall['median']:.1f}% "
                f"| {_fmt(calls, digits=0)} |"
            )
        unexplained = _find(entries, "import", mode, "phase.unexplained_share")
        lines += ["", f"Unexplained: {_fmt(unexplained, scale=0.01, digits=1)}% of the wall time.", ""]

    concurrency = sorted({e["concurrency"] for e in entries if e["metric"] == "group.wall_s"})
    if len(concurrency) > 1:
        lines += ["## Several imports at once", ""]
        lines += ["| Mode | K | Wall (s) | Camera frames/s | Scaling vs K=1 | Peak RSS, all (MiB) | Failures |"]
        lines += ["|---|---|---|---|---|---|---|"]
        for mode in modes:
            base = _find(entries, "import", mode, "group.camera_frames_per_s", concurrency=1)
            for k in concurrency:
                rate = _find(entries, "import", mode, "group.camera_frames_per_s", concurrency=k)
                scaling = rate["median"] / (k * base["median"]) if rate and base else None
                lines.append(
                    f"| {mode} | {k} | {_fmt(_find(entries, 'import', mode, 'group.wall_s', concurrency=k))} "
                    f"| {_fmt(rate, digits=0)} | {'—' if scaling is None else f'{scaling:.2f}'} "
                    f"| {_fmt(_find(entries, 'import', mode, 'group.peak_tree_rss_bytes', concurrency=k), scale=2**20, digits=0)} "  # noqa: E501
                    f"| {_fmt(_find(entries, 'import', mode, 'group.failures', concurrency=k), 'max', digits=0)} |"
                )
        lines.append("")

    controls = [e for e in entries if e["scenario"] == "control" and e["metric"] == "control.wall_s"]
    if controls:
        lines += ["## Cost of the measurement", ""]
        lines += ["From process start to the end of the import, both including Python's startup.", ""]
        lines += ["| Mode | `pixano data import` (s) | Instrumented (s) | Gap |", "|---|---|---|---|"]
        for entry in controls:
            measured = _find(entries, "import", entry["mode"], "process.import_done_s")
            gap = (measured["median"] / entry["median"] - 1) * 100 if measured else None
            lines.append(
                f"| {entry['mode']} | {entry['median']:.2f} | {_fmt(measured)} "
                f"| {'—' if gap is None else f'{gap:+.1f}%'} |"
            )
        lines.append("")
    return "\n".join(lines)


def render_checks(entries: list[dict[str, Any]]) -> str:
    """Render the Blob v2 checks (metadata scan, byte ranges, compaction) as Markdown."""
    rows = [e for e in entries if e["scenario"] == "checks"]
    if not rows:
        return ""
    lines = ["## Blob v2 checks", "", "| Mode | Check | Labels | n | Median | p95 |", "|---|---|---|---|---|---|"]
    for entry in rows:
        labels = ", ".join(f"{k}={v}" for k, v in entry["labels"].items())
        lines.append(
            f"| {entry['mode']} | `{entry['metric']}` | {labels} | {entry['n']} | {entry['median']:.6g} "
            f"| {entry.get('p95', entry['median']):.6g} |"
        )
    return "\n".join(lines) + "\n"


def render_browser(entries: list[dict[str, Any]]) -> str:
    """Render the browser sessions (first frame, seeks, playback, save and reload) as Markdown."""
    sessions = sorted(
        {
            (e["scenario"], e["mode"], e["concurrency"])
            for e in entries
            if e["metric"].startswith(("legacy.", "player."))
        }
    )
    if not sessions:
        return ""
    lines = [
        "## In the browser",
        "",
        "Milliseconds, median / p95 over every sample of every round. Stalls per minute of playback at 1x.",
        "",
        "| Scenario | Mode | K | First frame | Step | Jump | Stalls/min (max) | Save | Reload "
        "| Wrong frames | Missing boxes |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    def cell(scenario, mode, k, metric, **labels):
        entry = _find(entries, scenario, mode, metric, concurrency=k, **labels)
        if not entry or not entry.get("n"):
            return "—"
        return f"{entry['median']:.0f} / {entry['p95']:.0f}"

    for scenario, mode, k in sessions:
        prefix = "legacy" if mode == "legacy" else "player"
        stalls = _find(entries, scenario, mode, f"{prefix}.stalls_per_min", concurrency=k)
        wrong = _find(
            entries,
            scenario,
            mode,
            "legacy.step_wrong_frames" if prefix == "legacy" else "player.wrong_frames",
            concurrency=k,
        )
        missing = _find(
            entries,
            scenario,
            mode,
            "legacy.reload_missing_boxes" if prefix == "legacy" else "player.missing_boxes",
            concurrency=k,
        )
        lines.append(
            f"| {scenario} | {mode} | {k} | {cell(scenario, mode, k, f'{prefix}.first_frame_ms')} "
            f"| {cell(scenario, mode, k, f'{prefix}.seek_ms', kind='step')} "
            f"| {cell(scenario, mode, k, f'{prefix}.seek_ms', kind='jump')} "
            f"| {_fmt(stalls, digits=1)} ({_fmt(stalls, 'max', digits=1)}) "
            f"| {cell(scenario, mode, k, f'{prefix}.save_ms')} | {cell(scenario, mode, k, f'{prefix}.reload_ms')} "
            f"| {_fmt(wrong, 'max', digits=0)} | {_fmt(missing, 'max', digits=0)} |"
        )
    return "\n".join(lines) + "\n"


def render_accuracy(entries: list[dict[str, Any]]) -> str:
    """Render the accuracy checks of a run as Markdown."""
    rows = [e for e in entries if e["scenario"] == "accuracy"]
    if not rows:
        return ""
    lines = ["## Accuracy of the imported frames", "", "| Mode | Check | Value |", "|---|---|---|"]
    for entry in rows:
        if entry["metric"] != "accuracy.issue":
            lines.append(f"| {entry['mode']} | `{entry['metric']}` | {entry['median']:g} |")
    return "\n".join(lines) + "\n"


def write_summary(run_dir: Path) -> tuple[Path, Path]:
    """Write ``summary.json`` and ``summary.md`` into a run folder."""
    entries = build_summary(run_dir)
    json_path = run_dir / "summary.json"
    json_path.write_text(json.dumps(entries, indent=2, sort_keys=True) + "\n")
    md_path = run_dir / "summary.md"
    md_path.write_text(
        f"# {run_dir.name}\n\n"
        + render_import_tables(entries)
        + "\n"
        + render_checks(entries)
        + "\n"
        + render_browser(entries)
        + "\n"
        + render_accuracy(entries)
    )
    return json_path, md_path
