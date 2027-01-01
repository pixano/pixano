# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Media-only sources: folders of raw images / videos / text without metadata (spec §7.1).

A media-only source has no ``dataset.yaml`` and no ``metadata.jsonl`` anywhere;
every media file becomes one record (grouped across view folders by stem).
Discovery is a single deterministic function shared by analyze, resolve_info,
and ingest, so the schema the user confirms at plan time is exactly what
ingest builds.
"""

from __future__ import annotations

import base64
import subprocess
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Iterator

from pixano.utils import to_snake_case

from ...errors import MediaResolutionError, SpecValidationError
from ...media import VIDEO_EXTENSIONS
from ...plan import PreflightReport, Provenance
from ...spec import ImportSpec


_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".gif", ".tiff", ".webp"})
_TEXT_SUFFIXES = frozenset({".txt", ".md"})
_VIDEO_SUFFIXES = frozenset(VIDEO_EXTENSIONS)

# File kind -> accepted suffixes. Declared view kinds map onto file kinds below.
_KIND_SUFFIXES: dict[str, frozenset[str]] = {
    "image": _IMAGE_SUFFIXES,
    "video": _VIDEO_SUFFIXES,
    "text": _TEXT_SUFFIXES,
}

# View kind (schema dialect) -> file kind scanned on disk. A sequence_frames
# view in a media-only source consumes video files (frames extract at ingest).
_FILE_KIND_OF_VIEW_KIND: dict[str, str] = {
    "image": "image",
    "video": "video",
    "sequence_frames": "video",
    "text": "text",
}

_SPLIT_DIR_NAMES = frozenset({"train", "training", "val", "valid", "validation", "test", "testing"})

METADATA_FILENAME = "metadata.jsonl"


@dataclass
class RecordGroup:
    """One record: media files keyed by logical view name."""

    key: str
    ordinal: int
    files: dict[str, Path] = field(default_factory=dict)


@dataclass
class SplitLayout:
    """One split's discovered records, sorted and 1-ordinal'd for stable ids."""

    name: str
    root: Path
    records: list[RecordGroup] = field(default_factory=list)


@dataclass
class MediaLayout:
    """The discovered source layout: file kind per view, records per split."""

    view_kinds: dict[str, str] = field(default_factory=dict)  # logical view name -> file kind
    splits: list[SplitLayout] = field(default_factory=list)
    media_bytes: int = 0

    @property
    def total_records(self) -> int:
        """Total record count across splits."""
        return sum(len(split.records) for split in self.splits)


def classify_media(path: Path) -> str | None:
    """Return the file kind (image/video/text) of a path, or None."""
    suffix = path.suffix.lower()
    for kind, suffixes in _KIND_SUFFIXES.items():
        if suffix in suffixes:
            return kind
    return None


def frames_mode(spec: ImportSpec) -> str:
    """The raw-video handling mode: extract frames from video files (default),
    reference clips, or import pre-extracted frame folders ("folders").
    """
    mode = str(spec.options.get("frames", "extract"))
    if mode not in ("extract", "reference", "folders"):
        raise SpecValidationError(f"Invalid frames mode '{mode}' (extract, reference, or folders).")
    return mode


def frames_fps(spec: ImportSpec) -> float:
    """The optional ``options.fps`` for raw-video sources; 0.0 when absent.

    For video FILES the fps is the extraction SAMPLING rate (ffmpeg resamples
    to that grid); unset keeps the native frame rate. For frame FOLDERS it
    stamps the timestamps (``frame_index / fps``); unset stamps 0.0 (the
    explicit-frames JSONL form has the same default). Playback derives its
    rate from the stored timestamps.
    """
    raw = spec.options.get("fps")
    if raw is None:
        return 0.0
    try:
        fps = float(raw)
    except (TypeError, ValueError):
        raise SpecValidationError(f"Invalid fps {raw!r} (must be a positive number).") from None
    if fps <= 0:
        raise SpecValidationError(f"Invalid fps {raw!r} (must be a positive number).")
    return fps


def frame_folder_files(folder: Path) -> list[Path]:
    """A frame folder's images in lexicographic name order — THE frame-order invariant.

    Mirrors the JSONL ``frame_pattern`` rule (spec §5): frames sort by plain
    string order, and ``frame_index`` is the position in this list. Every
    consumer (media size, probes, previews, ingest) must go through here so
    analyze and ingest cannot disagree.
    """
    return sorted(
        p
        for p in folder.iterdir()
        if p.is_file() and not p.name.startswith(".") and p.suffix.lower() in _IMAGE_SUFFIXES
    )


def is_media_only_source(source_dir: Path) -> bool:
    """True when the folder holds bare media files and no split metadata.jsonl.

    A ``dataset.yaml`` does not disqualify a source: the spec merges before
    analyze, and a spec next to bare media folders is still a media-only import.
    """
    if not source_dir.is_dir() or (source_dir / METADATA_FILENAME).is_file():
        return False
    for subdir in _subdirs(source_dir):
        if (subdir / METADATA_FILENAME).is_file():
            return False
    return _has_media(source_dir)


def discover_layout(
    source_dir: Path,
    declared_views: dict[str, str] | None,
    report: PreflightReport,
    *,
    folder_frames: bool = False,
) -> MediaLayout:
    """Discover a media-only source's splits, views, and record groups.

    ``declared_views`` maps logical view names to schema view kinds when the
    spec declares them; ``None`` infers views from the folder layout. With
    ``folder_frames`` (``options.frames == "folders"``), sequence_frames views
    consume one FOLDER of frame images per record instead of one video file —
    never inferred, always opted into, because ``{video}/{frame*}`` is
    indistinguishable from multi-view images. Layout problems land in
    ``report`` as findings; the returned layout holds whatever was
    unambiguously discovered.
    """
    layout = MediaLayout()
    if folder_frames:
        if declared_views and any(kind != "sequence_frames" for kind in declared_views.values()):
            report.add(
                "unsupported_view_kind_for_media_only",
                Provenance(file=str(source_dir)),
                suggestion="Frame-folder sources (options frames=folders) only support sequence_frames views.",
            )
            return layout
        _frames_layout(source_dir, declared_views or None, layout, report)
    elif declared_views:
        unsupported = {v: k for v, k in declared_views.items() if k not in _FILE_KIND_OF_VIEW_KIND}
        if unsupported:
            report.add(
                "unsupported_view_kind_for_media_only",
                Provenance(file=str(source_dir)),
                suggestion=f"View kind(s) {sorted(set(unsupported.values()))} cannot be scanned from a media "
                "folder; provide a metadata.jsonl source instead.",
            )
            return layout
        layout.view_kinds = {name: _FILE_KIND_OF_VIEW_KIND[kind] for name, kind in declared_views.items()}
        layout.splits = _declared_layout(source_dir, layout.view_kinds, report)
    else:
        _infer_layout(source_dir, layout, report)

    if not report.errors and layout.total_records == 0:
        report.add(
            "no_media_found",
            Provenance(file=str(source_dir)),
            suggestion="No importable media files were found under the source folder.",
        )
    layout.media_bytes = sum(
        _media_path_bytes(f) for split in layout.splits for group in split.records for f in group.files.values()
    )
    return layout


def view_names_of(source_dir: Path, *, folder_frames: bool = False) -> set[str]:
    """The names that views can have got from a media-only source, as `_infer_layout` gives them.

    Those of its folders, also where split folders came beside them since, or that of its kind of files without any.
    """
    names = {"video"} if folder_frames else set()
    of_the_root = [d for d in _subdirs(source_dir) if _has_media(d)]
    splits = [d for d in of_the_root if d.name.lower() in _SPLIT_DIR_NAMES]
    for root in (source_dir, *splits):
        folders = [d for d in _subdirs(root) if _has_media(d) and d not in splits]
        names |= {name for folder in folders for name in (folder.name, to_snake_case(folder.name))}
        if not folders and not (root == source_dir and splits):  # files beside folders are in no view
            names |= {kind for file in _direct_media_files(root) if (kind := classify_media(file)) is not None}
    return names


def _media_path_bytes(path: Path) -> int:
    """Size of one grouped media path: a file's bytes, or a frame folder's summed frames."""
    if path.is_dir():
        return sum(f.stat().st_size for f in frame_folder_files(path))
    return path.stat().st_size


# ---------------------------------------------------------------------------
# Declared-views discovery
# ---------------------------------------------------------------------------


def _declared_layout(source_dir: Path, view_kinds: dict[str, str], report: PreflightReport) -> list[SplitLayout]:
    reserved = sorted(name for name in view_kinds if name.lower() in _SPLIT_DIR_NAMES)
    if reserved:
        report.add(
            "view_name_reserved",
            Provenance(file=str(source_dir)),
            suggestion=f"View name(s) {reserved} collide with split folder names "
            f"({', '.join(sorted(_SPLIT_DIR_NAMES))}); rename the view(s).",
        )
        return []

    subdirs = [d for d in _subdirs(source_dir) if _has_media(d)]  # another is neither a split nor a view
    split_named = bool(subdirs) and all(d.name.lower() in _SPLIT_DIR_NAMES for d in subdirs)
    if _mixes_splits_and_views(source_dir, view_kinds, report):
        return []

    if len(view_kinds) >= 2:
        matched = _match_view_dirs(source_dir, view_kinds, report)
        if matched is None:
            return []
        if matched and not split_named:
            # View folders at the root (missing ones surface per-view findings).
            return [_view_dir_split("default", source_dir, matched, view_kinds, report)]
        if split_named:
            splits = []
            for subdir in subdirs:
                split_matched = _match_view_dirs(subdir, view_kinds, report)
                if split_matched is None:
                    return []
                splits.append(_view_dir_split(subdir.name, subdir, split_matched, view_kinds, report))
            return splits
        report.add(
            "view_folder_missing",
            Provenance(file=str(source_dir)),
            suggestion="Each declared view needs a folder <source>/<view>/ or <source>/<split>/<view>/; "
            f"declared views: {sorted(view_kinds)}.",
        )
        return []

    # Single declared view.
    (view_name, file_kind) = next(iter(view_kinds.items()))
    if split_named:
        _warn_root_files(source_dir, report)
        return [_flat_split(d.name, d, view_name, file_kind, report) for d in subdirs]
    matched = _match_view_dirs(source_dir, view_kinds, report)
    if matched is None:
        return []
    splits = []
    of_the_view = matched.get(view_name)
    if of_the_view is not None and of_the_view in subdirs:
        # <source>/<view>/ at the root: the split 'default', as when the views are inferred, whatever lies beside it.
        per_view = {view_name: _keyed_files(of_the_view, file_kind, report)}
        splits = [SplitLayout(name="default", root=source_dir, records=_group_by_key(per_view, report))]
        subdirs = [d for d in subdirs if d != of_the_view and ranked_media_files(d, file_kind)]
    if subdirs:
        _warn_root_files(source_dir, report)
    for subdir in subdirs:
        # Another folder is a split of its name, scanned recursively.
        if splits and subdir.name == "default":
            report.add(
                "ambiguous_media_layout",
                Provenance(file=str(subdir)),
                suggestion=f"Folder 'default' sits beside the one of the view '{view_name}', whose files are in "
                "the split 'default' already. Rename it.",
            )
            return []
        if subdir.name.lower() not in _SPLIT_DIR_NAMES:
            report.add(
                "subdirs_treated_as_splits",
                Provenance(file=str(subdir)),
                severity="warning",
                suggestion=f"Folder '{subdir.name}' becomes a split of its name, since the schema has one view, "
                f"'{view_name}', which is not the name of the folder. If this is not intended, move its files into "
                f"'{view_name}/'.",
            )
    splits += [_flat_split(d.name, d, view_name, file_kind, report) for d in subdirs]
    # An interrupted import finds where it was by the order of the names.
    return sorted(splits, key=lambda split: split.name) or [
        _flat_split("default", source_dir, view_name, file_kind, report)
    ]


def _mixes_splits_and_views(source_dir: Path, view_kinds: dict[str, str], report: PreflightReport) -> bool:
    """Whether split folders sit beside the folder of a view: an error, since either could be the layout (IO-37)."""
    media_dirs = [d for d in _subdirs(source_dir) if _has_media(d)]
    of_a_split = [d.name for d in media_dirs if d.name.lower() in _SPLIT_DIR_NAMES]
    of_a_view = [d.name for d in media_dirs if {d.name, to_snake_case(d.name)} & set(view_kinds)]
    if not of_a_split or not of_a_view:
        return False
    report.add(
        "ambiguous_media_layout",
        Provenance(file=str(source_dir)),
        suggestion=f"Split folders ({', '.join(of_a_split)}) sit beside view folders ({', '.join(of_a_view)}). Put "
        f"the view folders inside the splits, as in '{of_a_split[0]}/{of_a_view[0]}/', or import them apart.",
    )
    return True


def _match_view_dirs(root: Path, view_kinds: dict[str, str], report: PreflightReport) -> dict[str, Path] | None:
    """Resolve declared view names to subfolders (exact or snake_cased folder names).

    A folder with nothing to read claims a name only when no other does: it makes no view when they are inferred. A
    declared name claimed by more than one folder (e.g. ``Left Cam/`` and
    ``left_cam/`` both snake-casing to ``left_cam``) is reported as an error
    and returns ``None`` — never a silent first-match pick. So is a folder that
    claims two declared names: each view would get its files.
    """
    claims: dict[str, list[Path]] = {}
    for subdir in _subdirs(root):
        for name in {subdir.name, to_snake_case(subdir.name)}:
            claims.setdefault(name, []).append(subdir)
    matched: dict[str, Path] = {}
    collided = False
    for name in view_kinds:
        candidates = claims.get(name, [])
        if len(candidates) > 1:
            candidates = [d for d in candidates if _has_media(d)] or candidates
        if len(candidates) > 1:
            folders = ", ".join(f"'{d.name}'" for d in sorted(candidates))
            report.add(
                "view_name_collision",
                Provenance(file=str(root)),
                suggestion=f"Folders {folders} all match declared view '{name}'; rename or remove the extras.",
            )
            collided = True
            continue
        if candidates and candidates[0] in matched.values():
            names = ", ".join(repr(other) for other in view_kinds if candidates[0] in claims.get(other, []))
            report.add(
                "view_name_collision",
                Provenance(file=str(candidates[0])),
                suggestion=f"Folder '{candidates[0].name}' matches the declared views {names}. Declare only the one "
                "that it holds, or name the view of each file in a metadata.jsonl.",
            )
            collided = True
        elif candidates:
            matched[name] = candidates[0]
    return None if collided else matched


def _view_dir_split(
    split_name: str,
    split_root: Path,
    matched: dict[str, Path],
    view_kinds: dict[str, str],
    report: PreflightReport,
) -> SplitLayout:
    per_view: dict[str, dict[str, Path]] = {}
    for view_name, file_kind in sorted(view_kinds.items()):
        view_dir = matched.get(view_name)
        if view_dir is None:
            report.add(
                "view_folder_missing",
                Provenance(file=str(split_root / view_name)),
                suggestion=f"Declared view '{view_name}' has no folder under '{split_root}'.",
            )
            continue
        per_view[view_name] = _keyed_files(view_dir, file_kind, report)
    return SplitLayout(name=split_name, root=split_root, records=_group_by_key(per_view, report))


def _flat_split(
    split_name: str, split_root: Path, view_name: str, file_kind: str, report: PreflightReport
) -> SplitLayout:
    """A recursively scanned single-view split, keyed by stem (the legacy grouping)."""
    ranked = ranked_media_files(split_root, file_kind)
    _report_duplicate_stems([f for _, f in ranked], split_root, report)
    records = [RecordGroup(key=f.stem, ordinal=ordinal, files={view_name: f}) for ordinal, f in ranked]
    return SplitLayout(name=split_name, root=split_root, records=records)


# ---------------------------------------------------------------------------
# Inference (no declared views)
# ---------------------------------------------------------------------------


def _infer_layout(source_dir: Path, layout: MediaLayout, report: PreflightReport) -> None:
    subdirs = _subdirs(source_dir)
    media_subdirs = [d for d in subdirs if _has_media(d)]
    split_like = [d for d in media_subdirs if d.name.lower() in _SPLIT_DIR_NAMES]
    if split_like and len(split_like) != len(media_subdirs):
        report.add(
            "ambiguous_media_layout",
            Provenance(file=str(source_dir)),
            suggestion="Folders mix split names (train/val/test) with other media folders; "
            "reorganize the source or declare schema.views.",
        )
        return

    split_roots = {d.name: d for d in split_like} if split_like else {"default": source_dir}
    if split_like:
        _warn_root_files(source_dir, report)

    for split_name, split_root in sorted(split_roots.items()):
        view_files = _infer_split_views(split_root, report, is_source_root=split_root == source_dir)
        if view_files is None:
            return
        view_kinds = {name: kind for name, (kind, _) in view_files.items()}
        if layout.splits and view_kinds != layout.view_kinds:
            report.add(
                "inconsistent_split_views",
                Provenance(file=str(split_root)),
                suggestion=f"Split '{split_name}' implies views {sorted(view_kinds)} but "
                f"'{layout.splits[0].name}' implied {sorted(layout.view_kinds)}; make splits uniform "
                "or declare schema.views.",
            )
            return
        layout.view_kinds = view_kinds
        per_view = {name: keyed for name, (_, keyed) in view_files.items()}
        layout.splits.append(SplitLayout(name=split_name, root=split_root, records=_group_by_key(per_view, report)))


def _infer_split_views(
    split_root: Path, report: PreflightReport, is_source_root: bool
) -> dict[str, tuple[str, dict[str, Path]]] | None:
    """Infer one split's views: {logical_name: (file_kind, {key: file})} or None on ambiguity."""
    subdirs = _subdirs(split_root)
    if is_source_root:
        subdirs = [d for d in subdirs if d.name.lower() not in _SPLIT_DIR_NAMES]
    view_dirs = [d for d in subdirs if _has_media(d)]
    direct = _direct_media_files(split_root)

    if view_dirs and direct:
        report.add(
            "ambiguous_media_layout",
            Provenance(file=str(split_root)),
            suggestion="Media files sit both directly in the folder and inside subfolders; "
            "move them into view folders or declare schema.views.",
        )
        return None

    if not view_dirs:
        if not direct:
            return {}  # nothing importable here; the caller reports no_media_found
        kind = _sole_kind(direct, split_root, report)
        if kind is None:
            return None
        keyed = {f.stem: f for f in direct}
        if len(keyed) != len(direct):
            _report_duplicate_stems(direct, split_root, report)
            return None
        return {kind: (kind, keyed)}

    views: dict[str, tuple[str, dict[str, Path]]] = {}
    named_dirs: dict[str, Path] = {}
    for view_dir in sorted(view_dirs):
        kind = _sole_kind(media_files_of(view_dir), view_dir, report)
        if kind is None:
            return None
        name = to_snake_case(view_dir.name)
        if name in views:
            report.add(
                "view_name_collision",
                Provenance(file=str(view_dir)),
                suggestion=f"Folders '{named_dirs[name].name}' and '{view_dir.name}' both map to view "
                f"'{name}'; rename one.",
            )
            return None
        keyed = _keyed_files(view_dir, kind, report)
        views[name] = (kind, keyed)
        named_dirs[name] = view_dir
    return views


