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

A ``.npy`` or a TIFF is an image (IO-141). In a source that also holds other
media, the discovery leaves out the arrays that would change how those import
(IO-143), on the judgment of probes that it makes within the bound of IO-18,
the same at analyze and at ingest.
"""

from __future__ import annotations

import base64
import subprocess
from collections.abc import Callable, Collection
from contextvars import ContextVar
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.value_images import ARRAY_SUFFIXES, ImageFileError, NotAnImageError
from pixano.utils import to_snake_case

from ...errors import MediaResolutionError, SpecValidationError
from ...media import VIDEO_EXTENSIONS, MediaProbes
from ...plan import Finding, PreflightReport, Provenance
from ...spec import ImportSpec


# The images of other formats: an array whose folder holds one of them is left out (IO-143).
_ORDINARY_IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"})
_IMAGE_SUFFIXES = _ORDINARY_IMAGE_SUFFIXES | ARRAY_SUFFIXES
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

# The arrays that the discovery under way leaves out (IO-143): no function of the discovery sees them.
# The discovery tries several sets of them, and its functions are nested: the set is set and reset
# around each try rather than passed down to each of them.
_left_out: ContextVar[frozenset[Path]] = ContextVar("left_out_arrays", default=frozenset())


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
    """Return the file kind (image/video/text) of a path, or None, for a file that the discovery leaves out too."""
    if path in _left_out.get():
        return None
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
    analyze and ingest cannot disagree. A folder that holds images of another
    format leaves out its ``.npy`` and TIFF files (IO-143): a source often keeps
    each frame twice, its values in an array beside a picture of them.
    """
    images = sorted(
        p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".") and classify_media(p) == "image"
    )
    ordinary = [p for p in images if p.suffix.lower() in _ORDINARY_IMAGE_SUFFIXES]
    return ordinary or images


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
    return any(classify_media(p) is not None for p in source_dir.rglob("*") if p.is_file())


