# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Read the box structure of an MP4 file, without decoding anything.

Two properties decide how a browser can read a video by byte range:

- **faststart**: the ``moov`` box (the index of every sample) comes before ``mdat`` (the
  samples), so that the first range request returns the index;
- **edit list**: an ``elst`` box tells the player to skip frames at the start. A clip cut on a
  frame that is not a keyframe needs one, unless the window offset is kept outside the file.
"""

import struct
from pathlib import Path
from typing import BinaryIO, Iterator


# Boxes whose payload is a sequence of boxes, on the way from the root to an edit list.
_CONTAINERS = {b"moov", b"trak", b"edts", b"mdia", b"minf", b"stbl", b"dinf", b"mvex", b"moof", b"traf"}


def _iter_boxes(handle: BinaryIO, start: int, end: int) -> Iterator[tuple[str, int, int, int]]:
    """Yield ``(type, offset, size, header_size)`` for each box between two offsets."""
    offset = start
    while offset + 8 <= end:
        handle.seek(offset)
        header = handle.read(8)
        if len(header) < 8:
            return
        size, kind = struct.unpack(">I4s", header)
        header_size = 8
        if size == 1:
            size = struct.unpack(">Q", handle.read(8))[0]
            header_size = 16
        elif size == 0:
            size = end - offset
        if size < header_size:
            return
        yield kind.decode("latin-1"), offset, size, header_size
        offset += size


def box_paths(path: Path) -> list[tuple[str, int, int]]:
    """Return every box reachable through container boxes, as ``(path, offset, size)``.

    The path joins the types from the root, as in ``moov/trak/edts/elst``.
    """
    found: list[tuple[str, int, int]] = []
    with path.open("rb") as handle:
        handle.seek(0, 2)
        file_size = handle.tell()

        def walk(prefix: str, start: int, end: int) -> None:
            for kind, offset, size, header_size in _iter_boxes(handle, start, end):
                box_path = f"{prefix}/{kind}" if prefix else kind
                found.append((box_path, offset, size))
                if kind.encode("latin-1") in _CONTAINERS:
                    walk(box_path, offset + header_size, offset + size)

        walk("", 0, file_size)
    return found


def edit_lists(path: Path) -> list[list[dict[str, int]]]:
    """Return the entries of every ``elst`` box: segment duration, media time, rate."""
    result = []
    with path.open("rb") as handle:
        for box, offset, _ in box_paths(path):
            if not box.endswith("/edts/elst"):
                continue
            handle.seek(offset + 8)
            version = handle.read(1)[0]
            handle.read(3)
            count = struct.unpack(">I", handle.read(4))[0]
            entries = []
            for _ in range(count):
                if version == 1:
                    duration, media_time = struct.unpack(">Qq", handle.read(16))
                else:
                    duration, media_time = struct.unpack(">Ii", handle.read(8))
                rate = struct.unpack(">h", handle.read(2))[0]
                handle.read(2)
                entries.append({"segment_duration": duration, "media_time": media_time, "rate": rate})
            result.append(entries)
    return result


def layout(path: Path) -> dict[str, object]:
    """Describe what matters for range reads: top-level order, faststart and edit lists.

    ``edit_list_skips`` is true when an edit list starts the presentation after the first
    sample (a positive media time) or with an empty edit: the player must then hide frames
    that the file holds, and a player that ignores edit lists shows them.
    """
    boxes = box_paths(path)
    top_level = [(box, offset) for box, offset, _ in boxes if "/" not in box]
    offsets = dict(top_level)
    edits = edit_lists(path)
    return {
        "top_level": [box for box, _ in top_level],
        "faststart": "moov" in offsets and "mdat" in offsets and offsets["moov"] < offsets["mdat"],
        "has_elst": bool(edits),
        "edit_lists": edits,
        "edit_list_skips": any(entry["media_time"] != 0 for entries in edits for entry in entries[:1]),
        "fragmented": "moof" in offsets,
        "moov_bytes": next((size for box, _, size in boxes if box == "moov"), 0),
    }
