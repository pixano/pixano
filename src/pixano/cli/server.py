# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Optional

import typer


server_app = typer.Typer(help="Pixano server commands.")


@server_app.command()
def run(
    data_dir: str = typer.Argument(..., help="Path to data directory (the one given to `pixano init`)."),
    aws_endpoint: Optional[str] = typer.Option(
        None,
        help="S3 endpoint URL, use 'AWS' if not provided. Used if library_dir is an S3 path.",
    ),
    aws_region: Optional[str] = typer.Option(
        None,
        help="S3 region name, not always required for private storages. Used if library_dir is an S3 path.",
    ),
    aws_access_key: Optional[str] = typer.Option(
        None,
        help="S3 AWS access key. Used if library_dir is an S3 path.",
    ),
    aws_secret_key: Optional[str] = typer.Option(
        None,
        help="S3 AWS secret key. Used if library_dir is an S3 path.",
    ),
    host: str = typer.Option("127.0.0.1", help="Pixano app URL host."),
    port: int = typer.Option(7492, help="Pixano app URL port."),
    pixano_inference_url: Optional[str] = typer.Option(
        None,
        help="Pixano inference API url.",
    ),
) -> None:
    """Launch the Pixano annotation server."""
    with _obeying_sigterm():
        from pydantic import ValidationError

        from pixano.api.serve import App
        from pixano.db import ProductionDatabaseError

        try:
            App(
                data_dir,
                aws_endpoint=aws_endpoint,
                aws_region=aws_region,
                aws_access_key=aws_access_key,
                aws_secret_key=aws_secret_key,
                host=host,
                port=port,
                pixano_inference_url=pixano_inference_url,
            )
        except ProductionDatabaseError as error:
            typer.echo(f"Error: {error}", err=True)
            raise typer.Exit(code=1) from None
        except ValidationError as error:
            # The reasons alone: the error in full repeats the settings, the keys of S3 among them.
            for reason in error.errors(include_url=False, include_input=False):
                setting = "".join(f"{name}: " for name in reason["loc"])
                typer.echo(f"Error: {setting}{reason['msg'].removeprefix('Value error, ')}", err=True)
            raise typer.Exit(code=1) from None


@contextmanager
def _obeying_sigterm() -> Iterator[None]:
    """Obey `docker stop` before Uvicorn does, which is once the server serves.

    The system ignores a signal that has no handler when it is for the first process of a container: a server that is
    still starting would be killed ten seconds later.
    """

    def end(number: int, _: object) -> None:
        # As without a handler. The first process of a container goes on after that.
        signal.signal(number, signal.SIG_DFL)
        signal.raise_signal(number)
        raise SystemExit

    if threading.current_thread() is not threading.main_thread() or signal.getsignal(signal.SIGTERM) != signal.SIG_DFL:
        yield
        return
    signal.signal(signal.SIGTERM, end)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
