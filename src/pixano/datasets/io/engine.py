# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The import engine: the only component that writes datasets (spec §8).

Responsibilities the format importers never carry:

- byte- and row-bounded buffering of streamed batches;
- integrity at scale via an :class:`~pixano.datasets.io.ids.IdLedger`
  (cross-flush duplicate detection; FK resolution without DB scans on fresh
  builds);
- atomicity: ``create``/``overwrite`` build in ``<data_dir>/.pixano/staging/``
  and atomically rename into ``library/``, in the transaction that puts the dataset
  in the catalogue (a journal says what to finish or to undo after a crash, see
  :func:`replay_journals`); ``add`` writes an
  :class:`~pixano.datasets.io.manifest.ImportManifest` *before* the first
  write and routes every flush through the upserting
  :meth:`~pixano.datasets.dataset.Dataset.merge_records`;
- the media-storage census stamping ``DatasetInfo.storage_mode``;
- scalar indexes, provenance stamps, cache invalidation, and progress events
  at finalize.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import time
import unicodedata
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterator, Literal, Sequence

import PIL.Image
import pyarrow as pa
import pyarrow.compute as pc
import shortuuid
from lancedb.pydantic import LanceModel
from s3path import S3Path

from pixano.datasets.contents import Incarnation
from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.locking import dataset_mutation_lock, mark_dataset_mutated, mutation_token
from pixano.datasets.utils.errors import DatasetNotFoundError, NameTakenError, unless_library_lost
from pixano.datasets.utils.integrity import validate_arrow_batch, validate_batch
from pixano.schemas import SchemaGroup, is_image, is_sequence_frame, is_view, schema_to_group
from pixano.schemas.views.image import _generate_preview
from pixano.utils import to_snake_case

from .errors import JobStateError, PlanMismatchError, ResumeError, SpecValidationError, UnsupportedStorageError
from .ids import IdLedger
from .importer import Cursor, DatasetImporter, SourceRef
from .manifest import ImportManifest
from .plan import ImportPlan
from .progress import ProgressEvent, ProgressSink
from .source_fingerprint import verify_import_source
from .spec import ImportSpec


if TYPE_CHECKING:
    from pixano.db import Catalogue, CatalogueEntry


logger = logging.getLogger(__name__)

PIXANO_STATE_DIR = ".pixano"


