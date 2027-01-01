/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import {
  HIGH_BUFFER_SECONDS,
  LOW_BUFFER_SECONDS,
  MAX_HIGH_BUFFER_FRAMES,
  MAX_LOW_BUFFER_FRAMES,
  MIN_FRAME_DURATION_MS,
  MIN_HIGH_BUFFER_FRAMES,
  MIN_LOW_BUFFER_FRAMES,
  MS_PER_SECOND,
} from "$lib/constants/videoFrameConstants";

export type PlaybackStep = { action: "stop" } | { action: "seek"; frame: number };

/** The frames ready ahead of the frame shown by which the playback buffers. */
export interface BufferWatermarks {
  /** Under this many frames ready ahead, the playback pauses to buffer. */
  readonly lowFrames: number;
  /** It then buffers until this many frames are ready ahead, and plays on. */
  readonly highFrames: number;
}

/**
 * The frames ahead by which the playback buffers, at `frameDurationMs` milliseconds a frame: 0.8 s
 * and 2.5 s of frames, each within its bounds in frames.
 *
 * Under `aheadLimit`, the most frames ahead that the browser can hold for the playback to wait for
 * (UI-104), the high watermark is that limit, one frame at least, and the low one keeps its share
 * of it, below it, so that the playback still pauses before it runs out of frames: one frame at
 * least where the high watermark is 2 or more, since the playback, which pauses under the low
 * watermark, would never pause under 0.
 *
 * @param aheadLimit - The most frames ahead to wait for; none by default.
 */
export function bufferWatermarksOf(
  frameDurationMs: number,
  aheadLimit = Number.POSITIVE_INFINITY,
): BufferWatermarks {
  const duration = Math.max(frameDurationMs, MIN_FRAME_DURATION_MS);
  const lowFrames = Math.min(
    MAX_LOW_BUFFER_FRAMES,
    Math.max(MIN_LOW_BUFFER_FRAMES, Math.round((LOW_BUFFER_SECONDS * MS_PER_SECOND) / duration)),
  );
  const highFrames = Math.min(
    MAX_HIGH_BUFFER_FRAMES,
    Math.max(
      MIN_HIGH_BUFFER_FRAMES,
      lowFrames + 1,
      Math.round((HIGH_BUFFER_SECONDS * MS_PER_SECOND) / duration),
    ),
  );
  if (!(aheadLimit < highFrames)) return { lowFrames, highFrames };

  const limitedHigh = Math.max(1, Math.floor(aheadLimit));
  const share = Math.floor((limitedHigh * lowFrames) / highFrames);
  return {
    lowFrames: limitedHigh > 1 ? Math.max(1, share) : 0,
    highFrames: limitedHigh,
  };
}

/**
 * What an automatic playback tick does next: seek to the following frame, wrap to
 * the first one when looping past the last frame, or stop there otherwise. The wrap
 * is a full step of its own, so frame 0 stays on screen for one frame interval.
 */
export function resolveNextPlaybackFrame(
  current: number,
  last: number,
  loop: boolean,
): PlaybackStep {
  if (current >= last) {
    return loop ? { action: "seek", frame: 0 } : { action: "stop" };
  }
  return { action: "seek", frame: current + 1 };
}

/**
 * Whether a window-level Home keydown must be left alone: a widget already handled
 * it (bits-ui's slider thumb jumps to its minimum on Home) or it targets a slider.
 */
export function homeShortcutIsTaken(event: {
  defaultPrevented: boolean;
  target: EventTarget | null;
}): boolean {
  if (event.defaultPrevented) return true;
  const target = event.target;
  return typeof (target as Element | null)?.closest === "function"
    ? (target as Element).closest('[role="slider"]') !== null
    : false;
}
