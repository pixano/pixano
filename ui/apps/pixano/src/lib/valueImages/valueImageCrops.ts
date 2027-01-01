/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * What the crop of a shape on a value frame of a video keeps of the frame (UI-93): the numbers
 * under the pixels of its canvas, exact (DATA-66), so that the frame can be let go and the crop
 * painted again on each range and palette of its view. The crop of a still image is drawn from the
 * image that the Workspace shows, which it keeps whole.
 */

import type { ValueRange } from "./exactNumbers";
import type { PaletteName } from "./palettes";
import type { ShownValueImage } from "./shownValueImage";
import { newPixelArray, type PixelArray, type ValueImage } from "./valueImage";
import { PIXEL_CENTER } from "./valueImageConstants";
import { paintValueImage } from "./valuePainting";
import type { PaintedViewImage } from "$lib/types/dataset";
import type { BoundingBox, Size2D } from "$lib/types/geometry";

/** The numbers that the crop of a value image keeps of it, and where the crop lies in them. */
export interface ValueAreaSample {
  /**
   * The numbers kept, each that of one pixel of the image, exact, row by row: a value image of
   * the type and the format of the image, with no more pixels than the image has under the crop.
   */
  readonly image: ValueImage;
  /**
   * The crop, in the pixels of the sample: drawn on the canvas as the crop of the image would be,
   * it shows the same pixels of the image under the same pixels of the canvas.
   */
  readonly crop: BoundingBox;
}

/** Write access to the numbers of any pixel array, whose element type TypeScript cannot name. */
type Numbers = { [index: number]: number | bigint };

/** The pixels of the image that a sample keeps along one of its axes, and its crop along it. */
interface AxisSample {
  /** The pixels of the image kept, in order: a column or a row of the sample each. */
  readonly pixels: Int32Array;
  /** Where the crop starts, in the pixels of the sample. */
  readonly start: number;
  /** The length of the crop, in the pixels of the sample. */
  readonly length: number;
}

/**
 * The pixel of an axis of the image under the center of each of the `cells` pixels of a canvas
 * that shows the crop from `start` over `length` pixels of it, inside the image or not: the column
 * or the row that `paintValueCrop` takes, computed as it computes it.
 */
function pixelsUnderCells(start: number, length: number, cells: number): Int32Array {
  const step = length / cells;
  const pixels = new Int32Array(cells);
  for (let cell = 0; cell < cells; cell++)
    pixels[cell] = Math.floor(start + (cell + PIXEL_CENTER) * step);
  return pixels;
}

/**
 * What a sample keeps along one axis of the image: the pixels under the cells of the canvas that
 * fall in the image, each once. A canvas that shows fewer pixels than its cells, magnified, keeps
 * the pixels themselves, the crop unchanged: when the drawing would not then take, for each cell,
 * the very pixel that it takes in the image, it keeps a pixel per cell, as a canvas that shows as
 * many pixels as its cells or more does.
 *
 * @returns Null when no cell falls in the image.
 */
function axisSampleOf(
  start: number,
  length: number,
  cells: number,
  extent: number,
): AxisSample | null {
  const under = pixelsUnderCells(start, length, cells);
  let first = -1;
  let last = -1;
  for (let cell = 0; cell < cells; cell++) {
    if (under[cell] < 0 || under[cell] >= extent) continue;
    if (first < 0) first = cell;
    last = cell;
  }
  if (first < 0) return null;
  const low = under[first];
  const high = under[last];
  if (high - low < last - first) {
    // Magnified: the cells take the pixels from `low` to `high`, each of them, some more than once.
    const offset = start - low;
    const taken = pixelsUnderCells(offset, length, cells);
    if (taken.every((pixel, cell) => pixel === under[cell] - low)) {
      const pixels = new Int32Array(high - low + 1);
      for (let index = 0; index < pixels.length; index++) pixels[index] = low + index;
      return { pixels, start: offset, length };
    }
  }
  // A pixel per cell that falls in the image, drawn one to one: exact in whole numbers.
  return { pixels: under.slice(first, last + 1), start: -first, length: cells };
}

/**
 * The numbers that the crop of a value image keeps of it, drawn on a canvas of `target` device
 * pixels (UI-93): those of the pixels of the image under the centers of the pixels of the canvas,
 * as `paintValueCrop` takes them, each kept once and exactly, a `bigint` of 64 bits as one
 * (DATA-66). The sample keeps only the part of the crop that lies in the image, and never more
 * pixels than the image has there: painted on a range and a palette, and drawn on the canvas with
 * its own crop, it shows what the whole image would show.
 *
 * @param crop - The part of the image to show, in its pixels: it may reach past the image.
 * @param target - The size of the canvas, in the pixels of the device.
 * @returns Null when no pixel of the canvas shows a pixel of the image.
 */
export function sampleValueArea(
  image: ValueImage,
  crop: BoundingBox,
  target: Size2D,
): ValueAreaSample | null {
  if (!(crop.width > 0 && crop.height > 0)) return null;
  if (!(Number.isInteger(target.width) && Number.isInteger(target.height))) return null;
  if (target.width < 1 || target.height < 1) return null;
  const columns = axisSampleOf(crop.x, crop.width, target.width, image.width);
  const rows = axisSampleOf(crop.y, crop.height, target.height, image.height);
  if (columns === null || rows === null) return null;
  const width = columns.pixels.length;
  const height = rows.pixels.length;
  const data: PixelArray = newPixelArray(image.dtype, width * height);
  const source = image.data as unknown as Numbers;
  const sample = data as unknown as Numbers;
  for (let row = 0; row < height; row++) {
    const from = rows.pixels[row] * image.width;
    const to = row * width;
    for (let column = 0; column < width; column++)
      sample[to + column] = source[from + columns.pixels[column]];
  }
  return {
    image: { format: image.format, dtype: image.dtype, width, height, data },
    crop: { x: columns.start, y: rows.start, width: columns.length, height: rows.length },
  };
}

/**
 * The numbers that the crop of a value frame keeps (`sampleValueArea`), painted on the range and
 * the palette of its view (UI-93), the pixels that hold no value transparent (UI-102), as the crop
 * of a still image is drawn from the image that the Workspace painted: drawn with the crop of the
 * sample, it shows what the whole frame painted the same way would show.
 *
 * @param shown - The sample, as a value image that keeps the pixel values that apply to its frame.
 * @throws RangeError for a range whose minimum is not below its maximum (`paintValueImage`).
 */
export function paintedSampleOf(
  shown: ShownValueImage,
  range: ValueRange,
  palette: PaletteName,
): PaintedViewImage {
  const { image } = shown;
  return {
    kind: "value",
    view: shown.view,
    width: image.width,
    height: image.height,
    rgba: paintValueImage(image, range, palette, shown.applicable),
  };
}
