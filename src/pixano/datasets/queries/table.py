# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import re
from typing import Any, TypeVar

import duckdb
import lancedb
import pandas as pd
import polars as pl
import pyarrow as pa
import pyarrow.compute as pc
from lancedb.db import LanceTable
from lancedb.pydantic import LanceModel as _LanceModel
from lancedb.query import LanceEmptyQueryBuilder
from typing_extensions import Self


T = TypeVar("T", bound=_LanceModel)


# What LanceDB stores for an array (`NDArray`) that has no value: the format of its files has no null for a structure.
# No array is like this, since the shape of one has a dimension.
_NO_ARRAY: dict[str, list] = {"values": [], "shape": []}


def _is_array(type_: pa.DataType) -> bool:
    if not pa.types.is_struct(type_) or {part.name for part in type_} != set(_NO_ARRAY):
        return False
    return all(pa.types.is_list(part.type) or pa.types.is_large_list(part.type) for part in type_)


def as_read(rows: pa.Table) -> pa.Table:
    """Rows of a table, with null for each array that has no value."""
    for index, field in enumerate(rows.schema):
        if _is_array(field.type):
            column = rows.column(index)
            parts = [pc.list_value_length(pc.struct_field(column, name)) for name in _NO_ARRAY]
            empty = pc.and_(*(pc.equal(part, 0) for part in parts))
            if pc.any(empty).as_py():
                kept = pc.if_else(empty, pa.scalar(None, pa.int64()), pa.array(range(len(column)), pa.int64()))
                rows = rows.set_column(index, field.with_nullable(True), column.take(kept))
    return rows


def as_stored(column: pa.ChunkedArray) -> pa.ChunkedArray:
    """A column to write whole: each null of an array is what LanceDB stores for it, since it takes no such null."""
    if not column.null_count or not _is_array(column.type):
        return column
    with_empty = pa.chunked_array([*column.chunks, pa.array([_NO_ARRAY], column.type)])
    return with_empty.take(pc.if_else(column.is_null(), len(column), pa.array(range(len(column)), pa.int64())))


# The words of a condition: a space or a comment, a text in either kind of quotes for LanceDB, a quoted name, a name or
# a number, and any other character.
_WORD = re.compile(r"""(?P<gap>\s+|--[^\n]*|/\*.*?\*/)|'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\w+|.""", re.DOTALL)


def where_as_read(where: str, schema: pa.Schema) -> str:
    """A condition on the rows of a table, where an array that has no value is null, as in the rows read (`as_read`).

    LanceDB tests what is stored. So `embedding IS NULL`, and the same of a part of the array, becomes a test of what
    stands for no value, which holds for a column that the files lack too. Nothing else is changed.

    Args:
        where: The condition, as LanceDB reads it.
        schema: The schema of the table.

    Returns:
        The condition to give to LanceDB.
    """
    # LanceDB takes the name of a column in any case, unless it is in backticks.
    names = {field.name.lower(): field for field in schema}
    names |= {written: field for field in schema for written in (field.name, f"`{field.name}`")}
    if not any(_is_array(field.type) for field in schema) or not re.search(r"\bNULL\b", where, re.IGNORECASE):
        return where
    words = [match for match in _WORD.finditer(where) if match["gap"] is None]
    said = [match[0] if match[0][0] in "'\"`" else match[0].lower() for match in words]
    rewritten, done = [], 0
    for at, word in enumerate(said):
        is_not = said[at + 1 : at + 3] == ["not", "null"]
        if word != "is" or not (is_not or said[at + 1 : at + 2] == ["null"]):
            continue
        first, name = _operand(words, said, at)
        column = names.get(name) or names.get(name.lower() if name[:1] != "`" else "")
        if column is None or not _is_array(column.type):
            continue
        array = f"`{column.name}`"
        test, both = ("IS NOT NULL", "OR") if is_not else ("IS NULL", "AND")
        rewritten += [
            where[done : words[first].start()],
            f"({array}.shape[1] {test} {both} {array}.values[1] {test})",
        ]
        done = words[at + (2 if is_not else 1)].end()
    return "".join([*rewritten, where[done:]])


