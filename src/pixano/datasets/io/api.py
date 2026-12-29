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

from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from pydantic import ValidationError

from pixano.datasets.dataset_info import DatasetInfo
from pixano.datasets.utils.errors import unless_library_lost


if TYPE_CHECKING:
    from pixano.datasets.dataset import Dataset
    from pixano.datasets.pixel_values import PixelValueSpec
    from pixano.db import Catalogue

from .engine import ImportEngine, ImportResult, is_same_folder
from .errors import SpecValidationError
from .importer import DatasetImporter, SourceRef
from .plan import AnalyzeLimits, ImportPlan
from .progress import ProgressSink
from .registry import FORMATS
from .spec import ExportSpec, ImportSpec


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


def _report_schema_error(plan: ImportPlan, source_ref: SourceRef, error: Exception) -> None:
    """Make an error finding of a schema that the import spec declares and that does not resolve.

    Pixel values that DATA-62 does not allow are `invalid_pixel_values` (IO-144); any other error,
    such as a key that the import does not read (IO-133), is `invalid_schema`. An importer whose own
    analyze reported the same error already keeps its finding.
    """
    from .errors import InvalidPixelValuesError
    from .plan import Provenance

    if any(finding.suggestion == str(error) for finding in plan.report.findings.values()):
        return
    code = "invalid_pixel_values" if isinstance(error, InvalidPixelValuesError) else "invalid_schema"
    plan.report.add(code, Provenance(file=source_ref.location()), suggestion=str(error))


def _held_pixel_values(
    source: str | Path, spec: ImportSpec, info: DatasetInfo, catalogue: Catalogue
) -> dict[str, PixelValueSpec] | None:
    """Read the pixel values of the dataset that an `add` import adds to (IO-126).

    The dataset is read from the catalogue, and not opened.

    Returns:
        Its pixel values, by view; None when there is no dataset to read: one that is missing, of another layout
        version or whose description does not read, which the import refuses, as any `add` (`find_target`).
    """
    entry = catalogue.find_by_name(name_of_import(source, spec, info))
    if entry is None:
        return None
    try:
        listed = catalogue.describe(entry.id)
    except Exception:  # noqa: BLE001 - the import that opens it says why
        return None
    if listed is None:
        return None  # deleted meanwhile
    return dict(listed.info.pixel_values)


def _compare_pixel_values(
    plan: ImportPlan,
    source: str | Path,
    spec: ImportSpec,
    info: DatasetInfo,
    held: Mapping[str, PixelValueSpec] | None,
) -> None:
    """Make an error finding of each view whose pixel values an `add` import declares otherwise (IO-126).

    A field left out counts as its default, and a view that declares none takes the dataset's.
    """
    from pixano.datasets.pixel_values import describe_mismatch, mismatched_pixel_values

    from .plan import Provenance

    if not info.pixel_values or held is None:
        return  # nothing declared, or no dataset to compare with
    # resolve_dataset_info reads schema_manifest first, when the spec gives one (IO-8).
    declared_in = "/schema_manifest" if spec.schema_manifest is not None else "/schema"
    # One finding keeps one suggestion: it names every view and what differs.
    suggestion = describe_mismatch(held, info.pixel_values)
    for logical_name in mismatched_pixel_values(held, info.pixel_values):
        pointer = logical_name.replace("~", "~0").replace("/", "~1")
        plan.report.add(
            "pixel_values_mismatch",
            Provenance(
                file=SourceRef.from_string(str(source)).location(),
                json_pointer=f"{declared_in}/views/{pointer}/pixel_values",
            ),
            suggestion=suggestion,
        )


def analyze(
    source: str | Path,
    spec: ImportSpec | None = None,
    limits: AnalyzeLimits | None = None,
    importer: DatasetImporter | None = None,
    catalogue: Catalogue | None = None,
) -> ImportPlan:
    """Analyze a source without side effects and return its import plan.

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        spec: Declarative import spec; defaults apply when omitted.
        limits: Bounds of the analysis.
        importer: Explicit importer instance (advanced; bypasses the registry).
        catalogue: The catalogue of the library the import will write to. Given, the analysis of an ``add``
            import compares the pixel values that it declares with its dataset's (IO-126), and checks the images
            of a view that declares none against the dataset's (IO-145). It is only read.

    Returns:
        The import plan.
    """
    from pixano.datasets.dataset_schema import serialize_dataset_info_schema

    from .errors import InvalidPixelValuesError, PixanoDataError, UnknownSchemaKeysError

    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)
    # The schema the import would create, shown for confirmation (IO-15).
    info: DatasetInfo | None = None
    schema_error: SpecValidationError | None = None
    try:
        info = resolved.resolve_info(spec, source_ref)
    except SpecValidationError as error:
        # A schema that the person wrote must resolve: some importers, such as COCO's, do not read
        # it in their own analyze. A spec that declares none, as for an `--info-py` import, may
        # not resolve: the import then takes its schema from elsewhere.
        if spec.schema_ is not None or spec.schema_manifest is not None:
            schema_error = error
    except PixanoDataError:
        pass  # the plan's findings already explain why
    held = None
    if info is not None and catalogue is not None and spec.mode == "add":
        held = _held_pixel_values(source, spec, info, catalogue)
        if held:
            # Read before the analysis: the images of a view that the import declares nothing for are
            # checked against the dataset's pixel values, which importers do not see (IO-126, IO-145).
            spec = spec.adding_to(held)
    try:
        plan = resolved.analyze(source_ref, spec, limits or AnalyzeLimits())
    except (InvalidPixelValuesError, UnknownSchemaKeysError) as error:
        # An error finding of the plan, not a failed analysis (IO-133, IO-144): an importer that reads the
        # schema in its own analyze, such as that of a source with its own dataset.yaml, raises it.
        plan = ImportPlan(format=resolved.format_name, importer_version=resolved.importer_version)
        _report_schema_error(plan, source_ref, error)
    if schema_error is not None:
        _report_schema_error(plan, source_ref, schema_error)
    if plan.inferred_schema is None and info is not None:
        plan.inferred_schema = serialize_dataset_info_schema(info)
    if info is not None and catalogue is not None and spec.mode == "add":
        _compare_pixel_values(plan, source, spec, info, held)
    plan.spec_fingerprint = spec.fingerprint()
    if plan.report.is_valid:
        plan.source_fingerprint = resolved.source_fingerprint(source_ref, spec)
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
        plan = analyze(source, spec, importer=resolved, catalogue=engine.catalogue)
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
