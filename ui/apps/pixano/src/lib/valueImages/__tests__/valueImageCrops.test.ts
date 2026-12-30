/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { paintValueCrop } from "$components/workspace/canvas2d/imageCropDrawing";
import { describe, expect, it } from "vitest";

import type { ValueRange } from "../exactNumbers";
import type { PaletteName } from "../palettes";
import type { PixelValuesJson } from "../pixelValues";
import { valueAt, type ValueImage } from "../valueImage";
import { PIXEL_CENTER } from "../valueImageConstants";
import { paintedSampleOf, sampleValueArea } from "../valueImageCrops";
import { paintValueImage } from "../valuePainting";
import { shownOf, valueImageOf } from "./shownImages";
import type { PaintedViewImage } from "$lib/types/dataset";
import type { BoundingBox, Size2D } from "$lib/types/geometry";

// What the crop of a shape on a value frame keeps of the frame (UI-93): the numbers under the
// pixels of its canvas, exact (DATA-66), only those in the frame, never more than the frame has
// there; painted on a range and a palette, they show what the whole frame would show.

/** The checkerboard of the crops, in squares of 4 device pixels. */
const SQUARE = 4;

/** The pixel under the center of each cell of a canvas, as `paintValueCrop` takes it. */
function pixelsUnder(start: number, length: number, cells: number): number[] {
  return Array.from({ length: cells }, (_, cell) =>
    Math.floor(start + (cell + PIXEL_CENTER) * (length / cells)),
  );
}

/** The numbers under the pixels of a canvas that shows a crop of an image, row by row. */
function numbersUnder(
  image: ValueImage,
  crop: BoundingBox,
  target: Size2D,
): Array<number | bigint | undefined> {
  const columns = pixelsUnder(crop.x, crop.width, target.width);
  const rows = pixelsUnder(crop.y, crop.height, target.height);
  return rows.flatMap((y) => columns.map((x) => valueAt(image, x, y)));
}

function sampleOf(image: ValueImage, crop: BoundingBox, target: Size2D) {
  const sample = sampleValueArea(image, crop, target);
  if (sample === null) throw new Error("no sample");
  return sample;
}

/** A ramp of `count` numbers from `first`, by `step`. */
function rampOf(count: number, first = 0, step = 1): number[] {
  return Array.from({ length: count }, (_, at) => first + at * step);
}