def _operand(words: list[re.Match], said: list[str], end: int) -> tuple[int, str]:
    """Where the column, or the part of an array, that ends before a word starts, its parentheses included; its name.

    The name is empty for anything else, such as the call of a function.
    """
    at, closed = end - 1, 0
    part_is_read = False
    while at >= 0:
        if said[at] == ")":
            closed += 1
            at -= 1
        elif not part_is_read and at >= 2 and said[at - 1] == "." and said[at].strip("`") in ("values", "shape"):
            part_is_read = True
            at -= 2
        elif not part_is_read and at >= 3 and said[at - 2 : at + 1] in (["[", "'values'", "]"], ["[", "'shape'", "]"]):
            part_is_read = True
            at -= 3
        else:
            break
    first = at - closed
    if first < 0 or (at and said[at - 1] == ".") or said[first:at] != ["("] * closed:
        return 0, ""
    if closed and first and re.fullmatch(r"\w+", said[first - 1]) and said[first - 1] not in _BEFORE_A_TEST:
        return 0, ""
    return first, words[at][0]


# The words that a parenthesis can follow without being a function.
_BEFORE_A_TEST = ("not", "and", "or")


class _PixanoEmptyQueryBuilder(LanceEmptyQueryBuilder):
    def __init__(self, arrow_table):
        self._arrow_table = arrow_table

    def to_arrow(self, **kwargs) -> pa.Table:
        return self._arrow_table


