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
  :func:`replay_journals`); ``add`` keeps an
  :class:`~pixano.datasets.import_record.ImportRecord` in the catalogue *before*
  the first write and routes every flush through the upserting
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
from collections.abc import Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal, Sequence

import PIL.Image
import pyarrow as pa
import pyarrow.compute as pc
import shortuuid
from lancedb.pydantic import LanceModel
from lancedb.table import LanceTable
from s3path import S3Path

from pixano.datasets.contents import Incarnation
from pixano.datasets.dataset import Dataset
from pixano.datasets.dataset_info import LAYOUT_VERSION, DatasetInfo
from pixano.datasets.description import Description
from pixano.datasets.import_record import ImportRecord
from pixano.datasets.locking import dataset_mutation_lock
from pixano.datasets.utils.errors import (
    DatasetNotFoundError,
    DatasetSpecVersionError,
    NameTakenError,
    require_library,
    unless_library_lost,
)
from pixano.datasets.utils.integrity import validate_arrow_batch, validate_batch
from pixano.datasets.utils.names import checked_name
from pixano.schemas import SchemaGroup, is_image, is_sequence_frame, is_view, schema_to_group
from pixano.schemas.views.image import _generate_preview
from pixano.utils import to_snake_case
from pixano.utils.python import to_sql_list

from .errors import JobStateError, PlanMismatchError, ResumeError, SpecValidationError, UnsupportedStorageError
from .ids import IdLedger, namespace_prefix
from .importer import Cursor, DatasetImporter, SourceRef
from .plan import ImportPlan, fingerprint
from .progress import ProgressEvent, ProgressSink
from .source_fingerprint import verify_import_source
from .spec import ImportSpec, kind_of_view


if TYPE_CHECKING:
    from pixano.db import Catalogue, CatalogueEntry


logger = logging.getLogger(__name__)

# How many views at a time a census reads the bytes of.
_CENSUS_BATCH = 16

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


def find_target(catalogue: Catalogue, name: str, mode: str) -> CatalogueEntry | None:
    """The dataset that an import means by its name, letter for letter (IO-53, IO-147).

    Asked before the import starts, and again by the import: another may have taken the name meanwhile.

    Returns:
        The dataset, which an `overwrite` replaces if there is one. None for a `create`.

    Raises:
        SpecValidationError: It is no name: it is empty, or holds a control character.
        NameTakenError: A `create`, and a dataset has this name.
        DatasetNotFoundError: An `add`, and no dataset has it.
        DatasetSpecVersionError: An `add`, and the layout of the dataset is of another version than the one that
            this release opens. An `overwrite` replaces it all the same (DATA-65).
    """
    try:
        checked_name(name)
    except ValueError as error:
        raise SpecValidationError(f"dataset.name {error}.") from None
    found = catalogue.find_by_name(name)
    if mode == "create" and found is not None:
        raise NameTakenError(name)
    if mode == "add" and found is None:
        raise DatasetNotFoundError(name)
    if mode == "add" and found is not None and found.spec_version != LAYOUT_VERSION:
        raise DatasetSpecVersionError(name, found.spec_version, LAYOUT_VERSION)
    return found


def spec_to_read_with(importer: DatasetImporter, spec: ImportSpec, dataset: DatasetInfo | None) -> ImportSpec:
    """The spec that an importer reads its source with.

    That of the import, but for an `add` import that declares no schema, of a format that has none of its own:
    it takes the schema of its dataset, as if it had declared it (IO-151). The import stays the one of its own
    spec, whose fingerprint tells whether its settings changed (IO-19).

    Args:
        importer: The importer.
        spec: The spec of the import.
        dataset: The dataset that an `add` import fills, as the catalogue describes it. None without one.
    """
    if dataset is None or spec.mode != "add" or spec.declares_schema or importer.supplies_schema:
        return spec
    return spec.with_schema_of(dataset)


