/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import {
  PREVIEW_MAX_HEIGHT,
  PREVIEW_MAX_WIDTH,
  PREVIEW_MIN_SIDE,
} from "$lib/constants/workspaceConstants";
import { Annotation, type Mask } from "$lib/types/dataset";
import {
  fitInSquare,
  frameCropAreaOf,
  frameCropLayoutOf,
  imageAreaCutOf,
  overlapOf,
  previewCropOf,
  previewSizeOf,
  regionInPixels,
  regionMayHaveCrop,
  shapeRegionOf,
  type ShapeRegion,
} from "$lib/utils/imageCrops";

// Where the crop of an image around a shape lies (UI-93): in the pixels of the image that the
// Workspace shows, or of the frame that the app decodes, which have the size of their files,
// whatever size the dataset records (DATA-64).

type Table = "bboxes" | "masks" | "multi_paths" | "keypoints";

/** An annotation of a table, read as the Workspace reads it. */
function annotationOf(table: Table, fields: Record<string, unknown>): Annotation {
  const component = {
    id: `${table}-1`,
    record_id: "record-1",
    view_id: "view-1",
    entity_id: "entity-1",
    source_type: "human",
    source_name: "Pixano",
    source_metadata: "{}",
    created_at: "",
    updated_at: "",
    ...fields,
  } as RecordComponentResponse;
  const raw = toRawAnnotation(component, new Map([["view-1", "depth"]]), table);
  return Annotation.deepCreateInstanceArray({ [table]: [raw] })[table][0];
}

const box = (coords: number[], is_normalized: boolean, format = "xywh") =>
  annotationOf("bboxes", { coords, format, is_normalized, confidence: 1 });

describe("the rectangle of a shape, as its annotation holds it", () => {
  it("is a box as it is written, in fractions of its image or in its pixels", () => {
    expect(shapeRegionOf(box([0.1, 0.2, 0.3, 0.4], true))).toEqual({
      box: { x: 0.1, y: 0.2, width: 0.3, height: 0.4 },
      normalized: true,
    });
    expect(shapeRegionOf(box([10, 20, 30, 40], false))).toEqual({
      box: { x: 10, y: 20, width: 30, height: 40 },
      normalized: false,
    });
  });

  it("reads a box written as its two corners as the canvas reads it", () => {
    expect(shapeRegionOf(box([10, 20, 40, 60], false, "xyxy"))).toEqual({
      box: { x: 10, y: 20, width: 30, height: 40 },
      normalized: false,
    });
  });

  it("is the bounds of the pixels of a mask, in pixels", () => {
    const mask = annotationOf("masks", { size: [480, 640], counts: [] }) as Mask;
    expect(shapeRegionOf(mask)).toBeNull();
    mask.ui.bounds = { x: 5, y: 6, width: 7, height: 8 };
    expect(shapeRegionOf(mask)).toEqual({
      box: { x: 5, y: 6, width: 7, height: 8 },
      normalized: false,
    });
  });

  it("is the bounds of the points of a polygon or a polyline, in fractions of its image", () => {
    const path = annotationOf("multi_paths", {
      coords: [0.5, 0.25, 0.1, 0.75, 0.3, 0.5],
      num_points: [3],
      is_closed: true,
    });
    expect(shapeRegionOf(path)).toEqual({
      box: { x: 0.1, y: 0.25, width: 0.4, height: 0.5 },
      normalized: true,
    });
    const empty = annotationOf("multi_paths", { coords: [], num_points: [], is_closed: false });
    expect(shapeRegionOf(empty)).toBeNull();
  });

  it("is none for another annotation", () => {
    const keypoints = annotationOf("keypoints", { coords: [0.1, 0.2], states: ["visible"] });
    expect(shapeRegionOf(keypoints)).toBeNull();
  });
});

