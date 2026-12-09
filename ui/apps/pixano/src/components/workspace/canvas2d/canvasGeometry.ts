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

/** A point of a view, in image pixels, kept on the image: past an edge, it is put on it. */
export function clampPointToImage(
  point: Point2D,
  imageWidth: number,
  imageHeight: number,
): Point2D {
  return {
    x: Math.min(imageWidth, Math.max(0, point.x)),
    y: Math.min(imageHeight, Math.max(0, point.y)),
  };
}

/**
 * A box cut at the image's edges, both given in the same coordinates — the absolute ones a
 * Konva Transformer hands its `boundBoxFunc`, where a width or height may be negative while a
 * handle crosses the opposite edge. A box taken wholly past an edge keeps `minSize` against it.
 *
 * A proportional resize (Shift, or Alt and Shift, on a corner handle) keeps its proportions: when
 * `oldBox` is given and `box` has its ratio, the box shrinks by one factor about the point that
 * stays still, rather than being cut on each side apart.
 *
 * @param oldBox The box before this step of the gesture, as Konva gives it to `boundBoxFunc`.
 * @returns The box on the image, with any other field it carries (a Transformer's rotation)
 *   kept; the box unchanged when its numbers are not finite.
 */
export function boundBoxToImage<T extends BoundingBox>(
  box: T,
  image: BoundingBox,
  minSize: number,
  oldBox?: BoundingBox,
): T {
  const scaled = oldBox ? fitProportionally(box, oldBox, image, minSize) : null;
  if (scaled) return scaled;
  const cut = cutRectToImage(
    { x: box.x - image.x, y: box.y - image.y, width: box.width, height: box.height },
    image.width,
    image.height,
    { minSize, keepOutside: true },
  );
  if (!cut) return box;
  return { ...box, x: cut.x + image.x, y: cut.y + image.y, width: cut.width, height: cut.height };
}

/** Tolerance on a ratio, and on the position of the point a resize keeps still. */
const RATIO_TOLERANCE = 1e-4;
const FIXED_POINT_TOLERANCE = 1e-3;

/**
 * Where a box's point lies as fractions of its size: a corner, or the centre for a resize centred
 * with Alt. The one whose position does not move between two steps is what a resize turns about.
 */
const STILL_POINT_CANDIDATES: ReadonlyArray<readonly [number, number]> = [
  [0, 0],
  [1, 0],
  [0, 1],
  [1, 1],
  [0.5, 0.5],
];

function insideImage(box: BoundingBox, image: BoundingBox): boolean {
  const e = FIXED_POINT_TOLERANCE;
  return (
    box.x >= image.x - e &&
    box.y >= image.y - e &&
    box.x + box.width <= image.x + image.width + e &&
    box.y + box.height <= image.y + image.height + e
  );
}

/**
 * A proportional resize past the image's edges, shrunk by one factor about the point it keeps
 * still, so that it keeps its ratio and stops on the edge it reaches first.
 *
 * @returns The fitted box; null when the resize is not proportional, when no point stays still,
 *   or when the fitted box would be smaller than `minSize`: the caller then cuts each side apart.
 */
function fitProportionally<T extends BoundingBox>(
  box: T,
  oldBox: BoundingBox,
  image: BoundingBox,
  minSize: number,
): T | null {
  const { width, height } = box;
  if (!(width > 0 && height > 0 && oldBox.width > 0 && oldBox.height > 0)) return null;
  if (insideImage(box, image)) return null;
  // Konva keeps the ratio only on a corner handle, with Shift (or keepRatio): both sides change.
  if (width === oldBox.width || height === oldBox.height) return null;
  const ratio = width * oldBox.height;
  if (Math.abs(ratio - height * oldBox.width) > RATIO_TOLERANCE * ratio) return null;

  const still = STILL_POINT_CANDIDATES.find(
    ([u, v]) =>
      Math.abs(box.x + u * width - (oldBox.x + u * oldBox.width)) <= FIXED_POINT_TOLERANCE &&
      Math.abs(box.y + v * height - (oldBox.y + v * oldBox.height)) <= FIXED_POINT_TOLERANCE,
  );
  if (!still) return null;
  const [u, v] = still;
  const fx = box.x + u * width;
  const fy = box.y + v * height;

  // The largest factor, at most 1, that keeps each side of the box on the image.
  let factor = 1;
  if (u > 0) factor = Math.min(factor, (fx - image.x) / (u * width));
  if (u < 1) factor = Math.min(factor, (image.x + image.width - fx) / ((1 - u) * width));
  if (v > 0) factor = Math.min(factor, (fy - image.y) / (v * height));
  if (v < 1) factor = Math.min(factor, (image.y + image.height - fy) / ((1 - v) * height));
  if (!(factor * Math.min(width, height) >= minSize)) return null;

  return {
    ...box,
    x: fx - u * width * factor,
    y: fy - v * height * factor,
    width: width * factor,
    height: height * factor,
  };
}

/** What `imageBoundBoxFunc` needs of a Konva node: the absolute transform of its parent. */
export interface AbsolutelyPlaced {
  getAbsoluteTransform(): { point(point: Point2D): Point2D };
}

/**
 * A Konva Transformer's `boundBoxFunc` that stops the box at the image's edges while a handle
 * goes past them: the box shown is the box saved. Konva applies it before it resizes the node,
 * then puts the handles back on the bounded box.
 *
 * @param parent Gives the parent of the transformed node, whose coordinates are image pixels.
 * @param imageSize Gives the image's size in pixels; no bound while it is unknown.
 */
export function imageBoundBoxFunc<T extends BoundingBox>(
  parent: () => AbsolutelyPlaced | null | undefined,
  imageSize: () => { width: number; height: number },
): (oldBox: T, newBox: T) => T {
  return (oldBox, newBox) => {
    const node = parent();
    const { width, height } = imageSize();
    if (!node || !width || !height) return newBox;
    const transform = node.getAbsoluteTransform();
    const topLeft = transform.point({ x: 0, y: 0 });
    const bottomRight = transform.point({ x: width, y: height });
    const image = {
      x: topLeft.x,
      y: topLeft.y,
      width: bottomRight.x - topLeft.x,
      height: bottomRight.y - topLeft.y,
    };
    // At least one image pixel, in absolute units.
    return boundBoxToImage(newBox, image, image.width / width, oldBox);
  };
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