def importer_identity(importer: DatasetImporter) -> tuple[str, str]:
    """The format and the version of an importer, by which a plan is held to it (IO-19).

    A plug-in that gives an empty version has the one of a plug-in that gives none: a plan with an empty version names
    no importer that can be verified.
    """
    return importer.format_name, importer.importer_version or DatasetImporter.importer_version


def dataset_to_fill(catalogue: Catalogue, name: str, spec: ImportSpec) -> DatasetInfo | None:
    """What the catalogue says of the dataset that an `add` import fills, by the name that the import gives.

    Returns:
        None for another import, and for a dataset that is not there or that this release does not open: the
        import is refused when it starts (`find_target`), and its source can be analyzed all the same.
    """
    if spec.mode != "add":
        return None
    try:
        checked_name(name)
    except ValueError:  # no dataset has it, and a database cannot even be asked for some
        return None
    found = catalogue.find_by_name(name)
    listed = catalogue.describe(found.id) if found is not None and found.spec_version == LAYOUT_VERSION else None
    return None if listed is None else listed.info


def _schema_of(importer: DatasetImporter, source: SourceRef, read_with: ImportSpec) -> dict[str, Any]:
    """The schema that an importer gives the rows of a source, as a plan shows it."""
    from pixano.datasets.dataset_schema import serialize_dataset_info_schema

    return serialize_dataset_info_schema(importer.resolve_info(read_with, source))


def _require_schema_of_plan(schema: dict[str, Any], plan: ImportPlan) -> None:
    """Refuse an `add` import that takes the schema of its dataset, when its plan shows another one (IO-19).

    The dataset was made, or replaced, since the source was analyzed: the import would write other records than
    those of the plan.

    Args:
        schema: The schema of the dataset, as the importer reads the source with it.
        plan: The plan that the import runs.

    Raises:
        PlanMismatchError: The two schemas differ. Nothing was written.
    """
    if fingerprint(schema) != plan.schema_fingerprint:
        raise PlanMismatchError(
            "The dataset does not have the schema that the plan shows: it changed after analysis, or the plan was "
            "made without it. Analyze again before importing, in Python with the `catalogue` of the library."
        )


def _views_added(dataset: Dataset, namespace: str) -> tuple[dict[str, str], dict[str, set[str]]]:
    """The views that the imports of an id namespace added: the kind of each, and the names of those of each record.

    Both are empty when the dataset has all these views.
    """
    # A plug-in may give no name to its views: such a row says nothing.
    of_source = f"starts_with(record_id, '{namespace_prefix(namespace)}-') AND logical_name != ''"
    unknown = f"logical_name NOT IN {to_sql_list(sorted(dataset.info.views))}" if dataset.info.views else "true"
    tables = {name: schema for name, schema in dataset.info.tables.items() if is_view(schema)}
    if not any(dataset.open_table(name).count_rows(f"{of_source} AND {unknown}") for name in tables):
        return {}, {}
    kinds: dict[str, str] = {}
    of_records: dict[str, set[str]] = {}
    for name, schema in tables.items():
        rows = dataset.open_table(name).search(None).select(["record_id", "logical_name"]).where(of_source)
        # Once each: a video has a row per frame.
        for row in rows.limit(None).to_arrow().group_by(["record_id", "logical_name"]).aggregate([]).to_pylist():
            kinds[row["logical_name"]] = kind_of_view(schema) or schema.__name__
            of_records.setdefault(row["record_id"], set()).add(row["logical_name"])
    return kinds, of_records


