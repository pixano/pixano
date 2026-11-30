# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Repeat the candidate's import, to local disk and to S3, with its clip work in 1 or more threads.

Same protocol as the baseline matrix (:mod:`..baseline.matrix`): one warm-up per configuration
not counted, ``repeats`` rounds in a shuffled order, every import in its own process under
``/usr/bin/time``, ``K`` processes side by side (each writing its own table), the first import of
each target checked frame by frame, and every table deleted once measured.

After the rounds, the checks of :mod:`.checks` run once per target on a kept table: what a
metadata scan and a byte range cost on S3, and what a compaction rewrites.
"""

import json
import random
import shutil
import sys
from pathlib import Path

from .. import env as env_module
from ..baseline.matrix import _run_id, run_group
from ..corpus.manifest import read_manifest
from ..measure.jsonl import MeasurementWriter
from ..paths import bench_home
from ..s3.rustfs import RustFS, S3Endpoint, delete_prefix
from . import checks
from .ingest import TARGETS, run_candidate, target_uri


class CandidateMatrix:
    """A set of candidate import runs written under one run folder."""

    def __init__(
        self,
        corpus: Path,
        out_root: Path,
        *,
        targets: tuple[str, ...] = TARGETS,
        parallel: tuple[int, ...] = (4,),
        concurrency: tuple[int, ...] = (1,),
        repeats: int = 5,
        warmup: int = 1,
        seed: int = 0,
        endpoint: S3Endpoint | None = None,
        keep: bool = False,
        run_id: str | None = None,
        run_checks: bool = True,
    ) -> None:
        """Prepare a matrix; nothing runs before :meth:`run`."""
        self.corpus = corpus.resolve()
        self.manifest = read_manifest(self.corpus)
        self.targets = targets
        self.parallel = parallel
        self.concurrency = concurrency
        self.repeats = repeats
        self.warmup = warmup
        self.seed = seed
        self.endpoint = endpoint or S3Endpoint.from_env()
        self.keep = keep
        self.run_id = run_id or _run_id(self.manifest["name"]) + "-candidate"
        self.run_dir = out_root / self.run_id
        self.run_checks = run_checks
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
        server = RustFS(self.endpoint).start() if "s3" in self.targets else None
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        environment = env_module.collect(self.corpus)
        environment["matrix"] = {
            "targets": list(self.targets),
            "parallel": list(self.parallel),
            "concurrency": list(self.concurrency),
            "repeats": self.repeats,
            "warmup": self.warmup,
            "seed": self.seed,
            "s3_url": self.endpoint.url,
            "rustfs": server.version() if server else None,
        }
        (self.run_dir / "env.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n")
        corpus_copy = {key: value for key, value in self.manifest.items() if key != "files"}
        (self.run_dir / "corpus.json").write_text(json.dumps(corpus_copy, indent=2, sort_keys=True) + "\n")

        configs = [(t, p, k) for t in self.targets for p in self.parallel for k in self.concurrency]
        for round_index in range(self.warmup):
            for target in self.targets:
                self._config("warmup", target, max(self.parallel), 1, round_index)
        for repeat in range(self.repeats):
            order = list(configs)
            random.Random(self.seed + repeat).shuffle(order)
            for target, parallel, k in order:
                self._config("candidate", target, parallel, k, repeat)
        if self.run_checks:
            self._checks()
        if not self.keep:
            shutil.rmtree(bench_home() / "datasets" / self.run_id, ignore_errors=True)
            delete_prefix(self.endpoint, "bench", f"{self.run_id}/")
        return self.run_dir

    def _config(self, scenario: str, target: str, parallel: int, k: int, repeat: int) -> None:
        names = [f"clips_{target}_p{parallel}_k{k}_r{repeat}_{j}" for j in range(k)]
        verify = scenario == "candidate" and k == 1 and target not in self._verified
        commands = []
        for index, name in enumerate(names):
            command = [sys.executable, "-m", "lerobot_video_bench", "candidate", "one", "--corpus", str(self.corpus)]
            command += ["--target", target, "--name", name, "--out", str(self.run_dir), "--run-id", self.run_id]
            command += ["--scenario", scenario, "--repeat", str(repeat), "--concurrency", str(k)]
            command += ["--parallel", str(parallel)]
            if verify and index == 0:
                command.append("--verify")
            commands.append(command)
        logs = [self.run_dir / "logs" / f"{scenario}-{name}.log" for name in names]
        writer = self._writer(scenario, f"clip-blob-{target}-p{parallel}", repeat, k)
        group = run_group(commands, logs, names, writer)
        frames = sum(e["length"] for e in self.manifest["episodes"]) * len(self.manifest["video_keys"]) * k
        writer.emit("group.camera_frames_per_s", frames / group["wall_s"], "frame/s", parallel=parallel)
        if verify and group["failures"] == 0:
            self._verified.add(target)
        if not self.keep and not (scenario == "candidate" and k == 1 and parallel == max(self.parallel)):
            self._delete(target, names)

    def _delete(self, target: str, names: list[str]) -> None:
        for name in names:
            uri = target_uri(target, self.run_id, name)
            if target == "local":
                shutil.rmtree(uri, ignore_errors=True)
                shutil.rmtree(uri.removesuffix(".lance") + "-timeseries.lance", ignore_errors=True)
            else:
                delete_prefix(self.endpoint, "bench", f"{self.run_id}/{name}")

    def _checks(self) -> None:
        """Run the Blob v2 checks once per target, on a table kept from the last round."""
        for target in self.targets:
            name = f"clips_{target}_p{max(self.parallel)}_k1_r{self.repeats - 1}_0"
            uri = target_uri(target, self.run_id, name)
            writer = self._writer("checks", f"clip-blob-{target}-p{max(self.parallel)}", 0, 1)
            options = self.endpoint.storage_options() if target == "s3" else None
            results = {}
            if target == "s3":
                results["metadata_scan"] = checks.metadata_scan(uri, self.endpoint, writer)
            results["range_reads"] = checks.range_reads(uri, self.endpoint if target == "s3" else None, writer)
            if target == "local":
                results["compaction"] = checks.compaction(uri, options, writer)
            (self.run_dir / "logs" / f"checks-{target}.json").write_text(
                json.dumps(results, indent=2, default=str) + "\n"
            )


def describe(run_dir: Path) -> dict:
    """Return the matrix parameters of a run folder."""
    return json.loads((run_dir / "env.json").read_text())["matrix"]


def candidate_one(args) -> dict:
    """Run one candidate import from parsed command-line arguments (used by the matrix)."""
    return run_candidate(
        args.corpus,
        args.target,
        args.out,
        run_id=args.run_id,
        name=args.name,
        repeat=args.repeat,
        concurrency=args.concurrency,
        parallel=args.parallel,
        scenario=args.scenario,
        strategy=args.strategy,
        verify=args.verify,
    )
