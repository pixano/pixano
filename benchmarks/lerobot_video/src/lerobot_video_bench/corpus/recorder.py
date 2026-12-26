# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""How the recorder that produced a recording ran, read from its provenance files.

PM-101 asks for the recorder's concurrency next to every measurement: how many camera encoders
ran at once and how far behind they fell. The lab's recorder writes it per episode under
``dorsal/provenance``. Camera serial numbers are left out: they identify hardware and say nothing
about speed.
"""

import json
from pathlib import Path
from typing import Any


def recorder(source: Path | None) -> dict[str, Any]:
    """Summarize how the recorder ran (cameras, encode times, backlog), without camera serials."""
    if source is None:
        return {}
    provenance = sorted((source / "dorsal" / "provenance").glob("*.json"))
    if not provenance:
        return {"provenance": False}
    episodes = []
    for path in provenance:
        payload = json.loads(path.read_text(encoding="utf-8"))
        cameras = {
            name: {key: value for key, value in camera.items() if key != "serial"}
            for name, camera in (payload.get("cameras") or {}).items()
        }
        episodes.append(
            {
                "episode_index": payload.get("episode_index"),
                "length": payload.get("length"),
                "fps": payload.get("fps"),
                "stop_reason": payload.get("stop_reason"),
                "cameras": cameras,
                "concurrent_camera_encoders": len(cameras),
                "software": payload.get("software"),
            }
        )
    return {
        "provenance": True,
        "episodes": episodes,
        "writer_lock_present": (source / "dorsal" / "writer.lock").exists(),
    }
