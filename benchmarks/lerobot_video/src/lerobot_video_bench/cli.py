# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Command line of the benchmark: ``python -m lerobot_video_bench <command>``.

Typical session (see the README):

    corpus derive --source /path/to/recording --out ~/pixano-bench.noindex/corpora/bimanual-x1
    corpus probe
    import matrix --corpus ~/pixano-bench.noindex/corpora/bimanual-x1 --concurrency 1,2,4
    report summarize runs/<run-id>
"""

import argparse
import json
import sys
from pathlib import Path

from .paths import bench_home


def _ints(text: str) -> list[int]:
    return [int(part) for part in text.split(",") if part.strip()]


def _words(text: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in text.split(",") if part.strip())


def _corpus_derive(args: argparse.Namespace) -> int:
    from .corpus.derive import DeriveParams, derive, validate

    params = DeriveParams(boundaries=_ints(args.boundaries), replicas=args.replicas, name=args.name)
    manifest = derive(args.source, args.out, params, verify_source=not args.no_verify_source, overwrite=args.overwrite)
    checked = validate(args.out, manifest)
    print(json.dumps({"name": manifest["name"], "revision": manifest["revision"], **checked}, indent=2))
    return 0


def _corpus_probe(args: argparse.Namespace) -> int:
    from .corpus.derive import validate
    from .corpus.probe import make_probe_corpus

    boundaries = _ints(args.boundaries) if args.boundaries else None
    out, manifest = make_probe_corpus(
        args.root, frames=args.frames, boundaries=boundaries, replicas=args.replicas, overwrite=True, codec=args.codec
    )
    print(json.dumps({"path": str(out), "name": manifest["name"], **validate(out, manifest)}, indent=2))
    return 0


def _corpus_transcode(args: argparse.Namespace) -> int:
    from .corpus.transcode import transcode

    record = transcode(
        args.source, args.out, args.codec, overwrite=args.overwrite, gop=args.gop, crf=args.crf, preset=args.preset
    )
    print(json.dumps(record, indent=2))
    return 0


def _corpus_verify(args: argparse.Namespace) -> int:
    from .corpus.manifest import verify

    differences = verify(args.corpus)
    print(json.dumps({"corpus": str(args.corpus), "differences": differences}, indent=2))
    return 1 if differences else 0


def _env(args: argparse.Namespace) -> int:
    from .env import collect

    print(json.dumps(collect(args.corpus, args.source), indent=2, sort_keys=True, default=str))
    return 0


def _import_one(args: argparse.Namespace) -> int:
    from .baseline.run_import import run_one

    summary = run_one(
        args.corpus,
        args.data_dir,
        args.mode,
        args.name,
        args.out,
        run_id=args.run_id,
        repeat=args.repeat,
        concurrency=args.concurrency,
        scenario=args.scenario,
        uri_prefix=args.uri_prefix,
        episodes=args.episodes,
        instrument=not args.no_instrument,
        import_mode=args.import_mode,
    )
    print(json.dumps(summary, indent=2, default=str))
    return 0


def _import_matrix(args: argparse.Namespace) -> int:
    from .baseline.matrix import Matrix
    from .report.summarize import write_summary

    matrix = Matrix(
        args.corpus,
        args.out_root,
        modes=_words(args.modes),
        repeats=args.repeats,
        warmup=args.warmup,
        concurrency=tuple(_ints(args.concurrency)),
        seed=args.seed,
        uri_prefix=args.uri_prefix,
        control=not args.no_control,
        verify=not args.no_verify,
        keep=args.keep,
        run_id=args.run_id,
    )
    run_dir = matrix.run()
    _, summary = write_summary(run_dir)
    print(summary.read_text())
    print(f"Run folder: {run_dir}")
    return 0


def _accuracy_import(args: argparse.Namespace) -> int:
    from .accuracy.verify_import import verify_dataset

    result = verify_dataset(args.dataset, args.corpus, args.mode)
    print(json.dumps(result, indent=2))
    return 1 if result.get("mismatches") or result.get("unreadable") else 0


def _candidate_one(args: argparse.Namespace) -> int:
    from .candidate.matrix import candidate_one

    print(json.dumps(candidate_one(args), indent=2, default=str))
    return 0


def _candidate_matrix(args: argparse.Namespace) -> int:
    from .candidate.matrix import CandidateMatrix
    from .report.summarize import write_summary

    matrix = CandidateMatrix(
        args.corpus,
        args.out_root,
        targets=_words(args.targets),
        parallel=tuple(_ints(args.parallel)),
        concurrency=tuple(_ints(args.concurrency)),
        repeats=args.repeats,
        warmup=args.warmup,
        seed=args.seed,
        keep=args.keep,
        run_id=args.run_id,
        run_checks=not args.no_checks,
    )
    run_dir = matrix.run()
    _, summary = write_summary(run_dir)
    print(summary.read_text())
    print(f"Run folder: {run_dir}")
    return 0


def _s3_serve(args: argparse.Namespace) -> int:
    import signal

    from .s3.rustfs import RustFS

    server = RustFS().start()
    print(f"RustFS {server.version()} at {server.endpoint.url}, data in {server.volume}")
    if server.process is None:
        print("A server was already running; leaving it alone.")
        return 0
    signal.signal(signal.SIGTERM, lambda *_: server.stop())
    try:
        server.process.wait()
    except KeyboardInterrupt:
        server.stop()
    return 0


def _server_run(args: argparse.Namespace) -> int:
    from .server.app import serve_forever

    config = json.loads(args.config.read_text()) if args.config else {}
    serve_forever(args.data_dir, config, args.port, args.request_log)
    return 0


def _browser_matrix(args: argparse.Namespace) -> int:
    from .browser.matrix import PLAYER_SOURCES, BrowserMatrix
    from .report.summarize import write_summary

    modes = _words(args.modes) if args.modes else ("legacy", *(f"player:{s}" for s in PLAYER_SOURCES))
    matrix = BrowserMatrix(
        args.corpus,
        args.out_root,
        rounds=args.rounds,
        seeks=args.seeks,
        plays=args.plays,
        play_episodes=args.play_episodes,
        saves=args.saves,
        scrub_episodes=args.scrub_episodes,
        scrub_passes=args.scrub_passes,
        modes=modes,
        under_ingest=args.under_ingest,
        port=args.port,
        seed=args.seed,
        headless=args.headless,
        run_id=args.run_id,
        keep=args.keep,
    )
    run_dir = matrix.run()
    _, summary = write_summary(run_dir)
    print(summary.read_text())
    print(f"Run folder: {run_dir}")
    return 0


def _browser_annotate(args: argparse.Namespace) -> int:
    from .browser.matrix import BrowserMatrix
    from .report.summarize import write_summary

    matrix = BrowserMatrix(
        args.corpus, args.out_root, port=args.port, headless=args.headless, run_id=args.run_id, keep=args.keep
    )
    run_dir = matrix.annotation(_words(args.sources), args.episode, args.frames)
    _, summary = write_summary(run_dir)
    print(summary.read_text())
    print(f"Run folder: {run_dir}")
    return 0


def _demo(args: argparse.Namespace) -> int:
    from .browser.matrix import BrowserMatrix
    from .server.app import serve_forever

    name = read_manifest_name(args.corpus)
    matrix = BrowserMatrix(args.corpus, args.out_root, port=args.port, run_id=f"demo-{name}", keep=True)
    setup = matrix.prepared()
    print("Open in Google Chrome (the server runs until Ctrl-C):\n")
    print("\n".join(matrix.links(setup)))
    print("\nBoxes drawn in the player are saved on the reference-mode dataset (ref-uri), whatever the source.")
    config = json.loads((matrix.work / "server.json").read_text())
    serve_forever(matrix.data_dir, config, args.port)
    return 0


def read_manifest_name(corpus: Path) -> str:
    """The corpus name, without its revision."""
    from .corpus.manifest import read_manifest

    return str(read_manifest(corpus)["name"]).split("@")[0]


def _report_summarize(args: argparse.Namespace) -> int:
    from .report.summarize import write_summary

    _, summary = write_summary(args.run)
    print(summary.read_text())
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser of every command."""
    home = bench_home()
    parser = argparse.ArgumentParser(prog="lerobot_video_bench", description=(__doc__ or "").split("\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)

    corpus = commands.add_parser("corpus", help="Build and check corpora.").add_subparsers(
        dest="action", required=True
    )
    derive = corpus.add_parser("derive", help="Cut a one-episode recording into episodes that share shards.")
    derive.add_argument("--source", type=Path, required=True)
    derive.add_argument("--out", type=Path, required=True)
    derive.add_argument("--boundaries", default="0,300,613,912,1242,1559,1879")
    derive.add_argument("--replicas", type=int, default=1)
    derive.add_argument("--name", default="")
    derive.add_argument("--no-verify-source", action="store_true")
    derive.add_argument("--overwrite", action="store_true")
    derive.set_defaults(func=_corpus_derive)
    probe = corpus.add_parser("probe", help="Write the barcoded probe corpus.")
    probe.add_argument("--root", type=Path, default=home / "corpora")
    probe.add_argument("--frames", type=int, default=600)
    probe.add_argument("--boundaries", default="")
    probe.add_argument("--replicas", type=int, default=1)
    probe.add_argument("--codec", choices=("h264", "av1"), default="h264")
    probe.set_defaults(func=_corpus_probe)
    transcode = corpus.add_parser("transcode", help="Re-encode a one-episode recording with another codec.")
    transcode.add_argument("--source", type=Path, required=True)
    transcode.add_argument("--out", type=Path, required=True)
    transcode.add_argument("--codec", choices=("h264", "av1"), default="av1")
    transcode.add_argument("--gop", type=int)
    transcode.add_argument("--crf", type=int)
    transcode.add_argument("--preset", type=int)
    transcode.add_argument("--overwrite", action="store_true")
    transcode.set_defaults(func=_corpus_transcode)
    check = corpus.add_parser("verify", help="Compare a corpus with its manifest.")
    check.add_argument("corpus", type=Path)
    check.set_defaults(func=_corpus_verify)

    env = commands.add_parser("env", help="Print the environment a run would record.")
    env.add_argument("--corpus", type=Path)
    env.add_argument("--source", type=Path)
    env.set_defaults(func=_env)

    imports = commands.add_parser("import", help="Measure imports.").add_subparsers(dest="action", required=True)
    one = imports.add_parser("one", help="One instrumented import (used by the matrix).")
    one.add_argument("--corpus", type=Path, required=True)
    one.add_argument("--data-dir", type=Path, required=True)
    one.add_argument("--mode", required=True)
    one.add_argument("--name", required=True)
    one.add_argument("--out", type=Path, required=True)
    one.add_argument("--run-id", default="adhoc")
    one.add_argument("--scenario", default="import")
    one.add_argument("--repeat", type=int, default=0)
    one.add_argument("--concurrency", type=int, default=1)
    one.add_argument("--uri-prefix")
    one.add_argument("--episodes")
    one.add_argument("--no-instrument", action="store_true")
    one.add_argument("--import-mode", choices=("create", "add"), default="create")
    one.set_defaults(func=_import_one)
    matrix = imports.add_parser("matrix", help="Repeat every mode, alone and in parallel.")
    matrix.add_argument("--corpus", type=Path, required=True)
    matrix.add_argument("--out-root", type=Path, default=home / "runs")
    matrix.add_argument("--modes", default="extract,ref-embed,ref-uri")
    matrix.add_argument("--repeats", type=int, default=5)
    matrix.add_argument("--warmup", type=int, default=1)
    matrix.add_argument("--concurrency", default="1")
    matrix.add_argument("--seed", type=int, default=0)
    matrix.add_argument("--uri-prefix")
    matrix.add_argument("--run-id")
    matrix.add_argument("--no-control", action="store_true")
    matrix.add_argument("--no-verify", action="store_true")
    matrix.add_argument("--keep", action="store_true")
    matrix.set_defaults(func=_import_matrix)

    accuracy = commands.add_parser("accuracy", help="Check imported frames.").add_subparsers(
        dest="action", required=True
    )
    imported = accuracy.add_parser("import", help="Check an imported dataset against its corpus.")
    imported.add_argument("--dataset", type=Path, required=True)
    imported.add_argument("--corpus", type=Path, required=True)
    imported.add_argument("--mode", required=True)
    imported.set_defaults(func=_accuracy_import)

    candidate = commands.add_parser("candidate", help="Measure the Blob v2 clip prototype.").add_subparsers(
        dest="action", required=True
    )
    single = candidate.add_parser("one", help="One candidate import (used by the matrix).")
    single.add_argument("--corpus", type=Path, required=True)
    single.add_argument("--target", choices=("local", "s3"), required=True)
    single.add_argument("--name", required=True)
    single.add_argument("--out", type=Path, required=True)
    single.add_argument("--run-id", default="adhoc")
    single.add_argument("--scenario", default="candidate")
    single.add_argument("--repeat", type=int, default=0)
    single.add_argument("--concurrency", type=int, default=1)
    single.add_argument("--parallel", type=int, default=4)
    single.add_argument("--strategy", choices=("keyframe-window", "editlist"), default="keyframe-window")
    single.add_argument("--verify", action="store_true")
    single.set_defaults(func=_candidate_one)
    many = candidate.add_parser("matrix", help="Repeat the candidate import to local disk and to S3.")
    many.add_argument("--corpus", type=Path, required=True)
    many.add_argument("--out-root", type=Path, default=home / "runs")
    many.add_argument("--targets", default="local,s3")
    many.add_argument("--parallel", default="1,4")
    many.add_argument("--concurrency", default="1")
    many.add_argument("--repeats", type=int, default=5)
    many.add_argument("--warmup", type=int, default=1)
    many.add_argument("--seed", type=int, default=0)
    many.add_argument("--run-id")
    many.add_argument("--keep", action="store_true")
    many.add_argument("--no-checks", action="store_true")
    many.set_defaults(func=_candidate_matrix)

    s3 = commands.add_parser("s3", help="The local S3 server.").add_subparsers(dest="action", required=True)
    serve = s3.add_parser("serve", help="Download, verify and run RustFS until interrupted.")
    serve.set_defaults(func=_s3_serve)

    server = commands.add_parser("server", help="The product's app with the benchmark's routes.").add_subparsers(
        dest="action", required=True
    )
    run = server.add_parser("run", help="Serve a data directory, its legacy app, the media routes and the player.")
    run.add_argument("--data-dir", type=Path, required=True)
    run.add_argument("--config", type=Path, help="JSON: {sources: {key: {kind, ...}}, cache_control}")
    run.add_argument("--port", type=int, default=7600)
    run.add_argument("--request-log", type=Path)
    run.set_defaults(func=_server_run)

    browser = commands.add_parser("browser", help="Measure playback, seeks and saves in Chrome.").add_subparsers(
        dest="action", required=True
    )
    sessions = browser.add_parser("matrix", help="Every representation, cold and warm, alone and under ingest.")
    sessions.add_argument("--corpus", type=Path, required=True)
    sessions.add_argument("--out-root", type=Path, default=home / "runs")
    sessions.add_argument("--rounds", type=int, default=3)
    sessions.add_argument("--seeks", type=int, default=200)
    sessions.add_argument("--plays", type=int, default=2)
    sessions.add_argument("--play-episodes", type=int, default=2)
    sessions.add_argument("--saves", type=int, default=20)
    sessions.add_argument("--scrub-episodes", type=int, default=2, help="episodes scrubbed per session")
    sessions.add_argument("--scrub-passes", type=int, default=2, help="passes of every motion per episode")
    sessions.add_argument("--modes", default="", help="legacy,player:clip-local,... (default: all)")
    sessions.add_argument("--under-ingest", type=int, default=2, help="K background imports (0: skip)")
    sessions.add_argument("--port", type=int, default=7600)
    sessions.add_argument("--seed", type=int, default=0)
    sessions.add_argument("--headless", action="store_true")
    sessions.add_argument("--run-id")
    sessions.add_argument("--keep", action="store_true")
    sessions.set_defaults(func=_browser_matrix)
    marks = browser.add_parser("annotate", help="Draw a box on every frame, save, reload, check each frame.")
    marks.add_argument("--corpus", type=Path, required=True)
    marks.add_argument("--out-root", type=Path, default=home / "runs")
    marks.add_argument("--sources", default="clip-local,jpeg,clip-s3", help="one camera each, at most 4")
    marks.add_argument("--episode", type=int, default=2, help="default: an episode that starts between keyframes")
    marks.add_argument("--frames", type=int, help="frames to annotate (default: all)")
    marks.add_argument("--port", type=int, default=7600)
    marks.add_argument("--headless", action="store_true")
    marks.add_argument("--run-id")
    marks.add_argument("--keep", action="store_true")
    marks.set_defaults(func=_browser_annotate)

    demo = commands.add_parser("demo", help="Prepare a corpus once and serve it, to scrub and annotate by hand.")
    demo.add_argument("--corpus", type=Path, required=True)
    demo.add_argument("--out-root", type=Path, default=home / "runs")
    demo.add_argument("--port", type=int, default=7600)
    demo.set_defaults(func=_demo)

    report = commands.add_parser("report", help="Summarize runs.").add_subparsers(dest="action", required=True)
    summary = report.add_parser("summarize", help="Write summary.json and summary.md of a run.")
    summary.add_argument("run", type=Path)
    summary.set_defaults(func=_report_summarize)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command given on the command line."""
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    return int(args.func(args) or 0)
