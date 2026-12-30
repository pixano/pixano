# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the imports before left in a dataset, and what it says of a source that is added again (IO-54)."""

from __future__ import annotations

import json
from typing import Any, Callable, NamedTuple

import pyarrow as pa

from pixano.datasets.dataset import Dataset
from pixano.schemas import is_sequence_frame, is_view
from pixano.schemas.table_names import canonical_base_schema_for_schema
from pixano.utils.python import IDS_PER_QUERY, to_sql_list

from .ids import namespace_prefix
from .importer import DatasetImporter, SourceRef
from .spec import ImportSpec, kind_of_view


# What tells the medium of a view.
_MEDIA_COLUMNS = ("record_id", "logical_name", "frame_index", "uri", "raw_bytes", "content")
_MEDIA_PER_BATCH = 16
_ROWS_PER_BATCH = 100_000


def _views_stored(dataset: Dataset, namespace: str) -> tuple[dict[str, str], dict[str, set[str]]]:
    """The views that the imports of an id namespace added: the kind of each, and the names of those of each record."""
    # A plug-in may give no name to its views: such a row says nothing.
    of_source = f"starts_with(record_id, '{namespace_prefix(namespace)}-') AND logical_name != ''"
    kinds: dict[str, str] = {}
    of_records: dict[str, set[str]] = {}
    for name, schema in dataset.info.tables.items():
        if not is_view(schema):
            continue
        rows = dataset.open_table(name).search(None).select(["record_id", "logical_name"]).where(of_source).limit(None)
        for batch in rows.to_batches(_ROWS_PER_BATCH):
            # Once each: a video has a row per frame.
            of_batch = pa.Table.from_batches([batch]).group_by(["record_id", "logical_name"]).aggregate([])
            for row in of_batch.to_pylist():
                kinds[row["logical_name"]] = kind_of_view(schema) or schema.__name__
                of_records.setdefault(row["record_id"], set()).add(row["logical_name"])
    return kinds, of_records


def _schema_of(views: dict[str, str]) -> str:
    """What a person writes in an import spec to declare these views."""
    return json.dumps({"views": dict(sorted(views.items()))}, ensure_ascii=False)


class _Comparison(NamedTuple):
    """What the files of a source are, beside what their views hold in the dataset."""

    #: The first file that is not what its view holds. Empty when there is none.
    different: str = ""
    #: Whether a file is what its view holds.
    is_any_held: bool = False
    #: Whether each file was compared.
    is_complete: bool = True


def _compare(
    dataset: Dataset,
    importer: DatasetImporter,
    source: SourceRef,
    spec: ImportSpec,
    files: dict[str, tuple[str, str]],
    most: int | None,
) -> _Comparison:
    """Compare files with what their views hold, until one is the same and another one is not.

    Args:
        dataset: The dataset.
        importer: The importer.
        source: The source.
        spec: The spec of the import.
        files: The files to look at, by their path in the source: the record of each, and its view.
        most: The most rows to compare. None for all.
    """
    paths = {of_file: path for path, of_file in files.items()}
    ids = sorted({record_id for record_id, _ in paths})
    comparisons: dict[str, Callable[[dict[str, Any]], bool]] = {}
    found = _Comparison()
    assert source.path is not None
    for name, schema in dataset.info.tables.items():
        if not is_view(schema):
            continue
        # An attribute of the images can have the name of a column of another medium.
        of_medium = canonical_base_schema_for_schema(schema).model_fields
        columns = [column for column in _MEDIA_COLUMNS if column in of_medium]
        # The frames of a video are not files: only the first one is compared.
        of_videos = is_sequence_frame(schema) and not any((source.path / path).is_dir() for path in files)
        for start in range(0, len(ids), IDS_PER_QUERY):
            of_records = f"record_id IN {to_sql_list(ids[start : start + IDS_PER_QUERY])}"
            of_records += " AND frame_index = 0" if of_videos else ""
            rows = dataset.open_table(name).search(None).select(columns).where(of_records).limit(None)
            for batch in rows.to_batches(_MEDIA_PER_BATCH):
                for row in batch.to_pylist():
                    path = paths.get((row["record_id"], row["logical_name"]))
                    if path is None:
                        continue
                    if most == 0:
                        return found._replace(is_complete=False)
                    most = None if most is None else most - 1
                    if path not in comparisons:
                        comparisons[path] = importer.comparison_with(source, spec, path)
                    if comparisons[path](row):
                        found = found._replace(is_any_held=True)
                    else:
                        found = found._replace(different=found.different or path)
                    if found.is_any_held and found.different:
                        return found
    return found