def _rename_with_retry(source: Path, target: Path, attempts: int = 5, base_delay_s: float = 0.1) -> None:
    """os.rename with exponential backoff on PermissionError (Windows file locks — D15)."""
    for attempt in range(attempts):
        try:
            os.rename(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(base_delay_s * (2**attempt))


class _CancelledImport(JobStateError):
    """Cooperative cancellation observed at a flush boundary (deliberate stop)."""


DEFAULT_FLUSH_ROWS = 4096
DEFAULT_FLUSH_BYTES = 256 * 1024 * 1024


@dataclass
class ImportResult:
    """Outcome of one import job."""

    dataset_id: str
    dataset_path: Path
    table_counts: dict[str, int]
    job_id: str
    manifest_path: Path | None
    duration_s: float
    storage_mode: str


class _LedgerTableView:
    """Set-like view over one ledger table for `validate_batch` known_ids checks."""

    def __init__(self, ledger: IdLedger, table: str):
        self._ledger = ledger
        self._table = table

    def __contains__(self, id: object) -> bool:
        return isinstance(id, str) and self._ledger.contains(self._table, id)


class _LedgerKnownIds(Mapping):
    """Mapping façade exposing the ledger as `validate_batch`'s known_ids argument."""

    def __init__(self, ledger: IdLedger, tables: Sequence[str]):
        self._ledger = ledger
        self._tables = list(tables)

    def __getitem__(self, table: str) -> _LedgerTableView:
        return _LedgerTableView(self._ledger, table)

    def get(self, table: str, default: object = None) -> _LedgerTableView:
        return _LedgerTableView(self._ledger, table)

    def __iter__(self):
        return iter(self._tables)

    def __len__(self) -> int:
        return len(self._tables)


def state_dir(data_dir: Path) -> Path:
    """The engine's state directory (staging/trash/journal) — outside library/."""
    return data_dir / PIXANO_STATE_DIR


def _staging_of(data_dir: Path, name: str, job_id: str) -> Path:
    """Where an import builds a dataset: its name is there for whoever looks at the folder, cut to fit in one.

    It says nothing when no letter of it is one of ASCII, and two names can make one label: the job tells them apart.
    """
    label = to_snake_case(name)[:64].strip("_") or "dataset"
    return state_dir(data_dir) / "staging" / f"{label}-{job_id}"


def _write_journal(journal_file: Path, journal: dict[str, str | None]) -> None:
    """Write a journal whole or not at all: nothing that it names is deleted while it cannot be read."""
    journal_file.parent.mkdir(parents=True, exist_ok=True)
    written = journal_file.with_name(f"{journal_file.name}.tmp")
    written.write_text(json.dumps(journal), encoding="utf-8")
    written.replace(journal_file)


def _require_a_name(name: str) -> None:
    """Refuse a name that nobody could read, or that a database could not hold. Any script is one (IO-147)."""
    if not name.strip():
        raise SpecValidationError("dataset.name must not be empty.")
    if any(unicodedata.category(character) == "Cc" for character in name):
        raise SpecValidationError("dataset.name must not contain a control character.")


def find_target(catalogue: Catalogue, name: str, mode: str) -> CatalogueEntry | None:
    """The dataset that an import means by its name, letter for letter (IO-53, IO-147).

    Asked before the import starts, and again by the import: another may have taken the name meanwhile.

    Returns:
        The dataset, which an `overwrite` replaces if there is one. None for a `create`.

    Raises:
        SpecValidationError: It is no name: it is empty, or holds a control character.
        NameTakenError: A `create`, and a dataset has this name.
        DatasetNotFoundError: An `add`, and no dataset has it.
    """
    _require_a_name(name)
    found = catalogue.find_by_name(name)
    if mode == "create" and found is not None:
        raise NameTakenError(name)
    if mode == "add" and found is None:
        raise DatasetNotFoundError(name)
    return found


def replay_journals(data_dir: Path, catalogue: Catalogue | None = None) -> None:
    """Finish what a crash cut off as a dataset was put in the library (idempotent; run at engine and server start).

    Args:
        data_dir: The Pixano data directory.
        catalogue: The catalogue of its library. Without it, the journals of the imports that had one wait.
    """
    journal_dir = state_dir(data_dir) / "journal"
    if not journal_dir.is_dir():
        return
    for journal_file in sorted(journal_dir.glob("*.json")):
        try:
            journal = json.loads(journal_file.read_text(encoding="utf-8"))
            if "dataset_id" in journal:
                if catalogue is not None:
                    _Publication.of_journal(journal_file, journal, catalogue).settle()
                continue
            target = Path(journal["target"])
            staging = Path(journal["staging"])
            trash = Path(journal["trash"])
            with dataset_mutation_lock(target):
                if staging.exists() and not target.exists():
                    # Crashed between old→trash and staging→target: finish the swap.
                    os.rename(staging, target)
                if target.exists() and trash.exists():
                    shutil.rmtree(trash, ignore_errors=True)
                if target.exists() and not staging.exists():
                    journal_file.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("Could not replay import journal %s: %s", journal_file, exc)


@dataclass(frozen=True)
class _Publication:
    """The move of a dataset that is whole into the library, with its row.

    The renames come before the commit, and in its transaction: until then, the row still names what was there.
    A crash in between leaves a journal, and the catalogue then says which of the two holds (`settle`).

    Attributes:
        catalogue: The catalogue of the library.
        dataset_id: The new dataset.
        staging: Where it was built.
        target: Its folder in the library, made from its ID (DATA-67).
        replaced: The folder of the dataset that it replaces, if any.
        trash: Where that folder waits until the commit.
        journal_file: The journal.
    """

    catalogue: Catalogue
    dataset_id: str
    staging: Path
    target: Path
    replaced: Path | None
    trash: Path
    journal_file: Path

    @classmethod
    def of_journal(cls, journal_file: Path, journal: dict[str, str | None], catalogue: Catalogue) -> _Publication:
        """The one that a crash cut off."""
        return cls(
            catalogue,
            dataset_id=str(journal["dataset_id"]),
            staging=Path(str(journal["staging"])),
            target=Path(str(journal["target"])),
            replaced=Path(journal["replaced"]) if journal["replaced"] else None,
            trash=Path(str(journal["trash"])),
            journal_file=journal_file,
        )

    def _write_journal(self) -> None:
        journal = {
            "dataset_id": self.dataset_id,
            "staging": str(self.staging),
            "target": str(self.target),
            "replaced": str(self.replaced) if self.replaced else None,
            "trash": str(self.trash),
        }
        _write_journal(self.journal_file, journal)

    def run(self, dataset: Dataset, replacing: Incarnation | None) -> None:
        """Move the dataset into the library, or leave everything as it was.

        Args:
            dataset: The dataset, open in its staging.
            replacing: The one that it replaces.

        Raises:
            NameTakenError: Another dataset took its name meanwhile.
            DatasetReplacedError: What it replaces was itself replaced or deleted meanwhile.
        """
        with dataset_mutation_lock(self.target), self._replaced_lock():
            self._write_journal()
            try:
                with self.catalogue.adding(dataset, self.target.name, replacing=replacing):
                    if self.replaced is not None and self.replaced.exists():
                        self.trash.parent.mkdir(parents=True, exist_ok=True)
                        _rename_with_retry(self.replaced, self.trash)
                    _rename_with_retry(self.staging, self.target)
            except BaseException:
                # Asked rather than supposed: a commit whose answer was lost may have been made.
                if not self.settle():
                    raise
            else:
                self._clean_up()

    def settle(self) -> bool:
        """Make the folders those that the catalogue names, and forget the journal.

        Returns:
            Whether the dataset is in the library.

        Raises:
            ProductionDatabaseError: The catalogue does not answer. The journal stays, to be replayed later.
        """
        with dataset_mutation_lock(self.target), self._replaced_lock():
            is_there = self.catalogue.find(self.dataset_id) is not None
            if not is_there:
                if self.target.exists() and not self.staging.exists():
                    _rename_with_retry(self.target, self.staging)
                if self.replaced is not None and self.trash.exists() and not self.replaced.exists():
                    _rename_with_retry(self.trash, self.replaced)
            self._clean_up()
            return is_there

    def _clean_up(self) -> None:
        shutil.rmtree(self.trash, ignore_errors=True)
        self.journal_file.unlink(missing_ok=True)

    def _replaced_lock(self) -> AbstractContextManager[None]:
        return nullcontext() if self.replaced is None else dataset_mutation_lock(self.replaced)


class ImportEngine:
    """Runs one import job end to end (spec §8)."""

    def __init__(
        self,
        data_dir: Path,
        flush_rows: int = DEFAULT_FLUSH_ROWS,
        flush_bytes: int = DEFAULT_FLUSH_BYTES,
        checkpoint: Callable[[Cursor, dict[str, int]], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        create_library: bool = True,
        catalogue: Catalogue | None = None,
    ):
        """Initialize the engine for a data directory.

        Args:
            data_dir: The Pixano data directory (holds ``library/`` and ``.pixano/``).
            flush_rows: Row threshold triggering a buffer flush.
            flush_bytes: Approximate byte threshold triggering a buffer flush.
            checkpoint: Called after each committed flush with (cursor, table_counts).
            cancel_check: Polled at flush boundaries; True aborts the job.
            create_library: Create ``library/`` when it is missing, as an import called from Python
                does. The server and the ``pixano data`` commands say no: they set the library up
                once, with a record in the production database, and one that is missing after that
                was lost (ARCH-63). The import is then refused.
            catalogue: The catalogue of the library, which the server and the commands give: it finds
                the dataset of a name, letter for letter, and gets a row for each one that an import
                makes, in a folder named after its ID (DATA-32, DATA-67). Without it, an import called from
                Python makes the folder ``library/<name>``, which no catalogue knows.
        """
        if not isinstance(data_dir, Path) or isinstance(data_dir, S3Path):
            raise UnsupportedStorageError("Import jobs require a local filesystem data directory.")
        self.data_dir = data_dir
        self.library_dir = data_dir / "library"
        self.flush_rows = flush_rows
        self.flush_bytes = flush_bytes
        self.checkpoint = checkpoint
        self.cancel_check = cancel_check
        self.create_library = create_library
        self.catalogue = catalogue
        self._canaried_tables: set[str] = set()

    # ------------------------------------------------------------------
    # Entry point
    # ------------------------------------------------------------------

    def run(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        info: DatasetInfo,
        sinks: Sequence[ProgressSink] = (),
        job_id: str | None = None,
        resume_cursor: Cursor | None = None,
    ) -> ImportResult:
        """Execute the plan: stream, validate, write, finalize — atomically per mode.

        ``job_id`` lets a job store name the run (staging dirs become
        discoverable for resume); ``resume_cursor`` re-enters the importer past
        already-committed work — requires ``importer.supports_resume`` and
        ``deterministic_ids`` (boundary flushes upsert, so replays converge).
        """
        with unless_library_lost(self.library_dir, required=not self.create_library):
            return self._run(importer, source, spec, plan, info, sinks, job_id or shortuuid.uuid(), resume_cursor)

    def _run(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        info: DatasetInfo,
        sinks: Sequence[ProgressSink],
        job_id: str,
        resume_cursor: Cursor | None,
    ) -> ImportResult:
        started_at = time.monotonic()
        if resume_cursor is not None and not (importer.supports_resume and importer.deterministic_ids):
            raise ResumeError(
                f"Format '{importer.format_name}' does not support resume "
                "(needs supports_resume and deterministic ids); restart the import instead."
            )
        name = spec.dataset.name or info.name
        if self.catalogue is None and not to_snake_case(name):  # which is then the name of its folder
            raise SpecValidationError("dataset.name must contain at least one alphanumeric character.")

        if (
            source.path is not None
            and source.path.is_dir()
            and self.data_dir.resolve().is_relative_to(source.path.resolve())
        ):
            raise SpecValidationError(
                "The output data directory must be outside the import source directory; "
                "otherwise import state would change the source used for recovery."
            )
        # Before the staging is looked for: a crash may have left it in the library.
        replay_journals(self.data_dir, self.catalogue)
        if resume_cursor is not None and spec.mode != "add":
            staging_dir = _staging_of(self.data_dir, name, job_id)
            if not staging_dir.exists():
                raise ResumeError(
                    f"No staging directory for job '{job_id}' — the build cannot resume; restart the import."
                )
        source_fingerprint = importer.source_fingerprint(source, spec)
        if plan.source_fingerprint and plan.source_fingerprint != source_fingerprint:
            raise PlanMismatchError("The source changed after analysis; analyze it again before importing.")
        if plan.spec_fingerprint and plan.spec_fingerprint != spec.fingerprint():
            raise PlanMismatchError("The import settings changed after analysis; analyze again before importing.")
        verify_import_source(
            state_dir(self.data_dir),
            job_id,
            source_fingerprint=source_fingerprint,
            spec_fingerprint=spec.fingerprint(),
            importer=importer.format_name,
            importer_version=importer.importer_version,
            resume=resume_cursor is not None,
        )

        if spec.mode == "add":
            return self._run_add(
                importer, source, spec, plan, job_id, name, sinks, started_at, resume_cursor=resume_cursor
            )
        return self._run_build(
            importer,
            source,
            spec,
            plan,
            info,
            job_id,
            name,
            sinks,
            started_at,
            resume_cursor=resume_cursor,
        )

    # ------------------------------------------------------------------
    # create / overwrite: staged build + atomic promotion
    # ------------------------------------------------------------------

    def _run_build(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        info: DatasetInfo,
        job_id: str,
        name: str,
        sinks: Sequence[ProgressSink],
        started_at: float,
        resume_cursor: Cursor | None = None,
    ) -> ImportResult:
        staging_dir = _staging_of(self.data_dir, name, job_id)
        # Reserve staging for the whole build, including importer work between
        # flushes and promotion. Python imports need not have a JobStore entry.
        with dataset_mutation_lock(staging_dir):
            return self._run_build_locked(
                importer,
                source,
                spec,
                plan,
                info,
                job_id,
                name,
                sinks,
                started_at,
                resume_cursor,
            )

    def _run_build_locked(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        info: DatasetInfo,
        job_id: str,
        name: str,
        sinks: Sequence[ProgressSink],
        started_at: float,
        resume_cursor: Cursor | None = None,
    ) -> ImportResult:
        target_dir = self.library_dir / to_snake_case(name)
        if self.catalogue is not None:
            find_target(self.catalogue, name, spec.mode)
        elif spec.mode == "create" and target_dir.exists() and resume_cursor is None:
            raise SpecValidationError(
                f"Dataset '{target_dir.name}' already exists at '{target_dir}'. Use mode 'overwrite' or 'add'."
            )

        staging_dir = _staging_of(self.data_dir, name, job_id)
        staging_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.create_library:
            self.library_dir.mkdir(parents=True, exist_ok=True)
        self._assert_same_filesystem(staging_dir.parent, self.library_dir)

        resuming = resume_cursor is not None and staging_dir.exists()
        if resume_cursor is not None and not staging_dir.exists():
            raise ResumeError(
                f"No staging directory for job '{job_id}' — the build cannot resume; restart the import."
            )
        if resuming:
            # Continue inside the never-promoted staging dataset; boundary
            # flushes upsert, so the last (possibly replayed) bundle converges.
            dataset = Dataset(staging_dir)
            dataset.create_scalar_indexes()
        else:
            if self.catalogue is not None:
                # Pixano chooses the ID, whatever the source or the caller gives, and says when it was created:
                # the two name this incarnation for good (DATA-67).
                info.id = ""
                info.name = name
                info.creation_date = datetime.now(timezone.utc).isoformat()
            dataset = Dataset.create(staging_dir, info)
        ledger = IdLedger(spill_dir=staging_dir / ".ledger")
        table_counts: dict[str, int] = {}
        census = _MediaCensus()

        try:
            for cursor in self._stream(
                importer,
                source,
                spec,
                plan,
                dataset,
                ledger,
                table_counts,
                census,
                sinks,
                add_mode=resuming,  # resumed flushes upsert (at-least-once -> exactly-once)
                start_cursor=resume_cursor,
            ):
                if self.checkpoint is not None:
                    self.checkpoint(cursor, dict(table_counts))
                self._check_cancelled()
            self._finalize(dataset, spec, plan, importer, job_id, table_counts, census, sinks, add_mode=False)
        except _CancelledImport:
            ledger.close()
            shutil.rmtree(staging_dir, ignore_errors=True)  # cancel = deliberate: drop staging
            raise
        except BaseException:
            # Preserve staging: a crashed/failed build resumes from the last
            # committed flush (trash GC reclaims abandoned staging dirs).
            ledger.close()
            raise
        ledger.close()
        shutil.rmtree(staging_dir / ".ledger", ignore_errors=True)

        if self.catalogue is None:
            self._promote(staging_dir, target_dir, job_id, overwrite=spec.mode == "overwrite")
        else:
            target_dir = self._publish(self.catalogue, dataset, job_id, overwrite=spec.mode == "overwrite")
        Dataset.invalidate_caches(dataset.info.id)

        return ImportResult(
            dataset_id=dataset.info.id,
            dataset_path=target_dir,
            table_counts=dict(table_counts),
            job_id=job_id,
            manifest_path=None,
            duration_s=time.monotonic() - started_at,
            storage_mode=dataset.info.storage_mode,
        )

    def _publish(self, catalogue: Catalogue, dataset: Dataset, job_id: str, overwrite: bool) -> Path:
        """Put the staged dataset in the library, with its row; return its folder.

        An overwrite replaces the dataset that has its name now, if any. The new one has an ID of its own: it
        keeps the one of what it replaces once DATA-70 is reached.
        """
        replaced = catalogue.find_by_name(dataset.info.name) if overwrite else None
        folder = catalogue.folder_of(replaced) if replaced else None
        state = state_dir(self.data_dir)
        target = self.library_dir / dataset.id
        _Publication(
            catalogue,
            dataset_id=dataset.id,
            staging=dataset.path,
            target=target,
            replaced=folder,
            trash=state / "trash" / f"{folder.name if folder else dataset.id}-{job_id}",
            journal_file=state / "journal" / f"{job_id}.json",
        ).run(dataset, replaced.incarnation if replaced else None)
        if replaced:
            Dataset.invalidate_caches(replaced.id)
        return target

    def _promote(self, staging_dir: Path, target_dir: Path, job_id: str, overwrite: bool = True) -> None:
        """Atomically move the staged dataset into a library without a catalogue (journaled for overwrite)."""
        with dataset_mutation_lock(target_dir):
            if not overwrite and target_dir.exists():
                raise SpecValidationError(f"Dataset '{target_dir.name}' already exists; nothing was overwritten.")
            self._promote_locked(staging_dir, target_dir, job_id)

    def _promote_locked(self, staging_dir: Path, target_dir: Path, job_id: str) -> None:
        if not target_dir.exists():
            _rename_with_retry(staging_dir, target_dir)
            return

        trash_dir = state_dir(self.data_dir) / "trash" / f"{target_dir.name}-{job_id}"
        trash_dir.parent.mkdir(parents=True, exist_ok=True)
        journal_file = state_dir(self.data_dir) / "journal" / f"{job_id}.json"
        _write_journal(journal_file, {"target": str(target_dir), "staging": str(staging_dir), "trash": str(trash_dir)})
        _rename_with_retry(target_dir, trash_dir)
        _rename_with_retry(staging_dir, target_dir)
        shutil.rmtree(trash_dir, ignore_errors=True)
        journal_file.unlink(missing_ok=True)

    # ------------------------------------------------------------------
    # add: manifest + upserting flushes
    # ------------------------------------------------------------------

    def _run_add(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        job_id: str,
        name: str,
        sinks: Sequence[ProgressSink],
        started_at: float,
        resume_cursor: Cursor | None = None,
    ) -> ImportResult:
        if self.create_library:
            self.library_dir.mkdir(parents=True, exist_ok=True)
        open_dataset: Callable[[], Dataset]
        if self.catalogue is None:
            target_dir = self.library_dir / to_snake_case(name)
            if not target_dir.exists():
                raise SpecValidationError(f"Dataset '{target_dir.name}' does not exist; use mode 'create'.")
            open_dataset = partial(Dataset, target_dir)
        else:
            entry = find_target(self.catalogue, name, "add")
            assert entry is not None
            target_dir = self.catalogue.folder_of(entry)
            open_dataset = partial(self.catalogue.open, entry)
        with dataset_mutation_lock(target_dir):
            return self._run_add_locked(
                importer, source, spec, plan, job_id, open_dataset(), sinks, started_at, resume_cursor
            )

    def _run_add_locked(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        job_id: str,
        dataset: Dataset,
        sinks: Sequence[ProgressSink],
        started_at: float,
        resume_cursor: Cursor | None = None,
    ) -> ImportResult:
        target_dir = dataset.path
        manifest_path = target_dir / "imports" / f"{job_id}.manifest.json"
        if manifest_path.is_file():
            # Resume: keep the original manifest so pre-import versions (the
            # rollback anchor) still describe the state before the FIRST run.
            manifest = ImportManifest.load(manifest_path)
            # The lock was released during interruption. The original anchor
            # cannot distinguish user edits made before this resumed attempt.
            manifest.rollback_safe = False
        elif resume_cursor is not None:
            # The manifest is written before anything else: this is not the dataset that the import began on.
            raise ResumeError(
                f"The dataset that job '{job_id}' was adding to was replaced since: nothing more was written. "
                "Start the import again to add its source to the new one."
            )
        else:
            manifest = ImportManifest(
                job_id=job_id,
                dataset_id=dataset.info.id,
                creation_date=dataset.info.creation_date,
                spec_fingerprint=spec.fingerprint(),
                plan_fingerprint=plan.plan_fingerprint,
                id_namespace=importer.effective_namespace(spec, source),
                importer_version=importer.importer_version,
                rollback_safe=True,
                pre_import_versions={name: dataset.open_table(name).version for name in dataset.info.tables},
            )
        # Its first write: refused when the dataset was replaced since it was found (IO-54).
        with dataset.write_lock():
            manifest.save(manifest_path)

        # Indexes make the upserting merge path scale past full-table scans.
        dataset.create_scalar_indexes()

        ledger = IdLedger()
        table_counts: dict[str, int] = {}
        census = _MediaCensus()
        try:
            for cursor in self._stream(
                importer,
                source,
                spec,
                plan,
                dataset,
                ledger,
                table_counts,
                census,
                sinks,
                add_mode=True,
                start_cursor=resume_cursor,
            ):
                if self.checkpoint is not None:
                    self.checkpoint(cursor, dict(table_counts))
                self._check_cancelled()
            self._finalize(dataset, spec, plan, importer, job_id, table_counts, census, sinks, add_mode=True)
        finally:
            ledger.close()

        with dataset.write_lock():
            manifest.post_import_versions = {name: dataset.open_table(name).version for name in dataset.info.tables}
            manifest.post_mutation_token = mutation_token(target_dir)
            manifest.save(manifest_path)
        Dataset.invalidate_caches(dataset.info.id)

        return ImportResult(
            dataset_id=dataset.info.id,
            dataset_path=target_dir,
            table_counts=dict(table_counts),
            job_id=job_id,
            manifest_path=manifest_path,
            duration_s=time.monotonic() - started_at,
            storage_mode=dataset.info.storage_mode,
        )

    # ------------------------------------------------------------------
    # Streaming + buffering
    # ------------------------------------------------------------------

    def _stream(
        self,
        importer: DatasetImporter,
        source: SourceRef,
        spec: ImportSpec,
        plan: ImportPlan,
        dataset: Dataset,
        ledger: IdLedger,
        table_counts: dict[str, int],
        census: "_MediaCensus",
        sinks: Sequence[ProgressSink],
        add_mode: bool = False,
        start_cursor: Cursor | None = None,
    ) -> Iterator[Cursor]:
        """Consume importer bundles through bounded buffers; yield committed cursors."""
        row_buffers: dict[str, list[LanceModel]] = {}
        buffered_rows = 0
        buffered_bytes = 0
        pending_cursor: Cursor | None = None

        def flush() -> None:
            nonlocal buffered_rows, buffered_bytes
            if not row_buffers:
                return
            self._flush_rows(dataset, row_buffers, ledger, table_counts, census, add_mode)
            row_buffers.clear()
            buffered_rows = 0
            buffered_bytes = 0
            self._emit_progress(sinks, plan, table_counts)

        for bundle in importer.iter_batches(source, spec, plan, cursor=start_cursor):
            has_arrow = False
            for table_name, payload in bundle.tables.items():
                if isinstance(payload, (pa.RecordBatch, pa.Table)):
                    has_arrow = True
                    # Arrow payloads are pre-batched by the importer: write through.
                    flush()
                    self._flush_arrow(dataset, table_name, payload, ledger, table_counts, census, add_mode)
                    self._emit_progress(sinks, plan, table_counts)
                    continue
                rows = payload if isinstance(payload, list) else [payload]
                if not rows:
                    continue
                row_buffers.setdefault(table_name, []).extend(rows)
                buffered_rows += len(rows)
                buffered_bytes += sum(_approx_row_bytes(row) for row in rows)

            pending_cursor = dict(bundle.cursor)
            # A cursor covers the whole bundle, including any row payloads
            # following an Arrow table. Never checkpoint a partial bundle.
            if has_arrow or buffered_rows >= self.flush_rows or buffered_bytes >= self.flush_bytes:
                flush()
                yield pending_cursor
                pending_cursor = None

        flush()
        if pending_cursor is not None:
            yield pending_cursor

    def _flush_rows(
        self,
        dataset: Dataset,
        buffers: dict[str, list[LanceModel]],
        ledger: IdLedger,
        table_counts: dict[str, int],
        census: "_MediaCensus",
        add_mode: bool,
    ) -> None:
        batch = {table: rows for table, rows in buffers.items() if rows}
        if not batch:
            return
        for table, rows in batch.items():
            _stamp_image_previews(dataset, table, rows)
            census.observe_rows(dataset, table, rows)

        if add_mode:
            # Upsert path: merge_records owns validation with upsert semantics.
            known = None if ledger_spilled(ledger) else ledger.known_ids(list(dataset.info.tables))
            dataset.merge_records(batch, check_integrity="raise", known_ids=known)
        else:
            # Fresh build: the ledger answers uniqueness and FK checks — no DB scans.
            pending_ids = {table: {row.id for row in rows if row.id} for table, rows in batch.items()}
            known_ids = _LedgerKnownIds(ledger, list(dataset.info.tables))
            for table_name in dataset._table_insert_order(list(batch.keys())):
                validate_batch(
                    table_name,
                    batch[table_name],
                    known_ids,  # type: ignore[arg-type]
                    dataset,
                    raise_or_warn="raise",
                    pending_ids=pending_ids,
                    fk_lookup=ledger.fk_lookup,
                )
            # Importers construct rows with correct timestamps (explicit values
            # from the source, else construction-time defaults) — don't restamp,
            # so re-imported exports keep their original created_at/updated_at.
            dataset.add_records(batch, check_integrity="none", stamp_timestamps=False)

        for table, rows in batch.items():
            ledger.add(table, [row.id for row in rows if row.id])
            table_counts[table] = table_counts.get(table, 0) + len(rows)

    def _flush_arrow(
        self,
        dataset: Dataset,
        table_name: str,
        payload: pa.RecordBatch | pa.Table,
        ledger: IdLedger,
        table_counts: dict[str, int],
        census: "_MediaCensus",
        add_mode: bool,
    ) -> None:
        arrow_table = pa.Table.from_batches([payload]) if isinstance(payload, pa.RecordBatch) else payload
        if arrow_table.num_rows == 0:
            return
        census.observe_arrow(dataset, table_name, arrow_table)
        ids = [str(id) for id in arrow_table.column("id").to_pylist() if id]

        # First-batch canary: round-trip one row through Pydantic so a mistyped
        # or misnamed column fails on the first flush, not rows later.
        if table_name not in self._canaried_tables:
            self._canaried_tables.add(table_name)
            schema_cls = dataset.info.tables.get(table_name)
            if schema_cls is not None:
                try:
                    schema_cls.model_validate(arrow_table.slice(0, 1).to_pylist()[0])
                except Exception as exc:
                    raise SpecValidationError(
                        f"Arrow batch for table '{table_name}' does not match the schema: {exc}"
                    ) from None

        # Cross-flush duplicate detection stays ledger-based (no DB scans);
        # vectorized FK/id checks run through validate_arrow_batch.
        duplicate_ids = [id for id, found in ledger.fk_lookup(table_name, set(ids)).items() if found]
        if duplicate_ids and not add_mode:
            raise JobStateError(
                f"Duplicate ids across flushes in table '{table_name}': {sorted(duplicate_ids)[:5]} ..."
            )
        validate_arrow_batch(
            table_name,
            arrow_table,
            {},
            dataset,
            raise_or_warn="raise",
            fk_lookup=dataset.find_ids_in_table if add_mode else ledger.fk_lookup,
        )

        if add_mode:
            dataset.merge_records({table_name: arrow_table}, check_integrity="none")
        else:
            table = dataset.open_table(table_name)
            table.add(dataset._with_timestamp_columns(table, arrow_table))
        ledger.add(table_name, ids)
        table_counts[table_name] = table_counts.get(table_name, 0) + arrow_table.num_rows

    # ------------------------------------------------------------------
    # Finalize
    # ------------------------------------------------------------------

    def _finalize(
        self,
        dataset: Dataset,
        spec: ImportSpec,
        plan: ImportPlan,
        importer: DatasetImporter,
        job_id: str,
        table_counts: dict[str, int],
        census: "_MediaCensus",
        sinks: Sequence[ProgressSink],
        add_mode: bool,
    ) -> None:
        dataset.create_scalar_indexes()
        with dataset.write_lock():
            for table_name in dataset.info.tables:
                try:
                    dataset.open_table(table_name).optimize()
                except Exception as exc:
                    logger.warning("optimize() failed on table '%s': %s", table_name, exc)

            storage_mode = census.storage_mode(existing=dataset.info.storage_mode if add_mode else None)
            if storage_mode is not None:
                dataset.info.storage_mode = storage_mode
                dataset.info.to_json(dataset._info_file)

        provenance_file = dataset.path / "imports" / f"{job_id}.json"
        # Never the folders above it: a library that was lost stays so (ARCH-63).
        provenance_file.parent.mkdir(exist_ok=True)
        provenance_file.write_text(
            json.dumps(
                {
                    "job_id": job_id,
                    "format": plan.format,
                    "importer_version": importer.importer_version,
                    "spec_fingerprint": spec.fingerprint(),
                    "plan_fingerprint": plan.plan_fingerprint,
                    "id_namespace": spec.ids.namespace or "",
                    "table_counts": table_counts,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

        total = plan.totals.records
        done = table_counts.get(SchemaGroup.RECORD.value, 0)
        for sink in sinks:
            sink.emit(
                ProgressEvent(phase="finalize", done=done, total=total, table_counts=dict(table_counts), final=True)
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _emit_progress(self, sinks: Sequence[ProgressSink], plan: ImportPlan, table_counts: dict[str, int]) -> None:
        done = table_counts.get(SchemaGroup.RECORD.value, 0)
        for sink in sinks:
            sink.emit(
                ProgressEvent(phase="ingest", done=done, total=plan.totals.records, table_counts=dict(table_counts))
            )

    def rollback(self, dataset: Dataset, job_id: str) -> dict[str, int]:
        """Restore an uninterrupted add import only when nothing has changed since.

        Every table and historical version is checked before the first restore.
        The shared writer lock excludes cooperative API, CLI and Python writers
        until the complete restore and metadata update have finished.

        Args:
            dataset: The dataset that the import added to.
            job_id: The import.

        Raises:
            JobStateError: The import cannot be rolled back, and nothing was changed.
            DatasetReplacedError: The dataset was replaced or deleted since it was opened.
        """
        with dataset.write_lock():
            self._rollback_locked(dataset, job_id)
        Dataset.invalidate_caches(dataset.info.id)
        return {}

    def _rollback_locked(self, dataset: Dataset, job_id: str) -> None:
        target_dir = dataset.path
        manifest_path = target_dir / "imports" / f"{job_id}.manifest.json"
        if not manifest_path.is_file():
            raise JobStateError(f"No import manifest for job '{job_id}' — only add-mode imports roll back.")
        manifest = ImportManifest.load(manifest_path)
        if not manifest.rollback_safe:
            raise JobStateError(
                f"Job '{job_id}' cannot be rolled back safely: legacy or resumed imports may include other edits."
            )
        if not manifest.post_import_versions:
            raise JobStateError(f"Job '{job_id}' did not complete; rollback is unavailable.")
        expected_tables = set(manifest.post_import_versions)
        if (
            (dataset.info.id, dataset.info.creation_date) != (manifest.dataset_id, manifest.creation_date)
            or set(manifest.pre_import_versions) != expected_tables
            or set(dataset.info.tables) != expected_tables
            or set(dataset._db_connection.list_tables().tables) != expected_tables
            or not manifest.post_mutation_token
            or mutation_token(target_dir) != manifest.post_mutation_token
        ):
            raise JobStateError(f"Dataset changed since job '{job_id}'; rollback refused without changing any data.")
        tables = {}
        for name, version in manifest.post_import_versions.items():
            table = dataset.open_table(name)
            table.checkout_latest()
            if table.version != version:
                raise JobStateError(
                    f"Table '{name}' changed since job '{job_id}'; rollback refused without changing any data."
                )
            tables[name] = table
        # Checking out snapshots is read-only. Do it for ALL tables first, so
        # an expired/missing anchor cannot leave a partially restored dataset.
        for name, table in tables.items():
            try:
                table.checkout(manifest.pre_import_versions[name])
            except Exception as error:
                raise JobStateError(
                    f"Rollback version for table '{name}' is unavailable; no data was changed."
                ) from error
        mark_dataset_mutated(target_dir)
        for name, table in tables.items():
            table.restore()
            dataset.wrote(name)
        self._restamp_storage_mode(dataset)
        manifest_path.unlink(missing_ok=True)

    def _restamp_storage_mode(self, dataset: Dataset) -> None:
        """Re-derive storage_mode from the remaining view rows (cheap count pushdowns)."""
        has_embedded = has_uri = False
        for group_tables in (dataset.info.groups.get(SchemaGroup.VIEW, set()),):
            for name in group_tables:
                table = dataset.open_table(name)
                if "uri" not in table.schema.names:
                    continue
                if table.count_rows("uri = ''"):
                    has_embedded = True
                if table.count_rows("uri != ''"):
                    has_uri = True
        if has_embedded and has_uri:
            dataset.info.storage_mode = "mixed"
        elif has_uri:
            dataset.info.storage_mode = "filesystem"
        elif has_embedded:
            dataset.info.storage_mode = "embedded"
        dataset.info.to_json(dataset._info_file)

    def _check_cancelled(self) -> None:
        if self.cancel_check is not None and self.cancel_check():
            raise _CancelledImport("Import cancelled.")

    def _assert_same_filesystem(self, staging_parent: Path, library_dir: Path) -> None:
        if staging_parent.stat().st_dev != library_dir.stat().st_dev:
            raise UnsupportedStorageError(
                "The staging area (<data_dir>/.pixano) and library/ must be on the same filesystem "
                "for atomic dataset promotion."
            )


def ledger_spilled(ledger: IdLedger) -> bool:
    """Whether the ledger has spilled to SQLite (its in-memory snapshot is gone)."""
    return ledger._connection is not None


def _approx_row_bytes(row: LanceModel) -> int:
    size = 64  # rough per-row overhead
    for attribute in ("raw_bytes", "blob", "preview", "content"):
        value = getattr(row, attribute, None)
        if isinstance(value, (bytes, str)):
            size += len(value)
    return size


def _stamp_image_previews(dataset: Dataset, table_name: str, rows: list[LanceModel]) -> None:
    """Stamp 64x64 PNG grid thumbnails on embedded image rows (spec finalize step).

    Runs at flush time so every importer inherits it. A corrupt image skips its
    thumbnail — the grid shows no preview, the import never fails. Video posters
    are the P3.5 ffmpeg work; the Arrow flush path (first used by LeRobot) is
    covered there too.
    """
    schema = dataset.info.tables.get(table_name)
    if schema is None or not (is_image(schema) or is_sequence_frame(schema)):
        return
    sequence = is_sequence_frame(schema)
    for row in rows:
        # The browse grid shows ONE preview per record/view (the first frame);
        # stamping all 400+ frames of an episode is pure GIL burn in the import
        # thread that starves concurrent API requests.
        if sequence and getattr(row, "frame_index", 0) != 0:
            continue
        raw_bytes = getattr(row, "raw_bytes", b"")
        if not raw_bytes or row.preview:
            continue
        try:
            with PIL.Image.open(io.BytesIO(raw_bytes)) as pil_image:
                row.preview = _generate_preview(pil_image)
            row.preview_format = "png"
        except Exception:  # noqa: BLE001 - a bad image must never fail the import
            continue


class _MediaCensus:
    """Tracks whether view rows carry embedded bytes, URIs, or both (spec §6)."""

    def __init__(self) -> None:
        self.saw_embedded = False
        self.saw_uri = False

    def observe_rows(self, dataset: Dataset, table_name: str, rows: list[LanceModel]) -> None:
        if not self._is_view_table(dataset, table_name):
            return
        for row in rows:
            if getattr(row, "raw_bytes", b""):
                self.saw_embedded = True
            if getattr(row, "uri", ""):
                self.saw_uri = True

    def observe_arrow(self, dataset: Dataset, table_name: str, arrow_table: pa.Table) -> None:
        if not self._is_view_table(dataset, table_name):
            return
        names = set(arrow_table.schema.names)
        if "raw_bytes" in names:
            lengths = pc.binary_length(arrow_table.column("raw_bytes").combine_chunks())
            if pc.any(pc.greater(lengths, 0)).as_py():
                self.saw_embedded = True
        if "uri" in names:
            lengths = pc.utf8_length(arrow_table.column("uri").combine_chunks())
            if pc.any(pc.greater(lengths, 0)).as_py():
                self.saw_uri = True

    def storage_mode(
        self, existing: 'Literal["filesystem", "embedded", "mixed"] | None' = None
    ) -> 'Literal["filesystem", "embedded", "mixed"] | None':
        if not self.saw_embedded and not self.saw_uri:
            return None  # no view media observed: leave the stored mode untouched
        observed: Literal["filesystem", "embedded", "mixed"] = (
            "mixed" if (self.saw_embedded and self.saw_uri) else ("embedded" if self.saw_embedded else "filesystem")
        )
        if existing is None:
            return observed
        return observed if existing == observed else "mixed"

    @staticmethod
    def _is_view_table(dataset: Dataset, table_name: str) -> bool:
        schema_cls = dataset.info.tables.get(table_name)
        if schema_cls is None:
            return False
        try:
            return schema_to_group(schema_cls) == SchemaGroup.VIEW and is_view(schema_cls)
        except ValueError:
            return False
