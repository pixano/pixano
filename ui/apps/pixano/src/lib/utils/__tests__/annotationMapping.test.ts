/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { buildRectangleSaveShape } from "$components/workspace/canvas2d/shapeSaveOps";
import { describe, expect, it } from "vitest";

import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import {
  Annotation,
  BaseSchema,
  type BBox,
  type Entity,
  type Image,
  type Keypoints,
  type ShownViewImage,
} from "$lib/types/dataset";
import type { SaveShape } from "$lib/types/shapeTypes";
import type { MView } from "$lib/types/workspace";
import { mapBBoxForDisplay, mapKeypointsForDisplay } from "$lib/utils/annotationMapping";
import { defineCreatedAnnotation } from "$lib/utils/entityOperations";
import type { WorkspaceManifest } from "$lib/workspace/manifest";

// Where Canvas2D places the boxes and the keypoints of a view, whose coordinates are fractions of
// the size of its image: a box is placed by the size of its image (DATA-64).

/** The image of a view, of the size that the dataset records, 0 × 0 for none. */
const recordedImage = (width: number, height: number): Image =>
  ({
    id: "view-1",
    table_info: { name: "images", group: "views", base_schema: BaseSchema.Image },
    data: { url: "media/depth.npy", width, height, format: "" },
  }) as unknown as Image;

/** A value image of 3 × 2 pixels that the Workspace shows for the view `depth`. */
const VALUE_FILE: ShownViewImage = {
  kind: "value",
  view: "depth",
  width: 3,
  height: 2,
  rgba: new Uint8ClampedArray(3 * 2 * 4),
};

/** An ordinary image of 400 × 200 pixels that the Workspace shows for the view `depth`. */
const ORDINARY_FILE: ShownViewImage = {
  kind: "ordinary",
  view: "depth",
  element: { width: 400, height: 200 } as ImageBitmap,
  width: 400,
  height: 200,
};

/** The Workspace shows `file` for the view `depth`, and nothing for another view. */
const showing = (file: ShownViewImage | undefined) => (view: string) =>
  view === "depth" ? file : undefined;

function read(table: "bboxes" | "keypoints", row: Record<string, unknown>): Annotation {
  const component = {
    id: `${table}-1`,
    record_id: "record-1",
    view_id: "view-1",
    entity_id: "entity-1",
    source_type: "model",
    source_name: "detection",
    source_metadata: "{}",
    created_at: "",
    updated_at: "",
    ...row,
  } as RecordComponentResponse;
  const raw = toRawAnnotation(component, new Map([["view-1", "depth"]]), table);
  return Annotation.deepCreateInstanceArray({ [table]: [raw] })[table][0];
}

/** A box of the view `depth`, its coordinates fractions of the size of its image. */
const normalizedBox = (coords: number[]) =>
  read("bboxes", { coords, format: "xywh", is_normalized: true, confidence: 1 }) as BBox;

/** The coordinates in pixels at which Canvas2D draws a box of the view `depth`. */
function placedBox(box: BBox, views: MView, file: ShownViewImage | undefined): number[] {
  const placed = mapBBoxForDisplay(box, views, "all", showing(file));
  if (!placed) throw new Error("the box is not drawn");
  return placed.data.coords;
}

describe("the place of a box on its image (DATA-64)", () => {
  const box = normalizedBox([0.5, 0.5, 0.5, 0.5]);

  it("is by the size of the file of a value image, whatever size the dataset records", () => {
    expect(placedBox(box, { depth: recordedImage(640, 480) }, VALUE_FILE)).toEqual([
      1.5, 1, 1.5, 1,
    ]);
    expect(placedBox(box, { depth: recordedImage(0, 0) }, VALUE_FILE)).toEqual([1.5, 1, 1.5, 1]);
  });

  it("is by the size of the file of an image whose dataset records no size", () => {
    expect(placedBox(box, { depth: recordedImage(0, 0) }, ORDINARY_FILE)).toEqual([
      200, 100, 200, 100,
    ]);
  });

  it("stays by the size that the dataset records for an ordinary image that records one", () => {
    expect(placedBox(box, { depth: recordedImage(640, 480) }, ORDINARY_FILE)).toEqual([
      320, 240, 320, 240,
    ]);
  });

  it("stays by the size that the dataset records while the view shows no file", () => {
    expect(placedBox(box, { depth: recordedImage(640, 480) }, undefined)).toEqual([
      320, 240, 320, 240,
    ]);
    expect(placedBox(box, { depth: recordedImage(0, 0) }, undefined)).toEqual([0.5, 0.5, 0.5, 0.5]);
  });

  it("is where a box drawn on the file of a value image was drawn, once saved", () => {
    const file = { width: 3, height: 2 } as ImageBitmap;
    const viewRef = { id: "view-1", name: "depth" };
    const drawn = buildRectangleSaveShape(
      { x: 1, y: 0, width: 2, height: 1 },
      null,
      viewRef,
      "record-1",
      file,
    );
    const manifest = {
      baseSchemaToTable: { annotations: { [BaseSchema.BBox]: "bboxes" } },
    } as unknown as WorkspaceManifest;
    const entity = { id: "entity-1", data: { item_id: "record-1" } } as unknown as Entity;
    const saved = defineCreatedAnnotation(
      entity,
      {},
      drawn as SaveShape,
      viewRef,
      manifest,
      false,
      0,
    ) as BBox;
    expect(saved.data.is_normalized).toBe(true);

    expect(placedBox(saved, { depth: recordedImage(640, 480) }, VALUE_FILE)).toEqual([1, 0, 2, 1]);
  });
});

describe("the place of keypoints on their image (DATA-64)", () => {
  const keypoints = read("keypoints", {
    template_id: "face",
    coords: [0, 0, 1, 1, 0.5, 0.5, 1, 0],
    states: ["visible", "visible", "visible", "visible"],
  }) as Keypoints;

  const placed = (views: MView, file: ShownViewImage | undefined) =>
    mapKeypointsForDisplay(keypoints, views, "all", showing(file))?.graph.vertices;

  it("is by the size of the file of a value image, or of an image whose dataset records no size", () => {
    expect(placed({ depth: recordedImage(640, 480) }, VALUE_FILE)).toEqual([
      { x: 0, y: 0 },
      { x: 3, y: 2 },
      { x: 1.5, y: 1 },
      { x: 3, y: 0 },
    ]);
    expect(placed({ depth: recordedImage(0, 0) }, ORDINARY_FILE)?.[1]).toEqual({ x: 400, y: 200 });
  });

  it("stays by the size that the dataset records for an ordinary image that records one", () => {
    expect(placed({ depth: recordedImage(640, 480) }, ORDINARY_FILE)?.[1]).toEqual({
      x: 640,
      y: 480,
    });
  });
});