# ---------------------------------------------------------------------------
# Frame-folder discovery (options frames=folders)
# ---------------------------------------------------------------------------


def _frames_layout(
    source_dir: Path, declared: dict[str, str] | None, layout: MediaLayout, report: PreflightReport
) -> None:
    """Frame-folder layouts: video/frame*.jpg (single view) or view/video/frame*.jpg."""
    subdirs = _subdirs(source_dir)
    media_subdirs = [d for d in subdirs if _has_media(d)]
    split_like = [d for d in media_subdirs if d.name.lower() in _SPLIT_DIR_NAMES]
    if split_like and len(split_like) != len(media_subdirs):
        report.add(
            "ambiguous_media_layout",
            Provenance(file=str(source_dir)),
            suggestion="Folders mix split names (train/val/test) with other media folders; "
            "reorganize the source or declare schema.views.",
        )
        return

    split_roots = {d.name: d for d in split_like} if split_like else {"default": source_dir}
    if split_like:
        _warn_root_files(source_dir, report)

    for split_name, split_root in sorted(split_roots.items()):
        per_view = _frames_split_views(split_root, declared, report)
        if per_view is None:
            return
        view_kinds = {name: "frames" for name in per_view}
        if layout.splits and view_kinds != layout.view_kinds:
            report.add(
                "inconsistent_split_views",
                Provenance(file=str(split_root)),
                suggestion=f"Split '{split_name}' implies views {sorted(view_kinds)} but "
                f"'{layout.splits[0].name}' implied {sorted(layout.view_kinds)}; make splits uniform "
                "or declare schema.views.",
            )
            return
        layout.view_kinds = view_kinds
        layout.splits.append(SplitLayout(name=split_name, root=split_root, records=_group_by_key(per_view, report)))


