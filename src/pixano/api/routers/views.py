# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Subtype-specific view routers."""

import hashlib
import io
import re
from collections.abc import Iterator
from typing import Annotated, Any, Literal

import PIL.Image
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response, StreamingResponse

from pixano.api.media import MULTIPART_BOUNDARY, iter_multipart_frames, media_type_from_format
from pixano.api.models import (
    CalibratedImageResponse,
    ImageResponse,
    PaginatedResponse,
    PointCloudResponse,
    SFrameResponse,
    TextResponse,
    VideoItemResponse,
    VideoResponse,
    serialize_row,
)
from pixano.api.routers._deps import PaginationParams, get_dataset_dep
from pixano.datasets import Dataset
from pixano.datasets.dataset import VideoFile
from pixano.datasets.utils import DatasetPaginationError
from pixano.datasets.utils.errors import DatasetAccessError, TableMissingError
from pixano.schemas import Video
from pixano.schemas.schema_group import SchemaGroup
from pixano.utils.python import quote_sql_string


router = APIRouter(prefix="/datasets/{dataset_id}", tags=["Views"])

IMAGE_TABLE = "images"
CALIBRATED_IMAGE_TABLE = "calibrated_images"
TEXT_TABLE = "texts"
SFRAME_TABLE = "sequence_frames"
POINT_CLOUD_TABLE = "point_clouds"
VIDEO_TABLE = "videos"

#: How much of a video is read from Lance and sent at a time.
VIDEO_BLOCK = 256 * 1024


def _resolve_image_table(dataset: Dataset) -> str:
    """Return the image-family view table for this dataset.

    A dataset stores its image rows in either the canonical ``images`` table
    (``Image`` schema) or the ``calibrated_images`` table (``CalibratedImage``
    extends ``Image`` but is its own canonical family). In practice the two are
    mutually exclusive per dataset. If both are somehow present (e.g. a dataset
    migrated mid-build), ``calibrated_images`` wins because it is the richer
    schema and losing calibration data silently would be worse than the reverse.
    Public endpoints stay rooted at ``/images`` regardless, since the UI treats
    both families as plain images and only differs by extra calibration fields it
    currently ignores.
    """
    view_tables = dataset.info.groups.get(SchemaGroup.VIEW, set())
    if CALIBRATED_IMAGE_TABLE in view_tables:
        return CALIBRATED_IMAGE_TABLE
    return IMAGE_TABLE


def _combine_where(*clauses: str | None) -> str | None:
    filtered = [clause for clause in clauses if clause]
    return " AND ".join(filtered) if filtered else None


def _count_rows(dataset: Dataset, table_name: str, where: str | None) -> int:
    table = dataset.open_table(table_name)
    return table.count_rows(where) if where else table.count_rows()