def why_added_already(dataset: Dataset, importer: DatasetImporter, source: SourceRef, spec: ImportSpec) -> str:
    """Why a source cannot be read as its dataset is: a former import added it with other views (IO-54).

    An `add` import took the folders of its source for views before IO-151, and one that declares views still does.
    Read otherwise, the same files have other ids, and each record would be added a second time. The rows of the
    dataset say it, and not the source alone, whose folders may have changed since. Other sources may have its name,
    and so its id namespace: the ids that it gives its records tell which rows are its own.

    Args:
        dataset: The dataset that an `add` import fills, and whose schema it takes.
        importer: The importer.
        source: The source.
        spec: The spec of the import.

    Returns:
        What to tell the person. Empty when nothing would be added a second time.
    """
    namespace = importer.effective_namespace(spec, source)
    kinds, of_records = _views_added(dataset, namespace)
    own = set(dataset.info.views)

    def reason(names: set[str], if_the_same: str) -> str:
        # Another source comes first: with the views of the first one, its files would replace those of the same names.
        return (
            f"A source with the id namespace '{namespace}' was added already, with views that the dataset "
            f"'{dataset.info.name}' does not have: {', '.join(sorted(names - own))}. If this is another source of the "
            "same name, which was never added, give it another `ids.namespace`, or its files could replace those of "
            f"the first. If it is the same source, {if_the_same}"
        )

    def added_with(names: set[str]) -> str:
        # All of them, and not the missing ones alone: the views that an import declares decide the ids of its records.
        declared = json.dumps({"views": {name: kinds[name] for name in sorted(names)}}, ensure_ascii=False)
        return reason(
            names,
            "its records would be added a second time, read as the dataset is. To import it as before, declare all "
            f"the views that it was added with: `schema` is {declared}.",
        )

    if not kinds:
        return ""
    ids = importer.record_ids(source, spec_to_read_with(importer, spec, dataset.info))
    if ids is None:
        return added_with(set(kinds))
    as_the_dataset_is = {id for id in ids if of_records.get(id, set()) & own}
    if as_the_dataset_is == ids:
        return ""
    otherwise = {id for id, names in of_records.items() if names - own}
    of_folders = importer.view_names(source, spec) & set(kinds)
    of_its_records = {name for id in ids for name in of_records.get(id, set())}
    is_readable = True
    # A folder tells its view, and the source may have got files since. Records tell theirs when all are there:
    # two sources can share the id of one.
    for names, is_former in ((of_folders, any), (of_its_records, all)):
        if names <= own:
            continue
        before = importer.record_ids(source, spec.with_views({name: kinds[name] for name in sorted(names)}))
        if before is None:
            is_readable = False
        elif is_former(id in otherwise for id in before):
            return added_with(names)
    if as_the_dataset_is and is_readable:
        return ""
    missing = (of_folders | of_its_records) - own
    if not missing:
        # Its folders may all have another name now: the ids of its records hold none.
        with_its_folders = importer.record_ids(source, spec.with_views({}))
        renamed = otherwise if with_its_folders is None else otherwise & with_its_folders  # refused when in doubt
        missing = {name for id in renamed for name in of_records[id]} - own
    if not missing:
        return ""
    return reason(
        missing,
        "its files or its folders changed since, and its records could be added a second time. Import what is new "
        "alone, with another `ids.namespace`.",
    )


def is_same_folder(one: Path, other: Path) -> bool:
    """Whether two paths lead to one local folder, which may be missing yet."""
    if one.resolve() == other.resolve():
        return True
    try:
        return one.samefile(other)  # by names that differ in their case only, on a disk that ignores it
    except OSError:
        return False


def _require_library_of(data_dir: Path, catalogue: Catalogue) -> None:
    """Refuse the catalogue of another library than that of the data directory, before anything is written.

    An import would put the folder in one library and its row in the other, and an overwrite would delete what it
    replaces.

    Raises:
        ValueError: The two are not of the same library.
    """
    library = catalogue.library_dir
    if isinstance(library, S3Path) or not is_same_folder(data_dir / "library", library):
        # Without their paths: the failure of a job is read through the API, which names none (API-100).
        raise ValueError(
            "The catalogue is that of another library than `library/` in the data directory of the import."
        )