def _frames_split_views(
    split_root: Path, declared: dict[str, str] | None, report: PreflightReport
) -> dict[str, dict[str, Path]] | None:
    """One split's frame-folder views as {view: {video_name: folder}}, or None on a blocking problem."""
    files = media_files_of(split_root)
    kinds = sorted({kind for f in files if (kind := classify_media(f)) is not None})
    if kinds and kinds != ["image"]:
        report.add(
            "mixed_media_kinds",
            Provenance(file=str(split_root)),
            suggestion=f"'{split_root.name}' holds {', '.join(kinds)} files; a frame-folder import "
            "(options frames=folders) scans image files only.",
        )
        return None
    images = [f for f in files if classify_media(f) == "image"]
    if not images:
        return {}  # nothing importable here; the caller reports no_media_found

    depths = sorted({len(f.relative_to(split_root).parts) for f in images})
    if 1 in depths:
        report.add(
            "frames_folder_required",
            Provenance(file=str(split_root)),
            suggestion="Frame images must sit inside one folder per video: video_name/frame.jpg, "
            "or view_name/video_name/frame.jpg for several views.",
        )
        return None
    if depths not in ([2], [3]):
        report.add(
            "frames_depth_mismatch",
            Provenance(file=str(split_root)),
            suggestion="Use ONE shape per split: video folders directly (single view) or one extra "
            "view-folder level (several views) — not a mixture or deeper nesting.",
        )
        return None

    if depths == [2]:
        if declared and len(declared) >= 2:
            report.add(
                "view_folder_missing",
                Provenance(file=str(split_root)),
                suggestion=f"The declared views {sorted(declared)} each need a view folder above the "
                "video folders (view_name/video_name/frame.jpg); this split has video folders directly.",
            )
            return None
        view_name = next(iter(declared)) if declared else "video"
        video_dirs = sorted({f.parent for f in images})
        return {view_name: {d.name: d for d in video_dirs}}

    # Depth 3: top-level folders are views, second-level folders are videos.
    if declared:
        matched = _match_view_dirs(split_root, declared, report)
        if matched is None:
            return None
        per_view: dict[str, dict[str, Path]] = {}
        for view_name in sorted(declared):
            view_dir = matched.get(view_name)
            if view_dir is None:
                report.add(
                    "view_folder_missing",
                    Provenance(file=str(split_root / view_name)),
                    suggestion=f"Declared view '{view_name}' has no folder under '{split_root}'.",
                )
                continue
            per_view[view_name] = _video_folders_of(view_dir)
        return per_view

    inferred: dict[str, dict[str, Path]] = {}
    named_dirs: dict[str, Path] = {}
    for view_dir in sorted({f.parents[1] for f in images}):
        name = to_snake_case(view_dir.name)
        if name in inferred:
            report.add(
                "view_name_collision",
                Provenance(file=str(view_dir)),
                suggestion=f"Folders '{named_dirs[name].name}' and '{view_dir.name}' both map to view "
                f"'{name}'; rename one.",
            )
            return None
        inferred[name] = _video_folders_of(view_dir)
        named_dirs[name] = view_dir
    return inferred


