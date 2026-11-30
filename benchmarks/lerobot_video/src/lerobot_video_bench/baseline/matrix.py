# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Repeat the imports of every mode, alone and side by side, in an interleaved order.

The questions: how long does each representation take, how much does it vary, and what happens
when several imports run at once (``K`` processes into the same data directory, as several
users of one server would)?

The protocol, against the noise of a laptop:

- one warm-up import per mode first, not counted (caches, lazy imports);
- ``repeats`` rounds; in each round every ``(mode, K)`` configuration runs once, in an order
  shuffled with a fixed seed, so that a drift over time (heat, background work) spreads over the
  configurations instead of landing on one;
- each import is a fresh process, wrapped in ``/usr/bin/time`` for its exact peak memory, and the
  ``K`` process trees are sampled together for their summed peak;
- with ``control``, each round also runs the shipped command, ``pixano data import``, without
  instrumentation: the gap with the instrumented run is what the measurement costs;
- the first counted import of each mode alone is checked for accuracy, outside the timing;
- each dataset is deleted once measured (``keep`` to keep them).
"""

import json
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from .. import env as env_module
from ..accuracy.verify_import import verify_dataset
from ..corpus.manifest import read_manifest
from ..measure.jsonl import MeasurementWriter
from ..measure.sampler import TreeSampler
from ..paths import bench_home
from .run_import import MODES, spec_payload


_TIME = ["/usr/bin/time", "-l"] if sys.platform == "darwin" else ["/usr/bin/time", "-v"]


def parse_time_output(text: str) -> dict[str, float]:
    """Read the peak memory and times that ``/usr/bin/time`` printed (macOS ``-l`` or GNU ``-v``)."""
    result: dict[str, float] = {}
    patterns = {
        "maxrss_bytes": r"^\s*(\d+)\s+maximum resident set size",
        "peak_footprint_bytes": r"^\s*(\d+)\s+peak memory footprint",
        "real_s": r"^\s*([\d.]+)\s+real",
        "gnu_maxrss_kb": r"Maximum resident set size \(kbytes\):\s*(\d+)",
        "gnu_real": r"Elapsed \(wall clock\) time .*: ([\d:.]+)",
    }
    for key, pattern in patterns.items():
        match = re.search(pattern, text, re.MULTILINE)
        if match:
            value = match.group(1)
            if key == "gnu_maxrss_kb":
                result["maxrss_bytes"] = float(value) * 1024
            elif key == "gnu_real":
                parts = [float(p) for p in value.split(":")]
                result["real_s"] = sum(p * 60**i for i, p in enumerate(reversed(parts)))
            else:
                result[key] = float(value)
    return result


def run_group(commands: list[list[str]], logs: list[Path], names: list[str], writer: MeasurementWriter) -> dict:
    """Start commands side by side, each under ``/usr/bin/time``, and wait for all of them.

    The process trees are sampled together for their summed peak memory. Emits the group's wall
    time, peak memory, failures and lock errors, and each process's own peak memory.
    """
    processes = []
    handles = []
    for command, log in zip(commands, logs):
        handle = log.open("w")
        handles.append(handle)
        processes.append(subprocess.Popen([*_TIME, *command], stdout=handle, stderr=subprocess.STDOUT))
    wall0 = time.perf_counter()
    with TreeSampler([p.pid for p in processes]) as sampler:
        codes = [p.wait() for p in processes]
    wall = time.perf_counter() - wall0
    for handle in handles:
        handle.close()
    failures = 0
    lock_errors = 0
    for log, code, name in zip(logs, codes, names):
        text = log.read_text(errors="replace")
        for key, value in parse_time_output(text).items():
            writer.emit(f"process.{key}", value, "s" if key.endswith("_s") else "B", name=name)
        if code != 0:
            failures += 1
            lock_errors += int(bool(re.search(r"lock|busy|conflict", text, re.IGNORECASE)))
    writer.emit("group.wall_s", wall, "s")
    writer.emit("group.peak_tree_rss_bytes", sampler.peaks.tree_rss, "B")
    writer.emit("group.failures", failures, "count")
    writer.emit("group.lock_errors", lock_errors, "count")
    return {"wall_s": wall, "failures": failures, "lock_errors": lock_errors, "codes": codes}


def _run_id(corpus_name: str) -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    host = env_module._sysctl("hw.model") or "host"
    return f"{stamp}-{host.replace(',', '')}-{corpus_name.split('@')[0]}"


class Matrix:
    """A set of import runs written under one run folder."""

    def __init__(
        self,
        corpus: Path,
        out_root: Path,
        *,
        modes: tuple[str, ...] = MODES,
        repeats: int = 5,
        warmup: int = 1,
        concurrency: tuple[int, ...] = (1,),
        seed: int = 0,
        uri_prefix: str | None = None,
        control: bool = True,
        verify: bool = True,
        keep: bool = False,
        run_id: str | None = None,
    ) -> None:
        """Prepare a matrix; nothing runs before :meth:`run`."""
        unknown = set(modes) - set(MODES)
        if unknown:
            raise ValueError(f"unknown modes {sorted(unknown)}")
        self.corpus = corpus.resolve()
        self.manifest = read_manifest(self.corpus)
        self.modes = modes
        self.repeats = repeats
        self.warmup = warmup
        self.concurrency = concurrency
        self.seed = seed
        self.uri_prefix = uri_prefix or f"s3://bench-src/{self.manifest['revision']}/"
        self.control = control
        self.verify = verify
        self.keep = keep
        self.run_id = run_id or _run_id(self.manifest["name"])
        self.run_dir = out_root / self.run_id
        self.data_root = bench_home() / "datasets" / self.run_id
        self._verified: set[str] = set()

    def _writer(self, scenario: str, mode: str, repeat: int, concurrency: int) -> MeasurementWriter:
        return MeasurementWriter(
            self.run_dir / "measurements.jsonl",
            run_id=self.run_id,
            scenario=scenario,
            mode=mode,
            corpus=self.manifest["name"],
            repeat=repeat,
            concurrency=concurrency,
        )

    def run(self) -> Path:
        """Run the whole matrix and return the run folder."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        environment = env_module.collect(self.corpus, extra_paths=(self.data_root.parent,))
        environment["matrix"] = {
            "modes": list(self.modes),
            "repeats": self.repeats,
            "warmup": self.warmup,
            "concurrency": list(self.concurrency),
            "seed": self.seed,
            "uri_prefix": self.uri_prefix,
            "control": self.control,
        }
        (self.run_dir / "env.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n")
        corpus_copy = {key: value for key, value in self.manifest.items() if key != "files"}
        (self.run_dir / "corpus.json").write_text(json.dumps(corpus_copy, indent=2, sort_keys=True) + "\n")

        for round_index in range(self.warmup):
            for mode in self.modes:
                self._config("warmup", mode, 1, round_index)
        configs = [(mode, k) for mode in self.modes for k in self.concurrency]
        for repeat in range(self.repeats):
            order = list(configs)
            random.Random(self.seed + repeat).shuffle(order)
            for mode, k in order:
                self._config("import", mode, k, repeat)
            if self.control:
                for mode in random.Random(self.seed + 1000 + repeat).sample(list(self.modes), len(self.modes)):
                    self._control(mode, repeat)
        if not self.keep:
            shutil.rmtree(self.data_root, ignore_errors=True)
        return self.run_dir

    def _config(self, scenario: str, mode: str, k: int, repeat: int) -> None:
        data_dir = self.data_root / f"{scenario}-{mode}-k{k}-r{repeat}"
        shutil.rmtree(data_dir, ignore_errors=True)
        # Two imports that create a data directory's job store at the same instant fail with
        # "database is locked" (``PRAGMA journal_mode=WAL`` in ``pixano.datasets.io.jobs``): a
        # finding of its own, reported apart. The store is created once here, so that K imports
        # measure how they share a data directory, not that race.
        from pixano.datasets.io.jobs import JobStore

        for subdir in ("library", "media", "models", ".pixano"):
            (data_dir / subdir).mkdir(parents=True, exist_ok=True)
        JobStore.for_data_dir(data_dir)
        names = [f"{mode.replace('-', '_')}_k{k}_r{repeat}_{j}" for j in range(k)]
        commands = [
            [
                sys.executable,
                "-m",
                "lerobot_video_bench",
                "import",
                "one",
                "--corpus",
                str(self.corpus),
                "--data-dir",
                str(data_dir),
                "--mode",
                mode,
                "--name",
                name,
                "--out",
                str(self.run_dir),
                "--run-id",
                self.run_id,
                "--scenario",
                scenario,
                "--repeat",
                str(repeat),
                "--concurrency",
                str(k),
                "--uri-prefix",
                self.uri_prefix,
            ]
            for name in names
        ]
        logs = [self.run_dir / "logs" / f"{scenario}-{name}.log" for name in names]
        writer = self._writer(scenario, mode, repeat, k)
        group = run_group(commands, logs, names, writer)
        wall, failures = group["wall_s"], group["failures"]
        counts = self.manifest["episodes"]
        camera_frames = sum(e["length"] for e in counts) * len(self.manifest["video_keys"]) * k
        writer.emit("group.camera_frames_per_s", camera_frames / wall, "frame/s")
        if self.verify and scenario == "import" and k == 1 and mode not in self._verified and failures == 0:
            self._verified.add(mode)
            dataset = data_dir / "library" / names[0]
            result = verify_dataset(dataset, self.corpus, mode, writer=self._writer("accuracy", mode, repeat, 1))
            (self.run_dir / "logs" / f"accuracy-{mode}.json").write_text(json.dumps(result, indent=2) + "\n")
        if not self.keep:
            shutil.rmtree(data_dir, ignore_errors=True)

    def _control(self, mode: str, repeat: int) -> None:
        """Run the shipped command once, uninstrumented, with the same spec."""
        data_dir = self.data_root / f"control-{mode}-r{repeat}"
        shutil.rmtree(data_dir, ignore_errors=True)
        for subdir in ("library", "media", "models", ".pixano"):
            (data_dir / subdir).mkdir(parents=True, exist_ok=True)
        name = f"control_{mode.replace('-', '_')}_r{repeat}"
        spec_file = self.run_dir / "logs" / f"{name}.yaml"
        spec_file.write_text(yaml.safe_dump(spec_payload(mode, name, self.uri_prefix)))
        pixano = Path(sys.executable).parent / "pixano"
        command = [
            *_TIME,
            str(pixano),
            "data",
            "import",
            str(data_dir),
            str(self.corpus),
            "--format",
            "lerobot",
            "--spec",
            str(spec_file),
            "--name",
            name,
            "--yes",
            "--no-embeddings",
            "--no-statistics",
        ]
        log = self.run_dir / "logs" / f"{name}.log"
        wall0 = time.perf_counter()
        with log.open("w") as handle:
            code = subprocess.run(command, stdout=handle, stderr=subprocess.STDOUT).returncode
        wall = time.perf_counter() - wall0
        writer = self._writer("control", mode, repeat, 1)
        writer.emit("control.wall_s", wall, "s", exit_code=code)
        for key, value in parse_time_output(log.read_text(errors="replace")).items():
            writer.emit(f"process.{key}", value, "s" if key.endswith("_s") else "B", name=name)
        if not self.keep:
            shutil.rmtree(data_dir, ignore_errors=True)


def describe(run_dir: Path) -> dict[str, Any]:
    """Return the matrix parameters of a run folder."""
    return json.loads((run_dir / "env.json").read_text())["matrix"]
