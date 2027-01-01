# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The importer contract: the only surface a format author implements (spec §3.1).

An importer has two responsibilities, strictly separated:

- ``analyze(source, spec, limits)`` — side-effect-free, bounded inspection of
  the source producing an :class:`~pixano.datasets.io.plan.ImportPlan` (counts,
  findings, previews, inferred schema). It must use the same parser as
  ingestion so that what was validated is what gets imported.
- ``iter_batches(plan, spec, cursor)`` — stream the source as
  :class:`BatchBundle`s of table rows. Iteration order must be deterministic
  (sorted globs, stable file order): determinism is what makes resume and
  idempotent re-runs possible.

Importers never write to the dataset — the import engine owns all writes.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, ClassVar, Iterator, Literal

from pixano.datasets.dataset_info import DatasetInfo  # noqa: TC001

from .plan import AnalyzeLimits, ImportPlan, Provenance


if TYPE_CHECKING:
    import pyarrow as pa
    from lancedb.pydantic import LanceModel

    from .spec import ImportSpec


Cursor = dict[str, Any]
"""Importer-opaque, JSON-serializable resume position (e.g. ``{"split": "train", "line": 40960}``)."""


@dataclass(frozen=True)
class SourceRef:
    """A reference to an import source."""

    kind: Literal["local_dir", "local_file", "hf_hub"]
    path: Path | None = None
    url: str | None = None

    @classmethod
    def from_string(cls, source: str) -> "SourceRef":
        """Build a SourceRef from a CLI/API source string.

        ``hub://org/repo`` targets the Hugging Face hub; a bare ``org/repo``
        that is not an existing local path resolves to the hub too (the GUI
        and REST clients pass ids verbatim); anything else is a local path.
        """
        if source.startswith("hub://"):
            return cls(kind="hf_hub", url=source.removeprefix("hub://"))
        path = Path(source)
        if not path.exists():
            from .formats.lerobot.hub import is_hub_id

            if is_hub_id(source):
                return cls(kind="hf_hub", url=source.strip())
        return cls(kind="local_dir" if path.is_dir() else "local_file", path=path)

    def location(self) -> str:
        """Human-readable source location."""
        return str(self.path) if self.path is not None else (self.url or "<unknown>")


@dataclass(frozen=True)
class DetectResult:
    """Outcome of a cheap format sniff on a source."""

    confidence: float  # 0.0-1.0
    evidence: str = ""


@dataclass
class BatchBundle:
    """One streamed batch of rows, grouped by table.

    ``tables`` maps canonical table names to either a list of LanceModel rows
    (the ergonomic path) or a ``pyarrow`` RecordBatch/Table (the high-volume
    path). ``cursor`` is the resume position *after* this bundle is committed.
    """

    tables: dict[str, "list[LanceModel] | pa.RecordBatch | pa.Table"]
    cursor: Cursor = field(default_factory=dict)
    provenance: Provenance | None = None


class DatasetImporter(ABC):
    """Base class for format importers (spec §3.1/§7).

    Class attributes declare the importer's identity and guarantees:

    Attributes:
        format_name: Registry name of the format this importer reads.
        importer_version: Semver of the importer code, stamped into dataset
            provenance at import time.
        supports_resume: Whether ``iter_batches`` honors a ``cursor``.
        deterministic_ids: Whether re-running the same source yields the same
            row ids. Importers without deterministic ids are restart-only:
            the engine refuses to resume them.
    """

    format_name: ClassVar[str]
    importer_version: ClassVar[str] = "0.0.0"
    supports_resume: ClassVar[bool] = False
    deterministic_ids: ClassVar[bool] = False

    @property
    def supplies_schema(self) -> bool:
        """Whether this format has a schema of its own, which it supplies when the spec declares none (IO-8).

        One that overrides `resolve_info` has. An `add` import of any other reads its source with the schema
        of its dataset (IO-151).
        """
        return type(self).resolve_info is not DatasetImporter.resolve_info

    def probe(self, source: SourceRef) -> DetectResult | None:
        """Cheaply sniff whether this importer can read the source.

        Returns None when the source does not look like this format.
        """
        return None

    def effective_namespace(self, spec: "ImportSpec", source: SourceRef) -> str:
        """The id namespace actually used for derived ids (rollback anchor).

        Defaults to the spec's namespace, else a source-derived identity —
        the same rule every built-in importer applies.
        """
        if spec.ids.namespace:
            return spec.ids.namespace
        if source.path is not None:
            return source.path.name
        return (source.url or "source").replace("/", "_")

    def source_fingerprint(self, source: SourceRef, spec: "ImportSpec") -> str:
        """Identify all inputs relevant to resume; empty means restart-only.

        Custom importers must opt in with an identity covering their dependencies.
        Built-in formats fingerprint local files or an immutable Hub revision.
        """
        return ""

    def resolve_info(self, spec: "ImportSpec", source: SourceRef | None = None) -> "DatasetInfo":
        """Resolve the target schema for this format.

        The default honors the user's spec (schema block, manifest, or
        workspace preset). Formats with an intrinsic schema (COCO, LeRobot)
        override this to supply it when the spec declares none; ``source``
        is provided so source-dependent schemas (LeRobot cameras) can look.
        """
        from .spec import resolve_dataset_info

        return resolve_dataset_info(spec)

    def files_read(self, source: SourceRef, spec: "ImportSpec") -> dict[str, tuple[str, str]] | None:
        """The record and the view that each file of a source gives with this spec, where they depend on its views.

        An `add` import compares them with what its dataset holds, to tell whether an earlier one read this source
        with other views (IO-54), then the files themselves (`comparison_with`). When the spec declares no schema, the
        views are those that the layout of the source gives. No media is read.

        Returns:
            For the path of each file or folder of frames, relative to the source: the id of its record and the name
            of its view. None when the source cannot be read with this spec, or when the importer does not say.
        """
        return None

    def comparison_with(self, source: SourceRef, spec: "ImportSpec", path: str) -> Callable[[dict[str, Any]], bool]:
        """What tells whether the rows of a view hold already what an import with this spec would write in them.

        An `add` import asks it for the files that `files_read` names, and that may replace another one.

        Args:
            source: The source.
            spec: The spec of the import.
            path: The path of the file or folder of frames, as `files_read` gives it.

        Returns:
            A function that takes the columns `uri`, `raw_bytes`, `content` and `frame_index` of a row, those that its
            table has. It gets each frame stored for a folder of frames or a remote source, also one that the source
            has no more, and the first one of a video.
        """
        return lambda row: True

    def view_names(self, source: SourceRef, spec: "ImportSpec") -> set[str]:
        """The names that the layout of a source can have given to views, when its spec declared none."""
        return set()

    @abstractmethod
    def analyze(self, source: SourceRef, spec: "ImportSpec", limits: AnalyzeLimits) -> ImportPlan:
        """Inspect the source without side effects and produce an import plan."""
        ...

    @abstractmethod
    def iter_batches(
        self,
        source: SourceRef,
        spec: "ImportSpec",
        plan: ImportPlan,
        cursor: Cursor | None = None,
    ) -> Iterator[BatchBundle]:
        """Stream the source as table-row bundles, optionally resuming at a cursor."""
        ...