def _video_folders_of(view_dir: Path) -> dict[str, Path]:
    """A view folder's video folders (those directly holding frame images), keyed by name."""
    return {d.name: d for d in _subdirs(view_dir) if frame_folder_files(d)}


def _iter_media_files(root: Path, *, hidden: bool = False) -> Iterator[Path]:
    """The media files under a folder that are hidden, or those that are not (mirrors the client preflight).

    Whatever looks for the files of a source goes through here: a cache such as `image/.cache/` or a file such as
    `._cat.jpg` would otherwise make a view, a split or a record that nobody sees in the folder.
    """
    for path in root.rglob("*"):
        if classify_media(path) is None or not path.is_file():
            continue
        if _is_hidden(path.relative_to(root)) == hidden:
            yield path


def _is_hidden(relative: Path) -> bool:
    return any(part.startswith(".") for part in relative.parts)


def media_files_of(root: Path) -> list[Path]:
    """Every media file under a folder, sorted, without the hidden ones."""
    return sorted(_iter_media_files(root))


def ranked_media_files(root: Path, file_kind: str) -> list[tuple[int, Path]]:
    """The files of a kind under a folder, sorted, each with the rank that its record id is derived from (IO-35).

    A hidden file gives no record and keeps its rank. An import made it a record before, and a dataset may hold it:
    without its rank, the files after it would take the ids, and so the annotations, of other files of that dataset.
    """
    ranked = enumerate(_scan_files(root, file_kind), start=1)
    return [(rank, path) for rank, path in ranked if not _is_hidden(path.relative_to(root))]