class TableQueryBuilder:
    """Builder class for querying LanceTables.

    It supports the select, where, limit, offset, and order_by clauses:
    - The select clause can be used to select specific columns from the table. If not provided, all columns
        are selected.
    - The where clause can be used to filter the rows of the table.
    - The limit clause can be used to limit the number of rows returned.
    - The offset clause can be used to skip the first n rows.
    - The order_by clause can be used to sort the rows of the table.

    The query is built and executed when calling to_pandas(), to_list(), to_pydantic(), or to_polars().

    Attributes:
        table: The LanceTable to query.
    """

    def __init__(
        self,
        table: LanceTable,
        db_connection: lancedb.DBConnection | None = None,
        blob_columns: set[str] | None = None,
    ):
        """Initializes the TableQueryBuilder.

        Args:
            table: The LanceTable to query.
            db_connection: Optional LanceDB connection. Used for count-join queries
                instead of accessing table._conn (private attribute).
            blob_columns: Set of column names containing blob data. These columns are excluded
                from default projections (when no explicit select is called) to avoid loading
                large binary data into memory unnecessarily.
        """
        if not isinstance(table, LanceTable):
            raise ValueError("table must be a LanceTable.")

        self.table: LanceTable = table
        self._db_connection: lancedb.DBConnection | None = db_connection
        self._blob_columns: set[str] = blob_columns or set()
        self._columns: list[str] | dict[str, str] | None = None
        self._where: str | None = None
        self._limit: int | None = None
        self._offset: int | None = None
        self._order_by: list[str] = []
        self._descending: list[bool] = []
        self._force_full_scan: bool = False
        self._function_called: dict[str, bool] = {
            "select": False,
            "where": False,
            "limit": False,
            "offset": False,
            "order_by": False,
            "build": False,
        }

    def _check_called(self, fn_name: str):
        if self._function_called[fn_name]:
            raise ValueError(f"{fn_name}() can only be called once.")
        elif self._function_called["build"]:
            raise ValueError("build() has already been called.")
        self._function_called[fn_name] = True

    def select(self, columns: str | list[str] | dict[str, str]) -> Self:
        """Selects columns to include in the query.

        Note:
            'id' is always included in the select clause.

        Args:
            columns: The columns to include in the query. If a list, the columns are selected in the order they are
                provided. If a dictionary, the keys are the column names and the values are the aliases.
        """
        self._check_called("select")
        if isinstance(columns, str):
            columns = [columns]

        if isinstance(columns, list) or isinstance(columns, dict):
            if isinstance(columns, list) and not all(isinstance(x, str) for x in columns):
                raise ValueError("columns must be a list of strings.")
            elif isinstance(columns, dict) and not all(
                isinstance(k, str) and isinstance(v, str) for k, v in columns.items()
            ):
                raise ValueError("columns must be a dictionary with string keys and values.")
            if isinstance(columns, list) and "id" not in columns:
                columns = ["id"] + columns
            elif isinstance(columns, dict) and "id" not in columns.values():
                columns["id"] = "id"
            self._columns = columns
        else:
            raise ValueError("columns must be a string, a list of string or a string mapping dictionary.")
        return self

    def where(self, where: str) -> Self:
        """Sets the where clause for the query.

        Args:
            where: The condition to filter the rows.

        Returns:
            The TableQueryBuilder instance.
        """
        self._check_called("where")
        if not isinstance(where, str):
            raise ValueError("where must be a string.")
        self._where = where_as_read(where, self.table.schema)
        return self

    def force_full_scan(self, force: bool = True) -> Self:
        """Force the safe full-scan-then-slice path regardless of index coverage.

        The index-coverage check (`_filter_is_index_covered`) inspects which
        columns a filter references, not which operators it uses. Some operators
        (`!=`, `NOT IN`, `LIKE`, `array_contains`) are not served correctly by a
        scalar index, so a filter using them on an indexed column would wrongly
        take the native fast path and, under the lancedb 0.29 limit-before-filter
        caveat, silently under-return. Callers that build such a filter set this
        so the whole table is scanned and sliced afterwards.

        Args:
            force: Whether to force the full-scan path.

        Returns:
            The TableQueryBuilder instance.
        """
        self._force_full_scan = force
        return self

    def limit(self, limit: int | None) -> Self:
        """Sets the limit for the query.

        Args:
            limit: The number of rows to return.

        Returns:
            The TableQueryBuilder instance.
        """
        self._check_called("limit")
        if limit is not None:
            if not isinstance(limit, int) or limit < 0:
                raise ValueError("limit must be None or a positive integer.")
        self._limit = limit
        return self

    def offset(self, offset: int | None) -> Self:
        """Sets the offset for the query.

        Args:
            offset: The number of rows to skip.

        Returns:
            The TableQueryBuilder instance.
        """
        self._check_called("offset")
        if offset is not None:
            if not isinstance(offset, int) or offset < 0:
                raise ValueError("offset must be None or a positive integer.")
        self._offset = offset
        return self

    def order_by(self, order_by: str | list[str], descending: bool | list[bool] = False) -> Self:
        """Sets the order_by clause for the query.

        Args:
            order_by: The column(s) to sort by.
            descending: Whether to sort in descending order.

        Returns:
            The TableQueryBuilder instance.
        """
        self._check_called("order_by")
        if isinstance(order_by, str):
            order_by = [order_by]
        elif not isinstance(order_by, list) or not all(isinstance(x, str) for x in order_by):
            raise ValueError("order_by must be a string or a list of strings.")
        if isinstance(descending, bool):
            descending = [descending] * len(order_by)
        elif (
            not isinstance(descending, list)
            or not all(isinstance(x, bool) for x in descending)
            or len(descending) != len(order_by)
        ):
            raise ValueError("descending must be a boolean or a list of booleans with the same length as order_by.")

        self._order_by = order_by
        self._descending = descending
        return self

    def _filter_is_index_covered(self) -> bool:
        """True when every column the where clause references has a scalar index.

        Conservative: identifier tokens are matched against the table schema;
        any schema column appearing in the filter must be indexed. Unknown or
        unparsable filters return False (callers fall back to the full scan).
        When `force_full_scan` is set, always report False so the safe
        full-scan-then-slice path is taken (see `force_full_scan`).
        """
        if self._force_full_scan:
            return False
        if self._where is None:
            return True
        try:
            schema_names = set(self.table.schema.names)
            # A part of a column (`embedding.shape`) is read from the column.
            named = {token.split(".")[0] for token in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*", self._where)}
            referenced = named & schema_names
            if not referenced:
                return False
            indexed: set[str] = set()
            for index in self.table.list_indices():
                indexed.update(getattr(index, "columns", None) or [])
            return referenced <= indexed
        except Exception:  # pragma: no cover - lancedb introspection failure
            return False

    def _execute(self) -> pa.Table:
        """Run the query. An array that has no value is null (`as_read`)."""
        return as_read(self._run())

    def _run(self) -> pa.Table:
        """Builds the LanceQueryBuilder.

        If order_by or offset are set, the rows are fetched and sorted before building the query.

        Note:
            to_pydantic() and to_list() will call this method internally and keep the order of the rows.

        Returns:
            The LanceQueryBuilder instance if get_order is False, otherwise a tuple with the query and the ordered IDs.
        """
        if all(not self._function_called[fn_name] for fn_name in self._function_called):
            raise ValueError("At least one of select(), where(), limit(), offset(), or order_by() must be called.")
        self._check_called("build")

        if self._columns is None or self._columns == ["*"]:
            # If no columns are selected, select all columns except blob columns
            # Can have better performance than *
            columns: list[str] | dict[str, str] = [
                name for name in self.table.schema.names if name not in self._blob_columns
            ]
        else:
            columns = self._columns

        # protection against not allowed columns
        self._order_by = [order for order in self._order_by if order.split(".")[0] in columns or order.startswith("#")]

        # Check if we have a count-join ORDER BY (the #table_name case)
        has_count_join = (
            len(self._order_by) == 1 and self._order_by[0] not in columns and self._order_by[0].startswith("#")
        )

        # Determine if we need the DuckDB path
        needs_duckdb = len(self._order_by) > 0 or (self._offset is not None and self._offset > 0)
        if needs_duckdb and len(self._order_by) == 0 and self._filter_is_index_covered():
            # Indexed filters page natively (limit/offset apply post-filter).
            needs_duckdb = False

        if not needs_duckdb:
            # LanceDB native path. CAUTION: in lancedb 0.29 plain scans apply
            # `limit` BEFORE any non-index-covered part of the `where` filter —
            # a filtered query whose matches are not at the head of the table
            # silently under-returns. When every predicate column carries a
            # scalar index the limit/offset apply post-filter (fast path);
            # otherwise scan the whole table and slice afterwards.
            if self._where is not None and not self._filter_is_index_covered():
                scan_limit = self.table.count_rows()
            else:
                scan_limit = self._limit if self._limit is not None else self.table.count_rows()
            query = self.table.search(None).select(columns).limit(scan_limit)
            if self._where is not None:
                query = query.where(self._where)
            if self._offset:
                query = query.offset(self._offset)
            result = query.to_arrow()
            if self._where is not None and self._limit is not None:
                result = result.slice(0, self._limit)
            return result
        elif not has_count_join:
            # Optimized path: avoid full table.to_arrow() by fetching bounded set from LanceDB
            # then sorting/slicing with DuckDB over only that subset
            offset = self._offset or 0
            limit = self._limit

            if len(self._order_by) == 0:
                # No ORDER BY, just OFFSET — overfetch + slice. Same scan-limit
                # caveat as the native path: with a non-index-covered filter,
                # scan everything (index-covered filters took the native path).
                if self._where is not None:
                    fetch_limit = self.table.count_rows()
                else:
                    fetch_limit = offset + limit if limit is not None else self.table.count_rows()
                query = self.table.search(None).select(columns).limit(fetch_limit)
                if self._where is not None:
                    query = query.where(self._where)
                arrow_table = query.to_arrow()
                return arrow_table.slice(offset, limit if limit is not None else max(arrow_table.num_rows - offset, 0))
            else:
                # ORDER BY on a regular column — need to fetch all matching rows, sort, then slice
                # But we only fetch the columns we need via LanceDB native (no full to_arrow()).
                # Scan the FULL table when filtered (limit applies pre-filter, see above).
                total = self.table.count_rows()
                query = self.table.search(None).select(columns).limit(total)
                if self._where is not None:
                    query = query.where(self._where)
                arrow_table = query.to_arrow()  # noqa: F841

                def duckdb_format_column(column):
                    if "." in column:
                        struct, prop = column.split(".")
                        return f"{struct}['{prop}']"
                    return column

                formatted_columns = ["arrow_table." + duckdb_format_column(col) for col in columns]
                SQL_QUERY = f"SELECT {', '.join(formatted_columns)} FROM arrow_table"
                SQL_QUERY += " ORDER BY "
                SQL_QUERY += ", ".join(
                    [f"{col} {'DESC' if desc else 'ASC'}" for col, desc in zip(self._order_by, self._descending)]
                )
                if limit is not None:
                    SQL_QUERY += f" LIMIT {limit}"
                if offset > 0:
                    SQL_QUERY += f" OFFSET {offset}"

                arrow_results: pa.Table = duckdb.query(SQL_QUERY).to_arrow_table()
                arrow_results = arrow_results.rename_columns(columns)
                return arrow_results
        else:
            # Count-join path — fetch only needed columns via LanceDB native, then JOIN with count table in DuckDB
            count_table = None  # noqa: F841
            # The table's own connection: `lancedb.connect` would make a folder that was lost again (ARCH-63).
            db = self._db_connection if self._db_connection is not None else self.table._conn
            count_name = self._order_by[0][1:]
            if count_name in db.list_tables().tables:
                count_tbl = db.open_table(count_name)
                count_table = (
                    count_tbl.search(None)
                    .select(["record_id"])
                    .limit(  # noqa: F841
                        count_tbl.count_rows()
                    )
                    .to_arrow()
                )
                SQL_WITH = """WITH counts AS(
                SELECT "record_id" as id, COUNT(*) as tbl_count FROM count_table GROUP BY "record_id")"""
                self._order_by = ["IFNULL(c.tbl_count, 0)"]
            else:
                self._order_by = []

            # Fetch only needed columns from the item table, respecting WHERE filter
            total = self.table.count_rows(self._where) if self._where else self.table.count_rows()
            query = self.table.search(None).select(columns).limit(total)
            if self._where is not None:
                query = query.where(self._where)
            arrow_table = query.to_arrow()  # noqa: F841

            def duckdb_format_column(column):
                if "." in column:
                    struct, prop = column.split(".")
                    return f"{struct}['{prop}']"
                return column

            formatted_columns = ["arrow_table." + duckdb_format_column(col) for col in columns]
            SQL_QUERY = f"SELECT {', '.join(formatted_columns)} FROM arrow_table"
            if count_table is not None:
                SQL_QUERY = SQL_WITH + " " + SQL_QUERY + " LEFT JOIN counts c ON arrow_table.id = c.id"
            # WHERE already applied via LanceDB native filter above
            if self._order_by != []:
                SQL_QUERY += " ORDER BY "
                SQL_QUERY += ", ".join(
                    [f"{col} {'DESC' if desc else 'ASC'}" for col, desc in zip(self._order_by, self._descending)]
                )
            if self._limit is not None:
                SQL_QUERY += f" LIMIT {self._limit}"
            if self._offset is not None:
                SQL_QUERY += f" OFFSET {self._offset}"

            arrow_results = duckdb.query(SQL_QUERY).to_arrow_table()
            arrow_results = arrow_results.rename_columns(columns)
            return arrow_results

    def to_arrow(self) -> pa.Table:
        """Builds the query and returns the result as a PyArrow Table.

        Returns:
            The result as a PyArrow Table.
        """
        return self._execute()

    def to_pandas(self) -> pd.DataFrame:
        """Builds the query and returns the result as a pandas DataFrame.

        Returns:
            The result as a pandas DataFrame.
        """
        return _PixanoEmptyQueryBuilder(self._execute()).to_pandas()

    def to_list(self) -> list[dict[str, Any]]:
        """Builds the query and returns the result as a list of dictionaries.

        Returns:
            The result as a list of dictionaries.
        """
        return _PixanoEmptyQueryBuilder(self._execute()).to_list()

    def to_pydantic(self, model: type[T]) -> list[T]:
        """Builds the query and returns the result as a list of Pydantic models.

        Returns:
            The result as a list of Pydantic models.
        """
        result = self._execute()
        # Add back excluded blob columns with empty defaults for Pydantic validation
        if self._blob_columns:
            for blob_col in self._blob_columns:
                if blob_col not in result.column_names:
                    null_col = pa.array([b""] * result.num_rows, type=pa.binary())
                    result = result.append_column(blob_col, null_col)
        return _PixanoEmptyQueryBuilder(result).to_pydantic(model)

    def to_polars(self) -> pl.DataFrame:
        """Builds the query and returns the result as a polars DataFrame.

        Returns:
            The result as a polars DataFrame.
        """
        return _PixanoEmptyQueryBuilder(self._execute()).to_polars()
