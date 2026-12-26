# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

"""VLM (Vision-Language Model) I/O types."""

from pathlib import Path
from typing import Any

from pydantic import SerializationInfo, TypeAdapter, ValidationError, field_serializer, model_validator

from .base import _BaseModel
from .value_images import ImageRead, PixelValues, ValueRange, check_aligned


_RANGE: TypeAdapter[Any] = TypeAdapter(ValueRange)


class UsageInfo(_BaseModel):
    """Usage metadata for generation.

    Attributes:
        prompt_tokens: Number of tokens in the prompt.
        completion_tokens: Number of tokens in the completion.
        total_tokens: Total number of tokens.
    """

    prompt_tokens: int
    completion_tokens: int
    total_tokens: int


class VLMInput(_BaseModel):
    """Input for vision-language model generation.

    ``pixel_values`` and ``range`` go with each image of ``images``: lists as long, ``None`` for an
    image that has none. An image in a message of the prompt carries its own, as the keys
    ``pixel_values`` and ``range`` of its content part, beside its ``image_url``.

    Attributes:
        prompt: Prompt for the generation. Can be a string or a list of dicts for chat templates.
        images: Images for the generation (paths, URLs, base64, or raw bytes from the binary route).
            Can be None if images are passed in the prompt.
        max_new_tokens: Maximum number of new tokens to generate.
        temperature: Temperature for the generation.
        pixel_values: The pixel values that the view of each image declares, for a value image.
        range: The range to read each value image on. Without it, the server takes its automatic range.
    """

    prompt: str | list[dict[str, Any]]
    images: list[str | Path | bytes] | None = None
    max_new_tokens: int
    temperature: float = 1.0
    pixel_values: list[PixelValues | None] | None = None
    range: list[ValueRange | None] | None = None

    @model_validator(mode="after")
    def _check_value_images(self) -> "VLMInput":
        check_aligned(self.images, "pixel_values", self.pixel_values)
        check_aligned(self.images, "range", self.range)
        if isinstance(self.prompt, list):
            for index, message in enumerate(self.prompt):
                content = message.get("content")
                if not isinstance(content, list):
                    continue
                for position, part in enumerate(content):
                    if isinstance(part, dict) and part.get("type") == "image_url":
                        _check_image_part(part, f"prompt[{index}].content[{position}]")
        return self

    @field_serializer("prompt", when_used="json")
    def _write_value_images(
        self, prompt: str | list[dict[str, Any]], info: SerializationInfo
    ) -> str | list[dict[str, Any]]:
        """Write the numbers of the pixel values and of the range of each image of a message exactly (DATA-66).

        In JSON, a whole number beyond ±(2⁵³ − 1) is the string of its digits, as in the other fields.
        The messages are written from a copy: the prompt of the call, which a model reads, stays as
        it is.
        """
        if not isinstance(prompt, list):
            return prompt
        messages: list[dict[str, Any]] = []
        for message in prompt:
            content = message.get("content")
            if isinstance(content, list):
                message = {**message, "content": [_write_image_part(part, info.by_alias) for part in content]}
            messages.append(message)
        return messages


class VLMOutput(_BaseModel):
    """Output for vision-language model generation.

    Attributes:
        generated_text: Generated text.
        usage: Usage metadata.
        generation_config: Configuration used for the generation.
        media: What the server read of each image, those of ``images`` and then those of the messages,
            in order: the range taken and the size read of a value image. ``None`` from a model that
            does not say it.
    """

    generated_text: str
    usage: UsageInfo
    generation_config: dict[str, Any] = {}
    media: list[ImageRead] | None = None


def _write_image_part(part: Any, by_alias: bool | None) -> Any:
    """A copy of the content part of an image whose pixel values and range are written for JSON, exactly."""
    if not isinstance(part, dict) or part.get("type") != "image_url":
        return part
    written = dict(part)
    if part.get("pixel_values") is not None:
        pixel_values = PixelValues.model_validate(part["pixel_values"])
        written["pixel_values"] = pixel_values.model_dump(mode="json", by_alias=bool(by_alias))
    if part.get("range") is not None:
        written["range"] = _RANGE.dump_python(_RANGE.validate_python(part["range"]), mode="json")
    return written


def _check_image_part(part: dict[str, Any], where: str) -> None:
    """Check the pixel values and the range that the image of a message carries beside its ``image_url``."""
    checks = (("pixel_values", PixelValues.model_validate), ("range", _RANGE.validate_python))
    for key, check in checks:
        if part.get(key) is None:
            continue
        try:
            check(part[key])
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(loc) for loc in (key, *error['loc']))}: {error['msg']}" for error in exc.errors()
            )
            raise ValueError(f"{where}: {details}") from None
