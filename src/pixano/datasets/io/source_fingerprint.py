# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Conservative source identities for reviewed plans and durable import cursors."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from pathlib import Path

from pixano.datasets.dataset_info import LAYOUT_VERSION

from .errors import PlanMismatchError, ResumeError


def local_source_fingerprint(root: Path, dependencies: Iterable[Path] = ()) -> str:
    """Fingerprint a source tree and referenced files without reading media bytes.

    Paths, sizes, nanosecond modification/change times, and file identities detect
    additions, removals, replacements, and normal in-place edits. Access times are
    excluded so reading a source does not invalidate it. External media references
    and symlink targets are included. Unreadable or cyclic trees are unverifiable.
    This is a filesystem change guard, not a cryptographic media-integrity check.
    """
    digest = hashlib.sha256()

    def add(path: Path, ancestors: frozenset[Path] = frozenset()) -> None:
        resolved = path.resolve(strict=True)
        stat = path.stat()
        is_dir = path.is_dir()
        # Directory timestamps change when unrelated tools create/delete temporary
        # files; the sorted inventory itself captures additions and removals.
        identity = (
            str(path.absolute()),
            str(resolved),
            stat.st_mode,
            stat.st_dev,
            stat.st_ino,
            None if is_dir else stat.st_size,
            None if is_dir else stat.st_mtime_ns,
            None if is_dir else stat.st_ctime_ns,
        )
        digest.update(json.dumps(identity, separators=(",", ":")).encode("utf-8"))
        digest.update(b"\n")
        if is_dir:
            if resolved in ancestors:
                raise ValueError("cyclic source directory")
            for child in sorted(path.iterdir()):
                add(child, ancestors | {resolved})

    try:
        add(root)
        for dependency in dependencies:
            add(dependency)
    except (OSError, ValueError, RuntimeError):
        return ""
    return f"local-v1:{digest.hexdigest()}"


def verify_import_source(
    state_dir: Path,
    job_id: str,
    *,
    source_fingerprint: str,
    spec_fingerprint: str,
    importer: str,
    importer_version: str,
    dataset_name: str,
    dataset_fingerprint: str,
    adds: bool,
    resume: bool,
) -> None:
    """Bind a cursor to its original inputs, and to the layout of its rows, before the engine opens any dataset.

    The dataset is one of the inputs: a caller in Python says what it is, which neither the source nor the spec tells.

    Args:
        state_dir: The state directory of the engine.
        job_id: The import.
        source_fingerprint: That of the source, as the importer reads it.
        spec_fingerprint: That of the spec.
        importer: The format that the importer reads.
        importer_version: The version of the importer.
        dataset_name: The name of the dataset, by which the import finds what it replaces or adds to.
        dataset_fingerprint: That of the description that a new dataset gets, or of the schema that the import takes
            from the dataset that it adds to. Empty for an import that adds with a schema of its own.
        adds: Whether the import adds to a dataset that is there already.
        resume: Whether the import goes on from a cursor.

    Raises:
        PlanMismatchError: One of them changed since, or cannot be verified.
        ResumeError: A release of another layout version began the import (DATA-65).
    """
    path = state_dir / "sources" / f"{job_id}.json"
    expected = {
        "source_fingerprint": source_fingerprint,
        "spec_fingerprint": spec_fingerprint,
        "importer": importer,
        "importer_version": importer_version,
        "layout_version": LAYOUT_VERSION,
        "dataset_name": dataset_name,
        "dataset_fingerprint": dataset_fingerprint,
    }
    if resume or path.exists():
        try:
            original = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise PlanMismatchError(
                "This import has no verifiable source checkpoint; restart the import instead of resuming."
            ) from None
        if not source_fingerprint or not isinstance(original, dict) or not original.get("source_fingerprint"):
            raise PlanMismatchError("This import's source cannot be verified; restart the import instead of resuming.")
        if original.get("layout_version") != LAYOUT_VERSION:
            began = original.get("layout_version") or "of an older release"
            raise ResumeError(
                f"Job '{job_id}' began at layout version {began}, and this release of Pixano opens only version "
                f"{LAYOUT_VERSION}: the import cannot resume. Import it again with this release, from its source."
            )
        began_with = (original.get("importer"), original.get("importer_version"))
        if began_with != (importer, importer_version):  # first: another version records other things of its dataset
            raise PlanMismatchError(
                f"The importer changed since this import began (version {began_with[1]} of '{began_with[0]}', now "
                f"version {importer_version} of '{importer}'); restart the import instead of resuming."
            )
        if original.get("dataset_name", dataset_name) != dataset_name:
            raise PlanMismatchError(
                f"This import began as the dataset '{original['dataset_name']}', not '{dataset_name}'. Resume it with "
                "that name (`info`, in Python), or restart the import."
            )
        same_settings = original.get("spec_fingerprint") == spec_fingerprint  # which say whose schema an `add` takes
        same_dataset = original.get("dataset_fingerprint", dataset_fingerprint) == dataset_fingerprint
        if not same_dataset and (same_settings or not adds):
            if adds and not original["dataset_fingerprint"]:
                raise PlanMismatchError(
                    f"An earlier release began this import, without the schema of the dataset '{dataset_name}': "
                    "nothing more was written. Restart the import."
                )
            if adds:
                raise PlanMismatchError(
                    f"The dataset '{dataset_name}' was replaced, or got another schema, since this import began: "
                    "nothing more was written. Restart the import."
                )
            raise PlanMismatchError(
                f"The dataset '{dataset_name}' is not described as when this import began: its texts, its views or "
                "the schema of one of its tables differ. Resume it with the same description (`info`, in Python), "
                "or restart the import."
            )
        if original != expected:
            raise PlanMismatchError(
                "The source or the import settings changed after this job started; "
                "restart the import instead of resuming."
            )
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    # Never replace an earlier job's identity. A torn initial write is rejected
    # on resume, before any previously committed dataset rows can be touched.
    with path.open("x", encoding="utf-8") as handle:
        json.dump(expected, handle)
