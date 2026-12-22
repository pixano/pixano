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

from pathlib import Path
from typing import TYPE_CHECKING, Any, Sequence

from pydantic import ValidationError

from pixano.datasets.dataset_info import DatasetInfo


if TYPE_CHECKING:
    from pixano.datasets.dataset import Dataset

from .engine import ImportEngine, ImportResult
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


def _dataset_name(spec: ImportSpec, info: DatasetInfo, source_ref: SourceRef) -> str:
    """The name of the dataset an import makes or adds to: the spec's, else the schema's, else its source's."""
    if spec.dataset.name:
        return spec.dataset.name
    if info.name:
        return info.name
    # No --name, no dataset.yaml: default from the source folder or hub repo name, like the id namespace.
    if source_ref.path is not None:
        return source_ref.path.name
    if source_ref.url:
        return source_ref.url.rsplit("/", 1)[-1]
    return ""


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


def _report_another_layout_version(
    plan: ImportPlan, spec: ImportSpec, info: DatasetInfo, source_ref: SourceRef, data_dir: Path
) -> bool:
    """Make an error finding of the dataset an add import adds to, when its layout is of another version.

    Such a dataset is not added to, and nothing else of it is compared: it is imported again (DATA-65).

    Returns:
        Whether it is of another version.
    """
    from pixano.datasets.dataset import Dataset
    from pixano.datasets.utils.errors import DatasetSpecVersionError
    from pixano.utils import to_snake_case

    from .plan import Provenance

    dataset_dir = data_dir / "library" / to_snake_case(_dataset_name(spec, info, source_ref))
    if not (dataset_dir / Dataset._INFO_FILE).is_file():
        return False  # no dataset: the import says that it is missing
    try:
        Dataset.check_spec_version(dataset_dir)
    except DatasetSpecVersionError as error:
        plan.report.add("spec_version_mismatch", Provenance(file=source_ref.location()), suggestion=str(error))
        return True
    except (OSError, ValueError):
        pass  # a dataset that does not open fails the import itself
    return False


def _compare_pixel_values(
    plan: ImportPlan, spec: ImportSpec, info: DatasetInfo, source_ref: SourceRef, data_dir: Path
) -> None:
    """Make an error finding of each view whose pixel values an add import declares otherwise (IO-126).

    A field left out counts as its default, and a view that declares none takes the dataset's.
    """
    from pixano.datasets.pixel_values import describe_mismatch, mismatched_pixel_values
    from pixano.utils import to_snake_case

    from .plan import Provenance

    info_json = data_dir / "library" / to_snake_case(_dataset_name(spec, info, source_ref)) / "info.json"
    if not info.pixel_values or not info_json.is_file():
        return  # nothing declared, or no dataset: the import says that it is missing
    try:
        held = DatasetInfo.from_json(info_json).pixel_values
    except (OSError, ValueError):
        return  # a dataset that does not open fails the import itself
    # resolve_dataset_info reads schema_manifest first, when the spec gives one (IO-8).
    declared_in = "/schema_manifest" if spec.schema_manifest is not None else "/schema"
    # One finding keeps one suggestion: it names every view and what differs.
    suggestion = describe_mismatch(held, info.pixel_values)
    for logical_name in mismatched_pixel_values(held, info.pixel_values):
        pointer = logical_name.replace("~", "~0").replace("/", "~1")
        plan.report.add(
            "pixel_values_mismatch",
            Provenance(file=source_ref.location(), json_pointer=f"{declared_in}/views/{pointer}/pixel_values"),
            suggestion=suggestion,
        )


