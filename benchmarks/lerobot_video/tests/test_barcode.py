# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

import io

import numpy as np
import pytest
from lerobot_video_bench.accuracy.barcode import decode, encode
from PIL import Image


@pytest.mark.parametrize("frame,camera", [(0, 0), (1, 1), (613, 2), (1559, 3), (65535, 3)])
def test_round_trip(frame, camera):
    assert decode(encode(frame, camera)) == (frame, camera)


def test_survives_jpeg_and_downscaling():
    image = encode(1234, 2, 640, 480)
    buffer = io.BytesIO()
    Image.fromarray(image).save(buffer, format="JPEG", quality=60)
    compressed = np.asarray(Image.open(buffer).convert("L"))
    assert decode(compressed) == (1234, 2)
    small = np.asarray(Image.fromarray(compressed).resize((96, 72), Image.BILINEAR))
    assert decode(small) == (1234, 2)


def test_unreadable_images_give_none():
    assert decode(np.full((480, 640), 128, dtype=np.uint8)) is None
    flipped = 255 - encode(10, 1)
    assert decode(flipped) is None


def test_rejects_values_out_of_range():
    with pytest.raises(ValueError):
        encode(1 << 16, 0)
    with pytest.raises(ValueError):
        encode(0, 4)
