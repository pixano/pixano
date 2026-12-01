# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""The server the browser measurements run against: the product's app, plus the benchmark's routes.

The app is the one ``pixano server run`` serves, built by the same code (``pixano.api.serve.App``),
so the legacy app, its routes and its middleware are exactly the product's. Only two things are
added, in front of the app's catch-all route:

- ``/bench/media/{source}/{item}``: video by byte range from each store compared (:mod:`.media`);
- ``/bench/api/...`` and ``/bench/player``: the episode list and the harness's player page.

A middleware logs every request (path, status, bytes sent, time to the first and the last byte)
to a JSONL file, so that what the browser waited for can be read from the server's side too.
"""

import json
import re
import threading
import time
from pathlib import Path
from typing import Any

from .media import Source, build_source


STATIC = Path(__file__).parent / "static"
_RANGE = re.compile(r"bytes=(\d*)-(\d*)$")


class RequestLog:
    """A pure ASGI middleware that logs each HTTP request's timing and size."""

    def __init__(self, app, path: Path | None) -> None:
        """Wrap ``app``; write one JSON line per request to ``path`` (nothing when ``None``)."""
        self.app = app
        self.path = path
        self._lock = threading.Lock()

    async def __call__(self, scope, receive, send):
        """Pass the request through, counting the response."""
        if scope["type"] != "http" or self.path is None:
            await self.app(scope, receive, send)
            return
        started = time.time()
        t0 = time.perf_counter()
        state: dict[str, Any] = {"status": 0, "bytes": 0, "first_byte_s": None}

        async def counting_send(message):
            if message["type"] == "http.response.start":
                state["status"] = message["status"]
            elif message["type"] == "http.response.body":
                if state["first_byte_s"] is None:
                    state["first_byte_s"] = time.perf_counter() - t0
                state["bytes"] += len(message.get("body", b""))
            await send(message)

        try:
            await self.app(scope, receive, counting_send)
        finally:
            headers = {key.decode().lower(): value.decode() for key, value in scope.get("headers", [])}
            line = {
                "started": started,
                "method": scope.get("method"),
                "path": scope.get("path"),
                "query": scope.get("query_string", b"").decode(),
                "range": headers.get("range"),
                "status": state["status"],
                "bytes": state["bytes"],
                "first_byte_s": state["first_byte_s"],
                "seconds": time.perf_counter() - t0,
            }
            with self._lock, self.path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(line) + "\n")


