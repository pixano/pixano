/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { readPixelValues } from "../pixelValues";
import { newPixelArray, type PixelType, type ValueImage } from "../valueImage";
import { readValueImage } from "../valueImageFiles";
import {
  automaticRange,
  holdsValue,
  valueMask,
  valueStatistics,
  wholeExtent,
} from "../valueRanges";
import {
  f16round,
  repositoryFile,
  tableCases,
  tableImage,
  tableRange,
} from "./valueImageTestFiles";

function imageOf(
  dtype: PixelType,
  numbers: ReadonlyArray<number | bigint>,
  width = numbers.length,
): ValueImage {
  const data = newPixelArray(dtype, numbers.length);
  (data as unknown as { set(values: ArrayLike<number | bigint>): void }).set(numbers);
  return { format: "NPY", dtype, width, height: numbers.length / width, data };
}

/** A generator of the same numbers at each run, from a seed. */
function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 2 ** 32;
  };
}

describe("automaticRange", () => {
  const cases = tableCases("automatic_ranges.json");

  it("has the 57 cases of the table that the server, the browser and the model server pass", () => {
    expect(cases).toHaveLength(57);
  });

  it.each(cases.map((tableCase) => [tableCase.name, tableCase] as const))(
    "%s (tests/assets/value_images/automatic_ranges.json)",
    (_, tableCase) => {
      const pixelValues = readPixelValues(tableCase.pixel_values);
      const range = automaticRange(tableImage(tableCase), pixelValues);
      const expected = tableRange(tableCase.range);
      // `toBe` tells a bigint from a number, and 0 from -0.
      expect(range.min).toBe(expected.min);
      expect(range.max).toBe(expected.max);
    },
  );

  it("is the server's on a depth image of the repository, with and without its invalid value", async () => {
    // `automatic_range` of the server gives them (src/pixano/datasets/value_ranges.py), and numpy
    // the count and the extent of the pixels other than 0.
    const reading = await readValueImage(
      repositoryFile("tests/assets/depth_images/000067.png"),
      "000067.png",
    );
    if (reading.kind !== "value") throw new Error("not a value image");
    expect(automaticRange(reading.image)).toEqual({ min: 0, max: 1277 });
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0],
    });
    expect(automaticRange(reading.image, pixelValues)).toEqual({ min: 431, max: 1280 });
    expect(valueStatistics(reading.image, pixelValues)).toMatchObject({
      count: 307200 - 14454,
      extent: { min: 426, max: 1695 },
    });
  });

  it.each([
    "uint8",
    "int8",
    "uint16",
    "int16",
    "int32",
    "uint32",
    "float16",
    "float32",
    "float64",
    "int64",
    "uint64",
  ] as const)(
    "takes the nearest ranks of the valid values of %s numbers, as a sort would",
    (dtype) => {
      const random = seeded(dtype.length * 7919);
      const count = 5000;
      const numbers: Array<number | bigint> = [];
      for (let index = 0; index < count; index++) {
        const draw = Math.floor(random() * 200) - (dtype.startsWith("u") ? 0 : 100);
        numbers.push(
          dtype.endsWith("64") && dtype !== "float64"
            ? BigInt(draw)
            : dtype.startsWith("float")
              ? draw / 8
              : draw,
        );
      }
      const invalid = dtype.startsWith("u") ? 7 : -7;
      const pixelValues = readPixelValues({
        modality: "depth",
        dtype,
        invalid_values: [invalid],
        valid_range: [invalid - 50, invalid + 150],
      });
      const image = imageOf(dtype, numbers);
      // The valid values, in increasing order, taken without the code under test.
      const valid = numbers
        .filter(
          (value) =>
            Number(value) !== invalid &&
            Number(value) >= invalid - 50 &&
            Number(value) <= invalid + 150,
        )
        .sort((a, b) => (a < b ? -1 : a > b ? 1 : 0));
      const low = valid[Math.ceil(valid.length / 100) - 1];
      const high = valid[Math.ceil((99 * valid.length) / 100) - 1];
      const range = automaticRange(image, pixelValues);
      expect(Number(range.min)).toBe(Number(low));
      expect(Number(range.max)).toBe(Number(high));
      expect(valueStatistics(image, pixelValues).count).toBe(valid.length);
    },
  );
});

