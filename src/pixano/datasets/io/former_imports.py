# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the imports before left in a dataset, and what it says of a source that is added again (IO-54)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pyarrow as pa

from pixano.datasets.dataset import Dataset
from pixano.schemas import is_view
from pixano.utils.python import to_sql_list

from .ids import namespace_prefix
from .importer import DatasetImporter, SourceRef
from .spec import ImportSpec, kind_of_view


# What tells the medium of a view.
_MEDIA_COLUMNS = ("record_id", "logical_name", "frame_index", "uri", "raw_bytes", "content")
_MEDIA_PER_QUERY = 16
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


def _file_not_held(dataset: Dataset, folder: Path, files: dict[str, tuple[str, str]]) -> str:
    """The first of these files that is not what its view holds in the dataset. Empty when each is.

    Args:
        dataset: The dataset.
        folder: The folder of the source.
        files: The files to look at, by their path in the source: the record of each, and its view.
    """
    paths = {of_file: path for path, of_file in files.items()}
    ids = sorted({record_id for record_id, _ in paths})
    for name, schema in dataset.info.tables.items():
        if not is_view(schema):
            continue
        columns = [column for column in _MEDIA_COLUMNS if column in schema.model_fields]
        first_frame = " AND frame_index = 0" if "frame_index" in columns else ""
        for start in range(0, len(ids), _MEDIA_PER_QUERY):
            of_records = f"record_id IN {to_sql_list(ids[start : start + _MEDIA_PER_QUERY])}{first_frame}"
            rows = dataset.open_table(name).search(None).select(columns).where(of_records).limit(None).to_arrow()
            for row in rows.to_pylist():
                path = paths.get((row["record_id"], row["logical_name"]))
                if path is not None and not _holds(row, folder / path, path):
                    return path
    return ""


def _holds(row: dict[str, Any], file: Path, path: str) -> bool:
    """Whether the row of a view holds a file, or a folder of frames, as far as it can be told without a decoder."""
    if row.get("uri"):
        # An import did not always write the folder of the split.
        ends = tuple(f"/{end}" for end in (path, path.partition("/")[2]) if end)
        return f"/{row['uri']}".endswith(ends) or f"/{unquote(row['uri'])}".endswith(ends)
    if row.get("content") is not None:
        return file.read_text(encoding="utf-8") == row["content"]
    if file.is_dir():
        return any(frame.is_file() and frame.read_bytes() == row["raw_bytes"] for frame in sorted(file.iterdir()))
    # The frames of a video would have to be extracted again.
    return "frame_index" in row or file.read_bytes() == row["raw_bytes"]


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
        compared: The most files to compare with what the dataset holds. None for all that need it.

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
        some = f"some views only of the dataset '{dataset.info.name}': {', '.join(sorted(names))}"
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

    now = importer.files_read(source, read_with)
    if now is None:
        return added_with(set(kinds)) if set(kinds) - own else ""
    given: dict[str, set[str]] = {}
    for record_id, view in now.values():
        given.setdefault(record_id, set()).add(view)
    # Each has a view that this reading does not give it: it was read otherwise, or comes from another source.
    otherwise = {record_id for record_id, names in stored.items() if not names <= given.get(record_id, set())}
    as_now = {path for path, (id, view) in now.items() if id not in otherwise and view in stored.get(id, ())}
    by_folders = importer.files_read(source, spec.with_views({}))

    def replaced_by(files: dict[str, tuple[str, str]]) -> str:
        """The first file that would replace another one, read like this. Empty when none does."""
        if source.path is None:
            return ""
        unsure = {}
        for path, (id, view) in files.items():
            id_by_folder, folder = (by_folders or {}).get(path, (id, ""))
            # Another folder of the split may have given the image, unless this one has the name of the view.
            if view in stored.get(id, ()) and id_by_folder == id and folder != view:
                unsure[path] = (id, view)
        return _file_not_held(dataset, source.path, dict(list(unsure.items())[:compared]))

    if len(as_now) < len(now):
        of_folders = importer.view_names(source, spec) & set(kinds)
        of_its_records = {name for id, _ in now.values() for name in stored.get(id, ())}
        is_readable = True
        moved: set[str] = set()
        # A folder tells its view, and the source may have got files since. Records tell theirs when all are there:
        # two sources can share the id of one.
        for names, is_former in ((of_folders, any), (of_its_records, all)):
            if not names or names == own:
                continue
            before = importer.files_read(source, spec.with_views({name: kinds[name] for name in sorted(names)}))
            if before is None:
                is_readable = False
            elif before and is_former(
                id in otherwise and view in stored[id] and now.get(path) != (id, view)
                for path, (id, view) in before.items()
            ):
                if not replaced_by(before):
                    return added_with(names)
                moved |= names  # declared again, these views would replace the images of the files that moved
        if moved or not as_now or not is_readable:
            missing = moved or (of_folders | of_its_records) - own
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
                    "its files or its folders changed since, and its records could be added a second time. Import "
                    "what is new alone, with another `ids.namespace`.",
                )

    if other := replaced_by(now):
        record_id, view = now[other]
        views = {name: kind_of_view(schema) or schema.__name__ for name, schema in dataset.info.views.items()}
        return (
            f"A source with the id namespace '{namespace}' was added already, and the record '{record_id}' holds "
            f"another file than '{other}' in its view '{view}': the import would replace it, under what people "
            f"annotated. If '{other}' is a new version of it, declare the views to replace it: `schema` is "
            f"{_schema_of(views)}. If not, import what is new alone, with another `ids.namespace`."
        )
    return ""
