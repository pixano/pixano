# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""Awaitable stand-ins for Ray Serve deployment handles/responses, for unit tests."""

from __future__ import annotations


class FakeResponse:
    """Awaitable stand-in for a Serve DeploymentResponse.

    Resolves immediately by default; ``pending=True`` never resolves until cancelled (used
    to test the async job cancel path without a completion race).
    """

    def __init__(self, result, *, error: Exception | None = None, pending: bool = False):
        self._result = result
        self._error = error
        self._pending = pending
        self.cancelled = False

    def __await__(self):
        import asyncio

        async def _resolve():
            if self._pending:
                await asyncio.Event().wait()  # never set; cancelled via task.cancel()
            if self._error is not None:
                raise self._error
            return self._result

        return _resolve().__await__()

    def cancel(self):
        self.cancelled = True


class FakeRemoteMethod:
    def __init__(self, result, *, error: Exception | None = None, pending: bool = False):
        self._result = result
        self._error = error
        self._pending = pending
        self.last_input = None
        self.last_response: FakeResponse | None = None

    def remote(self, input_data):
        self.last_input = input_data
        self.last_response = FakeResponse(self._result, error=self._error, pending=self._pending)
        return self.last_response


class FakeHandle:
    def __init__(self, result, *, error: Exception | None = None, pending: bool = False):
        self.predict = FakeRemoteMethod(result, error=error, pending=pending)


class ReadingHandle:
    """A model that reads the media of its call as a plug-in does, and answers what it read.

    It reads each image with ``read_image`` and the frames of a video with a ``VideoReader``, then
    answers ``result`` with the ``media`` (and for a video the ``range``) that they give.
    """

    def __init__(self, result):
        self.predict = self
        self._result = result
        self.last_input = None

    def remote(self, model_input):
        from pixano_inference.utils.media import VideoReader, read_image

        self.last_input = model_input
        if hasattr(model_input, "video"):
            video = VideoReader(pixel_values=model_input.pixel_values, range=model_input.range)
            for frame in model_input.video:
                video.read(frame)
            answer = {"range": video.range, "media": video.media}
        else:
            images = model_input.images if hasattr(model_input, "images") else model_input.image
            if isinstance(images, list):
                count = len(images)
                values = zip(images, model_input.pixel_values or [None] * count, model_input.range or [None] * count)
                media = [read_image(image, pixel_values=pv, range=bounds).read for image, pv, bounds in values]
            else:
                media = [read_image(images, pixel_values=model_input.pixel_values, range=model_input.range).read]
            answer = {"media": media}
        return FakeResponse(self._result.model_copy(update=answer))
