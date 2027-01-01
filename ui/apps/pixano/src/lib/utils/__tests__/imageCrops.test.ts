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
  overlapOf,
  previewCropOf,
  previewSizeOf,
  regionInPixels,
  shapeRegionOf,
} from "$lib/utils/imageCrops";

// Where the crop of a still image around a shape lies (UI-93): in the pixels of the image that the
// Workspace shows, which has the size of its file, whatever size the dataset records (DATA-64).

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