def report_hidden_files(root: Path, report: PreflightReport) -> None:
    """Count the hidden media files under a folder, which no import reads."""
    for file in sorted(_iter_media_files(root, hidden=True)):
        report.add(
            "hidden_files",
            Provenance(file=str(file)),
            severity="warning",
            suggestion="These files give no record: their name, or the one of a folder that holds them, starts with "
            "a dot. Rename them to import them.",
        )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _subdirs(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.is_dir() and not p.name.startswith("."))


def _has_media(directory: Path) -> bool:
    return next(_iter_media_files(directory), None) is not None


def _direct_media_files(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if classify_media(p) and p.is_file() and not p.name.startswith("."))


def _scan_files(root: Path, file_kind: str) -> list[Path]:
    """The files of a kind under a folder, sorted, with the hidden ones: they count in the ranks."""
    suffixes = _KIND_SUFFIXES[file_kind]
    return sorted(p for p in root.rglob("*") if p.suffix.lower() in suffixes and p.is_file())


def _keyed_files(view_dir: Path, file_kind: str, report: PreflightReport) -> dict[str, Path]:
    """View files keyed by their relative path without suffix (the stem-match key), with the hidden ones."""
    keyed: dict[str, Path] = {}
    for f in _scan_files(view_dir, file_kind):
        key = f.relative_to(view_dir).with_suffix("").as_posix()
        if key in keyed:
            if _is_hidden(Path(key)):
                continue
            report.add(
                "duplicate_view_stem",
                Provenance(file=str(f)),
                suggestion=f"'{key}' appears more than once under '{view_dir.name}/'; "
                "stems must be unique per view.",
            )
            continue
        keyed[key] = f
    return keyed


