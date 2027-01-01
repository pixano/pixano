/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { createHash } from "node:crypto";
import { describe, expect, it } from "vitest";

import type { ExactNumber, ValueRange } from "../exactNumbers";
import { PALETTE_NAMES, paletteOf, type PaletteName } from "../palettes";
import { readPixelValues, type ViewPixelValues } from "../pixelValues";
import { newPixelArray, wholeTypeLimits, type PixelType, type ValueImage } from "../valueImage";
import { readValueImage } from "../valueImageFiles";
import { paintValueImage } from "../valuePainting";
import {
  f16round,
  repositoryFile,
  tableCases,
  tableImage,
  tableNumber,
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

/** The RGBA bytes of each pixel. */
function pixelsOf(rgba: Uint8ClampedArray): number[][] {
  const pixels: number[][] = [];
  for (let index = 0; index < rgba.length; index += 4)
    pixels.push(Array.from(rgba.subarray(index, index + 4)));
  return pixels;
}

/** The colors painted, each one packed in 32 bits as the palette packs its own. */
function packedOf(rgba: Uint8ClampedArray): number[] {
  return Array.from(new Uint32Array(rgba.buffer, rgba.byteOffset, rgba.length / 4));
}

/** The RGBA bytes of the color `index` of a palette, opaque. */
function colorOf(palette: PaletteName, index: number): number[] {
  return [...paletteOf(palette).rgb.subarray(index * 3, index * 3 + 3), 255];
}

const TRANSPARENT = [0, 0, 0, 0];

/**
 * Whether a number holds a value, by the rule of data-model.md, written apart from the code under
 * test: JavaScript compares a number with a bigint exactly.
 */
function holdsByRule(
  value: number | bigint,
  dtype: PixelType,
  pixelValues: ViewPixelValues | null,
): boolean {
  if (typeof value === "number" && Number.isNaN(value)) return false;
  if (pixelValues === null || pixelValues.dtype !== dtype) return true;
  const asType = (invalid: ExactNumber) => {
    if (dtype === "float32") return Math.fround(Number(invalid));
    if (dtype === "float16") return f16round(Number(invalid));
    return dtype.startsWith("float") ? Number(invalid) : BigInt(invalid);
  };
  const invalid = pixelValues.invalidValues.map(asType);
  if (
    invalid.some((other) => (typeof other === "bigint" ? BigInt(value) === other : other === value))
  )
    return false;
  const range = pixelValues.validRange;
  return range === null || (value >= range.min && value <= range.max);
}

/**
 * The color of a whole number on a range of whole numbers, from exact fractions: the count of the
 * thresholds `lo + (k − 1/2) (hi − lo) / (N − 1)` that it reaches is
 * `floor((2 (N − 1) (v − lo) + (hi − lo)) / (2 (hi − lo)))`, between 0 and N − 1.
 */
function wholeColorIndex(value: bigint, low: bigint, high: bigint, colors: number): number {
  const steps = BigInt(colors - 1);
  const numerator = 2n * steps * (value - low) + (high - low);
  if (numerator < 0n) return 0;
  const index = numerator / (2n * (high - low));
  return Number(index > steps ? steps : index);
}

/**
 * The whole numbers of a type on either side of each threshold of a palette of `colors` colors on
 * a range, and of the ends of the range: where an exact comparison and a 64-bit float part ways.
 */
function besideThresholds(dtype: PixelType, low: bigint, high: bigint, colors: number): bigint[] {
  const { min, max } = wholeTypeLimits(dtype);
  const numbers = new Set<bigint>();
  const around = (value: bigint) => {
    for (const near of [value - 1n, value, value + 1n])
      if (near >= min && near <= max) numbers.add(near);
  };
  around(low);
  around(high);
  const steps = BigInt(colors - 1);
  for (let k = 1n; k <= steps; k++) {
    const numerator = 2n * steps * low + (2n * k - 1n) * (high - low);
    const quotient = numerator / (2n * steps);
    // The least whole number not below the threshold: bigint division rounds toward 0.
    around(quotient * 2n * steps < numerator ? quotient + 1n : quotient);
  }
  return [...numbers];
}

/** Numbers of 64 bits whose reads, each one made into a bigint, are counted. */
function countingReads<T extends BigInt64Array | BigUint64Array>(
  data: T,
  reads: { count: number },
): T {
  return new Proxy(data, {
    get(target, property) {
      if (typeof property === "string" && /^\d+$/.test(property)) reads.count += 1;
      return Reflect.get(target, property);
    },
  });
}

describe("paintValueImage with the gray palette", () => {
  const cases = tableCases("gray_levels.json");

  it("has the 30 cases of the table that the server and the model server pass", () => {
    expect(cases).toHaveLength(30);
  });

  it.each(cases.map((tableCase) => [tableCase.name, tableCase] as const))(
    "%s (tests/assets/value_images/gray_levels.json)",
    (_, tableCase) => {
      const pixelValues = readPixelValues(tableCase.pixel_values);
      const painted = pixelsOf(
        paintValueImage(tableImage(tableCase), tableRange(tableCase.range), "gray", pixelValues),
      );
      const expected = tableCase.pixels.flat().map((written, index) => {
        const holds = holdsByRule(
          tableNumber(written, tableCase.dtype),
          tableCase.dtype,
          pixelValues,
        );
        // The table paints black a pixel that holds no value; the browser leaves it transparent.
        const gray = tableCase.grays.flat()[index];
        return holds ? [gray, gray, gray, 255] : TRANSPARENT;
      });
      expect(painted).toEqual(expected);
    },
  );

  it("paints a depth image of the repository with the server's grays", async () => {
    // The sha256 of the gray levels that `gray_pixels` of the server paints of this file
    // (src/pixano/datasets/value_ranges.py): on its automatic range, then with 0 invalid.
    const reading = await readValueImage(
      repositoryFile("tests/assets/depth_images/000067.png"),
      "000067.png",
    );
    if (reading.kind !== "value") throw new Error("not a value image");
    const reds = (rgba: Uint8ClampedArray) => rgba.filter((_, index) => index % 4 === 0);
    const automatic = paintValueImage(reading.image, { min: 0, max: 1277 }, "gray");
    expect(createHash("sha256").update(reds(automatic)).digest("hex")).toBe(
      "47a15be405138f53bb131bcb106c864dd5163d3887f84b253214abf6d78f6ff8",
    );
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0],
    });
    const invalid = paintValueImage(reading.image, { min: 431, max: 1280 }, "gray", pixelValues);
    expect(createHash("sha256").update(reds(invalid)).digest("hex")).toBe(
      "c2a2ceeed844f77e441c867d166974c8835cb1896bf61918ed60bfff1e547a7f",
    );
  });
});

