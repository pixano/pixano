/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { Point2D } from "$lib/types/geometry";

/**
 * A pointer gesture followed past the canvas: a box being drawn goes on when the pointer leaves
 * it — over the toolbar, over the panels — instead of losing its release outside and leaving the
 * tool drawing from its first corner. No Konva here: the caller turns page events into positions.
 */

/** A position on the page, as a pointer event gives it. */
export interface ClientPoint {
  clientX: number;
  clientY: number;
}

/** The edges of a rectangle of the page, as `getBoundingClientRect` gives them. */
export interface ClientRect {
  left: number;
  top: number;
  right: number;
  bottom: number;
}

/**
 * A position on the page kept inside a rectangle of it — the visible canvas: past an edge, it is
 * put on it. What lies beyond, the toolbar above the canvas or a panel beside it, is not drawn on.
 */
export function clampClientPointToRect(point: ClientPoint, rect: ClientRect): ClientPoint {
  return {
    clientX: Math.min(rect.right, Math.max(rect.left, point.clientX)),
    clientY: Math.min(rect.bottom, Math.max(rect.top, point.clientY)),
  };
}

/** What a followed gesture reports. */
export interface PointerGestureHandlers {
  /** The pointer moved, to this position. */
  onMove: (position: Point2D) => void;
  /** The gesture ended — released, or cancelled by the browser — at this position. */
  onEnd: (position: Point2D) => void;
}

/**
 * Follow a pointer gesture over the whole page until it is released. It listens on `target`
 * (the window) in the capture phase, so that no panel the pointer crosses can stop the events.
 *
 * @param target Where the events are heard: the window, an `EventTarget` in tests.
 * @param toPosition Turns an event into a position, or null to ignore it.
 * @param handlers What to do on each move and at the end.
 * @param start Where the gesture began: its end when it is cancelled before any move.
 * @returns A function that stops following, without ending the gesture.
 */
export function trackPointerGesture(
  target: EventTarget,
  toPosition: (event: Event) => Point2D | null,
  handlers: PointerGestureHandlers,
  start: Point2D,
): () => void {
  let last = start;

  const move = (event: Event) => {
    const position = toPosition(event);
    if (!position) return;
    last = position;
    handlers.onMove(position);
  };

  const end = (event: Event) => {
    // A cancelled pointer has no meaningful position: the gesture ends where it was last seen.
    const position = event.type === "pointerup" ? (toPosition(event) ?? last) : last;
    stop();
    handlers.onEnd(position);
  };

  // Capture given as an object, not as `true`: Node 23's EventTarget, which the tests run on,
  // does not read a boolean when it removes a listener, and would never remove these.
  const options = { capture: true };
  const stop = () => {
    target.removeEventListener("pointermove", move, options);
    target.removeEventListener("pointerup", end, options);
    target.removeEventListener("pointercancel", end, options);
  };

  target.addEventListener("pointermove", move, options);
  target.addEventListener("pointerup", end, options);
  target.addEventListener("pointercancel", end, options);
  return stop;
}
