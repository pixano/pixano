# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Run one import of a corpus with the code that ships, and write what it cost.

The question: where does the time of a local LeRobot import go, for each video representation
the product offers today?

- ``extract`` (the default): every frame decoded and stored as a JPEG row in ``sequence_frames``;
- ``ref-embed``: one ``videos`` row per episode and camera, holding the whole shard's bytes;
- ``ref-uri``: one ``videos`` row per episode and camera, holding a URI into the shard.

The import is set up as ``pixano data import`` sets it up (``src/pixano/cli/data.py``): a job in
the data directory's job store, its checkpoint after each flush, its cancellation check. It runs
in this process so that its functions can be timed (:mod:`.instrument`); a run of the command
itself (:mod:`.matrix`, ``--control``) measures what the timing costs.
"""

import json
import os
import resource
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from typing import Any

import psutil

from ..corpus.manifest import read_manifest
from ..measure.jsonl import MeasurementWriter
from ..measure.phases import PhaseRecorder
from ..measure.sampler import TreeSampler
from ..measure.storage import dataset_tables, dir_bytes
from .instrument import instrumented


MODES = ("extract", "ref-embed", "ref-uri")
#: The phases that only wrap others: their own time is what no finer phase explains. The
#: importer's own time between two batches (``importer.produce``) is real work, building rows.
WRAPPER_PHASES = ("plan.analyze", "import.dataset", "engine.run")


def spec_payload(
    mode: str, name: str, uri_prefix: str | None = None, episodes: str | None = None, import_mode: str = "create"
) -> dict[str, Any]:
    """Return the ``dataset.yaml`` payload of a mode, as a user would write it.

    ``import_mode`` is the product's own: ``create`` a dataset, or ``add`` to an existing one.
    """
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r} (expected one of {MODES})")
    payload: dict[str, Any] = {
        "pixano": 2,
        "format": "lerobot",
        "dataset": {"name": name},
        "mode": import_mode,
        "options": {"frames": "extract" if mode == "extract" else "reference"},
        "media": {"mode": "uri" if mode == "ref-uri" else "embed"},
    }
    if mode == "ref-uri":
        if not uri_prefix:
            raise ValueError("ref-uri needs a uri_prefix (an immutable s3:// or https:// location, DATA-22)")
        payload["media"]["uri_prefix"] = uri_prefix
    if episodes:
        payload["options"]["episodes"] = episodes
    return payload


def _maxrss_bytes(value: int) -> int:
    # ru_maxrss is in bytes on macOS and in kilobytes on Linux.
    return value if sys.platform == "darwin" else value * 1024


def _source_counts(manifest: dict[str, Any], episodes: str | None) -> dict[str, float]:
    selected = manifest["episodes"]
    if episodes:
        start, _, end = episodes.partition(":")
        low, high = int(start or 0), int(end or 10**9)
        selected = [e for e in selected if low <= e["episode_index"] <= high]
    cameras = len(manifest["video_keys"])
    frames = sum(e["length"] for e in selected)
    return {
        "episodes": len(selected),
        "cameras": cameras,
        "frames": frames,
        "camera_frames": frames * cameras,
        "video_s": frames / float(manifest["fps"]),
        "window_bytes": sum(sum(e["window_bytes"].values()) for e in selected),
    }


def run_one(
    corpus: Path,
    data_dir: Path,
    mode: str,
    name: str,
    out_dir: Path,
    *,
    run_id: str,
    repeat: int = 0,
    concurrency: int = 1,
    scenario: str = "import",
    uri_prefix: str | None = None,
    episodes: str | None = None,
    instrument: bool = True,
    import_mode: str = "create",
) -> dict[str, Any]:
    """Import ``corpus`` into ``data_dir`` as dataset ``name``; write measurements to ``out_dir``."""
    from pixano.datasets.io.api import analyze, import_dataset
    from pixano.datasets.io.engine import ImportEngine
    from pixano.datasets.io.jobs import JobSink, JobStore
    from pixano.datasets.io.spec import ImportSpec

    manifest = read_manifest(corpus)
    writer = MeasurementWriter(
        out_dir / "measurements.jsonl",
        run_id=run_id,
        scenario=scenario,
        mode=mode,
        corpus=manifest["name"],
        repeat=repeat,
        concurrency=concurrency,
    )
    spec = ImportSpec.model_validate(spec_payload(mode, name, uri_prefix, episodes, import_mode))
    recorder = PhaseRecorder()
    for subdir in ("library", "media", "models", ".pixano"):
        (data_dir / subdir).mkdir(parents=True, exist_ok=True)

    self0 = resource.getrusage(resource.RUSAGE_SELF)
    children0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    with TreeSampler([os.getpid()]) as sampler, instrumented(recorder) if instrument else nullcontext():
        wall0 = time.perf_counter()
        with recorder.phase("plan.analyze"):
            plan = analyze(str(corpus), spec)
        if not plan.report.is_valid:
            raise RuntimeError(f"analysis rejected the corpus: {plan.report}")
        store = JobStore.for_data_dir(data_dir)
        job = store.create_job(
            "import", dataset=name, spec={**spec.model_dump(mode="json", by_alias=True), "__source": str(corpus)}
        )
        store.update_job(job.id, status="running")
        job_sink = JobSink(store, job.id)
        engine = ImportEngine(
            data_dir,
            checkpoint=lambda cursor, counts: store.update_job(job.id, cursor=dict(cursor)),
            cancel_check=lambda: store.cancel_requested(job.id),
        )
        try:
            with recorder.phase("import.dataset"):
                result = import_dataset(
                    str(corpus), data_dir, spec, plan=plan, sinks=[job_sink], engine=engine, job_id=job.id
                )
        finally:
            job_sink.close()
        store.update_job(job.id, status="done", dataset=result.dataset_id)
        wall = time.perf_counter() - wall0
        # From the process's start to the end of the import, before the harness measures storage:
        # the span comparable to a run of `pixano data import` (startup and imports included).
        import_done = time.time() - psutil.Process().create_time()
    self1 = resource.getrusage(resource.RUSAGE_SELF)
    children1 = resource.getrusage(resource.RUSAGE_CHILDREN)

    counts = _source_counts(manifest, episodes)
    emit = writer.emit
    emit("import.wall_s", wall, "s")
    emit("import.cpu_s", (self1.ru_utime - self0.ru_utime) + (self1.ru_stime - self0.ru_stime), "s")
    emit(
        "import.children_cpu_s",
        (children1.ru_utime - children0.ru_utime) + (children1.ru_stime - children0.ru_stime),
        "s",
    )
    emit("import.engine_duration_s", result.duration_s, "s")
    emit("process.import_done_s", import_done, "s")
    emit("throughput.camera_frames_per_s", counts["camera_frames"] / wall, "frame/s")
    emit("throughput.episodes_per_s", counts["episodes"] / wall, "episode/s")
    emit("throughput.source_mb_per_s", counts["window_bytes"] / wall / 1e6, "MB/s")
    emit("throughput.realtime_x", counts["video_s"] / wall, "x")
    emit("memory.peak_tree_rss_bytes", sampler.peaks.tree_rss, "B")
    emit("memory.peak_python_rss_bytes", sampler.peaks.root_rss, "B")
    emit("memory.peak_media_tools_rss_bytes", sampler.peaks.media_tools_rss, "B")
    emit("memory.ru_maxrss_self_bytes", _maxrss_bytes(self1.ru_maxrss), "B")
    emit("memory.ru_maxrss_children_bytes", _maxrss_bytes(children1.ru_maxrss), "B")
    emit("memory.samples", sampler.peaks.samples, "count")
    emit("disk.system_read_bytes", sampler.peaks.disk_read_bytes, "B", scope="system-wide")
    emit("disk.system_write_bytes", sampler.peaks.disk_write_bytes, "B", scope="system-wide")
    for metric, value in counts.items():
        emit(f"source.{metric}", value, "B" if metric == "window_bytes" else "count")

    tables = dataset_tables(result.dataset_path)
    live = sum(max(entry.get("live_bytes", 0), 0) for entry in tables.values())
    for table, entry in tables.items():
        for key, value in entry.items():
            emit(f"storage.{key}", value, "count" if key in ("rows", "fragments") else "B", table=table)
    emit("storage.dataset_disk_bytes", dir_bytes(result.dataset_path), "B")
    emit("storage.dataset_live_bytes", live, "B")
    emit("storage.amplification_x", live / counts["window_bytes"] if counts["window_bytes"] else None, "x")

    if instrument:
        for phase, stats in sorted(recorder.stats.items()):
            emit("phase.self_wall_s", stats.self_wall_s, "s", phase=phase)
            emit("phase.wall_s", stats.wall_s, "s", phase=phase)
            emit("phase.self_cpu_s", stats.self_cpu_s, "s", phase=phase)
            emit("phase.children_cpu_s", stats.children_cpu_s, "s", phase=phase)
            emit("phase.calls", stats.calls, "count", phase=phase)
            for counter, value in stats.counters.items():
                emit(f"phase.{counter}", value, "B" if counter.endswith("bytes") else "count", phase=phase)
        wrapped = sum(recorder.stats[p].self_wall_s for p in WRAPPER_PHASES if p in recorder.stats)
        outside = wall - recorder.self_wall_total()
        emit("phase.unexplained_s", wrapped + outside, "s", outside_phases=outside, wrapper_self=wrapped)
        emit("phase.unexplained_share", (wrapped + outside) / wall, "ratio")

    summary = {
        "dataset_id": result.dataset_id,
        "dataset_path": str(result.dataset_path),
        "table_counts": result.table_counts,
        "wall_s": wall,
        "storage_mode": result.storage_mode,
        "counts": counts,
    }
    (out_dir / "logs").mkdir(parents=True, exist_ok=True)
    (out_dir / "logs" / f"{name}.json").write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    return summary
