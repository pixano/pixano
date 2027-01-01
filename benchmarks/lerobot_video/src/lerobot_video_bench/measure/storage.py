# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""How many bytes a dataset takes, per table, on disk and in its latest version.

Two numbers per table, because they differ for Lance: the bytes on disk count every version kept
(a compaction writes new files and leaves the old ones until they are cleaned up), the live
bytes count the data files of the latest version only.
"""

from pathlib import Path


def dir_bytes(path: Path) -> int:
    """Return the size of the files under a folder."""
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file()) if path.exists() else 0


def file_sizes(path: Path) -> dict[Path, int]:
    """Return the size of every file under a folder (to see what an operation adds)."""
    return {p: p.stat().st_size for p in path.rglob("*") if p.is_file()} if path.exists() else {}


def added_bytes(before: dict[Path, int], after: dict[Path, int]) -> int:
    """Return the bytes of the files that appeared or grew between two listings."""
    return sum(size - before.get(path, 0) for path, size in after.items() if size > before.get(path, 0))


def dataset_tables(dataset_dir: Path) -> dict[str, dict[str, int]]:
    """Return, per Lance table of a Pixano dataset, its bytes on disk and its live bytes."""
    import lancedb

    db_dir = dataset_dir / "db"
    root = db_dir if db_dir.is_dir() else dataset_dir
    result: dict[str, dict[str, int]] = {}
    db = lancedb.connect(str(root))
    for table_dir in sorted(root.glob("*.lance")):
        name = table_dir.name.removesuffix(".lance")
        entry = {"disk_bytes": dir_bytes(table_dir), "data_disk_bytes": dir_bytes(table_dir / "data")}
        try:
            stats = db.open_table(name).stats()
            entry["live_bytes"] = int(stats["total_bytes"])
            entry["rows"] = int(stats["num_rows"])
            entry["fragments"] = int(stats["fragment_stats"]["num_fragments"])
        except Exception:  # noqa: BLE001 - a table lancedb cannot open is reported without live bytes
            entry["live_bytes"] = -1
        result[name] = entry
    return result
