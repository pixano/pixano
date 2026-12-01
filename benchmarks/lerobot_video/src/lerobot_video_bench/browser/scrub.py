# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Drag the timeline as an annotator scrubs, and measure how the image follows the cursor.

The question PM-101 turns on: when an episode is stored as MP4 instead of one JPEG per frame, does
the video workspace still follow the mouse when an annotator scrubs back and forth?

A scrub is a real mouse drag on the timeline (Chrome's input pipeline, the page's own pointer
handlers): press at the first frame of a motion, wait until every camera shows it, then move the
mouse one step per 120 Hz tick (one per display refresh), release, and wait until every camera
shows the frame under the cursor. The motions, in frames of the episode:

- ``slow-forward`` / ``slow-backward``: 120 frames in two seconds (twice real time), as when
  looking for the exact frame where something happens;
- ``fast-forward`` / ``fast-backward``: across the episode in one second (a new frame at every
  tick, for any episode of more than 120 frames);
- ``back-and-forth``: ±30 frames around the middle, once a second, for three seconds.

The page records, in its own clock, every pointer event (captured before its handlers) and every
change of the frame each camera shows. From that trace:

- **latency**: for every frame shown, the time since the cursor last asked for it;
- **updates per second**: how many new frames the slowest camera showed while the mouse moved;
- **longest stuck**: the longest time a camera kept the same image while the cursor was on
  another frame (a camera that follows stays within about one display refresh);
- **lag**: how many frames the slowest camera trailed the cursor, sampled every 5 ms;
- **settle**: from the release until every camera shows the frame under the cursor, and whether
  it does at all.

Only the pointer events the harness sent count. Any other one (someone moving or clicking the
real mouse over the window; a click ends a drag) is counted, and the scrub is reported disturbed.
A drag the page ignores entirely (no camera changes; the legacy timeline can lose its pointer
capture while an episode is still loading) is counted as dropped, a finding about the page, and
run once more so that the motion is still measured.

Both pages map x to a frame as the legacy timeline does (``timelineGeometry.ts``), so the same
motion asks for the same frames in both.
"""

import gzip
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np

from ..measure.jsonl import MeasurementWriter


#: Pointer moves per second: one per refresh of the lab laptop's 120 Hz display, the rate Chrome
#: hands pointer events to a page there.
RATE = 120
INTERVAL_S = 1 / RATE
SAMPLE_MS = 5.0


@dataclass(frozen=True)
class Geometry:
    """Where the timeline is on screen, and how it maps x to a frame."""

    left: float
    top: float
    width: float
    height: float
    pad: float
    last: int

    @property
    def px_per_frame(self) -> float:
        """Pixels between two frames."""
        return max(self.width - 2 * self.pad, 1.0) / max(self.last, 1)

    @property
    def y(self) -> float:
        """The vertical middle of the timeline."""
        return self.top + self.height / 2

    def x(self, frame: float) -> float:
        """The x of a frame's mark."""
        return self.left + self.pad + frame * self.px_per_frame

    def frame(self, x: float) -> int:
        """The frame under ``x``, rounded as JavaScript's ``Math.round`` does."""
        value = math.floor((x - self.left - self.pad) / self.px_per_frame + 0.5)
        return min(self.last, max(0, value))