describe("which pixels hold a value", () => {
  it("leaves out NaN, never an infinity, without a valid range", () => {
    expect(holdsValue(NaN, "float32", null)).toBe(false);
    expect(holdsValue(Infinity, "float32", null)).toBe(true);
    expect(holdsValue(-Infinity, "float64", null)).toBe(true);
    const thermal = readPixelValues({
      modality: "thermal",
      dtype: "float32",
      valid_range: [-1000, 1000],
    });
    expect(holdsValue(Infinity, "float32", thermal)).toBe(false);
    expect(holdsValue(-Infinity, "float32", thermal)).toBe(false);
    expect(holdsValue(1000, "float32", thermal)).toBe(true);
  });

  it("compares the invalid values as numbers of the view's type", () => {
    const float32 = readPixelValues({
      modality: "thermal",
      dtype: "float32",
      invalid_values: [0.1],
    });
    expect(holdsValue(Math.fround(0.1), "float32", float32)).toBe(false);
    expect(holdsValue(Math.fround(0.2), "float32", float32)).toBe(true);
    const float16 = readPixelValues({
      modality: "thermal",
      dtype: "float16",
      invalid_values: [0.1],
    });
    expect(holdsValue(f16round(0.1), "float16", float16)).toBe(false);
    const uint64 = readPixelValues({
      modality: "depth",
      dtype: "uint64",
      invalid_values: ["18446744073709551615"],
    });
    expect(holdsValue(18446744073709551615n, "uint64", uint64)).toBe(false);
    expect(holdsValue(18446744073709551614n, "uint64", uint64)).toBe(true);
    const uint16 = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0, 65535],
    });
    expect([0, 1, 65534, 65535].map((value) => holdsValue(value, "uint16", uint16))).toEqual([
      false,
      true,
      true,
      false,
    ]);
  });

  it("compares the ends of the valid range exactly", () => {
    const float64 = readPixelValues({
      modality: "depth",
      dtype: "float64",
      valid_range: ["9007199254740993", "9007199254740999"],
    });
    const values = [9007199254740992, 9007199254740994, 9007199254740998, 9007199254741000];
    expect(values.map((value) => holdsValue(value, "float64", float64))).toEqual([
      false,
      true,
      true,
      false,
    ]);
    const float32 = readPixelValues({
      modality: "depth",
      dtype: "float32",
      valid_range: [0.1, 0.3],
    });
    expect(holdsValue(Math.fround(0.1), "float32", float32)).toBe(true);
    expect(holdsValue(Math.fround(0.3), "float32", float32)).toBe(false); // above 0.3, as a float32
    const whole = readPixelValues({ modality: "depth", dtype: "uint16", valid_range: [0.5, 10.5] });
    expect([0, 1, 10, 11].map((value) => holdsValue(value, "uint16", whole))).toEqual([
      false,
      true,
      true,
      false,
    ]);
    const beyond = readPixelValues({
      modality: "depth",
      dtype: "uint8",
      valid_range: [-1000, "100000000000000000000"],
    });
    expect([0, 255].map((value) => holdsValue(value, "uint8", beyond))).toEqual([true, true]);
  });

  it("applies the pixel values of a view to a file of its type only (DATA-64, UI-108)", () => {
    const uint16 = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      valid_range: [5, 10],
      invalid_values: [0],
    });
    expect(holdsValue(0, "float32", uint16)).toBe(true);
    expect(holdsValue(1000, "float32", uint16)).toBe(true);
    expect(holdsValue(NaN, "float32", uint16)).toBe(false);
    expect(holdsValue(0, "uint16", uint16)).toBe(false);
  });

  it("marks them in a mask", () => {
    const image = imageOf("float32", [NaN, 1, 2, 65535], 2);
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "float32",
      invalid_values: [65535],
    });
    expect(Array.from(valueMask(image, pixelValues))).toEqual([0, 1, 1, 0]);
  });
});

describe("the whole extent of the valid, finite values (UI-96)", () => {
  it("goes from the smallest to the largest", () => {
    const image = imageOf("float32", [NaN, Infinity, -Infinity, -2.5, 900, 1, 2, 3]);
    const statistics = valueStatistics(image);
    expect(statistics).toMatchObject({ count: 5, extent: { min: -2.5, max: 900 } });
    expect(wholeExtent(statistics)).toEqual({ min: -2.5, max: 900 });
  });

  it("keeps whole numbers of 64 bits exact", () => {
    const image = imageOf("uint64", [18446744073709551614n, 18446744073709551615n, 5n]);
    expect(wholeExtent(valueStatistics(image))).toEqual({ min: 5, max: 18446744073709551615n });
  });

  it("is the automatic range when the image does not hold two different values", () => {
    const constant = valueStatistics(
      imageOf("uint16", [300, 300, 0]),
      readPixelValues({ modality: "depth", dtype: "uint16", invalid_values: [0] }),
    );
    expect(constant.extent).toEqual({ min: 300, max: 300 });
    expect(wholeExtent(constant)).toEqual({ min: 300, max: 301 });
    const empty = valueStatistics(imageOf("float32", [NaN, Infinity]));
    expect(empty).toMatchObject({ count: 0, extent: null, automaticRange: { min: 0, max: 1 } });
    expect(wholeExtent(empty)).toEqual({ min: 0, max: 1 });
  });

  it("writes -0 as 0", () => {
    const statistics = valueStatistics(imageOf("float64", [-0, -0, 1]));
    expect(Object.is(statistics.extent?.min, 0)).toBe(true);
    expect(Object.is(statistics.automaticRange.min, 0)).toBe(true);
  });
});
