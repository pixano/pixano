# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import asyncio
import warnings
from functools import lru_cache
from importlib.resources import files
from pathlib import Path

import fastapi
import uvicorn
from fastapi import HTTPException
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from pixano.api.display import display_cli, display_colab, display_ipython
from pixano.api.main import create_app
from pixano.api.routers import API_PREFIXES
from pixano.api.settings import Settings, get_settings


LOGO = """
                             ▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▓▒
                           ▒▓▒                                       ▓
              █▓          ▓▓                                         ▓
                        ▒▓▒   ▒▓▓▓▓▓ ▒▓   ▓▒▒▓▓▓▓▒     ▒▓▓▓▓▓▒       ▓
▓▓ ▓▓▓▓▓▓▒    ▓▒  ▒▓   ▓▒   ▒▓      ▓██   ██     ▓▒  ▒█▓     ▒█▓     ▓
███      ▓▓   █▒   ▓█      ▒█▒       ██   █▒     ▒█  ▓▒        █     ▓
██        █▒  █▒    ▒█▓     █▒       ██   █▒     ▒█  ▓▓        █     ▓
██        █▒  █▒    ▓█▓█     █▒     ▓██   █▒     ▒█   ██     ▓█▒     ▓
██▓▒    ▒▓▒   █▒   ▓▒  ▒█▓    ▒▓▓▓▓▓ ▒▓   ▓      ▒▓    ▒▓▓▓▓▓▒       ▓
██  ▒▓▓▒▒     ▒   ▒      ▒▓▒                                         ▓
██                         █▓                                        ▓
"""
ASSETS_PATH = str(files("pixano").joinpath("api/dist/_app"))
TEMPLATE_PATH = str(files("pixano").joinpath("api/dist"))
LEGACY_ASSETS_PATH = str(files("pixano").joinpath("api/legacy_dist/_legacy_app"))
LEGACY_TEMPLATE_PATH = str(files("pixano").joinpath("api/legacy_dist"))
# The legacy UI's switch button sets this cookie to NEW_UI_COOKIE_VALUE; the new UI's sets it back
# to "legacy". Any value other than NEW_UI_COOKIE_VALUE serves the legacy UI.
UI_VERSION_COOKIE = "pixano_ui_version"
NEW_UI_COOKIE_VALUE = "next"
NON_SPA_PREFIXES = (
    *API_PREFIXES,
    "/_app",
    "/_legacy_app",
    "/app_models",
    "/health",
    "/docs",
    "/redoc",
    "/openapi.json",
)


def serves_new_ui(new_ui_enabled: bool, ui_version_cookie: str | None) -> bool:
    """Whether the root page serves the v1.0 workspace UI rather than the legacy one.

    The legacy UI is the default. The new one is served only when the deployment enables it and
    the browser asked for it: a cookie left by an earlier deployment cannot reach it once the
    deployment turns it off.

    Args:
        new_ui_enabled: The deployment's ACTIVATE_UI_V1_0 setting.
        ui_version_cookie: The browser's UI_VERSION_COOKIE value, if any.

    Returns:
        True to serve the new UI, False to serve the legacy UI.
    """
    return new_ui_enabled and ui_version_cookie == NEW_UI_COOKIE_VALUE


def _create_notebook_task(coro):
    return asyncio.get_running_loop().create_task(coro)


task_functions = {
    "colab": _create_notebook_task,
    "ipython": _create_notebook_task,
    "none": asyncio.run,
}
display_functions = {
    "colab": display_colab,
    "ipython": display_ipython,
    "none": display_cli,
}


