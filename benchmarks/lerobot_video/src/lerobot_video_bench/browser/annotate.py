# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Draw a box on every frame of an episode with the mouse, save, reload, and find each box on its frame.

The question: with an episode kept as MP4, can an annotator still annotate frame by frame, each
box landing on the frame they see, and coming back on that frame and no other?

On the player page (:mod:`..server.static`), for each source in turn, one camera of one episode:

1. step through every frame with ``ArrowRight``, as an annotator does, and wait until every
   camera shows it;
2. draw a box with the mouse on that camera; the page attaches it to the frame the camera shows
   when the button goes down. Each frame's box has its own place in the image, so a box that
   lands on another frame is told apart;
3. save (one request at a time, as the legacy app saves), reload the page, and open the episode
   again;
4. then, from every source (the JPEG frames and the MP4 clips alike), go to each frame and check
   that the camera shows that frame and exactly that frame's box. On the probe corpus, the
   barcode of the image under the boxes is read too.

Each source annotates its own camera, so that every source is checked against boxes drawn
through every other one.
"""

import time
from typing import Any

from ..measure.jsonl import MeasurementWriter
from .player import _check_barcodes


BOX_W, BOX_H = 0.15, 0.12
TOLERANCE_PX = 2.0


def box_for(frame: int, num_frames: int) -> tuple[float, float]:
    """The normalized top-left corner of the box drawn on ``frame``: unique per frame."""
    rows = (num_frames - 1) // 50 + 1
    return 0.05 + 0.6 * (frame % 50) / 50, 0.1 + 0.5 * (frame // 50) / rows


def _open(page, source: str, episode: int, fps: float) -> dict[str, Any]:
    opened = page.evaluate("([s, e, f]) => window.__bench.open(s, e, 0, {fps: f})", [source, episode, fps])
    page.evaluate("() => window.__bench.state.boxesLoaded")
    return opened


def _overlay_box(page, camera_index: int) -> dict[str, float]:
    box = page.locator("#grid figure").nth(camera_index).locator("canvas.overlay").bounding_box()
    assert box, "the camera's overlay is not visible"
    return box


def annotate(
    page,
    source: str,
    episode: int,
    camera_index: int,
    writer: MeasurementWriter,
    *,
    fps: float,
    frames: int | None = None,
    probe_keys: list[str] | None = None,
    probe_start: int = 0,
) -> dict[str, Any]:
    """Draw a box on each of the first ``frames`` frames (all by default) of one camera; save it."""
    opened = _open(page, source, episode, fps)
    camera = opened["cameras"][camera_index]
    count = min(frames or opened["num_frames"], opened["num_frames"])
    labels = {"source": source, "episode": episode, "camera": camera}
    totals = {"drawn": 0, "step_wrong_frames": 0, "draw_wrong_frames": 0, "step_timeouts": 0, "barcode_issues": 0}
    issues: list[str] = []
    area = _overlay_box(page, camera_index)
    for frame in range(count):
        if frame:
            page.keyboard.press("ArrowRight")
            shown = page.evaluate("f => window.__bench.waitShown(f, 15000, window.__bench.state.lastInput)", frame)
            if shown["ms"] is None:
                totals["step_timeouts"] += 1
                issues.append(f"{source} frame {frame}: step timed out, {shown}")
                continue
            writer.emit("annotate.step_ms", shown["ms"], "ms", **labels)
        state = page.evaluate("i => window.__bench.overlayState(i)", camera_index)
        if state["shown"] != frame:
            totals["step_wrong_frames"] += 1
            issues.append(f"{source} frame {frame}: the camera shows {state['shown']}")
        x, y = box_for(frame, count)
        x0, y0 = area["x"] + x * area["width"], area["y"] + y * area["height"]
        t0 = time.perf_counter()
        page.mouse.move(x0, y0)
        page.mouse.down()
        page.mouse.move(x0 + BOX_W * area["width"], y0 + BOX_H * area["height"], steps=4)
        page.mouse.up()
        drawn = page.evaluate("() => window.__bench.state.lastDraw")
        writer.emit("annotate.draw_ms", (time.perf_counter() - t0) * 1000, "ms", **labels)
        totals["drawn"] += 1
        if not drawn or drawn["frame"] != frame:
            totals["draw_wrong_frames"] += 1
            issues.append(f"{source} frame {frame}: the box went to {drawn and drawn['frame']}")
        if probe_keys and (frame % 25 == 0 or frame == count - 1):
            found = _check_barcodes(page, opened["cameras"], probe_keys, probe_start, frame)
            totals["barcode_issues"] += len(found)
            issues.extend(found)
    saved = page.evaluate("() => window.__bench.saveBoxes()")
    writer.emit("annotate.save_ms", saved["ms"], "ms", boxes=saved["boxes"], requests=saved["requests"], **labels)
    for key, value in totals.items():
        writer.emit(f"annotate.{key}", value, "count", **labels)
    return {"camera": camera, "frames": count, "saved": saved["boxes"], **totals, "issues": issues[:20]}


def verify(
    page,
    source: str,
    episode: int,
    drawn: dict[str, int],
    writer: MeasurementWriter,
    *,
    fps: float,
    probe_keys: list[str] | None = None,
    probe_start: int = 0,
) -> dict[str, Any]:
    """From ``source``, check every annotated frame of every camera in ``drawn`` (camera: frames)."""
    t0 = time.perf_counter()
    page.reload()
    page.wait_for_function("() => window.__bench !== undefined")
    opened = _open(page, source, episode, fps)
    writer.emit("annotate.reload_ms", (time.perf_counter() - t0) * 1000, "ms", source=source, episode=episode)
    totals = {"checked": 0, "frame_wrong": 0, "box_missing": 0, "box_wrong": 0, "barcode_issues": 0}
    issues: list[str] = []
    cameras = opened["cameras"]
    for camera, count in drawn.items():
        index = cameras.index(camera)
        for frame in range(count):
            result = page.evaluate("f => window.__bench.seek(f)", frame)
            if any(shown != frame for shown in result["presented"]):
                totals["frame_wrong"] += 1
                issues.append(f"{source} {camera} frame {frame}: presented {result['presented']}")
            boxes = page.evaluate("i => window.__bench.overlayState(i)", index)["boxes"]
            x, y = box_for(frame, count)
            right = [b for b in boxes if abs(b[0] - x) * 640 <= TOLERANCE_PX and abs(b[1] - y) * 480 <= TOLERANCE_PX]
            if not right:
                totals["box_missing"] += 1
                issues.append(f"{source} {camera} frame {frame}: no box of its own, {boxes}")
            if len(boxes) != len(right):
                totals["box_wrong"] += 1
                issues.append(f"{source} {camera} frame {frame}: {len(boxes) - len(right)} box(es) of another frame")
            totals["checked"] += 1
            if probe_keys and (frame % 25 == 0 or frame == count - 1):
                found = _check_barcodes(page, cameras, probe_keys, probe_start, frame)
                totals["barcode_issues"] += len(found)
                issues.extend(found)
    for key, value in totals.items():
        writer.emit(f"annotate.verify.{key}", value, "count", source=source, episode=episode)
    return {**totals, "issues": issues[:20]}
