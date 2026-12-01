# =====================================
# Copyright: CEA-LIST/DIASI/SIALV/LVA
# Author : pixano@cea.fr
# License: CECILL-C
# =====================================

"""Drive the served legacy app in Chrome on an ``extract`` dataset: first frame, seeks, playback, save.

The question: how does annotating a robotics episode feel today, in the app the server serves?
The legacy app plays only frames stored as JPEG rows (``sequence_frames``); a ``Video`` row is not
playable there (a sibling issue owns that), so reference-mode imports are not measured here.

One session opens records of an extract dataset and measures, as an annotator acts:

- **time to first frame**: from navigation until every view shows frame 0;
- **scrubs**: mouse drags on the timeline, slow and fast, forward and backward, and back and
  forth (:mod:`.scrub`), right after the episode opens (first pass) and again (second pass);
- **steps**: ``ArrowRight``/``ArrowLeft``, from the key press until every view shows the frame;
- **jumps**: a click on the timeline ruler, calibrated in two points, from the press until every
  view shows the new frame (which frame the ruler picked is recorded, not judged);
- **playback**: ``Space`` at the dataset's rate; a stall is a gap between two shown frames longer
  than two frame intervals; the app's own "Buffering" status is counted too;
- **save and reload**: draw a box (``r``, drag), close the tracking session (``t``, ``Enter``),
  confirm the form, save (``Ctrl``/``Cmd`` + ``s``) until "Saved"; then reload until every view
  shows frame 0 and the saved box (``#rect<bbox id>``) is on the canvas.

The probes (``probes.js``) read the Konva image of each view, without changing the app.
"""

import random
import re
import time
from pathlib import Path
from typing import Any

from ..measure.jsonl import MeasurementWriter
from .scrub import Geometry, run_scrubs


PROBES = Path(__file__).with_name("probes.js")
READY = """views => {
  const probe = window.__legacyBench;
  const painted = probe && probe.painted();
  return painted && views.every(v => painted[v] === 0) &&
    !document.querySelector('.bg-canvas.opacity-0');
}"""


def install(context) -> None:
    """Install the probes in every page of a browser context, and accept any dialog."""
    context.add_init_script(path=str(PROBES))


def open_record(page, base_url: str, dataset_id: str, record_id: str, views: list[str]) -> float:
    """Open a record's workspace; return the milliseconds until every view shows frame 0."""
    t0 = time.perf_counter()
    page.goto(f"{base_url}/#/explorer/{dataset_id}/workspace/{record_id}")
    page.wait_for_function(READY, arg=views, timeout=120_000)
    return (time.perf_counter() - t0) * 1000


def _press_and_wait(page, key: str, target: int | None, previous: int | None) -> dict[str, Any]:
    page.keyboard.press(key)
    return page.evaluate("([t, p]) => window.__legacyBench.waitShown(t, p)", [target, previous])


def _shown(page) -> int:
    painted = page.evaluate("() => window.__legacyBench.painted()")
    return min(painted.values())


def _ruler_box(page) -> dict[str, float]:
    # The ruler row has a label gutter on its left with the same class; the time ruler is the wider.
    rulers = page.locator("div.bg-timeline-ruler")
    boxes = [box for box in (rulers.nth(i).bounding_box() for i in range(rulers.count())) if box]
    assert boxes, "the timeline ruler is not visible"
    return max(boxes, key=lambda b: b["width"])


def geometry(page, length: int) -> Geometry:
    """The timeline's mapping of x to a frame: ``timelineGeometry.ts``, 12 px of padding each side."""
    box = _ruler_box(page)
    return Geometry(box["x"], box["y"], box["width"], box["height"], 12.0, length - 1)


HOVER_FRAME = r"""() => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(() => {
  const rulers = [...document.querySelectorAll("div.bg-timeline-ruler")];
  const ruler = rulers.sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width)[0];
  const texts = ruler ? [...ruler.querySelectorAll("div")].map((d) => d.textContent.trim()) : [];
  const text = texts.find((t) => /^#\d+/.test(t));
  resolve(text ? Number(/^#(\d+)/.exec(text)[1]) : null);
})))"""


def checked_geometry(page, length: int, attempts: int = 40) -> Geometry:
    """The timeline's mapping, once the app agrees with it: the frame its hover label names at two x.

    Right after a workspace opens, the layout can still move; the mapping is read again until the
    app names the frames it predicts.
    """
    for _ in range(attempts):
        mapping = geometry(page, length)
        checks = [round(0.25 * mapping.last), round(0.75 * mapping.last)]
        named = []
        for frame in checks:
            page.mouse.move(mapping.x(frame), mapping.y)
            named.append(page.evaluate(HOVER_FRAME))
        if named == checks:
            return mapping
        time.sleep(0.25)
    raise RuntimeError(f"the timeline does not map x as expected: hover names {named} for {checks}")


