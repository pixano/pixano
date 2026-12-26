# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""What a measurement was made on: machine, software, media tools, corpus and recorder.

A number without its setup cannot be compared with the next one. Everything that can move a
measurement is recorded next to it: the hardware and whether it runs on battery, the disks, the
display rate (a browser paints at the display's rate), the exact code and locks, the versions of
Lance and ffmpeg, the codecs of the corpus, and how the recorder that produced it ran.
"""

import json
import os
import platform
import plistlib
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path
from typing import Any

from .corpus.manifest import read_manifest, sha256_file
from .corpus.mp4 import layout as mp4_layout
from .corpus.recorder import recorder
from .paths import bench_home, repo_root


_PACKAGES = ("pixano", "lancedb", "pylance", "pyarrow", "numpy", "psutil", "playwright", "boto3")
_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"


def _out(command: list[str], timeout: float = 20) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


def _sysctl(name: str) -> str:
    return _out(["sysctl", "-n", name])


def host() -> dict[str, Any]:
    """Describe the machine: model, cores, memory, OS, power and thermal state, display."""
    info: dict[str, Any] = {"platform": platform.platform(), "machine": platform.machine()}
    if sys.platform == "darwin":
        info.update(
            {
                "model": _sysctl("hw.model"),
                "cpu": _sysctl("machdep.cpu.brand_string"),
                "cores": _sysctl("hw.ncpu"),
                "performance_cores": _sysctl("hw.perflevel0.physicalcpu"),
                "efficiency_cores": _sysctl("hw.perflevel1.physicalcpu"),
                "memory_bytes": int(_sysctl("hw.memsize") or 0),
                "macos": _out(["sw_vers", "-productVersion"]),
                "power": _out(["pmset", "-g", "batt"]).splitlines()[:2],
                "thermal": _out(["pmset", "-g", "therm"]).splitlines()[-3:],
            }
        )
        try:
            displays = json.loads(_out(["system_profiler", "SPDisplaysDataType", "-json"], timeout=60) or "{}")
            info["displays"] = [
                {"name": d.get("_name"), "resolution": d.get("_spdisplays_resolution")}
                for gpu in displays.get("SPDisplaysDataType", [])
                for d in gpu.get("spdisplays_ndrvs", [])
            ]
            info["gpu"] = [gpu.get("sppci_model") for gpu in displays.get("SPDisplaysDataType", [])]
        except json.JSONDecodeError:
            pass
    else:
        info["cores"] = os.cpu_count()
    return info


def disk(path: Path) -> dict[str, Any]:
    """Describe the volume a path lives on (file system, solid state, protocol, free space)."""
    path = path if path.exists() else path.parent
    usage = shutil.disk_usage(path)
    result: dict[str, Any] = {"path": str(path), "free_bytes": usage.free, "total_bytes": usage.total}
    if sys.platform == "darwin":
        device = _out(["df", str(path)]).splitlines()[-1].split()[0] if _out(["df", str(path)]) else ""
        raw = subprocess.run(["diskutil", "info", "-plist", device], capture_output=True).stdout if device else b""
        if raw:
            plist = plistlib.loads(raw)
            result.update(
                {
                    "filesystem": plist.get("FilesystemType"),
                    "solid_state": plist.get("SolidState"),
                    "protocol": plist.get("BusProtocol"),
                    "internal": plist.get("Internal"),
                }
            )
    return result


def _git(*args: str) -> str:
    return _out(["git", "-C", str(repo_root()), *args])


def software() -> dict[str, Any]:
    """Describe the code: commit, local changes, locks, package versions, media tools, Chrome."""
    versions: dict[str, str | None] = {}
    for package in _PACKAGES:
        try:
            versions[package] = metadata.version(package)
        except metadata.PackageNotFoundError:
            versions[package] = None
    root = repo_root()
    harness_lock = root / "benchmarks" / "lerobot_video" / "uv.lock"
    ffmpeg = _out(["ffmpeg", "-version"]).splitlines()
    return {
        "python": sys.version.split()[0],
        "git_commit": _git("rev-parse", "HEAD"),
        "git_branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "local_changes": {
            "src": bool(_git("status", "--porcelain", "--", "src")),
            "ui": bool(_git("status", "--porcelain", "--", "ui")),
            "packages": bool(_git("status", "--porcelain", "--", "packages")),
        },
        "uv_lock_sha256": sha256_file(root / "uv.lock") if (root / "uv.lock").is_file() else None,
        "harness_lock_sha256": sha256_file(harness_lock) if harness_lock.is_file() else None,
        "packages": versions,
        "ffmpeg": ffmpeg[0] if ffmpeg else None,
        "ffmpeg_configuration": next((line for line in ffmpeg if line.startswith("configuration:")), None),
        "chrome": _out([_CHROME, "--version"]) if Path(_CHROME).exists() else None,
        "legacy_ui": legacy_ui_build(),
    }


def legacy_ui_build() -> dict[str, Any]:
    """Describe the built legacy app the server would serve, and whether it is older than its source."""
    root = repo_root()
    build = root / "src" / "pixano" / "api" / "legacy_dist"
    last_source = _git("log", "-1", "--format=%H %ct", "--", "ui/apps/pixano").split()
    if not build.is_dir():
        return {"present": False}
    files = sorted(p for p in build.rglob("*") if p.is_file())
    newest = max((p.stat().st_mtime for p in files), default=0.0)
    digest = sha256_file(build / "index.html") if (build / "index.html").is_file() else None
    source_time = int(last_source[1]) if len(last_source) == 2 else 0
    return {
        "present": True,
        "files": len(files),
        "index_sha256": digest,
        "built_at": newest,
        "source_commit": last_source[0] if last_source else None,
        "source_committed_at": source_time,
        "stale": newest < source_time,
    }


def corpus(root: Path) -> dict[str, Any]:
    """Describe a derived corpus: its name, revision, codecs, and the box layout of its shards."""
    manifest = read_manifest(root)
    shards = sorted(p for p in (root / "videos").rglob("*.mp4"))
    return {
        "name": manifest["name"],
        "revision": manifest["revision"],
        "source": manifest["source"],
        "codecs": manifest["codecs"],
        "episodes": len(manifest["episodes"]),
        "shards": {str(p.relative_to(root)): mp4_layout(p) for p in shards[: len(manifest["video_keys"])]},
    }


def collect(
    corpus_root: Path | None = None, source: Path | None = None, extra_paths: tuple[Path, ...] = ()
) -> dict[str, Any]:
    """Collect the whole environment of a run.

    The recorder is read from ``source`` when given, else from the corpus manifest, which keeps the
    summary of the recording it was derived from.
    """
    paths = [bench_home(), *extra_paths]
    if corpus_root is not None:
        paths.append(corpus_root)
    recorder_summary: dict[str, Any] | None
    if source is not None:
        recorder_summary = recorder(source)
    else:
        recorder_summary = read_manifest(corpus_root).get("recorder") if corpus_root is not None else None
    return {
        "host": host(),
        "disks": {str(p): disk(p) for p in paths},
        "software": software(),
        "corpus": corpus(corpus_root) if corpus_root is not None else None,
        "recorder": recorder_summary,
    }
