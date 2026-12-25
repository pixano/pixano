# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Pixano data import/export CLI (spec §9) — a thin shell over the shared io core."""

import datetime
import json
import shutil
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
    import_dataset,
)
from pixano.datasets.io.jobs import FollowUp, FollowUpStarter, queue_import_follow_ups
from pixano.datasets.utils.errors import DatasetBusyError, LibraryMissingError, require_library
from pixano.datasets.workspaces import WorkspaceType
from pixano.utils import to_snake_case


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


def _render_inferred_schema(schema: Optional[dict]) -> None:
    """Render the plan's resolved schema: views, custom attrs, annotation slots."""
    if not schema:
        return
    typer.echo(f"Schema (workspace: {schema.get('workspace', 'undefined')}):")
    for view_name, descriptor in (schema.get("views") or {}).items():
        attrs = _attr_summary(descriptor)
        typer.echo(f"- View '{view_name}': {descriptor.get('base', '?')}{f' ({attrs})' if attrs else ''}")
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


def _follow_up_starter(data_dir: Path) -> FollowUpStarter:
    """What queues an import's follow-ups on the deployment's job queue, once the import is done.

    The deployment is read when it is called — only for an import with something to queue. The
    dataset is looked for in the library the import wrote it into, under `data_dir`, whatever
    library the environment names.
    """

    def submit(dataset_id: str, follow_ups: list[FollowUp]) -> list[list[FollowUp]]:
        from pixano.api.jobs.follow_ups import submit_follow_ups
        from pixano.api.settings import Settings

        queue_url = Settings(data_dir=data_dir).queue_url
        return submit_follow_ups(queue_url, Path(data_dir) / "library", dataset_id, follow_ups)

    return submit


DATABASE_TIME_S = 15.0
"""How long an import waits for the production database, before it gives up with nothing done."""


def _open_library(data_dir: Path) -> None:
    """Have the library that an import writes into ready, or stop the command and say why (ARCH-63).

    The production database remembers that the library was set up. The first import of a new
    deployment creates it, when no server did, and a library that is missing after that was lost. No
    other setting of the deployment is read, and the queue is asked nothing (IO-82).
    """
    from pixano.db import (
        Database,
        DatabaseUnreachableError,
        ProductionDatabaseError,
        check_schema,
        deployment_database_url,
        is_sqlite,
        open_default_library,
    )

    library_dir = data_dir / "library"
    database_url = deployment_database_url(data_dir)
    try:
        database = Database(database_url)
        try:
            with database.time_limit(DATABASE_TIME_S):
                check_schema(database, data_dir, wait_s=DATABASE_TIME_S)
                open_default_library(database, library_dir, wait_s=DATABASE_TIME_S)
        finally:
            database.close()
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
        typer.echo(f"Error: {error}. Nothing was imported. {advice}.", err=True)
        raise typer.Exit(code=1) from None
    except (ProductionDatabaseError, OSError) as error:
        typer.echo(f"Error: {error}", err=True)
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

    from pixano.datasets.io.engine import ImportEngine
    from pixano.datasets.io.jobs import JobSink, JobStore

    _open_library(data_dir)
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
    follow_ups = queue_import_follow_ups(store, job.id, _follow_up_starter(data_dir), result.dataset_id)
    store.update_job(
        job.id,
        status="done",
        dataset=result.dataset_id,
        manifest_path=str(result.manifest_path or ""),
        progress={"phase": "done", "table_counts": result.table_counts, "final": True},
        follow_ups=follow_ups,
    )
    records = result.table_counts.get("records", 0)
    typer.echo(
        f"Dataset '{result.dataset_path.name}' imported successfully "
        f"({records} record(s), storage: {result.storage_mode}, job {job.id})."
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
    library_dir = data_dir / "library"
    dataset_dir = library_dir / to_snake_case(dataset)
    try:
        require_library(library_dir)
        resolved = Dataset(dataset_dir) if dataset_dir.is_dir() else Dataset.find(dataset, library_dir)
        options = {"include_record_fields": include_record_field} if include_record_field else None
        exported = export_dataset(
            resolved, destination, format=format, media=media, options=options, review_statuses=review_status
        )
    except (PixanoDataError, FileNotFoundError, LibraryMissingError) as error:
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
    dataset: str = typer.Argument(..., help="Dataset name (library folder name)."),
) -> None:
    """Index the standard filter columns and compact a dataset (fast filtered pagination)."""
    from pixano.datasets import Dataset
    from pixano.datasets.locking import dataset_mutation_lock, mark_dataset_mutated
    from pixano.datasets.utils.errors import unless_library_lost

    target = data_dir / "library" / dataset
    try:
        require_library(target.parent)
        if not target.is_dir():
            raise PixanoDataError(f"no dataset at '{target}'.")
        with unless_library_lost(target.parent), dataset_mutation_lock(target):
            ds = Dataset(target)
            with ds.write_lock():
                mark_dataset_mutated(target)
                ds.create_scalar_indexes()
                for name in ds.info.tables:
                    ds.open_table(name).optimize()
            Dataset.invalidate_caches(ds.info.id)
    except (PixanoDataError, DatasetBusyError, FileNotFoundError, LibraryMissingError) as error:
        typer.echo(f"Error: {error}", err=True)
        raise typer.Exit(code=1) from None
    typer.echo(f"Dataset '{dataset}' optimized ({len(ds.info.tables)} table(s) indexed and compacted).")


