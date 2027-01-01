# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

from pathlib import Path
from typing import Self

import shortuuid
from pydantic import model_validator

from pixano.utils import issubclass_strict

from .view import View


class Video(View):
    """Video view.

    A `Video` row addresses a time window inside the media it references:
    `[from_timestamp, to_timestamp)` in seconds. Whole files are the
    degenerate window (`from_timestamp=0.0`, `to_timestamp` the media's
    duration). `num_frames` and `duration` describe the window, not the
    underlying file. Frame addressing inside the window is
    `media_ts = from_timestamp + frame_index / fps`.

    The end is always stored as a time (DATA-13): a window left open gets
    `from_timestamp + duration`, and stays `None` only while its duration is
    unknown, as for a media referenced by URI and never probed. A negative end,
    the end-of-media marker of older datasets and imports, is read as an open
    window.

    Attributes:
        num_frames: The number of frames in the video window.
        fps: The frames per second of the video.
        width: The video width.
        height: The video height.
        format: The video format.
        duration: The video window duration.
        from_timestamp: Window start inside the media, in seconds.
        to_timestamp: Window end inside the media, in seconds, or None while the duration is unknown.
        codec: The codec of the video, such as "h264". None while nobody read it.
        keyframe_distance: The largest number of images from one keyframe to the next, or to the last image of the
            window (DATA-81). None while nobody read it.
        timestamps_ns: The time of each image, in nanoseconds from the start of the window (DATA-76). None when
            number / `fps` gives the times.
        clock_domain: The clock of `timestamps_ns` (DATA-11).
        playback_bytes: The playback copy of an embedded video that is slow to seek (DATA-82). None without one.
    """

    num_frames: int
    fps: float
    width: int
    height: int
    format: str
    duration: float
    from_timestamp: float = 0.0
    to_timestamp: float | None = None
    codec: str | None = None
    keyframe_distance: int | None = None
    timestamps_ns: list[int] | None = None
    clock_domain: str = "episode_relative"
    playback_bytes: bytes | None = None

    @model_validator(mode="after")
    def _resolve_window_end(self) -> Self:
        if self.to_timestamp is not None and self.to_timestamp < 0:
            self.to_timestamp = None
        if self.to_timestamp is None and self.duration > 0:
            self.to_timestamp = self.from_timestamp + self.duration
        return self


def is_video(cls: type, strict: bool = False) -> bool:
    """Check if the given class is a `Video` or a subclass of `Video`."""
    return issubclass_strict(cls, Video, strict)


def create_video(
    uri: Path,
    id: str = "",
    record_id: str = "",
    logical_name: str = "",
    num_frames: int | None = None,
    fps: float | None = None,
    width: int | None = None,
    height: int | None = None,
    format: str | None = None,
    duration: float | None = None,
    from_timestamp: float = 0.0,
    to_timestamp: float | None = None,
    preview: bytes = b"",
    preview_format: str = "",
) -> Video:
    """Create a `Video` instance.

    Args:
        uri: The video URI (absolute path or remote URI).
        id: Video ID.
        record_id: Record ID.
        logical_name: Logical view name (e.g. "front_camera").
        num_frames: The number of frames in the video. If None, the number of frames is
            extracted from the video file.
        fps: The frames per second of the video. If None, the fps is extracted from the video
            file.
        width: The video width. If None, the width is extracted from the video file.
        height: The video height. If None, the height is extracted from the video file.
        format: The video format. If None, the format is extracted from the video file.
        duration: The duration of the window. If None, it is extracted from the video file.
        from_timestamp: Window start inside the media, in seconds.
        to_timestamp: Window end inside the media, in seconds. None leaves the window open: it ends
            with the media when the video file is probed, and `from_timestamp + duration` otherwise.
        preview: Thumbnail/preview bytes.
        preview_format: Preview format (e.g. "jpeg", "png").

    Returns:
        The created `Video` instance.
    """
    none_conditions = [
        num_frames is None,
        fps is None,
        width is None,
        height is None,
        format is None,
        duration is None,
    ]
    not_none_conditions = [
        num_frames is not None,
        fps is not None,
        width is not None,
        height is not None,
        format is not None,
        duration is not None,
    ]
    if not all(none_conditions) and not all(not_none_conditions):
        raise ValueError(
            "All or none of the following arguments must be provided: width, height, format, num_frames, fps, duration"
        )
    uri = Path(uri)
    if id is None:
        id = shortuuid.uuid()
    if width is None:
        # Lazy import: pixano.datasets imports pixano.schemas at package init,
        # so a module-level import here would be circular.
        from pixano.datasets.io.media import probe_video

        probe = probe_video(uri)
        fps = probe.fps
        width = probe.width
        height = probe.height
        format = probe.format
        if to_timestamp is None or to_timestamp < 0:
            to_timestamp, duration, num_frames = probe.open_window(from_timestamp, fps)
        else:
            duration = max(to_timestamp - from_timestamp, 0.0)
            num_frames = int(round(duration * fps))
    return Video(
        id=id,
        record_id=record_id,
        logical_name=logical_name,
        uri=uri.as_posix(),
        num_frames=num_frames,
        fps=fps,
        width=width,
        height=height,
        format=format,
        duration=duration,
        from_timestamp=from_timestamp,
        to_timestamp=to_timestamp,
        preview=preview,
        preview_format=preview_format,
    )
