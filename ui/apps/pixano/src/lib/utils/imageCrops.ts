/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Where the crops of a still image around a shape lie (UI-93), which the inspector's preview, the
 * entity cards and the relink menu show. They lie in the pixels of the image that the Workspace
 * shows, which has the size of its file, whatever size the dataset records, 0 × 0 included
 * (DATA-64).
 */

import { PREVIEW_CROP_MARGIN } from "$lib/constants/workspaceConstants";
import {
  BaseSchema,
  type Annotation,
  type BBox,
  type Mask,
  type MultiPath,
} from "$lib/types/dataset";
import type { BoundingBox, Size2D } from "$lib/types/geometry";

/** The rectangle of a shape, as its annotation holds it. */
export interface ShapeRegion {
  readonly box: BoundingBox;
  /** Whether the box is in fractions of the size of its image, rather than in its pixels. */
  readonly normalized: boolean;
}

/** The fewest numbers of a box: a corner and a size, or two corners. */
const BOX_NUMBERS = 4;

/** The format of a box written as two corners, rather than as a corner and a size. */
const CORNERS_FORMAT = "xyxy";

/** The numbers of a point of a polygon or a polyline. */
const POINT_NUMBERS = 2;

/**
 * The rectangle of a shape, as its annotation holds it: a box as it is written, a mask by the
 * bounds of its pixels, a polygon or a polyline by the bounds of its points, which are in fractions
 * of the size of the image. Null for any other annotation, and for one that holds no rectangle.
 */
export function shapeRegionOf(annotation: Annotation): ShapeRegion | null {
  if (annotation.is_type(BaseSchema.BBox)) {
    const { coords, format, is_normalized } = (annotation as BBox).data;
    if (!Array.isArray(coords) || coords.length < BOX_NUMBERS) return null;
    const [x, y, third, fourth] = coords;
    const corners = format === CORNERS_FORMAT;
    return {
      box: { x, y, width: corners ? third - x : third, height: corners ? fourth - y : fourth },
      normalized: Boolean(is_normalized),
    };
  }
  if (annotation.is_type(BaseSchema.Mask)) {
    const bounds = (annotation as Mask).ui.bounds;
    if (!bounds) return null;
    const { x, y, width, height } = bounds;
    return { box: { x, y, width, height }, normalized: false };
  }
  if (annotation.is_type(BaseSchema.MultiPath)) {
    const coords = (annotation as MultiPath).data.coords;
    if (!Array.isArray(coords)) return null;
    let left = Infinity;
    let top = Infinity;
    let right = -Infinity;
    let bottom = -Infinity;
    for (let index = 0; index + 1 < coords.length; index += POINT_NUMBERS) {
      left = Math.min(left, coords[index]);
      right = Math.max(right, coords[index]);
      top = Math.min(top, coords[index + 1]);
      bottom = Math.max(bottom, coords[index + 1]);
    }
    if (left > right || top > bottom) return null;
    return {
      box: { x: left, y: top, width: right - left, height: bottom - top },
      normalized: true,
    };
  }
  return null;
}

/** The whole of an image of `size`, in its pixels. */
export function imageBoundsOf(size: Size2D): BoundingBox {
  return { x: 0, y: 0, width: size.width, height: size.height };
}

/** Where two rectangles overlap, or null when they share no area. */
export function overlapOf(a: BoundingBox, b: BoundingBox): BoundingBox | null {
  const left = Math.max(a.x, b.x);
  const top = Math.max(a.y, b.y);
  const right = Math.min(a.x + a.width, b.x + b.width);
  const bottom = Math.min(a.y + a.height, b.y + b.height);
  return right > left && bottom > top
    ? { x: left, y: top, width: right - left, height: bottom - top }
    : null;
}

/**
 * The rectangle of a shape in the pixels of an image of `size`: a rectangle in fractions of the
 * size of its image times that size, one in pixels as it is. Null when its numbers are not finite,
 * when it has no area, or when it shares none with the image: such a shape has no crop.
 */
export function regionInPixels(region: ShapeRegion, size: Size2D): BoundingBox | null {
  const scaleX = region.normalized ? size.width : 1;
  const scaleY = region.normalized ? size.height : 1;
  const rect = {
    x: region.box.x * scaleX,
    y: region.box.y * scaleY,
    width: region.box.width * scaleX,
    height: region.box.height * scaleY,
  };
  if (![rect.x, rect.y, rect.width, rect.height].every(Number.isFinite)) return null;
  if (rect.width <= 0 || rect.height <= 0) return null;
  return overlapOf(rect, imageBoundsOf(size)) ? rect : null;
}

/**
 * The crop of the inspector's preview of a shape: its rectangle, with a margin of a fifth of its
 * size on each side, cut to the image.
 *
 * @param rect - The rectangle of the shape, in the pixels of the image (`regionInPixels`).
 * @param size - The size of the image.
 */
export function previewCropOf(rect: BoundingBox, size: Size2D): BoundingBox {
  const marginX = rect.width * PREVIEW_CROP_MARGIN;
  const marginY = rect.height * PREVIEW_CROP_MARGIN;
  const grown = {
    x: rect.x - marginX,
    y: rect.y - marginY,
    width: rect.width + 2 * marginX,
    height: rect.height + 2 * marginY,
  };
  return overlapOf(grown, imageBoundsOf(size)) ?? rect;
}

/** The sizes, in CSS pixels, between which the inspector shows the preview of a crop. */
export interface PreviewLimits {
  readonly minSide: number;
  readonly maxWidth: number;
  readonly maxHeight: number;
}

/**
 * The size of the preview of a crop on the screen, in CSS pixels, its proportions kept: grown
 * until its longer side reaches `minSide`, then shrunk to fit in `maxHeight` and in `maxWidth`.
 */
export function previewSizeOf(crop: Size2D, limits: PreviewLimits): Size2D {
  let width = crop.width;
  let height = crop.height;
  const longer = Math.max(width, height);
  if (longer < limits.minSide) {
    const ratio = longer / limits.minSide;
    width /= ratio;
    height /= ratio;
  }
  if (height > limits.maxHeight) {
    const ratio = height / limits.maxHeight;
    width /= ratio;
    height /= ratio;
  }
  if (width > limits.maxWidth) {
    const ratio = width / limits.maxWidth;
    width /= ratio;
    height /= ratio;
  }
  return { width, height };
}

/**
 * The size of a crop fit in a square of `side` CSS pixels, its proportions kept, as an entity
 * card and the relink menu show it.
 */
export function fitInSquare(crop: Size2D, side: number): Size2D {
  const aspect = crop.width / crop.height;
  return aspect >= 1
    ? { width: side, height: side / aspect }
    : { width: side * aspect, height: side };
}
