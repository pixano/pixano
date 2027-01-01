# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Media resolution and probing under the two storage modes (spec §6).

- ``embed`` (default): local paths are read once into ``raw_bytes``; nothing
  is copied or managed on the server side.
- ``uri``: rows store the URI verbatim (``http(s)://`` fully supported;
  ``s3://`` accepted — browser viewing needs user-side serving). Bare local
  paths are a validation error in uri mode: they are not fetchable by a
  browser; the error points at embed mode.

``probe_video`` shells out to the ``ffprobe`` binary (JSON output) — no
Python ffmpeg dependency — and caches per distinct file so shared media
(e.g. LeRobot shards) is probed once, not per row.

Images are probed from their header (`pixano.datasets.value_images`): an import
reads the type and the size of a value image that it embeds, and refuses one
that differs from its view or from its source (IO-145). `MediaProbes` keeps the
probes of one analysis within the bound of IO-18, in the order of IO-145.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Iterable
from urllib.parse import urlsplit

from pixano.datasets.pixel_values import PixelValueSpec
from pixano.datasets.value_images import (
    VALUE_IMAGE_SUFFIXES,
    ImageFileError,
    ImageHeader,
    read_header,
    with_data_checked,
)

from .errors import MediaResolutionError
from .plan import AnalyzeLimits, PreflightReport, Provenance
from .spec import MediaPolicy


_REMOTE_SCHEMES = ("http://", "https://", "s3://")

#: How many media analyze probes, unless its limits say otherwise (IO-18). The discovery of a folder
#: of media judges its arrays within it, at analyze and again at ingest (IO-143).
DEFAULT_MAX_MEDIA_PROBES = AnalyzeLimits().max_media_probes


@dataclass(frozen=True)
class VideoProbe:
    """Technical metadata of a video file."""

    width: int
    height: int
    fps: float
    num_frames: int
    duration: float
    codec: str
    format: str

    def open_window(self, from_timestamp: float, fps: float) -> tuple[float, float, int]:
        """The end, duration and frame count of a window from `from_timestamp` to the end of the media.

        Args:
            from_timestamp: Window start inside the media, in seconds.
            fps: Frame rate to count the window's frames at, when it starts after the media does.

        Returns:
            The window's end (the media's duration), its duration and its number of frames.
        """
        if from_timestamp <= 0:
            return self.duration, self.duration, self.num_frames
        duration = max(self.duration - from_timestamp, 0.0)
        return self.duration, duration, int(round(duration * fps))


@dataclass(frozen=True)
class ResolvedMedia:
    """Constructor payload for a View row: exactly one of uri / raw_bytes is set."""

    uri: str = ""
    raw_bytes: bytes = b""


def ffmpeg_available() -> bool:
    """True when the ffmpeg binary is on PATH (frame extraction, clip embedding)."""
    return shutil.which("ffmpeg") is not None


def ffprobe_available() -> bool:
    """Whether the ffprobe binary is on PATH."""
    return shutil.which("ffprobe") is not None


_probe_cache: dict[tuple[str, float, int], VideoProbe] = {}


def probe_video(path: Path) -> VideoProbe:
    """Probe a video file with ffprobe, cached per (path, mtime, size)."""
    try:
        stat = path.stat()
    except OSError:
        raise MediaResolutionError(f"Video file not found: {path}") from None
    cache_key = (str(path.resolve()), stat.st_mtime, stat.st_size)
    cached = _probe_cache.get(cache_key)
    if cached is not None:
        return cached

    if not ffprobe_available():
        raise MediaResolutionError(
            "ffprobe is required to probe video metadata but was not found on PATH. Install ffmpeg."
        )
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise MediaResolutionError(f"ffprobe failed on {path}: {result.stderr.strip()[:200]}")

    try:
        payload = json.loads(result.stdout)
        stream = next(s for s in payload["streams"] if s.get("codec_type") == "video")
        numerator, _, denominator = stream["r_frame_rate"].partition("/")
        fps = float(numerator) / float(denominator or 1)
        duration = float(stream.get("duration") or payload["format"]["duration"])
        num_frames = int(stream.get("nb_frames") or round(duration * fps))
        probe = VideoProbe(
            width=int(stream["width"]),
            height=int(stream["height"]),
            fps=fps,
            num_frames=num_frames,
            duration=duration,
            codec=str(stream.get("codec_name", "")),
            format=path.suffix.removeprefix("."),
        )
    except (KeyError, StopIteration, ValueError, ZeroDivisionError) as exc:
        raise MediaResolutionError(f"Could not parse ffprobe output for {path}: {exc}") from None

    _probe_cache[cache_key] = probe
    return probe


def probe_image(path: Path) -> tuple[int, int, str]:
    """Return (width, height, format) of an image file, a `.npy` and a TIFF of any type included (IO-141).

    The height of a `.npy` is its number of rows, and its width its number of columns (DATA-59).
    """
    try:
        header = read_header(path)
    except ImageFileError as exc:
        raise MediaResolutionError(f"Could not probe image {path}: {exc}") from None
    return header.width, header.height, header.format


def value_image_differences(
    header: ImageHeader,
    declared: PixelValueSpec | None,
    width: int | None,
    height: int | None,
    *,
    adding: bool = False,
) -> list[tuple[str, str, str]]:
    """Say how a value image differs from the type that its view declares and the size that its source gives.

    A width or a height that the source gives alone is compared alone; an unknown one (None, or 0) is
    not compared (DATA-64).

    Args:
        header: The header of the value image.
        declared: The pixel values of its view, None when it declares none.
        width: The width that its source gives.
        height: The height that its source gives.
        adding: Whether the import adds to a dataset. Its views keep their pixel values (DATA-62, IO-126),
            so the only advice for another type is to save the file as the declared one.

    Returns:
        The code of each difference, with what differs, such as `is 40 × 30, and its source gives 7 × 9`
        or `is 40 × 30, and its source gives a width of 7`, and how to save the file or what to give so
        that the import takes it, as the model server says it of the type (`_check_value_image`), such as
        `save it as uint16 numbers, or declare float32`; in an import that adds to a dataset, `save it as
        uint16 numbers, since a dataset keeps the pixel values of its views`.
    """
    differences = []
    if declared is not None and header.dtype_name != declared.dtype:
        differences.append(
            (
                "pixel_type_mismatch",
                f"holds {header.dtype_name} numbers, and its view declares {declared.dtype}",
                (
                    f"save it as {declared.dtype} numbers, since a dataset keeps the pixel values of its views"
                    if adding
                    else f"save it as {declared.dtype} numbers, or declare {header.dtype_name}"
                ),
            )
        )
    size = f"is {header.width} × {header.height}, and its source gives"
    resize = "save it at the size that its source gives, or give the file's size in its source"
    if width and height:
        if (header.width, header.height) != (width, height):
            differences.append(("image_size_mismatch", f"{size} {width} × {height}", resize))
    elif width and header.width != width:
        differences.append(("image_size_mismatch", f"{size} a width of {width}", resize))
    elif height and header.height != height:
        differences.append(("image_size_mismatch", f"{size} a height of {height}", resize))
    return differences


def reads_and_checks(path: str | Path, declared: PixelValueSpec | None, width: int | None, height: int | None) -> bool:
    """Whether an import reads and checks an image that it embeds (IO-142, IO-145): its ingest reads it.

    That is every `.npy`, every image of a view that declares pixel values, and every image whose
    source gives no width or no height (None): the import reads its size from the file. Another one
    keeps the size that its source gives, unread, as before value images.

    Args:
        path: The file, or its name.
        declared: The pixel values of its view, None when it declares none.
        width: The width that its source gives, None when it gives none.
        height: The height that its source gives, None when it gives none.
    """
    return declared is not None or Path(path).suffix.lower() == ".npy" or width is None or height is None


def read_embedded_image(
    source: Path | bytes,
    name: str,
    *,
    declared: PixelValueSpec | None,
    width: int | None = None,
    height: int | None = None,
    provenance: Provenance | None = None,
    adding: bool = False,
) -> ImageHeader:
    """Read the header of an image that an import embeds, and refuse it as IO-142 and IO-145 say.

    Of a value image, it reads the data too, where its header says nothing of it: the image data of a
    PNG must give the rows that its header says (`with_data_checked`).

    Args:
        source: The file, or its bytes.
        name: The file's name, as the source gives it.
        declared: The pixel values of its view, None when it declares none.
        width: The width that the source gives, if it gives one.
        height: The height that the source gives, if it gives one.
        provenance: Where the source names the file.
        adding: Whether the import adds to a dataset, whose views keep their pixel values
            (`value_image_differences`).

    Returns:
        The header.

    Raises:
        MediaResolutionError: The file is not an image, or is a `.npy` that does not hold one real number
            per pixel, or is a value image of another type than the declared one, or of another size
            than the given one, or that nothing decodes, such as a PNG whose image data ends or breaks
            before its rows. The message names the file and what differs, or why, and how to save it.
    """
    try:
        header = read_header(source, name)
    except ImageFileError as error:
        raise MediaResolutionError(str(error), provenance) from None
    if header.is_value_image(declared.dtype if declared is not None else None):
        differences = value_image_differences(header, declared, width, height, adding=adding)
        if differences:
            what = " and ".join(text for _, text, _ in differences)
            advice = "; ".join(advice for _, _, advice in differences)
            raise MediaResolutionError(f"'{name}' {what}: {advice}.", provenance)
        # Of a value image alone: the data of a PNG is inflated to be checked, and an ordinary image is shown as it is.
        header = with_data_checked(source, header)
        if header.undecodable:
            raise MediaResolutionError(f"'{name}' {header.undecodable}.", provenance)
    return header


def probe_embedded_image(
    probes: MediaProbes,
    path: Path,
    name: str,
    *,
    view: str,
    declared: PixelValueSpec | None,
    report: PreflightReport,
    provenance: Provenance,
    width: int | None = None,
    height: int | None = None,
    read_ordinary: bool = False,
    adding: bool = False,
) -> None:
    """Probe at analyze an image that the import embeds, as the import will read it (IO-142, IO-145).

    It reads the header of a file that may be a value image, or of any image of a view that declares
    pixel values. Of a file that the import reads and checks (`reads_and_checks`), it makes an error
    finding of what the import would refuse, so that whether a source imports does not depend on
    which of its files analyze probes: the data of such a value image is read as the ingest reads it
    (`read_embedded_image`). It warns of an ordinary image in a view that declares pixel values, and
    of a value image in a view that declares none. Another image of a view that declares none is
    only counted, as before.

    Args:
        probes: The probes of the analysis.
        path: The file, which exists.
        name: The file's name, as the source gives it.
        view: The logical name of its view.
        declared: The pixel values of its view, None when it declares none.
        report: The report of the analysis.
        provenance: Where the source names the file.
        width: The width that the source gives, None when it gives none.
        height: The height that the source gives, None when it gives none.
        read_ordinary: Read the header of any image, to see that it opens.
        adding: Whether the import adds to a dataset, whose views keep their pixel values
            (`value_image_differences`).
    """
    if declared is None and not read_ordinary and path.suffix.lower() not in VALUE_IMAGE_SUFFIXES:
        probes.spend()
        return
    checked = reads_and_checks(path, declared, width, height)
    try:
        header = probes.header(path, name)
    except ImageFileError as error:
        if not checked:
            return  # the import keeps it unread, at the size that its source gives
        if path.suffix.lower() == ".npy":
            report.add("array_not_an_image", provenance, suggestion=f"{error}: the import refuses it.")
        else:
            report.add("unreadable_image", provenance, suggestion=f"{error}; re-encode it or remove it.")
        return
    if not header.is_value_image(declared.dtype if declared is not None else None):
        if declared is not None:
            report.add(
                "ordinary_image_in_value_view",
                provenance,
                severity="warning",
                suggestion=f"'{name}' is an ordinary image in view '{view}', which declares pixel values: it "
                "imports, and shows as it is, without them.",
            )
        return
    if declared is None:
        report.add(
            "undeclared_value_image",
            provenance,
            severity="warning",
            suggestion=f"'{name}' holds one {header.dtype_name} number per pixel, in view '{view}', which declares "
            "no pixel values: declare them with the view's pixel_values, else each image is shown on a range "
            "computed from its own values.",
        )
    if not checked:
        return
    for code, difference, advice in value_image_differences(header, declared, width, height, adding=adding):
        advice = advice[0].upper() + advice[1:]
        report.add(code, provenance, suggestion=f"'{name}' {difference}: the import refuses it. {advice}.")
    header = with_data_checked(path, header)
    if header.undecodable:
        # The import refuses it as `read_embedded_image` does: its pixels never show (DATA-61).
        report.add("unreadable_image", provenance, suggestion=f"'{name}' {header.undecodable}.")


def warn_of_a_remote_array(
    uri: str,
    view: str,
    declared: PixelValueSpec | None,
    report: PreflightReport,
    provenance: Provenance,
    *,
    pattern: bool = False,
) -> None:
    """Warn of a `.npy` that stays at its URI in a view that declares no pixel values (IO-145, IO-146).

    Nothing then says the type of its numbers before somebody opens it. The warning is no probe: it
    comes as the source is read, whatever the bound of IO-18.

    Args:
        uri: The URI of the file; with `pattern`, a frame pattern, whose frames stay at their URIs.
        view: The logical name of its view.
        declared: The pixel values of its view, None when it declares none.
        report: The report of the analysis.
        provenance: Where the source names the file, or the pattern.
        pattern: Whether `uri` is a frame pattern, which names `.npy` files when its own suffix is `.npy`.
    """
    if declared is not None or not names_npy_files(uri, pattern=pattern):
        return
    if pattern:
        suggestion = (
            f"The frames that '{uri}' matches stay at their URIs in view '{view}', which declares no pixel values: "
            "the type of their numbers is known only once they are opened. Declare them with the view's pixel_values."
        )
    else:
        suggestion = (
            f"'{uri}' stays at its URI in view '{view}', which declares no pixel values: the type of its numbers is "
            "known only once it is opened. Declare them with the view's pixel_values."
        )
    report.add("undeclared_remote_array", provenance, severity="warning", suggestion=suggestion)


def names_npy_files(value: str, *, pattern: bool = False) -> bool:
    """Whether a URI, or a frame pattern, names `.npy` files, by its suffix, whatever its case.

    A pattern is no URI: a `?` in it matches one character, and does not start a query. A pattern whose
    suffix is not `.npy`, such as `frames/*`, may match `.npy` files too: only its matches say so.

    Args:
        value: The URI, or the pattern.
        pattern: Whether `value` is a frame pattern.

    Returns:
        Whether its suffix is `.npy`.
    """
    return PurePosixPath(value if pattern else urlsplit(value).path).suffix.lower() == ".npy"


class MediaProbes:
    """The media probes of one analysis, within the bound of IO-18, in the order of IO-145.

    Analyze queues a probe of each media file as it reads the source, and makes them once it has read
    it: first one embedded image of each view, those of the views that declare pixel values before
    the others, then the others in the order it read them, until it has made `limit` probes. It names
    in a warning the views it left without a probe: the import checks their files.

    A probe that reads the header of an image reads it once. The discovery of a folder of media judges
    its arrays on probes of its own, of the default bound, at analyze (`for_discovery`) as at ingest,
    so that both leave out the same arrays (IO-143). At analyze, the headers that it reads count among
    the probes of the analysis, and the probe of the first image of a view whose header it read is
    made even once the bound is spent: it costs no probe, and the view is not named.
    """

    def __init__(self, limit: int = DEFAULT_MAX_MEDIA_PROBES):
        """Initialize the probes of one analysis.

        Args:
            limit: How many probes it makes at most (IO-18).
        """
        self.limit = limit
        self.spent = 0
        self._headers: dict[Path, ImageHeader | ImageFileError] = {}
        self._first_images: dict[str, tuple[Path | None, Callable[[], None]]] = {}
        self._queue: list[Callable[[], None]] = []
        self._counts_in: MediaProbes | None = None

    def for_discovery(self) -> MediaProbes:
        """The probes on which the discovery of a folder of media judges its arrays at analyze (IO-143).

        They have the default bound, whatever these have: the discovery judges the arrays that it judges
        at ingest, and for the schema of the plan. They read the headers that these read, and each one
        that they read counts among these probes too.
        """
        probes = MediaProbes()
        probes._headers = self._headers
        probes._counts_in = self
        return probes

    @property
    def exhausted(self) -> bool:
        """Whether no probe is left."""
        return self.spent >= self.limit

    def spend(self) -> None:
        """Count a probe that reads no image header: of a text, of a video, of a file that may be missing."""
        self.spent += 1
        if self._counts_in is not None:
            self._counts_in.spend()

    def header(self, path: Path, name: str | None = None) -> ImageHeader:
        """Read the header of an image file: the first read of a file counts a probe.

        Raises:
            NotAnImageError: The file is an array that reads well, and not one real number per pixel.
            ImageFileError: The file cannot be read, or is not an image.
        """
        known = self._headers.get(path)
        if known is None:
            self.spend()
            try:
                known = read_header(path, name)
            except ImageFileError as error:
                known = error
            self._headers[path] = known
        if isinstance(known, ImageFileError):
            raise known
        return known

    def has_read(self, path: Path | None) -> bool:
        """Whether the header of a file is read already, so that a probe that reads it costs no probe."""
        return path is not None and path in self._headers

    def wants(self, view: str | None = None) -> bool:
        """Whether a probe queued now would be kept: the first image of `view`, or a probe within the bound."""
        return len(self._queue) < self.limit or (view is not None and view not in self._first_images)

    def image(self, view: str, probe: Callable[[], None], path: Path | None = None) -> None:
        """Queue the probe of an image that the import embeds in `view`, in the order the source holds them.

        Args:
            view: The logical name of its view.
            probe: The probe.
            path: The file whose header the probe reads, when it is known before the probe runs.
        """
        self._first_images.setdefault(view, (path, probe))
        self.other(probe)

    def other(self, probe: Callable[[], None]) -> None:
        """Queue the probe of another media file, in the order the source holds them."""
        if len(self._queue) < self.limit:
            self._queue.append(probe)

    def run(self, pixel_values: Mapping[str, PixelValueSpec], report: PreflightReport, provenance: Provenance) -> None:
        """Make the queued probes, within the bound, and name the views left without one (IO-145).

        The first image of a view whose header is read already is probed even once the bound is spent.

        Args:
            pixel_values: The pixel values of the views, by logical name.
            report: The report of the analysis.
            provenance: The source, which the warning names.
        """
        # A stable sort: the views of each group keep the order in which the source names them.
        first_images = sorted(self._first_images.items(), key=lambda item: item[0] not in pixel_values)
        made: set[int] = set()
        unprobed: list[str] = []
        for view, (path, probe) in first_images:
            if self.exhausted and not self.has_read(path):
                unprobed.append(view)
                continue
            probe()
            made.add(id(probe))
        for probe in self._queue:
            if self.exhausted:
                break
            if id(probe) not in made:
                probe()
        if unprobed:
            report.add(
                "views_not_probed",
                provenance,
                severity="warning",
                suggestion=f"Analyze probed no image of the views {', '.join(repr(view) for view in unprobed)}: it "
                f"makes at most {self.limit} probes. The import checks their files.",
            )


def probe_videos(paths: Iterable[Path], max_workers: int = 4) -> dict[Path, VideoProbe]:
    """Probe several videos concurrently (cache-aware)."""
    unique_paths = list(dict.fromkeys(paths))
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        probes = list(pool.map(probe_video, unique_paths))
    return dict(zip(unique_paths, probes))


class MediaResolver:
    """Resolve metadata media values into View constructor payloads under a policy.

    Relative paths resolve against the metadata file's directory only
    (``base_dir``) — the dual-root leniency of the v1 folder import is gone.
    """

    def __init__(self, policy: MediaPolicy, base_dir: Path | None = None):
        """Initialize with the media policy and the metadata file's directory."""
        self.policy = policy
        self.base_dir = base_dir

    def resolve(self, value: str, provenance: Provenance | None = None) -> ResolvedMedia:
        """Resolve one media value per the active mode (spec §6)."""
        is_remote = value.startswith(_REMOTE_SCHEMES)

        if self.policy.mode == "embed":
            if is_remote:
                # Remote URIs pass through verbatim: mixed datasets (embedded local
                # media + datalake URIs) are legal and stamped "mixed" (spec §6).
                return ResolvedMedia(uri=value)
            path = self._local_path(value, provenance)
            return ResolvedMedia(raw_bytes=path.read_bytes())

        # uri mode
        if is_remote:
            return ResolvedMedia(uri=value)
        if self.policy.uri_prefix:
            return ResolvedMedia(uri=f"{self.policy.uri_prefix.rstrip('/')}/{value.lstrip('/')}")
        raise MediaResolutionError(
            f"'{value}' is a local path, which browsers cannot fetch in media mode 'uri'. "
            "Use media mode 'embed' for local files, or provide uri_prefix / http(s) URIs.",
            provenance,
        )

    def local_path(self, value: str, provenance: Provenance | None = None) -> Path:
        """Resolve a local media path against base_dir (embed-mode file access, probing)."""
        return self._local_path(value, provenance)

    def _local_path(self, value: str, provenance: Provenance | None) -> Path:
        path = Path(value)
        if not path.is_absolute() and self.base_dir is not None:
            path = self.base_dir / path
        if not path.is_file():
            raise MediaResolutionError(f"Media file not found: {path}", provenance)
        return path


# Video container extensions accepted by the importers (relocated from the v1
# folder builders ahead of their deletion).
VIDEO_EXTENSIONS = [
    ".mp4",
    ".avi",
    ".mov",
    ".mkv",
    ".webm",
    ".flv",
    ".vob",
]