def _list_rows(
    dataset: Dataset,
    table_name: str,
    *,
    pagination: PaginationParams,
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> tuple[list[Any], int]:
    combined_where = _combine_where(
        f"record_id = {quote_sql_string(record_id)}" if record_id else None,
        f"logical_name = {quote_sql_string(view_name)}" if view_name else None,
        f"({where})" if where else None,
    )

    try:
        total = _count_rows(dataset, table_name, combined_where)
        rows = dataset.get_data(
            table_name=table_name,
            where=combined_where,
            limit=pagination.limit,
            skip=pagination.offset,
        )
    except DatasetPaginationError as err:
        raise HTTPException(status_code=400, detail=f"Invalid query parameters. {err}") from err
    except DatasetAccessError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err

    return (rows or []), total


def _get_row(dataset: Dataset, table_name: str, row_id: str) -> Any:
    try:
        row = dataset.get_data(table_name, ids=row_id)
    except DatasetAccessError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    if row is None:
        raise HTTPException(status_code=404, detail=f"Resource '{row_id}' not found.")
    return row


def _stream_blob(dataset: Dataset, table_name: str, row_id: str) -> Response:
    try:
        result = dataset.get_view_binary(table_name, row_id)
    except DatasetAccessError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err

    if result is None:
        raise HTTPException(status_code=404, detail=f"Resource '{row_id}' has no embedded blob.")

    blob_data, fmt = result
    # In-memory bytes: a plain Response avoids per-chunk threadpool hops.
    return Response(content=blob_data, media_type=media_type_from_format(fmt))


def _byte_range(header: str, size: int) -> tuple[int, int] | None:
    """The bytes that a `Range` asks for, from a first one to the one after the last.

    Returns:
        The range, which starts at `size` or after it when the file has none of these bytes. None for a header that
        is not one range of bytes: it is ignored (API-104).
    """
    # Python reads a number of 4,300 digits at most.
    asked = re.fullmatch(r"bytes=([0-9]{0,4300})-([0-9]{0,4300})", header.strip())
    if asked is None or asked.group() == "bytes=-":
        return None
    first, last = asked.groups()
    if not first:
        return max(size - int(last), 0), size
    if last and int(last) < int(first):
        return None
    return int(first), min(int(last) + 1, size) if last else size


def _video_blocks(video: VideoFile, start: int, end: int) -> Iterator[bytes]:
    """The bytes of a video, each block read when the one before it was sent: none is once the client has left."""
    with video.file as file:
        for offset in range(start, end, VIDEO_BLOCK):
            yield file.read_range(offset, min(VIDEO_BLOCK, end - offset))


def _stream_video(
    dataset: Dataset,
    video_id: str,
    column: Literal["raw_bytes", "playback_bytes"],
    range_header: str | None,
    if_range: str | None,
) -> Response:
    """Answer a file that a video holds, or the part of it that the client asks for."""
    try:
        video = dataset.open_video_file(VIDEO_TABLE, video_id, column)
    except DatasetAccessError as err:
        raise HTTPException(status_code=404, detail=str(err)) from err
    if video is None:
        what = "playback copy" if column == "playback_bytes" else "embedded blob"
        raise HTTPException(status_code=404, detail=f"Resource '{video_id}' has no {what}.")

    size = video.file.size()
    etag = f'"{video.tag}"'
    headers = {"Accept-Ranges": "bytes", "ETag": etag}
    status_code, start, end = 200, 0, size
    asked = _byte_range(range_header, size) if range_header and if_range in (None, etag) else None
    if asked is not None:
        start, end = asked
        if start >= size:
            raise HTTPException(
                status_code=416,
                detail=f"The video '{video_id}' has {size} bytes.",
                headers={**headers, "Content-Range": f"bytes */{size}"},
            )
        status_code, headers["Content-Range"] = 206, f"bytes {start}-{end - 1}/{size}"
    return StreamingResponse(
        _video_blocks(video, start, end),
        status_code=status_code,
        media_type="video/mp4" if column == "playback_bytes" else media_type_from_format(video.format),
        headers={**headers, "Content-Length": str(end - start)},
    )


PREVIEW_SIZES = (128, 256, 512)


def _resize_from_blob(dataset: Dataset, table_name: str, row_id: str, size: int) -> tuple[bytes, str] | None:
    """Produce a `size`-bounded JPEG thumbnail from the row's full embedded blob, if any."""
    try:
        result = dataset.get_view_binary(table_name, row_id)
    except DatasetAccessError:
        return None
    if result is None:
        return None
    blob, _fmt = result
    if not blob:
        return None
    try:
        image = PIL.Image.open(io.BytesIO(blob))
        image.thumbnail((size, size))
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=85)
    except Exception:  # noqa: BLE001 - unreadable blob → fall back to the stored preview
        return None
    return buffer.getvalue(), "jpeg"


def _stream_preview(dataset: Dataset, table_name: str, row_id: str, size: int | None = None) -> Response:
    row = _get_row(dataset, table_name, row_id)

    content: bytes | None = None
    content_format = ""
    if size is not None:
        # Larger-than-stored thumbnail, resized on demand from the full blob (cacheable).
        resized = _resize_from_blob(dataset, table_name, row_id, size)
        if resized is not None:
            content, content_format = resized

    if content is None:
        content = getattr(row, "preview", b"") or b""
        content_format = getattr(row, "preview_format", "") or ""
        if not content or not content_format:
            raise HTTPException(status_code=404, detail=f"Resource '{row_id}' has no preview.")

    etag = hashlib.sha1(content).hexdigest()  # noqa: S324
    return Response(
        content=content,
        media_type=media_type_from_format(content_format),
        headers={
            "Cache-Control": "public, max-age=3600",
            "ETag": f'"{etag}"',
        },
    )