describe.each(PALETTE_NAMES)("paintValueImage with the palette %s", (palette) => {
  const colors = paletteOf(palette).packed.length;

  it("takes the color of the minimum below it and the color of the maximum above it (UI-93)", () => {
    const image = imageOf("float32", [-Infinity, -5, 0, 10, 20, Infinity]);
    expect(pixelsOf(paintValueImage(image, { min: 0, max: 10 }, palette))).toEqual([
      colorOf(palette, 0),
      colorOf(palette, 0),
      colorOf(palette, 0),
      colorOf(palette, colors - 1),
      colorOf(palette, colors - 1),
      colorOf(palette, colors - 1),
    ]);
  });

  it("leaves a pixel that holds no value fully transparent (UI-102)", () => {
    const image = imageOf("uint16", [0, 1, 65535, 2], 2);
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0, 65535],
    });
    const painted = pixelsOf(paintValueImage(image, { min: 1, max: 2 }, palette, pixelValues));
    expect(painted).toEqual([
      TRANSPARENT,
      colorOf(palette, 0),
      TRANSPARENT,
      colorOf(palette, colors - 1),
    ]);
    const nan = pixelsOf(
      paintValueImage(imageOf("float64", [NaN, 1]), { min: 0, max: 1 }, palette),
    );
    expect(nan[0]).toEqual(TRANSPARENT);
  });

  it.each(["uint8", "int8", "uint16", "int16"] as const)(
    "gives each %s number the nearest of its colors, half up, on ranges within and beyond the type",
    (dtype) => {
      const smallest = { uint8: 0, int8: -128, uint16: 0, int16: -32768 }[dtype];
      const size = dtype.endsWith("8") ? 256 : 65536;
      const numbers = Array.from({ length: size }, (_, index) => smallest + index);
      const image = imageOf(dtype, numbers);
      const { packed } = paletteOf(palette);
      for (const [low, high] of [
        [10, 200],
        [-1000, 70000],
        [-3, -2],
        [smallest + 17, smallest + 1040],
      ]) {
        const painted = packedOf(paintValueImage(image, { min: low, max: high }, palette));
        const expected = numbers.map(
          (value) => packed[wholeColorIndex(BigInt(value), BigInt(low), BigInt(high), colors)],
        );
        expect(painted).toEqual(expected);
      }
    },
  );

  it.each(["int32", "uint32"] as const)("gives each %s number its exact color", (dtype) => {
    const numbers =
      dtype === "int32"
        ? [-2147483648, -1000001, -1, 0, 1, 999999, 1000000, 1000001, 2147483647]
        : [
            0, 1, 2999999999, 3000000000, 3000000001, 3500000000, 3999999999, 4000000000,
            4294967295,
          ];
    const ranges: Array<[number, number]> =
      dtype === "int32"
        ? [
            [-1000000, 1000000],
            [-5000000000, 5000000000],
          ]
        : [
            [3000000000, 4000000000],
            [0, 3],
          ];
    for (const [low, high] of ranges) {
      const painted = pixelsOf(
        paintValueImage(imageOf(dtype, numbers), { min: low, max: high }, palette),
      );
      const expected = numbers.map((value) =>
        colorOf(palette, wholeColorIndex(BigInt(value), BigInt(low), BigInt(high), colors)),
      );
      expect(painted).toEqual(expected);
    }
  });

  it.each(["int64", "uint64"] as const)(
    "gives each %s number its exact color, beyond 2^53 too",
    (dtype) => {
      const ranges: Array<[bigint, bigint]> =
        dtype === "int64"
          ? [
              [-9223372036854775808n, 9223372036854775807n],
              [-9007199254741502n, -9007199254740992n],
            ]
          : [
              [18446744073709551105n, 18446744073709551615n],
              [18446744073709551612n, 18446744073709551614n],
            ];
      for (const [low, high] of ranges) {
        const numbers = [
          low - 1n,
          low,
          low + 1n,
          (low + high) / 2n,
          high - 1n,
          high,
          high + 1n,
        ].filter((value) =>
          dtype === "uint64"
            ? value >= 0n && value < 2n ** 64n
            : value >= -(2n ** 63n) && value < 2n ** 63n,
        );
        const range: ValueRange = { min: low, max: high };
        const painted = pixelsOf(paintValueImage(imageOf(dtype, numbers), range, palette));
        expect(painted).toEqual(
          numbers.map((value) => colorOf(palette, wholeColorIndex(value, low, high, colors))),
        );
      }
    },
  );

  it.each(["float16", "float32", "float64"] as const)(
    "gives each %s number its exact color, at the thresholds and beside them",
    (dtype) => {
      // On the range from -1.5 to 2.25, every number k / 4096 compares exactly as the whole number k.
      const low = -1.5;
      const high = 2.25;
      const numbers: number[] = [];
      for (let k = -8192; k <= 12288; k++)
        numbers.push(dtype === "float16" ? f16round(k / 4096) : k / 4096);
      const { packed } = paletteOf(palette);
      const painted = packedOf(
        paintValueImage(imageOf(dtype, numbers), { min: low, max: high }, palette),
      );
      const expected = numbers.map(
        (value) =>
          packed[
            wholeColorIndex(BigInt(value * 4096), BigInt(low * 4096), BigInt(high * 4096), colors)
          ],
      );
      expect(painted).toEqual(expected);
    },
  );

  it("paints the subnormal numbers exactly, on a range of a few of them", () => {
    const step = Number.MIN_VALUE;
    const numbers = Array.from({ length: 40 }, (_, index) => (index - 5) * step);
    const painted = pixelsOf(
      paintValueImage(imageOf("float64", numbers), { min: 0, max: 30 * step }, palette),
    );
    const expected = numbers.map((_, index) =>
      colorOf(palette, wholeColorIndex(BigInt(index - 5), 0n, 30n, colors)),
    );
    expect(painted).toEqual(expected);
  });

  it("paints a range wider than the largest 64-bit float", () => {
    const max = Number.MAX_VALUE;
    const image = imageOf("float64", [-max, 0, max]);
    const painted = pixelsOf(paintValueImage(image, { min: -max, max }, palette));
    expect(painted).toEqual([
      colorOf(palette, 0),
      colorOf(palette, colors / 2),
      colorOf(palette, colors - 1),
    ]);
  });

  it.each(["int64", "uint64"] as const)(
    "compares each %s number exactly with the thresholds on either side of it, across its two words of 32 bits",
    (dtype) => {
      const word = 2n ** 32n;
      // Ranges across the words: of the negative numbers, at 0, at 2^32, at 2^63, where a uint64
      // has its high word above that of every int64, and where 64-bit floats are 1024 apart.
      const ranges: Array<[bigint, bigint]> =
        dtype === "int64"
          ? [
              [-(2n ** 63n), 2n ** 63n - 1n],
              [-word - 5000n, -word + 5000n],
              [-1000n, 1000n],
              [word - 700n, word + 300n],
              [2n ** 62n, 2n ** 62n + 2n ** 40n],
              [2n ** 63n - 3000n, 2n ** 63n - 1n],
            ]
          : [
              [0n, 2n ** 64n - 1n],
              [word - 700n, word + 300n],
              [2n ** 63n - 1000n, 2n ** 63n + 1000n],
              [2n ** 64n - 5000n, 2n ** 64n - 1n],
              [3n, 2n ** 40n],
            ];
      const { packed } = paletteOf(palette);
      for (const [low, high] of ranges) {
        const numbers = besideThresholds(dtype, low, high, colors);
        const painted = packedOf(
          paintValueImage(imageOf(dtype, numbers), { min: low, max: high }, palette),
        );
        expect(painted, `${low} to ${high}`).toEqual(
          numbers.map((value) => packed[wholeColorIndex(value, low, high, colors)]),
        );
      }
    },
  );

  it.each([
    [
      "uint64, with more invalid values than are compared one by one",
      "uint64",
      Array.from({ length: 10 }, (_, index) => 2n ** 64n - 1n - 2n * BigInt(index)),
      [2n ** 63n, 2n ** 64n - 2n],
    ],
    [
      "int64, with a few invalid values across the words and a valid range beyond the type",
      "int64",
      [-(2n ** 32n) - 1n, -(2n ** 32n), -1n, 0n, 2n ** 32n - 1n],
      [-(2n ** 63n) - 10n, 2n ** 32n],
    ],
    ["uint64, with a valid range that it holds no number of", "uint64", [0n], [-10n, -1n]],
  ] as const)(
    "tells exactly which numbers hold no value: %s",
    (_, dtype, invalid, [least, greatest]) => {
      const pixelValues = readPixelValues({
        modality: "depth",
        dtype,
        invalid_values: invalid.map(String),
        valid_range: [String(least), String(greatest)],
      });
      const { min, max } = wholeTypeLimits(dtype);
      const numbers = new Set<bigint>([min, min + 1n, max - 1n, max]);
      for (const value of [...invalid, least, greatest, (least + greatest) / 2n])
        for (const near of [value - 2n, value - 1n, value, value + 1n, value + 2n])
          if (near >= min && near <= max) numbers.add(near);
      const listed = [...numbers];
      const low = max - 2n ** 20n;
      const painted = pixelsOf(
        paintValueImage(imageOf(dtype, listed), { min: low, max }, palette, pixelValues),
      );
      expect(painted).toEqual(
        listed.map((value) =>
          holdsByRule(value, dtype, pixelValues)
            ? colorOf(palette, wholeColorIndex(value, low, max, colors))
            : TRANSPARENT,
        ),
      );
    },
  );
});

