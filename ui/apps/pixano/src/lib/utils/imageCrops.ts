/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Where the crops of an image around a shape lie (UI-93), which the inspector's preview, the
 * entity cards and the relink menu show: those of a still image, and those of a frame of a video.
 * They lie in the pixels of the image that the Workspace shows, or of the frame that the app
 * decodes, which have the size of their files, whatever size the dataset records, 0 × 0 included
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

// ─── The crops of frames ────────────────────────────────────────────────────────

/**
 * Whether a shape can have a crop in an image whose size is not known yet, as a frame that the app
 * has not decoded: its numbers are finite, it has an area, and it shares some with the image,
 * whatever the image's size, for a rectangle in fractions of that size, or reaches past the image's
 * top left corner, for one in its pixels. A shape that can (`regionInPixels` says whether it does)
 * has a crop of its frame; one that cannot has none.
 */
export function regionMayHaveCrop(region: ShapeRegion): boolean {
  const { x, y, width, height } = region.box;
  if (![x, y, width, height].every(Number.isFinite)) return false;
  if (width <= 0 || height <= 0 || x + width <= 0 || y + height <= 0) return false;
  return !region.normalized || (x < 1 && y < 1);
}

/**
 * What the crop of a shape on a frame shows: the shape's rectangle, as an entity card and the
 * relink menu show it, or the inspector's preview of it, with its margin.
 */
export type FrameCropArea = "shape" | "preview";

/**
 * Where the crop of a shape on a frame lies, in the pixels of the frame's file, whatever size the
 * dataset records for it (DATA-64): the shape's rectangle (`regionInPixels`), or the inspector's
 * preview of it (`previewCropOf`), as the crops of a still image lie in the image shown.
 *
 * @param size - The size of the frame's file, as the app decoded it.
 * @returns Null for a shape that has no crop in the frame.
 */
export function frameCropAreaOf(
  region: ShapeRegion,
  size: Size2D,
  area: FrameCropArea,
): BoundingBox | null {
  const rect = regionInPixels(region, size);
  if (rect === null) return null;
  return area === "preview" ? previewCropOf(rect, size) : rect;
}

/**
 * How the crop of a shape on a frame fits on the screen: the shape's rectangle in a square of
 * `side` CSS pixels, as an entity card and the relink menu show it, or the inspector's preview,
 * sized between `limits`.
 */
export type FrameCropFit =
  | { readonly area: "shape"; readonly side: number }
  | { readonly area: "preview"; readonly limits: PreviewLimits };

/** Where the crop of a shape on a frame lies, and its size on the screen. */
export interface FrameCropLayout {
  /** Where it lies, in the pixels of the frame's file: it may reach past the frame. */
  readonly crop: BoundingBox;
  /** Its size on the screen, in CSS pixels. */
  readonly size: Size2D;
}

/**
 * The crop of a shape on a frame of `size`, as the crops of a still image are laid out: the shape's
 * rectangle fit in its square (`fitInSquare`), or the preview's crop sized between its limits
 * (`previewSizeOf`). The size on the screen depends on the size of the frame's file, which the
 * app knows once it has decoded it.
 *
 * @returns Null for a shape that has no crop in the frame.
 */
export function frameCropLayoutOf(
  region: ShapeRegion,
  size: Size2D,
  fit: FrameCropFit,
): FrameCropLayout | null {
  const crop = frameCropAreaOf(region, size, fit.area);
  if (crop === null) return null;
  return {
    crop,
    size: fit.area === "preview" ? previewSizeOf(crop, fit.limits) : fitInSquare(crop, fit.side),
  };
}

/** The part of an ordinary image that a crop shows, cut from it as a bitmap of its own. */
export interface ImageAreaCut {
  /** The pixels of the image cut: a rectangle of whole pixels, inside the image. */
  readonly source: BoundingBox;
  /** The size of the bitmap cut from them, in pixels. */
  readonly size: Size2D;
  /** The crop, in the pixels of the bitmap cut: it may reach past it, where it shows nothing. */
  readonly crop: BoundingBox;
}

/**
 * The part of an ordinary image of `size` that the crop `crop` shows on a canvas of `target` device
 * pixels: the whole pixels of the image that the crop overlaps, scaled to the pixels of the canvas
 * that show them, and never to more than the image holds; and the crop in the pixels of that part.
 * The crop of a frame keeps it alone, so that the frame can be let go.
 *
 * @param crop - The part of the image to show, in its pixels: it may reach past the image.
 * @returns Null when the crop shares no area with the image.
 */
export function imageAreaCutOf(
  crop: BoundingBox,
  size: Size2D,
  target: Size2D,
): ImageAreaCut | null {
  const shown = overlapOf(crop, imageBoundsOf(size));
  if (shown === null) return null;
  const left = Math.floor(shown.x);
  const top = Math.floor(shown.y);
  const source = {
    x: left,
    y: top,
    width: Math.ceil(shown.x + shown.width) - left,
    height: Math.ceil(shown.y + shown.height) - top,
  };
  // The pixels of the canvas that show the pixels cut, rounded up, and no more than these pixels.
  const width = Math.max(
    1,
    Math.min(source.width, Math.ceil((target.width * source.width) / crop.width)),
  );
  const height = Math.max(
    1,
    Math.min(source.height, Math.ceil((target.height * source.height) / crop.height)),
  );
  const scaleX = width / source.width;
  const scaleY = height / source.height;
  return {
    source,
    size: { width, height },
    crop: {
      x: (crop.x - left) * scaleX,
      y: (crop.y - top) * scaleY,
      width: crop.width * scaleX,
      height: crop.height * scaleY,
    },
  };
}