def _validated_preview_size(size: int | None) -> int | None:
    if size is not None and size not in PREVIEW_SIZES:
        raise HTTPException(status_code=400, detail=f"Invalid preview size {size}; allowed: {sorted(PREVIEW_SIZES)}")
    return size


def _image_src(dataset_id: str, resource_name: str, row: Any) -> str:
    uri = getattr(row, "uri", "") or ""
    if uri:
        return uri
    return f"/datasets/{dataset_id}/{resource_name}/{row.id}/blob"


def _to_image_response(dataset_id: str, row: Any) -> ImageResponse:
    return ImageResponse(
        id=row.id,
        record_id=row.record_id,
        logical_name=getattr(row, "logical_name", "") or "",
        created_at=str(getattr(row, "created_at", "") or ""),
        updated_at=str(getattr(row, "updated_at", "") or ""),
        width=getattr(row, "width", 0) or 0,
        height=getattr(row, "height", 0) or 0,
        format=getattr(row, "format", "") or "",
        src=_image_src(dataset_id, "images", row),
    )


def _to_calibrated_image_response(dataset_id: str, row: Any) -> CalibratedImageResponse:
    base = _to_image_response(dataset_id, row)
    raw_extrinsic = getattr(row, "extrinsic_matrix", None)
    raw_ego = getattr(row, "ego_to_world", None)
    return CalibratedImageResponse(
        **base.model_dump(),
        f=getattr(row, "f", None),
        c=getattr(row, "c", None),
        distortion=getattr(row, "distortion", None),
        extrinsic_matrix=list(raw_extrinsic) if raw_extrinsic is not None else None,
        ego_to_world=list(raw_ego) if raw_ego is not None else None,
    )


def _to_text_response(row: Any) -> TextResponse:
    return TextResponse(
        id=row.id,
        record_id=row.record_id,
        logical_name=getattr(row, "logical_name", "") or "",
        created_at=str(getattr(row, "created_at", "") or ""),
        updated_at=str(getattr(row, "updated_at", "") or ""),
        content=getattr(row, "content", "") or "",
        uri=getattr(row, "uri", "") or "",
    )


def _to_sframe_response(dataset_id: str, row: Any) -> SFrameResponse:
    return SFrameResponse(
        id=row.id,
        record_id=row.record_id,
        logical_name=getattr(row, "logical_name", "") or "",
        created_at=str(getattr(row, "created_at", "") or ""),
        updated_at=str(getattr(row, "updated_at", "") or ""),
        width=getattr(row, "width", 0) or 0,
        height=getattr(row, "height", 0) or 0,
        format=getattr(row, "format", "") or "",
        timestamp=float(getattr(row, "timestamp", 0) or 0),
        frame_index=int(getattr(row, "frame_index", 0) or 0),
        src=_image_src(dataset_id, "sframes", row),
    )