@data_app.command(name="jobs")
def jobs_command(
    data_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Pixano data directory."),
    action: str = typer.Argument("list", help="list, show, cancel, resume, or rollback."),
    job_id: str = typer.Argument("", help="Job id (for show/cancel)."),
) -> None:
    """Inspect the shared import/export job store (the same one the GUI polls)."""
    from pixano.datasets.io.jobs import JobStore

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
        from pixano.datasets.io.jobs import JobRunner

        _open_library(data_dir)
        runner = JobRunner(store, data_dir, follow_up_starter=_follow_up_starter(data_dir))
        try:
            job = runner.submit_resume(job_id)
        except PixanoDataError as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        typer.echo(
            f"Job '{job_id}' resuming (status: {job.status}). Poll with: pixano data jobs {data_dir} show {job_id}"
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
        from pixano.datasets.io.jobs import JobRunner

        try:
            removed = JobRunner(store, data_dir).rollback(job_id)
        except (PixanoDataError, DatasetBusyError, LibraryMissingError) as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        summary = ", ".join(f"{name}: -{count}" for name, count in removed.items()) or "version restore"
        typer.echo(f"Job '{job_id}' rolled back ({summary}).")
        return
    raise typer.BadParameter(f"Unknown action '{action}' (list, show, cancel, resume, rollback).")


@data_app.command(name="fix-creation-dates")
def fix_creation_dates(
    data_dir: Path = typer.Argument(..., exists=True, file_okay=False, help="Path to data directory."),
) -> None:
    """Fill empty ``creation_date`` fields of all datasets by using their oldest record timestamp."""
    import os

    from pixano.datasets.dataset import Dataset
    from pixano.datasets.locking import dataset_mutation_lock, mark_dataset_mutated

    library_dir = data_dir / "library"
    if not library_dir.is_dir():
        typer.echo(f"Error: Library directory not found at '{library_dir}'.", err=True)
        raise typer.Exit(code=1)

    updated = 0
    skipped = 0

    for info_json in sorted(library_dir.glob("*/info.json")):
        dataset_name = info_json.parent.name
        try:
            with dataset_mutation_lock(info_json.parent):
                raw_info = json.loads(info_json.read_text(encoding="utf-8"))
                if raw_info.get("creation_date", ""):
                    skipped += 1
                    continue

                dataset = Dataset(info_json.parent)
                if "records" not in dataset.info.tables:
                    typer.echo(f"Skipping '{dataset_name}': no records table.", err=True)
                    skipped += 1
                    continue

                table = dataset.open_table("records")
                if table.count_rows() == 0:
                    typer.echo(f"Skipping '{dataset_name}': records table is empty.")
                    skipped += 1
                    continue

                oldest_rows = dataset.get_data(
                    table_name="records",
                    sortcol="created_at",
                    order="asc",
                    limit=1,
                )
                if not oldest_rows:
                    typer.echo(f"Skipping '{dataset_name}': no records found.")
                    skipped += 1
                    continue

                # Naive timestamps were stamped in local time; astimezone converts
                # (rather than relabels) them to UTC.
                oldest_date = oldest_rows[0].created_at.astimezone(datetime.timezone.utc)

                mark_dataset_mutated(info_json.parent)
                backup_path = info_json.with_suffix(".json.bak")
                shutil.copy2(info_json, backup_path)

                # Patch the raw JSON without dropping unknown keys or schemas.
                raw_info["creation_date"] = oldest_date.isoformat()
                tmp_file = info_json.with_suffix(".json.tmp")
                tmp_file.write_text(json.dumps(raw_info, indent=4), encoding="utf-8")
                os.replace(tmp_file, info_json)
                typer.echo(
                    f"Updated '{dataset_name}': creation_date = {raw_info['creation_date']} "
                    f"(backup saved to {backup_path.name})"
                )
                updated += 1

        except DatasetBusyError as error:
            typer.echo(f"Error processing '{dataset_name}': {error}", err=True)
            raise typer.Exit(code=1) from None
        except Exception as e:
            typer.echo(f"Error processing '{dataset_name}': {e}", err=True)
            skipped += 1

    typer.echo(f"\nDone: {updated} dataset(s) updated, {skipped} skipped.")