PRESS_WAIT = "t => window.__legacyBench.waitShown(t, null)"


def _ruler_calibration(page) -> dict[str, float]:
    box = _ruler_box(page)
    points = []
    for fraction in (0.1, 0.9):
        x = box["x"] + fraction * box["width"]
        previous = _shown(page)
        page.mouse.click(x, box["y"] + box["height"] / 2)
        shown = page.evaluate("p => window.__legacyBench.waitShown(null, p)", previous)
        points.append((x, shown["frame"]))
    (x1, f1), (x2, f2) = points
    return {"x1": x1, "f1": f1, "x2": x2, "f2": f2, "y": box["y"] + box["height"] / 2, "left": box["x"]}


def _jump(page, calibration: dict[str, float], target: int, previous: int) -> dict[str, Any]:
    slope = (calibration["x2"] - calibration["x1"]) / (calibration["f2"] - calibration["f1"])
    x = calibration["x1"] + (target - calibration["f1"]) * slope
    page.mouse.click(x, calibration["y"])
    return page.evaluate("([p]) => window.__legacyBench.waitShown(null, p)", [previous])


def _draw_box(page, view: str) -> None:
    """Draw one box on ``view`` and confirm it, until the save button offers the staged changes."""
    page.keyboard.press("r")
    corners = page.evaluate(
        """view => {
          const stage = window.Konva.stages[0];
          const group = stage.findOne('#active-' + view);
          const image = stage.findOne('#image-' + view);
          const t = group.getAbsoluteTransform();
          const r = stage.container().getBoundingClientRect();
          const w = image.width(), h = image.height();
          const a = t.point({x: w * 0.3, y: h * 0.3}), b = t.point({x: w * 0.6, y: h * 0.6});
          return [r.left + a.x, r.top + a.y, r.left + b.x, r.top + b.y];
        }""",
        view,
    )
    page.mouse.move(corners[0], corners[1])
    page.mouse.down()
    page.mouse.move(corners[2], corners[3], steps=10)
    page.mouse.up()
    page.keyboard.press("t")
    page.keyboard.press("Enter")
    page.get_by_role("button", name="Confirm").click()
    page.get_by_role("button", name=re.compile(r"^Save \d+$")).wait_for(timeout=30_000)


def _save(page) -> tuple[str, float]:
    """Save with the keyboard; return the saved bbox id and the milliseconds until "Saved"."""
    t0 = time.perf_counter()
    with page.expect_request(lambda r: r.method == "POST" and r.url.endswith("/bboxes")) as request:
        page.keyboard.press("ControlOrMeta+s")
    page.get_by_role("status").filter(has_text="Saved").wait_for(timeout=60_000)
    return str(request.value.post_data_json["id"]), (time.perf_counter() - t0) * 1000


