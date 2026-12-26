# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from collections.abc import Mapping, Set
from dataclasses import dataclass
from typing import Dict, List, NewType, Union

from pydantic import BaseModel
from typing_extensions import Self


TableName = NewType("TableName", str)


@dataclass
class Constraint:
    """Constraint values.

    Attributes:
        name: name of the field.
        restricted: whether allowed values are restricted to given values, or user may enter new values.
        values: list of allowed values.
    """

    name: str
    restricted: bool
    values: List[Union[int, float, str, bool]]


ConstraintDict = Dict[TableName, List[Constraint]]
"""Dict of Constraint, by table.

Keys are table names (`TableName`), and values are list of constraints (`Constraint`).
"""


class DatasetFeaturesValues(BaseModel):
    """Constraints for the dataset features values.

    Attributes:
        records: Constraints for the dataset record table.
        views: Constraints for the dataset view tables.
        entities: Constraints for the dataset entity tables.
        entity_dynamic_states: Constraints for the entity dynamic state table.
        annotations: Constraints for the dataset annotation tables.
        embeddings: Constraints for the dataset embedding tables.
    """

    records: ConstraintDict = {}
    views: ConstraintDict = {}
    entities: ConstraintDict = {}
    entity_dynamic_states: ConstraintDict = {}
    annotations: ConstraintDict = {}
    embeddings: ConstraintDict = {}

    @classmethod
    def by_group(cls, constraints: Mapping[str, list[Constraint]], groups: Mapping[str, str]) -> Self:
        """The constraints of some tables, each under the group of its table.

        Args:
            constraints: The constraints, by table.
            groups: The group of each table. A constraint of a table that has none here is left out.
        """
        grouped: dict[str, dict[str, list[Constraint]]] = {}
        for table, of_table in constraints.items():
            if groups.get(table) in cls.model_fields:
                grouped.setdefault(groups[table], {})[table] = of_table
        return cls.model_validate(grouped)

    def by_table(self) -> dict[str, list[Constraint]]:
        """The constraints of each table, whatever its group."""
        return {
            table: constraints
            for group in type(self).model_fields
            for table, constraints in getattr(self, group).items()
        }

    def without(self, tables: Set[str]) -> Self:
        """These constraints without those of some tables."""
        return self.model_copy(
            update={
                group: {table: held for table, held in getattr(self, group).items() if table not in tables}
                for group in type(self).model_fields
            }
        )

    def constraining(self, group: str, table: str, constraint: Constraint) -> Self:
        """These constraints with another one, in place of that of the same field if there is one.

        Raises:
            ValueError: The tables of this group take none.
        """
        if group not in type(self).model_fields:
            raise ValueError(f"The table {table} takes no constraint.")
        tables: ConstraintDict = getattr(self, group)
        held = tables.get(TableName(table), [])
        if any(other.name == constraint.name for other in held):
            kept = [constraint if other.name == constraint.name else other for other in held]
        else:
            kept = [*held, constraint]
        changed: ConstraintDict = {**tables, TableName(table): kept}
        return self.model_copy(update={group: changed})
