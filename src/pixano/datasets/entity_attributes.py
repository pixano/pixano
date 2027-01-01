# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The attributes that a person gives the entities of a dataset (DATA-80)."""

from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, create_model

from pixano.schemas import Entity

from .utils.errors import AttributeNameTakenError


_TYPES: dict[str, type] = {"str": str, "int": int, "float": float, "bool": bool}

#: The columns that a rule gives the entities, those that they do not have yet included (DATA-16, DATA-17).
_COLUMNS_OF_PIXANO = frozenset({"run_id", "created_at", "updated_at", "created_by"})


class EntityAttribute(BaseModel):
    """An attribute, as a person declares it (API-103).

    It takes no `required` and no `default`: an entity that nobody gave a value holds null.

    Attributes:
        name: The name of its column: 1 to 63 lower-case ASCII letters, digits and underscores, a letter first.
        type: The type of its value.
        collection: Whether it holds a list of such values.
    """

    model_config = ConfigDict(extra="forbid")

    name: str = Field(pattern=r"^[a-z][a-z0-9_]{0,62}$")
    type: Literal["str", "int", "float", "bool"]
    collection: StrictBool = False


def with_attributes(schema: type[Entity], attributes: Iterable[EntityAttribute]) -> type[Entity]:
    """The entity schema of a dataset, with these attributes more.

    Args:
        schema: The schema that the entities have.
        attributes: What to add to it, in this order.

    Returns:
        A schema where each attribute may be null, and is when it is given no value. The one given, without any.

    Raises:
        AttributeNameTakenError: A name is that of a field of the entities or of another attribute, or Pixano
            keeps it for itself.
    """
    fields: dict[str, Any] = {}
    for attribute in attributes:
        name = attribute.name
        if name in schema.model_fields:
            raise AttributeNameTakenError(f"The entities of the dataset already have a field named '{name}'.")
        if name in fields:
            raise AttributeNameTakenError(f"Two attributes are named '{name}'.")
        if name in _COLUMNS_OF_PIXANO or hasattr(Entity, name):
            raise AttributeNameTakenError(f"Pixano keeps the name '{name}' for itself: give the attribute another.")
        value: Any = _TYPES[attribute.type]
        fields[name] = ((list[value] if attribute.collection else value) | None, None)
    if not fields:
        return schema
    return create_model(f"Custom{Entity.__name__}", __base__=schema, **fields)
