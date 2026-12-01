# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Run the browser measurements: every representation, cold and warm, alone and under ingest.

The question: what does an annotator wait for, per representation, in the lab's browser?

Setup (not timed here; the import matrices time it):

- the corpus is imported three times by the product (``extract``, ``ref-embed``, ``ref-uri``)
  into one data directory, and once by the candidate to local disk and to S3; its shards are
  uploaded to S3 for ``ref-uri`` rows to point to;
- one server (:mod:`..server.app`) serves the product's app on that directory, the media routes
  over every store, and the player.

Sessions, each in a fresh Chrome profile with a freshly started server (cold), then again in the
same profile (warm), in an order shuffled per round:

- ``legacy``: the served legacy app on the ``extract`` dataset (:mod:`.legacy`);
- ``player:<source>``: the harness's player (:mod:`.player`) on the JPEG frames of the
  ``extract`` dataset (``jpeg``, through the product's route), and on video from ``clip-local``,
  ``clip-s3``, ``shard-local``, ``shard-s3`` and ``ref-embed``, saving its boxes into the
  ``ref-uri`` dataset.

Every session scrubs its first episodes (:mod:`.scrub`); the raw traces of the scrubs are kept
under ``traces/``.

Under ingest, once per round: the legacy app and the S3 clips again while ``K`` imports run into
another data directory (seeks and playback), and the legacy app's saves while an ``add`` import
writes into the very dataset it annotates.
"""

import json
import random
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from urllib.request import urlopen

from .. import env as env_module
from ..baseline.matrix import _run_id
from ..baseline.run_import import run_one
from ..candidate.ingest import run_candidate
from ..corpus.manifest import read_manifest
from ..measure.jsonl import MeasurementWriter
from ..paths import bench_home
from ..s3.rustfs import RustFS, S3Endpoint, delete_prefix
from ..server.media import upload_shards
from . import legacy, player
from .scrub import write_traces


PLAYER_SOURCES = ("jpeg", "clip-local", "clip-s3", "shard-local", "shard-s3", "ref-embed")


class BrowserMatrix:
    """Prepare the datasets, then run browser sessions against one server."""

    def __init__(
        self,
        corpus: Path,
        out_root: Path,
        *,
        rounds: int = 3,
        seeks: int = 200,
        plays: int = 2,
        play_episodes: int = 2,
        saves: int = 20,
        scrub_episodes: int = 2,
        scrub_passes: int = 2,
        modes: tuple[str, ...] = ("legacy", *(f"player:{s}" for s in PLAYER_SOURCES)),
        under_ingest: int = 2,
        port: int = 7600,
        seed: int = 0,
        headless: bool = False,
        run_id: str | None = None,
        keep: bool = False,
    ) -> None:
        """Prepare a matrix; nothing runs before :meth:`run`."""
        self.corpus = corpus.resolve()
        self.manifest = read_manifest(self.corpus)
        self.rounds = rounds
        self.seeks = seeks
        self.plays = plays
        self.play_episodes = play_episodes
        self.saves = saves
        self.scrub_episodes = scrub_episodes
        self.scrub_passes = scrub_passes
        self.modes = modes
        self.under_ingest = under_ingest
        self.port = port
        self.seed = seed
        self.headless = headless
        self.endpoint = S3Endpoint.from_env()
        self.run_id = run_id or _run_id(self.manifest["name"]) + "-browser"
        self.run_dir = out_root / self.run_id
        self.work = bench_home() / "datasets" / self.run_id
        self.data_dir = self.work / "data"
        self.keep = keep
        self.server: subprocess.Popen | None = None
        self.probe = self.manifest["name"].startswith("probe-")
        self.base_url = f"http://127.0.0.1:{port}"

    # ------------------------------------------------------------------ setup

    def _prepare(self) -> dict[str, Any]:
        RustFS(self.endpoint).start()
        setup = MeasurementWriter(self.run_dir / "measurements.jsonl", run_id=self.run_id, scenario="setup")
        prefix = f"{self.manifest['revision']}/"
        t0 = time.perf_counter()
        uploaded = upload_shards(self.corpus, self.endpoint, "bench-src", prefix)
        setup.emit("setup.shard_upload_s", time.perf_counter() - t0, "s", bytes=uploaded)
        datasets = {}
        for mode in ("extract", "ref-embed", "ref-uri"):
            name = f"browser_{mode.replace('-', '_')}"
            summary = run_one(
                self.corpus,
                self.data_dir,
                mode,
                name,
                self.work / "setup",
                run_id=self.run_id,
                scenario="setup",
                uri_prefix=f"s3://bench-src/{prefix}",
                instrument=False,
            )
            datasets[mode] = {"id": summary["dataset_id"], "path": summary["dataset_path"], "name": name}
        clips = {}
        delete_prefix(self.endpoint, "bench", f"{self.run_id}/")  # the S3 clips of an earlier run with this id
        for target in ("local", "s3"):
            result = run_candidate(
                self.corpus, target, self.work / "setup", run_id=self.run_id, name=f"browser_clips_{target}"
            )
            clips[target] = result["uri"]
        config = {
            "sources": {
                "jpeg": {"kind": "jpeg", "dataset_dir": datasets["extract"]["path"]},
                "clip-local": {"kind": "clip", "uri": clips["local"]},
                "clip-s3": {"kind": "clip", "uri": clips["s3"]},
                "shard-local": {"kind": "shard-local", "corpus": str(self.corpus)},
                "shard-s3": {"kind": "shard-s3", "corpus": str(self.corpus), "bucket": "bench-src", "prefix": prefix},
                "ref-embed": {"kind": "ref-embed", "dataset_dir": datasets["ref-embed"]["path"]},
            },
            "annotations": datasets["ref-uri"]["path"],
            "cache_control": "no-store",
        }
        (self.work / "server.json").write_text(json.dumps(config, indent=2) + "\n")
        prepared = {"datasets": datasets, "config": config}
        (self.work / "setup.json").write_text(json.dumps(prepared, indent=2) + "\n")
        return prepared

    def prepared(self) -> dict[str, Any]:
        """The setup of an earlier run with this id, kept on disk; prepared now when there is none."""
        if (self.work / "setup.json").is_file() and (self.work / "server.json").is_file():
            RustFS(self.endpoint).start()
            return json.loads((self.work / "setup.json").read_text())
        shutil.rmtree(self.work, ignore_errors=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        return self._prepare()

    def links(self, setup: dict[str, Any]) -> list[str]:
        """The pages to open by hand: the player on every source, and the legacy app, per episode."""
        records, _ = self._records(setup["datasets"]["extract"]["path"])
        lines = []
        for record in records:
            episode = record["episode_index"]
            lines.append(f"episode {episode} ({record['length']} frames)")
            for source in PLAYER_SOURCES:
                lines.append(f"  {source:12} {self.base_url}/bench/player?source={source}&episode={episode}")
            extract = setup["datasets"]["extract"]["id"]
            lines.append(f"  {'legacy app':12} {self.base_url}/#/explorer/{extract}/workspace/{record['id']}")
        return lines

    def annotation(self, sources: tuple[str, ...], episode: int, frames: int | None = None) -> Path:
        """Annotate one camera per source, every frame; then check every camera from every source."""
        from playwright.sync_api import sync_playwright

        from .annotate import annotate, verify

        if len(sources) > len(self.manifest["video_keys"]):
            raise ValueError("one camera per source: at most as many sources as cameras")
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        shutil.rmtree(self.work, ignore_errors=True)
        self._prepare()
        environment = env_module.collect(self.corpus)
        environment["matrix"] = {"kind": "annotation", "sources": list(sources), "episode": episode, "frames": frames}
        (self.run_dir / "env.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n")
        start = next(e["start"] for e in self.manifest["episodes"] if e["episode_index"] == episode)
        probe_keys = self.manifest["video_keys"] if self.probe else None
        fps = float(self.manifest["fps"])
        results: dict[str, Any] = {"annotate": {}, "verify": {}}
        drawn: dict[str, int] = {}
        try:
            self._start_server()
            with sync_playwright() as playwright:
                context = player.launch(playwright, self.work / "profiles" / "annotation", headless=self.headless)
                try:
                    page = context.new_page()
                    page.goto(f"{self.base_url}/bench/player")
                    page.wait_for_function("() => window.__bench !== undefined")
                    for index, source in enumerate(sources):
                        writer = self._writer("annotate", f"player:{source}")
                        done = annotate(
                            page,
                            source,
                            episode,
                            index,
                            writer,
                            fps=fps,
                            frames=frames,
                            probe_keys=probe_keys,
                            probe_start=start,
                        )
                        results["annotate"][source] = done
                        drawn[done["camera"]] = done["frames"]
                    for source in sources:
                        writer = self._writer("annotate-verify", f"player:{source}")
                        results["verify"][source] = verify(
                            page, source, episode, drawn, writer, fps=fps, probe_keys=probe_keys, probe_start=start
                        )
                finally:
                    context.close()
        finally:
            self._stop_server()
        (self.run_dir / "logs" / "annotation.json").write_text(json.dumps(results, indent=2) + "\n")
        if not self.keep:
            shutil.rmtree(self.work, ignore_errors=True)
        return self.run_dir

    def _writer(self, scenario: str, mode: str) -> MeasurementWriter:
        return MeasurementWriter(
            self.run_dir / "measurements.jsonl",
            run_id=self.run_id,
            scenario=scenario,
            mode=mode,
            corpus=self.manifest["name"],
            repeat=0,
            concurrency=1,
        )

    def _start_server(self) -> None:
        self._stop_server()
        log = (self.run_dir / "logs" / "server.log").open("a")
        self.server = subprocess.Popen(
            [
                sys.executable,
                "-m",
                "lerobot_video_bench",
                "server",
                "run",
                "--data-dir",
                str(self.data_dir),
                "--config",
                str(self.work / "server.json"),
                "--port",
                str(self.port),
                "--request-log",
                str(self.run_dir / "server_requests.jsonl"),
            ],
            stdout=log,
            stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            try:
                with urlopen(f"{self.base_url}/bench/api/sources", timeout=2) as response:
                    if response.status == 200:
                        return
            except OSError:
                time.sleep(0.5)
        raise RuntimeError("the benchmark server did not start; see logs/server.log")

    def _stop_server(self) -> None:
        if self.server is not None:
            self.server.terminate()
            self.server.wait(timeout=30)
            self.server = None

    # ------------------------------------------------------------------ sessions

    def _records(self, dataset_path: str) -> tuple[list[dict[str, Any]], list[str]]:
        import lancedb

        db = lancedb.connect(str(Path(dataset_path) / "db"))
        records = db.open_table("records").to_arrow().select(["id", "episode_index", "length"]).to_pylist()
        frames = db.open_table("sequence_frames").search().select(["logical_name"]).limit(10_000_000)
        views = sorted({row["logical_name"] for row in frames.to_arrow().to_pylist()})
        return sorted(records, key=lambda r: r["episode_index"]), views

    def _session(self, mode: str, scenario: str, round_index: int, profile: Path, setup: dict, **overrides) -> None:
        from playwright.sync_api import sync_playwright

        writer = MeasurementWriter(
            self.run_dir / "measurements.jsonl",
            run_id=self.run_id,
            scenario=scenario,
            mode=mode,
            corpus=self.manifest["name"],
            repeat=round_index,
            concurrency=overrides.pop("concurrency", 1),
        )
        options = {
            "seeks": self.seeks,
            "plays": self.plays,
            "play_episodes": self.play_episodes,
            "saves": self.saves,
            "scrub_episodes": self.scrub_episodes,
            "scrub_passes": self.scrub_passes,
            "seed": self.seed + round_index,
            **overrides,
        }
        traces: list[dict[str, Any]] = []
        with sync_playwright() as playwright:
            context = player.launch(playwright, profile, headless=self.headless)
            try:
                if mode == "legacy":
                    legacy.install(context)
                page = context.new_page()
                if mode == "legacy":
                    extract = setup["datasets"]["extract"]
                    records, views = self._records(extract["path"])
                    result = legacy.run_session(
                        page,
                        self.base_url,
                        extract["id"],
                        records,
                        writer,
                        views=views,
                        fps=float(self.manifest["fps"]),
                        traces=traces,
                        **options,
                    )
                else:
                    source = mode.split(":", 1)[1]
                    episodes = [dict(e, fps=self.manifest["fps"]) for e in self.manifest["episodes"]]
                    result = player.run_session(
                        page,
                        self.base_url,
                        source,
                        episodes,
                        writer,
                        video_keys=self.manifest["video_keys"],
                        probe=self.probe,
                        traces=traces,
                        **options,
                    )
                if scenario == "cold":
                    browser_version = context.browser.version if context.browser else None
                    writer.emit("browser.version", 1, "count", version=browser_version)
            finally:
                context.close()
        name = f"{scenario}-{mode.replace(':', '_')}-r{round_index}"
        (self.run_dir / "logs" / f"{name}.json").write_text(json.dumps(result, indent=2, default=str) + "\n")
        if traces:
            write_traces(self.run_dir / "traces" / f"{name}.json.gz", traces)

    def _background_imports(self, k: int, mode: str, data_dir: Path, name: str, import_mode: str) -> list:
        processes = []
        for j in range(k):
            command = [sys.executable, "-m", "lerobot_video_bench", "import", "one", "--corpus", str(self.corpus)]
            command += ["--data-dir", str(data_dir), "--mode", mode, "--name", name if k == 1 else f"{name}_{j}"]
            command += ["--out", str(self.run_dir), "--run-id", self.run_id, "--scenario", "background-import"]
            command += ["--import-mode", import_mode, "--uri-prefix", f"s3://bench-src/{self.manifest['revision']}/"]
            log = (self.run_dir / "logs" / f"background-{name}-{j}.log").open("w")
            processes.append(subprocess.Popen(command, stdout=log, stderr=subprocess.STDOUT))
        return processes

    def run(self) -> Path:
        """Prepare, run every session, and return the run folder."""
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.run_dir / "logs").mkdir(exist_ok=True)
        shutil.rmtree(self.work, ignore_errors=True)
        setup = self._prepare()
        environment = env_module.collect(self.corpus)
        environment["matrix"] = {
            "kind": "browser",
            "rounds": self.rounds,
            "seeks": self.seeks,
            "plays": self.plays,
            "play_episodes": self.play_episodes,
            "saves": self.saves,
            "scrub_episodes": self.scrub_episodes,
            "scrub_passes": self.scrub_passes,
            "modes": list(self.modes),
            "under_ingest": self.under_ingest,
            "seed": self.seed,
            "headless": self.headless,
            "datasets": {mode: entry["id"] for mode, entry in setup["datasets"].items()},
        }
        (self.run_dir / "env.json").write_text(json.dumps(environment, indent=2, sort_keys=True) + "\n")
        corpus_copy = {key: value for key, value in self.manifest.items() if key != "files"}
        (self.run_dir / "corpus.json").write_text(json.dumps(corpus_copy, indent=2, sort_keys=True) + "\n")
        profiles = self.work / "profiles"
        try:
            for round_index in range(self.rounds):
                order = list(self.modes)
                random.Random(self.seed + round_index).shuffle(order)
                for mode in order:
                    profile = profiles / f"{mode.replace(':', '_')}-r{round_index}"
                    shutil.rmtree(profile, ignore_errors=True)
                    self._start_server()
                    self._session(mode, "cold", round_index, profile, setup)
                    self._session(mode, "warm", round_index, profile, setup, saves=0)
                if self.under_ingest:
                    self._under_ingest(round_index, setup, profiles)
        finally:
            self._stop_server()
        if not self.keep:
            shutil.rmtree(self.work, ignore_errors=True)
        return self.run_dir

    def _ingest_loop(self, k: int, data_dir: Path, name: str, import_mode: str, stop: threading.Event) -> list:
        """Keep ``k`` imports running until ``stop`` is set; return the exit codes of every import."""
        codes: list[int] = []
        iteration = 0
        while not stop.is_set():
            target = name if import_mode == "add" else f"{name}_{iteration}"
            processes = self._background_imports(k, "extract", data_dir, target, import_mode)
            codes.extend(process.wait() for process in processes)
            iteration += 1
        return codes

    def _with_ingest(self, k: int, data_dir: Path, name: str, import_mode: str, session) -> None:
        stop = threading.Event()
        result: dict[str, list] = {}
        worker = threading.Thread(
            target=lambda: result.setdefault("codes", self._ingest_loop(k, data_dir, name, import_mode, stop))
        )
        worker.start()
        try:
            time.sleep(1.0)  # let the imports start before the first measurement
            session()
        finally:
            stop.set()
            worker.join()
        writer = MeasurementWriter(
            self.run_dir / "measurements.jsonl", run_id=self.run_id, scenario="background-import"
        )
        codes = result.get("codes", [])
        writer.emit("background.imports", len(codes), "count", import_mode=import_mode, k=k)
        writer.emit("background.failures", sum(1 for code in codes if code != 0), "count", import_mode=import_mode)

    def _under_ingest(self, round_index: int, setup: dict, profiles: Path) -> None:
        """Seeks and playback while imports run elsewhere; saves while imports add to the dataset."""
        for mode in ("legacy", "player:clip-s3"):
            if mode not in self.modes:
                continue
            scratch = self.work / f"ingest-r{round_index}-{mode.replace(':', '_')}"
            profile = profiles / f"ingest-{mode.replace(':', '_')}-r{round_index}"
            self._start_server()
            self._with_ingest(
                self.under_ingest,
                scratch,
                "busy",
                "create",
                lambda mode=mode, profile=profile: self._session(
                    mode, "under-ingest", round_index, profile, setup, saves=0, concurrency=self.under_ingest
                ),
            )
            shutil.rmtree(scratch, ignore_errors=True)
        if "legacy" in self.modes:
            extract = setup["datasets"]["extract"]
            profile = profiles / f"ingest-saves-r{round_index}"
            self._start_server()
            self._with_ingest(
                1,
                self.data_dir,
                extract["name"],
                "add",
                lambda: self._session(
                    "legacy", "saves-under-add", round_index, profile, setup, seeks=0, plays=0, scrub_passes=0
                ),
            )
