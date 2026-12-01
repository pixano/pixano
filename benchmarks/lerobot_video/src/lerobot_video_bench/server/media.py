# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Serve episode video by byte range from each store the benchmark compares.

The product has no route that serves a ``Video`` row (DATA-23 "Today"), so the browser cannot
play a reference-mode import or the candidate. This module is the prototype route: ``GET
/bench/media/{source}/{item}`` answers ``Range`` requests with ``206 Partial Content`` from

- ``clip``: the candidate's Blob v2 table (local or S3), read with ``take_blobs`` + ``seek``;
- ``ref-embed``: the ``raw_bytes`` cell of a product ``videos`` row (the whole shard), read
  whole for every request, as an inline ``large_binary`` column must be;
- ``shard-local``: the shard file itself, what a ``uri`` row served by any web server gives;
- ``shard-s3``: the shard on the object store, by ranged ``GetObject``.

Each source also lists its episodes: per camera, the URL to play, the window inside the file
(seconds), the frame rate and the frame count.

One more source, ``jpeg``, serves nothing itself: it lists the records of an ``extract`` import,
whose JPEG frames the player fetches through the product's own route
(``/datasets/{ds}/records/{record}/sframes/batch``), as the legacy app does. Both formats then go
through the same page.
"""

import json
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

from ..corpus.manifest import read_manifest
from ..s3.rustfs import S3Endpoint


CHUNK = 512 * 1024


@dataclass
class Opened:
    """A media item ready to be read: its size and a reader of ``length`` bytes at ``offset``."""

    size: int
    read: Callable[[int, int], Iterator[bytes]]


class Source:
    """A place episode video is read from."""

    kind = ""

    def episodes(self) -> list[dict[str, Any]]:
        """List the episodes: per camera, the item to request and the window inside it."""
        raise NotImplementedError

    def open(self, item: str) -> Opened:
        """Open one item for reading."""
        raise NotImplementedError


class ClipSource(Source):
    """The candidate's clips, in a Lance Blob v2 table."""

    kind = "clip"

    def __init__(self, uri: str, storage_options: dict[str, str] | None = None) -> None:
        """Open the clip table at ``uri``."""
        from ..candidate import blobstore

        self.dataset = blobstore.open_dataset(uri, storage_options)
        columns = ["id", "episode_index", "logical_name", "fps", "num_frames", "from_timestamp", "to_timestamp"]
        self.rows = self.dataset.to_table(columns=columns).to_pylist()
        self.index = {row["id"]: position for position, row in enumerate(self.rows)}

    def episodes(self) -> list[dict[str, Any]]:
        """List the clips per episode."""
        result: dict[int, dict[str, Any]] = {}
        for row in self.rows:
            entry = result.setdefault(row["episode_index"], {"episode_index": row["episode_index"], "cameras": []})
            entry["cameras"].append(
                {
                    "camera": row["logical_name"],
                    "item": row["id"],
                    "from": row["from_timestamp"],
                    "to": row["to_timestamp"],
                    "fps": row["fps"],
                    "num_frames": row["num_frames"],
                }
            )
        return [result[key] for key in sorted(result)]

    def open(self, item: str) -> Opened:
        """Open a clip's blob; each read seeks and reads only what is asked."""
        blob = self.dataset.take_blobs("clip", indices=[self.index[item]])[0]
        lock = threading.Lock()

        def read(offset: int, length: int) -> Iterator[bytes]:
            with lock:
                blob.seek(offset)
                remaining = length
                while remaining > 0:
                    chunk = blob.read(min(CHUNK, remaining))
                    if not chunk:
                        return
                    remaining -= len(chunk)
                    yield chunk

        return Opened(blob.size(), read)


class RefEmbedSource(Source):
    """The ``raw_bytes`` of the product's ``videos`` rows (``frames: reference``, ``media: embed``)."""

    kind = "ref-embed"

    def __init__(self, dataset_dir: Path) -> None:
        """Open the ``videos`` and ``records`` tables of a product dataset."""
        import lancedb

        db = lancedb.connect(str(dataset_dir / "db"))
        self.videos = db.open_table("videos")
        records = db.open_table("records").to_arrow().select(["id", "episode_index"]).to_pylist()
        self.record_episode = {row["id"]: int(row["episode_index"]) for row in records}
        columns = ["id", "record_id", "logical_name", "fps", "num_frames", "from_timestamp", "to_timestamp"]
        self.rows = self.videos.search().select(columns).limit(1_000_000).to_arrow().to_pylist()

    def episodes(self) -> list[dict[str, Any]]:
        """List the video rows per episode."""
        result: dict[int, dict[str, Any]] = {}
        for row in self.rows:
            episode = self.record_episode[row["record_id"]]
            entry = result.setdefault(
                episode, {"episode_index": episode, "record_id": row["record_id"], "cameras": []}
            )
            entry["cameras"].append(
                {
                    "camera": row["logical_name"],
                    "item": row["id"],
                    "from": row["from_timestamp"],
                    "to": row["to_timestamp"],
                    "fps": row["fps"],
                    "num_frames": row["num_frames"],
                }
            )
        return [result[key] for key in sorted(result)]

    def open(self, item: str) -> Opened:
        """Read the whole cell (an inline column cannot be read in part), then slice it."""
        table = self.videos.search().where(f"id = '{item}'").select(["raw_bytes"]).limit(1).to_arrow()
        data = table.column("raw_bytes")[0].as_py()

        def read(offset: int, length: int) -> Iterator[bytes]:
            for start in range(offset, offset + length, CHUNK):
                yield data[start : min(start + CHUNK, offset + length)]

        return Opened(len(data), read)


