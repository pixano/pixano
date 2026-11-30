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

  window.__legacyBench = probe;
})();
