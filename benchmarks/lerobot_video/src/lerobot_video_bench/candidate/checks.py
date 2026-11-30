# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Check the promises of Blob v2 that DATA-22 relies on, on the candidate's table.

1. **A metadata scan reads no media.** Scanning every column but the clip should fetch a few
   kilobytes from S3, not the clips (ARCH-12).
2. **A byte range costs about its size.** Reading a random range of a clip should fetch about
   that many bytes from S3, in few requests: the read amplification of a seek.
3. **A compaction does not rewrite media.** After small appends, compacting the table should not
   copy the clips. Checked with the Lance that Pixano bundles (2.0) and with a recent one, in a
   separate process, because a recent pylance cannot be installed next to Pixano's lancedb.

On S3 the bytes are counted by the proxy of :mod:`..s3.traffic`.
"""

import json
import random
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ..measure.jsonl import MeasurementWriter
from ..measure.stats import summarize
from ..measure.storage import added_bytes, file_sizes
from ..s3.rustfs import S3Endpoint
from ..s3.traffic import CountingProxy, totals
from . import blobstore


RECENT_PYLANCE = "15.0.0"
_SIZES = (64 * 1024, 512 * 1024, 2 * 1024 * 1024)


def metadata_scan(uri: str, endpoint: S3Endpoint, writer: MeasurementWriter) -> dict[str, Any]:
    """Scan every column but the clip through the counting proxy."""
    with CountingProxy(endpoint.url) as proxy:
        options = endpoint.with_url(proxy.url).storage_options()
        dataset = blobstore.open_dataset(uri, options)
        proxy.take()
        t0 = time.perf_counter()
        table = dataset.to_table(columns=[c for c in blobstore.METADATA_COLUMNS if c != "preview"])
        seconds = time.perf_counter() - t0
        traffic = totals(proxy.take())
        clip_bytes = int(sum(table.column("clip_bytes").to_pylist()))
    writer.emit("check.metadata_scan_s", seconds, "s")
    writer.emit("check.metadata_scan_s3_bytes", traffic["bytes_out"], "B", requests=traffic["requests"])
    writer.emit("check.metadata_scan_clip_bytes_in_table", clip_bytes, "B")
    return {"seconds": seconds, "s3": traffic, "rows": table.num_rows, "clip_bytes_in_table": clip_bytes}


def range_reads(
    uri: str, endpoint: S3Endpoint | None, writer: MeasurementWriter, *, reads: int = 200, seed: int = 0
) -> dict[str, Any]:
    """Read random ranges of random clips; measure latency, and S3 bytes and requests per range."""
    rng = random.Random(seed)
    proxy = CountingProxy(endpoint.url) if endpoint is not None else None
    results: dict[str, Any] = {}
    try:
        if proxy is not None:
            proxy.__enter__()
            options = endpoint.with_url(proxy.url).storage_options() if endpoint is not None else None
        else:
            options = None
        dataset = blobstore.open_dataset(uri, options)
        sizes = dataset.to_table(columns=["clip_bytes"]).column("clip_bytes").to_pylist()
        latencies: dict[int, list[float]] = {size: [] for size in _SIZES}
        fetched: dict[int, list[float]] = {size: [] for size in _SIZES}
        requests: dict[int, list[float]] = {size: [] for size in _SIZES}
        for _ in range(reads):
            index = rng.randrange(len(sizes))
            size = rng.choice(_SIZES)
            offset = rng.randrange(0, max(1, sizes[index] - size))
            if proxy is not None:
                proxy.take()
            t0 = time.perf_counter()
            data = blobstore.read_range(dataset, index, offset, size)
            latencies[size].append(time.perf_counter() - t0)
            if proxy is not None:
                traffic = totals(proxy.take())
                fetched[size].append(traffic["bytes_out"] / max(1, len(data)))
                requests[size].append(traffic["requests"])
        for size in _SIZES:
            label = f"{size // 1024}KiB"
            stats = summarize(latencies[size])
            results[label] = {"latency_s": stats}
            for value in latencies[size]:
                writer.emit("check.range_read_s", value, "s", size=label)
            if fetched[size]:
                results[label]["amplification"] = summarize(fetched[size])
                results[label]["requests"] = summarize(requests[size])
                for value, count in zip(fetched[size], requests[size]):
                    writer.emit("check.range_read_amplification_x", value, "x", size=label, requests=count)
    finally:
        if proxy is not None:
            proxy.__exit__(None, None, None)
    return results


_RECENT_SCRIPT = """
import json, sys
from pathlib import Path
import lance, pyarrow as pa
from lance.blob import blob_array, blob_field
clips = sorted(Path(sys.argv[1]).glob("*.mp4")); root = Path(sys.argv[2])
data = [p.read_bytes() for p in clips]
schema = pa.schema([pa.field("id", pa.string()), blob_field("clip")])
def table(ids):
    columns = {"id": [str(i) for i in ids], "clip": blob_array([data[i] for i in ids])}
    return pa.table(columns, schema=schema)
