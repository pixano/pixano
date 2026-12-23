/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import type { PixelValuesJson } from "../pixelValues";
import {
  holdsTwoValues,
  imageFileName,
  recordedSizeOf,
  sliderSpanOf,
  valueReadoutAt,
} from "../shownValueImage";
import { shownOf } from "./shownImages";

// A value image as a view of the Workspace shows it (DATA-64, UI-101, UI-108).

const DEPTH_IN_MM: PixelValuesJson = {
  modality: "depth",
  dtype: "uint16",
  unit: "m",
  scale: 0.001,
  offset: 0,
  valid_range: [200, 10000],
  invalid_values: [0, 65535],
};

describe("a file that is not as the dataset says (UI-108)", () => {
  it("shows as its file holds it, with a notice that names both types", () => {
    const shown = shownOf("depth", "float32", [0.5, Number.NaN, 2.5], DEPTH_IN_MM, {
      fileName: "000934.npy",
    });
    expect(shown.otherType).toBe(true);
    expect(shown.declared?.dtype).toBe("uint16");
    expect(shown.applicable).toBeNull();
    expect(shown.notices).toEqual([
      "'000934.npy' holds float32 numbers, while the view 'depth' declares uint16: it shows on its " +
        "own automatic range, every number but NaN valid and none converted.",
    ]);
    // Every number but NaN is valid, none converted, outside the declared valid range too.
    expect(shown.statistics.extent).toEqual({ min: 0.5, max: 2.5 });
    expect(valueReadoutAt(shown, 0, 0)).toBe("0.5");
    expect(valueReadoutAt(shown, 1, 0)).toBe("NaN (no value)");
    expect(sliderSpanOf(shown)).toEqual({ min: 0.5, max: 2.5 });
  });

  it("names both sizes when its file is of another size than the dataset records", () => {
    const shown = shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH_IN_MM, {
      width: 3,
      recorded: { width: 640, height: 480 },
      fileName: "000934.png",
    });
    expect(shown.notices).toEqual([
      "'000934.png' is 3 × 2 pixels, while the dataset records 640 × 480.",
    ]);
    expect(shown.otherType).toBe(false);
  });

  it("says nothing of a file as the dataset says, nor of a size that the dataset does not record", () => {
    const options = { width: 3, recorded: { width: 3, height: 2 } };
    expect(shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH_IN_MM, options).notices).toEqual(
      [],
    );
    expect(recordedSizeOf(0, 0)).toBeNull();
    expect(recordedSizeOf(640, 0)).toBeNull();
    expect(recordedSizeOf(undefined, 480)).toBeNull();
    expect(recordedSizeOf(640.5, 480)).toBeNull();
    expect(recordedSizeOf(640, 480)).toEqual({ width: 640, height: 480 });
    // A view that declares no pixel values has no type to be other than.
    expect(shownOf("raw", "float64", [1, 2]).notices).toEqual([]);
  });

  it("is named by its file, or by its image where its URL names none", () => {
    expect(imageFileName("/data/media/depth/000934.png", "img-1")).toBe("000934.png");
    expect(imageFileName("s3://bucket/a%20b.npy?versionId=3#x", "img-1")).toBe("a b.npy");
    expect(imageFileName("/datasets/ds/images/img-1/blob", "img-1")).toBe("image img-1");
    expect(imageFileName("data:image/png;base64,AAAA", "img-1")).toBe("image img-1");
    expect(imageFileName("/media/", "img-1")).toBe("image img-1");
    expect(imageFileName("/media/%E0%A4%A.npy", "img-1")).toBe("%E0%A4%A.npy");
  });
});

describe("the number under the pointer (UI-101, UI-107)", () => {
  const shown = shownOf("depth", "uint16", [1500, 0, 65535, 150, 10000, 10001], DEPTH_IN_MM, {
    width: 3,
  });

  it("is the number of the file, with its converted value and its unit", () => {
    expect(valueReadoutAt(shown, 0.2, 0.9)).toBe("1500 (1.5 m)");
    expect(valueReadoutAt(shown, 1.999, 1)).toBe("10000 (10 m)");
  });

  it("says that the pixel holds no value: an invalid value, or outside the valid range", () => {
    // Its number still comes with its converted value and its unit (UI-107).
    expect(valueReadoutAt(shown, 1, 0)).toBe("0 m (no value)");
    expect(valueReadoutAt(shown, 2, 0)).toBe("65535 (65.535 m, no value)");
    expect(valueReadoutAt(shown, 0, 1)).toBe("150 (0.15 m, no value)");
    expect(valueReadoutAt(shown, 2, 1)).toBe("10001 (10.001 m, no value)");
  });

  it("is none off the image", () => {
    expect(valueReadoutAt(shown, -0.01, 0)).toBeNull();
    expect(valueReadoutAt(shown, 3, 0)).toBeNull();
    expect(valueReadoutAt(shown, 0, 2)).toBeNull();
  });

  it("stays exact beyond 2^53: two numbers that a 64-bit float would make one stay two", () => {
    const deep = shownOf(
      "deep",
      "uint64",
      [18446744073709551615n, 18446744073709551614n, 9007199254740993n],
      { modality: "depth", dtype: "uint64", invalid_values: ["18446744073709551615"] },
    );
    expect(valueReadoutAt(deep, 0, 0)).toBe("18446744073709551615 (no value)");
    expect(valueReadoutAt(deep, 1, 0)).toBe("18446744073709551614");
    expect(valueReadoutAt(deep, 2, 0)).toBe("9007199254740993");
    expect(deep.statistics.extent).toEqual({
      min: 9007199254740993n,
      max: 18446744073709551614n,
    });
  });

  it("shows a float32 in the fewest digits that read back as it in its type", () => {
    const thermal = shownOf("thermal", "float32", [Math.fround(0.1), Number.POSITIVE_INFINITY], {
      modality: "thermal",
      dtype: "float32",
      unit: "°C",
    });
    expect(valueReadoutAt(thermal, 0, 0)).toBe("0.1 °C");
    // An infinity holds a value, which no conversion can write: it shows alone.
    expect(valueReadoutAt(thermal, 1, 0)).toBe("Infinity");
  });
});

describe("the span of the slider of the range (UI-95, UI-96)", () => {
  it("is the valid range that the view declares", () => {
    expect(sliderSpanOf(shownOf("depth", "uint16", [1, 6], DEPTH_IN_MM))).toEqual({
      min: 200,
      max: 10000,
    });
  });

  it("is, without one, the valid finite values of the image shown", () => {
    const shown = shownOf("depth", "uint16", [0, 1, 2, 3, 4, 5, 6], {
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0],
    });
    expect(sliderSpanOf(shown)).toEqual({ min: 1, max: 6 });
    expect(holdsTwoValues(shown)).toBe(true);
  });

  it("is the automatic range of an image that does not hold two different values", () => {
    const constant = shownOf("depth", "uint16", [7, 7]);
    expect(holdsTwoValues(constant)).toBe(false);
    expect(sliderSpanOf(constant)).toEqual({ min: 7, max: 8 });
    const empty = shownOf("depth", "float32", [Number.NaN]);
    expect(holdsTwoValues(empty)).toBe(false);
    expect(sliderSpanOf(empty)).toEqual({ min: 0, max: 1 });
  });
});
