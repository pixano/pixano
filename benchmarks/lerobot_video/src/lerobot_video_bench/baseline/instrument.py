# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Time the phases of the import that ships, without changing its code.

The import runs in this process, and the functions it calls are wrapped for the length of the
run, then restored. Phases, from the source to the table:

- ``importer.*``: the LeRobot importer (analysis, fingerprint, the batches it produces, frame
  extraction, the video rows);
- ``layout.parse``: reading ``meta/episodes`` (how often it is re-read is a finding);
- ``parquet.read[<caller>]``: Parquet reads, by the function that asked (the per-episode reads of
  a shared data shard are another finding);
- ``decode.ffmpeg``, ``probe.ffprobe``: the media tools, with their CPU time as child processes;
- ``media.resolve``: what embed mode copies into a row;
- ``engine.*``: buffering, validation, previews, census, finalize, promote;
- ``lance.add_records``, ``lance.scalar_indexes``, ``lance.optimize[<table>]``: the writes to Lance,
  with the bytes a compaction writes.

Every target is checked before anything is patched: if a function was renamed (by a later
refactor of the importer), the run stops instead of quietly measuring less.
"""

import subprocess
import sys
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterator

from ..measure.phases import PhaseRecorder
from ..measure.storage import added_bytes, file_sizes


@dataclass
class _Patch:
    owner: Any
    name: str
    original: Any
    inherited: bool = False


@dataclass
class Instrumentation:
    """The patches in place, to restore them."""

    patches: list[_Patch] = field(default_factory=list)

    def restore(self) -> None:
        """Put every original function back, in reverse order."""
        for patch in reversed(self.patches):
            if patch.inherited:
                delattr(patch.owner, patch.name)
            else:
                setattr(patch.owner, patch.name, patch.original)
        self.patches.clear()


def _caller_name(depth: int = 2) -> str:
    frame = sys._getframe(depth)
    return frame.f_code.co_name


def _jpeg_output(command: list[str]) -> Path | None:
    target = command[-1] if command else ""
    return Path(target).parent if isinstance(target, str) and target.endswith(".jpg") else None


def _media_bytes(rows: Any) -> int:
    total = 0
    for table_rows in rows.values() if isinstance(rows, dict) else []:
        for row in table_rows if isinstance(table_rows, list) else []:
            total += len(getattr(row, "raw_bytes", b"") or b"")
    return total


@contextmanager
def instrumented(recorder: PhaseRecorder) -> Iterator[Instrumentation]:
    """Wrap the import's functions for the duration of the block."""
    import lancedb.table
    import pyarrow.parquet as pq

    from pixano.datasets.dataset import Dataset
    from pixano.datasets.io import engine as engine_module
    from pixano.datasets.io import media as media_module
    from pixano.datasets.io.formats.lerobot import importer as importer_module
    from pixano.datasets.io.formats.lerobot import layout as layout_module

    importer_cls = importer_module.LeRobotImporter
    engine_cls = engine_module.ImportEngine
    targets: list[tuple[Any, str]] = [
        (subprocess, "run"),
        (pq, "read_table"),
        (pq, "read_schema"),
        (layout_module, "parse_layout"),
        (importer_module, "parse_layout"),
        (importer_cls, "analyze"),
        (importer_cls, "source_fingerprint"),
        (importer_cls, "resolve_info"),
        (importer_cls, "iter_batches"),
        (importer_cls, "_episode_rows"),
        (importer_cls, "_extract_frames"),
        (importer_cls, "_video_row"),
        (media_module.MediaResolver, "resolve"),
        (engine_cls, "run"),
        (engine_cls, "_flush_rows"),
        (engine_cls, "_finalize"),
        (engine_cls, "_promote"),
        (engine_module, "_stamp_image_previews"),
        (engine_module, "validate_batch"),
        (engine_module._MediaCensus, "observe_rows"),
        (Dataset, "add_records"),
        (Dataset, "create_scalar_indexes"),
        (lancedb.table.LanceTable, "optimize"),
    ]
    missing = [f"{getattr(owner, '__name__', owner)}.{name}" for owner, name in targets if not hasattr(owner, name)]
    if missing:
        raise RuntimeError(f"instrumentation targets not found (did the importer change?): {missing}")

    instrumentation = Instrumentation()

    def patch(owner: Any, name: str, make: Callable[[Any], Any]) -> None:
        inherited = isinstance(owner, type) and name not in owner.__dict__
        original = owner.__dict__[name] if isinstance(owner, type) and not inherited else getattr(owner, name)
        instrumentation.patches.append(_Patch(owner, name, original, inherited))
        if isinstance(original, staticmethod):
            setattr(owner, name, staticmethod(make(original.__func__)))
        else:
            setattr(owner, name, make(original))

    def timed(phase: str) -> Callable[[Any], Any]:
        def make(original):
            def wrapper(*args, **kwargs):
                with recorder.phase(phase):
                    return original(*args, **kwargs)

            return wrapper

        return make

    def subprocess_run(original):
        def wrapper(*args, **kwargs):
            command = args[0] if args else kwargs.get("args", [])
            tool = Path(str(command[0])).name if isinstance(command, (list, tuple)) and command else "?"
            phase = {"ffmpeg": "decode.ffmpeg", "ffprobe": "probe.ffprobe"}.get(tool, "subprocess.other")
            with recorder.phase(phase) as counters:
                result = original(*args, **kwargs)
                folder = _jpeg_output(list(command)) if tool == "ffmpeg" else None
                if folder is not None and folder.is_dir():
                    jpegs = list(folder.glob("*.jpg"))
                    counters["jpeg_files"] = len(jpegs)
                    counters["jpeg_tmp_bytes"] = sum(p.stat().st_size for p in jpegs)
            return result

        return wrapper

    def parquet_read(kind: str):
        def make(original):
            def wrapper(source, *args, **kwargs):
                caller = _caller_name()
                with recorder.phase(f"parquet.{kind}[{caller}]") as counters:
                    result = original(source, *args, **kwargs)
                    if isinstance(source, (str, Path)) and Path(source).is_file():
                        counters["file_bytes"] = Path(source).stat().st_size
                    if kind == "read_table":
                        counters["rows"] = result.num_rows
                return result

            return wrapper

        return make

    def iter_batches(original):
        def wrapper(*args, **kwargs):
            return recorder.timed_iter("importer.produce", original(*args, **kwargs))

        return wrapper

    def resolve(original):
        def wrapper(*args, **kwargs):
            with recorder.phase("media.resolve") as counters:
                result = original(*args, **kwargs)
                counters["embedded_bytes"] = len(getattr(result, "raw_bytes", b"") or b"")
            return result

        return wrapper

    def add_records(original):
        def wrapper(self, rows, *args, **kwargs):
            with recorder.phase("lance.add_records") as counters:
                counters["rows"] = sum(len(v) for v in rows.values()) if isinstance(rows, dict) else 0
                counters["media_bytes"] = _media_bytes(rows)
                return original(self, rows, *args, **kwargs)

        return wrapper

    def optimize(original):
        def wrapper(self, *args, **kwargs):
            path = Path(getattr(self, "_dataset_path", "") or "")
            before = file_sizes(path)
            with recorder.phase(f"lance.optimize[{self.name}]") as counters:
                result = original(self, *args, **kwargs)
                counters["bytes_written"] = added_bytes(before, file_sizes(path))
            return result

        return wrapper

    try:
        patch(subprocess, "run", subprocess_run)
        patch(pq, "read_table", parquet_read("read_table"))
        patch(pq, "read_schema", parquet_read("read_schema"))
        patch(layout_module, "parse_layout", timed("layout.parse"))
        patch(importer_module, "parse_layout", timed("layout.parse"))
        patch(importer_cls, "analyze", timed("importer.analyze"))
        patch(importer_cls, "source_fingerprint", timed("importer.fingerprint"))
        patch(importer_cls, "resolve_info", timed("importer.resolve_info"))
        patch(importer_cls, "iter_batches", iter_batches)
        patch(importer_cls, "_episode_rows", timed("importer.episode_rows"))
        patch(importer_cls, "_extract_frames", timed("importer.extract_frames"))
        patch(importer_cls, "_video_row", timed("importer.video_row"))
        patch(media_module.MediaResolver, "resolve", resolve)
        patch(engine_cls, "run", timed("engine.run"))
        patch(engine_cls, "_flush_rows", timed("engine.flush"))
        patch(engine_cls, "_finalize", timed("engine.finalize"))
        patch(engine_cls, "_promote", timed("engine.promote"))
        patch(engine_module, "_stamp_image_previews", timed("engine.previews"))
        patch(engine_module, "validate_batch", timed("engine.validate"))
        patch(engine_module._MediaCensus, "observe_rows", timed("engine.census"))
        patch(Dataset, "add_records", add_records)
        patch(Dataset, "create_scalar_indexes", timed("lance.scalar_indexes"))
        patch(lancedb.table.LanceTable, "optimize", optimize)
        yield instrumentation
    finally:
        instrumentation.restore()
