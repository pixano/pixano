# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The shared Python entry points behind the CLI and the REST API (spec §3.1).

``analyze`` and ``import_dataset`` are the whole public surface: the CLI
renders the returned :class:`ImportPlan` and calls ``import_dataset`` with a
tqdm sink; the REST layer does the same with a job-store sink.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from pydantic import ValidationError

from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.utils.errors import unless_library_lost


if TYPE_CHECKING:
    from pixano.datasets.dataset import Dataset
    from pixano.db import Catalogue

from .engine import (
    ImportEngine,
    ImportResult,
    dataset_to_fill,
    entry_to_fill,
    find_target,
    importer_identity,
    is_same_folder,
    spec_to_read_with,
)
from .errors import SpecValidationError
from .former_imports import why_added_already
from .importer import DatasetImporter, SourceRef
from .plan import AnalyzeLimits, ImportPlan, Provenance, fingerprint
from .progress import ProgressSink
from .registry import FORMATS
from .spec import ExportSpec, ImportSpec


logger = logging.getLogger(__name__)


def _resolve_importer(source: SourceRef, spec: ImportSpec, importer: DatasetImporter | None) -> DatasetImporter:
    if importer is not None:
        return importer
    if spec.format == "auto":
        data_format = FORMATS.detect(source)
    else:
        data_format = FORMATS.get(spec.format)
    if data_format.importer_cls is None:
        raise SpecValidationError(f"Data format '{data_format.name}' is export-only.")
    return data_format.importer_cls()


