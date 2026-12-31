# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What the imports before left in a dataset, and what it says of a source that is added again (IO-54)."""

from __future__ import annotations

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


class _Comparison(NamedTuple):
    """What the files of a source are, beside what their views hold in the dataset."""

    #: The first file that is not what its view holds. Empty when there is none.
    different: str = ""
    #: Whether a file is what its view holds.
    is_any_held: bool = False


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
                        return found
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
    added = f"A source with the id namespace '{namespace}' was added to the dataset '{dataset.info.name}' already"

    def read_otherwise(names: set[str]) -> str:
        return (
            f"{added}, read with other views: {', '.join(sorted(names))}. Read with those of the dataset, its records "
            "could be added a second time, or get the image of another view. Import what is new alone, with another "
            "`ids.namespace`: another source of the same name needs one too. An import whose `schema` declares the "
            "attributes of the dataset, and the views that the source was added with, reads it as before. It replaces "
            "what the dataset holds of each file that changed since, under what people annotated, and adds again each "
            "file whose rank in its folder changed."
        )

    now = importer.files_read(source, read_with)
    if now is None:
        return read_otherwise(set(kinds)) if set(kinds) - own else ""

    def compare(files: dict[str, tuple[str, str]]) -> _Comparison:
        """Compare the files, read like this, with those that they would replace."""
        held = {path: (id, view) for path, (id, view) in files.items() if view in stored.get(id, ())}
        return _compare(dataset, importer, source, spec, held, compared) if source.path else _Comparison()

    if any(view not in stored.get(id, ()) for id, view in now.values()):
        given: dict[str, set[str]] = {}
        for id, view in now.values():
            given.setdefault(id, set()).add(view)
        # Each has a view that this reading does not give it: it was read otherwise, or comes from another source.
        otherwise = {id for id, names in stored.items() if not names <= given.get(id, set())}
        # A folder tells its view, and the source may have got files since. Records tell theirs when all are there:
        # two sources can share the id of one. And one view can have been given to the whole source.
        of_folders = importer.view_names(source, spec) & set(kinds)
        of_its_records = {name for id, _ in now.values() for name in stored.get(id, ())}
        is_readable = True
        for names, is_former in ((of_folders, any), (of_its_records, all), *(({name}, all) for name in sorted(kinds))):
            if not names or names == own:
                continue
            before = importer.files_read(source, spec.with_views({name: kinds[name] for name in sorted(names)}))
            if before is None:
                is_readable = False
            elif before and is_former(
                id in otherwise and view in stored[id] and now.get(path) != (id, view)
                for path, (id, view) in before.items()
            ):
                found = compare(before)
                # When each one differs, they are all other images, such as those of a second view, which comes after
                # the first one: they are added.
                if found.is_any_held or not found.different:
                    return read_otherwise(names)
        is_any_as_now = any(id not in otherwise and view in stored.get(id, ()) for id, view in now.values())
        if not is_any_as_now or not is_readable:
            missing = (of_folders | of_its_records) - own
            by_folders = importer.files_read(source, spec.with_views({}))
            if not missing and by_folders is None:
                missing = {name for id in otherwise for name in stored[id]} - own  # refused when in doubt
            elif not missing and by_folders is not None:
                # Its folders may all have another name now: the ids of its records hold none.
                renamed = {id for path, (id, view) in by_folders.items() if now.get(path) != (id, view)}
                missing = {name for id in renamed & otherwise for name in stored[id]}
            if missing:
                return read_otherwise(missing)

    if other := compare(now).different:
        record_id, view = now[other]
        return (
            f"{added}, and '{other}' is not what the view '{view}' of its record '{record_id}' holds. The import "
            "would replace it, under what people annotated. Import what is new alone, with another `ids.namespace`. "
            f"If '{other}' is a new version of the same file, or if an earlier release of Pixano or an import with "
            "other options added it, an import that declares the `schema` of the dataset replaces it, and every "
            "other file that differs."
        )
    return ""
