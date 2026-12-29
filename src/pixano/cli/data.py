# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Pixano data import/export CLI (spec §9) — a thin shell over the shared io core."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Optional

import typer

from pixano.datasets.dataset import Dataset
from pixano.datasets.io import (
    FORMATS,
    ImportPlan,
    ImportSpec,
    PixanoDataError,
    TqdmSink,
    analyze,
    export_dataset,
    find_target,
    import_dataset,
)
from pixano.datasets.io.api import name_of_import
from pixano.datasets.io.engine import ImportEngine
from pixano.datasets.io.importer import SourceRef
from pixano.datasets.io.jobs import (
    FollowUp,
    FollowUpStarter,
    JobRunner,
    JobSink,
    JobStore,
    queue_import_follow_ups,
)
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetNotFoundError,
    DatasetSpecVersionError,
    LibraryMissingError,
    NameTakenError,
    TableMissingError,
    unless_library_lost,
)
from pixano.datasets.workspaces import WorkspaceType
from pixano.db import Catalogue, ProductionDatabaseError


if TYPE_CHECKING:
    # The server's modules: loaded at run time only when an import may queue a job.
    from pixano.api.jobs.follow_ups import QueueProbe
    from pixano.api.settings import Settings


data_app = typer.Typer(help="Pixano dataset import/export commands.")

_SAMPLE_LIMIT = 5


def _render_plan(plan: ImportPlan) -> None:
    """Render an import plan the way the v1 preflight report was rendered."""
    typer.echo(f"Format: {plan.format} (importer {plan.importer_version})")
    for split, count in sorted(plan.splits.items()):
        typer.echo(f"- Split '{split}': {count} record(s){' (estimated)' if plan.totals.estimated else ''}")
    if plan.totals.records is not None:
        typer.echo(f"Total: {plan.totals.records} record(s)")
    _render_inferred_schema(plan.inferred_schema)

    for finding in plan.report.warnings:
        samples = ", ".join(sample.location() for sample in finding.samples[:_SAMPLE_LIMIT])
        typer.echo(f"- Warning: {finding.code} ({finding.count} occurrence(s); e.g. {samples})")
        if finding.suggestion:
            typer.echo(f"  {finding.suggestion}")
    for finding in plan.report.errors:
        samples = ", ".join(sample.location() for sample in finding.samples[:_SAMPLE_LIMIT])
        typer.echo(f"- Error: {finding.code} ({finding.count} occurrence(s); e.g. {samples})", err=True)
        if finding.suggestion:
            typer.echo(f"  {finding.suggestion}", err=True)


def _attr_summary(descriptor: dict) -> str:
    """One-line `name: type[]` summary of a schema slot's custom fields."""
    return ", ".join(
        f"{field}: {payload.get('type', '?')}{'[]' if payload.get('collection') else ''}"
        for field, payload in (descriptor.get("fields") or {}).items()
    )


def _declares_pixel_values(spec: ImportSpec) -> bool:
    """Whether a view of the import spec declares pixel values (IO-144), which an `add` compares (IO-126)."""
    schemas = [spec.schema_.views if spec.schema_ is not None else {}]
    if spec.schema_manifest is not None:
        schemas.append(spec.schema_manifest.get("views") or {})
    return any(isinstance(entry, dict) and "pixel_values" in entry for views in schemas for entry in views.values())


def _pixel_values_summary(pixel_values: dict) -> str:
    """One-line summary of the pixel values that a view declares (IO-144)."""
    parts = [f"{pixel_values.get('modality')} {pixel_values.get('dtype')}"]
    if pixel_values.get("unit"):
        parts.append(f"unit {pixel_values['unit']}")
    scale, offset = pixel_values.get("scale", 1), pixel_values.get("offset", 0)
    if scale != 1 or offset != 0:
        parts.append(f"value = number × {scale} + {offset}")
    if pixel_values.get("valid_range"):
        low, high = pixel_values["valid_range"]
        parts.append(f"valid {low} to {high}")
    if pixel_values.get("invalid_values"):
        parts.append(f"invalid {', '.join(str(value) for value in pixel_values['invalid_values'])}")
    if pixel_values.get("default_display_range"):
        low, high = pixel_values["default_display_range"]
        parts.append(f"shown on {low} to {high}")
    return "; ".join(parts)


