# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import asyncio
import json
import logging
from collections.abc import Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import anyio.to_thread
from fastapi import FastAPI
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from s3path import S3Path
from starlette.middleware.gzip import GZipMiddleware

from pixano.__version__ import __version__
from pixano.api.jobs.events import EventBroker
from pixano.api.routers import include_api_routers
from pixano.api.settings import Settings, get_settings
from pixano.api.startup import FIRST_CHECK_S, DatabaseStartup, stop_process
from pixano.datasets.utils.errors import (
    DatasetBusyError,
    DatasetNotFoundError,
    DatasetSpecVersionError,
    LibraryMissingError,
    NameTakenError,
    TableMissingError,
    make_folder,
)
from pixano.db import DATABASE_FAILED, Catalogue, Database, ProductionDatabaseError


# Media blobs are already compressed (JPEG/PNG/MP4); running them through gzip
# burns request-thread CPU (which competes with background import jobs) for no
# size win. Bypass by route shape — cheaper than sniffing content types.
#
# Event streams are here for a different reason: gzip buffers, and a buffered
# stream is not a stream. The browser never sees its first byte, so the
# connection sits in CONNECTING and nothing ever arrives. It only shows with a
# real client — curl sends no Accept-Encoding by default, so the middleware
# passes it through untouched and the stream appears to work.
_GZIP_BYPASS_SUFFIXES = ("/blob", "/preview", "/events")
_GZIP_BYPASS_SEGMENTS = ("/sframes/batch", "/media/")


class SelectiveGZipMiddleware(GZipMiddleware):
    """GZip that leaves blob and frame-stream routes uncompressed."""

    async def __call__(self, scope, receive, send):
        """Bypass compression for media routes; defer to gzip elsewhere."""
        if scope["type"] == "http":
            path = scope.get("path", "")
            if path.endswith(_GZIP_BYPASS_SUFFIXES) or any(seg in path for seg in _GZIP_BYPASS_SEGMENTS):
                await self.app(scope, receive, send)
                return
        await super().__call__(scope, receive, send)


def _writes_as_json(value: Any) -> bool:
    """Whether a value can be written as the answers are: `JSONResponse` writes no NaN and no infinity."""
    try:
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
    except (TypeError, ValueError):
        return False
    return True


def _writable_validation_errors(errors: Sequence[Any]) -> list[Any]:
    """The errors that FastAPI answers to an invalid request, without the parts that JSON cannot write.

    Python reads NaN, Infinity and 1e400 in a body as numbers that JSON cannot write back. An error keeps
    its ``input``, then its ``ctx``, unless it holds such a number; its ``type``, ``loc`` and ``msg`` still
    say what is wrong (API-4, API-5).

    Args:
        errors: The errors of the request, as `RequestValidationError.errors` gives them.

    Returns:
        The errors as FastAPI's own handler answers them; one that JSON cannot write loses its ``input``,
        then its ``ctx``, until JSON writes it.
    """
    written = []
    for error in jsonable_encoder(errors):
        for part in ("input", "ctx"):
            if not isinstance(error, dict) or _writes_as_json(error):
                break
            error = {key: value for key, value in error.items() if key != part}
        written.append(error)
    return written


