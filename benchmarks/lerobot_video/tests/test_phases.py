# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import time

from lerobot_video_bench.measure.phases import PhaseRecorder
from lerobot_video_bench.measure.stats import summarize


def test_nested_phases_take_their_time_out_of_the_parent():
    recorder = PhaseRecorder()
    with recorder.phase("outer"):
        time.sleep(0.02)
        with recorder.phase("inner") as counters:
            time.sleep(0.05)
            counters["bytes"] = 10
    outer, inner = recorder.stats["outer"], recorder.stats["inner"]
    assert inner.self_wall_s >= 0.05
    assert outer.wall_s >= inner.wall_s + 0.02
    assert abs(outer.self_wall_s - (outer.wall_s - inner.wall_s)) < 1e-6
    assert inner.counters == {"bytes": 10.0}
    assert abs(recorder.self_wall_total() - outer.wall_s) < 1e-6


def test_timed_iter_times_production_only():
    recorder = PhaseRecorder()

    def slow():
        for value in range(3):
            time.sleep(0.01)
            yield value

    consumed = []
    for value in recorder.timed_iter("produce", slow()):
        time.sleep(0.02)
        consumed.append(value)
    stats = recorder.stats["produce"]
    assert consumed == [0, 1, 2]
    assert stats.calls == 4  # three items and the final StopIteration
    assert 0.03 <= stats.wall_s < 0.06


def test_summarize_reports_p95_interval():
    result = summarize([float(v) for v in range(1, 101)])
    assert result["n"] == 100
    assert result["median"] == 50.5
    assert result["p95_ci_low"] <= result["p95"] <= result["p95_ci_high"]
    assert summarize([]) == {"n": 0}