def replay_journals(data_dir: Path, catalogue: Catalogue) -> None:
    """Finish what a crash cut off as a dataset was put in the library (idempotent; run at engine and server start).

    Args:
        data_dir: The Pixano data directory.
        catalogue: The catalogue of its library.

    Raises:
        ValueError: The catalogue is that of another library.
    """
    _require_library_of(data_dir, catalogue)
    journal_dir = state_dir(data_dir) / "journal"
    if not journal_dir.is_dir():
        return
    for journal_file in sorted(journal_dir.glob("*.json")):
        try:
            journal = json.loads(journal_file.read_text(encoding="utf-8"))
            _Publication.of_journal(journal_file, journal, catalogue).settle()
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

    def run(self, dataset: Dataset, imported: ImportRecord, replacing: Incarnation | None) -> None:
        """Move the dataset into the library, or leave everything as it was.

        Args:
            dataset: The dataset, open in its staging.
            imported: What the import leaves in it.
            replacing: The one that it replaces.

        Raises:
            NameTakenError: Another dataset took its name meanwhile.
            DatasetReplacedError: What it replaces was itself replaced or deleted meanwhile.
        """
        with dataset_mutation_lock(self.target), self._replaced_lock():
            self._write_journal()
            try:
                with self.catalogue.adding(dataset, self.target.name, replacing=replacing, imported=imported):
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
        catalogue: Catalogue,
        flush_rows: int = DEFAULT_FLUSH_ROWS,
        flush_bytes: int = DEFAULT_FLUSH_BYTES,
        checkpoint: Callable[[Cursor, dict[str, int]], None] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        create_library: bool = True,
    ):
        """Initialize the engine for a data directory.

        Args:
            data_dir: The Pixano data directory (holds ``library/`` and ``.pixano/``).
            catalogue: The catalogue of the library. It finds the dataset of a name, letter for letter,
                and gets the rows of each one that an import makes, in a folder named after its ID
                (DATA-32, DATA-67): without them, nothing could open the dataset (DATA-36).
            flush_rows: Row threshold triggering a buffer flush.
            flush_bytes: Approximate byte threshold triggering a buffer flush.
            checkpoint: Called after each committed flush with (cursor, table_counts).
            cancel_check: Polled at flush boundaries; True aborts the job.
            create_library: Set the library up when no import and no server did yet: its folder, and a
                record of it in the production database. With that record, a library that is missing was
                lost, and the import is refused rather than make another in its place (ARCH-63). The
                server and the ``pixano data`` commands say no: they set it up themselves.

        Raises:
            UnsupportedStorageError: The data directory is not a local folder.
            ValueError: The catalogue is that of another library.
        """
        if not isinstance(data_dir, Path) or isinstance(data_dir, S3Path):
            raise UnsupportedStorageError("Import jobs require a local filesystem data directory.")
        _require_library_of(data_dir, catalogue)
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
        required = not self.create_library or self.catalogue.is_library_set_up()
        with unless_library_lost(self.library_dir, required=required):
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
        # Another importer, or version of it, may read the source in another way, or refuse it: the plan does not say
        # what it would write. One that gives no version was saved by a release that let a plug-in leave it out
        # (`analyze` fills it in). A resume is held to the importer that it began with (`verify_import_source`).
        reads_with = importer_identity(importer)
        if resume_cursor is None and (plan.format, plan.importer_version) != reads_with:
            made_with = f"version {plan.importer_version}" if plan.importer_version else "an unknown version"
            raise PlanMismatchError(
                f"This plan was made with {made_with} of the importer '{plan.format}', and the import would use "
                f"version {reads_with[1]} of '{reads_with[0]}'. Analyze again before importing."
            )
        # Read as analyze read it, or the two would not find the same files.
        read_with = spec_to_read_with(importer, spec, dataset_to_fill(self.catalogue, name, spec))
        # What describes the rows of the import, and may change while it is interrupted: the dataset that it makes, as
        # the caller describes it, or the schema that it takes from the one that it adds to (IO-62).
        described_by = "" if spec.mode == "add" else _fingerprint_of(info)
        if read_with is not spec:
            schema = _schema_of(importer, source, read_with)
            described_by = fingerprint(schema)
            if resume_cursor is None:
                _require_schema_of_plan(schema, plan)
        source_fingerprint = importer.source_fingerprint(source, read_with)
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
            dataset_name=name,
            dataset_fingerprint=described_by,
            adds=spec.mode == "add",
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
        staging_dir = _staging_of(self.data_dir, name, job_id)
        if resume_cursor is not None and not staging_dir.exists():
            raise ResumeError(
                f"No staging directory for job '{job_id}' — the build cannot resume; restart the import."
            )
        find_target(self.catalogue, name, spec.mode)

        staging_dir.parent.mkdir(parents=True, exist_ok=True)
        if self.create_library:
            self.catalogue.set_up_library()
        self._assert_same_filesystem(staging_dir.parent, self.library_dir)

        resuming = resume_cursor is not None
        # Pixano chooses the ID, whatever the source or the caller gives, and says when it was created: the two
        # name this incarnation for good (DATA-67).
        info.id = shortuuid.uuid()
        info.name = name
        info.creation_date = datetime.now(timezone.utc).isoformat()
        if resuming:
            # Continue inside the never-promoted staging dataset; boundary
            # flushes upsert, so the last (possibly replayed) bundle converges.
            # What it is comes from the caller, who says of it what the first run said
            # (`verify_import_source`): no catalogue knew it.
            dataset = Dataset.open_draft(staging_dir, info)
            dataset.create_scalar_indexes()
        else:
            dataset = Dataset.create(staging_dir, info)
        ledger = IdLedger(spill_dir=staging_dir / ".ledger")
        table_counts: dict[str, int] = {}
        census = _MediaCensus.of(dataset) if resuming else _MediaCensus()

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
            self._finalize(dataset, plan, table_counts, census, sinks, add_mode=False)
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

        imported = replace(
            self._record_of(importer, source, spec, plan, job_id),
            table_counts=dict(table_counts),
            resumed=resume_cursor is not None,
        )
        target_dir = self._publish(dataset, imported, overwrite=spec.mode == "overwrite")
        Dataset.invalidate_caches(dataset.info.id)

        return ImportResult(
            dataset_id=dataset.info.id,
            dataset_path=target_dir,
            table_counts=dict(table_counts),
            job_id=job_id,
            duration_s=time.monotonic() - started_at,
            storage_mode=dataset.info.storage_mode,
        )

    @staticmethod
    def _record_of(
        importer: DatasetImporter, source: SourceRef, spec: ImportSpec, plan: ImportPlan, job_id: str
    ) -> ImportRecord:
        """What an import leaves in the catalogue as it begins (IO-54, IO-60)."""
        return ImportRecord(
            job_id=job_id,
            format=plan.format,
            importer_version=importer.importer_version,
            spec_fingerprint=spec.fingerprint(),
            plan_fingerprint=plan.plan_fingerprint,
            named_namespace=spec.ids.namespace or "",
            id_namespace=importer.effective_namespace(spec, source),
        )

    def _publish(self, dataset: Dataset, imported: ImportRecord, overwrite: bool) -> Path:
        """Put the staged dataset in the library, with its row; return its folder.

        An overwrite replaces the dataset that has its name now, if any. The new one has an ID of its own: it
        keeps the one of what it replaces once DATA-70 is reached.
        """
        replaced = self.catalogue.find_by_name(dataset.info.name) if overwrite else None
        folder = self.catalogue.folder_of(replaced) if replaced else None
        state = state_dir(self.data_dir)
        target = self.library_dir / dataset.id
        _Publication(
            self.catalogue,
            dataset_id=dataset.id,
            staging=dataset.path,
            target=target,
            replaced=folder,
            trash=state / "trash" / f"{folder.name if folder else dataset.id}-{imported.job_id}",
            journal_file=state / "journal" / f"{imported.job_id}.json",
        ).run(dataset, imported, replaced.incarnation if replaced else None)
        if replaced:
            Dataset.invalidate_caches(replaced.id)
        return target

    # ------------------------------------------------------------------
    # add: import record + upserting flushes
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
        entry = find_target(self.catalogue, name, "add")
        assert entry is not None
        require_library(self.library_dir)  # it holds the dataset: there is none to make
        with dataset_mutation_lock(self.catalogue.folder_of(entry)):
            dataset = self.catalogue.open(entry)
            return self._run_add_locked(
                importer, source, spec, plan, job_id, dataset, sinks, started_at, resume_cursor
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
        read_with = spec_to_read_with(importer, spec, dataset.info)
        # What undoes the import is written before its first row, and refused when the dataset was replaced since it
        # was found (IO-54).
        with dataset.write_lock():
            if read_with is not spec:  # again, now that nobody else writes
                _require_schema_of_plan(_schema_of(importer, source, read_with), plan)
                # The plan may be older than the import that added this source.
                if added := why_added_already(dataset, importer, source, spec):
                    raise PlanMismatchError(added)
            before = self.catalogue.find_import(dataset.incarnation, job_id)
            if before is not None:
                # Resume: the versions before the FIRST run are still what a rollback restores. But the lock was
                # released in between, and nothing tells the edits made meanwhile from the rows of the import.
                imported = replace(before, resumed=True)
            elif resume_cursor is not None:
                # It is written before anything else: this is not the dataset that the import began on.
                raise ResumeError(
                    f"The dataset that job '{job_id}' was adding to was replaced since: nothing more was written. "
                    "Start the import again to add its source to the new one."
                )
            else:
                imported = replace(
                    self._record_of(importer, source, spec, plan, job_id), versions_before=_table_versions(dataset)
                )
            self.catalogue.save_import(dataset.incarnation, imported)

        # Indexes make the upserting merge path scale past full-table scans.
        dataset.create_scalar_indexes()

        ledger = IdLedger()
        table_counts: dict[str, int] = {}
        census = _MediaCensus()
        try:
            for cursor in self._stream(
                importer,
                source,
                read_with,
                plan,
                dataset,
                ledger,
                table_counts,
                census,
                sinks,
                add_mode=True,
                keep_attributes=read_with is not spec,
                start_cursor=resume_cursor,
            ):
                if self.checkpoint is not None:
                    self.checkpoint(cursor, dict(table_counts))
                self._check_cancelled()
            self._finalize(dataset, plan, table_counts, census, sinks, add_mode=True)
        finally:
            ledger.close()

        with dataset.write_lock():
            imported = replace(
                imported,
                table_counts=dict(table_counts),
                versions_after=_table_versions(dataset),
                revision_after=dataset.description.revision,
            )
            self.catalogue.save_import(dataset.incarnation, imported)
        Dataset.invalidate_caches(dataset.info.id)

        return ImportResult(
            dataset_id=dataset.info.id,
            dataset_path=dataset.path,
            table_counts=dict(table_counts),
            job_id=job_id,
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
        keep_attributes: bool = False,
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
            self._flush_rows(dataset, row_buffers, ledger, table_counts, census, add_mode, keep_attributes)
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
        keep_attributes: bool,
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
            # People fill in, after an import, the attributes of the dataset that the source does not give: the same
            # import leaves them when it is repeated.
            dataset.merge_records(batch, check_integrity="raise", known_ids=known, keep_attributes=keep_attributes)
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
            table.add(dataset.as_plain_lists(table, dataset._with_timestamp_columns(table, arrow_table)))
        ledger.add(table_name, ids)
        table_counts[table_name] = table_counts.get(table_name, 0) + arrow_table.num_rows

    # ------------------------------------------------------------------
    # Finalize
    # ------------------------------------------------------------------

    def _finalize(
        self,
        dataset: Dataset,
        plan: ImportPlan,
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

            # Of all the views that the dataset holds, for an import that adds: those that were there, those that it
            # replaced, and none for a dataset that was empty.
            storage_mode = (_MediaCensus.of(dataset) if add_mode else census).storage_mode()
            if storage_mode is not None:
                dataset.set_storage_mode(storage_mode)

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
        imported = self.catalogue.find_import(dataset.incarnation, job_id)
        if imported is None or imported.versions_before is None:
            raise JobStateError(f"Nothing to restore for job '{job_id}' — only add-mode imports roll back, once.")
        if imported.resumed:
            raise JobStateError(
                f"Job '{job_id}' cannot be rolled back safely: resumed imports may include other edits."
            )
        if imported.versions_after is None:
            raise JobStateError(f"Job '{job_id}' did not complete; rollback is unavailable.")
        expected_tables = set(imported.versions_after)
        if (
            set(imported.versions_before) != expected_tables
            or set(dataset.info.tables) != expected_tables
            or set(dataset._db_connection.list_tables().tables) != expected_tables
            or dataset.description.revision != imported.revision_after
        ):
            raise JobStateError(f"Dataset changed since job '{job_id}'; rollback refused without changing any data.")
        tables = {}
        for name, version in imported.versions_after.items():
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
                table.checkout(imported.versions_before[name])
            except Exception as error:
                raise JobStateError(
                    f"Rollback version for table '{name}' is unavailable; no data was changed."
                ) from error
        for name, table in tables.items():
            table.restore()
            dataset.wrote(name)
        self._restamp_storage_mode(dataset)
        # The record stays, without what would undo the import again.
        self.catalogue.save_import(
            dataset.incarnation, replace(imported, versions_before=None, versions_after=None, revision_after=None)
        )

    def _restamp_storage_mode(self, dataset: Dataset) -> None:
        """Re-derive storage_mode from the remaining view rows."""
        storage_mode = _MediaCensus.of(dataset).storage_mode()
        if storage_mode is not None:
            dataset.set_storage_mode(storage_mode)

    def _check_cancelled(self) -> None:
        if self.cancel_check is not None and self.cancel_check():
            raise _CancelledImport("Import cancelled.")

    def _assert_same_filesystem(self, staging_parent: Path, library_dir: Path) -> None:
        if staging_parent.stat().st_dev != library_dir.stat().st_dev:
            raise UnsupportedStorageError(
                "The staging area (<data_dir>/.pixano) and library/ must be on the same filesystem "
                "for atomic dataset promotion."
            )


def _fingerprint_of(info: DatasetInfo) -> str:
    """The fingerprint of what the catalogue would say of a new dataset, but for its name.

    Of its rows, and not of some fields of the info: none can be forgotten here.
    """
    from pixano.db.descriptions import as_document

    return fingerprint(as_document(Description(info)))


def _table_versions(dataset: Dataset) -> dict[str, int]:
    """The version of each table of a dataset."""
    return {name: dataset.open_table(name).version for name in dataset.info.tables}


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

    @classmethod
    def of(cls, dataset: Dataset) -> "_MediaCensus":
        """The census of the views that a dataset holds, those that an import did not write included."""
        census = cls()
        for name in dataset.info.tables:
            if not cls._is_view_table(dataset, name):
                continue
            table = dataset.open_table(name)
            if not {"uri", "raw_bytes"} <= set(table.schema.names):
                continue
            census.saw_uri = census.saw_uri or table.count_rows("uri != ''") > 0
            census.saw_embedded = census.saw_embedded or cls._embeds_media(table)
        return census

    @staticmethod
    def _embeds_media(table: LanceTable) -> bool:
        """Whether a table of views holds the bytes of a medium. A view has a URI, or bytes, or neither."""
        # Not a condition on the bytes, which reads those of the whole table: a few rows at a time, up to the first
        # that has some. Those before it have none, and cost nothing.
        batches = table.search().where("uri = ''").select(["raw_bytes"]).to_batches(_CENSUS_BATCH)
        return any(pc.any(pc.greater(pc.binary_length(batch.column("raw_bytes")), 0)).as_py() for batch in batches)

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

    def storage_mode(self) -> 'Literal["filesystem", "embedded", "mixed"] | None':
        if not self.saw_embedded and not self.saw_uri:
            return None  # no view media observed: leave the stored mode untouched
        return "mixed" if (self.saw_embedded and self.saw_uri) else ("embedded" if self.saw_embedded else "filesystem")

    @staticmethod
    def _is_view_table(dataset: Dataset, table_name: str) -> bool:
        schema_cls = dataset.info.tables.get(table_name)
        if schema_cls is None:
            return False
        try:
            return schema_to_group(schema_cls) == SchemaGroup.VIEW and is_view(schema_cls)
        except ValueError:
            return False
