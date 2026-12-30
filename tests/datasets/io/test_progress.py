# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pixano.datasets.io import ProgressEvent, ProgressSink, ThrottledSink


class _CollectingSink(ProgressSink):
    def __init__(self) -> None:
        self.events: list[ProgressEvent] = []

    def emit(self, event: ProgressEvent) -> None:
        self.events.append(event)


class TestThrottledSink:
    def test_throttles_but_always_forwards_terminal(self):
        inner = _CollectingSink()
        sink = ThrottledSink(inner, min_interval=3600.0)  # effectively "once"

        for done in range(10):
            sink.emit(ProgressEvent(phase="ingest", done=done, total=10))
        sink.emit(ProgressEvent(phase="ingest", done=10, total=10, final=True))

        assert len(inner.events) == 2  # the first event + the terminal one
        assert inner.events[0].done == 0
        assert inner.events[-1].final is True

    def test_zero_interval_forwards_everything(self):
        inner = _CollectingSink()
        sink = ThrottledSink(inner, min_interval=0.0)
        for done in range(3):
            sink.emit(ProgressEvent(phase="analyze", done=done))
        assert len(inner.events) == 3
