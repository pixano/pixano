# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Import a corpus the candidate's way: one stream-copied clip per episode and camera, in Blob v2.

The question: what does an import cost when video stays video? The prototype reads the metadata
once, reads each data shard once, cuts every clip with a stream copy (no decoding, no encoding),
decodes one frame per clip for its poster, and writes the clips to a Lance table on local disk or
on S3. Its time series go to a second table, one chunk per episode, in the shape DATA-26
describes.

Phases, timed apart as the issue asks:

- ``layout.parse`` and ``parquet.read``: the metadata and the shared data shards, each read once;
- ``source.keyframes``: one packet scan per shard (no decoding);
- ``source.pool``: the clip and poster work, in a pool of ``parallel`` threads; inside it, the
  work per task (``source.cut``, ``source.poster``) is summed over the threads;
- ``lance.write``, ``lance.write_timeseries``: the writes, to disk or to the object store; on
  S3 their time is the transfer.

The rows the product needs for annotation (records, entities) are not written here: the
product's own ``ref-uri`` import writes them, and its time is measured by the baseline matrix.
"""

import hashlib
import os
import resource
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..corpus.manifest import read_manifest
from ..corpus.media import framemd5, framemd5_uncached, window_bytes
from ..measure.jsonl import MeasurementWriter
from ..measure.phases import PhaseRecorder
from ..measure.sampler import TreeSampler
from ..measure.storage import dir_bytes
from ..paths import bench_home
from ..s3.rustfs import S3Endpoint, prefix_bytes
from . import blobstore
from .clips import ShardInfo, cut, poster, shard_info


TARGETS = ("local", "s3")


def target_uri(target: str, run_id: str, name: str) -> str:
    """Return where a candidate import writes its clip table."""
    if target == "local":
        return str(bench_home() / "datasets" / run_id / f"{name}.lance")
    if target == "s3":
        return f"s3://bench/{run_id}/{name}.lance"
    raise ValueError(f"unknown target {target!r}")


def _timeseries_table(data: pa.Table, episode_index: int, fps: float, features: list[str]) -> dict[str, Any]:
    rows = data.filter(pc.equal(data.column("episode_index"), episode_index)).sort_by("frame_index")
    timestamps = rows.column("timestamp").to_numpy().astype("float64")
    chunk: dict[str, Any] = {
        "id": f"ep{episode_index:06d}-ts-0",
        "episode_index": episode_index,
        "stream_name": "lerobot",
        "chunk_index": 0,
        "start_timestamp_ns": int(round(timestamps[0] * 1e9)) if len(timestamps) else 0,
        "end_timestamp_ns": int(round((timestamps[-1] + 1 / fps) * 1e9)) if len(timestamps) else 0,
        "num_samples": rows.num_rows,
        "timestamps_ns": [int(round(t * 1e9)) for t in timestamps],
    }
    for feature in features:
        chunk[feature.replace(".", "_")] = rows.column(feature).combine_chunks()
    return chunk


def _write_timeseries(chunks: list[dict[str, Any]], uri: str, storage_options: dict[str, str] | None) -> None:
    import lance

    if not chunks:
        return
    scalar = [k for k in chunks[0] if not isinstance(chunks[0][k], (pa.Array, pa.ChunkedArray))]
    columns: dict[str, Any] = {k: [c[k] for c in chunks] for k in scalar}
    for key in chunks[0]:
        if key not in scalar:
            columns[key] = pa.array([c[key].to_pylist() for c in chunks], pa.list_(chunks[0][key].type))
    columns["timestamps_ns"] = pa.array(columns["timestamps_ns"], pa.list_(pa.int64()))
    lance.write_dataset(
        pa.table(columns),
        uri,
        mode="create",
        data_storage_version=blobstore.DATA_STORAGE_VERSION,
        storage_options=storage_options,
    )


def run_candidate(
    corpus: Path,
    target: str,
    out_dir: Path,
    *,
    run_id: str,
    name: str,
    repeat: int = 0,
    concurrency: int = 1,
    parallel: int = 4,
    scenario: str = "candidate",
    strategy: str = "keyframe-window",
    endpoint: S3Endpoint | None = None,
    verify: bool = False,
) -> dict[str, Any]:
    """Import ``corpus`` as clips into ``target`` (``local`` or ``s3``); write measurements to ``out_dir``."""
    from pixano.datasets.io.formats.lerobot.layout import camera_view_name, parse_layout

    manifest = read_manifest(corpus)
    mode = f"clip-blob-{target}-p{parallel}"
    writer = MeasurementWriter(
        out_dir / "measurements.jsonl",
        run_id=run_id,
        scenario=scenario,
        mode=mode,
        corpus=manifest["name"],
        repeat=repeat,
        concurrency=concurrency,
    )
    endpoint = endpoint or S3Endpoint.from_env()
    options = endpoint.storage_options() if target == "s3" else None
    uri = target_uri(target, run_id, name)
    series_uri = uri.removesuffix(".lance") + "-timeseries.lance"
    recorder = PhaseRecorder()
    workers = PhaseRecorder()
    children0 = resource.getrusage(resource.RUSAGE_CHILDREN)
    self0 = resource.getrusage(resource.RUSAGE_SELF)

    with TreeSampler([os.getpid()]) as sampler:
        wall0 = time.perf_counter()
        with recorder.phase("layout.parse"):
            layout = parse_layout(corpus)
        fps = float(layout.fps)
        features = list(layout.feature_dims)
        series: list[dict[str, Any]] = []
        with recorder.phase("parquet.read") as counters:
            for data_path in sorted({episode.data_path for episode in layout.episodes}):
                data = pq.read_table(corpus / data_path)
                counters["file_bytes"] = counters.get("file_bytes", 0) + (corpus / data_path).stat().st_size
                for episode in layout.episodes:
                    if episode.data_path == data_path:
                        series.append(_timeseries_table(data, episode.index, fps, features))
        shards = sorted({camera.video_path for episode in layout.episodes for camera in episode.cameras.values()})
        with recorder.phase("source.keyframes", shards=len(shards)):
            infos: dict[str, ShardInfo] = {path: shard_info(corpus / path) for path in shards}

        tasks = [
            (episode, key, camera) for episode in layout.episodes for key, camera in sorted(episode.cameras.items())
        ]

        def work(task) -> dict[str, Any]:
            episode, key, camera = task
            info = infos[camera.video_path]
            start = round(camera.from_timestamp * fps)
            end = round(camera.to_timestamp * fps)
            with workers.phase("source.cut"):
                clip = cut(corpus / camera.video_path, start, end, info, strategy)
            with workers.phase("source.poster"):
                image = poster(corpus / camera.video_path, start, info)
            with workers.phase("source.hash"):
                digest = hashlib.sha256(clip.data).hexdigest()
            return {
                "id": f"ep{episode.index:06d}-{camera_view_name(key)}",
                "episode_index": episode.index,
                "logical_name": camera_view_name(key),
                "codec": info.codec,
                "profile": info.profile,
                "fps": fps,
                "width": info.width,
                "height": info.height,
                "num_frames": end - start,
                "offset_frames": clip.offset_frames,
                "from_timestamp": clip.offset_frames / fps,
                "to_timestamp": (end - clip.k0) / fps,
                "from_timestamp_ns": round(clip.offset_frames / fps * 1e9),
                "to_timestamp_ns": round((end - clip.k0) / fps * 1e9),
                "source_from_frame": clip.k0,
                "clip_bytes": len(clip.data),
                "sha256": digest,
                "preview": image,
                "preview_format": "jpeg",
                "clip": clip.data,
                "_window_bytes": window_bytes(corpus / camera.video_path, start, end),
                "_shard": camera.video_path,
                "_start": start,
                "_end": end,
            }

        with recorder.phase("source.pool", tasks=len(tasks)):
            with ThreadPoolExecutor(max_workers=parallel) as pool:
                rows = list(pool.map(work, tasks))
        with recorder.phase("lance.write") as counters:
            dataset = blobstore.write(rows, uri, options)
            counters["clip_bytes"] = sum(row["clip_bytes"] for row in rows)
        with recorder.phase("lance.write_timeseries"):
            _write_timeseries(series, series_uri, options)
        wall = time.perf_counter() - wall0
    raw_put = _raw_put(rows, endpoint, f"{run_id}/{name}-raw/") if target == "s3" else None
    children1 = resource.getrusage(resource.RUSAGE_CHILDREN)
    self1 = resource.getrusage(resource.RUSAGE_SELF)

    camera_frames = sum(row["num_frames"] for row in rows)
    window_total = sum(row["_window_bytes"] for row in rows)
    clip_total = sum(row["clip_bytes"] for row in rows)
    preview_total = sum(len(row["preview"]) for row in rows)
    video_s = camera_frames / fps / max(1, len(layout.video_keys))
    if target == "s3":
        bucket_prefix = uri.removeprefix("s3://bench/")
        stored = prefix_bytes(endpoint, "bench", bucket_prefix.rsplit("/", 1)[0] + "/" + name)
    else:
        stored = {"bytes": dir_bytes(Path(uri)) + dir_bytes(Path(series_uri)), "objects": 0}
    emit = writer.emit
    emit("import.wall_s", wall, "s", parallel=parallel, strategy=strategy)
    emit("import.cpu_s", (self1.ru_utime - self0.ru_utime) + (self1.ru_stime - self0.ru_stime), "s")
    emit(
        "import.children_cpu_s",
        (children1.ru_utime - children0.ru_utime) + (children1.ru_stime - children0.ru_stime),
        "s",
    )
    emit("throughput.camera_frames_per_s", camera_frames / wall, "frame/s")
    emit("throughput.episodes_per_s", len(layout.episodes) / wall, "episode/s")
    emit("throughput.source_mb_per_s", window_total / wall / 1e6, "MB/s")
    emit("throughput.realtime_x", video_s / wall, "x")
    emit("memory.peak_tree_rss_bytes", sampler.peaks.tree_rss, "B")
    emit("memory.peak_python_rss_bytes", sampler.peaks.root_rss, "B")
    emit("memory.peak_media_tools_rss_bytes", sampler.peaks.media_tools_rss, "B")
    emit("storage.dataset_live_bytes", stored["bytes"], "B", objects=stored["objects"])
    emit("storage.clip_bytes", clip_total, "B")
    emit("storage.preview_bytes", preview_total, "B")
    emit("storage.preroll_bytes", clip_total - window_total, "B")
    emit("storage.amplification_x", stored["bytes"] / window_total if window_total else None, "x")
    for phase, stats in sorted(recorder.stats.items()):
        emit("phase.self_wall_s", stats.self_wall_s, "s", phase=phase)
        emit("phase.wall_s", stats.wall_s, "s", phase=phase)
        emit("phase.calls", stats.calls, "count", phase=phase)
        for counter, value in stats.counters.items():
            emit(f"phase.{counter}", value, "B" if counter.endswith("bytes") else "count", phase=phase)
    for phase, stats in sorted(workers.stats.items()):
        emit("worker.wall_s", stats.wall_s, "s", phase=phase, parallel=parallel)
        emit("worker.calls", stats.calls, "count", phase=phase)
    emit("phase.unexplained_share", (wall - recorder.self_wall_total()) / wall, "ratio")
    if raw_put is not None:
        # The floor of the S3 write: the same clip bytes, one PutObject each, without Lance.
        emit("s3.raw_put_s", raw_put, "s", clip_bytes=clip_total)

    summary: dict[str, Any] = {"uri": uri, "wall_s": wall, "rows": len(rows), "clip_bytes": clip_total}
    if verify:
        summary["accuracy"] = verify_clips(corpus, uri, options, rows, writer)
    del dataset
    return summary


def _raw_put(rows: list[dict[str, Any]], endpoint: S3Endpoint, prefix: str) -> float:
    from ..s3.rustfs import delete_prefix

    client = endpoint.client()
    t0 = time.perf_counter()
    for row in rows:
        client.put_object(Bucket="bench", Key=f"{prefix}{row['id']}.mp4", Body=row["clip"])
    seconds = time.perf_counter() - t0
    delete_prefix(endpoint, "bench", prefix)
    return seconds


def verify_clips(
    corpus: Path,
    uri: str,
    storage_options: dict[str, str] | None,
    rows: list[dict[str, Any]],
    writer: MeasurementWriter | None = None,
) -> dict[str, Any]:
    """Read every clip back from the table and compare its decoded frames with the source's."""
    dataset = blobstore.open_dataset(uri, storage_options)
    ids = dataset.to_table(columns=["id"]).column("id").to_pylist()
    position = {row_id: index for index, row_id in enumerate(ids)}
    checked = mismatched = 0
    issues = []
    with tempfile.TemporaryDirectory(prefix="pixano-verify-") as folder:
        for row in rows:
            blob = dataset.take_blobs("clip", indices=[position[row["id"]]])[0]
            path = Path(folder) / "clip.mp4"
            path.write_bytes(blob.readall())
            frames = framemd5_uncached(path)[row["offset_frames"] :]
            source = framemd5(corpus / row["_shard"])[row["_start"] : row["_end"]]
            checked += 1
            if frames != source:
                mismatched += 1
                first = next(
                    (i for i, (a, b) in enumerate(zip(frames, source)) if a != b), min(len(frames), len(source))
                )
                issues.append(
                    f"{row['id']}: {len(frames)} frames, {len(source)} expected, first difference at {first}"
                )
    result = {"clips_checked": checked, "clip_mismatches": mismatched, "issues": issues[:20]}
    if writer is not None:
        writer.emit("accuracy.clips_checked", checked, "count")
        writer.emit("accuracy.clip_mismatches", mismatched, "count")
        for issue in issues[:20]:
            writer.emit("accuracy.issue", 1, "count", issue=issue)
    return result
