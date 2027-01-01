# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import json
import subprocess

import pytest
from lerobot_video_bench.accuracy.verify_import import verify_dataset
from lerobot_video_bench.baseline.matrix import parse_time_output
from lerobot_video_bench.baseline.run_import import run_one, spec_payload
from lerobot_video_bench.measure.jsonl import FIELDS, read_measurements
from lerobot_video_bench.report.summarize import build_summary, render_import_tables

from .conftest import needs_ffmpeg


@needs_ffmpeg
@pytest.mark.parametrize("mode", ["extract", "ref-embed", "ref-uri"])
def test_instrumented_import_measures_and_restores(probe_corpus, tmp_path, mode):
    root, manifest = probe_corpus
    original_run = subprocess.run
    summary = run_one(
        root,
        tmp_path / "data",
        mode,
        f"t_{mode.replace('-', '_')}",
        tmp_path / "run",
        run_id="test",
        uri_prefix="s3://bench-src/test/",
    )
    assert subprocess.run is original_run
    lines = list(read_measurements(tmp_path / "run" / "measurements.jsonl"))
    assert all(set(FIELDS) <= set(line) for line in lines)
    metrics = {line["metric"] for line in lines}
    assert {"import.wall_s", "memory.peak_tree_rss_bytes", "storage.dataset_live_bytes"} <= metrics
    phases = {line["phase"] for line in lines if line["metric"] == "phase.self_wall_s"}
    assert {"lance.add_records", "layout.parse", "plan.analyze"} <= phases
    if mode == "extract":
        assert "decode.ffmpeg" in phases
        assert summary["table_counts"]["sequence_frames"] == 60 * len(manifest["video_keys"])

    result = verify_dataset(tmp_path / "data" / "library" / f"t_{mode.replace('-', '_')}", root, mode)
    assert result["probe"] is True
    if mode == "extract":
        assert result["frames_checked"] == 60 * len(manifest["video_keys"])
        assert result.get("mismatches", 0) == 0 and result.get("unreadable", 0) == 0
        assert result.get("series_mismatches", 0) == 0
    else:
        assert result["videos_checked"] == 3 * len(manifest["video_keys"])
        assert result.get("window_mismatches", 0) == 0


def test_ref_uri_needs_a_prefix():
    with pytest.raises(ValueError):
        spec_payload("ref-uri", "x")
    assert spec_payload("extract", "x")["options"] == {"frames": "extract"}


def test_parse_time_output_reads_macos_and_gnu():
    macos = "        1.30 real         1.00 user         0.34 sys\n   202883072  maximum resident set size\n"
    macos += "           128730312  peak memory footprint\n"
    assert parse_time_output(macos) == {
        "maxrss_bytes": 202883072.0,
        "peak_footprint_bytes": 128730312.0,
        "real_s": 1.3,
    }
    gnu = "\tMaximum resident set size (kbytes): 2048\n\tElapsed (wall clock) time (h:mm:ss or m:ss): 1:02.50\n"
    assert parse_time_output(gnu) == {"maxrss_bytes": 2048 * 1024.0, "real_s": 62.5}


def test_summary_tables(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    lines = []
    for repeat, wall in enumerate([2.0, 3.0, 4.0]):
        base = {"run_id": "r", "scenario": "import", "mode": "extract", "corpus": "c", "repeat": repeat}
        base["concurrency"] = 1
        lines.append({**base, "metric": "import.wall_s", "phase": None, "value": wall, "unit": "s", "labels": {}})
        lines.append({**base, "metric": "phase.self_wall_s", "phase": "decode.ffmpeg", "value": wall / 2, "unit": "s"})
    (run / "measurements.jsonl").write_text("\n".join(json.dumps(line) for line in lines) + "\n")
    entries = build_summary(run)
    wall = next(e for e in entries if e["metric"] == "import.wall_s")
    assert wall["n"] == 3 and wall["median"] == 3.0
    tables = render_import_tables(entries)
    assert "| extract | 3 | 3.00 |" in tables
    assert "`decode.ffmpeg` | 1.500 | 50.0%" in tables