def _group_by_key(per_view: dict[str, dict[str, Path]], report: PreflightReport) -> list[RecordGroup]:
    """Stem-match files across views: one record per key, missing views warned.

    A key of hidden files gives no record and keeps its rank, as in `ranked_media_files`.
    """
    if len(per_view) == 1:
        (view_name, keyed) = next(iter(per_view.items()))
        return [
            RecordGroup(key=key, ordinal=ordinal, files={view_name: keyed[key]})
            for ordinal, key in enumerate(sorted(keyed), start=1)
            if not _is_hidden(Path(key))
        ]
    all_keys = sorted({key for keyed in per_view.values() for key in keyed})
    records = []
    for ordinal, key in enumerate(all_keys, start=1):
        if _is_hidden(Path(key)):
            continue
        files = {view_name: keyed[key] for view_name, keyed in per_view.items() if key in keyed}
        for view_name in per_view:
            if view_name not in files:
                report.add(
                    "missing_view_file",
                    Provenance(file=f"{view_name}/{key}"),
                    severity="warning",
                    suggestion=f"Record '{key}' has no file under view '{view_name}'; the view is omitted "
                    "for that record.",
                )
        records.append(RecordGroup(key=key, ordinal=ordinal, files=files))
    return records


def _sole_kind(files: list[Path], where: Path, report: PreflightReport) -> str | None:
    kinds = sorted({kind for f in files if (kind := classify_media(f)) is not None})
    if len(kinds) != 1:
        report.add(
            "mixed_media_kinds",
            Provenance(file=str(where)),
            suggestion=f"'{where.name}' mixes {', '.join(kinds) or 'no'} media files; keep one kind per "
            "folder or declare schema.views.",
        )
        return None
    return kinds[0]