def motions(num_frames: int, rate: float = RATE) -> dict[str, list[int]]:
    """Return the frame under the cursor at each tick of each motion (``rate`` ticks per second)."""
    last = num_frames - 1
    start = round(0.1 * last)
    end = min(last, start + 120)
    ticks = round(2 * rate)
    slow = [start + round((end - start) * tick / ticks) for tick in range(ticks + 1)]
    low, high = round(0.02 * last), round(0.98 * last)
    ticks = round(rate)
    fast = [round(low + (high - low) * tick / ticks) for tick in range(ticks + 1)]
    middle, amplitude = round(0.5 * last), min(30, last // 4)
    wiggle = [round(middle + amplitude * math.sin(2 * math.pi * tick / rate)) for tick in range(round(3 * rate) + 1)]
    return {
        "slow-forward": slow,
        "slow-backward": slow[::-1],
        "fast-forward": fast,
        "fast-backward": fast[::-1],
        "back-and-forth": wiggle,
    }


def _step_value(times: list[float], values: list[int], initial: int, at: float) -> int:
    index = int(np.searchsorted(times, at, side="right")) - 1
    return values[index] if index >= 0 else initial


def _ours(item: dict[str, Any], geometry: Geometry, xs: list[float]) -> bool:
    """Whether a pointer event is one the harness sent: a move or the release, at a sent position."""
    if item["type"] not in ("pointermove", "pointerup") or abs(item.get("y", geometry.y) - geometry.y) > 0.05:
        return False
    return any(abs(item["x"] - x) <= 0.05 for x in xs)


def analyze(trace: dict[str, Any], geometry: Geometry, frames: list[int], settled: dict[str, Any]) -> dict[str, Any]:
    """Compute the scrub metrics from a page's trace.

    Only the pointer events the harness sent count; any other (someone touching the mouse, or a
    click) is counted as ``foreign_inputs``, and such a scrub should be set aside.
    """
    xs = [geometry.x(frame) for frame in frames]
    ours = [item for item in trace["inputs"] if _ours(item, geometry, xs)]
    foreign = len(trace["inputs"]) - len(ours)
    inputs = [(item["t"], geometry.frame(item["x"])) for item in ours]
    releases = [item["t"] for item in ours if item["type"] == "pointerup"]
    if not inputs or not releases:
        return {"moves": len(inputs), "foreign_inputs": foreign, "final_ok": False}
    begin, end = inputs[0][0], releases[-1]
    cursor_times = [t for t, _ in inputs]
    cursor_frames = [f for _, f in inputs]
    views = len(trace["views"])
    initial = trace.get("initial") or [frames[0]] * views
    per_view: list[list[tuple[float, int]]] = [[] for _ in range(views)]
    for t, view, frame in sorted(trace["shown"]):
        per_view[view].append((t, frame))
    latencies: list[float] = []
    unmatched = 0
    for events in per_view:
        for t, frame in events:
            if t < begin:
                continue
            asked = [t_in for t_in, f in inputs if f == frame and t_in <= t]
            if asked:
                latencies.append(t - asked[-1])
            elif frame != frames[0]:
                unmatched += 1
    duration = max(end - begin, 1e-9)
    updates = [sum(1 for t, _ in events if begin < t <= end) / (duration / 1000) for events in per_view]
    lags = []
    view_times = [[t for t, _ in events] for events in per_view]
    view_frames = [[f for _, f in events] for events in per_view]
    # A camera is stuck from its last change (or from the last time it showed the cursor's frame)
    # for as long as the cursor is elsewhere.
    stuck_since: list[float] = [begin] * views
    previous: list[int | None] = [None] * views
    longest = [0.0] * views
    for at in np.arange(begin, end, SAMPLE_MS):
        cursor = _step_value(cursor_times, cursor_frames, frames[0], at)
        shown = [_step_value(view_times[i], view_frames[i], initial[i], at) for i in range(views)]
        shown = [value if value is not None else frames[0] for value in shown]
        lags.append(max(abs(cursor - value) for value in shown))
        for i, value in enumerate(shown):
            if value == cursor or value != previous[i]:
                index = int(np.searchsorted(view_times[i], at, side="right")) - 1
                stuck_since[i] = at if value == cursor else max(begin, view_times[i][index] if index >= 0 else begin)
            previous[i] = value
            if value != cursor:
                longest[i] = max(longest[i], at - stuck_since[i])
    latency = np.asarray(latencies, dtype=float)
    reached = settled.get("at")
    return {
        "moves": len(inputs),
        "foreign_inputs": foreign,
        "capture_lost": sum(1 for t in trace.get("lost", []) if t < end),
        "duration_ms": end - begin,
        "latency_p50_ms": float(np.percentile(latency, 50)) if latency.size else None,
        "latency_p95_ms": float(np.percentile(latency, 95)) if latency.size else None,
        "latency_max_ms": float(latency.max()) if latency.size else None,
        "updates_per_s_min": float(min(updates)),
        "updates_per_s_mean": float(np.mean(updates)),
        "stuck_max_ms": float(max(longest)),
        "lag_frames_mean": float(np.mean(lags)) if lags else 0.0,
        "lag_frames_p95": float(np.percentile(lags, 95)) if lags else 0.0,
        "settle_ms": None if reached is None else max(0.0, reached - end),
        "final_ok": settled.get("frame") == geometry.frame(xs[-1]),
        "unmatched": unmatched,
        "frames_asked": len(set(cursor_frames)),
    }


def _dropped(metrics: dict[str, Any]) -> bool:
    """Whether the page ignored a whole drag: no camera changed while the cursor asked for frames."""
    return (
        not metrics.get("foreign_inputs")
        and metrics.get("frames_asked", 0) > 1
        and metrics.get("updates_per_s_min") == 0
        and metrics.get("updates_per_s_mean") == 0
    )


def _sleep_until(deadline: float) -> None:
    while True:
        remaining = deadline - time.perf_counter()
        if remaining <= 0:
            return
        time.sleep(min(remaining, 0.002) if remaining < 0.004 else remaining - 0.002)


def drag(page, api: str, geometry: Geometry, frames: list[int], *, press_wait: str) -> dict[str, Any]:
    """Run one motion on the page's timeline; return the trace, the press and the settle.

    ``api`` is the page object with ``scrubStart``, ``scrubStop`` and ``settle``; ``press_wait``
    is a function expression that waits until every camera shows a frame (the press's target).
    """
    page.mouse.move(geometry.x(frames[0]), geometry.y)
    page.mouse.down()
    pressed = page.evaluate(press_wait, frames[0])
    initial = page.evaluate(f"() => {api}.scrubStart()")
    deadline = time.perf_counter()
    for frame in frames[1:]:
        deadline += INTERVAL_S
        _sleep_until(deadline)
        page.mouse.move(geometry.x(frame), geometry.y)
    page.mouse.up()
    target = geometry.frame(geometry.x(frames[-1]))
    settled = page.evaluate(f"t => {api}.settle(t, 15000)", target)
    trace = page.evaluate(f"() => {api}.scrubStop()")
    trace["initial"] = initial
    return {"pressed": pressed, "settled": settled, "trace": trace}


def run_scrubs(
    page,
    api: str,
    geometry: Geometry | Callable[[], Geometry],
    writer: MeasurementWriter,
    *,
    press_wait: str,
    passes: int,
    labels: dict[str, Any],
    traces: list[dict[str, Any]],
) -> dict[str, int]:
    """Run every motion ``passes`` times on the open episode; emit one line per metric and scrub.

    ``geometry`` may be a function: it is then called before every motion (a page whose layout can
    move checks the mapping again).
    """
    totals = {"scrubs": 0, "scrub_not_settled": 0, "scrub_wrong_final": 0, "scrub_disturbed": 0, "scrub_dropped": 0}
    current = geometry if isinstance(geometry, Geometry) else geometry()
    plan = motions(current.last + 1)
    for scrub_pass in range(1, passes + 1):
        for motion, frames in plan.items():
            context = {**labels, "motion": motion, "pass": scrub_pass}
            for attempt in (1, 2):
                current = geometry if isinstance(geometry, Geometry) else geometry()
                result = drag(page, api, current, frames, press_wait=press_wait)
                metrics = analyze(result["trace"], current, frames, result["settled"])
                if not _dropped(metrics) or attempt == 2:
                    break
                # The page ignored the whole drag: a finding about the page, counted, then retried once
                # so that the motion is still measured.
                writer.emit("scrub.dropped", 1, "count", capture_lost=metrics.get("capture_lost"), **context)
                totals["scrub_dropped"] += 1
                traces.append({**context, "frames": frames, "dropped": True, **result})
            for key, value in metrics.items():
                if value is None and key != "settle_ms":
                    continue
                unit = "ms" if key.endswith("_ms") else "frame/s" if "per_s" in key else "count"
                if key.startswith("lag_frames"):
                    unit = "frames"
                writer.emit(f"scrub.{key}", value, unit, **context)
            writer.emit("scrub.press_ms", result["pressed"].get("ms"), "ms", **context)
            totals["scrubs"] += 1
            totals["scrub_not_settled"] += int(metrics.get("settle_ms") is None)
            totals["scrub_wrong_final"] += int(not metrics.get("final_ok", False))
            totals["scrub_disturbed"] += int(metrics.get("foreign_inputs", 0) > 0)
            traces.append({**context, "frames": frames, **result})
    return totals


def write_traces(path: Path, traces: list[dict[str, Any]]) -> None:
    """Keep the raw traces of a session, for a later look at one scrub."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        json.dump(traces, handle)