class App:
    """The Pixano app.

    Attributes:
        app: FastAPI App.
        config: App config.
        server: App server.
    """

    app: fastapi.FastAPI
    config: uvicorn.Config
    server: uvicorn.Server

    def __init__(
        self,
        data_dir: str = ".",
        *,
        library_dir: str | None = None,
        models_dir: str | None = None,
        aws_endpoint: str | None = None,
        aws_region: str | None = None,
        aws_access_key: str | None = None,
        aws_secret_key: str | None = None,
        host: str = "127.0.0.1",
        port: int = 7492,
        pixano_inference_url: str | None = None,
    ):
        """Initialize and serve the Pixano app.

        Args:
            data_dir: Root data directory containing library/ and
                models/ subdirectories.
            library_dir: Override for the library directory. If not
                provided, defaults to data_dir/library.
            models_dir: Override for the models directory. If not
                provided, defaults to data_dir/models.
            aws_endpoint: S3 endpoint URL, use 'AWS' if not provided.
                Used if library_dir is an S3 path.
            aws_region: S3 region name, not always required for
                private storages. Used if library_dir is an S3 path.
            aws_access_key: S3 AWS access key. Used if library_dir is
                an S3 path.
            aws_secret_key: S3 AWS secret key. Used if library_dir
                is an S3 path.
            host: App host.
            port: App port.
            pixano_inference_url: Pixano inference URL if any.

        Raises:
            ProductionDatabaseError: `pixano init` has not set up the production database, or has not
                brought it to the version of this release.
        """

        # Override app settings
        @lru_cache
        def get_settings_override():
            inference_providers: dict = {}
            if pixano_inference_url is not None:
                from pixano.inference.providers.pixano_inference import PixanoInferenceProvider

                provider = PixanoInferenceProvider(url=pixano_inference_url)
                inference_providers[provider.name] = provider
            kwargs: dict = {
                "data_dir": data_dir,
                "aws_endpoint": aws_endpoint,
                "aws_region": aws_region,
                "aws_access_key": aws_access_key,
                "aws_secret_key": aws_secret_key,
                "inference_providers": inference_providers,
            }
            if inference_providers:
                kwargs["default_inference_provider"] = next(iter(inference_providers))
            if library_dir is not None:
                kwargs["library_dir"] = library_dir
            if models_dir is not None:
                kwargs["models_dir"] = models_dir
            return Settings(**kwargs)

        # Create app
        settings = get_settings_override()
        templates = Jinja2Templates(directory=TEMPLATE_PATH)
        legacy_templates = Jinja2Templates(directory=LEGACY_TEMPLATE_PATH)
        # A production database that answers late, and is refused, stops the server that waited for it.
        self.app = create_app(settings=settings, stop=lambda: setattr(self.server, "should_exit", True))
        self.app.dependency_overrides[get_settings] = get_settings_override

        @self.app.get("/", response_class=HTMLResponse)
        def main_page(request: fastapi.Request):
            if serves_new_ui(settings.activate_ui_v1_0, request.cookies.get(UI_VERSION_COOKIE)):
                return templates.TemplateResponse(request, "index.html")
            return legacy_templates.TemplateResponse(request, "index.html")

        def root_static_file(filename: str, media_type: str) -> FileResponse:
            # favicon.ico and robots.txt are static files of the legacy app; the new UI's bundle
            # does not ship them.
            path = Path(LEGACY_TEMPLATE_PATH) / filename
            if not path.is_file():
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(path, media_type=media_type)

        @self.app.api_route("/favicon.ico", methods=["GET", "HEAD"], include_in_schema=False)
        def favicon():
            return root_static_file("favicon.ico", "image/x-icon")

        @self.app.api_route("/robots.txt", methods=["GET", "HEAD"], include_in_schema=False)
        def robots():
            return root_static_file("robots.txt", "text/plain")

        def _is_non_spa_path(path: str) -> bool:
            return any(path == prefix or path.startswith(f"{prefix}/") for prefix in NON_SPA_PREFIXES)

        try:
            self.app.mount("/_app", StaticFiles(directory=ASSETS_PATH), name="assets")
        # TODO: properly define environment variable for production to raise a RuntimeError accordingly
        except RuntimeError:
            warnings.warn(
                "Pixano app assets not found. If it is a production environment, this is not expected, "
                "check if you have built the assets for the UI."
            )

        try:
            self.app.mount("/_legacy_app", StaticFiles(directory=LEGACY_ASSETS_PATH), name="legacy_assets")
        except RuntimeError:
            warnings.warn(
                "Legacy app assets not found. If it is a production environment, this is not expected, "
                "check if you have built the assets for the legacy UI."
            )

        @self.app.get("/{full_path:path}", include_in_schema=False)
        async def hash_spa_redirect(request: fastapi.Request, full_path: str):
            request_path = request.url.path
            if _is_non_spa_path(request_path):
                raise HTTPException(status_code=404, detail="Not Found")

            hash_url = f"/#/{full_path}" if full_path else "/"
            if request.url.query:
                hash_url = f"{hash_url}?{request.url.query}"
            return RedirectResponse(url=hash_url, status_code=307)

        self.config = uvicorn.Config(self.app, host=host, port=port)
        self.server = uvicorn.Server(self.config)

        # Serve app
        task_functions[self.get_env()](self.server.serve())  # type: ignore[operator]
        if self.app.state.database_startup.refusal is not None:
            raise self.app.state.database_startup.refusal

    def display(self, height: int = 1000) -> None:
        """Display the Pixano app.

        Args:
            height: Frame height.
        """
        # Wait for app to be online
        while not self.server.started:
            task_functions[self.get_env()](asyncio.sleep(0.1))  # type: ignore[operator, call-overload]

        # Display app
        for server in self.server.servers:
            for socket in server.sockets:
                address = socket.getsockname()
                display_functions[self.get_env()](url=f"http://{address[0]}", port=address[1], height=height)  # type: ignore[operator]

    def get_env(self) -> str:
        """Get the app's current running environment.

        Returns:
            Running environment.
        """
        # If Google colab import succeeds
        try:
            import google.colab  # noqa: F401, I001 #type: ignore
            import IPython
        except ImportError:
            pass
        else:
            if IPython.get_ipython() is not None:
                return "colab"

        # If IPython import succeeds
        try:
            import IPython
        except ImportError:
            pass
        else:
            ipython = IPython.get_ipython()
            if ipython is not None and ipython.has_trait("kernel"):
                return "ipython"

        # Else
        return "none"


if __name__ == "__main__":
    from pixano.cli import main

    main()
