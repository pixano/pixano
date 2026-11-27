/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { BoundingBox, Point2D } from "$lib/types/geometry";

/**
 * Pure geometry helpers for rectangle/bbox calculations and canvas view transforms.
 * No Konva stage lookups — all data is passed as parameters.
 */

// --- Rectangle / BBox helpers ---

/**
 * Normalize a rect after transform: collapse scale into width/height.
 */
export function normalizeRectAfterTransform(attrs: {
  x: number;
  y: number;
  width: number;
  height: number;
  scaleX: number;
  scaleY: number;
}): BoundingBox {
  return {
    x: attrs.x,
    y: attrs.y,
    width: attrs.width * attrs.scaleX,
    height: attrs.height * attrs.scaleY,
  };
}

/**
 * Compute normalised [x, y, w, h] coords relative to image dimensions.
 */
export function getRectNormalizedCoords(
  rectX: number,
  rectY: number,
  rectWidth: number,
  rectHeight: number,
  imageWidth: number,
  imageHeight: number,
): [number, number, number, number] {
  return [
    rectX / imageWidth,
    rectY / imageHeight,
    rectWidth / imageWidth,
    rectHeight / imageHeight,
  ];
}

/**
 * Clamp a dragged rectangle to stay within image boundaries.
 */
export function clampRectToImage(
  rectX: number,
  rectY: number,
  rectWidth: number,
  rectHeight: number,
  imageWidth: number,
  imageHeight: number,
): Point2D {
  return {
    x: Math.max(0, Math.min(rectX, imageWidth - rectWidth)),
    y: Math.max(0, Math.min(rectY, imageHeight - rectHeight)),
  };
}

/**
 * How close to an edge of the image a box's edge may land and still be on it, in normalized
 * units. A box let go on the edge comes back from pixels a float's error away from it —
 * -8.9e-18, a hair past the left edge, which the server refuses — while a pixel of an image
 * even 100 000 px wide is 1e-5. Anything this close is the edge itself.
 */
export const IMAGE_EDGE_TOLERANCE = 1e-9;

/** How a cut treats a box lying wholly beyond an edge of the image. */
export interface CutRectOptions {
  /** The least width and height the box keeps, in image pixels. */
  minSize?: number;
  /**
   * Keep a box lying wholly beyond an edge, at the least size against that edge, instead of
   * dropping it. A resize keeps it: a box on an edge, its other handle taken past that same
   * edge, would otherwise vanish under the person's hand. A new box drawn off the image is
   * dropped: there is nothing of the image in it.
   */
  keepOutside?: boolean;
}

/**
 * A box cut at the image's edges, in image pixels: what lies beyond an edge is not the
 * image's, and the server refuses a box that starts before the image.
 *
 * A negative width or height — a box drawn up or to the left — is turned the right way first.
 * The cut never leaves less than the least size, against the edge it lies on: a box of no
 * width is stored by the server, and no handle can resize it again.
 *
 * @returns The part of the box on the image, or null when its numbers are not finite, the
 *   image has no size, or the box lies wholly beyond an edge and `keepOutside` is not set.
 */
export function cutRectToImage(
  rect: BoundingBox,
  imageWidth: number,
  imageHeight: number,
  { minSize = 1, keepOutside = false }: CutRectOptions = {},
): BoundingBox | null {
  const numbers = [rect.x, rect.y, rect.width, rect.height, imageWidth, imageHeight];
  if (!numbers.every(Number.isFinite) || imageWidth <= 0 || imageHeight <= 0) return null;
  const horizontal = cutSpan(rect.x, rect.x + rect.width, imageWidth, minSize, keepOutside);
  const vertical = cutSpan(rect.y, rect.y + rect.height, imageHeight, minSize, keepOutside);
  if (!horizontal || !vertical) return null;
  return {
    x: horizontal[0],
    y: vertical[0],
    width: horizontal[1] - horizontal[0],
    height: vertical[1] - vertical[0],
  };
}

/**
 * One axis of `cutRectToImage`: the span between `a` and `b`, cut to `[0, limit]`, then given
 * back the least length if the cut left it less — from the edge it starts at, unless that
 * would take it past the far edge, where it then lies.
 */