def _render_inferred_schema(schema: Optional[dict]) -> None:
    """Render the plan's resolved schema: views with their pixel values, custom attrs, annotation slots."""
    if not schema:
        return
    typer.echo(f"Schema (workspace: {schema.get('workspace', 'undefined')}):")
    for view_name, descriptor in (schema.get("views") or {}).items():
        attrs = _attr_summary(descriptor)
        pixel_values = descriptor.get("pixel_values")
        declared = f" — pixel values: {_pixel_values_summary(pixel_values)}" if pixel_values else ""
        typer.echo(f"- View '{view_name}': {descriptor.get('base', '?')}{f' ({attrs})' if attrs else ''}{declared}")
    for slot in ("record", "entity", "entity_dynamic_state"):
        descriptor = schema.get(slot)
        if descriptor and descriptor.get("fields"):
            typer.echo(f"- {slot.capitalize()} attrs: {_attr_summary(descriptor)}")
    annotation_slots = sorted(
        slot for slot in schema if slot not in ("workspace", "views", "record", "entity", "entity_dynamic_state")
    )
    if annotation_slots:
        typer.echo(f"- Annotations: {', '.join(annotation_slots)}")


def _build_spec(
    source: Path,
    spec_file: Optional[Path],
    format: str,
    name: str,
    workspace: str,
    mode: str,
    media: Optional[str],
    namespace: Optional[str],
) -> ImportSpec:
    discovered = source / "dataset.yaml" if source.is_dir() else None
    if spec_file is not None:
        spec = ImportSpec.from_yaml(spec_file)
    elif discovered is not None and discovered.is_file():
        spec = ImportSpec.from_yaml(discovered)
    else:
        spec = ImportSpec()

    updates: dict = {}
    if format != "auto" or spec.format == "auto":
        updates["format"] = format
    if mode != spec.mode:
        updates["mode"] = mode
    if media is not None:
        updates["media"] = spec.media.model_copy(update={"mode": media})
    if namespace is not None:
        updates["ids"] = spec.ids.model_copy(update={"namespace": namespace})
    dataset_updates: dict = {}
    if name:
        dataset_updates["name"] = name
    if workspace:
        try:
            dataset_updates["workspace"] = WorkspaceType(workspace)
        except ValueError:
            valid = ", ".join(w.value for w in WorkspaceType)
            raise typer.BadParameter(f"Unknown workspace '{workspace}' (valid: {valid}).") from None
    if dataset_updates:
        updates["dataset"] = spec.dataset.model_copy(update=dataset_updates)
    return spec.model_copy(update=updates) if updates else spec


# What the CLI says when the embeddings are asked for and no model is known: it asks no inference.
NO_MODEL_HERE = "no embeddings model — pass --embeddings-model or set PIXANO_EMBEDDINGS_MODEL"


def _import_follow_ups(
    data_dir: Path,
    embeddings: Optional[bool],
    embeddings_model: Optional[str],
    statistics: Optional[bool],
    plan: ImportPlan,
) -> list[FollowUp]:
    """The jobs an import queues once done: the embeddings job and the default statistics' job, each as
    asked or by the deployment's default.

    The deployment is read, as the server reads it, only when one of them may follow: the server's
    modules load then, and never for `--no-embeddings --no-statistics` nor any other command. The
    queue is asked at most once whether their jobs can run.
    """
    if embeddings is False and statistics is False:
        return []
    try:
        from pixano.api.jobs.follow_ups import QueueProbe
        from pixano.api.settings import Settings

        deployment = Settings(data_dir=data_dir)
    except (ValueError, AttributeError) as error:
        # An environment the server would refuse too: the import goes on, without its follow-ups.
        typer.echo(f"Follow-up jobs not considered: the deployment's settings are invalid: {error}", err=True)
        return []
    probe = QueueProbe(deployment.queue_url)
    return [
        *_embeddings_follow_ups(deployment, probe, embeddings, embeddings_model, plan),
        *_statistics_follow_ups(deployment, probe, statistics),
    ]