describe("the numbers that the crop of a value frame keeps", () => {
  it("keeps the numbers of a uint64 frame exactly, beyond 2^53", () => {
    const top = 2n ** 64n - 1n;
    const numbers = Array.from({ length: 6 * 4 }, (_, at) => top - BigInt(at) * 2n ** 40n);
    const frame = valueImageOf("uint64", numbers, 6);
    // Magnified: two pixels of the canvas or so for each pixel of the frame.
    const crop = { x: 0.5, y: 0.25, width: 5, height: 3 };
    const target = { width: 10, height: 6 };
    const sample = sampleOf(frame, crop, target);

    expect(sample.image.data).toBeInstanceOf(BigUint64Array);
    expect(sample.image).toMatchObject({ format: "NPY", dtype: "uint64", width: 6, height: 4 });
    expect(numbersUnder(sample.image, sample.crop, target)).toEqual(
      numbersUnder(frame, crop, target),
    );
    expect([...sample.image.data]).toContain(top);
  });

  it("keeps the numbers of a float32 frame, NaN and infinities included, a pixel per pixel of the canvas", () => {
    const numbers = rampOf(20 * 10, -50, 0.75);
    // Under the pixels of the canvas: the columns 4, 7, 10, 13 and 16, the rows 2, 4, 6 and 8.
    numbers[2 * 20 + 7] = Number.NaN;
    numbers[4 * 20 + 10] = Number.POSITIVE_INFINITY;
    numbers[6 * 20 + 13] = Number.NEGATIVE_INFINITY;
    const frame = valueImageOf("float32", numbers, 20);
    // Shrunk: 3 columns and 2 rows of the frame for each pixel of the canvas.
    const crop = { x: 2.5, y: 1, width: 15, height: 8 };
    const target = { width: 5, height: 4 };
    const sample = sampleOf(frame, crop, target);

    expect(sample.image.data).toBeInstanceOf(Float32Array);
    expect([sample.image.width, sample.image.height]).toEqual([5, 4]);
    expect(numbersUnder(sample.image, sample.crop, target)).toEqual(
      numbersUnder(frame, crop, target),
    );
    const kept = [...(sample.image.data as Float32Array)];
    expect(kept[1]).toBeNaN();
    expect(kept[5 + 2]).toBe(Number.POSITIVE_INFINITY);
    expect(kept[2 * 5 + 3]).toBe(Number.NEGATIVE_INFINITY);
    expect(kept[0]).toBe(-50 + (2 * 20 + 4) * 0.75);
  });

  it("keeps only the part of a crop that lies in the frame", () => {
    const frame = valueImageOf("int16", rampOf(8 * 8, -32), 8);
    const crop = { x: -4, y: 6, width: 8, height: 4 };
    const target = { width: 8, height: 4 };
    const sample = sampleOf(frame, crop, target);

    expect([sample.image.width, sample.image.height]).toEqual([4, 2]);
    const shown = numbersUnder(sample.image, sample.crop, target);
    expect(shown).toEqual(numbersUnder(frame, crop, target));
    // The pixels of the canvas beyond the frame show none of its numbers.
    expect(shown.filter((value) => value === undefined)).toHaveLength(8 * 4 - 4 * 2);
  });

  it("never keeps more numbers than the frame has under the crop", () => {
    const frame = valueImageOf("float64", rampOf(4 * 4), 4);
    const crop = { x: 1, y: 1, width: 2, height: 2 };
    const target = { width: 100, height: 100 };
    const sample = sampleOf(frame, crop, target);

    expect([sample.image.width, sample.image.height]).toEqual([2, 2]);
    expect([...sample.image.data]).toEqual([5, 6, 9, 10]);
    expect(numbersUnder(sample.image, sample.crop, target)).toEqual(
      numbersUnder(frame, crop, target),
    );
  });

  it("keeps nothing of a crop that no pixel of its canvas shows in the frame", () => {
    const frame = valueImageOf("uint8", rampOf(4 * 4), 4);
    expect(
      sampleValueArea(frame, { x: 10, y: 0, width: 2, height: 2 }, { width: 4, height: 4 }),
    ).toBeNull();
    expect(
      sampleValueArea(frame, { x: 0, y: 0, width: 0, height: 2 }, { width: 4, height: 4 }),
    ).toBeNull();
    expect(
      sampleValueArea(frame, { x: 0, y: 0, width: 2, height: 2 }, { width: 0, height: 4 }),
    ).toBeNull();
    // A crop that reaches past the frame by less than a pixel of its canvas shows none of it.
    expect(
      sampleValueArea(frame, { x: 3.9, y: 0, width: 4, height: 4 }, { width: 2, height: 2 }),
    ).toBeNull();
  });
});

