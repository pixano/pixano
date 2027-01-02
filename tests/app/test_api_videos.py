# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The routes of the videos: what each one is, its poster, and any part of its bytes (API-104 to API-106)."""

import asyncio
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from lancedb.table import BlobFile, LanceTable

from pixano.api.routers.views import VIDEO_BLOCK
from pixano.api.settings import Settings
from pixano.datasets import Dataset, DatasetInfo
from pixano.datasets.io.testing import create_dataset, open_dataset
from pixano.schemas import Image, Record, SequenceFrame, Text, Video
from tests.fixtures.deployment import deploy
from tests.fixtures.videos import FPS, make_poster, make_video, needs_ffmpeg, video_row


pytestmark = needs_ffmpeg

VIDEOS = "/datasets/episodes/videos"
IRREGULAR = [0, 40_000_000, 130_000_000]


class Camera(Video):
    """A video with an attribute of its dataset."""

    serial: str = ""


@pytest.fixture
def dataset(tmp_path: Path) -> Dataset:
    """Three records: an embedded video with a poster, one with a playback copy, and one at a URI."""
    info = DatasetInfo(id="episodes", name="episodes", record=Record, views={"front": Camera, "note": Text})
    dataset = create_dataset(tmp_path / "library" / "episodes", info)
    embedded = video_row(
        "embedded",
        Camera,
        raw_bytes=make_video(),
        format="MP4",  # as the files of many cameras are named
        from_timestamp=0.5,
        to_timestamp=2.5,
        preview=make_poster(make_video()),
        preview_format="jpeg",
        serial="A12",
    )
    copied = video_row(
        "copied",
        Camera,
        record_id="r1",
        raw_bytes=make_video(container="mkv"),
        playback_bytes=make_video(),
        format="mkv",
        timestamps_ns=IRREGULAR,
    )
    remote = video_row("remote", Camera, record_id="r2", uri="https://example.com/v.mp4", codec=None, duration=0)
    dataset.add_records({"records": [Record(id=f"r{i}") for i in range(3)], "videos": [embedded, copied, remote]})
    return dataset


@pytest.fixture
def app(dataset: Dataset, tmp_path: Path) -> FastAPI:
    return deploy(Settings(data_dir=tmp_path))


@pytest.fixture
def client(app: FastAPI) -> TestClient:
    return TestClient(app)