def analyze(
    source: str | Path,
    spec: ImportSpec | None = None,
    limits: AnalyzeLimits | None = None,
    importer: DatasetImporter | None = None,
    data_dir: str | Path | None = None,
) -> ImportPlan:
    """Analyze a source without side effects and return its import plan.

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        spec: Declarative import spec; defaults apply when omitted.
        limits: Bounds of the analysis.
        importer: Explicit importer instance (advanced; bypasses the registry).
        data_dir: The Pixano data directory the import will write to. Given, the analysis of an
            ``add`` import refuses a dataset of another layout version (DATA-65), and compares the
            pixel values it declares with its dataset's (IO-126).

    Returns:
        The import plan.
    """
    from pixano.datasets.dataset_schema import serialize_dataset_info_schema

    from .errors import InvalidPixelValuesError, PixanoDataError

    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)
    try:
        plan = resolved.analyze(source_ref, spec, limits or AnalyzeLimits())
    except InvalidPixelValuesError as error:
        # An error finding of the plan, not a failed analysis (IO-144).
        plan = ImportPlan(format=resolved.format_name, importer_version=resolved.importer_version)
        _report_schema_error(plan, source_ref, error)
    # The schema the import would create, shown for confirmation (IO-15).
    info: DatasetInfo | None = None
    try:
        info = resolved.resolve_info(spec, source_ref)
    except SpecValidationError as error:
        # A schema that the person wrote must resolve: some importers, such as COCO's, do not read
        # it in their own analyze. A spec that declares none, as for an `--info-py` import, may
        # not resolve: the import then takes its schema from elsewhere.
        if spec.schema_ is not None or spec.schema_manifest is not None:
            _report_schema_error(plan, source_ref, error)
    except PixanoDataError:
        pass  # the plan's findings already explain why
    if plan.inferred_schema is None and info is not None:
        plan.inferred_schema = serialize_dataset_info_schema(info)
    if info is not None and data_dir is not None and spec.mode == "add":
        if not _report_another_layout_version(plan, spec, info, source_ref, Path(data_dir)):
            _compare_pixel_values(plan, spec, info, source_ref, Path(data_dir))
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


def import_dataset(
    source: str | Path,
    data_dir: str | Path,
    spec: ImportSpec | None = None,
    *,
    plan: ImportPlan | None = None,
    info: DatasetInfo | None = None,
    importer: DatasetImporter | None = None,
    sinks: Sequence[ProgressSink] = (),
    engine: ImportEngine | None = None,
    job_id: str | None = None,
    resume_cursor: dict | None = None,
) -> ImportResult:
    """Import a source into the data directory's library (analyze → validate → ingest).

    Args:
        source: Source directory/file, or ``hub://org/repo``.
        data_dir: The Pixano data directory (holds ``library/``).
        spec: Declarative import spec; defaults apply when omitted.
        plan: A previously computed plan; re-analyzed when omitted.
        info: Target dataset schema; derived from the workspace preset when omitted.
        importer: Explicit importer instance (advanced; bypasses the registry).
        sinks: Progress sinks (e.g. a tqdm sink).
        engine: Preconfigured engine (jobs wire checkpoints/cancellation through it).
        job_id: External job id (names the staging dir so crashed builds resume).
        resume_cursor: Last committed cursor; re-enters the importer past done work.

    Returns:
        The import result (dataset id/path, per-table row counts).
    """
    spec = spec or ImportSpec()
    source_ref = SourceRef.from_string(str(source))
    resolved = _resolve_importer(source_ref, spec, importer)

    if plan is None:
        plan = analyze(source, spec, importer=resolved, data_dir=data_dir)
    if not plan.report.is_valid:
        another_layout = plan.report.findings.get("spec_version_mismatch")
        if another_layout is not None:
            # Not the source to fix, but the dataset to import again: the error names both versions (DATA-65).
            raise SpecValidationError(another_layout.suggestion)
        raise SpecValidationError(
            f"Analysis found {plan.report.error_count} error(s); fix the source or inspect the plan report."
        )

    if info is None:
        info = resolved.resolve_info(spec, source_ref)
    info.name = _dataset_name(spec, info, source_ref)
    if spec.dataset.description:
        info.description = spec.dataset.description

    engine = engine or ImportEngine(Path(data_dir))
    return engine.run(resolved, source_ref, spec, plan, info, sinks=sinks, job_id=job_id, resume_cursor=resume_cursor)


def export_dataset(
    dataset: "Dataset | Path | str",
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
        dataset: The dataset, or its directory.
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
    """
    from pixano.datasets.dataset import Dataset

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

    resolved = dataset if isinstance(dataset, Dataset) else Dataset(Path(dataset))
    # One reader applies the review selection, so every format exports the same rows.
    reader = RecordBundleReader(review_statuses=[status.value for status in spec.review_statuses])
    if spec.format == "pixano_jsonl":
        from .formats.pixano_jsonl.exporter import PixanoJsonlExporter

        return PixanoJsonlExporter(media=spec.media, reader=reader, options=spec.options).export(
            resolved, Path(destination)
        )
    if spec.format == "coco":
        from .formats.coco.exporter import CocoExporter

        return CocoExporter(media=spec.media, reader=reader).export(resolved, Path(destination))
    raise SpecValidationError(f"Export format '{format}' is not available; use 'pixano_jsonl' or 'coco'.")
