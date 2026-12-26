# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import shutil
import subprocess

import pyarrow.parquet as pq
import pytest
from lerobot_video_bench.accuracy.barcode import decode
from lerobot_video_bench.corpus.derive import DeriveParams, derive, validate
from lerobot_video_bench.corpus.manifest import verify
from lerobot_video_bench.corpus.media import iter_gray_frames, keyframes, window_bytes
from lerobot_video_bench.corpus.mp4 import layout

from .conftest import PROBE_BOUNDARIES, PROBE_FRAMES, needs_ffmpeg


pytestmark = needs_ffmpeg


def test_probe_corpus_has_the_recorder_layout(probe_corpus):
    root, manifest = probe_corpus
    assert manifest["name"].startswith("probe-v3-3x1@")
    assert [e["start"] for e in manifest["episodes"]] == PROBE_BOUNDARIES[:-1]
    assert [e["starts_on_keyframe"] for e in manifest["episodes"]] == [True, True, False]
    codec = manifest["codecs"]["observation.images.cam_high"]
    assert codec["codec"] == "h264" and codec["gop_max"] == 2 and codec["has_b_frames"] == 0
    shard = root / "videos/observation.images.cam_high/chunk-000/file-000.mp4"
    assert layout(shard)["faststart"] and not layout(shard)["edit_list_skips"]
    assert keyframes(shard) == list(range(0, PROBE_FRAMES, 2))
    per_episode = [e["window_bytes"]["observation.images.cam_high"] for e in manifest["episodes"]]
    assert window_bytes(shard, 0, PROBE_FRAMES) == sum(per_episode)
    assert validate(root, manifest) == {"episodes": 3, "records": 3}


def test_probe_frames_carry_their_index(probe_corpus):
    root, manifest = probe_corpus
    camera = manifest["video_keys"].index("observation.images.cam_low")
    shard = root / "videos/observation.images.cam_low/chunk-000/file-000.mp4"
    decoded = [decode(frame) for frame in iter_gray_frames(shard, 320, 240)]
    assert decoded == [(index, camera) for index in range(PROBE_FRAMES)]


def test_data_rows_are_episode_relative(probe_corpus):
    root, _ = probe_corpus
    data = pq.read_table(root / "data/chunk-000/file-000.parquet").to_pylist()
    second = [row for row in data if row["episode_index"] == 1]
    assert [row["frame_index"] for row in second] == list(range(21))
    assert second[0]["index"] == 20
    assert abs(second[3]["timestamp"] - 3 / 30) < 1e-6


def test_derivation_is_deterministic_and_scales(probe_corpus, tmp_path):
    root, manifest = probe_corpus
    source = root.parent / "probe-source"
    params = DeriveParams(boundaries=PROBE_BOUNDARIES, name="probe")
    again = derive(source, tmp_path / "again", params, verify_source=False)
    assert again["revision"] == manifest["revision"]
    doubled = derive(source, tmp_path / "x2", DeriveParams(PROBE_BOUNDARIES, replicas=2), verify_source=False)
    assert len(doubled["episodes"]) == 6
    assert (tmp_path / "x2/videos/observation.images.cam_high/chunk-000/file-001.mp4").is_file()
    assert validate(tmp_path / "x2", doubled)["episodes"] == 6


def test_verify_detects_a_changed_file(probe_corpus, tmp_path):
    root, _ = probe_corpus
    copy = tmp_path / "copy"
    shutil.copytree(root, copy)
    assert verify(copy) == []
    (copy / "meta/stats.json").write_text("{}\n\n")
    assert verify(copy) == ["meta/stats.json"]


def test_derive_rejects_bad_boundaries(probe_corpus, tmp_path):
    source = probe_corpus[0].parent / "probe-source"
    with pytest.raises(ValueError):
        derive(source, tmp_path / "bad", DeriveParams([0, 30, 30, 60]), verify_source=False)
    with pytest.raises(ValueError):
        derive(source, tmp_path / "bad", DeriveParams([0, 30, 59]), verify_source=False)


def test_edit_list_is_detected(probe_corpus, tmp_path):
    root, _ = probe_corpus
    shard = root / "videos/observation.images.cam_high/chunk-000/file-000.mp4"
    clip = tmp_path / "clip.mp4"
    command = ["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{21 / 30:.6f}", "-i", str(shard)]
    subprocess.run([*command, "-c", "copy", "-movflags", "+faststart", str(clip)], check=True)
    assert layout(clip)["edit_list_skips"]
    plain = tmp_path / "plain.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-i", str(shard), "-c", "copy", str(plain)], check=True)
    assert not layout(plain)["faststart"]
