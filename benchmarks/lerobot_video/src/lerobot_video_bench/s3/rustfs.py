# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A local S3-compatible server for the candidate: RustFS, run as a plain process.

The lab's deployment keeps its datasets on an S3-compatible server. RustFS is one, shipped as a
single binary: the harness downloads a pinned release, checks it against the release's
``SHA256SUMS``, and runs it with its data in the working folder. No container is needed.

The endpoint and credentials of any other S3 server can be given instead (``S3Endpoint``).
"""

import hashlib
import os
import platform
import shutil
import subprocess
import time
import zipfile
from dataclasses import dataclass
from pathlib import Path

from ..paths import bench_home


RUSTFS_VERSION = "1.0.7"
_RELEASES = "https://github.com/rustfs/rustfs/releases/download"


@dataclass(frozen=True)
class S3Endpoint:
    """Where an S3-compatible server listens, and how to sign in."""

    url: str = "http://127.0.0.1:9200"
    access_key: str = "pixanobench"
    secret_key: str = "pixanobench-secret"
    region: str = "us-east-1"

    @classmethod
    def from_env(cls) -> "S3Endpoint":
        """Read ``PIXANO_BENCH_S3_URL`` / ``_ACCESS_KEY`` / ``_SECRET_KEY`` / ``_REGION``, with defaults."""
        default = cls()
        return cls(
            url=os.environ.get("PIXANO_BENCH_S3_URL", default.url),
            access_key=os.environ.get("PIXANO_BENCH_S3_ACCESS_KEY", default.access_key),
            secret_key=os.environ.get("PIXANO_BENCH_S3_SECRET_KEY", default.secret_key),
            region=os.environ.get("PIXANO_BENCH_S3_REGION", default.region),
        )

    def with_url(self, url: str) -> "S3Endpoint":
        """Return the same credentials at another address (a proxy in front of the server)."""
        return S3Endpoint(url, self.access_key, self.secret_key, self.region)

    def storage_options(self) -> dict[str, str]:
        """Return the options Lance's object store needs to reach this server."""
        return {
            "aws_endpoint": self.url,
            "aws_access_key_id": self.access_key,
            "aws_secret_access_key": self.secret_key,
            "aws_region": self.region,
            "allow_http": "true" if self.url.startswith("http://") else "false",
        }

    def client(self):
        """Return a boto3 S3 client for this server (path-style addressing)."""
        import boto3
        from botocore.config import Config

        return boto3.client(
            "s3",
            endpoint_url=self.url,
            aws_access_key_id=self.access_key,
            aws_secret_access_key=self.secret_key,
            region_name=self.region,
            config=Config(
                s3={"addressing_style": "path"},
                request_checksum_calculation="when_required",
                response_checksum_validation="when_required",
            ),
        )


def binary_path(version: str = RUSTFS_VERSION) -> Path:
    """Return where the RustFS binary of a version is kept."""
    return bench_home() / "tools" / f"rustfs-{version}" / "rustfs"


def install(version: str = RUSTFS_VERSION) -> Path:
    """Download and verify the RustFS release for this machine, once; return the binary."""
    binary = binary_path(version)
    if binary.is_file():
        return binary
    system = {"Darwin": "macos", "Linux": "linux"}[platform.system()]
    arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x86_64"}[platform.machine()]
    asset = f"rustfs-{system}-{arch}-v{version}.zip"
    folder = binary.parent
    folder.mkdir(parents=True, exist_ok=True)
    for name in (asset, "SHA256SUMS"):
        subprocess.run(["curl", "-fsSL", "-o", str(folder / name), f"{_RELEASES}/{version}/{name}"], check=True)
    expected = next(
        line.split()[0] for line in (folder / "SHA256SUMS").read_text().splitlines() if line.endswith(asset)
    )
    actual = hashlib.sha256((folder / asset).read_bytes()).hexdigest()
    if actual != expected:
        raise RuntimeError(f"{asset}: sha256 {actual} does not match the release's {expected}")
    with zipfile.ZipFile(folder / asset) as archive:
        archive.extract("rustfs", folder)
    binary.chmod(0o755)
    return binary


class RustFS:
    """A RustFS server process with its data in the working folder."""

    def __init__(self, endpoint: S3Endpoint | None = None, volume: Path | None = None) -> None:
        """Prepare a server for ``endpoint`` (its host and port) storing into ``volume``."""
        self.endpoint = endpoint or S3Endpoint.from_env()
        self.volume = volume or bench_home() / "s3" / "vol"
        self.process: subprocess.Popen | None = None

    def start(self, buckets: tuple[str, ...] = ("bench", "bench-src")) -> "RustFS":
        """Start the server unless one already answers, then create the buckets."""
        if not self.healthy():
            binary = install()
            self.volume.mkdir(parents=True, exist_ok=True)
            log = (self.volume.parent / "rustfs.log").open("a")
            address = self.endpoint.url.split("://", 1)[1]
            environment = {
                **os.environ,
                "RUSTFS_ACCESS_KEY": self.endpoint.access_key,
                "RUSTFS_SECRET_KEY": self.endpoint.secret_key,
            }
            self.process = subprocess.Popen(
                [str(binary), "server", "--address", address, "--region", self.endpoint.region, str(self.volume)],
                stdout=log,
                stderr=subprocess.STDOUT,
                env=environment,
            )
            deadline = time.monotonic() + 30
            while not self.healthy():
                if time.monotonic() > deadline or self.process.poll() is not None:
                    raise RuntimeError("RustFS did not start; see rustfs.log next to its volume")
                time.sleep(0.2)
        client = self.endpoint.client()
        existing = {bucket["Name"] for bucket in client.list_buckets().get("Buckets", [])}
        for bucket in buckets:
            if bucket not in existing:
                client.create_bucket(Bucket=bucket)
        return self

    def healthy(self) -> bool:
        """Return whether a server answers at the endpoint."""
        import urllib.error
        import urllib.request

        try:
            with urllib.request.urlopen(f"{self.endpoint.url}/health", timeout=1) as response:
                return response.status == 200
        except (urllib.error.URLError, OSError):
            return False

    def stop(self) -> None:
        """Stop the server this object started (a server found running is left alone)."""
        if self.process is not None:
            self.process.terminate()
            self.process.wait(timeout=30)
            self.process = None

    def version(self) -> str:
        """Return the version line of the binary."""
        binary = binary_path()
        if not binary.is_file():
            return ""
        out = subprocess.run([str(binary), "--version"], capture_output=True, text=True).stdout
        return out.splitlines()[0] if out else ""


def prefix_bytes(endpoint: S3Endpoint, bucket: str, prefix: str) -> dict[str, int]:
    """Return the object count and bytes stored under a prefix."""
    client = endpoint.client()
    objects = 0
    total = 0
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        for item in page.get("Contents", []):
            objects += 1
            total += int(item["Size"])
    return {"objects": objects, "bytes": total}


def delete_prefix(endpoint: S3Endpoint, bucket: str, prefix: str) -> None:
    """Delete every object under a prefix."""
    client = endpoint.client()
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix):
        keys = [{"Key": item["Key"]} for item in page.get("Contents", [])]
        if keys:
            client.delete_objects(Bucket=bucket, Delete={"Objects": keys})


def tool_available() -> bool:
    """Return whether curl is there to download the release."""
    return shutil.which("curl") is not None
