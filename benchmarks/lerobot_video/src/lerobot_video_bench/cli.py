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
        args.root, frames=args.frames, boundaries=boundaries, replicas=args.replicas, overwrite=True
    )
    print(json.dumps({"path": str(out), "name": manifest["name"], **validate(out, manifest)}, indent=2))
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
    probe.set_defaults(func=_corpus_probe)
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

    report = commands.add_parser("report", help="Summarize runs.").add_subparsers(dest="action", required=True)
    summary = report.add_parser("summarize", help="Write summary.json and summary.md of a run.")
    summary.add_argument("run", type=Path)
    summary.set_defaults(func=_report_summarize)
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run the command given on the command line."""
    args = build_parser().parse_args(argv if argv is not None else sys.argv[1:])
    return int(args.func(args) or 0)