def _embeddings_follow_ups(
    deployment: "Settings", probe: "QueueProbe", compute: Optional[bool], model: Optional[str], plan: ImportPlan
) -> list[FollowUp]:
    """The embeddings job an import queues once done: as asked, or by the deployment's default.

    The CLI asks no inference: the model is the one given, else PIXANO_EMBEDDINGS_MODEL. The default
    applies where the job can run, which the queue is asked only once a model is known, and not to an
    import whose plan holds no still image.
    """
    from pixano.api.jobs.follow_ups import (
        EMBEDDINGS_KIND,
        asks_for_embeddings,
        considers_embeddings,
        decide_embeddings,
        plan_has_still_images,
    )

    wanted = asks_for_embeddings(compute, model)
    has_images = plan_has_still_images(plan.inferred_schema)
    if not considers_embeddings(wanted, default_on=deployment.embeddings_after_import, has_images=has_images):
        return []
    named = bool(model)
    model = model or deployment.embeddings_model
    unavailable = probe.unavailable(EMBEDDINGS_KIND) if wanted is None and model else None
    return decide_embeddings(
        wanted,
        model,
        named=named,
        default_on=deployment.embeddings_after_import,
        unavailable=unavailable,
        no_model=NO_MODEL_HERE,
    )


def _statistics_follow_ups(deployment: "Settings", probe: "QueueProbe", compute: Optional[bool]) -> list[FollowUp]:
    """The default statistics' job an import queues once done, for the dataset's overview: as asked, or by
    the deployment's default, which applies where the job can run.
    """
    from pixano.api.jobs.follow_ups import STATISTICS_KIND, decide_statistics

    if compute is None and not deployment.statistics_after_import:
        return []
    unavailable = probe.unavailable(STATISTICS_KIND) if compute is None else None
    return decide_statistics(compute, default_on=deployment.statistics_after_import, unavailable=unavailable)


def _follow_up_starter(data_dir: Path, catalogue: Catalogue) -> FollowUpStarter:
    """What queues an import's follow-ups on the deployment's job queue, once the import is done.

    The deployment is read when it is called — only for an import with something to queue. The
    dataset is looked for in the library the import wrote it into, under `data_dir`, whatever
    library the environment names.
    """

    def submit(dataset_id: str, follow_ups: list[FollowUp]) -> list[list[FollowUp]]:
        from pixano.api.jobs.follow_ups import submit_follow_ups
        from pixano.api.settings import Settings

        queue_url = Settings(data_dir=data_dir).queue_url
        return submit_follow_ups(queue_url, catalogue, dataset_id, follow_ups)

    return submit


DATABASE_TIME_S = 15.0
"""How long a command waits for the production database, before it gives up with nothing done."""

_REFUSED = (
    PixanoDataError,
    DatasetBusyError,
    DatasetNotFoundError,
    DatasetSpecVersionError,
    LibraryMissingError,
    ProductionDatabaseError,
    TableMissingError,
)
"""What a command that works on a dataset is refused with: the message says it all."""