def _report_duplicate_stems(files: list[Path], where: Path, report: PreflightReport) -> None:
    seen: set[str] = set()
    for f in files:
        if f.stem in seen:
            report.add(
                "duplicate_view_stem",
                Provenance(file=str(f)),
                suggestion=f"'{f.stem}' appears with several extensions under '{where.name}'; "
                "stems must be unique.",
            )
        seen.add(f.stem)


def report_files_left_out(source_dir: Path, layout: MediaLayout, report: PreflightReport) -> None:
    """Count each media file that gives no record, and that no other finding counts (IO-152).

    One beside files of another kind that do give records is an error: its folder mixes kinds (IO-37). The schema says
    what the views take, and not that the person knows what is left out.
    """
    report_hidden_files(source_dir, report)
    taken = {path for split in layout.splits for group in split.records for path in group.files.values()}
    kinds = {"image" if kind == "frames" else kind for kind in layout.view_kinds.values()}
    kind_read_in = {path.parent: classify_media(path) for path in taken}
    for file in media_files_of(source_dir):
        if file in taken or file.parent in taken:  # a folder of frames is taken whole
            continue
        if file.parent == source_dir and "files_outside_splits" in report.findings:
            continue
        if kind_read_in.get(file.parent) not in (None, classify_media(file)):
            report.add(
                "mixed_media_kinds",
                Provenance(file=str(file)),
                suggestion=f"These files are beside files of another kind ({kind_read_in[file.parent]}), which are "
                "the ones that give records. Keep one kind per folder.",
            )
        elif classify_media(file) not in kinds:
            report.add(
                "files_of_no_view",
                Provenance(file=str(file)),
                severity="warning",
                suggestion="These files give no record: no view of the schema takes their kind. Its views take "
                f"files of kind {', '.join(sorted(kinds))}.",
            )
        else:
            report.add(
                "files_outside_views",
                Provenance(file=str(file)),
                severity="warning",
                suggestion="These files give no record: each view of the schema takes the files of its own kind in "
                f"the folder that has its name ({', '.join(sorted(layout.view_kinds))}), and nothing else is read. "
                "Move them into the right one, or import their folder apart.",
            )


