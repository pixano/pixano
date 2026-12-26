# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The manifest that versions a corpus: every file, its size and its sha256.

A measurement means something only for the bytes it was made on. The revision of a corpus is a
hash of the list of its files, so two corpora with the same revision hold the same bytes, and a
report can name the corpus it measured.
"""

import hashlib
import json
from pathlib import Path
from typing import Any


MANIFEST_NAME = "bench_corpus.json"
MANIFEST_FORMAT = "pixano-bench-corpus/1"


def sha256_file(path: Path, chunk_size: int = 1 << 20) -> str:
    """Return the hex sha256 of a file, read by chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def list_files(root: Path) -> list[dict[str, Any]]:
    """List the files of a corpus, sorted, with their size and sha256.

    The manifest itself and hidden paths are left out: they describe the corpus, they are not it.
    """
    files = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if not path.is_file() or relative.as_posix() == MANIFEST_NAME:
            continue
        if any(part.startswith(".") for part in relative.parts):
            continue
        files.append({"path": relative.as_posix(), "bytes": path.stat().st_size, "sha256": sha256_file(path)})
    return files


def revision(files: list[dict[str, Any]]) -> str:
    """Return the revision of a list of files: the first 12 hex digits of a hash of the list."""
    canonical = json.dumps([[f["path"], f["bytes"], f["sha256"]] for f in files], separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def write_manifest(root: Path, payload: dict[str, Any]) -> Path:
    """Write the manifest of a corpus, in a stable form."""
    path = root / MANIFEST_NAME
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def read_manifest(root: Path) -> dict[str, Any]:
    """Read the manifest of a corpus; fail if the folder is not a derived corpus."""
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise FileNotFoundError(f"{root} has no {MANIFEST_NAME}: derive the corpus first.")
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("format") != MANIFEST_FORMAT:
        raise ValueError(f"{path}: unknown manifest format {payload.get('format')!r}.")
    return payload


def verify(root: Path) -> list[str]:
    """Compare a corpus with its manifest; return the paths that differ (empty when intact)."""
    manifest = read_manifest(root)
    expected = {f["path"]: f for f in manifest["files"]}
    actual = {f["path"]: f for f in list_files(root)}
    return sorted(path for path in expected.keys() | actual.keys() if expected.get(path) != actual.get(path))
