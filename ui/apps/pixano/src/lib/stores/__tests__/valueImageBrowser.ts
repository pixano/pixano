/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The browser in which the value image store paints, for the tests that run it in Node: a local
 * storage held in memory, `ImageData`, animation frames that run when the test says, canvases
 * that keep each painting put into them, and a `fetch` that refuses every request, so that a test
 * sees that nothing asks the server for anything (UI-99).
 */

import { expect, vi } from "vitest";

import { memoryStorage } from "$lib/valueImages/__tests__/shownImages";

/** A canvas as the stubbed document gives it, which keeps each painting put into it. */
export interface PaintedCanvas {
  width: number;
  height: number;
  readonly paintings: Uint8ClampedArray[];
}

class StubImageData {
  constructor(
    readonly data: Uint8ClampedArray,
    readonly width: number,
    readonly height: number,
  ) {}
}

/** The stubbed browser. */
export interface ValueImageBrowser {
  readonly storage: ReturnType<typeof memoryStorage>;
  /** The canvases that the document made, in the order in which it made them. */
  readonly canvases: readonly PaintedCanvas[];
  /** How many animation frames are asked for and not run yet. */
  pendingFrames(): number;
  /** Run the animation frames asked for. */
  flushFrames(): void;
}

/** Stub the globals that the store paints with; `vi.unstubAllGlobals()` takes them back. */
export function stubValueImageBrowser(): ValueImageBrowser {
  const storage = memoryStorage();
  const canvases: PaintedCanvas[] = [];
  let pending: FrameRequestCallback[] = [];
  const handles = new Map<number, FrameRequestCallback>();
  vi.stubGlobal("window", { localStorage: storage });
  vi.stubGlobal("ImageData", StubImageData);
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    pending.push(callback);
    handles.set(handles.size + 1, callback);
    return handles.size;
  });
  vi.stubGlobal("cancelAnimationFrame", (handle: number) => {
    pending = pending.filter((callback) => callback !== handles.get(handle));
  });
  vi.stubGlobal("document", {
    createElement: (tag: string) => {
      expect(tag).toBe("canvas");
      const canvas: PaintedCanvas & { getContext(kind: string): unknown } = {
        width: 0,
        height: 0,
        paintings: [],
        getContext: (kind: string) => {
          expect(kind).toBe("2d");
          return {
            putImageData: (image: StubImageData, x: number, y: number) => {
              expect([image.width, image.height, x, y]).toEqual([
                canvas.width,
                canvas.height,
                0,
                0,
              ]);
              canvas.paintings.push(image.data.slice());
            },
          };
        },
      };
      canvases.push(canvas);
      return canvas;
    },
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.reject(new Error("no request"))),
  );
  return {
    storage,
    canvases,
    pendingFrames: () => pending.length,
    flushFrames() {
      const callbacks = pending;
      pending = [];
      for (const callback of callbacks) callback(0);
    },
  };
}