def _parse_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Return ``(start, end)`` inclusive for a single-range header; ``None`` for no header.

    Raises:
        ValueError: The range cannot be satisfied (416).
    """
    if not header:
        return None
    match = _RANGE.match(header.strip())
    if not match or (not match.group(1) and not match.group(2)):
        raise ValueError(header)
    if not match.group(1):
        length = int(match.group(2))
        start, end = max(0, size - length), size - 1
    else:
        start = int(match.group(1))
        end = min(int(match.group(2)), size - 1) if match.group(2) else size - 1
    if start >= size or start > end:
        raise ValueError(header)
    return start, end


def annotation_targets(dataset_dir: Path) -> dict[str, Any]:
    """Map each episode of a product dataset with ``videos`` rows to its record and view ids.

    The player saves its boxes into this dataset (an import of the same corpus by reference),
    on the ``videos`` row of the camera shown: the annotation tables are the product's own.
    """
    import lancedb

    info = json.loads((dataset_dir / "info.json").read_text(encoding="utf-8"))
    db = lancedb.connect(str(dataset_dir / "db"))
    records = db.open_table("records").to_arrow().select(["id", "episode_index"]).to_pylist()
    episode_of = {row["id"]: int(row["episode_index"]) for row in records}
    videos = db.open_table("videos").search().select(["id", "record_id", "logical_name"]).limit(1_000_000)
    episodes: dict[int, dict[str, Any]] = {}
    for row in videos.to_arrow().to_pylist():
        entry = episodes.setdefault(episode_of[row["record_id"]], {"record_id": row["record_id"], "views": {}})
        entry["views"][row["logical_name"]] = row["id"]
    return {"dataset_id": info["id"], "episodes": {str(k): v for k, v in sorted(episodes.items())}}


def bench_router(sources: dict[str, Source], cache_control: str = "no-store", annotations: Path | None = None):
    """Return the router of the benchmark's routes over the given sources."""
    from fastapi import APIRouter, HTTPException, Request
    from fastapi.responses import FileResponse, Response, StreamingResponse

    router = APIRouter()

    @router.get("/bench/api/sources")
    def list_sources() -> dict[str, str]:
        return {key: source.kind for key, source in sources.items()}

    @router.get("/bench/api/annotation-targets")
    def targets() -> dict[str, Any]:
        if annotations is None:
            raise HTTPException(404, "no annotation dataset configured")
        return annotation_targets(annotations)

    @router.get("/bench/api/sources/{key}/episodes")
    def list_episodes(key: str) -> list[dict[str, Any]]:
        if key not in sources:
            raise HTTPException(404, f"unknown source {key}")
        episodes = sources[key].episodes()
        for episode in episodes:
            for camera in episode["cameras"]:
                camera["url"] = f"/bench/media/{key}/{camera['item']}"
        return episodes

    @router.get("/bench/media/{key}/{item}")
    def media(key: str, item: str, request: Request):
        if key not in sources:
            raise HTTPException(404, f"unknown source {key}")
        try:
            opened = sources[key].open(item)
        except KeyError as error:
            raise HTTPException(404, f"no item {item} in {key}") from error
        headers = {
            "Accept-Ranges": "bytes",
            "Cache-Control": cache_control,
            "ETag": f'"{key}-{item}-{opened.size}"',
        }
        try:
            span = _parse_range(request.headers.get("range"), opened.size)
        except ValueError:
            return Response(status_code=416, headers={"Content-Range": f"bytes */{opened.size}", **headers})
        if span is None:
            start, end, status = 0, opened.size - 1, 200
        else:
            (start, end), status = span, 206
            headers["Content-Range"] = f"bytes {start}-{end}/{opened.size}"
        headers["Content-Length"] = str(end - start + 1)
        return StreamingResponse(opened.read(start, end - start + 1), status, headers, media_type="video/mp4")

    @router.get("/bench/player")
    def player():
        return FileResponse(STATIC / "player.html", media_type="text/html")

    @router.get("/bench/static/{name}")
    def static(name: str):
        path = STATIC / name
        if path.parent != STATIC or not path.is_file():
            raise HTTPException(404)
        return FileResponse(path)

    return router


def build_app(data_dir: Path, config: dict[str, Any], request_log: Path | None = None):
    """Build the product's app for ``data_dir`` and add the benchmark's routes in front of it."""
    import uvicorn

    from pixano.api import serve

    async def _no_serve(self, *args, **kwargs):  # App() starts serving in its constructor
        return None

    original = uvicorn.Server.serve
    uvicorn.Server.serve = _no_serve  # type: ignore[method-assign]
    try:
        product = serve.App(str(data_dir), host="127.0.0.1", port=int(config.get("port", 7600)))
    finally:
        uvicorn.Server.serve = original  # type: ignore[method-assign]
    app = product.app
    sources = {key: build_source(entry) for key, entry in config.get("sources", {}).items()}
    annotations = Path(config["annotations"]) if config.get("annotations") else None
    router = bench_router(sources, config.get("cache_control", "no-store"), annotations)
    count = len(app.router.routes)
    app.include_router(router)
    added = app.router.routes[count:]
    del app.router.routes[count:]
    app.router.routes[0:0] = added
    app.add_middleware(RequestLog, path=request_log)
    return app


def serve_forever(data_dir: Path, config: dict[str, Any], port: int, request_log: Path | None = None) -> None:
    """Build the app and serve it until interrupted."""
    import uvicorn

    app = build_app(data_dir, {**config, "port": port}, request_log)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
