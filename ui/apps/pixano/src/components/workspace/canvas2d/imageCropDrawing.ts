/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * How the crop of a still image around a shape is drawn on its canvas, in the inspector's preview,
 * an entity card or the relink menu (UI-93): from the image that the Workspace shows for its view,
 * never from its file again. The crop of a value image takes the colors that the Workspace painted
 * on the range and the palette of the view, each pixel the color of one pixel of the image, never
 * blended, and the checkerboard of the canvas, two magentas that no palette gives, where the image
 * holds no value (UI-102). The crop of an ordinary image is drawn smoothed, as the browser shows an
 * image (UI-103).
 */

import { NO_VALUE_DARK_RGB, NO_VALUE_LIGHT_RGB } from "./konvaConstants";
import { checkerSquareOf } from "./valueImageDrawing";
import type { OrdinaryViewImage, PaintedViewImage, ShownViewImage } from "$lib/types/dataset";
import type { BoundingBox, Size2D } from "$lib/types/geometry";
import { imageBoundsOf, overlapOf } from "$lib/utils/imageCrops";
import { packRgba } from "$lib/valueImages/palettes";
import { OPAQUE_ALPHA, RGBA_CHANNELS } from "$lib/valueImages/valueImageConstants";

/** Where the center of a pixel lies, from its corner. */
const PIXEL_CENTER = 0.5;

/** The column of a canvas that no pixel of the image lies under. */
const BEYOND_IMAGE = -1;

/** The squares of the checkerboard alternate between two colors. */
const CHECKER_COLORS = 2;

/** The two squares of the checkerboard, and the bits of the alpha, as a pixel of 32 bits. */
const DARK_SQUARE = packRgba(...NO_VALUE_DARK_RGB, OPAQUE_ALPHA);
const LIGHT_SQUARE = packRgba(...NO_VALUE_LIGHT_RGB, OPAQUE_ALPHA);
const ALPHA_BITS = packRgba(0, 0, 0, OPAQUE_ALPHA);

/** RGBA bytes as one word of 32 bits per pixel, copied when they do not start on a word. */
function pixelWords(rgba: Uint8ClampedArray): Uint32Array {
  const aligned = rgba.byteOffset % Uint32Array.BYTES_PER_ELEMENT === 0 ? rgba : rgba.slice();
  return new Uint32Array(aligned.buffer, aligned.byteOffset, aligned.length / RGBA_CHANNELS);
}

/** A canvas of the browser, as a crop is drawn on it. */
export interface CropCanvas {
  width: number;
  height: number;
  getContext(kind: "2d"): CanvasRenderingContext2D | null;
}

/**
 * The size, in the pixels of the device, of the canvas of a crop of `size` CSS pixels on a screen
 * of `pixelRatio` device pixels to the CSS pixel: one device pixel at least on each side.
 */
export function cropCanvasSizeOf(size: Size2D, pixelRatio: number): Size2D {
  const ratio = pixelRatio > 0 ? pixelRatio : 1;
  return {
    width: Math.max(1, Math.round(size.width * ratio)),
    height: Math.max(1, Math.round(size.height * ratio)),
  };
}

/**
 * The colors of the canvas of a crop of a value image, row by row, four bytes per pixel (UI-93).
 * Each pixel of the canvas takes the color of the pixel of the image under its center, never
 * blended with another. One under which the image holds no value shows the checkerboard of the
 * canvas, in squares of `square` pixels from the corner of the canvas (UI-102), and one beyond the
 * image stays transparent.
 *
 * @param image - The value image, as the Workspace painted it on the range and the palette of its
 *   view.
 * @param crop - The part of the image to show, in its pixels: it may reach past the image.
 * @param target - The size of the canvas, in the pixels of the device.
 * @param square - The side of a square of the checkerboard, in the pixels of the device.
 */
export function paintValueCrop(
  image: PaintedViewImage,
  crop: BoundingBox,
  target: Size2D,
  square: number,
): Uint8ClampedArray<ArrayBuffer> {
  const { width, height } = target;
  const words = new Uint32Array(width * height);
  const colors = new Uint8ClampedArray(words.buffer);
  if (!(crop.width > 0 && crop.height > 0)) return colors;
  const painted = pixelWords(image.rgba);
  const side = Math.max(1, Math.floor(square));
  const stepX = crop.width / width;
  const stepY = crop.height / height;
  // The column of the image under each column of the canvas, and the parity of its square.
  const columns = new Int32Array(width);
  const columnParity = new Uint8Array(width);
  for (let column = 0; column < width; column++) {
    const x = Math.floor(crop.x + (column + PIXEL_CENTER) * stepX);
    columns[column] = x >= 0 && x < image.width ? x : BEYOND_IMAGE;
    columnParity[column] = Math.floor(column / side) % CHECKER_COLORS;
  }
  for (let row = 0; row < height; row++) {
    const y = Math.floor(crop.y + (row + PIXEL_CENTER) * stepY);
    if (y < 0 || y >= image.height) continue;
    const imageRow = y * image.width;
    const rowStart = row * width;
    const rowParity = Math.floor(row / side) % CHECKER_COLORS;
    for (let column = 0; column < width; column++) {
      const x = columns[column];
      if (x === BEYOND_IMAGE) continue;
      const pixel = painted[imageRow + x];
      // The squares alternate as those behind the value image on the canvas, a dark one first.
      words[rowStart + column] =
        (pixel & ALPHA_BITS) !== 0
          ? pixel
          : rowParity === columnParity[column]
            ? DARK_SQUARE
            : LIGHT_SQUARE;
    }
  }
  return colors;
}

/**
 * Draw the crop of an ordinary image on a canvas of `target` device pixels, smoothed as the
 * browser shows an image: the part of the crop beyond the image stays transparent.
 *
 * @param crop - The part of the image to show, in its pixels: it may reach past the image.
 */
export function drawOrdinaryCrop(
  context: CanvasRenderingContext2D,
  image: OrdinaryViewImage,
  crop: BoundingBox,
  target: Size2D,
): void {
  const shown = overlapOf(crop, imageBoundsOf(image));
  if (!shown) return;
  const scaleX = target.width / crop.width;
  const scaleY = target.height / crop.height;
  context.imageSmoothingEnabled = true;
  context.imageSmoothingQuality = "high";
  context.drawImage(
    image.element,
    shown.x,
    shown.y,
    shown.width,
    shown.height,
    (shown.x - crop.x) * scaleX,
    (shown.y - crop.y) * scaleY,
    shown.width * scaleX,
    shown.height * scaleY,
  );
}

/**
 * Draw the crop of the image that a view shows on its canvas, of `size` CSS pixels on a screen of
 * `pixelRatio` device pixels to the CSS pixel (UI-93). The canvas takes that size in the pixels of
 * the device, which clears it.
 *
 * @param crop - The part of the image to show, in its pixels: it may reach past the image.
 */
export function drawImageCrop(
  canvas: CropCanvas,
  image: ShownViewImage,
  crop: BoundingBox,
  size: Size2D,
  pixelRatio: number,
): void {
  const target = cropCanvasSizeOf(size, pixelRatio);
  canvas.width = target.width;
  canvas.height = target.height;
  const context = canvas.getContext("2d");
  if (!context) return;
  if (image.kind === "value") {
    const colors = paintValueCrop(image, crop, target, checkerSquareOf(pixelRatio));
    context.putImageData(new ImageData(colors, target.width, target.height), 0, 0);
  } else {
    drawOrdinaryCrop(context, image, crop, target);
  }
}
