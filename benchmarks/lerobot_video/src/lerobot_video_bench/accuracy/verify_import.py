# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Check that an imported dataset holds the right frames, windows and samples.

The question: after an import, does frame ``k`` of episode ``e`` of camera ``c`` show what the
recording showed at that instant? Checked per representation:

- ``extract``: each JPEG row is decoded and identified. On the probe corpus its barcode gives
  the exact frame and camera. On a real recording its thumbnail is matched against the source
  frames around the expected one; the match must be the expected frame, unless two neighbours
  are too alike to tell apart (reported as ambiguous). The PSNR of a sample of frames against
  the source says what the JPEG encoding costs;
- ``ref-embed`` / ``ref-uri``: each ``videos`` row's window must fall on the episode's frames, its
  frame count must equal the episode length, and embedded bytes must be the shard's;
- time series (extract only): one row per frame, at ``frame_index / fps``.
"""

import io
import random
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ..corpus.manifest import read_manifest
from ..corpus.media import THUMB_HEIGHT, THUMB_WIDTH, block_mean, decode_frames, thumbnails
from ..measure.jsonl import MeasurementWriter
from .barcode import decode as decode_barcode


#: A match is ambiguous when the second-best source frame is this close to the best one.
AMBIGUITY_RATIO = 1.2
_NEIGHBOURS = 3
_ISSUES_KEPT = 30


def _gray(jpeg: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(jpeg)).convert("L"))


def psnr(a: np.ndarray, b: np.ndarray) -> float:
    """Return the PSNR in dB between two 8-bit images of the same size."""
    mse = float(np.mean((a.astype(np.float64) - b.astype(np.float64)) ** 2))
    return float("inf") if mse == 0 else 10 * np.log10(255.0**2 / mse)


class _Context:
    def __init__(self, dataset_dir: Path, corpus: Path) -> None:
        import json

        import lancedb

        self.manifest = read_manifest(corpus)
        self.corpus = corpus
        self.fps = float(self.manifest["fps"])
        self.keys = list(self.manifest["video_keys"])
        self.view_to_key = {key.rsplit(".", 1)[-1]: key for key in self.keys}
        self.episodes = {e["episode_index"]: e for e in self.manifest["episodes"]}
        info = json.loads((corpus / "meta" / "info.json").read_text(encoding="utf-8"))
        self.video_path = info["video_path"]
        self.db = lancedb.connect(str(dataset_dir / "db"))
        records = self.db.open_table("records").to_arrow().select(["id", "episode_index"]).to_pylist()
        self.record_episode = {row["id"]: int(row["episode_index"]) for row in records}
        self.is_probe = self.manifest["name"].startswith("probe-")

    def shard(self, key: str, replica: int) -> Path:
        return self.corpus / self.video_path.format(video_key=key, chunk_index=0, file_index=replica)

    def rows(self, table: str, record_id: str, columns: list[str]) -> list[dict[str, Any]]:
        query = self.db.open_table(table).search().where(f"record_id = '{record_id}'").select(columns)
        return query.limit(1_000_000).to_arrow().to_pylist()


def _verify_frames(ctx: _Context, issues: list[str], psnr_samples: int, seed: int) -> dict[str, Any]:
    counts: Counter = Counter()
    psnrs: list[float] = []
    rng = random.Random(seed)
    for record_id, episode_index in sorted(ctx.record_episode.items(), key=lambda item: item[1]):
        episode = ctx.episodes[episode_index]
        rows = ctx.rows("sequence_frames", record_id, ["logical_name", "frame_index", "timestamp", "raw_bytes"])
        by_view: dict[str, list[dict]] = {}
        for row in rows:
            by_view.setdefault(row["logical_name"], []).append(row)
        for view, view_rows in sorted(by_view.items()):
            key = ctx.view_to_key[view]
            camera = ctx.keys.index(key)
            shard = ctx.shard(key, episode["replica"])
            indices = sorted(int(row["frame_index"]) for row in view_rows)
            if indices != list(range(episode["length"])):
                counts["frame_set_mismatches"] += 1
                issues.append(f"episode {episode_index} {view}: frame indices are not 0..{episode['length'] - 1}")
            source_thumbs = None if ctx.is_probe else thumbnails(shard)
            sampled = rng.sample(range(episode["length"]), k=min(psnr_samples, episode["length"]))
            wanted = {0, episode["length"] - 1, *sampled}
            psnr_rows = {}
            for row in view_rows:
                expected = episode["start"] + int(row["frame_index"])
                gray = _gray(row["raw_bytes"])
                counts["frames_checked"] += 1
                if ctx.is_probe:
                    decoded = decode_barcode(gray)
                    if decoded is None:
                        counts["unreadable"] += 1
                        issues.append(f"episode {episode_index} {view} frame {row['frame_index']}: no barcode")
                    elif decoded != (expected, camera):
                        counts["mismatches"] += 1
                        issues.append(
                            f"episode {episode_index} {view} frame {row['frame_index']}: shows shard frame "
                            f"{decoded[0]} camera {decoded[1]}, expected {expected} camera {camera}"
                        )
                else:
                    assert source_thumbs is not None
                    thumb = block_mean(gray, THUMB_HEIGHT, THUMB_WIDTH)
                    low = max(0, expected - _NEIGHBOURS)
                    high = min(len(source_thumbs), expected + _NEIGHBOURS + 1)
                    distances = np.abs(source_thumbs[low:high] - thumb).mean(axis=(1, 2))
                    order = np.argsort(distances)
                    best = low + int(order[0])
                    if best != expected:
                        second = distances[order[1]] if len(order) > 1 else np.inf
                        if distances[order[0]] > 0 and second < AMBIGUITY_RATIO * distances[order[0]]:
                            counts["ambiguous"] += 1
                        else:
                            counts["mismatches"] += 1
                            issues.append(
                                f"episode {episode_index} {view} frame {row['frame_index']}: looks like shard frame "
                                f"{best}, expected {expected}"
                            )
                if int(row["frame_index"]) in wanted:
                    psnr_rows[expected] = gray
            for index, source in decode_frames(shard, list(psnr_rows)).items():
                psnrs.append(psnr(psnr_rows[index], source))
    result: dict[str, Any] = dict(counts)
    if psnrs:
        result["psnr_db_min"] = float(np.min(psnrs))
        result["psnr_db_median"] = float(np.median(psnrs))
        result["psnr_frames"] = len(psnrs)
    return result


def _verify_videos(ctx: _Context, issues: list[str], embedded: bool) -> dict[str, Any]:
    counts: Counter = Counter()
    columns = ["logical_name", "from_timestamp", "to_timestamp", "num_frames", "duration", "uri", "fps"]
    for record_id, episode_index in sorted(ctx.record_episode.items(), key=lambda item: item[1]):
        episode = ctx.episodes[episode_index]
        rows = ctx.rows("videos", record_id, columns + (["raw_bytes"] if embedded else []))
        for row in rows:
            counts["videos_checked"] += 1
            view = row["logical_name"]
            start = row["from_timestamp"] * ctx.fps
            end = row["to_timestamp"] * ctx.fps
            if abs(start - episode["start"]) > 1e-3 or abs(end - episode["end"]) > 1e-3:
                counts["window_mismatches"] += 1
                issues.append(f"episode {episode_index} {view}: window [{start:.3f}, {end:.3f}) frames")
            if int(row["num_frames"]) != episode["length"]:
                counts["num_frames_mismatches"] += 1
                issues.append(
                    f"episode {episode_index} {view}: num_frames {row['num_frames']}, episode has {episode['length']}"
                )
            if embedded:
                shard = ctx.shard(ctx.view_to_key[view], episode["replica"])
                counts["embedded_bytes"] += len(row["raw_bytes"])
                counts["episode_window_bytes"] += episode["window_bytes"][ctx.view_to_key[view]]
                if len(row["raw_bytes"]) != shard.stat().st_size:
                    counts["embedded_size_mismatches"] += 1
            elif not str(row["uri"]).startswith(("s3://", "https://")):
                counts["uri_not_immutable"] += 1
                issues.append(f"episode {episode_index} {view}: uri {row['uri']!r} is not s3:// or https://")
    return dict(counts)


def _verify_timeseries(ctx: _Context, issues: list[str]) -> dict[str, Any]:
    counts: Counter = Counter()
    for record_id, episode_index in sorted(ctx.record_episode.items(), key=lambda item: item[1]):
        episode = ctx.episodes[episode_index]
        rows = ctx.rows("timeseries", record_id, ["frame_index", "timestamp"])
        indices = sorted(int(row["frame_index"]) for row in rows)
        counts["series_checked"] += 1
        if indices != list(range(episode["length"])):
            counts["series_mismatches"] += 1
            issues.append(f"episode {episode_index}: {len(rows)} time series rows for {episode['length']} frames")
        off = [row for row in rows if abs(row["timestamp"] - row["frame_index"] / ctx.fps) > 1e-4]
        counts["series_timestamp_mismatches"] += len(off)
    return dict(counts)


def verify_dataset(
    dataset_dir: Path,
    corpus: Path,
    mode: str,
    *,
    writer: MeasurementWriter | None = None,
    psnr_samples: int = 3,
    seed: int = 0,
) -> dict[str, Any]:
    """Check an imported dataset against its corpus; emit ``accuracy.*`` metrics when a writer is given.

    ``psnr_samples`` random frames per episode and camera, plus the first and the last, are
    compared with the source at full resolution.
    """
    ctx = _Context(dataset_dir, corpus)
    issues: list[str] = []
    result: dict[str, Any] = {"mode": mode, "probe": ctx.is_probe, "records": len(ctx.record_episode)}
    if mode == "extract":
        result.update(_verify_frames(ctx, issues, psnr_samples, seed))
        result.update(_verify_timeseries(ctx, issues))
    else:
        result.update(_verify_videos(ctx, issues, embedded=mode == "ref-embed"))
    result["issues"] = issues[:_ISSUES_KEPT]
    result["issue_count"] = len(issues)
    if writer is not None:
        for key, value in result.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                writer.emit(f"accuracy.{key}", value, "dB" if key.startswith("psnr_db") else "count")
        for issue in issues[:_ISSUES_KEPT]:
            writer.emit("accuracy.issue", 1, "count", issue=issue)
    return result
