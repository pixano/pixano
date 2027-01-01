# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Where the time of an import goes: a stack of named phases, each with its own time.

A phase opened inside another one takes its time out of its parent, so the phases add up to the
time they cover instead of counting it twice: "lance.write" inside "engine.flush" is not counted
in "engine.flush". What no phase covers is reported as unattributed time, which bounds what the
instrumentation missed.

Times per phase: wall time and process CPU time (every thread, Lance's Rust threads included),
plus the CPU time of child processes (ffmpeg, ffprobe) that ended during the phase.
"""

import contextvars
import resource
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator


@dataclass
class PhaseStats:
    """What a phase cost, summed over its calls; ``self_*`` excludes the phases nested in it."""

    calls: int = 0
    wall_s: float = 0.0
    self_wall_s: float = 0.0
    cpu_s: float = 0.0
    self_cpu_s: float = 0.0
    children_cpu_s: float = 0.0
    counters: dict[str, float] = field(default_factory=dict)


@dataclass
class _Frame:
    name: str
    wall0: float
    cpu0: float
    nested_wall: float = 0.0
    nested_cpu: float = 0.0


def _children_cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_CHILDREN)
    return usage.ru_utime + usage.ru_stime


class PhaseRecorder:
    """Record phases; one stack per thread or task, one table of totals."""

    def __init__(self) -> None:
        """Start with no phase."""
        self.stats: dict[str, PhaseStats] = {}
        self._stack: contextvars.ContextVar[tuple[_Frame, ...]] = contextvars.ContextVar("phase_stack", default=())

    @contextmanager
    def phase(self, name: str, **counters: float) -> Iterator[dict[str, float]]:
        """Time a block as phase ``name``; the yielded dict takes counters to add to the phase."""
        stack = self._stack.get()
        frame = _Frame(name, time.perf_counter(), time.process_time())
        children0 = _children_cpu()
        token = self._stack.set((*stack, frame))
        extra: dict[str, float] = dict(counters)
        try:
            yield extra
        finally:
            self._stack.reset(token)
            wall = time.perf_counter() - frame.wall0
            cpu = time.process_time() - frame.cpu0
            if stack:
                stack[-1].nested_wall += wall
                stack[-1].nested_cpu += cpu
            stats = self.stats.setdefault(name, PhaseStats())
            stats.calls += 1
            stats.wall_s += wall
            stats.self_wall_s += wall - frame.nested_wall
            stats.cpu_s += cpu
            stats.self_cpu_s += cpu - frame.nested_cpu
            stats.children_cpu_s += _children_cpu() - children0
            for key, value in extra.items():
                stats.counters[key] = stats.counters.get(key, 0.0) + float(value)

    def count(self, name: str, **counters: float) -> None:
        """Add counters to a phase without timing anything (a call counted elsewhere)."""
        stats = self.stats.setdefault(name, PhaseStats())
        for key, value in counters.items():
            stats.counters[key] = stats.counters.get(key, 0.0) + float(value)

    def timed_iter(self, name: str, iterable):
        """Wrap an iterator so that the time spent producing each item is the phase ``name``."""
        iterator = iter(iterable)
        while True:
            with self.phase(name):
                try:
                    item = next(iterator)
                except StopIteration:
                    return
            yield item

    def self_wall_total(self) -> float:
        """Return the sum of every phase's own wall time."""
        return sum(stats.self_wall_s for stats in self.stats.values())