def _lifespan(settings: Settings, startup: DatabaseStartup):
    """Build the app lifespan: a wider threadpool, the job event listener, and the wait for the database."""

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Raise the sync-endpoint threadpool above anyio's 40-token default.

        Every data endpoint is sync `def`, and blob/frame downloads hold a token
        for their full duration — a gallery plus a video workspace plus job polling
        exhausts 40 while a background import competes for CPU.

        The job event listener starts here so that one connection serves every open
        stream, instead of one per browser tab.
        """
        anyio.to_thread.current_default_thread_limiter().total_tokens = 100
        broker = EventBroker(settings.queue_url)
        broker.start()
        app.state.job_events = broker
        had_passed = startup.begin()
        waiting = asyncio.create_task(startup.wait(), name="pixano-database-wait")
        try:
            if had_passed:
                # So that the first request finds the server ready.
                await asyncio.wait([waiting], timeout=FIRST_CHECK_S)
            yield
        finally:
            waiting.cancel()
            await asyncio.gather(waiting, return_exceptions=True)
            startup.close()
            await broker.stop()
            app.state.database.close()

    return lifespan


def _recover_imports(settings: Settings, catalogue: Catalogue) -> None:
    """Replay interrupted staging journals and mark orphaned import jobs as interrupted (spec §8/§9)."""
    if (
        isinstance(settings.library_dir, Path)
        and not isinstance(settings.library_dir, S3Path)
        and settings.library_dir.name == "library"
    ):
        try:
            from pixano.datasets.io.jobs import boot_recover

            boot_recover(settings.library_dir.parent, catalogue)
        except Exception:  # pragma: no cover - recovery must never block boot
            logging.getLogger(__name__).warning("Data IO boot recovery failed", exc_info=True)


class _ModelsFiles(StaticFiles):
    """The files of the models folder, which may be missing: the answer is 404 until it is there."""

    def __init__(self, models_dir: Path) -> None:
        super().__init__(directory=models_dir, check_dir=False)

    async def check_config(self) -> None:
        """Ask nothing of the folder: `StaticFiles` would fail each request while it is missing."""


def _make_models_dir(settings: Settings) -> None:
    """Make the models folder. Without it, or the storage that holds it, the server goes on (ARCH-63)."""
    assert settings.models_dir is not None
    try:
        make_folder(settings.models_dir, never=settings.library_dir)
    except OSError as error:
        logging.getLogger(__name__).warning("the models folder cannot be made: %s", error)


def create_app(settings: Settings | None = None, stop: Callable[[], None] = stop_process) -> FastAPI:
    """Create and configure the Pixano app.

    Args:
        settings: App settings, which every route is given. By default, those of the environment.
        stop: Stops the server, when a production database that answered late is refused.

    Returns:
        The Pixano app.

    Raises:
        DatabaseNotReadyError: `pixano init` has not set up the production database, or has not
            brought it to the version of this release.
    """
    # Not as the default of the argument: an environment that is wrong would then fail every import of this module.
    settings = settings or Settings()
    # One for all the requests: its connections are pooled (ARCH-10).
    database = Database(settings.database_url)
    catalogue = Catalogue(database, settings.library_dir)

    def prepare_storage() -> None:
        _make_models_dir(settings)
        _recover_imports(settings, catalogue)

    # Before the storage is touched: a server that is refused changes nothing there.
    startup = DatabaseStartup(settings, stop, on_passed=prepare_storage)
    startup.start()

    # Create app
    app = FastAPI(
        title="Pixano",
        version=__version__,
        default_response_class=JSONResponse,
        lifespan=_lifespan(settings, startup),
    )
    app.state.database_startup = startup
    app.state.database = database
    app.state.catalogue = catalogue

    # The routes serve the deployment that was checked, not the one that the environment names.
    async def settings_of_the_app() -> Settings:
        """Asynchronous, or it would wait for a thread: the readiness answers while all of them are busy."""
        return settings

    app.dependency_overrides[get_settings] = settings_of_the_app

    @app.exception_handler(DatasetBusyError)
    async def dataset_busy_handler(_request, error: DatasetBusyError):
        return JSONResponse(status_code=409, content={"detail": {"code": error.code, "message": str(error)}})

    @app.exception_handler(NameTakenError)
    async def name_taken_handler(_request, error: NameTakenError):
        return JSONResponse(status_code=409, content={"detail": {"code": error.code, "message": str(error)}})

    @app.exception_handler(DatasetNotFoundError)
    async def dataset_not_found_handler(_request, error: DatasetNotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(error)})

    @app.exception_handler(TableMissingError)
    async def table_missing_handler(_request, error: TableMissingError):
        # A dataset has its tables from its creation (DATA-54): a part of its storage was lost, which is for the log.
        logging.getLogger(__name__).error("a request met a table that was lost: %s", error)
        return JSONResponse(status_code=404, content={"detail": str(error)})

    # Whatever route meets it: the request is not at fault, the dataset is to be imported again (DATA-65, API-4).
    @app.exception_handler(DatasetSpecVersionError)
    async def dataset_spec_version_handler(_request, error: DatasetSpecVersionError):
        return JSONResponse(status_code=409, content={"detail": str(error)})

    # FastAPI's own answer, but one that JSON can write: its default handler fails, and answers 500, on a
    # body that holds a number such as NaN or 1e400 (API-5).
    @app.exception_handler(RequestValidationError)
    async def request_validation_handler(_request, error: RequestValidationError):
        return JSONResponse(status_code=422, content={"detail": _writable_validation_errors(error.errors())})

    @app.exception_handler(ProductionDatabaseError)
    async def database_handler(_request, error: ProductionDatabaseError):
        # The error can name a host, or a file of the server: that is for the log.
        logging.getLogger(__name__).error("the production database failed a request: %s", error)
        return JSONResponse(status_code=503, content={"detail": DATABASE_FAILED})

    @app.exception_handler(LibraryMissingError)
    async def library_missing_handler(_request, error: LibraryMissingError):
        return JSONResponse(status_code=503, content={"detail": str(error)})

    app.add_middleware(SelectiveGZipMiddleware, minimum_size=500)
    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=False,
            allow_methods=["*"],
            allow_headers=["*"],
        )

    # Mount models folder
    if settings.models_dir is None:
        raise FileNotFoundError("Model directory not provided")
    app.mount("/app_models", _ModelsFiles(settings.models_dir), name="models")

    # Health endpoint
    @app.get("/health", tags=["Health"], operation_id="health_check")
    def health_check() -> dict[str, str]:
        """Health check endpoint."""
        return {"status": "ok"}

    # Include routers
    include_api_routers(app)

    return app