@contextmanager
def _open_library(
    data_dir: Path, nothing: str = "Nothing was imported", *, to_import: bool = True
) -> Iterator[Catalogue]:
    """The catalogue of a deployment's library, while the command works, or stop the command and say why.

    No other setting of the deployment is read, and the queue is asked nothing (IO-82).

    Args:
        data_dir: The deployment's data directory.
        nothing: What the command says it did not do, when the database does not answer.
        to_import: Have the library ready to be written into (ARCH-63). The production database remembers
            that it was set up: the first import of a new deployment creates it, when no server did, and a
            library that is missing after that was lost.
    """
    from pixano.db import (
        Database,
        DatabaseUnreachableError,
        check_schema,
        deployment_database_url,
        is_sqlite,
        open_default_library,
    )

    library_dir = data_dir / "library"
    database_url = deployment_database_url(data_dir)
    database = None
    try:
        database = Database(database_url)
        with database.time_limit(DATABASE_TIME_S):
            check_schema(database, data_dir, wait_s=DATABASE_TIME_S)
            if to_import:
                open_default_library(database, library_dir, wait_s=DATABASE_TIME_S)
    except LibraryMissingError as error:
        typer.echo(f"Error: {error} ({library_dir}).", err=True)
        raise typer.Exit(code=1) from None
    except DatabaseUnreachableError as error:
        if not is_sqlite(database_url):
            advice = "Start the database, or correct PIXANO_DATABASE_URL, and try again"
        elif "is locked" in str(error):
            advice = "Try again, once no other process writes to it"
        else:
            advice = "Try again, once its file can be read"
        typer.echo(f"Error: {error}. {nothing}. {advice}.", err=True)
        raise typer.Exit(code=1) from None
    except (ProductionDatabaseError, OSError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from None
    else:
        yield Catalogue(database, library_dir)
    finally:
        if database is not None:
            database.close()


def _require_target(catalogue: Catalogue, name: str, mode: str) -> None:
    """Stop an import before it has a job: its name is taken, or it adds to a dataset that nothing can open."""
    try:
        find_target(catalogue, name, mode)
    except NameTakenError as error:
        advice = "Give another --name, or --mode add or overwrite"
        typer.echo(f"Error: {error} Nothing was imported. {advice}.", err=True)
        raise typer.Exit(code=1) from None
    except (PixanoDataError, DatasetNotFoundError, DatasetSpecVersionError, ProductionDatabaseError) as error:
        typer.echo(f"Error: {error} Nothing was imported.", err=True)
        raise typer.Exit(code=1) from None


def _echo_follow_ups(follow_ups: list[FollowUp]) -> None:
    """Say what became of an import's follow-ups: queued, needless, or why not."""
    for follow_up in follow_ups:
        model = follow_up.params.get("model")
        name = f"{follow_up.kind.capitalize()}{f' ({model})' if model else ''}"
        if follow_up.job_id:
            typer.echo(f"{name} queued as job {follow_up.job_id}: follow it in the dataset's Jobs panel.")
        elif follow_up.skipped:
            typer.echo(f"{name} not needed: {follow_up.skipped}.")
        elif follow_up.error:
            typer.echo(f"{name} {follow_up.error}", err=True)


@data_app.command(name="import")
def import_command(
    data_dir: Path = typer.Argument(
        ..., file_okay=False, help="Pixano data directory, of a deployment that `pixano init` set up."
    ),
    source: str = typer.Argument(..., help="Source directory, or a Hugging Face dataset id (org/name)."),
    format: str = typer.Option("auto", "--format", help="Data format (auto = detect)."),
    spec_file: Optional[Path] = typer.Option(
        None, "--spec", exists=True, dir_okay=False, help="dataset.yaml import spec (default: <source>/dataset.yaml)."
    ),
    name: str = typer.Option("", "--name", help="Target dataset name (overrides the spec)."),
    workspace: str = typer.Option("", "--workspace", help="Workspace preset (image, video, image_vqa, ...)."),
    mode: str = typer.Option("create", "--mode", help="create, overwrite, or add."),
    media: Optional[str] = typer.Option(None, "--media", help="Media storage: embed (default) or uri."),
    namespace: Optional[str] = typer.Option(None, "--namespace", help="Id namespace (default: source identity)."),
    episodes: Optional[str] = typer.Option(None, "--episodes", help="LeRobot: episode subset, e.g. '0:4' or '1,3'."),
    max_frames: Optional[int] = typer.Option(
        None, "--max-frames", help="LeRobot: cap extracted frames per episode (uniform stride)."
    ),
    dry_run: bool = typer.Option(False, "--dry-run", help="Analyze and print the plan without importing."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Skip the plan confirmation prompt."),
    importer_spec: Optional[str] = typer.Option(
        None, "--importer", help="Advanced: custom importer as 'path/to/file.py:ClassName'."
    ),
    info_py: Optional[str] = typer.Option(
        None, "--info-py", help="Advanced: DatasetInfo as 'path/to/file.py:attribute'."
    ),
    embeddings: Optional[bool] = typer.Option(
        None,
        "--embeddings/--no-embeddings",
        help="Queue the embeddings job of what is imported once the import is done, and one per model the "
        "dataset already holds. By default, per PIXANO_EMBEDDINGS_AFTER_IMPORT, where the job can run: a job "
        "queue (a PostgreSQL PIXANO_DATABASE_URL) where pixano-worker runs it, and a model.",
    ),
    embeddings_model: Optional[str] = typer.Option(
        None,
        "--embeddings-model",
        help="The model the embeddings job runs, beside the models the dataset already holds (default: "
        "PIXANO_EMBEDDINGS_MODEL, for a dataset without embeddings only).",
    ),
    statistics: Optional[bool] = typer.Option(
        None,
        "--statistics/--no-statistics",
        help="Queue the statistics job of the default statistics of what is imported once the import is "
        "done. By default, per PIXANO_STATISTICS_AFTER_IMPORT, where a worker runs it.",
    ),
) -> None:
    """Import a dataset: analyze, confirm the plan, then ingest atomically."""
    from pixano.datasets.io.formats.lerobot.hub import is_hub_id

    source_path = Path(source)
    if source_path.exists():
        source_path = source_path.resolve()
        resolved_source = str(source_path)
    elif source.startswith("hub://") or is_hub_id(source):
        resolved_source = source if source.startswith("hub://") else f"hub://{source}"
        if format == "auto":
            format = "lerobot"  # the only hub-capable format today
    else:
        typer.echo(f"Error: source '{source}' is neither a local directory nor a Hub dataset id.", err=True)
        raise typer.Exit(code=1)

    spec = _build_spec(source_path, spec_file, format, name, workspace, mode, media, namespace)
    option_updates = dict(spec.options)
    if episodes is not None:
        option_updates["episodes"] = episodes
    if max_frames is not None:
        option_updates["max_frames_per_episode"] = max_frames
    if option_updates != spec.options:
        spec = spec.model_copy(update={"options": option_updates})

    importer = None
    if importer_spec is not None:
        from pixano.cli._schema_loader import load_importer

        importer = load_importer(importer_spec)

    info = None
    if info_py is not None:
        from pixano.cli._schema_loader import load_info

        info = load_info(info_py)

    try:
        if spec.mode == "add" and _declares_pixel_values(spec):
            # The dataset that it adds to is read in the catalogue, to compare the pixel values of its views (IO-126).
            with _open_library(data_dir, "Nothing was imported", to_import=False) as catalogue:
                plan = analyze(resolved_source, spec, importer=importer, catalogue=catalogue)
        else:
            plan = analyze(resolved_source, spec, importer=importer)
    except PixanoDataError as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from None

    _render_plan(plan)
    if not plan.report.is_valid:
        typer.echo(f"Analysis found {plan.report.error_count} error(s); nothing was imported.", err=True)
        raise typer.Exit(code=1)
    if dry_run:
        typer.echo("Dry-run completed successfully. No dataset was created.")
        raise typer.Exit(code=0)
    if not yes and not typer.confirm("Proceed with the import?", default=True):
        raise typer.Exit(code=0)

    with _open_library(data_dir) as catalogue:
        if info is None and importer is not None:
            info = importer.resolve_info(spec, SourceRef.from_string(resolved_source))
        name = name_of_import(resolved_source, spec, info)
        _require_target(catalogue, name, spec.mode)
        follow_ups = _import_follow_ups(data_dir, embeddings, embeddings_model, statistics, plan)
        store = JobStore.for_data_dir(data_dir)
        job = store.create_job(
            "import",
            dataset=spec.dataset.name,
            spec={**spec.model_dump(mode="json", by_alias=True), "__source": resolved_source},
            follow_ups=follow_ups,
        )
        store.update_job(job.id, status="running")
        sink = TqdmSink()
        job_sink = JobSink(store, job.id)
        # File-based Python escape hatches cannot be reconstructed by the job
        # worker safely. They stay restart-only; registered formats can resume.
        checkpoint = (
            (lambda cursor, counts: store.update_job(job.id, cursor=dict(cursor)))
            if importer_spec is None and info_py is None
            else None
        )
        engine = ImportEngine(
            data_dir,
            catalogue,
            checkpoint=checkpoint,
            cancel_check=lambda: store.cancel_requested(job.id),
            create_library=False,
        )
        try:
            result = import_dataset(
                resolved_source,
                data_dir,
                spec,
                plan=plan,
                info=info,
                importer=importer,
                sinks=[sink, job_sink],
                engine=engine,
                job_id=job.id,
            )
        except Exception as error:
            store.update_job(
                job.id,
                status="cancelled" if store.cancel_requested(job.id) else "error",
                error={"type": type(error).__name__, "message": str(error)},
            )
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        finally:
            sink.close()
            job_sink.close()
        # Queued before the job reads done, and recorded with it, as the server's runner does.
        follow_ups = queue_import_follow_ups(store, job.id, _follow_up_starter(data_dir, catalogue), result.dataset_id)
    store.update_job(
        job.id,
        status="done",
        dataset=result.dataset_id,
        progress={"phase": "done", "table_counts": result.table_counts, "final": True},
        follow_ups=follow_ups,
    )
    records = result.table_counts.get("records", 0)
    typer.echo(
        f"Dataset '{name}' imported successfully "
        f"({records} record(s), storage: {result.storage_mode}, id: {result.dataset_id}, job {job.id})."
    )
    _echo_follow_ups(follow_ups)


@data_app.command(name="export")
def export_command(
    data_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Pixano data directory."),
    dataset: str = typer.Argument(..., help="Dataset name or id in the library."),
    destination: Path = typer.Argument(..., help="Destination directory."),
    format: str = typer.Option("pixano_jsonl", "--format", help="Export format."),
    media: str = typer.Option("files", "--media", help="files (dump embedded bytes) or uris (write URIs verbatim)."),
    include_record_field: list[str] = typer.Option(
        [],
        "--include-record-field",
        help="Include a Record base field in exported JSONL attrs (repeatable). "
        "Choices: status, created_at, updated_at, comment.",
    ),
    review_status: list[str] = typer.Option(
        [],
        "--review-status",
        help="Export only the model annotations with this review status (repeatable); annotations "
        "no model produced are always exported. Choices: pending, accepted.",
    ),
) -> None:
    """Export a dataset from the library (JSONL v2 output re-imports identically)."""
    options = {"include_record_fields": include_record_field} if include_record_field else None
    with _open_library(data_dir, "Nothing was exported", to_import=False) as catalogue:
        try:
            exported = export_dataset(
                catalogue.open(catalogue.resolve(dataset)),
                destination,
                format=format,
                media=media,
                options=options,
                review_statuses=review_status,
            )
        except (*_REFUSED, FileNotFoundError) as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
    typer.echo(f"Dataset '{dataset}' exported to '{exported}'.")


@data_app.command(name="formats")
def formats_command() -> None:
    """List the registered data formats."""
    for data_format in FORMATS:
        directions = "+".join(
            direction
            for direction, available in (("import", data_format.importer_cls), ("export", data_format.exporter_cls))
            if available
        )
        typer.echo(f"- {data_format.name} ({data_format.title}): {directions or 'unavailable'}")
    typer.echo("(pixano_jsonl also exports through 'pixano data export'.)")


@data_app.command(name="optimize")
def optimize_dataset(
    data_dir: Path = typer.Argument(..., help="Pixano data directory."),
    dataset: str = typer.Argument(..., help="Dataset name or id in the library."),
) -> None:
    """Index the standard filter columns and compact a dataset (fast filtered pagination)."""
    with _open_library(data_dir, "Nothing was changed", to_import=False) as catalogue:
        try:
            ds = catalogue.open(catalogue.resolve(dataset))
            with unless_library_lost(catalogue.library_dir), ds.write_lock():
                ds.create_scalar_indexes()
                for name in ds.info.tables:
                    ds.open_table(name).optimize()
        except (*_REFUSED, FileNotFoundError) as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        Dataset.invalidate_caches(ds.info.id)
    typer.echo(f"Dataset '{dataset}' optimized ({len(ds.info.tables)} table(s) indexed and compacted).")


@data_app.command(name="jobs")
def jobs_command(
    data_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Pixano data directory."),
    action: str = typer.Argument("list", help="list, show, cancel, resume, or rollback."),
    job_id: str = typer.Argument("", help="Job id (for show/cancel)."),
) -> None:
    """Inspect the shared import/export job store (the same one the GUI polls)."""
    store = JobStore.for_data_dir(data_dir)
    # CLI-side boot recovery: jobs whose process died flip to interrupted here
    # too, not only at server start — otherwise a killed import can't resume.
    flipped = store.mark_interrupted_on_boot()
    for interrupted_id in flipped:
        typer.echo(f"(job {interrupted_id} marked interrupted: its process is gone)")
    if action == "list":
        for job in store.list_jobs(limit=30):
            done = job.progress.get("done", "")
            typer.echo(f"{job.id}  {job.kind:<7} {job.status:<12} {job.dataset:<24} {done}")
        return
    if action in ("show", "cancel", "resume", "rollback") and not job_id:
        raise typer.BadParameter(f"'{action}' needs a job id.")
    if action == "show":
        shown = store.get_job(job_id)
        if shown is None:
            typer.echo(f"Error: job '{job_id}' not found.", err=True)
            raise typer.Exit(code=1)
        typer.echo(
            json.dumps(
                {**shown.__dict__, "follow_ups": [follow_up.to_json() for follow_up in shown.follow_ups]},
                indent=2,
                default=str,
            )
        )
        return
    if action == "cancel":
        try:
            job = store.request_cancel(job_id)
        except PixanoDataError as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        typer.echo(f"Job '{job_id}' -> {job.status}.")
        return
    if action == "resume":
        with _open_library(data_dir) as catalogue:
            starter = _follow_up_starter(data_dir, catalogue)
            runner = JobRunner(store, data_dir, catalogue, follow_up_starter=starter)
            try:
                job = runner.submit_resume(job_id)
            except PixanoDataError as error:
                typer.echo(f"Error: {error}", err=True)
                raise typer.Exit(code=1) from None
            typer.echo(
                f"Job '{job_id}' resuming (status: {job.status}). "
                f"Poll with: pixano data jobs {data_dir} show {job_id}"
            )
            runner.join()
        final = store.get_job(job_id)
        typer.echo(f"Job '{job_id}' -> {final.status if final else 'unknown'}.")
        if final is None or final.status != "done":
            if final is not None and final.error.get("message"):
                typer.echo(f"Error: {final.error['message']}", err=True)
            raise typer.Exit(code=1)
        _echo_follow_ups(final.follow_ups)
        return
    if action == "rollback":
        with _open_library(data_dir, "Nothing was changed", to_import=False) as catalogue:
            try:
                removed = JobRunner(store, data_dir, catalogue).rollback(job_id)
            except _REFUSED as error:
                typer.echo(f"Error: {error}", err=True)
                raise typer.Exit(code=1) from None
        summary = ", ".join(f"{name}: -{count}" for name, count in removed.items()) or "version restore"
        typer.echo(f"Job '{job_id}' rolled back ({summary}).")
        return
    raise typer.BadParameter(f"Unknown action '{action}' (list, show, cancel, resume, rollback).")
