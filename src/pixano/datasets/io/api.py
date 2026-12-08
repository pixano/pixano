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
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from pydantic import ValidationError

from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.utils.errors import unless_library_lost


if TYPE_CHECKING:
    from pixano.datasets.dataset import Dataset

from .engine import ImportEngine, ImportResult, is_same_folder
from .errors import SpecValidationError
from .importer import DatasetImporter, SourceRef
from .plan import AnalyzeLimits, ImportPlan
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
) -> ImportPlan:
    """Analyze a source without side effects and return its import plan."""
    from pixano.datasets.dataset_schema import serialize_dataset_info_schema

    from .errors import PixanoDataError

    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)
    # Taken before the analysis reads the source, so that a source changed while it is analyzed no
    # longer matches its plan (IO-128). An invalid source may fail to fingerprint: its findings
    # explain it, and the error only surfaces when the analysis finds the source valid.
    source_fingerprint = ""
    fingerprint_error: Exception | None = None
    try:
        source_fingerprint = resolved.source_fingerprint(source_ref, spec)
    except Exception as error:  # noqa: BLE001 - re-raised below when the plan is valid
        fingerprint_error = error
    plan = resolved.analyze(source_ref, spec, limits or AnalyzeLimits())
    plan.spec_fingerprint = spec.fingerprint()
    if plan.report.is_valid:
        if fingerprint_error is not None:
            raise fingerprint_error
        plan.source_fingerprint = source_fingerprint
    elif fingerprint_error is not None:
        logger.debug("The fingerprint of the invalid source %s failed: %s", source_ref.location(), fingerprint_error)
    if plan.inferred_schema is None:
        # The schema the import would create, shown for confirmation (spec §4);
        # when it cannot resolve, the plan's findings already explain why.
        try:
            plan.inferred_schema = serialize_dataset_info_schema(resolved.resolve_info(spec, source_ref))
        except PixanoDataError:
            pass
    if plan.totals.records == 0 and plan.report.is_valid:
        # A source that yields nothing to import is never a success: surface it
        # loudly (a stray metadata.jsonl next to bare media, a wrong layout, an
        # empty folder) instead of building a 0-record dataset silently.
        from .plan import Provenance

        plan.report.add(
            "empty_source",
            Provenance(file=source_ref.location()),
            suggestion="No records were found to import. Check the source layout — e.g. images directly "
            "in the folder or in per-view subfolders, and no stray metadata.jsonl in a raw-media folder.",
        )
    return plan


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
        plan = analyze(source, spec, importer=resolved)
    if plan.source_revision and source_ref.kind == "hf_hub":
        # The ingest reads the commit its analysis read, not the latest one (IO-132).
        source_ref = replace(source_ref, revision=plan.source_revision)
    if not plan.report.is_valid:
        first = plan.report.errors[0]
        raise SpecValidationError(
            f"Analysis found {plan.report.error_count} error(s); fix the source or inspect the plan report. "
            f"First, {first.code}: {first.suggestion}",
            next(iter(first.samples), None),
        )

    if info is None:
        info = resolved.resolve_info(spec, source_ref)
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