def run_session(
    page,
    base_url: str,
    dataset_id: str,
    records: list[dict[str, Any]],
    writer: MeasurementWriter,
    *,
    views: list[str],
    fps: float,
    seeks: int = 200,
    plays: int = 2,
    play_episodes: int = 2,
    saves: int = 20,
    scrub_episodes: int = 2,
    scrub_passes: int = 2,
    traces: list[dict[str, Any]] | None = None,
    seed: int = 0,
) -> dict[str, Any]:
    """Run one session on the legacy app over ``records`` (``{"id", "episode_index", "length"}``).

    The first ``scrub_episodes`` records are scrubbed ``scrub_passes`` times; the raw traces are
    appended to ``traces``.
    """
    traces = traces if traces is not None else []
    rng = random.Random(seed)
    page.on("dialog", lambda dialog: dialog.accept())
    totals = {"seeks": 0, "timeouts": 0, "step_wrong_frames": 0, "saves": 0, "reload_missing_boxes": 0}
    totals.update(
        {
            "scrubs": 0,
            "scrub_not_settled": 0,
            "scrub_wrong_final": 0,
            "scrub_disturbed": 0,
            "scrub_dropped": 0,
            "geometry_mismatches": 0,
        }
    )
    issues: list[str] = []
    per_record = -(-seeks // len(records))
    saves_per_record = -(-saves // len(records))
    for position, record in enumerate(records):
        labels = {"episode": record["episode_index"]}
        writer.emit(
            "legacy.first_frame_ms", open_record(page, base_url, dataset_id, record["id"], views), "ms", **labels
        )
        length = int(record["length"])
        current = 0
        mapping = checked_geometry(page, length)
        if position < scrub_episodes and scrub_passes:
            found = run_scrubs(
                page,
                "window.__legacyBench",
                lambda: checked_geometry(page, length),
                writer,
                press_wait=PRESS_WAIT,
                passes=scrub_passes,
                labels=labels,
                traces=traces,
            )
            for key, value in found.items():
                totals[key] += value
            current = _shown(page)
        if per_record:
            calibration = _ruler_calibration(page)
            for x, frame in ((calibration["x1"], calibration["f1"]), (calibration["x2"], calibration["f2"])):
                if mapping.frame(x) != frame:
                    totals["geometry_mismatches"] += 1
                    mapped = mapping.frame(x)
                    issues.append(f"episode {record['episode_index']}: x {x:.1f} shows {frame}, mapped {mapped}")
            current = int(calibration["f2"])
            low = max(0, int(min(calibration["f1"], calibration["f2"])))
            high = min(length - 1, int(max(calibration["f1"], calibration["f2"])))
        for index in range(per_record):
            if index % 2 == 0:
                key = "ArrowRight" if current + 1 < length else "ArrowLeft"
                target = current + 1 if key == "ArrowRight" else current - 1
                shown = _press_and_wait(page, key, target, current)
                kind = "step"
                if shown["frame"] != target:
                    totals["step_wrong_frames"] += 1
                    issues.append(f"episode {record['episode_index']} step to {target}: shown {shown}")
            else:
                target = rng.choice([f for f in range(low, high + 1) if abs(f - current) > 1])
                shown = _jump(page, calibration, target, current)
                kind = "jump"
            totals["seeks"] += 1
            if shown["ms"] is None:
                totals["timeouts"] += 1
                issues.append(f"episode {record['episode_index']} {kind} to {target}: timed out, {shown}")
            writer.emit("legacy.seek_ms", shown["ms"], "ms", kind=kind, target=target, shown=shown["frame"], **labels)
            current = shown["frame"] if shown["frame"] is not None else current
        for _ in range(plays if position < play_episodes else 0):
            page.keyboard.press("Home")
            page.evaluate("() => window.__legacyBench.waitShown(0, null)")
            statuses0 = page.evaluate("() => window.__legacyBench.statuses.length")
            page.keyboard.press("Space")
            samples = page.evaluate("s => window.__legacyBench.trace(s)", length / fps)
            page.keyboard.press("Space")
            frames = [frame for _, frame in samples]
            changes = [t for (t, f), (_, g) in zip(samples[1:], samples) if f != g]
            gaps = [b - a for a, b in zip(changes, changes[1:])]
            interval = 1000 / fps
            stalls = [gap for gap in gaps if gap > 2 * interval]
            seconds = (samples[-1][0] - samples[0][0]) / 1000 if len(samples) > 1 else 0
            statuses = page.evaluate("n => window.__legacyBench.statuses.slice(n)", statuses0)
            buffering = sum(1 for status in statuses if status["text"].startswith("Buffering"))
            writer.emit("legacy.stalls_per_min", len(stalls) / max(seconds / 60, 1e-9), "1/min", **labels)
            writer.emit("legacy.stall_ms", sum(gap - interval for gap in stalls), "ms", **labels)
            writer.emit("legacy.max_gap_ms", max(gaps) if gaps else None, "ms", **labels)
            writer.emit("legacy.frames_advanced", (max(frames) if frames else 0), "count", **labels)
            writer.emit("legacy.effective_fps", len(changes) / seconds if seconds else None, "frame/s", **labels)
            writer.emit("legacy.buffering_statuses", buffering, "count", **labels)
        for _ in range(saves_per_record):
            page.keyboard.press("Home")
            page.evaluate("() => window.__legacyBench.waitShown(0, null)")
            _draw_box(page, views[0])
            bbox_id, save_ms = _save(page)
            writer.emit("legacy.save_ms", save_ms, "ms", **labels)
            t2 = time.perf_counter()
            page.reload()
            page.wait_for_function(READY, arg=views, timeout=120_000)
            found = page.wait_for_function(
                "id => window.Konva.stages[0].findOne('#rect' + id)", arg=bbox_id, timeout=30_000
            )
            writer.emit("legacy.reload_ms", (time.perf_counter() - t2) * 1000, "ms", **labels)
            totals["saves"] += 1
            totals["reload_missing_boxes"] += int(not found)
    for key, value in totals.items():
        writer.emit(f"legacy.{key}", value, "count")
    for issue in issues[:30]:
        writer.emit("legacy.issue", 1, "count", issue=issue)
    return {**totals, "issues": issues[:30]}