describe("paintValueImage", () => {
  it("applies the pixel values of a view to a file of its type only (DATA-64)", () => {
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "uint16",
      invalid_values: [0],
    });
    const painted = pixelsOf(
      paintValueImage(imageOf("float32", [0, 1]), { min: 0, max: 1 }, "gray", pixelValues),
    );
    expect(painted).toEqual([
      [0, 0, 0, 255],
      [255, 255, 255, 255],
    ]);
  });

  it("paints into the bytes that it is given, and gives them back", () => {
    const image = imageOf("uint16", [1, 2, 3, 4], 2);
    const target = new Uint8ClampedArray(16).fill(7);
    expect(paintValueImage(image, { min: 1, max: 4 }, "gray", null, target)).toBe(target);
    expect(Array.from(target.subarray(0, 4))).toEqual([0, 0, 0, 255]);
  });

  it("refuses a range whose minimum is not below its maximum, and bytes of another size", () => {
    const image = imageOf("uint16", [1, 2, 3, 4], 2);
    expect(() => paintValueImage(image, { min: 2, max: 2 }, "gray")).toThrow(RangeError);
    expect(() => paintValueImage(image, { min: 3n, max: 2 }, "gray")).toThrow(RangeError);
    expect(() =>
      paintValueImage(image, { min: 0, max: 1 }, "gray", null, new Uint8ClampedArray(12)),
    ).toThrow(RangeError);
    const shifted = new Uint8ClampedArray(20).subarray(1, 17);
    expect(() => paintValueImage(image, { min: 0, max: 1 }, "gray", null, shifted)).toThrow(
      RangeError,
    );
  });

  it("paints whole numbers of 64 bits from their words of 32 bits, with no bigint for a pixel", () => {
    // A bigint made for each pixel makes a large image slow to paint again at each move of the
    // slider (UI-99).
    const numbers = Array.from(
      { length: 64 },
      (_, index) => 2n ** 64n - 1n - 1000n * BigInt(index),
    );
    const image = imageOf("uint64", numbers, 8);
    const reads = { count: 0 };
    const watched = { ...image, data: countingReads(image.data as BigUint64Array, reads) };
    const pixelValues = readPixelValues({
      modality: "depth",
      dtype: "uint64",
      invalid_values: ["18446744073709551615", "18446744073709550615"],
      valid_range: ["18446744073709500000", "18446744073709551614"],
    });
    const range = { min: numbers[63], max: numbers[0] };
    const painted = paintValueImage(watched, range, "turbo", pixelValues);
    expect(reads.count).toBe(0);
    expect(painted).toEqual(paintValueImage(image, range, "turbo", pixelValues));
  });

  it("paints a range whose ends are whole numbers beyond 2^53 on floating-point numbers", () => {
    const image = imageOf("float64", [1e20, 1e20 + 16384 * 2, 1.5e20]);
    const range = { min: 100000000000000000000n, max: 200000000000000000000n };
    const painted = pixelsOf(paintValueImage(image, range, "gray"));
    expect(painted.map((pixel) => pixel[0])).toEqual([0, 0, 128]);
  });
});