@pytest.fixture
def parts_read(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """The size of each part that is read from Lance, where nothing else reads a file."""
    parts: list[int] = []
    read_range = BlobFile.read_range

    def reading(self: BlobFile, offset: int, length: int) -> bytes:
        parts.append(length)
        return read_range(self, offset, length)

    def refused(*_args: object, **_options: object) -> None:
        raise AssertionError("a video was read whole")

    monkeypatch.setattr(BlobFile, "read_range", reading)
    for other in ("read", "readall", "readinto", "read1", "read_ranges"):
        monkeypatch.setattr(BlobFile, other, refused)
    monkeypatch.setattr(LanceTable, "fetch_blobs", refused)
    return parts


class TestTheBytes:
    def test_the_whole_video(self, client: TestClient, parts_read: list[int]) -> None:
        answer = client.get(f"{VIDEOS}/embedded/blob", headers={"Accept-Encoding": "gzip"})

        assert answer.status_code == 200
        assert answer.content == make_video()
        assert answer.headers["content-type"] == "video/mp4"
        assert answer.headers["accept-ranges"] == "bytes"
        assert answer.headers["content-length"] == str(len(make_video()))
        assert answer.headers["etag"].startswith('"')
        assert "content-encoding" not in answer.headers
        assert len(parts_read) > 2 and max(parts_read) == VIDEO_BLOCK and sum(parts_read) == len(make_video())

    @pytest.mark.parametrize(
        ("asked", "part"),
        [
            ("bytes=0-0", slice(0, 1)),
            ("bytes=100-299", slice(100, 300)),
            ("bytes=500000-", slice(500_000, None)),
            ("bytes=-40", slice(-40, None)),
            ("bytes=-999999999", slice(None)),
            ("bytes=300000-999999999", slice(300_000, None)),
            (f"bytes=300000-{2**63 - 1}", slice(300_000, None)),
        ],
    )
    def test_a_part_of_it(self, client: TestClient, parts_read: list[int], asked: str, part: slice) -> None:
        video = make_video()
        start, end, _ = part.indices(len(video))

        answer = client.get(f"{VIDEOS}/embedded/blob", headers={"Range": asked})

        assert answer.status_code == 206
        assert answer.content == video[part]
        assert answer.headers["content-range"] == f"bytes {start}-{end - 1}/{len(video)}"
        assert answer.headers["content-length"] == str(end - start)
        assert sum(parts_read) == end - start

    @pytest.mark.parametrize("asked", ["bytes={size}-", "bytes={size}-999999999", f"bytes={2**63 - 1}-", "bytes=-0"])
    def test_a_part_after_its_end(self, client: TestClient, parts_read: list[int], asked: str) -> None:
        size = len(make_video())

        answer = client.get(f"{VIDEOS}/embedded/blob", headers={"Range": asked.format(size=size)})

        assert answer.status_code == 416
        assert answer.headers["content-range"] == f"bytes */{size}"
        assert answer.json() == {"detail": f"The video 'embedded' has {size} bytes."}
        assert not parts_read

    @pytest.mark.parametrize("asked", ["bytes=0-1,4-5", "bytes=9-5", "bytes=-", "seconds=0-1", "bytes=a-", "0-5"])
    def test_any_other_range_is_ignored(self, client: TestClient, asked: str) -> None:
        answer = client.get(f"{VIDEOS}/embedded/blob", headers={"Range": asked})

        assert (answer.status_code, answer.content) == (200, make_video())

    def test_a_range_of_a_video_that_changed_is_ignored(self, client: TestClient, dataset: Dataset) -> None:
        url, old = f"{VIDEOS}/embedded/blob", make_video()
        new = bytes(reversed(old))  # of the same size
        etag = client.get(url).headers["etag"]
        asked = {"Range": "bytes=0-9", "If-Range": etag}
        unchanged = client.get(url, headers=asked)
        assert (unchanged.status_code, unchanged.content) == (206, old[:10])

        # Opened once the app is deployed, in the database that the app reads.
        open_dataset(dataset.path).update_data("videos", [video_row("embedded", Camera, raw_bytes=new)])

        changed = client.get(url, headers=asked)
        assert (changed.status_code, changed.content) == (200, new)
        assert changed.headers["etag"] != etag

    def test_the_copy_has_an_address_of_its_own(self, client: TestClient) -> None:
        copy, original = (client.get(f"{VIDEOS}/copied/{name}") for name in ("playback", "blob"))

        assert (copy.content, copy.headers["content-type"]) == (make_video(), "video/mp4")
        assert original.content == make_video(container="mkv")
        assert original.headers["content-type"] == "video/x-matroska"
        part = client.get(f"{VIDEOS}/copied/playback", headers={"Range": "bytes=7-20"})
        assert (part.status_code, part.content) == (206, make_video()[7:21])

    @pytest.mark.parametrize("path", ["embedded/playback", "remote/blob", "remote/playback", "missing/blob"])
    def test_no_such_file(self, client: TestClient, path: str) -> None:
        answer = client.get(f"{VIDEOS}/{path}", headers={"Range": "bytes=0-9"})

        assert answer.status_code == 404
        assert f"'{path.split('/')[0]}'" in answer.json()["detail"]

    def test_nothing_more_is_read_once_the_client_left(self, app: FastAPI, parts_read: list[int]) -> None:
        """A client that takes one block, then no other, and leaves."""
        sent: list[dict] = []
        got_a_block = asyncio.Event()

        async def receive() -> dict:
            await got_a_block.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict) -> None:
            sent.append(message)
            if message["type"] == "http.response.body":
                got_a_block.set()
                await asyncio.Event().wait()  # until the server gives up

        path = f"{VIDEOS}/embedded/blob"
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": b"",
            "headers": [(b"host", b"testserver")],
            "client": ("testclient", 1),
            "server": ("testserver", 80),
        }
        asyncio.run(asyncio.wait_for(app(scope, receive, send), timeout=30))

        assert [message["type"] for message in sent] == ["http.response.start", "http.response.body"]
        assert parts_read == [VIDEO_BLOCK]


