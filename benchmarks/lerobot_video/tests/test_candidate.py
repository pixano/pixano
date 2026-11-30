# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import io
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen

import numpy as np
import pytest
from lerobot_video_bench.accuracy.barcode import decode
from lerobot_video_bench.candidate import blobstore
from lerobot_video_bench.candidate.clips import cut, poster, shard_info
from lerobot_video_bench.candidate.ingest import run_candidate
from lerobot_video_bench.corpus.media import framemd5, framemd5_uncached
from lerobot_video_bench.measure.jsonl import read_measurements
from lerobot_video_bench.s3.rustfs import RustFS, S3Endpoint, delete_prefix
from lerobot_video_bench.s3.traffic import CountingProxy, totals
from PIL import Image

from .conftest import needs_ffmpeg


SHARD = "videos/observation.images.cam_high/chunk-000/file-000.mp4"


def _frames(tmp_path, data: bytes) -> list[str]:
    path = tmp_path / "clip.mp4"
    path.write_bytes(data)
    return framemd5_uncached(path)


@needs_ffmpeg
def test_keyframe_window_cut_is_exact_at_an_odd_start(probe_corpus, tmp_path):
    root, _ = probe_corpus
    info = shard_info(root / SHARD)
    clip = cut(root / SHARD, 21, 41, info)
    assert (clip.k0, clip.offset_frames) == (20, 1)
    assert clip.layout["faststart"] and not clip.layout["edit_list_skips"]
    assert _frames(tmp_path, clip.data)[clip.offset_frames :] == framemd5(root / SHARD)[21:41]


@needs_ffmpeg
def test_editlist_cut_hides_the_preroll(probe_corpus, tmp_path):
    root, _ = probe_corpus
    clip = cut(root / SHARD, 21, 41, shard_info(root / SHARD), strategy="editlist")
    assert clip.layout["edit_list_skips"]
    assert _frames(tmp_path, clip.data) == framemd5(root / SHARD)[21:41]


@needs_ffmpeg
def test_poster_shows_the_first_frame(probe_corpus):
    root, manifest = probe_corpus
    image = np.asarray(Image.open(io.BytesIO(poster(root / SHARD, 21, shard_info(root / SHARD)))).convert("L"))
    assert image.shape[1] == 256
    assert decode(image) == (21, manifest["video_keys"].index("observation.images.cam_high"))


@needs_ffmpeg
def test_local_candidate_import_is_exact(probe_corpus, tmp_path):
    root, manifest = probe_corpus
    summary = run_candidate(root, "local", tmp_path / "run", run_id="test", name="clips", parallel=2, verify=True)
    cameras = len(manifest["video_keys"])
    assert summary["rows"] == 3 * cameras
    assert summary["accuracy"] == {"clips_checked": 3 * cameras, "clip_mismatches": 0, "issues": []}
    dataset = blobstore.open_dataset(summary["uri"])
    table = dataset.to_table(columns=["id", "offset_frames", "num_frames", "clip_bytes"]).to_pylist()
    assert sorted(row["num_frames"] for row in table)[:cameras] == [19] * cameras
    first = dataset.take_blobs("clip", indices=[0])[0].readall()
    assert blobstore.read_range(dataset, 0, 10, 100) == first[10:110]
    metrics = {line["metric"] for line in read_measurements(tmp_path / "run" / "measurements.jsonl")}
    assert {"import.wall_s", "storage.amplification_x", "accuracy.clip_mismatches"} <= metrics


class _Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    body = bytes(range(256)) * 40

    def log_message(self, *args):
        return

    def do_GET(self):
        start, _, end = self.headers.get("Range", "bytes=0-").removeprefix("bytes=").partition("-")
        data = self.body[int(start) : int(end) + 1 if end else None]
        self.send_response(206 if self.headers.get("Range") else 200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_PUT(self):
        received = self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.send_header("Content-Length", "0")
        self.send_header("X-Host-Seen", self.headers["Host"])
        self.send_header("X-Received", str(len(received)))
        self.end_headers()


def test_counting_proxy_forwards_and_counts():
    upstream = ThreadingHTTPServer(("127.0.0.1", 0), _Upstream)
    threading.Thread(target=upstream.serve_forever, daemon=True).start()
    try:
        with CountingProxy(f"http://127.0.0.1:{upstream.server_address[1]}") as proxy:
            with urlopen(Request(proxy.url + "/b/key", headers={"Range": "bytes=10-109"})) as response:
                assert response.status == 206 and response.read() == _Upstream.body[10:110]
            with urlopen(Request(proxy.url + "/b/key", data=b"x" * 500, method="PUT")) as response:
                assert response.headers["X-Received"] == "500"
                assert response.headers["X-Host-Seen"] == proxy.url.removeprefix("http://")
            result = totals(proxy.take())
    finally:
        upstream.shutdown()
    assert result["requests"] == 2 and result["ranged_gets"] == 1
    assert result["get_bytes_out"] == 100 and result["put_bytes_in"] == 500


@needs_ffmpeg
def test_s3_candidate_import(probe_corpus, tmp_path):
    endpoint = S3Endpoint.from_env()
    if not RustFS(endpoint).healthy():
        pytest.skip("no S3 server at PIXANO_BENCH_S3_URL (start one with `s3 serve`)")
    root, _ = probe_corpus
    name = f"clips-{uuid.uuid4().hex[:8]}"
    try:
        summary = run_candidate(root, "s3", tmp_path / "run", run_id="pytest", name=name, verify=True)
    finally:
        delete_prefix(endpoint, "bench", f"pytest/{name}")
    assert summary["accuracy"]["clip_mismatches"] == 0