uri = str(root / "t.lance")
lance.write_dataset(table([0]), uri, data_storage_version="2.2")
for i in range(1, len(data)): lance.write_dataset(table([i]), uri, mode="append")
def sizes(): return {p: p.stat().st_size for p in root.rglob("*") if p.is_file()}
before = sizes(); result = {"pylance": lance.__version__, "clips": len(data), "clip_bytes": sum(map(len, data))}
try:
    result["metrics"] = str(lance.dataset(uri).optimize.compact_files())
except Exception as exc:
    result["error"] = repr(exc)[:300]
after = sizes()
result["bytes_written"] = sum(s - before.get(p, 0) for p, s in after.items() if s > before.get(p, 0))
result["blob_bytes_written"] = sum(s for p, s in after.items() if p not in before and p.suffix == ".blob")
print(json.dumps(result))
"""


def compaction(uri: str, storage_options: dict[str, str] | None, writer: MeasurementWriter, clips: int = 12):
    """Append clips one by one, compact, and measure what the compaction writes, on two Lance versions."""
    import lance
    import pyarrow as pa
    from lance.blob import blob_array, blob_field

    dataset = blobstore.open_dataset(uri, storage_options)
    count = min(clips, dataset.count_rows())
    data = [dataset.take_blobs("clip", indices=[i])[0].readall() for i in range(count)]
    results: dict[str, Any] = {}
    with tempfile.TemporaryDirectory(prefix="pixano-compact-") as folder:
        root = Path(folder)
        schema = pa.schema([pa.field("id", pa.string()), blob_field("clip")])
        table_uri = str(root / "bundled" / "t.lance")
        for index, clip in enumerate(data):
            table = pa.table({"id": [str(index)], "clip": blob_array([clip])}, schema=schema)
            lance.write_dataset(table, table_uri, mode="append" if index else "create", data_storage_version="2.2")
        before = file_sizes(root / "bundled")
        bundled: dict[str, Any] = {"pylance": lance.__version__, "clips": count, "clip_bytes": sum(map(len, data))}
        try:
            bundled["metrics"] = str(lance.dataset(table_uri).optimize.compact_files())
        except Exception as exc:  # noqa: BLE001 - the failure is the finding
            bundled["error"] = repr(exc)[:300]
        bundled["bytes_written"] = added_bytes(before, file_sizes(root / "bundled"))
        results["bundled"] = bundled

        clips_dir = root / "clips"
        clips_dir.mkdir()
        for index, clip in enumerate(data):
            (clips_dir / f"{index:04d}.mp4").write_bytes(clip)
        (root / "recent").mkdir()
        uv = shutil.which("uv")
        if uv:
            command = [uv, "run", "--no-project", "--python", f"{sys.version_info.major}.{sys.version_info.minor}"]
            command += ["--with", f"pylance=={RECENT_PYLANCE}", "python", "-I", "-c", _RECENT_SCRIPT]
            out = subprocess.run([*command, str(clips_dir), str(root / "recent")], capture_output=True, text=True)
            lines = [line for line in out.stdout.splitlines() if line.startswith("{")]
            results["recent"] = json.loads(lines[-1]) if lines else {"error": out.stderr[-300:]}
        else:
            results["recent"] = {"error": "uv not found"}
    for name, result in results.items():
        writer.emit(
            "check.compaction_bytes_written",
            result.get("bytes_written"),
            "B",
            lance=name,
            pylance=result.get("pylance"),
            clip_bytes=result.get("clip_bytes"),
            error=result.get("error"),
        )
    return results