class JpegSource(Source):
    """The JPEG frames of an ``extract`` import, read by the page through the product's route."""

    kind = "jpeg"

    def __init__(self, dataset_dir: Path) -> None:
        """List the records and views of a product dataset with ``sequence_frames``."""
        import lancedb

        info = json.loads((dataset_dir / "info.json").read_text(encoding="utf-8"))
        self.dataset_id = info["id"]
        db = lancedb.connect(str(dataset_dir / "db"))
        records = db.open_table("records").to_arrow().select(["id", "episode_index", "length"]).to_pylist()
        frames = db.open_table("sequence_frames").search().select(["logical_name"]).limit(100_000_000)
        self.views = sorted({row["logical_name"] for row in frames.to_arrow().to_pylist()})
        self.records = sorted(records, key=lambda row: int(row["episode_index"]))
        self.fps = float(info.get("fps") or 0) or None

    def episodes(self) -> list[dict[str, Any]]:
        """List the records per episode; each camera names its view and the frame route."""
        return [
            {
                "episode_index": int(record["episode_index"]),
                "record_id": record["id"],
                "cameras": [
                    {
                        "camera": view,
                        "item": f"{record['id']}:{view}",
                        "jpeg": {"dataset_id": self.dataset_id, "record_id": record["id"], "view": view},
                        "from": 0.0,
                        "to": None,
                        "fps": self.fps,
                        "num_frames": int(record["length"]),
                    }
                    for view in self.views
                ],
            }
            for record in self.records
        ]

    def open(self, item: str) -> Opened:
        """JPEG frames are served by the product's route, not by this one."""
        raise KeyError(item)


class _ShardSource(Source):
    def __init__(self, corpus: Path) -> None:
        self.corpus = corpus
        self.manifest = read_manifest(corpus)
        info = json.loads((corpus / "meta" / "info.json").read_text(encoding="utf-8"))
        self.video_path = info["video_path"]

    def _path(self, item: str) -> str:
        replica, _, key = item.partition(":")
        return self.video_path.format(video_key=key, chunk_index=0, file_index=int(replica))

    def episodes(self) -> list[dict[str, Any]]:
        fps = float(self.manifest["fps"])
        return [
            {
                "episode_index": episode["episode_index"],
                "cameras": [
                    {
                        "camera": key.rsplit(".", 1)[-1],
                        "item": f"{episode['replica']}:{key}",
                        "from": episode["start"] / fps,
                        "to": episode["end"] / fps,
                        "fps": fps,
                        "num_frames": episode["length"],
                    }
                    for key in self.manifest["video_keys"]
                ],
            }
            for episode in self.manifest["episodes"]
        ]


class ShardLocalSource(_ShardSource):
    """The shard files of the corpus, as a web server would serve the target of a ``uri`` row."""

    kind = "shard-local"

    def open(self, item: str) -> Opened:
        """Open a shard file."""
        path = self.corpus / self._path(item)

        def read(offset: int, length: int) -> Iterator[bytes]:
            with path.open("rb") as handle:
                handle.seek(offset)
                remaining = length
                while remaining > 0 and (chunk := handle.read(min(CHUNK, remaining))):
                    remaining -= len(chunk)
                    yield chunk

        return Opened(path.stat().st_size, read)


class ShardS3Source(_ShardSource):
    """The shards on the object store, as an ``s3://`` ``uri`` row points to them."""

    kind = "shard-s3"

    def __init__(self, corpus: Path, endpoint: S3Endpoint, bucket: str, prefix: str) -> None:
        """Serve the shards uploaded under ``s3://bucket/prefix``."""
        super().__init__(corpus)
        self.client = endpoint.client()
        self.bucket = bucket
        self.prefix = prefix
        self._sizes: dict[str, int] = {}

    def open(self, item: str) -> Opened:
        """Open a shard object; each read is one ranged ``GetObject``."""
        key = self.prefix + self._path(item)
        if key not in self._sizes:
            self._sizes[key] = int(self.client.head_object(Bucket=self.bucket, Key=key)["ContentLength"])

        def read(offset: int, length: int) -> Iterator[bytes]:
            response = self.client.get_object(
                Bucket=self.bucket, Key=key, Range=f"bytes={offset}-{offset + length - 1}"
            )
            yield from response["Body"].iter_chunks(CHUNK)

        return Opened(self._sizes[key], read)


def upload_shards(corpus: Path, endpoint: S3Endpoint, bucket: str, prefix: str) -> int:
    """Upload a corpus's shards under ``s3://bucket/prefix`` once; return the bytes uploaded."""
    client = endpoint.client()
    uploaded = 0
    for path in sorted((corpus / "videos").rglob("*.mp4")):
        key = prefix + str(path.relative_to(corpus))
        try:
            client.head_object(Bucket=bucket, Key=key)
            continue
        except client.exceptions.ClientError:
            pass
        client.upload_file(str(path), bucket, key)
        uploaded += path.stat().st_size
    return uploaded


def build_source(config: dict[str, Any]) -> Source:
    """Build a source from its entry in the server configuration."""
    kind = config["kind"]
    if kind == "clip":
        endpoint = S3Endpoint.from_env()
        options = endpoint.storage_options() if config["uri"].startswith("s3://") else None
        return ClipSource(config["uri"], options)
    if kind == "ref-embed":
        return RefEmbedSource(Path(config["dataset_dir"]))
    if kind == "jpeg":
        return JpegSource(Path(config["dataset_dir"]))
    if kind == "shard-local":
        return ShardLocalSource(Path(config["corpus"]))
    if kind == "shard-s3":
        return ShardS3Source(Path(config["corpus"]), S3Endpoint.from_env(), config["bucket"], config["prefix"])
    raise ValueError(f"unknown source kind {kind!r}")
