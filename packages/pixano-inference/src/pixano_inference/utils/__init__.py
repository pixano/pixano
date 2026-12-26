# =================================
# Copyright: CEA-LIST/DIASI/SIALV
# Author : pixano@cea.fr
# License: CECILL-C
# =================================

# ruff: noqa: F401
# ruff: noqa: D104

from .gpu import detect_num_gpus, get_gpu_details
from .media import (
    ReadImage,
    VideoReader,
    convert_string_to_image,
    convert_string_video_to_bytes_or_path,
    decode_rle_to_mask,
    is_base64_image,
    is_base64_media,
    is_base64_video,
    list_frames,
    read_image,
)
from .package import assert_package_installed, is_package_installed
from .url import is_url
from .value_images import automatic_range, gray_levels, holds_no_value