class TestWhatAVideoIs:
    def test_one_video(self, client: TestClient, parts_read: list[int]) -> None:
        answer = client.get(f"{VIDEOS}/embedded").json()

        assert answer == {
            "id": "embedded",
            "record_id": "r0",
            "logical_name": "front",
            "created_at": "",
            "updated_at": "",
            "src": f"{VIDEOS}/embedded/blob",
            "format": "MP4",
            "codec": "mpeg4",
            "width": 160,
            "height": 120,
            "fps": FPS,
            "num_frames": 50,
            "duration": 2.0,
            "clock_domain": "episode_relative",
            "from_timestamp_ns": 500_000_000,
            "to_timestamp_ns": 2_500_000_000,
            "timestamps_ns": None,
            "serial": "A12",
        }
        assert not parts_read

    def test_one_with_a_copy_or_at_a_uri(self, client: TestClient) -> None:
        copied, remote = (client.get(f"{VIDEOS}/{name}").json() for name in ("copied", "remote"))

        assert (copied["src"], copied["format"]) == (f"{VIDEOS}/copied/playback", "mkv")
        assert copied["timestamps_ns"] == IRREGULAR
        assert remote["src"] == "https://example.com/v.mp4"
        assert remote["codec"] is None and remote["to_timestamp_ns"] is None

    def test_those_of_a_dataset_come_without_their_times(self, client: TestClient, parts_read: list[int]) -> None:
        answer = client.get(VIDEOS).json()

        assert answer["total"] == 3
        items = {item["id"]: item for item in answer["items"]}
        for id, item in items.items():
            one = client.get(f"{VIDEOS}/{id}").json()
            del one["timestamps_ns"]
            assert item == one
        assert [item["id"] for item in client.get(VIDEOS, params={"record_id": "r1"}).json()["items"]] == ["copied"]
        assert client.get(VIDEOS, params={"limit": 2, "offset": 2}).json()["total"] == 3
        assert not parts_read

    def test_those_of_a_record_come_with_them(self, client: TestClient, parts_read: list[int]) -> None:
        answer = client.get("/datasets/episodes/records/r1/videos").json()

        assert answer["items"] == [client.get(f"{VIDEOS}/copied").json()]
        assert answer["items"][0]["timestamps_ns"] == IRREGULAR
        assert not parts_read

    def test_a_list_takes_no_sql(self, client: TestClient) -> None:
        for path in (VIDEOS, "/datasets/episodes/records/r1/videos"):
            assert client.get(path, params={"where": "1 = 0"}).json() == client.get(path).json()

    def test_no_such_video(self, client: TestClient) -> None:
        answer = client.get(f"{VIDEOS}/missing")

        assert (answer.status_code, answer.json()) == (404, {"detail": "Resource 'missing' not found."})


class TestThePoster:
    def test_it_is_answered_as_it_is_stored(self, client: TestClient, parts_read: list[int]) -> None:
        answer = client.get(f"{VIDEOS}/embedded/preview")

        assert (answer.status_code, answer.content) == (200, make_poster(make_video()))
        assert answer.headers["content-type"] == "image/jpeg"
        assert client.get(f"{VIDEOS}/copied/preview").status_code == 404
        assert not parts_read

    def test_the_records_name_it(self, client: TestClient, parts_read: list[int]) -> None:
        records = client.get("/datasets/episodes/records", params={"include": "view_previews"}).json()["items"]

        assert [record["view_previews"]["front"]["id"] for record in records] == ["embedded", "copied", "remote"]
        front = {key: value for key, value in records[0]["view_previews"]["front"].items() if value is not None}
        assert front == {
            "resource": "videos",
            "id": "embedded",
            "kind": "image",
            "preview_url": f"{VIDEOS}/embedded/preview",
        }
        assert not parts_read

    @pytest.mark.parametrize(("other", "shown"), [("frames", "sframes"), ("texts", "videos")])
    def test_its_place_among_the_views_of_one_name(self, tmp_path: Path, other: str, shown: str) -> None:
        """After the frames of a sequence, and before the texts."""
        rows: dict[str, Callable] = {
            "frames": lambda: SequenceFrame(
                id="o",
                record_id="r0",
                logical_name="front",
                width=1,
                height=1,
                format="png",
                timestamp=0,
                frame_index=0,
            ),
            "texts": lambda: Text(id="o", record_id="r0", logical_name="front", content="a note"),
        }
        row = rows[other]()
        info = DatasetInfo(id="d", name="d", record=Record, views={"front": Video, "other": type(row)})
        dataset = create_dataset(tmp_path / "library" / "d", info)
        table = "sequence_frames" if other == "frames" else "texts"
        dataset.add_records({"records": [Record(id="r0")], "videos": [video_row("v")], table: [row]})
        client = TestClient(deploy(Settings(data_dir=tmp_path)))

        [record] = client.get("/datasets/d/records", params={"include": "view_previews"}).json()["items"]

        assert record["view_previews"]["front"]["resource"] == shown


