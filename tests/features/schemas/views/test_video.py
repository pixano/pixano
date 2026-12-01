# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import pytest

from pixano.datasets.io import ffprobe_available
from pixano.features import Video, create_video, is_video
from tests.assets.sample_data.metadata import VIDEO_MP4_ASSET_URL, VIDEO_MP4_METADATA
from tests.features.utils import make_tests_is_sublass_strict


def test_is_video():
    make_tests_is_sublass_strict(is_video, Video)


def test_create_video():
    # Test 1: read url and default references
    video: Video = create_video(
        uri=VIDEO_MP4_ASSET_URL,
        width=VIDEO_MP4_METADATA["width"],
        height=VIDEO_MP4_METADATA["height"],
        format=VIDEO_MP4_METADATA["format"],
        num_frames=VIDEO_MP4_METADATA["num_frames"],
        fps=VIDEO_MP4_METADATA["fps"],
        duration=VIDEO_MP4_METADATA["duration"],
    )
    assert video.model_dump(exclude={"created_at", "updated_at"}) == Video(
        uri=str(VIDEO_MP4_ASSET_URL.as_posix()),
        width=320,
        height=240,
        format="mp4",
        num_frames=VIDEO_MP4_METADATA["num_frames"],
        fps=VIDEO_MP4_METADATA["fps"],
        duration=VIDEO_MP4_METADATA["duration"],
        id="",
        record_id="",
    ).model_dump(exclude={"created_at", "updated_at"})

    # Test 2: read url with custom id and custom references
    video = create_video(
        uri=VIDEO_MP4_ASSET_URL,
        id="id",
        record_id="record_id",
        logical_name="video",
        width=VIDEO_MP4_METADATA["width"],
        height=VIDEO_MP4_METADATA["height"],
        format=VIDEO_MP4_METADATA["format"],
        num_frames=VIDEO_MP4_METADATA["num_frames"],
        fps=VIDEO_MP4_METADATA["fps"],
        duration=VIDEO_MP4_METADATA["duration"],
    )
    assert video.model_dump(exclude={"created_at", "updated_at"}) == Video(
        uri=str(VIDEO_MP4_ASSET_URL.as_posix()),
        width=VIDEO_MP4_METADATA["width"],
        height=VIDEO_MP4_METADATA["height"],
        format=VIDEO_MP4_METADATA["format"],
        num_frames=VIDEO_MP4_METADATA["num_frames"],
        fps=VIDEO_MP4_METADATA["fps"],
        duration=VIDEO_MP4_METADATA["duration"],
        id="id",
        record_id="record_id",
        logical_name="video",
    ).model_dump(exclude={"created_at", "updated_at"})

    # Test 3: no read
    video = create_video(
        uri=VIDEO_MP4_ASSET_URL,
        width=100,
        height=100,
        format="avi",
        num_frames=100,
        fps=30,
        duration=3.33,
    )
    assert video.model_dump(exclude={"created_at", "updated_at"}) == Video(
        uri=str(VIDEO_MP4_ASSET_URL.as_posix()),
        width=100,
        height=100,
        format="avi",
        num_frames=100,
        fps=30,
        duration=3.33,
        id="",
        record_id="",
    ).model_dump(exclude={"created_at", "updated_at"})


class TestWindowEnd:
    """The end of a window is a time, or None while it is unknown: never the -1 marker (DATA-13)."""

    @staticmethod
    def _video(**window) -> Video:
        return Video(num_frames=10, fps=25.0, width=4, height=4, format="mp4", **window)

    def test_an_open_window_ends_after_its_duration(self):
        assert self._video(duration=0.4).to_timestamp == pytest.approx(0.4)
        assert self._video(duration=0.4, from_timestamp=2.0).to_timestamp == pytest.approx(2.4)

    def test_an_open_window_of_unknown_duration_has_no_end(self):
        assert self._video(duration=0.0).to_timestamp is None

    def test_the_legacy_marker_reads_as_an_open_window(self):
        assert self._video(duration=0.4, to_timestamp=-1.0).to_timestamp == pytest.approx(0.4)
        assert self._video(duration=0.0, to_timestamp=-1.0).to_timestamp is None

    def test_an_explicit_end_is_kept(self):
        assert self._video(duration=0.2, from_timestamp=1.0, to_timestamp=1.2).to_timestamp == 1.2


@pytest.mark.skipif(not ffprobe_available(), reason="ffprobe not on PATH")
class TestCreateVideoWindow:
    def test_a_probed_file_ends_with_the_media(self):
        video = create_video(uri=VIDEO_MP4_ASSET_URL)
        assert video.to_timestamp == pytest.approx(video.duration)
        assert video.num_frames == VIDEO_MP4_METADATA["num_frames"]

    def test_an_open_window_after_the_start_describes_the_window(self):
        whole = create_video(uri=VIDEO_MP4_ASSET_URL)
        video = create_video(uri=VIDEO_MP4_ASSET_URL, from_timestamp=2.0)
        assert video.to_timestamp == pytest.approx(whole.duration)
        assert video.duration == pytest.approx(whole.duration - 2.0)
        assert video.num_frames == round(video.duration * video.fps)

    def test_a_closed_window_describes_the_window(self):
        video = create_video(uri=VIDEO_MP4_ASSET_URL, from_timestamp=1.0, to_timestamp=3.0)
        assert (video.from_timestamp, video.to_timestamp) == (1.0, 3.0)
        assert video.duration == pytest.approx(2.0)
        assert video.num_frames == round(2.0 * video.fps)