def why_added_already(
    dataset: Dataset,
    importer: DatasetImporter,
    source: SourceRef,
    spec: ImportSpec,
    read_with: ImportSpec,
    compared: int | None = None,
) -> str:
    """Why a source cannot be read as its dataset is: a former import read it with other views (IO-54).

    An `add` import took the folders of its source for views before IO-151, and one that declares views still does.
    Read otherwise, a file can get another record, and would be added a second time, or another view of its record,
    whose image it would replace under what people annotated. The rows of the dataset say how the source was read, and
    not the source alone, whose folders may have changed since. Other sources may have its name, and so its id
    namespace: the record and the view of each file tell which rows are its own.

    Args:
        dataset: The dataset that an `add` import fills, and whose schema it takes.
        importer: The importer.
        source: The source.
        spec: The spec of the import.
        read_with: The same, with the schema of the dataset: how the import reads its source.
        compared: The most rows of the dataset to compare with the files. None for all that need it.

    Returns:
        What to tell the person. Empty when nothing would be added a second time or replaced.
    """
    namespace = importer.effective_namespace(spec, source)
    kinds, stored = _views_stored(dataset, namespace)
    if not stored:
        return ""
    own = set(dataset.info.views)

    def reason(names: set[str], if_the_same: str) -> str:
        # Another source comes first: with the views of the first one, its files would replace those of the same names.
        others = f"views that the dataset '{dataset.info.name}' does not have: {', '.join(sorted(names - own))}"
        of_dataset = "some views only" if names < own else "the views"
        some = f"{of_dataset} of the dataset '{dataset.info.name}': {', '.join(sorted(names))}"
        return (
            f"A source with the id namespace '{namespace}' was added already, with {others if names - own else some}. "
            "If this is another source of the same name, which was never added, give it another `ids.namespace`, or "
            f"its files could replace those of the first. If it is the same source, {if_the_same}"
        )

    def added_with(names: set[str]) -> str:
        # All of them, and not the missing ones alone: the views that an import declares decide the ids of its records.
        declared = _schema_of({name: kinds[name] for name in names})
        return reason(
            names,
            "its records would be added a second time, or get the image of another view, read as the dataset is. To "
            f"import it as before, declare all the views that it was added with: `schema` is {declared}.",
        )

    def not_compared(names: set[str]) -> str:
        return reason(
            names,
            "its records would be added a second time, or get the image of another view, read as the dataset is. Its "
            "files were not all compared with those that the dataset holds, so this gives no `schema` to import it as "
            "before: with these views, the import would replace what the dataset holds of each file that changed "
            "since, under what people annotated. Import what is new alone, with another `ids.namespace`.",
        )

    now = importer.files_read(source, read_with)
    if now is None:
        return not_compared(set(kinds)) if set(kinds) - own else ""
    given: dict[str, set[str]] = {}
    for record_id, view in now.values():
        given.setdefault(record_id, set()).add(view)
    # Each has a view that this reading does not give it: it was read otherwise, or comes from another source.
    otherwise = {record_id for record_id, names in stored.items() if not names <= given.get(record_id, set())}
    as_now = {path for path, (id, view) in now.items() if id not in otherwise and view in stored.get(id, ())}
    by_folders = importer.files_read(source, spec.with_views({}))

    def compare(files: dict[str, tuple[str, str]]) -> _Comparison:
        """Compare the files, read like this, with those that they would replace."""
        held = {path: (id, view) for path, (id, view) in files.items() if view in stored.get(id, ())}
        return _compare(dataset, importer, source, spec, held, compared) if source.path else _Comparison()

    if len(as_now) < len(now):
        of_folders = importer.view_names(source, spec) & set(kinds)
        of_its_records = {name for id, _ in now.values() for name in stored.get(id, ())}
        is_readable = True
        unsure: set[str] = set()
        # A folder tells its view, and the source may have got files since. Records tell theirs when all are there:
        # two sources can share the id of one.
        for names, is_former in ((of_folders, any), (of_its_records, all)):
            if not names or names == own:
                continue
            before = importer.files_read(source, spec.with_views({name: kinds[name] for name in sorted(names)}))
            if before is None:
                is_readable = False
                continue
            is_of_source = is_former(
                id in otherwise and view in stored[id] and now.get(path) != (id, view)
                for path, (id, view) in before.items()
            )
            if not before or not is_of_source:
                continue
            # Records that are new, where others are not found again, can be the same ones under other ids: a file is
            # gone, or the source was added with one more view, which holds nothing.
            ids = {id for id, _ in before.values()}
            if not ids <= stored.keys() and any(of & names for id, of in stored.items() if id not in ids):
                unsure |= names
                continue
            found = compare(before)
            if not found.different:
                return added_with(names) if found.is_complete else not_compared(names)
            # With these views again, the others would be replaced. When none is held, they are all other images, such
            # as those of a second view, which comes after the first one: they are added.
            if found.is_any_held:
                unsure |= names
        if unsure or not as_now or not is_readable:
            missing = unsure or (of_folders | of_its_records) - own
            if missing:
                pass
            elif by_folders is None:
                missing = {name for id in otherwise for name in stored[id]} - own  # refused when in doubt
            else:
                # Its folders may all have another name now: the ids of its records hold none.
                renamed = {id for path, (id, view) in by_folders.items() if now.get(path) != (id, view)}
                missing = {name for id in renamed & otherwise for name in stored[id]}
            if missing:
                return reason(
                    missing,
                    "the dataset does not tell with which views to read it, for example because its files or its "
                    "folders changed since: its records could be added a second time. Import what is new alone, with "
                    "another `ids.namespace`.",
                )

    if other := compare(now).different:
        record_id, view = now[other]
        views = {name: kind_of_view(schema) or schema.__name__ for name, schema in dataset.info.views.items()}
        return (
            f"A source with the id namespace '{namespace}' was added already, and the view '{view}' of the record "
            f"'{record_id}' does not hold what this import reads in '{other}': the import would replace it, under "
            f"what people annotated. If '{other}' is a new version of the same file, or if you changed the options of "
            "the import, or import again what an earlier release of Pixano added, declare the views to replace it, "
            f"with every other file that differs: `schema` is {_schema_of(views)}. If not, import what is new alone, "
            "with another `ids.namespace`."
        )
    return ""
