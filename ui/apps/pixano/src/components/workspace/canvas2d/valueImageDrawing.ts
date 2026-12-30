/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * How Canvas2D draws a value image (UI-93, UI-102): the canvas on which its numbers are painted,
 * never smoothed, over a checkerboard of two magentas, colors that no palette gives, which shows
 * through each pixel that holds no value. The squares of the checkerboard keep their size on the
 * screen at every zoom, start at the corner of the image, and cover the image and nothing else:
 * neither the page nor what was drawn before shows through a pixel that holds no value.
 */

import type Konva from "konva";

import { NO_VALUE_DARK_COLOR, NO_VALUE_LIGHT_COLOR, NO_VALUE_SQUARE_PX } from "./konvaConstants";

/** The part of a transform that places a point: `x' = a x + c y + e`, `y' = b x + d y + f`. */
export interface PlaneTransform {
  readonly a: number;
  readonly b: number;
  readonly c: number;
  readonly d: number;
  readonly e: number;
  readonly f: number;
}

/** A rectangle in the pixels of the device. */
export interface DeviceRect {
  readonly left: number;
  readonly top: number;
  readonly width: number;
  readonly height: number;
}

/** Where an image of `width × height` pixels lies on the device, under the transform of its context. */
export function deviceRectOf(transform: PlaneTransform, width: number, height: number): DeviceRect {
  const xs: number[] = [];
  const ys: number[] = [];
  for (const [x, y] of [
    [0, 0],
    [width, 0],
    [0, height],
    [width, height],
  ]) {
    xs.push(transform.a * x + transform.c * y + transform.e);
    ys.push(transform.b * x + transform.d * y + transform.f);
  }
  const left = Math.min(...xs);
  const top = Math.min(...ys);
  return { left, top, width: Math.max(...xs) - left, height: Math.max(...ys) - top };
}

/** The side of a square of the checkerboard in device pixels, the same on the screen at every zoom. */
export function checkerSquareOf(pixelRatio: number): number {
  return Math.max(1, Math.round(NO_VALUE_SQUARE_PX * (pixelRatio > 0 ? pixelRatio : 1)));
}

const patterns = new WeakMap<CanvasRenderingContext2D, Map<number, CanvasPattern>>();

/** The checkerboard of squares of `square` device pixels, made once for each context. */
function checkerboardOf(context: CanvasRenderingContext2D, square: number): CanvasPattern | null {
  let bySquare = patterns.get(context);
  const known = bySquare?.get(square);
  if (known) return known;
  const tile = document.createElement("canvas");
  tile.width = 2 * square;
  tile.height = 2 * square;
  const tileContext = tile.getContext("2d");
  if (!tileContext) return null;
  tileContext.fillStyle = NO_VALUE_LIGHT_COLOR;
  tileContext.fillRect(0, 0, 2 * square, 2 * square);
  tileContext.fillStyle = NO_VALUE_DARK_COLOR;
  tileContext.fillRect(0, 0, square, square);
  tileContext.fillRect(square, square, square, square);
  const pattern = context.createPattern(tile, "repeat");
  if (!pattern) return null;
  if (!bySquare) {
    bySquare = new Map();
    patterns.set(context, bySquare);
  }
  bySquare.set(square, pattern);
  return pattern;
}

/** Whether a transform only scales, by positive factors, and moves: the image is neither turned nor flipped. */
function isUpright(transform: PlaneTransform): boolean {
  return transform.b === 0 && transform.c === 0 && transform.a > 0 && transform.d > 0;
}

/** The rectangle of whole device pixels whose edges are those of `rect`, each rounded to the nearest. */
export function wholePixelRectOf(rect: DeviceRect): DeviceRect {
  const left = Math.round(rect.left);
  const top = Math.round(rect.top);
  return {
    left,
    top,
    width: Math.round(rect.left + rect.width) - left,
    height: Math.round(rect.top + rect.height) - top,
  };
}

/**
 * The scene function of the Konva image of a value image: the checkerboard over the image's
 * bounds, in the pixels of the device, then the image, never smoothed.
 *
 * An upright image and its checkerboard fill the same rectangle of whole device pixels. An edge that
 * fell inside a device pixel would leave that pixel partly covered: the checkerboard would show as
 * a line of magenta beside the image, and tint its first or last row of numbers.
 */
export function drawValueImage(context: Konva.Context, shape: Konva.Shape): void {
  const image = shape.getAttr("image") as CanvasImageSource | undefined;
  if (!image) return;
  const width = shape.width();
  const height = shape.height();
  const native = context._context;
  const pattern = checkerboardOf(native, checkerSquareOf(context.canvas.getPixelRatio()));
  const transform = native.getTransform();
  if (isUpright(transform)) {
    const rect = wholePixelRectOf(deviceRectOf(transform, width, height));
    native.save();
    // The squares start at the corner of the image.
    native.setTransform(1, 0, 0, 1, rect.left, rect.top);
    native.imageSmoothingEnabled = false;
    if (pattern) {
      native.fillStyle = pattern;
      native.fillRect(0, 0, rect.width, rect.height);
    }
    native.drawImage(image, 0, 0, rect.width, rect.height);
    native.restore();
    return;
  }
  if (pattern) {
    const rect = deviceRectOf(transform, width, height);
    const originX = Math.round(rect.left);
    const originY = Math.round(rect.top);
    native.save();
    // The squares start at the corner of the image, whole device pixels apart.
    native.setTransform(1, 0, 0, 1, originX, originY);
    native.imageSmoothingEnabled = false;
    native.fillStyle = pattern;
    native.fillRect(rect.left - originX, rect.top - originY, rect.width, rect.height);
    native.restore();
  }
  // Konva restores the context after the scene function: the layer smooths ordinary images still.
  context.setAttr("imageSmoothingEnabled", false);
  context.drawImage(image, 0, 0, width, height);
}
