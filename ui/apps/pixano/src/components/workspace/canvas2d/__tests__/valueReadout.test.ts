/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { beforeEach, describe, expect, it } from "vitest";

import {
  createValueReadout,
  sameValueReadout,
  valueReadoutOf,
  type PointerPoint,
  type ValueReadout,
  type ValueReadoutTracker,
} from "../valueReadout";
import type { LoadedImage, LoadedImagesPerView } from "$lib/types/dataset";
import { shownOf } from "$lib/valueImages/__tests__/shownImages";

// The number of the pixel under the pointer on the canvas (UI-101): it follows the pointer, and
// the frames of a video that change under a pointer at rest (UI-102).

const CANVAS = {} as HTMLCanvasElement;

/** A frame of 2 × 2 float32 numbers of the view `depth`, as the video workspace shows it. */
function valueFrame(frameIndex: number, numbers: readonly number[], width = 2): LoadedImage {
  const value = shownOf(
    "depth",
    "float32",
    numbers,
    { modality: "depth", dtype: "float32" },
    {
      width,
      fileName: `${String(frameIndex).padStart(6, "0")}.npy`,
    },
  );
  return { id: `depth_${frameIndex}`, element: CANVAS, value };
}

/** A frame that shows no numbers: an ordinary image, or the blank of a frame that cannot show. */
function frameWithoutNumbers(frameIndex: number): LoadedImage {
  return { id: `depth_${frameIndex}`, element: CANVAS };
}

describe("the number under the pointer on the canvas", () => {
  let images: LoadedImagesPerView;
  let pointer: PointerPoint | null;
  let shown: Array<ValueReadout | null>;
  let readout: ValueReadoutTracker;

  beforeEach(() => {
    images = { depth: [valueFrame(0, [1, 2, 3, 4])] };
    // On the pixel x 1, y 0 of the view's image.
    pointer = { x: 1.5, y: 0.25 };
    shown = [];
    readout = createValueReadout(
      () => images,
      (view) => (view === "depth" ? pointer : null),
      (next) => shown.push(next),
    );
  });

  it("follows the frames that change under a pointer at rest, never showing the number of the frame before", () => {
    readout.pointerMoved();
    expect(shown).toEqual([{ view: "depth", x: 1, y: 0, text: "2" }]);

    images = { depth: [valueFrame(1, [10, 20, 30, 40])] };
    readout.imagesChanged();
    images = { depth: [valueFrame(2, [10, Number.NaN, 30, 40])] };
    readout.imagesChanged();

    expect(shown).toEqual([
      { view: "depth", x: 1, y: 0, text: "2" },
      { view: "depth", x: 1, y: 0, text: "20" },
      // NaN holds no value.
      { view: "depth", x: 1, y: 0, text: "NaN (no value)" },
    ]);
  });

  it("shows no number over a frame that shows none, or past the pixels of a smaller frame", () => {
    readout.pointerMoved();
    images = { depth: [frameWithoutNumbers(1)] };
    readout.imagesChanged();
    expect(shown.at(-1)).toBeNull();

    images = { depth: [valueFrame(2, [5, 6, 7, 8])] };
    readout.imagesChanged();
    expect(shown.at(-1)).toEqual({ view: "depth", x: 1, y: 0, text: "6" });

    // A frame of 1 × 1: the pointer is past its pixels.
    images = { depth: [valueFrame(3, [9], 1)] };
    readout.imagesChanged();
    expect(shown.at(-1)).toBeNull();
  });

  it("reads the last image of a view, over the ordinary frame before it", () => {
    images = { depth: [frameWithoutNumbers(0), valueFrame(1, [1, 2, 3, 4])] };
    expect(valueReadoutOf(images, () => pointer)).toEqual({ view: "depth", x: 1, y: 0, text: "2" });
    images = { depth: [valueFrame(0, [1, 2, 3, 4]), frameWithoutNumbers(1)] };
    expect(valueReadoutOf(images, () => pointer)).toBeNull();
    expect(valueReadoutOf({ depth: [] }, () => pointer)).toBeNull();
  });

  it("shows no number once the pointer left the canvas, though the frames change, until it moves on it again", () => {
    readout.pointerMoved();
    readout.pointerLeft();
    images = { depth: [valueFrame(1, [10, 20, 30, 40])] };
    readout.imagesChanged();
    expect(shown).toEqual([{ view: "depth", x: 1, y: 0, text: "2" }, null]);

    readout.pointerMoved();
    expect(shown.at(-1)).toEqual({ view: "depth", x: 1, y: 0, text: "20" });
  });

  it("reads nothing before the pointer comes on the canvas", () => {
    readout.imagesChanged();
    expect(shown).toEqual([]);
  });

  it("shows a readout again only when what it shows changes", () => {
    readout.pointerMoved();
    // Another place in the same pixel, and another frame of the same number there.
    pointer = { x: 1.75, y: 0.5 };
    readout.pointerMoved();
    images = { depth: [valueFrame(1, [0, 2, 0, 0])] };
    readout.imagesChanged();
    expect(shown).toHaveLength(1);

    pointer = { x: 0.5, y: 1.5 };
    readout.pointerMoved();
    expect(shown.at(-1)).toEqual({ view: "depth", x: 0, y: 1, text: "0" });
    expect(sameValueReadout(null, null)).toBe(true);
    expect(sameValueReadout(shown[0], null)).toBe(false);
  });

  it("shows no number once the canvas clears its inputs, until the pointer or the frames change", () => {
    readout.pointerMoved();
    readout.clear();
    expect(shown.at(-1)).toBeNull();
    images = { depth: [valueFrame(1, [10, 20, 30, 40])] };
    readout.imagesChanged();
    expect(shown.at(-1)).toEqual({ view: "depth", x: 1, y: 0, text: "20" });
  });
});
