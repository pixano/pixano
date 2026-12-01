# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from lerobot_video_bench.baseline.run_import import run_one
from lerobot_video_bench.candidate.ingest import run_candidate
from lerobot_video_bench.server.app import _parse_range, annotation_targets, build_app

from .conftest import needs_ffmpeg


@pytest.mark.parametrize(
    "header,size,expected",
    [
        (None, 100, None),
        ("bytes=0-9", 100, (0, 9)),
        ("bytes=90-", 100, (90, 99)),
        ("bytes=-10", 100, (90, 99)),
        ("bytes=50-500", 100, (50, 99)),
    ],
)
def test_parse_range(header, size, expected):
    assert _parse_range(header, size) == expected


@pytest.mark.parametrize("header", ["bytes=100-", "bytes=20-10", "bytes=-", "items=0-1", "bytes=0-1,5-6"])
def test_parse_range_rejects(header):
    with pytest.raises(ValueError):
        _parse_range(header, 100)


@pytest.fixture(scope="module")
def served(probe_corpus, tmp_path_factory):
    root, manifest = probe_corpus
    work = tmp_path_factory.mktemp("served")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PIXANO_BENCH_HOME", str(work / "home"))
        yield _serve(root, manifest, work)


def _serve(root, manifest, work):
    data = work / "data"
    datasets = {}
    for mode in ("extract", "ref-embed", "ref-uri"):
        summary = run_one(
            root, data, mode, f"s_{mode.replace('-', '_')}", work / "run", run_id="t", uri_prefix="s3://b/p/"
        )
        datasets[mode] = summary
    clips = run_candidate(root, "local", work / "run", run_id="t-server", name="clips", parallel=2)
    config = {
        "sources": {
            "clip-local": {"kind": "clip", "uri": clips["uri"]},
            "shard-local": {"kind": "shard-local", "corpus": str(root)},
            "ref-embed": {"kind": "ref-embed", "dataset_dir": datasets["ref-embed"]["dataset_path"]},
            "jpeg": {"kind": "jpeg", "dataset_dir": datasets["extract"]["dataset_path"]},
        },
        "annotations": datasets["ref-uri"]["dataset_path"],
    }
    app = build_app(data, config, request_log=work / "requests.jsonl")
    return TestClient(app), root, manifest, datasets, work


@needs_ffmpeg
def test_media_routes_serve_exact_ranges(served):
    client, root, manifest, _, work = served
    shard = root / "videos/observation.images.cam_high/chunk-000/file-000.mp4"
    data = shard.read_bytes()
    full = client.get("/bench/media/shard-local/0:observation.images.cam_high")
    assert full.status_code == 200 and full.content == data
    part = client.get("/bench/media/shard-local/0:observation.images.cam_high", headers={"Range": "bytes=100-1099"})
    assert part.status_code == 206 and part.content == data[100:1100]
    assert part.headers["content-range"] == f"bytes 100-1099/{len(data)}"
    assert part.headers["content-type"] == "video/mp4"
    assert "content-encoding" not in part.headers
    embedded = client.get("/bench/api/sources/ref-embed/episodes").json()[1]["cameras"][0]
    ranged = client.get(embedded["url"], headers={"Range": "bytes=10-19"})
    assert ranged.status_code == 206 and ranged.content == data[10:20]
    assert client.get(embedded["url"], headers={"Range": f"bytes={len(data)}-"}).status_code == 416
    assert (work / "requests.jsonl").read_text().count("/bench/media/") >= 3


@needs_ffmpeg
def test_clip_source_lists_windows_and_serves_bytes(served):
    client, _, manifest, _, _ = served
    episodes = client.get("/bench/api/sources/clip-local/episodes").json()
    assert [e["episode_index"] for e in episodes] == [e["episode_index"] for e in manifest["episodes"]]
    camera = next(c for c in episodes[2]["cameras"] if c["camera"] == "cam_high")
    assert camera["num_frames"] == 19 and abs(camera["from"] - 1 / 30) < 1e-9
    head = client.get(camera["url"], headers={"Range": "bytes=0-15"})
    assert head.status_code == 206 and head.content[4:8] == b"ftyp"


@needs_ffmpeg
def test_annotation_targets_and_legacy_page(served):
    client, _, manifest, datasets, _ = served
    targets = annotation_targets(Path(datasets["ref-uri"]["dataset_path"]))
    assert targets["dataset_id"] == datasets["ref-uri"]["dataset_id"]
    assert set(targets["episodes"]["0"]["views"]) == {k.rsplit(".", 1)[-1] for k in manifest["video_keys"]}
    assert client.get("/bench/api/annotation-targets").json() == targets
    assert client.get("/bench/player").status_code == 200
    redirect = client.get("/explorer/x", follow_redirects=False)
    assert redirect.status_code == 307 and redirect.headers["location"].endswith("/#/explorer/x")


@needs_ffmpeg
def test_jpeg_source_lists_records_the_product_route_serves(served):
    client, _, manifest, datasets, _ = served
    episodes = client.get("/bench/api/sources/jpeg/episodes").json()
    assert [e["episode_index"] for e in episodes] == [e["episode_index"] for e in manifest["episodes"]]
    lengths = {e["episode_index"]: e["length"] for e in manifest["episodes"]}
    camera = episodes[2]["cameras"][0]
    assert camera["num_frames"] == lengths[episodes[2]["episode_index"]]
    jpeg = camera["jpeg"]
    assert jpeg["dataset_id"] == datasets["extract"]["dataset_id"]
    batch = client.get(
        f"/datasets/{jpeg['dataset_id']}/records/{jpeg['record_id']}/sframes/batch",
        params={"view_name": jpeg["view"], "start_frame": 0, "batch_size": 3},
    )
    assert batch.status_code == 200 and batch.headers["x-total-frames"] == "3"
    assert batch.content.count(b"X-Frame-Index:") == 3 and b"\xff\xd8" in batch.content
    assert client.get(f"/bench/media/jpeg/{camera['item']}").status_code == 404
    # The same camera names in every source: boxes drawn through one show through the others.
    clips = client.get("/bench/api/sources/clip-local/episodes").json()
    assert {c["camera"] for c in episodes[0]["cameras"]} == {c["camera"] for c in clips[0]["cameras"]}
    targets = client.get("/bench/api/annotation-targets").json()
    assert set(targets["episodes"]["0"]["views"]) == {c["camera"] for c in clips[0]["cameras"]}
