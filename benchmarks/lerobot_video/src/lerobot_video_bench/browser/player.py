# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Drive the harness's player in Chrome: time to first frame, scrubs, seeks, playback, frame identity.

The question: once video stays video, how fast does a browser show the frame an annotator asks
for, and does it show the right one? For every store the server reads from (the candidate's clips
on disk or on S3, an embedded shard, the shard by URI), and for the JPEG frames of an ``extract``
import read through the product's route (the same page, so that the formats compare like for
like), one session opens episodes, then:

- scrubs: mouse drags on the page's timeline (:mod:`.scrub`), right after the episode opens and
  again;
- seeks: half single-frame steps, half random jumps, seeded; latency from the request until every
  camera has presented a frame, and the frame each one presented;
- plays the episode at 1x and counts stalls (a gap between two frames longer than two frame
  intervals), ``waiting`` events, dropped frames and the drift between cameras (video only: the
  legacy app's playback is the JPEG one);
- on the probe corpus, reads the barcode of the frame drawn.

Chrome runs as the lab's browser (``channel="chrome"``): Playwright's own Chromium has no H.264.
A fresh profile makes a cold run; reusing it makes a warm one.
"""

import random
import time
from pathlib import Path
from typing import Any

import numpy as np

from ..accuracy.barcode import decode
from ..measure.jsonl import MeasurementWriter
from .scrub import Geometry, run_scrubs


PRESS_WAIT = "t => window.__bench.waitShown(t, 15000, window.__bench.state.lastInput)"

CHROME_ARGS = [
    "--disable-background-timer-throttling",
    "--disable-renderer-backgrounding",
    "--disable-backgrounding-occluded-windows",
    "--autoplay-policy=no-user-gesture-required",
]


def launch(playwright, profile: Path, headless: bool = False):
    """Launch the installed Google Chrome with a persistent profile."""
    return playwright.chromium.launch_persistent_context(
        str(profile),
        channel="chrome",
        headless=headless,
        viewport={"width": 1400, "height": 1100},
        args=CHROME_ARGS,
    )


def _check_barcodes(page, cameras: list[str], keys: list[str], start: int, target: int) -> list[str]:
    issues = []
    for index, camera in enumerate(cameras):
        grabbed = page.evaluate("i => window.__bench.grab(i)", index)
        image = np.asarray(grabbed["luma"], dtype=np.uint8).reshape(grabbed["height"], grabbed["width"])
        found = decode(image)
        ordinal = next(i for i, key in enumerate(keys) if key.rsplit(".", 1)[-1] == camera.rsplit(".", 1)[-1])
        if found != (start + target, ordinal):
            issues.append(f"{camera} frame {target}: barcode {found}, expected {(start + target, ordinal)}")
    return issues


def run_session(
    page,
    base_url: str,
    source: str,
    episodes: list[dict[str, Any]],
    writer: MeasurementWriter,
    *,
    video_keys: list[str],
    probe: bool,
    seeks: int = 200,
    plays: int = 2,
    play_episodes: int = 2,
    saves: int = 0,
    scrub_episodes: int = 2,
    scrub_passes: int = 2,
    traces: list[dict[str, Any]] | None = None,
    seed: int = 0,
) -> dict[str, Any]:
    """Run one session of the player on ``source`` for the given manifest episodes.

    The first ``scrub_episodes`` episodes are scrubbed ``scrub_passes`` times, right after they
    open; the raw traces are appended to ``traces``. With ``saves``, each episode also saves boxes
    on frame 0 of its first camera and reloads the page each time: the reload counts until the
    episode shows its first frame again and the record's annotations, the saved box among them,
    are loaded.
    """
    traces = traces if traces is not None else []
    rng = random.Random(seed)
    page.goto(f"{base_url}/bench/player")
    page.wait_for_function("() => window.__bench !== undefined")
    totals = {"seeks": 0, "wrong_frames": 0, "timeouts": 0, "barcode_issues": 0, "saves": 0, "missing_boxes": 0}
    totals.update(
        {"scrubs": 0, "scrub_not_settled": 0, "scrub_wrong_final": 0, "scrub_disturbed": 0, "scrub_dropped": 0}
    )
    targets = page.request.get(f"{base_url}/bench/api/annotation-targets").json() if saves else None
    issues: list[str] = []
    per_episode = -(-seeks // len(episodes))
    for position, episode in enumerate(episodes):
        opened = page.evaluate(
            "([s, e, f]) => window.__bench.open(s, e, 0, {fps: f})", [source, episode["episode_index"], episode["fps"]]
        )
        writer.emit("player.first_frame_ms", opened["ttff_ms"], "ms", episode=episode["episode_index"])
        frames = int(opened["num_frames"])
        current = 0
        if position < scrub_episodes and scrub_passes:
            mapping = Geometry(**page.evaluate("() => window.__bench.geometry()"))
            scrubbed = run_scrubs(
                page,
                "window.__bench",
                mapping,
                writer,
                press_wait=PRESS_WAIT,
                passes=scrub_passes,
                labels={"episode": episode["episode_index"]},
                traces=traces,
            )
            for key, value in scrubbed.items():
                totals[key] += value
            if probe:
                found_issues = _check_barcodes(page, opened["cameras"], video_keys, episode["start"], _shown(page))
                totals["barcode_issues"] += len(found_issues)
                issues.extend(found_issues)
            current = _shown(page)
        for index in range(per_episode):
            kind = "step" if index % 2 == 0 else "jump"
            if kind == "step":
                target = current + 1 if current + 1 < frames else current - 1
            else:
                target = rng.choice([f for f in range(frames) if f != current])
            result = page.evaluate("f => window.__bench.seek(f)", target)
            totals["seeks"] += 1
            totals["timeouts"] += int(result["timeouts"])
            wrong = [frame for frame in result["presented"] if frame != target]
            totals["wrong_frames"] += len(wrong)
            if wrong:
                issues.append(
                    f"episode {episode['episode_index']} {kind} to {target}: presented {result['presented']}"
                )
            writer.emit(
                "player.seek_ms",
                result["latency_ms"],
                "ms",
                kind=kind,
                episode=episode["episode_index"],
                target=target,
                correct=not wrong,
            )
            if probe and (index % 10 == 0 or target in (0, frames - 1)):
                found = _check_barcodes(page, opened["cameras"], video_keys, episode["start"], target)
                totals["barcode_issues"] += len(found)
                issues.extend(found)
            current = target
        for _ in range(plays if position < play_episodes and opened["kind"] == "video" else 0):
            page.evaluate("f => window.__bench.seek(f)", 1 if current == 0 else 0)
            page.evaluate("f => window.__bench.seek(f)", 0)
            played = page.evaluate("s => window.__bench.play(s)", frames / episode_fps(episode, opened))
            for camera in played["cameras"]:
                labels = {"episode": episode["episode_index"], "camera": camera["camera"]}
                minutes = max(played["seconds"], 1e-9) / 60
                writer.emit("player.stalls_per_min", camera["stalls"] / minutes, "1/min", **labels)
                writer.emit("player.stall_ms", camera["stall_ms"], "ms", **labels)
                writer.emit("player.max_gap_ms", camera["max_gap_ms"], "ms", **labels)
                writer.emit("player.waiting_events", camera["waiting_events"], "count", **labels)
                writer.emit("player.dropped_frames", camera["dropped_frames"], "count", **labels)
                writer.emit("player.presented_frames", camera["frames"], "count", **labels)
                writer.emit("player.lag_ms", camera["lag_ms"], "ms", **labels)
                writer.emit("player.first_play_frame_ms", camera["first_frame_ms"], "ms", **labels)
            writer.emit("player.max_drift_ms", played["max_drift_s"] * 1000, "ms", episode=episode["episode_index"])
        for _ in range(-(-saves // len(episodes)) if targets else 0):
            assert targets is not None
            where = targets["episodes"][str(episode["episode_index"])]
            camera = sorted(where["views"])[0]
            saved = page.evaluate(
                "([d, r, v]) => window.__bench.save(d, r, v, 0)",
                [targets["dataset_id"], where["record_id"], where["views"][camera]],
            )
            writer.emit("player.save_ms", saved["ms"], "ms", episode=episode["episode_index"])
            t0 = time.perf_counter()
            page.reload()
            page.wait_for_function("() => window.__bench !== undefined")
            reopened, annotations = page.evaluate(
                "([s, e, d, r]) => Promise.all([window.__bench.open(s, e), window.__bench.loadAnnotations(d, r)])",
                [source, episode["episode_index"], targets["dataset_id"], where["record_id"]],
            )
            writer.emit(
                "player.reload_ms",
                (time.perf_counter() - t0) * 1000,
                "ms",
                episode=episode["episode_index"],
                first_frame_ms=reopened["ttff_ms"],
                annotations_ms=annotations["ms"],
            )
            totals["saves"] += 1
            totals["missing_boxes"] += int(saved["bbox"] not in annotations["bboxes"])
    for key, value in totals.items():
        writer.emit(f"player.{key}", value, "count")
    for issue in issues[:30]:
        writer.emit("player.issue", 1, "count", issue=issue)
    return {**totals, "issues": issues[:30]}


def _shown(page) -> int:
    shown = page.evaluate("() => window.__bench.state.views.map(v => v.shown)")
    return min(shown)


def episode_fps(episode: dict[str, Any], opened: dict[str, Any]) -> float:
    """Return the frame rate of an episode (from the corpus manifest when it has one)."""
    return float(episode.get("fps") or 30.0)