describe("the rectangle of a shape in the pixels of the image shown (DATA-64)", () => {
  const file = { width: 640, height: 480 };

  it("places a rectangle in fractions of its image by the size of the file", () => {
    const region = { box: { x: 0.25, y: 0.5, width: 0.5, height: 0.25 }, normalized: true };
    expect(regionInPixels(region, file)).toEqual({ x: 160, y: 240, width: 320, height: 120 });
    // The same fractions of a file of another size than the dataset records.
    expect(regionInPixels(region, { width: 3, height: 2 })).toEqual({
      x: 0.75,
      y: 1,
      width: 1.5,
      height: 0.5,
    });
  });

  it("keeps a rectangle in pixels as it is", () => {
    const region = { box: { x: 10, y: 20, width: 30, height: 40 }, normalized: false };
    expect(regionInPixels(region, file)).toEqual({ x: 10, y: 20, width: 30, height: 40 });
  });

  it("gives no crop for a rectangle of no area, of numbers that are not finite, or outside the image", () => {
    const pixels = (x: number, y: number, width: number, height: number) => ({
      box: { x, y, width, height },
      normalized: false,
    });
    expect(regionInPixels(pixels(10, 20, 0, 40), file)).toBeNull();
    expect(regionInPixels(pixels(10, 20, 30, -1), file)).toBeNull();
    expect(regionInPixels(pixels(Number.NaN, 20, 30, 40), file)).toBeNull();
    expect(regionInPixels(pixels(10, 20, Infinity, 40), file)).toBeNull();
    expect(regionInPixels(pixels(640, 0, 30, 40), file)).toBeNull();
    expect(regionInPixels(pixels(-30, 0, 30, 40), file)).toBeNull();
    // One that reaches past the image keeps its whole rectangle.
    expect(regionInPixels(pixels(-10, 470, 30, 40), file)).toEqual({
      x: -10,
      y: 470,
      width: 30,
      height: 40,
    });
  });

  it("finds where two rectangles overlap", () => {
    const image = { x: 0, y: 0, width: 640, height: 480 };
    expect(overlapOf({ x: -10, y: 470, width: 30, height: 40 }, image)).toEqual({
      x: 0,
      y: 470,
      width: 20,
      height: 10,
    });
    expect(overlapOf({ x: 640, y: 0, width: 5, height: 5 }, image)).toBeNull();
  });
});

describe("the crop of the inspector's preview", () => {
  const file = { width: 640, height: 480 };

  it("adds a fifth of the shape's size on each side", () => {
    expect(previewCropOf({ x: 100, y: 100, width: 50, height: 100 }, file)).toEqual({
      x: 90,
      y: 80,
      width: 70,
      height: 140,
    });
  });

  it("cuts it to the image", () => {
    expect(previewCropOf({ x: 0, y: 400, width: 100, height: 80 }, file)).toEqual({
      x: 0,
      y: 384,
      width: 120,
      height: 96,
    });
    expect(previewCropOf({ x: 600, y: 10, width: 40, height: 20 }, file)).toEqual({
      x: 592,
      y: 6,
      width: 48,
      height: 28,
    });
  });

  it("is sized as before: grown to its least side, then fit in its height and its width", () => {
    const limits = {
      minSide: PREVIEW_MIN_SIDE,
      maxHeight: PREVIEW_MAX_HEIGHT,
      maxWidth: PREVIEW_MAX_WIDTH,
    };
    expect(previewSizeOf({ width: 30, height: 15 }, limits)).toEqual({ width: 180, height: 90 });
    expect(previewSizeOf({ width: 100, height: 400 }, limits)).toEqual({
      width: 50,
      height: 200,
    });
    expect(previewSizeOf({ width: 900, height: 300 }, limits)).toEqual({
      width: 300,
      height: 100,
    });
    expect(previewSizeOf({ width: 250, height: 190 }, limits)).toEqual({
      width: 250,
      height: 190,
    });
  });
});

describe("the crop of an entity card and of the relink menu", () => {
  it("fits in its square, its proportions kept", () => {
    expect(fitInSquare({ width: 200, height: 100 }, 36)).toEqual({ width: 36, height: 18 });
    expect(fitInSquare({ width: 1, height: 4 }, 36)).toEqual({ width: 9, height: 36 });
    expect(fitInSquare({ width: 5, height: 5 }, 22)).toEqual({ width: 22, height: 22 });
  });
});

