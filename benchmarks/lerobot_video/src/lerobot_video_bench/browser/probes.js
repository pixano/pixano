/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

// Probes injected into the legacy app before it loads (Playwright init script). They read, without
// changing the app, which frame each view's canvas image shows: the Konva image of a view has the id
// "image-<view>" and the name "<view>_<frame>" (Canvas2D.svelte). The image it replaces stays on the
// canvas for a moment as "image-prev-<view>-<n>"; it is not a view. An input's time is taken in a
// capture listener, before the app's own handlers; a frame counts as shown at the animation frame
// after the image changed, when Konva draws its layer.
(() => {
  "use strict";
  const probe = { lastInput: null, statuses: [] };

  const record = (event) => {
    probe.lastInput = { type: event.type, key: event.key || null, t: performance.now() };
  };
  window.addEventListener("keydown", record, { capture: true });
  window.addEventListener("pointerdown", record, { capture: true });
  // While a scrub is traced, a pointer capture lost (the drag ends without a release).
  window.addEventListener(
    "lostpointercapture",
    () => {
      if (probe.scrubTrace) probe.scrubTrace.lost.push(performance.now());
    },
    { capture: true },
  );
  // While a scrub is traced, every pointer event, as the harness's player records them.
  for (const type of ["pointerdown", "pointermove", "pointerup"]) {
    window.addEventListener(
      type,
      (event) => {
        if (probe.scrubTrace) probe.scrubTrace.inputs.push({ type, t: performance.now(), x: event.clientX, y: event.clientY });
      },
      { capture: true },
    );
  }

  const watchStatus = () => {
    new MutationObserver(() => {
      for (const node of document.querySelectorAll('[role="status"]')) {
        const text = node.textContent.trim();
        if (text) probe.statuses.push({ text, t: performance.now() });
      }
    }).observe(document.documentElement, { subtree: true, childList: true, characterData: true });
  };
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watchStatus);
  else watchStatus();

  const isViewImage = (node) => node.id().startsWith("image-") && !node.id().startsWith("image-prev-");

  probe.views = () => {
    const stage = window.Konva && window.Konva.stages && window.Konva.stages[0];
    if (!stage) return [];
    return stage
      .find(isViewImage)
      .map((node) => node.id().slice("image-".length))
      .sort();
  };

  probe.painted = () => {
    const stage = window.Konva && window.Konva.stages && window.Konva.stages[0];
    if (!stage) return null;
    const result = {};
    for (const node of stage.find(isViewImage)) {
      const name = node.name() || "";
      const cut = name.lastIndexOf("_");
      result[node.id().slice("image-".length)] = cut >= 0 ? Number(name.slice(cut + 1)) : null;
    }
    return result;
  };

  const nextAnimationFrame = () => new Promise((resolve) => requestAnimationFrame(resolve));

  // Wait until every view shows `target` (or, when target is null, the same new frame, different
  // from `previous`, stable for two animation frames). Returns the time from the last input.
  probe.waitShown = async (target, previous, timeoutMs = 15000) => {
    const start = probe.lastInput ? probe.lastInput.t : performance.now();
    const deadline = performance.now() + timeoutMs;
    let stableFor = 0;
    let last = null;
    while (performance.now() < deadline) {
      await nextAnimationFrame();
      const painted = probe.painted();
      const frames = painted ? Object.values(painted) : [];
      const same = frames.length > 0 && frames.every((f) => f === frames[0]);
      if (same && target !== null && frames[0] === target) {
        await nextAnimationFrame();
        return { ms: performance.now() - start, frame: target };
      }
      if (same && target === null && frames[0] !== previous) {
        stableFor = frames[0] === last ? stableFor + 1 : 1;
        last = frames[0];
        if (stableFor >= 2) return { ms: performance.now() - start, frame: frames[0] };
      }
    }
    return { ms: null, frame: null, painted: probe.painted() };
  };

  // Sample the frame shown in each view for `seconds`; report the gaps between changes.
  probe.trace = async (seconds) => {
    const samples = [];
    const end = performance.now() + seconds * 1000;
    while (performance.now() < end) {
      await nextAnimationFrame();
      const painted = probe.painted();
      samples.push([performance.now(), painted ? Math.min(...Object.values(painted)) : null]);
    }
    return samples;
  };

  // Trace a scrub: each change of the frame a view shows, at the animation frame it is drawn.
  let traced = { views: [], last: {}, changed: {} };
  const traceLoop = () => {
    if (!probe.scrubTrace) return;
    const now = performance.now();
    const painted = probe.painted() || {};
    traced.views.forEach((view, index) => {
      if (painted[view] !== traced.last[view]) {
        probe.scrubTrace.shown.push([now, index, painted[view]]);
        traced.changed[view] = now;
      }
    });
    traced.last = painted;
    requestAnimationFrame(traceLoop);
  };

  probe.scrubStart = () => {
    const painted = probe.painted() || {};
    const views = probe.views();
    traced = { views, last: painted, changed: {} };
    probe.scrubTrace = { t0: performance.now(), inputs: [], shown: [], lost: [] };
    requestAnimationFrame(traceLoop);
    return views.map((view) => painted[view]);
  };

  probe.scrubStop = () => {
    const trace = probe.scrubTrace;
    probe.scrubTrace = null;
    return { ...trace, views: traced.views };
  };

  // After a drag: wait until every view shows `target`; return when the last one changed to it
  // (page clock; 0 when none changed during the trace). The harness counts from its own release.
  probe.settle = async (target, timeoutMs = 15000) => {
    const deadline = performance.now() + timeoutMs;
    while (performance.now() < deadline) {
      await nextAnimationFrame();
      const painted = probe.painted() || {};
      if (traced.views.length && traced.views.every((view) => painted[view] === target)) {
        await nextAnimationFrame();
        return { frame: target, at: Math.max(0, ...traced.views.map((view) => traced.changed[view] || 0)) };
      }
    }
    return { frame: null, at: null, painted: probe.painted() };
  };

  window.__legacyBench = probe;
})();