def analyze(
    source: str | Path,
    spec: ImportSpec | None = None,
    limits: AnalyzeLimits | None = None,
    importer: DatasetImporter | None = None,
    *,
    catalogue: Catalogue | None = None,
    info: DatasetInfo | None = None,
) -> ImportPlan:
    """Analyze a source without side effects and return its import plan.

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        spec: The import spec; defaults apply when omitted.
        limits: How much of the source is read.
        importer: Explicit importer instance (advanced; bypasses the registry).
        catalogue: The catalogue of the library that the import goes to. The plan of an ``add`` import needs it:
            it names its dataset by the ID (IO-150), and has its schema when the spec declares none (IO-151).
            Without a catalogue, the import refuses the plan.
        info: The schema of the dataset, when the caller gives one: its name can be the one of the import.

    Returns:
        The plan.
    """
    from pixano.datasets.dataset_schema import serialize_dataset_info_schema

    from .errors import PixanoDataError

    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)
    name = name_of_import(source, spec, info)
    # Before its schema is read: a dataset that takes the name meanwhile is not taken for this one.
    target = entry_to_fill(catalogue, name, spec) if catalogue is not None else None
    read_with = _spec_to_read_with(source, spec, resolved, catalogue, info)
    limits = limits or AnalyzeLimits()
    probes, added = limits.max_media_probes, ""
    if catalogue is not None and read_with is not spec:
        # At most half of the media that an analysis reads are for this. The importer probes the others (IO-18).
        compared = limits.model_copy(update={"max_media_probes": probes // 2})
        added = _why_added_already(catalogue, name, resolved, source_ref, spec, compared)
        probes -= probes // 2 - compared.max_media_probes
    plan = resolved.analyze(source_ref, read_with, limits.model_copy(update={"max_media_probes": probes}))
    # A plug-in may leave them out, or name others.
    plan.format, plan.importer_version = importer_identity(resolved)
    plan.spec_fingerprint = spec.fingerprint()
    if plan.report.is_valid:
        plan.source_fingerprint = resolved.source_fingerprint(source_ref, read_with)
    if plan.inferred_schema is None:
        # The schema the import would create, shown for confirmation (spec §4);
        # when it cannot resolve, the plan's findings already explain why.
        try:
            plan.inferred_schema = serialize_dataset_info_schema(resolved.resolve_info(read_with, source_ref))
        except PixanoDataError:
            pass
    if plan.inferred_schema is not None:
        plan.schema_fingerprint = fingerprint(plan.inferred_schema)
    if added and plan.report.is_valid:
        plan.report.add("source_added_with_other_views", Provenance(file=source_ref.location()), suggestion=added)
    if plan.totals.records == 0 and plan.report.is_valid:
        # A source that yields nothing to import is never a success: surface it
        # loudly (a stray metadata.jsonl next to bare media, a wrong layout, an
        # empty folder) instead of building a 0-record dataset silently.
        plan.report.add(
            "empty_source",
            Provenance(file=source_ref.location()),
            suggestion="No records were found to import. Check the source layout — e.g. images directly "
            "in the folder or in per-view subfolders, and no stray metadata.jsonl in a raw-media folder.",
        )
    if target is not None:
        plan.dataset_id = target.id
    elif spec.mode == "add" and catalogue is not None:
        plan.report.add(
            "dataset_not_found",
            Provenance(file=source_ref.location()),
            suggestion=f"No dataset has the name '{name}'. Give the name of one that is in the library, or create it.",
        )
    return plan


def _why_added_already(
    catalogue: Catalogue,
    name: str,
    importer: DatasetImporter,
    source: SourceRef,
    spec: ImportSpec,
    limits: AnalyzeLimits,
) -> str:
    """Why the dataset of this name cannot take a source: it holds it already, read with other views (IO-54)."""
    try:
        dataset = catalogue.open(catalogue.resolve(name))
        read_with = spec_to_read_with(importer, spec, dataset.info)
        return why_added_already(dataset, importer, source, spec, read_with, limits)
    except Exception as error:  # noqa: BLE001 - the import looks again, and says it when it starts
        logger.warning("Could not look for an earlier import of %s in '%s': %s", source.location(), name, error)
        return ""


def name_of_import(source: str | Path, spec: ImportSpec, info: DatasetInfo | None = None) -> str:
    """The name that an import gives its dataset, or by which it finds it.

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        spec: The import spec. Its name comes first.
        info: The schema of the dataset, when the caller gave one. Its name comes next.

    Returns:
        The name: by default that of the source folder or of the hub repo, like the id namespace.
    """
    if spec.dataset.name:
        return spec.dataset.name
    if info is not None and info.name:
        return info.name
    source_ref = SourceRef.from_string(str(source))
    if source_ref.path is not None:
        return source_ref.path.name
    return source_ref.url.rsplit("/", 1)[-1] if source_ref.url else ""


def _spec_to_read_with(
    source: str | Path,
    spec: ImportSpec,
    importer: DatasetImporter,
    catalogue: Catalogue | None,
    info: DatasetInfo | None,
) -> ImportSpec:
    """The spec that the importer reads the source with: that of the import, or with the schema of its dataset."""
    if catalogue is None:
        return spec
    return spec_to_read_with(importer, spec, dataset_to_fill(catalogue, name_of_import(source, spec, info), spec))


def import_dataset(
    source: str | Path,
    data_dir: str | Path,
    spec: ImportSpec | None = None,
    *,
    engine: ImportEngine,
    plan: ImportPlan | None = None,
    info: DatasetInfo | None = None,
    importer: DatasetImporter | None = None,
    sinks: Sequence[ProgressSink] = (),
    job_id: str | None = None,
    resume_cursor: dict | None = None,
) -> ImportResult:
    """Import a source into the data directory's library (analyze → validate → ingest).

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        data_dir: The Pixano data directory (holds ``library/``), which is that of the engine.
        spec: Declarative import spec; defaults apply when omitted.
        engine: The engine, which has the catalogue of the library: nothing opens a dataset that it does
            not name (DATA-36). Jobs wire checkpoints/cancellation through it.
        plan: A previously computed plan; re-analyzed when omitted.
        info: Target dataset schema; derived from the workspace preset when omitted.
        importer: Explicit importer instance (advanced; bypasses the registry).
        sinks: Progress sinks (e.g. a tqdm sink).
        job_id: External job id (names the staging dir so crashed builds resume).
        resume_cursor: Last committed cursor; re-enters the importer past done work.

    Returns:
        The import result (dataset id/path, per-table row counts).

    Raises:
        ValueError: The engine imports into another data directory.
    """
    if not is_same_folder(Path(data_dir), engine.data_dir):
        raise ValueError("The engine imports into the library of another data directory than the one given.")
    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)

    if plan is None:
        if spec.mode == "add":
            find_target(engine.catalogue, name_of_import(source, spec, info), spec.mode)
        plan = analyze(source, spec, importer=resolved, catalogue=engine.catalogue, info=info)
    if not plan.report.is_valid:
        first = plan.report.errors[0]
        raise SpecValidationError(
            f"Analysis found {plan.report.error_count} error(s); fix the source or inspect the plan report. "
            f"First, {first.code}: {first.suggestion}",
            next(iter(first.samples), None),
        )

    if info is None:
        read_with = _spec_to_read_with(source, spec, resolved, engine.catalogue, info)
        info = resolved.resolve_info(read_with, source_ref)
    info.name = name_of_import(source, spec, info)
    if spec.dataset.description:
        info.description = spec.dataset.description

    return engine.run(resolved, source_ref, spec, plan, info, sinks=sinks, job_id=job_id, resume_cursor=resume_cursor)


def export_dataset(
    dataset: "Dataset",
    destination: str | Path,
    format: str = "pixano_jsonl",
    media: str = "files",
    options: dict[str, Any] | None = None,
    review_statuses: Sequence[str] = (),
) -> Path:
    """Export a dataset to a data format (spec §10).

    ``pixano_jsonl`` emits exactly the import grammar with explicit ids, so
    import → export → import is id-equal. Other formats arrive with their
    exporters (plan P3).

    Args:
        dataset: The dataset.
        destination: Destination directory.
        format: ``pixano_jsonl`` or ``coco``.
        media: ``files`` dumps embedded bytes beside the output; ``uris`` writes stored URIs.
        options: Format options (``include_record_fields`` for ``pixano_jsonl``).
        review_statuses: The review statuses of the model annotations to export; see
            :class:`ExportSpec`. Empty exports every annotation.

    Returns:
        The destination directory.

    Raises:
        SpecValidationError: An argument is invalid, or the format cannot export.
        LibraryMissingError: The library went away meanwhile.
    """
    from .formats.coco.exporter import CocoExporter
    from .formats.pixano_jsonl.exporter import PixanoJsonlExporter
    from .reader import RecordBundleReader

    if media not in ("files", "uris"):
        raise SpecValidationError("media must be 'files' or 'uris'.")
    # The CLI, the REST API and Python callers all describe an export through the same ExportSpec
    # (spec §3); validating here covers the three.
    try:
        spec = ExportSpec.model_validate(
            {
                "format": format,
                "destination": str(destination),
                "media": media,
                "options": options or {},
                "review_statuses": review_statuses,
            }
        )
    except ValidationError as error:
        raise SpecValidationError(f"Invalid export spec: {error}") from None

    # One reader applies the review selection, so every format exports the same rows.
    reader = RecordBundleReader(review_statuses=[status.value for status in spec.review_statuses])
    exporter: PixanoJsonlExporter | CocoExporter
    if spec.format == "pixano_jsonl":
        exporter = PixanoJsonlExporter(media=spec.media, reader=reader, options=spec.options)
    elif spec.format == "coco":
        exporter = CocoExporter(media=spec.media, reader=reader)
    else:
        raise SpecValidationError(f"Export format '{format}' is not available; use 'pixano_jsonl' or 'coco'.")
    with unless_library_lost(dataset.path.parent):
        return exporter.export(dataset, Path(destination))