def test_a_dataset_without_videos(tmp_path: Path) -> None:
    create_dataset(tmp_path / "library" / "d", DatasetInfo(id="d", name="d", record=Record, views={"image": Image}))
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    for path in ("videos", "videos/v", "videos/v/blob", "videos/v/preview", "records/r/videos"):
        assert client.get(f"/datasets/d/{path}").status_code == 404, path


def test_a_record_whose_id_holds_a_quote_and_an_attribute_of_bytes(tmp_path: Path) -> None:
    class Signed(Video):
        signature: bytes = b""

    info = DatasetInfo(id="d", name="d", record=Record, views={"it's": Signed})
    dataset = create_dataset(tmp_path / "library" / "d", info)
    row = video_row("v", Signed, record_id="r'0", logical_name="it's", signature=b"\xff")
    dataset.add_records({"records": [Record(id="r'0")], "videos": [row]})
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    one = client.get("/datasets/d/videos/v").json()

    assert one["record_id"] == "r'0" and "signature" not in one
    assert client.get("/datasets/d/records/r'0/videos", params={"view_name": "it's"}).json()["items"] == [one]
    [listed] = client.get("/datasets/d/videos", params={"record_id": "r'0"}).json()["items"]
    assert listed == {name: value for name, value in one.items() if name != "timestamps_ns"}


def test_an_attribute_of_another_table_can_have_the_name_of_the_copy(tmp_path: Path) -> None:
    """It is read as any other, and an update that does not name it leaves it as it is (API-25)."""

    class Counted(Record):
        playback_bytes: int = 0

    info = DatasetInfo(id="d", name="d", record=Counted, views={"image": Image})
    dataset = create_dataset(tmp_path / "library" / "d", info)
    dataset.add_records({"records": [Counted(id="r", playback_bytes=12345)]})
    client = TestClient(deploy(Settings(data_dir=tmp_path)))

    answer = client.put("/datasets/d/records/r", json={"comment": "seen"})

    assert answer.status_code == 200
    stored = open_dataset(dataset.path).get_data("records", ids="r")
    assert (stored.comment, stored.playback_bytes) == ("seen", 12345)


@pytest.mark.parametrize("id", ["take%41", "clip #1", "why?"])
def test_the_addresses_of_a_video_lead_to_it_whatever_its_id(tmp_path: Path, id: str) -> None:
    """In an address, `take%41` is the video `takeA`, and what follows a `#` or a `?` is not of the path."""
    info = DatasetInfo(id="d", name="d", record=Record, views={"front": Video})
    dataset = create_dataset(tmp_path / "library" / "d", info)
    other = video_row("takeA", record_id="r1", raw_bytes=b"no", preview=b"no", preview_format="jpeg")
    embedded = video_row(id, raw_bytes=b"original", preview=b"poster", preview_format="jpeg")
    copied = video_row(f"{id} bis", logical_name="back", raw_bytes=b"original", playback_bytes=b"copy")
    dataset.add_records({"records": [Record(id="r0"), Record(id="r1")], "videos": [other, embedded, copied]})
    app = deploy(Settings(data_dir=tmp_path))

    def get(address: str) -> httpx.Response:
        """As a browser does it: `TestClient` decodes an address twice, and a server once."""

        async def answer() -> httpx.Response:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                return await client.get(address)

        return asyncio.run(answer())

    videos = get("/datasets/d/records/r0/videos").json()["items"]
    records = get("/datasets/d/records?include=view_previews").json()["items"]

    assert {video["id"]: get(video["src"]).content for video in videos} == {id: b"original", copied.id: b"copy"}
    assert get(records[0]["view_previews"]["front"]["preview_url"]).content == b"poster"
