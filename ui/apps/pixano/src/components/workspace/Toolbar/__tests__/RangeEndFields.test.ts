/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { RangeEndFields } from "../RangeEndFields.svelte";
import {
  resetValueImages,
  setValueRange,
  showRecordImages,
  useAutomaticRange,
  useDefaultDisplayRange,
  useWholeExtent,
  valueViewDisplays,
  type ValueViewDisplay,
} from "$lib/stores/valueImageStores.svelte";
import { memoryStorage, shownOf } from "$lib/valueImages/__tests__/shownImages";
import type { PixelValuesJson } from "$lib/valueImages/pixelValues";
import { NOT_A_RANGE_MESSAGE } from "$lib/valueImages/valueRangeControls";

// The fields of the two ends of the range of a view, driven as the settings of the view drive
// them, against the value image store (UI-95, UI-96).

const DEPTH: PixelValuesJson = {
  modality: "depth",
  dtype: "uint16",
  invalid_values: [0],
  default_display_range: [4100, 4900],
};

beforeEach(() => {
  vi.stubGlobal("window", { localStorage: memoryStorage() });
  vi.stubGlobal(
    "ImageData",
    class {
      constructor(
        readonly data: Uint8ClampedArray,
        readonly width: number,
        readonly height: number,
      ) {}
    },
  );
  // A frame asked for is never painted: the fields read the ranges, not the colors.
  vi.stubGlobal("requestAnimationFrame", () => 1);
  vi.stubGlobal("cancelAnimationFrame", () => undefined);
  vi.stubGlobal("document", {
    createElement: () => ({ width: 0, height: 0, getContext: () => ({ putImageData() {} }) }),
  });
});

afterEach(() => {
  resetValueImages();
  vi.unstubAllGlobals();
});

/** Show a record whose view `depth` holds the whole numbers from 4000 to 5000, after a 0. */
function showDepth(): void {
  const numbers = [0, ...Array.from({ length: 1001 }, (_, index) => 4000 + index)];
  const shown = shownOf("depth", "uint16", numbers, DEPTH);
  showRecordImages("ds-fields", {
    views: [{ kind: "value", view: "depth", id: "img-depth", shown }],
    notices: [],
  });
}

function depthDisplay(): ValueViewDisplay {
  const display = valueViewDisplays.value.find((candidate) => candidate.view === "depth");
  if (!display) throw new Error("the view depth shows no value image");
  return display;
}

describe("the fields of the ends of a range (UI-95)", () => {
  it("take a typed end on Enter, and keep one that is not taken, with why", () => {
    showDepth();
    const ends = new RangeEndFields(depthDisplay);
    expect(ends.textOf("min")).toBe("4100");

    ends.type("min", "4950");
    ends.commit("min");
    expect(ends.errors.min).toBe(NOT_A_RANGE_MESSAGE);
    expect(ends.textOf("min")).toBe("4950");
    expect(depthDisplay().range).toEqual({ min: 4100, max: 4900 });

    ends.type("min", "4200");
    ends.commit("min");
    expect(ends.errors).toEqual({});
    expect(depthDisplay().range).toEqual({ min: 4200, max: 4900 });
  });

  it.each([
    ["Default display range", useDefaultDisplayRange, { min: 4100, max: 4900 }],
    // 4000 to 5000: the 11th and the 991st of the 1001 values, by the nearest rank (DATA-60).
    ["Automatic range", useAutomaticRange, { min: 4010, max: 4990 }],
    ["Whole extent", useWholeExtent, { min: 4000, max: 5000 }],
  ])(
    "show again the ends that the button %s sets, and take nothing that was not taken before",
    (_, set, range) => {
      showDepth();
      setValueRange("depth", { min: 4000, max: 4500 });
      const ends = new RangeEndFields(depthDisplay);
      // Refused: not below the maximum, 4500.
      ends.type("min", "4600");
      ends.commit("min");
      expect(ends.errors.min).toBe(NOT_A_RANGE_MESSAGE);

      ends.useRange(set);
      expect(depthDisplay().range).toEqual(range);
      expect(ends.errors).toEqual({});
      expect(ends.textOf("min")).toBe(String(range.min));
      // The person leaves the field without typing in it: the range stays the button's.
      ends.commit("min");
      expect(depthDisplay().range).toEqual(range);
    },
  );
});