function cutSpan(
  a: number,
  b: number,
  limit: number,
  minSize: number,
  keepOutside: boolean,
): [number, number] | null {
  const start = Math.min(a, b);
  const end = Math.max(a, b);
  if ((end <= 0 || start >= limit) && !keepOutside) return null;
  const low = Math.min(limit, Math.max(0, start));
  const high = Math.min(limit, Math.max(0, end));
  if (high - low >= minSize) return [low, high];
  // An image narrower than the least size holds a box as wide as itself.
  const length = Math.min(limit, minSize);
  return low + length <= limit ? [low, low + length] : [limit - length, limit];
}

/** A normalized value put on the image's edge it lands within `IMAGE_EDGE_TOLERANCE` of, if any. */
function onImageEdge(value: number): number {
  if (Math.abs(value) <= IMAGE_EDGE_TOLERANCE) return 0;
  if (Math.abs(1 - value) <= IMAGE_EDGE_TOLERANCE) return 1;
  return value;
}

/**
 * The last guard before a box leaves the canvas: normalized `[x, y, w, h]` kept inside the
 * image — `x, y ≥ 0`, `x + w ≤ 1`, `y + h ≤ 1` — with float noise at an edge put on it.
 *
 * @returns The coordinates inside the image, or null when one of them is not finite.
 */
export function clampNormalizedCoords([x, y, w, h]: readonly number[]):
  [number, number, number, number] | null {
  if (![x, y, w, h].every(Number.isFinite)) return null;
  const [left, width] = clampUnitSpan(x, w);
  const [top, height] = clampUnitSpan(y, h);
  return [left, top, width, height];
}

/**
 * One axis of `clampNormalizedCoords`, as a start and a size. A span already inside the image
 * comes back as it went in: recomputing its size from its two ends would add float noise to
 * every edit of a box that was never past an edge.
 */
function clampUnitSpan(start: number, size: number): [number, number] {
  const end = start + size;
  const low = onImageEdge(Math.min(1, Math.max(0, Math.min(start, end))));
  const high = onImageEdge(Math.min(1, Math.max(0, Math.max(start, end))));
  if (size >= 0 && low === start && high === end) return [start, size];
  return [low, high - low];
}

// --- View transform helpers ---

export interface ViewTransform {
  readonly x: number;
  readonly y: number;
  readonly scaleX: number;
  readonly scaleY: number;
}

/**
 * Compute the initial view transform to fit an image in a grid cell.
 */
export function computeViewTransform(
  containerWidth: number,
  containerHeight: number,
  imageWidth: number,
  imageHeight: number,
  gridCols: number,
  gridRows: number,
  gridIndex: number,
): ViewTransform {
  const cellWidth = containerWidth / gridCols;
  const cellHeight = containerHeight / gridRows;

  const scaleByWidth = cellWidth / imageWidth;
  const scaleByHeight = cellHeight / imageHeight;
  const scale = Math.min(scaleByWidth, scaleByHeight);

  const gridX = gridIndex % gridCols;
  const gridY = Math.floor(gridIndex / gridCols);

  const offsetX = (cellWidth - imageWidth * scale) / 2 + gridX * cellWidth;
  const offsetY = (cellHeight - imageHeight * scale) / 2 + gridY * cellHeight;

  return { x: offsetX, y: offsetY, scaleX: scale, scaleY: scale };
}

/**
 * Compute a new view transform after a wheel-zoom event.
 */
export function zoomViewTransform(
  current: ViewTransform,
  direction: number,
  pointerX: number,
  pointerY: number,
  zoomSpeed: number = 1.05,
): ViewTransform {
  const oldScale = current.scaleX;

  const mousePointTo = {
    x: (pointerX - current.x) / oldScale,
    y: (pointerY - current.y) / oldScale,
  };

  const newScale = direction > 0 ? oldScale * zoomSpeed : oldScale / zoomSpeed;

  return {
    x: pointerX - mousePointTo.x * newScale,
    y: pointerY - mousePointTo.y * newScale,
    scaleX: newScale,
    scaleY: newScale,
  };
}