describe("the crop of a value frame, painted on a range and a palette (UI-93)", () => {
  const DEPTH: PixelValuesJson = { modality: "depth", dtype: "uint16", invalid_values: [0] };

  /** A frame of 16-bit depths, 0 holding no value, as a view that declares them shows it. */
  function depthFrame() {
    const width = 24;
    const numbers = rampOf(width * 18).map((at) => (at % 7 === 0 ? 0 : (at * 37) % 4096));
    return shownOf("depth", "uint16", numbers, DEPTH, { width });
  }

  /** A value image of the view, painted. */
  function painted(image: ValueImage, rgba: Uint8ClampedArray): PaintedViewImage {
    return { kind: "value", view: "depth", width: image.width, height: image.height, rgba };
  }

  /** The pixels of the frame, on one axis, that the pixels of the canvas show, each once. */
  function shownOnce(pixels: readonly number[], extent: number): number {
    return new Set(pixels.filter((pixel) => pixel >= 0 && pixel < extent)).size;
  }

  const cases: ReadonlyArray<{
    readonly name: string;
    readonly crop: BoundingBox;
    readonly target: Size2D;
  }> = [
    {
      name: "magnified",
      crop: { x: 3.3, y: 2.6, width: 7.2, height: 5.1 },
      target: { width: 37, height: 29 },
    },
    {
      name: "shrunk",
      crop: { x: 0.4, y: 1.7, width: 22.9, height: 15.2 },
      target: { width: 9, height: 7 },
    },
    {
      name: "past the frame",
      crop: { x: -5.5, y: 12.25, width: 14, height: 9 },
      target: { width: 28, height: 18 },
    },
  ];

  for (const { name, crop, target } of cases) {
    it(`shows, ${name}, what the whole frame painted the same way shows, pixel for pixel`, () => {
      const frame = depthFrame();
      const sample = sampleOf(frame.image, crop, target);
      const shownSample = { ...frame, image: sample.image };
      const columns = pixelsUnder(crop.x, crop.width, target.width);
      const rows = pixelsUnder(crop.y, crop.height, target.height);
      // A pixel of the frame each, never more than the canvas shows of them.
      expect(sample.image.width).toBe(shownOnce(columns, frame.image.width));
      expect(sample.image.height).toBe(shownOnce(rows, frame.image.height));
      const ranges: ReadonlyArray<readonly [ValueRange, PaletteName]> = [
        [{ min: 1, max: 4095 }, "gray"],
        [{ min: 500, max: 1500 }, "turbo"],
      ];
      for (const [range, palette] of ranges) {
        const whole = painted(
          frame.image,
          paintValueImage(frame.image, range, palette, frame.applicable),
        );
        const part = paintedSampleOf(shownSample, range, palette);
        expect(part).toMatchObject({
          kind: "value",
          view: "depth",
          width: sample.image.width,
          height: sample.image.height,
        });

        // Each pixel of the sample has the color of the pixel of the frame that it keeps.
        const sampleColumns = pixelsUnder(sample.crop.x, sample.crop.width, target.width);
        const sampleRows = pixelsUnder(sample.crop.y, sample.crop.height, target.height);
        for (let row = 0; row < target.height; row++) {
          for (let column = 0; column < target.width; column++) {
            const [x, y] = [columns[column], rows[row]];
            if (x < 0 || y < 0 || x >= frame.image.width || y >= frame.image.height) continue;
            const at = (y * frame.image.width + x) * 4;
            const sampleAt = (sampleRows[row] * sample.image.width + sampleColumns[column]) * 4;
            expect([...part.rgba.slice(sampleAt, sampleAt + 4)]).toEqual([
              ...whole.rgba.slice(at, at + 4),
            ]);
          }
        }

        // Drawn on the canvas with its crop, the sample shows what the whole frame shows.
        expect(paintValueCrop(part, sample.crop, target, SQUARE)).toEqual(
          paintValueCrop(whole, crop, target, SQUARE),
        );
      }
    });
  }

  it("keeps what the frame's view says of it: its pixel values, statistics and notices", () => {
    const frame = depthFrame();
    const sample = sampleOf(
      frame.image,
      { x: 2, y: 2, width: 6, height: 4 },
      { width: 6, height: 4 },
    );
    const shownSample = { ...frame, image: sample.image };
    const part = paintedSampleOf(shownSample, { min: 1, max: 4095 }, "gray");
    // A depth of 0 holds no value: transparent, as on the canvas (UI-102).
    const zeros = [...sample.image.data].flatMap((value, at) => (value === 0 ? [at] : []));
    expect(zeros.length).toBeGreaterThan(0);
    for (const at of zeros) expect(part.rgba[at * 4 + 3]).toBe(0);
    expect(shownSample.statistics).toBe(frame.statistics);
  });
});
