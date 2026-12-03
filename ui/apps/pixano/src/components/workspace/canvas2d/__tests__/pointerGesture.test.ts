/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it, vi } from "vitest";

import { clampClientPointToRect, trackPointerGesture } from "../pointerGesture";
import type { Point2D } from "$lib/types/geometry";

// The visible canvas, as getBoundingClientRect gives it: the toolbar lies above y = 100.
const canvas = { left: 200, top: 100, right: 1000, bottom: 700 };

describe("clampClientPointToRect", () => {
  it("leaves a point on the canvas as it is", () => {
    expect(clampClientPointToRect({ clientX: 500, clientY: 400 }, canvas)).toEqual({
      clientX: 500,
      clientY: 400,
    });
  });

  it("puts a point over the toolbar above the canvas on its top edge", () => {
    expect(clampClientPointToRect({ clientX: 500, clientY: 40 }, canvas)).toEqual({
      clientX: 500,
      clientY: 100,
    });
  });

  it("puts a point past any other edge on it", () => {
    expect(clampClientPointToRect({ clientX: 500, clientY: 900 }, canvas).clientY).toBe(700);
    expect(clampClientPointToRect({ clientX: 50, clientY: 400 }, canvas).clientX).toBe(200);
    expect(clampClientPointToRect({ clientX: 1300, clientY: 400 }, canvas).clientX).toBe(1000);
  });

  it("puts a point past a corner on the corner", () => {
    expect(clampClientPointToRect({ clientX: 1300, clientY: 10 }, canvas)).toEqual({
      clientX: 1000,
      clientY: 100,
    });
  });
});

/** A pointer event of the given type, at a position the test's `toPosition` reads back. */
function pointer(type: string, x: number, y: number): Event {
  return Object.assign(new Event(type), { clientX: x, clientY: y });
}

function positionOf(event: Event): Point2D | null {
  const { clientX, clientY } = event as Event & { clientX: number; clientY: number };
  return Number.isNaN(clientX) ? null : { x: clientX, y: clientY };
}

function follow(start: Point2D = { x: 0, y: 0 }) {
  const target = new EventTarget();
  const onMove = vi.fn();
  const onEnd = vi.fn();
  const stop = trackPointerGesture(target, positionOf, { onMove, onEnd }, start);
  return { target, onMove, onEnd, stop };
}

describe("trackPointerGesture", () => {
  it("reports each move", () => {
    const { target, onMove } = follow();
    target.dispatchEvent(pointer("pointermove", 10, 20));
    target.dispatchEvent(pointer("pointermove", 30, 40));
    expect(onMove.mock.calls).toEqual([[{ x: 10, y: 20 }], [{ x: 30, y: 40 }]]);
  });

  it("ends where the pointer is released, then hears nothing more", () => {
    const { target, onMove, onEnd } = follow();
    target.dispatchEvent(pointer("pointerup", 50, 60));
    target.dispatchEvent(pointer("pointermove", 70, 80));
    target.dispatchEvent(pointer("pointerup", 90, 90));
    expect(onEnd.mock.calls).toEqual([[{ x: 50, y: 60 }]]);
    expect(onMove).not.toHaveBeenCalled();
  });

  it("ends where the pointer was last seen when the browser cancels it", () => {
    const { target, onEnd } = follow();
    target.dispatchEvent(pointer("pointermove", 10, 20));
    target.dispatchEvent(pointer("pointercancel", Number.NaN, Number.NaN));
    expect(onEnd.mock.calls).toEqual([[{ x: 10, y: 20 }]]);
  });

  it("ends at its start when it is cancelled before any move", () => {
    const { target, onEnd } = follow({ x: 5, y: 6 });
    target.dispatchEvent(pointer("pointercancel", 0, 0));
    expect(onEnd.mock.calls).toEqual([[{ x: 5, y: 6 }]]);
  });

  it("ignores an event with no position, and ends at the last one", () => {
    const { target, onMove, onEnd } = follow();
    target.dispatchEvent(pointer("pointermove", 10, 20));
    target.dispatchEvent(pointer("pointermove", Number.NaN, Number.NaN));
    target.dispatchEvent(pointer("pointerup", Number.NaN, Number.NaN));
    expect(onMove).toHaveBeenCalledTimes(1);
    expect(onEnd.mock.calls).toEqual([[{ x: 10, y: 20 }]]);
  });

  it("stops following without ending the gesture", () => {
    const { target, onMove, onEnd, stop } = follow();
    stop();
    target.dispatchEvent(pointer("pointermove", 10, 20));
    target.dispatchEvent(pointer("pointerup", 10, 20));
    expect(onMove).not.toHaveBeenCalled();
    expect(onEnd).not.toHaveBeenCalled();
  });
});
