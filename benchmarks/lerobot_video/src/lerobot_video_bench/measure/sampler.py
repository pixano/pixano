# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Peak memory of a process tree, ffmpeg included, sampled while it runs.

``ru_maxrss`` gives the exact peak of one process, but not of a tree whose children come and go:
an import runs one ffmpeg per episode and camera. A thread reads the resident memory of the
whole tree every 25 ms and keeps the peaks: the sum over the tree, the Python process alone, and
the ffmpeg processes. A short-lived peak between two samples can be missed; ``ru_maxrss`` of the
process and of its children bounds it from below.

Listing a process's children is expensive on macOS (psutil scans every process of the machine:
about 15 ms with a thousand processes). Done every 25 ms, it took most of a core and slowed the
import it measured. The tree is listed every 250 ms; the memory of the processes known is read
at every sample.
"""

import threading
import time
from dataclasses import dataclass, field

import psutil


_MEDIA_TOOLS = ("ffmpeg", "ffprobe")


@dataclass
class TreePeaks:
    """The peaks seen by a :class:`TreeSampler`, in bytes."""

    samples: int = 0
    tree_rss: int = 0
    root_rss: int = 0
    media_tools_rss: int = 0
    processes: int = 0
    disk_read_bytes: int = 0
    disk_write_bytes: int = 0
    timeline: list[tuple[float, int]] = field(default_factory=list)


class TreeSampler:
    """Sample the memory of one or several process trees in a background thread."""

    def __init__(
        self, pids: list[int], interval_s: float = 0.025, tree_every_s: float = 0.25, keep_timeline: bool = False
    ) -> None:
        """Watch the trees rooted at ``pids``; summed, as one tree, when there are several."""
        self.pids = pids
        self.interval_s = interval_s
        self.tree_every_s = tree_every_s
        self._tree: dict[int, list[psutil.Process]] = {}
        self._tree_at = 0.0
        self.keep_timeline = keep_timeline
        self.peaks = TreePeaks()
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tree-sampler", daemon=True)
        self._t0 = 0.0
        self._disk0: tuple[int, int] | None = None

    def __enter__(self) -> "TreeSampler":
        """Start sampling."""
        self._t0 = time.perf_counter()
        counters = psutil.disk_io_counters()
        self._disk0 = (counters.read_bytes, counters.write_bytes) if counters else None
        self._thread.start()
        return self

    def __exit__(self, *exc_info) -> None:
        """Stop sampling and take a last sample."""
        self._stop.set()
        self._thread.join()
        self._sample()
        counters = psutil.disk_io_counters()
        if counters and self._disk0:
            self.peaks.disk_read_bytes = counters.read_bytes - self._disk0[0]
            self.peaks.disk_write_bytes = counters.write_bytes - self._disk0[1]

    def _run(self) -> None:
        while not self._stop.wait(self.interval_s):
            self._sample()

    def _refresh_tree(self) -> None:
        for pid in self.pids:
            try:
                root = self._tree[pid][0] if pid in self._tree else psutil.Process(pid)
                self._tree[pid] = [root, *root.children(recursive=True)]
            except psutil.NoSuchProcess:
                self._tree.pop(pid, None)
        self._tree_at = time.perf_counter()

    def _sample(self) -> None:
        if time.perf_counter() - self._tree_at >= self.tree_every_s:
            self._refresh_tree()
        tree = 0
        roots = 0
        media = 0
        count = 0
        for pid in self.pids:
            for process in self._tree.get(pid, []):
                try:
                    rss = process.memory_info().rss
                    name = process.name()
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
                tree += rss
                count += 1
                if process.pid == pid:
                    roots += rss
                elif name.startswith(_MEDIA_TOOLS):
                    media += rss
        peaks = self.peaks
        peaks.samples += 1
        peaks.tree_rss = max(peaks.tree_rss, tree)
        peaks.root_rss = max(peaks.root_rss, roots)
        peaks.media_tools_rss = max(peaks.media_tools_rss, media)
        peaks.processes = max(peaks.processes, count)
        if self.keep_timeline:
            peaks.timeline.append((time.perf_counter() - self._t0, tree))
