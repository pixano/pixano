# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import math

import pytest
from lerobot_video_bench.browser.annotate import BOX_H, BOX_W, TOLERANCE_PX, box_for
from lerobot_video_bench.browser.scrub import Geometry, analyze, motions
from lerobot_video_bench.corpus.transcode import encoder_args


GEOMETRY = Geometry(left=100.0, top=500.0, width=1124.0, height=44.0, pad=12.0, last=299)


def test_geometry_round_trips_and_rounds_half_up():
    assert all(GEOMETRY.frame(GEOMETRY.x(frame)) == frame for frame in range(300))
    # Halfway between two marks, JavaScript's Math.round goes up (Python's round would go to even).
    assert GEOMETRY.frame(GEOMETRY.x(2.5)) == 3
    assert GEOMETRY.frame(GEOMETRY.left - 50) == 0 and GEOMETRY.frame(GEOMETRY.left + 5000) == 299
    assert GEOMETRY.y == 522.0


def test_motions():
    plan = motions(300, rate=120)
    assert list(plan) == ["slow-forward", "slow-backward", "fast-forward", "fast-backward", "back-and-forth"]
    slow = plan["slow-forward"]
    assert slow[0] == 30 and slow[-1] == 150 and len(slow) == 241
    assert all(b - a in (0, 1) for a, b in zip(slow, slow[1:]))
    assert plan["slow-backward"] == slow[::-1]
    fast = plan["fast-forward"]
    assert fast[0] == 6 and fast[-1] == 293 and len(fast) == 121 and len(set(fast)) == 121
    assert plan["fast-backward"] == fast[::-1]
    wiggle = plan["back-and-forth"]
    assert len(wiggle) == 361 and min(wiggle) == 120 and max(wiggle) == 180
    # The speed in frames per second does not depend on the tick rate.
    assert motions(300, rate=60)["slow-forward"][-1] == 150 and len(motions(300, rate=60)["fast-forward"]) == 61
    # A short episode keeps every motion inside it.
    for frames in motions(40).values():
        assert all(0 <= frame <= 39 for frame in frames)


def _trace(frames, *, delay_ms=8.0, views=4, stuck=(), interval=1000 / 120, foreign=()):
    inputs, shown = [], []
    for tick, frame in enumerate(frames[1:], start=1):
        t = 1000.0 + tick * interval
        inputs.append({"type": "pointermove", "t": t, "x": GEOMETRY.x(frame), "y": GEOMETRY.y})
        for view in range(views):
            if view not in stuck:
                shown.append([t + delay_ms, view, frame])
    t_up = 1000.0 + len(frames[1:]) * interval + 1
    inputs.append({"type": "pointerup", "t": t_up, "x": GEOMETRY.x(frames[-1]), "y": GEOMETRY.y})
    inputs.extend(foreign)
    inputs.sort(key=lambda item: item["t"])
    trace = {"inputs": inputs, "shown": shown, "views": [f"cam{v}" for v in range(views)]}
    trace["initial"] = [frames[0]] * views
    return trace, t_up


def test_analyze_a_camera_that_follows():
    frames = motions(300)["slow-forward"]
    trace, t_up = _trace(frames)
    settled = {"frame": frames[-1], "at": t_up - 1 + 8.0}
    result = analyze(trace, GEOMETRY, frames, settled)
    assert result["foreign_inputs"] == 0 and result["moves"] == len(frames)
    assert result["latency_p50_ms"] == pytest.approx(8.0) and result["latency_p95_ms"] == pytest.approx(8.0)
    assert result["updates_per_s_min"] == pytest.approx(120, abs=1)
    assert result["stuck_max_ms"] <= 20.0
    assert result["lag_frames_p95"] <= 1.0
    assert result["settle_ms"] == pytest.approx(7.0) and result["final_ok"] is True
    assert result["unmatched"] == 0


def test_analyze_sets_foreign_events_aside():
    frames = motions(300)["fast-forward"]
    foreign = [
        {"type": "pointerdown", "t": 1200.0, "x": 640.0, "y": 300.0},
        {"type": "pointermove", "t": 1210.0, "x": GEOMETRY.x(10) + 3.3, "y": GEOMETRY.y},
    ]
    trace, t_up = _trace(frames, foreign=foreign)
    clean, _ = _trace(frames)
    settled = {"frame": frames[-1], "at": t_up}
    disturbed = analyze(trace, GEOMETRY, frames, settled)
    assert disturbed["foreign_inputs"] == 2
    expected = analyze(clean, GEOMETRY, frames, settled)
    assert {k: v for k, v in disturbed.items() if k != "foreign_inputs"} == {
        k: v for k, v in expected.items() if k != "foreign_inputs"
    }


def test_analyze_a_stuck_camera():
    frames = motions(300)["fast-forward"]
    trace, t_up = _trace(frames, stuck=(2,))
    result = analyze(trace, GEOMETRY, frames, {"frame": None, "at": None})
    assert result["updates_per_s_min"] == 0
    assert result["stuck_max_ms"] > 0.95 * result["duration_ms"]
    assert result["lag_frames_p95"] >= 250
    assert result["settle_ms"] is None and result["final_ok"] is False


def test_analyze_a_late_camera():
    frames = motions(300)["fast-backward"]
    trace, t_up = _trace(frames, delay_ms=100.0)
    result = analyze(trace, GEOMETRY, frames, {"frame": frames[-1], "at": t_up - 1 + 100.0})
    assert result["latency_p95_ms"] == pytest.approx(100.0)
    # 100 ms behind a cursor moving 287 frames a second.
    assert result["lag_frames_p95"] >= math.floor(0.1 * 287) - 2
    assert result["settle_ms"] == pytest.approx(99.0)


def test_encoder_args():
    assert encoder_args("h264", gop=2, crf=18, preset=None) == [
        "-c:v",
        "libx264",
        "-profile:v",
        "baseline",
        "-g",
        "2",
        "-keyint_min",
        "2",
        "-sc_threshold",
        "0",
        "-bf",
        "0",
        "-crf",
        "18",
    ]
    assert encoder_args("av1", gop=2, crf=30, preset=8) == [
        "-c:v",
        "libsvtav1",
        "-g",
        "2",
        "-crf",
        "30",
        "-preset",
        "8",
    ]
    with pytest.raises(ValueError):
        encoder_args("vp9", gop=2, crf=30, preset=None)


@pytest.mark.parametrize("num_frames", [40, 97, 299, 1879])
def test_each_frame_has_its_own_box(num_frames):
    corners = [box_for(frame, num_frames) for frame in range(num_frames)]
    # Inside the image.
    assert all(0 <= x and x + BOX_W <= 1 and 0 <= y and y + BOX_H <= 1 for x, y in corners)
    # Two frames' boxes are further apart than twice the tolerance of the check, in x or in y.
    cells = {(round(x * 640 / (2 * TOLERANCE_PX)), round(y * 480 / (2 * TOLERANCE_PX))) for x, y in corners}
    assert len(cells) == num_frames
    same_row_dx = 0.6 / 50 * 640
    rows = (num_frames - 1) // 50 + 1
    assert same_row_dx > 2 * TOLERANCE_PX and 0.5 / rows * 480 > 2 * TOLERANCE_PX
