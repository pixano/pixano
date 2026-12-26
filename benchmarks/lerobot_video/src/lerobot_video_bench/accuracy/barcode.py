# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""A barcode drawn in every frame of the probe corpus: the frame's index and its camera.

Neighbouring frames of a real recording can look alike, so matching a frame by its look says
"this frame or its neighbour". A barcode says which frame it is, after H.264, after JPEG, after a
browser's decoder and colour conversion: big blocks, two levels far apart, a threshold set by two
reference blocks, and a parity bit.

Layout: a 6x4 grid of cells. Cells 0-15 hold the frame index (least significant bit first),
16-17 the camera, 18 the even parity of 0-17, 19 a white reference, 20 a black reference, 21-23
the fixed marker 1-0-1.
"""

import numpy as np


COLS, ROWS = 6, 4
LOW, HIGH = 32, 224
FRAME_BITS, CAMERA_BITS = 16, 2
_PARITY, _WHITE, _BLACK = 18, 19, 20
_MARKER = {21: 1, 22: 0, 23: 1}


def _cells(height: int, width: int) -> list[tuple[int, int, int, int]]:
    rows = np.linspace(0, height, ROWS + 1).astype(int)
    cols = np.linspace(0, width, COLS + 1).astype(int)
    return [(rows[r], rows[r + 1], cols[c], cols[c + 1]) for r in range(ROWS) for c in range(COLS)]


def _bits(frame: int, camera: int) -> list[int]:
    if not 0 <= frame < 1 << FRAME_BITS or not 0 <= camera < 1 << CAMERA_BITS:
        raise ValueError(f"frame {frame} or camera {camera} out of range")
    payload = [(frame >> i) & 1 for i in range(FRAME_BITS)] + [(camera >> i) & 1 for i in range(CAMERA_BITS)]
    bits = payload + [sum(payload) % 2, 1, 0]
    return bits + [_MARKER[i] for i in sorted(_MARKER)]


def encode(frame: int, camera: int, width: int = 640, height: int = 480) -> np.ndarray:
    """Return the grayscale frame (``uint8``, ``height x width``) carrying a frame index and a camera."""
    image = np.empty((height, width), dtype=np.uint8)
    for bit, (top, bottom, left, right) in zip(_bits(frame, camera), _cells(height, width)):
        image[top:bottom, left:right] = HIGH if bit else LOW
    return image


def decode(gray: np.ndarray) -> tuple[int, int] | None:
    """Read ``(frame, camera)`` back from a grayscale image of any size; ``None`` if unreadable."""
    height, width = gray.shape[:2]
    means = []
    for top, bottom, left, right in _cells(height, width):
        dy, dx = (bottom - top) // 4, (right - left) // 4
        means.append(float(gray[top + dy : bottom - dy, left + dx : right - dx].mean()))
    white, black = means[_WHITE], means[_BLACK]
    if white - black < 64:
        return None
    threshold = (white + black) / 2
    bits = [1 if value > threshold else 0 for value in means]
    if any(bits[i] != expected for i, expected in _MARKER.items()):
        return None
    payload = bits[: FRAME_BITS + CAMERA_BITS]
    if sum(payload) % 2 != bits[_PARITY]:
        return None
    frame = sum(bit << i for i, bit in enumerate(payload[:FRAME_BITS]))
    camera = sum(bit << i for i, bit in enumerate(payload[FRAME_BITS:]))
    return frame, camera
