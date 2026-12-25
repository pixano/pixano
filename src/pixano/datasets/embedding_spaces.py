# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A dataset's embedding spaces: one table of vectors per model, and the model a search uses by default.

Each model gets its own LanceDB table, with its own dimension, metric and vector index: a job of
one model never rewrites the rows another model's index covers, and two models' jobs never write
the same table (backend-processing §12). The description of the dataset declares each space in a row
of the catalogue, and names the one a search uses when none is named (DATA-43).

A model is its name and its checkpoint: two checkpoints of one name are two spaces, their vectors not
comparable. A space or a caller that does not say its checkpoint — a space recorded by an inference
that could not tell — is that name's, unless their dimensions differ, which proves two models. A new
space's table is `embeddings_<id>`.

This module only says what the spaces are; `Dataset` keeps the tables.
"""

import hashlib
import re
from dataclasses import asdict, dataclass, replace
from typing import Any


#: What names a space's table, before the space's id.
TABLE_PREFIX = "embeddings_"
#: The longest part of a model's name a space's id keeps.
_MAX_SLUG_LENGTH = 40
#: The hexadecimal digits of the hash that tells two checkpoints of one name apart.
_HASH_LENGTH = 8

DEFAULT_METRIC = "cosine"
DEFAULT_SOURCE_VIEW = "image"
DEFAULT_INDEX_TYPE = "IVF_PQ"


class AmbiguousModelError(ValueError):
    """A writer that does not tell its model's checkpoint names several spaces of that model.

    Its vectors cannot go to one of them by guess: they would mix with another checkpoint's, which
    a search could not tell apart.
    """


def space_id(model_id: str, checkpoint: str) -> str:
    """The identifier of a model's space: its name made readable, and a hash of its name and checkpoint.

    Fixed once the space exists: a space recorded without a checkpoint keeps its id when it learns it.
    """
    slug = re.sub(r"[^a-z0-9]+", "-", model_id.lower())[:_MAX_SLUG_LENGTH].strip("-") or "model"
    digest = hashlib.sha256(f"{model_id}\n{checkpoint}".encode()).hexdigest()[:_HASH_LENGTH]
    return f"{slug}-{digest}"


def is_embeddings_table(name: str) -> bool:
    """Whether a table's name is that of a space's table: `TABLE_PREFIX` and an id."""
    return name.startswith(TABLE_PREFIX)


@dataclass(frozen=True)
class EmbeddingSpace:
    """One model's embeddings in a dataset.

    Attributes:
        id: The space's identifier, `space_id` of its model when it was created.
        table: The LanceDB table holding its vectors: `TABLE_PREFIX` and its id.
        model_id: The model's name, as the inference serves it.
        checkpoint: The weights loaded under that name; empty when the space was recorded without it.
        dim: The vectors' dimension.
        metric: The distance a search ranks them by.
        source_view: The views the vectors were computed from.
        index_type: The vector index the table gets once it holds enough vectors.
    """

    id: str
    table: str
    model_id: str
    checkpoint: str
    dim: int
    metric: str = DEFAULT_METRIC
    source_view: str = DEFAULT_SOURCE_VIEW
    index_type: str = DEFAULT_INDEX_TYPE

    def as_document(self) -> dict[str, Any]:
        """The space as the methods of `Dataset` answer it."""
        return asdict(self)

    def is_model(self, model_id: str, checkpoint: str, dim: int | None = None) -> bool:
        """Whether this space holds that model's vectors.

        The same name and checkpoint. A space or a request that does not say its checkpoint is that
        name's, unless the dimension the request gives is not the space's: two models.
        """
        if self.model_id != model_id:
            return False
        if self.checkpoint and checkpoint:
            return self.checkpoint == checkpoint
        return dim is None or self.dim == dim


@dataclass(frozen=True)
class EmbeddingSpaces:
    """Every embedding space of a dataset, in the order they were created, and the default one.

    Attributes:
        spaces: The spaces; no two share an id or a table.
        default: The id of the space a search uses when none is named; None exactly when there is none.
    """

    spaces: tuple[EmbeddingSpace, ...] = ()
    default: str | None = None

    def __post_init__(self) -> None:
        """Refuse two spaces of one id or one table, and a default that is none of them.

        Raises:
            ValueError: The spaces are not a dataset's.
        """
        ids = [space.id for space in self.spaces]
        if len(set(ids)) != len(ids) or len({space.table for space in self.spaces}) != len(ids):
            raise ValueError(f"two embedding spaces share an id or a table: {ids}")
        if (self.default is None) != (not ids) or (self.default is not None and self.default not in ids):
            raise ValueError(f"the default embedding space {self.default!r} is none of {ids}")

    def find(self, model: str | None = None) -> EmbeddingSpace | None:
        """The space a reader names: by its id, or by its model's name; the default one when none is named.

        A name several spaces share — two checkpoints of one model — names the default one if it is
        among them, else the first created. A writer names a space by its id (`get`).
        """
        if model is None or model == "":
            return self.get(self.default) if self.default is not None else None
        named = self.get(model)
        if named is not None:
            return named
        of_name = [space for space in self.spaces if space.model_id == model]
        if not of_name:
            return None
        return next((space for space in of_name if space.id == self.default), of_name[0])

    def get(self, identifier: str) -> EmbeddingSpace | None:
        """The space of this id."""
        return next((space for space in self.spaces if space.id == identifier), None)

    def matching(
        self, model_id: str, checkpoint: str, dim: int | None = None, *, strict: bool = False
    ) -> EmbeddingSpace | None:
        """The space of a model, by its name and checkpoint (`EmbeddingSpace.is_model`).

        Where several match — a request that does not say its checkpoint, a space recorded
        without its own — the one of that very checkpoint first; failing it, the default one, then
        the first created, for a reader; none for a writer (`strict`), which would mix its vectors
        with another checkpoint's.

        Raises:
            AmbiguousModelError: `strict`, and several spaces match none of them by its checkpoint.
        """
        candidates = [space for space in self.spaces if space.is_model(model_id, checkpoint, dim)]
        if not candidates:
            return None
        exact = [space for space in candidates if space.checkpoint == checkpoint]
        if exact:
            return exact[0]
        if strict and len(candidates) > 1:
            checkpoints = ", ".join(space.checkpoint or "none told" for space in candidates)
            if checkpoint:
                raise AmbiguousModelError(
                    f"model '{model_id}' of checkpoint '{checkpoint}' matches {len(candidates)} embedding spaces "
                    f"recorded without theirs (checkpoints {checkpoints}): which is its own cannot be told"
                )
            raise AmbiguousModelError(
                f"model '{model_id}' names {len(candidates)} embedding spaces, of the checkpoints {checkpoints}: "
                "its own checkpoint must be told to choose"
            )
        return next((space for space in candidates if space.id == self.default), candidates[0])

    def new_space(
        self,
        model_id: str,
        checkpoint: str,
        dim: int,
        metric: str = DEFAULT_METRIC,
        source_view: str = DEFAULT_SOURCE_VIEW,
        index_type: str = DEFAULT_INDEX_TYPE,
    ) -> EmbeddingSpace:
        """A space for a model this dataset does not hold yet, of an id and a table no space has.

        Its id is `space_id` of the model, a number added if a space has it already — one that learnt
        its checkpoint after it was created —, and its table `TABLE_PREFIX` and that id.
        """
        ids = {space.id for space in self.spaces}
        identifier = base = space_id(model_id, checkpoint)
        number = 1
        while identifier in ids:
            number += 1
            identifier = f"{base}-{number}"
        return EmbeddingSpace(
            id=identifier,
            table=f"{TABLE_PREFIX}{identifier}",
            model_id=model_id,
            checkpoint=checkpoint,
            dim=int(dim),
            metric=metric,
            source_view=source_view,
            index_type=index_type,
        )

    def with_space(self, space: EmbeddingSpace) -> "EmbeddingSpaces":
        """These spaces and a new one, added last; the default kept, or the new one when there was none.

        Raises:
            ValueError: A space has its id or its table already.
        """
        return replace(self, spaces=(*self.spaces, space), default=self.default or space.id)

    def with_checkpoint(self, space: EmbeddingSpace, checkpoint: str) -> "EmbeddingSpaces":
        """These spaces, `space` now knowing its checkpoint; its id, table and place unchanged."""
        return self.replacing(replace(space, checkpoint=checkpoint))

    def replacing(self, space: EmbeddingSpace) -> "EmbeddingSpaces":
        """These spaces, `space` in place of the one of its id: its place, and the default, unchanged.

        Raises:
            KeyError: No space has its id.
            ValueError: Another space has its table.
        """
        if self.get(space.id) is None:
            raise KeyError(space.id)
        return replace(self, spaces=tuple(space if kept.id == space.id else kept for kept in self.spaces))

    def without(self, identifier: str) -> "EmbeddingSpaces":
        """These spaces but the one of this id; the default moves to the first left if it was that one."""
        kept = tuple(space for space in self.spaces if space.id != identifier)
        default = self.default if self.default != identifier else (kept[0].id if kept else None)
        return replace(self, spaces=kept, default=default)

    def with_default(self, identifier: str) -> "EmbeddingSpaces":
        """These spaces, this one the default.

        Raises:
            KeyError: No space has this id.
        """
        if self.get(identifier) is None:
            raise KeyError(identifier)
        return replace(self, default=identifier)