def _list_image_responses(
    dataset_id: str,
    dataset: Dataset,
    pagination: PaginationParams,
    *,
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[CalibratedImageResponse]:
    table_name = _resolve_image_table(dataset)
    rows, total = _list_rows(
        dataset,
        table_name,
        pagination=pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )
    return PaginatedResponse(
        items=[_to_calibrated_image_response(dataset_id, row) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


def _list_text_responses(
    dataset: Dataset,
    pagination: PaginationParams,
    *,
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[TextResponse]:
    rows, total = _list_rows(
        dataset,
        TEXT_TABLE,
        pagination=pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )
    return PaginatedResponse(
        items=[_to_text_response(row) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


def _list_sframe_responses(
    dataset_id: str,
    dataset: Dataset,
    pagination: PaginationParams,
    *,
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[SFrameResponse]:
    rows, total = _list_rows(
        dataset,
        SFRAME_TABLE,
        pagination=pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )
    return PaginatedResponse(
        items=[_to_sframe_response(dataset_id, row) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


def _to_point_cloud_response(dataset_id: str, row: Any) -> PointCloudResponse:
    raw_extrinsic = getattr(row, "extrinsic_matrix", None)
    raw_ego = getattr(row, "ego_to_world", None)
    return PointCloudResponse(
        id=row.id,
        record_id=row.record_id,
        logical_name=getattr(row, "logical_name", "") or "",
        created_at=str(getattr(row, "created_at", "") or ""),
        updated_at=str(getattr(row, "updated_at", "") or ""),
        src=_image_src(dataset_id, "point-clouds", row),
        extrinsic_matrix=list(raw_extrinsic) if raw_extrinsic is not None else None,
        ego_to_world=list(raw_ego) if raw_ego is not None else None,
    )


def _list_point_cloud_responses(
    dataset_id: str,
    dataset: Dataset,
    pagination: PaginationParams,
    *,
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[PointCloudResponse]:
    rows, total = _list_rows(
        dataset,
        POINT_CLOUD_TABLE,
        pagination=pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )
    return PaginatedResponse(
        items=[_to_point_cloud_response(dataset_id, row) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


def _nanoseconds(seconds: float) -> int:
    return round(seconds * 1_000_000_000)


def _to_video_item(dataset_id: str, row: Any, has_a_copy: bool) -> VideoItemResponse:
    own = serialize_row(row, exclude_fields=set(Video.model_fields))
    return VideoItemResponse(
        **{
            **own,
            "id": row.id,
            "record_id": row.record_id,
            "logical_name": row.logical_name,
            "created_at": str(getattr(row, "created_at", "") or ""),
            "updated_at": str(getattr(row, "updated_at", "") or ""),
            "src": row.uri or f"/datasets/{dataset_id}/videos/{row.id}/{'playback' if has_a_copy else 'blob'}",
            "format": row.format,
            "codec": row.codec,
            "width": row.width,
            "height": row.height,
            "fps": row.fps,
            "num_frames": row.num_frames,
            "duration": row.duration,
            "clock_domain": row.clock_domain,
            "from_timestamp_ns": _nanoseconds(row.from_timestamp),
            "to_timestamp_ns": None if row.to_timestamp is None else _nanoseconds(row.to_timestamp),
        }
    )


def _to_video_response(dataset_id: str, row: Any, has_a_copy: bool) -> VideoResponse:
    item = _to_video_item(dataset_id, row, has_a_copy)
    return VideoResponse(**item.model_dump(), timestamps_ns=row.timestamps_ns)


@router.get("/images", response_model=PaginatedResponse[CalibratedImageResponse], operation_id="list_images")
def list_images(
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[CalibratedImageResponse]:
    """List image views with optional filtering."""
    return _list_image_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get("/images/{id}", response_model=CalibratedImageResponse, operation_id="get_image")
def get_image(id: str, dataset_id: str, dataset: Dataset = Depends(get_dataset_dep)) -> CalibratedImageResponse:
    """Fetch a single image view by ID."""
    table_name = _resolve_image_table(dataset)
    row = _get_row(dataset, table_name, id)
    if table_name == CALIBRATED_IMAGE_TABLE:
        return _to_calibrated_image_response(dataset_id, row)
    return CalibratedImageResponse(**_to_image_response(dataset_id, row).model_dump())


@router.get("/images/{id}/blob", operation_id="get_image_blob")
def get_image_blob(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> Response:
    """Stream the raw binary blob of an image."""
    return _stream_blob(dataset, _resolve_image_table(dataset), id)


@router.get("/images/{id}/preview", operation_id="get_image_preview")
def get_image_preview(
    id: str, dataset: Dataset = Depends(get_dataset_dep), size: Annotated[int | None, Query()] = None
) -> Response:
    """Stream the preview thumbnail of an image."""
    return _stream_preview(dataset, _resolve_image_table(dataset), id, size=_validated_preview_size(size))


@router.get("/texts", response_model=PaginatedResponse[TextResponse], operation_id="list_texts")
def list_texts(
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[TextResponse]:
    """List text views with optional filtering."""
    return _list_text_responses(
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get("/texts/{id}", response_model=TextResponse, operation_id="get_text")
def get_text(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> TextResponse:
    """Fetch a single text view by ID."""
    return _to_text_response(_get_row(dataset, TEXT_TABLE, id))


@router.get("/sframes", response_model=PaginatedResponse[SFrameResponse], operation_id="list_sframes")
def list_sframes(
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[SFrameResponse]:
    """List sequence frame views with optional filtering."""
    return _list_sframe_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get("/sframes/{id}", response_model=SFrameResponse, operation_id="get_sframe")
def get_sframe(id: str, dataset_id: str, dataset: Dataset = Depends(get_dataset_dep)) -> SFrameResponse:
    """Fetch a single sequence frame by ID."""
    return _to_sframe_response(dataset_id, _get_row(dataset, SFRAME_TABLE, id))


@router.get("/sframes/{id}/blob", operation_id="get_sframe_blob")
def get_sframe_blob(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> Response:
    """Stream the raw binary blob of a sequence frame."""
    return _stream_blob(dataset, SFRAME_TABLE, id)


@router.get("/sframes/{id}/preview", operation_id="get_sframe_preview")
def get_sframe_preview(
    id: str, dataset: Dataset = Depends(get_dataset_dep), size: Annotated[int | None, Query()] = None
) -> Response:
    """Stream the preview thumbnail of a sequence frame."""
    return _stream_preview(dataset, SFRAME_TABLE, id, size=_validated_preview_size(size))


@router.get(
    "/records/{record_id}/images",
    response_model=PaginatedResponse[CalibratedImageResponse],
    operation_id="list_record_images",
)
def list_record_images(
    record_id: str,
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[CalibratedImageResponse]:
    """List images belonging to a specific record."""
    return _list_image_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get(
    "/records/{record_id}/texts",
    response_model=PaginatedResponse[TextResponse],
    operation_id="list_record_texts",
)
def list_record_texts(
    record_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[TextResponse]:
    """List texts belonging to a specific record."""
    return _list_text_responses(
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get(
    "/records/{record_id}/sframes",
    response_model=PaginatedResponse[SFrameResponse],
    operation_id="list_record_sframes",
)
def list_record_sframes(
    record_id: str,
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[SFrameResponse]:
    """List sequence frames belonging to a specific record."""
    return _list_sframe_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get(
    "/records/{record_id}/sframes/batch",
    operation_id="get_record_sframe_batch",
    responses={
        200: {
            "description": "Batch of temporal frames as a multipart binary stream.",
            "content": {"multipart/x-mixed-replace": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def get_record_sframe_batch(
    record_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    view_name: str | None = None,
    start_frame: Annotated[int, Query(ge=0)] = 0,
    batch_size: Annotated[int, Query(ge=1, le=1000)] = 100,
) -> Response:
    """Stream a batch of temporal frames as a multipart binary response."""
    try:
        frames = dataset.get_temporal_view_batch(
            SFRAME_TABLE,
            record_id=record_id,
            view_name=view_name,
            start_frame=start_frame,
            batch_size=batch_size,
        )
    except (DatasetAccessError, TableMissingError) as err:
        raise HTTPException(status_code=400, detail=str(err)) from err

    if not frames:
        raise HTTPException(status_code=404, detail="No frames found for the given parameters.")

    payloads = [(frame_index, data, media_type_from_format(fmt)) for frame_index, data, fmt in frames]
    # The batch is already fully materialized; one Response body avoids a
    # threadpool hop per multipart chunk (128 hops ~ 30ms of pure overhead).
    body = b"".join(iter_multipart_frames(payloads))
    return Response(
        content=body,
        media_type=f"multipart/x-mixed-replace; boundary={MULTIPART_BOUNDARY.decode()}",
        headers={
            "X-Total-Frames": str(len(frames)),
            "X-Start-Frame": str(start_frame),
            "X-Batch-Size": str(batch_size),
        },
    )


@router.get("/point-clouds", response_model=PaginatedResponse[PointCloudResponse], operation_id="list_point_clouds")
def list_point_clouds(
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    record_id: str | None = None,
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[PointCloudResponse]:
    """List point-cloud views with optional filtering."""
    return _list_point_cloud_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get("/point-clouds/{id}", response_model=PointCloudResponse, operation_id="get_point_cloud")
def get_point_cloud(id: str, dataset_id: str, dataset: Dataset = Depends(get_dataset_dep)) -> PointCloudResponse:
    """Fetch a single point-cloud view by ID."""
    return _to_point_cloud_response(dataset_id, _get_row(dataset, POINT_CLOUD_TABLE, id))


@router.get("/point-clouds/{id}/blob", operation_id="get_point_cloud_blob")
def get_point_cloud_blob(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> StreamingResponse:
    """Stream the raw binary blob of a point cloud."""
    return _stream_blob(dataset, POINT_CLOUD_TABLE, id)


@router.get("/point-clouds/{id}/preview", operation_id="get_point_cloud_preview")
def get_point_cloud_preview(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> StreamingResponse:
    """Stream the bird's-eye-view preview thumbnail of a point cloud."""
    return _stream_preview(dataset, POINT_CLOUD_TABLE, id)


@router.get(
    "/records/{record_id}/point-clouds",
    response_model=PaginatedResponse[PointCloudResponse],
    operation_id="list_record_point_clouds",
)
def list_record_point_clouds(
    record_id: str,
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    view_name: str | None = None,
    where: str | None = None,
) -> PaginatedResponse[PointCloudResponse]:
    """List point clouds belonging to a specific record."""
    return _list_point_cloud_responses(
        dataset_id,
        dataset,
        pagination,
        record_id=record_id,
        view_name=view_name,
        where=where,
    )


@router.get("/videos", response_model=PaginatedResponse[VideoItemResponse], operation_id="list_videos")
def list_videos(
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    record_id: str | None = None,
    view_name: str | None = None,
) -> PaginatedResponse[VideoItemResponse]:
    """List video views with optional filtering, without the times of their images."""
    rows, total = _list_rows(dataset, VIDEO_TABLE, pagination=pagination, record_id=record_id, view_name=view_name)
    copied = dataset.videos_with_a_playback_copy(VIDEO_TABLE, [row.id for row in rows])
    return PaginatedResponse(
        items=[_to_video_item(dataset_id, row, row.id in copied) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )


@router.get("/videos/{id}", response_model=VideoResponse, operation_id="get_video")
def get_video(id: str, dataset_id: str, dataset: Dataset = Depends(get_dataset_dep)) -> VideoResponse:
    """Fetch a single video view by ID."""
    row = _get_row(dataset, VIDEO_TABLE, id)
    return _to_video_response(dataset_id, row, bool(dataset.videos_with_a_playback_copy(VIDEO_TABLE, [id])))


@router.get("/videos/{id}/blob", operation_id="get_video_blob")
def get_video_blob(
    id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    range_header: Annotated[str | None, Header(alias="Range")] = None,
    if_range: Annotated[str | None, Header()] = None,
) -> Response:
    """Stream the bytes of a video, as it was given, or the range of them that is asked for."""
    return _stream_video(dataset, id, "raw_bytes", range_header, if_range)


@router.get("/videos/{id}/playback", operation_id="get_video_playback")
def get_video_playback(
    id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    range_header: Annotated[str | None, Header(alias="Range")] = None,
    if_range: Annotated[str | None, Header()] = None,
) -> Response:
    """Stream the playback copy of a video, or the range of its bytes that is asked for."""
    return _stream_video(dataset, id, "playback_bytes", range_header, if_range)


@router.get("/videos/{id}/preview", operation_id="get_video_preview")
def get_video_preview(id: str, dataset: Dataset = Depends(get_dataset_dep)) -> Response:
    """Stream the poster of a video."""
    return _stream_preview(dataset, VIDEO_TABLE, id)


@router.get(
    "/records/{record_id}/videos",
    response_model=PaginatedResponse[VideoResponse],
    operation_id="list_record_videos",
)
def list_record_videos(
    record_id: str,
    dataset_id: str,
    dataset: Dataset = Depends(get_dataset_dep),
    pagination: PaginationParams = Depends(),
    view_name: str | None = None,
) -> PaginatedResponse[VideoResponse]:
    """List videos belonging to a specific record."""
    rows, total = _list_rows(dataset, VIDEO_TABLE, pagination=pagination, record_id=record_id, view_name=view_name)
    copied = dataset.videos_with_a_playback_copy(VIDEO_TABLE, [row.id for row in rows])
    return PaginatedResponse(
        items=[_to_video_response(dataset_id, row, row.id in copied) for row in rows],
        total=total,
        limit=pagination.limit,
        offset=pagination.offset,
    )
