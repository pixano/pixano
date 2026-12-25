# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Tests of the worker's startup sequence."""

import pytest
from pixano_worker import __main__ as entrypoint
from pixano_worker.schema import SchemaVersionError

from pixano.db import DatabaseNotReadyError


ENV = {
    "PIXANO_DATABASE_URL": "postgresql://pixano:motdepasse@postgres:5432/pixano",
    "PIXANO_INFERENCE_URL": "http://pixano-inference:7463",
    "PIXANO_LIBRARY_DIR": "/data/library",
    "PIXANO_MEDIA_ROOT": "/medias",
    "PIXANO_INFERENCE_MEDIA_ROOT": "/medias",
}


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch, tmp_path) -> list[str]:
    """Replace each startup step with a trace, and cut the loop short."""
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("PIXANO_WORKER_HEARTBEAT", str(tmp_path / "heartbeat"))

    order: list[str] = []
    monkeypatch.setattr(entrypoint, "wait_for_database", lambda *a: order.append("database"))
    monkeypatch.setattr(entrypoint, "wait_for_inference", lambda *a: order.append("inference"))
    monkeypatch.setattr(entrypoint, "check_schema", lambda database: order.append("application schema"))
    monkeypatch.setattr(entrypoint, "psycopg", _FakePsycopg())
    monkeypatch.setattr(entrypoint, "ensure_schema", lambda conn: order.append("schema"))
    monkeypatch.setattr(entrypoint, "default_registry", _FakeRegistry)

    async def _stop(*_args: object) -> None:
        order.append("loop")
        raise KeyboardInterrupt

    monkeypatch.setattr(entrypoint, "serve", _stop)
    return order


class _FakeRegistry:
    """A registry that declares nothing, to isolate the startup order."""

    def __init__(self, *_args: object, **_kwargs: object) -> None:
        """The registry receives the inference address, which a fake ignores."""

    def declare(self, *_args: object) -> int:
        return 0

    def names(self) -> list[str]:
        return []


class _FakeConnection:
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


class _FakePsycopg:
    Error = Exception

    def connect(self, *_args, **_kwargs) -> _FakeConnection:
        return _FakeConnection()


def test_the_schema_is_checked_between_the_two_waits(steps: list[str]) -> None:
    """An incompatible schema is fatal: the operator must learn it right away, not after a
    long wait for an inference server this worker will not use."""
    with pytest.raises(KeyboardInterrupt):
        entrypoint.main()

    assert steps == ["database", "application schema", "schema", "inference", "loop"]


def test_an_incompatible_schema_stops_the_worker(steps: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(_conn: object) -> None:
        raise SchemaVersionError("version 1 ≠ version 2")

    monkeypatch.setattr(entrypoint, "ensure_schema", refuse)

    assert entrypoint.main() == 1
    assert "inference" not in steps


def test_a_database_that_pixano_init_did_not_migrate_stops_the_worker(
    steps: list[str], monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """It says which command to run, and touches nothing (ARCH-7)."""

    def refuse(_database: object) -> None:
        raise DatabaseNotReadyError("the production database is behind: run `pixano init`")

    monkeypatch.setattr(entrypoint, "check_schema", refuse)

    assert entrypoint.main() == 1
    assert "pixano init" in caplog.text
    assert steps == ["database"]


def test_a_database_failure_stops_the_worker(steps: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A database unreachable at the time of the DDL is no reason to carry on."""

    def fail(_conn: object) -> None:
        raise entrypoint.psycopg.Error("permission denied")

    monkeypatch.setattr(entrypoint, "ensure_schema", fail)

    assert entrypoint.main() == 1
    assert "inference" not in steps


def test_the_worker_exits_without_waiting_for_its_threads(steps: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """A normal exit would wait for threads that never return: the worker would never quit."""

    async def stopped(*_args: object) -> int:
        return 0

    exits: list[int] = []
    monkeypatch.setattr(entrypoint, "serve", stopped)
    monkeypatch.setattr(entrypoint, "_exit_now", exits.append)

    entrypoint.main()

    assert exits == [0]


def test_a_worker_that_gave_up_exits_in_error(steps: list[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """The exit code is what the restart policy sees: a persistent failure exits with 1."""

    async def gave_up(*_args: object) -> int:
        return 1

    exits: list[int] = []
    monkeypatch.setattr(entrypoint, "serve", gave_up)
    monkeypatch.setattr(entrypoint, "_exit_now", exits.append)

    entrypoint.main()

    assert exits == [1]