def _warn_root_files(source_dir: Path, report: PreflightReport) -> None:
    for f in _direct_media_files(source_dir):
        report.add(
            "files_outside_splits",
            Provenance(file=str(f)),
            severity="warning",
            suggestion="Media files at the source root are ignored when the source has split folders.",
        )


# ---------------------------------------------------------------------------
# Media helpers for analyze/ingest
# ---------------------------------------------------------------------------


def decode_video_frames(video: Path, tmp_dir: str, fps: float | None = None, frames: int | None = None) -> list[Path]:
    """Decode a video's frames to JPEG files.

    Without ``fps``, every encoded frame is decoded (LeRobot's passthrough
    recipe). With ``fps``, ffmpeg resamples onto a constant-rate grid — frame
    N of the output sits at media time ``N / fps``, which is exactly what
    ingest stamps as the frame timestamp. ``frames`` stops after that many.
    """
    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video)]
    if frames:
        command += ["-frames:v", str(frames)]
    if fps:
        command += ["-vf", f"fps={fps}", "-q:v", "2", f"{tmp_dir}/%06d.jpg"]
    else:
        command += ["-fps_mode", "passthrough", "-q:v", "2", f"{tmp_dir}/%06d.jpg"]
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 and "fps_mode" in (result.stderr or ""):
        command[command.index("-fps_mode")] = "-vsync"  # pre-5.1 ffmpeg
        result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0:
        raise MediaResolutionError(f"ffmpeg frame extraction failed on '{video.name}': {result.stderr.strip()[:200]}")
    return sorted(Path(tmp_dir).glob("*.jpg"))


def thumbnail_data_url(path: Path, size: int = 64) -> str | None:
    """A small data-URL JPEG thumbnail of an image file (plan previews); None on failure."""
    try:
        import PIL.Image

        with PIL.Image.open(path) as image:
            image.thumbnail((size, size))
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="JPEG")
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:
        return None