def discover_layout(
    source_dir: Path,
    declared_views: dict[str, str] | None,
    report: PreflightReport,
    *,
    folder_frames: bool = False,
    probes: MediaProbes | None = None,
    pixel_value_views: Collection[str] = (),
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

    In a source that also holds other media, the ``.npy`` and TIFF files that
    IO-143 leaves out are left out with a warning. The discovery judges the
    arrays of a folder on the header of the first one that reads, a broken
    file saying nothing of the others, within the bound of ``probes``: the
    default bound of IO-18 when omitted, as resolve_info and ingest have it.
    Analyze gives probes of that same bound (``MediaProbes.for_discovery``),
    whatever its own limits, whose reads count among its probes: the plan,
    its schema and the import then see one layout.
    The discovery judges first the folders of the views named in
    ``pixel_value_views``, those that declare pixel values, then the folders
    of the other declared views, then the others, so that a bound spent on
    folders that are no views leaves no view that declares pixel values
    unjudged (IO-145).
    """
    probes = probes if probes is not None else MediaProbes()
    first = _judging_order(source_dir, declared_views, pixel_value_views)
    trial = _layout_trial(source_dir, declared_views, folder_frames)
    left_out = _arrays_left_out(source_dir, report, probes, trial, judged_first=first)
    token = _left_out.set(left_out)
    try:
        return _discover(source_dir, declared_views, report, folder_frames)
    finally:
        _left_out.reset(token)


def _discover(
    source_dir: Path, declared_views: dict[str, str] | None, report: PreflightReport, folder_frames: bool
) -> MediaLayout:
    """`discover_layout` without the arrays that the discovery under way leaves out."""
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


def _media_path_bytes(path: Path) -> int:
    """Size of one grouped media path: a file's bytes, or a frame folder's summed frames."""
    if path.is_dir():
        return sum(f.stat().st_size for f in frame_folder_files(path))
    return path.stat().st_size


# ---------------------------------------------------------------------------
# The arrays of a source of other media (IO-143)
# ---------------------------------------------------------------------------

# How a layout reads the media: (split, record, view, file or folder of frames).
_Reading = frozenset[tuple[str, str, str, Path]]
# Discovers the layout without the arrays given: how it reads the media, and the errors that it finds.
_LayoutTrial = Callable[[frozenset[Path]], tuple[_Reading, list[Finding]]]
# The rank of a folder of arrays in the order in which the discovery judges them: the lowest first.
_JudgingOrder = Callable[[Path], int]


def split_folder_images(split_dir: Path, report: PreflightReport, probes: MediaProbes) -> list[Path]:
    """The images of a split folder without metadata.jsonl, which a JSONL source imports as media (IO-32).

    Every image under the folder, but the ``.npy`` and TIFF files that IO-143 leaves out, as in a
    folder of media. A ``.npy`` and a TIFF of one name in one folder are an error, as there
    (``duplicate_view_stem``): the import would take them as two records.

    Args:
        split_dir: The split folder.
        report: Where the findings go.
        probes: The probes that judge the arrays of a folder: of the default bound, at analyze
            (``MediaProbes.for_discovery``) as at ingest.

    Returns:
        The images, sorted.
    """
    images = sorted(p for p in split_dir.rglob("*") if p.is_file() and classify_media(p) == "image")
    left_out = _arrays_left_out(split_dir, report, probes, trial=None, media=images)
    kept = [image for image in images if image not in left_out]
    seen: set[tuple[Path, str]] = set()
    for image in kept:
        if image.suffix.lower() not in ARRAY_SUFFIXES:
            continue  # images of other formats keep their records as before
        if (image.parent, image.stem) in seen:
            report.add(
                "duplicate_view_stem",
                Provenance(file=str(image)),
                suggestion=f"'{image.stem}' appears with several extensions among the .npy and TIFF files of "
                f"'{image.parent.name}/'; stems must be unique.",
            )
        seen.add((image.parent, image.stem))
    return kept


def _judging_order(
    source_dir: Path, declared_views: dict[str, str] | None, pixel_value_views: Collection[str]
) -> _JudgingOrder:
    """The order in which the discovery judges the folders of arrays (IO-143, IO-145).

    First the folders of the views that declare pixel values, then those of the other declared views,
    then the others. A folder is a view's when one of the folders of its path below the source names
    the view, as a view folder does, by its name or its name in snake_case.
    """
    declared = frozenset(declared_views or ())
    valued = frozenset(view for view in pixel_value_views if declared_views is None or view in declared)

    def rank(folder: Path) -> int:
        names = {name for part in folder.relative_to(source_dir).parts for name in (part, to_snake_case(part))}
        if names & valued:
            return 0
        return 1 if names & declared else 2

    return rank


def _arrays_left_out(
    root: Path,
    report: PreflightReport,
    probes: MediaProbes,
    trial: _LayoutTrial | None,
    media: list[Path] | None = None,
    judged_first: _JudgingOrder | None = None,
) -> frozenset[Path]:
    """The ``.npy`` and TIFF files that a source of other media leaves out, each with a warning (IO-143).

    An array whose folder holds images of another format is left out. So is the whole folder of the
    others when the first of its arrays whose header reads, within the bound of the probes, is not an
    image (IO-142), or when the layout of the other media, clear without it, is not with it or reads
    them otherwise. A broken array, one that cannot be read or that is cut short, says nothing of the
    others: the folder keeps it, and the import refuses it.

    Args:
        root: The source, or the split folder of a JSONL source.
        report: Where the warnings go.
        probes: The probes that judge the arrays of a folder.
        trial: Tries the layout without some arrays, or None where no layout is found.
        media: The media files under ``root``, every one when omitted.
        judged_first: The order in which the folders are judged, within the bound of the probes; the
            order of their paths when omitted, and within each rank.

    Returns:
        The arrays left out: none when the source holds arrays alone.
    """
    if media is None:
        media = sorted(p for p in root.rglob("*") if p.is_file() and classify_media(p) is not None)
    arrays = frozenset(p for p in media if p.suffix.lower() in ARRAY_SUFFIXES)
    if not arrays or len(arrays) == len(media):
        return frozenset()

    folders_of_images = {p.parent for p in media if p.suffix.lower() in _ORDINARY_IMAGE_SUFFIXES}
    beside_images = sorted(array for array in arrays if array.parent in folders_of_images)
    for array in beside_images:
        report.add(
            "array_beside_images",
            Provenance(file=str(array)),
            severity="warning",
            suggestion=f"'{array.name}' is left out: its folder holds images of another format. Give the .npy "
            "and TIFF files a folder of their own to import them as a view.",
        )

    folders: list[tuple[Path, frozenset[Path]]] = []
    candidates = _array_folders(root, media, sorted(arrays - set(beside_images)))
    if judged_first is not None:
        candidates.sort(key=lambda candidate: judged_first(candidate[0]))  # stable: by path within a rank
    for folder, files in candidates:
        why = _not_images(files, probes)
        if why is not None:
            report.add(
                "arrays_not_images",
                Provenance(file=str(folder)),
                severity="warning",
                suggestion=f"The .npy and TIFF files of '{folder.name}' are left out: they are not images ({why}).",
            )
            continue
        folders.append((folder, files))
    folders.sort(key=lambda kept: kept[0])  # the layout tries them by path, whatever the order of their judgment
    if trial is not None:
        folders = _arrays_keeping_the_layout(arrays, folders, trial, report)
    return arrays - frozenset().union(*(files for _, files in folders))


def _not_images(files: frozenset[Path], probes: MediaProbes) -> NotAnImageError | None:
    """Why the arrays of a folder are not images, judged on the first of them whose header reads (IO-142, IO-143).

    The files are read in the order of their paths, each first read counting a probe, until one reads
    or the bound of the probes is spent. A file that cannot be read, or that is cut short, is broken:
    it says nothing of the others, and the next one is read.

    Returns:
        Why the first file whose header reads is not an image; None when it is one, or when no file
        reads before the bound is spent: the folder is then kept, and the import refuses each broken
        file (IO-142).
    """
    for file in sorted(files):
        if probes.exhausted:
            return None
        try:
            probes.header(file)
        except NotAnImageError as error:
            return error
        except ImageFileError:
            continue  # broken
        return None
    return None


def _arrays_keeping_the_layout(
    arrays: frozenset[Path], folders: list[tuple[Path, frozenset[Path]]], trial: _LayoutTrial, report: PreflightReport
) -> list[tuple[Path, frozenset[Path]]]:
    """The folders of arrays that do not change how the other media import, the others with a warning (IO-143).

    The folders are tried together first, then, when the layout changes with them, one at a time.
    """
    reading, errors = trial(arrays)
    if errors:
        return folders  # the other media do not import without the arrays either

    def changes(kept: list[frozenset[Path]]) -> str | None:
        # A .npy and a TIFF of one name in one folder are an error of their own (duplicate_view_stem), not a
        # change of the layout: the trials keep one of each name.
        by_name: dict[tuple[Path, str], Path] = {}
        for file in sorted(frozenset().union(*kept)):
            by_name.setdefault((file.parent, file.stem), file)
        with_them, errors = trial(arrays - frozenset(by_name.values()))
        if errors:
            return errors[0].suggestion
        return None if reading <= with_them else "some of them would be read otherwise, or not at all"

    if changes([files for _, files in folders]) is None:
        return folders
    kept: list[tuple[Path, frozenset[Path]]] = []
    for folder, files in folders:
        why = changes([taken for _, taken in kept] + [files])
        if why is None:
            kept.append((folder, files))
            continue
        report.add(
            "arrays_change_layout",
            Provenance(file=str(folder)),
            severity="warning",
            suggestion=f"The .npy and TIFF files of '{folder.name}' are left out: they would change how the other "
            f"media import ({why}). Move them, or import them on their own.",
        )
    return kept


def _array_folders(root: Path, media: list[Path], arrays: list[Path]) -> list[tuple[Path, frozenset[Path]]]:
    """Group arrays by the folder that IO-143 leaves out whole.

    That is the highest folder below ``root`` that holds arrays alone, else the folder that holds
    them, with its arrays alone: such as the arrays of a folder that also holds videos.
    """
    holding_others = {folder for p in media if p.suffix.lower() not in ARRAY_SUFFIXES for folder in p.parents}
    folders: dict[Path, set[Path]] = {}
    for array in arrays:
        folder = array.parent
        while folder not in holding_others and folder.parent not in holding_others and folder.parent != root:
            folder = folder.parent
        folders.setdefault(folder, set()).add(array)
    return sorted((folder, frozenset(files)) for folder, files in folders.items())


def _layout_trial(source_dir: Path, declared_views: dict[str, str] | None, folder_frames: bool) -> _LayoutTrial:
    """Try the layout of a folder of media without some of its arrays, with findings of its own (IO-143)."""

    def trial(left_out: frozenset[Path]) -> tuple[_Reading, list[Finding]]:
        report = PreflightReport()
        token = _left_out.set(left_out)
        try:
            layout = _discover(source_dir, declared_views, report, folder_frames)
        finally:
            _left_out.reset(token)
        reading = frozenset(
            (split.name, group.key, view, path)
            for split in layout.splits
            for group in split.records
            for view, path in group.files.items()
        )
        return reading, report.errors

    return trial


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

    subdirs = _subdirs(source_dir)
    split_named = bool(subdirs) and all(d.name.lower() in _SPLIT_DIR_NAMES for d in subdirs)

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
    if view_name in matched:
        # <source>/<view>/ at the root: one 'default' split (mirrors inference).
        per_view = {view_name: _keyed_files(matched[view_name], file_kind, report)}
        return [SplitLayout(name="default", root=source_dir, records=_group_by_key(per_view, report))]
    if subdirs:
        # Legacy layout: every subdir is a split, scanned recursively.
        _warn_root_files(source_dir, report)
        for subdir in subdirs:
            if subdir.name.lower() not in _SPLIT_DIR_NAMES:
                report.add(
                    "subdirs_treated_as_splits",
                    Provenance(file=str(subdir)),
                    severity="warning",
                    suggestion=f"Folder '{subdir.name}' becomes a split because the schema declares the single "
                    f"view '{view_name}' and no folder matches it; use split names (train/val/test) or a "
                    f"'{view_name}/' folder if this is not intended.",
                )
        return [_flat_split(d.name, d, view_name, file_kind, report) for d in subdirs]
    return [_flat_split("default", source_dir, view_name, file_kind, report)]


def _match_view_dirs(root: Path, view_kinds: dict[str, str], report: PreflightReport) -> dict[str, Path] | None:
    """Resolve declared view names to subfolders (exact or snake_cased folder names).

    A declared name claimed by more than one folder (e.g. ``Left Cam/`` and
    ``left_cam/`` both snake-casing to ``left_cam``) is reported as an error
    and returns ``None`` — never a silent first-match pick.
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
            folders = ", ".join(f"'{d.name}'" for d in sorted(candidates))
            report.add(
                "view_name_collision",
                Provenance(file=str(root)),
                suggestion=f"Folders {folders} all match declared view '{name}'; rename or remove the extras.",
            )
            collided = True
            continue
        if candidates:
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
    files = _scan_files(split_root, file_kind)
    _report_duplicate_stems(files, split_root, report)
    records = [
        RecordGroup(key=f.stem, ordinal=ordinal, files={view_name: f}) for ordinal, f in enumerate(files, start=1)
    ]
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
    direct = sorted(p for p in split_root.iterdir() if p.is_file() and classify_media(p) is not None)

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
        files = sorted(p for p in view_dir.rglob("*") if p.is_file() and classify_media(p) is not None)
        kind = _sole_kind(files, view_dir, report)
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
        _report_duplicate_frames(per_view, report)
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
    files = _split_media_files(split_root)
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


def _report_duplicate_frames(per_view: dict[str, dict[str, Path]], report: PreflightReport) -> None:
    """A ``.npy`` and a TIFF of one name in a folder of frames would make one frame twice (IO-143)."""
    for folders in per_view.values():
        for folder in folders.values():
            seen: set[str] = set()
            for frame in frame_folder_files(folder):
                if frame.suffix.lower() not in ARRAY_SUFFIXES:
                    continue  # a folder of frames of other formats keeps its frames as before
                if frame.stem in seen:
                    report.add(
                        "duplicate_view_stem",
                        Provenance(file=str(frame)),
                        suggestion=f"'{frame.stem}' appears with several extensions among the frames of "
                        f"'{folder.name}/'; stems must be unique.",
                    )
                seen.add(frame.stem)


def _split_media_files(split_root: Path) -> list[Path]:
    """Every media file under the split root, skipping dot segments (mirrors the client preflight)."""
    return sorted(
        p
        for p in split_root.rglob("*")
        if p.is_file()
        and classify_media(p) is not None
        and not any(part.startswith(".") for part in p.relative_to(split_root).parts)
    )


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _subdirs(directory: Path) -> list[Path]:
    return sorted(p for p in directory.iterdir() if p.is_dir() and not p.name.startswith("."))


def _has_media(directory: Path) -> bool:
    return any(classify_media(p) is not None for p in directory.rglob("*") if p.is_file())


def _scan_files(root: Path, file_kind: str) -> list[Path]:
    return sorted(p for p in root.rglob("*") if p.is_file() and classify_media(p) == file_kind)


def _keyed_files(view_dir: Path, file_kind: str, report: PreflightReport) -> dict[str, Path]:
    """View files keyed by their relative path without suffix (the stem-match key)."""
    keyed: dict[str, Path] = {}
    for f in _scan_files(view_dir, file_kind):
        key = f.relative_to(view_dir).with_suffix("").as_posix()
        if key in keyed:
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
    """Stem-match files across views: one record per key, missing views warned."""
    if len(per_view) == 1:
        (view_name, keyed) = next(iter(per_view.items()))
        return [
            RecordGroup(key=key, ordinal=ordinal, files={view_name: keyed[key]})
            for ordinal, key in enumerate(sorted(keyed), start=1)
        ]
    all_keys = sorted({key for keyed in per_view.values() for key in keyed})
    records = []
    for ordinal, key in enumerate(all_keys, start=1):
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


def _warn_root_files(source_dir: Path, report: PreflightReport) -> None:
    for f in sorted(source_dir.iterdir()):
        if f.is_file() and classify_media(f) is not None:
            report.add(
                "files_outside_splits",
                Provenance(file=str(f)),
                severity="warning",
                suggestion="Media files at the source root are ignored when the source has split folders.",
            )


# ---------------------------------------------------------------------------
# Media helpers for analyze/ingest
# ---------------------------------------------------------------------------


def decode_video_frames(video: Path, tmp_dir: str, fps: float | None = None) -> list[Path]:
    """Decode a video's frames to JPEG files.

    Without ``fps``, every encoded frame is decoded (LeRobot's passthrough
    recipe). With ``fps``, ffmpeg resamples onto a constant-rate grid — frame
    N of the output sits at media time ``N / fps``, which is exactly what
    ingest stamps as the frame timestamp.
    """
    command = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(video)]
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


def thumbnail_data_url(path: Path, size: int = 64, pixel_values: PixelValueSpec | None = None) -> str | None:
    """A small data-URL JPEG thumbnail of an image file (plan previews); None on failure.

    A value image is painted in gray on the default display range of its view, else on its automatic
    range, the view's pixel values applying only to a file of the declared type (DATA-61, DATA-63,
    DATA-64). An ordinary image is reduced as it is.

    Args:
        path: The image file.
        size: The side of the square the thumbnail fits in.
        pixel_values: The pixel values of the file's view, None when it declares none.
    """
    try:
        import PIL.Image

        from pixano.datasets.value_ranges import gray_picture

        picture = gray_picture(path, pixel_values)
        with PIL.Image.open(path) if picture is None else picture as image:
            image.thumbnail((size, size))
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="JPEG")
        return "data:image/jpeg;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
    except Exception:
        return None