describe("the crop of a shape on a frame, in the pixels of the frame decoded (DATA-64)", () => {
  const limits = {
    minSide: PREVIEW_MIN_SIDE,
    maxHeight: PREVIEW_MAX_HEIGHT,
    maxWidth: PREVIEW_MAX_WIDTH,
  };
  const fractions: ShapeRegion = {
    box: { x: 0.25, y: 0.5, width: 0.5, height: 0.25 },
    normalized: true,
  };
  const pixels: ShapeRegion = {
    box: { x: 100, y: 100, width: 50, height: 100 },
    normalized: false,
  };

  it("is the shape's rectangle, or the preview's crop, for a box in fractions of its frame", () => {
    const frame = { width: 640, height: 480 };
    expect(frameCropAreaOf(fractions, frame, "shape")).toEqual({
      x: 160,
      y: 240,
      width: 320,
      height: 120,
    });
    expect(frameCropAreaOf(fractions, frame, "preview")).toEqual({
      x: 96,
      y: 216,
      width: 448,
      height: 168,
    });
  });

  it("is the shape's rectangle, or the preview's crop, for a box in pixels", () => {
    const frame = { width: 640, height: 480 };
    expect(frameCropAreaOf(pixels, frame, "shape")).toEqual({
      x: 100,
      y: 100,
      width: 50,
      height: 100,
    });
    expect(frameCropAreaOf(pixels, frame, "preview")).toEqual({
      x: 90,
      y: 80,
      width: 70,
      height: 140,
    });
  });

  it("lies in the frame's file when it holds another size than its row records", () => {
    // Its row records 640 × 480; its file holds 320 × 240.
    const file = { width: 320, height: 240 };
    expect(frameCropAreaOf(fractions, file, "shape")).toEqual({
      x: 80,
      y: 120,
      width: 160,
      height: 60,
    });
    // A box in pixels stays where it is, cut to the file in the preview.
    expect(
      frameCropAreaOf(
        { box: { x: 300, y: 200, width: 40, height: 60 }, normalized: false },
        file,
        "preview",
      ),
    ).toEqual({
      x: 292,
      y: 188,
      width: 28,
      height: 52,
    });
    expect(
      frameCropAreaOf(
        { box: { x: 330, y: 0, width: 10, height: 10 }, normalized: false },
        file,
        "shape",
      ),
    ).toBeNull();
  });

  it("is laid out as the crops of a still image: in a square, or between the preview's limits", () => {
    const frame = { width: 640, height: 480 };
    expect(frameCropLayoutOf(pixels, frame, { area: "shape", side: 36 })).toEqual({
      crop: { x: 100, y: 100, width: 50, height: 100 },
      size: { width: 18, height: 36 },
    });
    const preview = frameCropLayoutOf(pixels, frame, { area: "preview", limits });
    expect(preview).toEqual({
      crop: { x: 90, y: 80, width: 70, height: 140 },
      size: previewSizeOf({ width: 70, height: 140 }, limits),
    });
    expect(
      frameCropLayoutOf(pixels, { width: 50, height: 50 }, { area: "shape", side: 36 }),
    ).toBeNull();
  });

  it("says, before its frame is decoded, whether a shape can have a crop in it at all", () => {
    expect(regionMayHaveCrop(fractions)).toBe(true);
    expect(regionMayHaveCrop(pixels)).toBe(true);
    const region = (x: number, y: number, width: number, height: number, normalized: boolean) => ({
      box: { x, y, width, height },
      normalized,
    });
    // Past the far side of any frame, in fractions; before its top left corner, in either.
    expect(regionMayHaveCrop(region(1, 0.2, 0.1, 0.1, true))).toBe(false);
    expect(regionMayHaveCrop(region(0.5, 1.5, 0.1, 0.1, true))).toBe(false);
    expect(regionMayHaveCrop(region(-20, 5, 20, 5, false))).toBe(false);
    expect(regionMayHaveCrop(region(5, -5, 5, 5, false))).toBe(false);
    // No area, or numbers that are not finite.
    expect(regionMayHaveCrop(region(5, 5, 0, 5, false))).toBe(false);
    expect(regionMayHaveCrop(region(5, 5, Number.NaN, 5, false))).toBe(false);
    // A box in pixels far from the corner may lie in a frame large enough.
    expect(regionMayHaveCrop(region(5000, 5000, 10, 10, false))).toBe(true);
  });
});

describe("the part of an ordinary frame that its crop keeps", () => {
  const frame = { width: 640, height: 480 };

  it("keeps the whole pixels under the crop, at the scale of its canvas", () => {
    const crop = { x: 10.5, y: 20.25, width: 100, height: 50 };
    const cut = imageAreaCutOf(crop, frame, { width: 50, height: 25 });
    expect(cut).toEqual({
      source: { x: 10, y: 20, width: 101, height: 51 },
      size: { width: 51, height: 26 },
      crop: {
        x: (10.5 - 10) * (51 / 101),
        y: (20.25 - 20) * (26 / 51),
        width: 100 * (51 / 101),
        height: 50 * (26 / 51),
      },
    });
  });

  it("keeps no more pixels than the frame has there, and only those in the frame", () => {
    // A crop of 20 × 10 pixels on a canvas of 200 × 100: the pixels themselves.
    const small = imageAreaCutOf({ x: 4, y: 6, width: 20, height: 10 }, frame, {
      width: 200,
      height: 100,
    });
    expect(small).toEqual({
      source: { x: 4, y: 6, width: 20, height: 10 },
      size: { width: 20, height: 10 },
      crop: { x: 0, y: 0, width: 20, height: 10 },
    });
    // A crop that reaches past the frame keeps the part in it, and lies past the part kept.
    const edge = imageAreaCutOf({ x: -10, y: 470, width: 30, height: 40 }, frame, {
      width: 30,
      height: 40,
    });
    expect(edge?.source).toEqual({ x: 0, y: 470, width: 20, height: 10 });
    expect(edge?.size).toEqual({ width: 20, height: 10 });
    expect(edge?.crop).toEqual({ x: -10, y: 0, width: 30, height: 40 });
    expect(
      imageAreaCutOf({ x: 640, y: 0, width: 5, height: 5 }, frame, { width: 5, height: 5 }),
    ).toBeNull();
  });
});
