/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  bufferWatermarksOf,
  homeShortcutIsTaken,
  resolveNextPlaybackFrame,
} from "$lib/utils/videoPlayback";

/**
 * Today's watermarks of the buffering (`getBufferWatermarks`,
 * `ui/apps/pixano/src/components/workspace/VideoPlayer/VideoControls.svelte`).
 */
function todayBufferWatermarks(videoSpeed: number): { lowFrames: number; highFrames: number } {
  const frameDurationMs = Math.max(videoSpeed, 1);
  const lowFrames = Math.min(120, Math.max(2, Math.round((0.8 * 1000) / frameDurationMs)));
  const highFrames = Math.min(
    240,
    Math.max(8, lowFrames + 1, Math.round((2.5 * 1000) / frameDurationMs)),
  );
  return { lowFrames, highFrames };
}

describe("bufferWatermarksOf", () => {
  it("gives today's watermarks with no limit", () => {
    expect(bufferWatermarksOf(100)).toEqual({ lowFrames: 8, highFrames: 25 });
    expect(bufferWatermarksOf(33)).toEqual({ lowFrames: 24, highFrames: 76 });
    // The bounds in frames: at 1 frame a second, and at 1 ms a frame or less.
    expect(bufferWatermarksOf(1000)).toEqual({ lowFrames: 2, highFrames: 8 });
    expect(bufferWatermarksOf(1)).toEqual({ lowFrames: 120, highFrames: 240 });
    expect(bufferWatermarksOf(0)).toEqual({ lowFrames: 120, highFrames: 240 });
    for (let videoSpeed = -5; videoSpeed <= 2000; videoSpeed++) {
      expect(bufferWatermarksOf(videoSpeed)).toEqual(todayBufferWatermarks(videoSpeed));
      expect(bufferWatermarksOf(videoSpeed, Number.POSITIVE_INFINITY)).toEqual(
        todayBufferWatermarks(videoSpeed),
      );
    }
  });

  it("lowers the high watermark to a limit of 16 frames at 33 ms a frame, the low one keeping its share", () => {
    const limited = bufferWatermarksOf(33, 16);
    expect(limited.highFrames).toBe(16);
    expect(limited.lowFrames).toBe(Math.floor((16 * 24) / 76));
    expect(limited.lowFrames).toBe(5);
  });

  it("keeps the watermarks under a limit that they do not reach", () => {
    expect(bufferWatermarksOf(33, 76)).toEqual({ lowFrames: 24, highFrames: 76 });
    expect(bufferWatermarksOf(100, 400)).toEqual({ lowFrames: 8, highFrames: 25 });
  });

  it("keeps the low watermark below the high one under any limit, and waits for one frame at least", () => {
    for (const videoSpeed of [1, 10, 33, 100, 1000]) {
      for (const limit of [0, 0.5, 1, 2, 3, 7, 15.9, 100]) {
        const { lowFrames, highFrames } = bufferWatermarksOf(videoSpeed, limit);
        expect(highFrames).toBeGreaterThanOrEqual(1);
        expect(highFrames).toBeLessThanOrEqual(Math.max(1, Math.floor(limit)));
        expect(lowFrames).toBeGreaterThanOrEqual(0);
        expect(lowFrames).toBeLessThan(highFrames);
      }
    }
    expect(bufferWatermarksOf(33, 0)).toEqual({ lowFrames: 0, highFrames: 1 });
  });

  it("keeps the low watermark at one frame at least under a limit of 2 or 3 frames, so that the playback still pauses to buffer", () => {
    // Such as one view of 3840 × 2160 float64 frames that the worker keeps in its memory only.
    for (const videoSpeed of [33, 40, 100, 1000]) {
      expect(bufferWatermarksOf(videoSpeed, 2)).toEqual({ lowFrames: 1, highFrames: 2 });
      expect(bufferWatermarksOf(videoSpeed, 3)).toEqual({ lowFrames: 1, highFrames: 3 });
    }
    // A limit of one frame leaves no room below it: the playback waits for each frame as it goes.
    expect(bufferWatermarksOf(33, 1)).toEqual({ lowFrames: 0, highFrames: 1 });
  });
});

describe("resolveNextPlaybackFrame", () => {
  it("advances by one frame before the end", () => {
    expect(resolveNextPlaybackFrame(3, 10, false)).toEqual({ action: "seek", frame: 4 });
    expect(resolveNextPlaybackFrame(9, 10, true)).toEqual({ action: "seek", frame: 10 });
  });

  it("stops on the last frame when not looping", () => {
    expect(resolveNextPlaybackFrame(10, 10, false)).toEqual({ action: "stop" });
  });

  it("wraps to frame 0 as a step of its own when looping", () => {
    expect(resolveNextPlaybackFrame(10, 10, true)).toEqual({ action: "seek", frame: 0 });
    // A two-frame clip then shows frame 0 for a full interval before frame 1.
    expect(resolveNextPlaybackFrame(0, 1, true)).toEqual({ action: "seek", frame: 1 });
  });
});

describe("homeShortcutIsTaken", () => {
  const element = (role: string | null) => ({
    closest: (selector: string) => (role && selector.includes(role) ? {} : null),
  });

  it("yields to a handler that already consumed the key", () => {
    expect(homeShortcutIsTaken({ defaultPrevented: true, target: null })).toBe(true);
  });

  it("yields to a slider thumb", () => {
    expect(
      homeShortcutIsTaken({ defaultPrevented: false, target: element("slider") as never }),
    ).toBe(true);
  });

  it("handles Home elsewhere", () => {
    expect(homeShortcutIsTaken({ defaultPrevented: false, target: element(null) as never })).toBe(
      false,
    );
    expect(homeShortcutIsTaken({ defaultPrevented: false, target: null })).toBe(false);
  });
});
