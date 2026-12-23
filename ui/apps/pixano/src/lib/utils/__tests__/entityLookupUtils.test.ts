/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import {
  Annotation,
  BaseSchema,
  WorkspaceType,
  type Image,
  type Mask,
  type SequenceFrame,
  type ShownViewImage,
} from "$lib/types/dataset";
import type { ItemsMeta, MView } from "$lib/types/workspace";
import { defineAnnotationThumbnail, sortChilds } from "$lib/utils/entityLookupUtils";

// The order an entity's card lists its annotations in, which the review's keys follow.

/** The fields of a row of each table, past its id and provenance. */
const FIELDS: Record<"bboxes" | "masks", Record<string, unknown>> = {
  bboxes: { coords: [0.1, 0.1, 0.2, 0.2], format: "xywh", is_normalized: true, confidence: 0.8 },
  masks: { size: [2, 2], counts: "04" },
};

function read(table: "bboxes" | "masks", id: string, row: Record<string, unknown> = {}) {
  const component = {
    id,
    record_id: "record-1",
    view_id: "view-1",
    entity_id: "entity-1",
    source_type: "model",
    source_name: "detection",
    source_metadata: "{}",
    created_at: "",
    updated_at: "",
    ...FIELDS[table],
    ...row,
  } as RecordComponentResponse;
  const raw = toRawAnnotation(component, new Map([["view-1", "image"]]), table);
  return Annotation.deepCreateInstanceArray({ [table]: [raw] })[table][0];
}

const order = (annotations: Annotation[]): string[] =>
  [...annotations].sort((a, b) => sortChilds(a, b, ["image"])).map((annotation) => annotation.id);

describe("the order of an entity's card", () => {
  it("puts a box before its mask", () => {
    expect(order([read("masks", "1"), read("bboxes", "2")])).toEqual(["2", "1"]);
  });

  it("orders annotations of a kind by id", () => {
    expect(order([read("bboxes", "2"), read("bboxes", "1")])).toEqual(["1", "2"]);
  });

  it("orders them by id when only one has a name", () => {
    expect(order([read("bboxes", "2", { name: "a" }), read("bboxes", "1")])).toEqual(["1", "2"]);
  });

  it("orders them by name when both have one", () => {
    expect(order([read("bboxes", "1", { name: "b" }), read("bboxes", "2", { name: "a" })])).toEqual(
      ["2", "1"],
    );
  });
});

// The crop of the image of a view around a shape, in the inspector, an entity card and the relink
// menu (UI-93): a still image's drawn from the image that the Workspace shows, in the pixels of its
// file whatever size the dataset records (DATA-64); in the video and 3D workspaces, from the file of
// the frame or of the image, as before.

const metasOf = (type: WorkspaceType) => ({ type }) as ItemsMeta;

/** The image of a view, of the size that the dataset records, 0 × 0 for none. */
const recordedImage = (width: number, height: number, url = "media/depth.npy"): Image =>
  ({
    id: "view-1",
    table_info: { name: "images", group: "views", base_schema: BaseSchema.Image },
    data: { url, width, height, format: "" },
  }) as unknown as Image;

/** The image that the Workspace shows for the view `depth`: a file of 3 × 2 pixels. */
const shownDepth: ShownViewImage = {
  kind: "value",
  view: "depth",
  width: 3,
  height: 2,
  rgba: new Uint8ClampedArray(3 * 2 * 4),
};

const shown = (view: string): ShownViewImage | undefined =>
  view === "depth" ? shownDepth : undefined;

/** A box of the view `depth`. */
const boxOn = (coords: number[], is_normalized: boolean) =>
  read("bboxes", "box-1", { coords, format: "xywh", is_normalized, confidence: 1 });

describe("the crop of a still image around a shape (UI-93, DATA-64)", () => {
  // The view of the tests' annotations is `image`; this one is `depth`.
  const onDepth = (annotation: Annotation): Annotation => {
    annotation.data.view_name = "depth";
    return annotation;
  };

  it("is drawn from the image shown, in the pixels of its file, though the dataset records no size", () => {
    const views: MView = { depth: recordedImage(0, 0) };
    for (const type of [
      WorkspaceType.IMAGE,
      WorkspaceType.IMAGE_VQA,
      WorkspaceType.IMAGE_TEXT_ENTITY_LINKING,
    ]) {
      const thumbnail = defineAnnotationThumbnail(
        metasOf(type),
        views,
        onDepth(boxOn([0.5, 0.5, 0.5, 0.5], true)),
        shown,
      );
      expect(thumbnail).toEqual({
        kind: "still",
        view: "depth",
        image: shownDepth,
        rect: { x: 1.5, y: 1, width: 1.5, height: 1 },
      });
    }
    // A box in pixels stays in pixels, where 0 × 0 gave it no number.
    expect(
      defineAnnotationThumbnail(
        metasOf(WorkspaceType.IMAGE),
        views,
        onDepth(boxOn([1, 0, 2, 1], false)),
        shown,
      ),
    ).toMatchObject({ kind: "still", rect: { x: 1, y: 0, width: 2, height: 1 } });
  });

  it("places a mask by the pixels of the file, whatever size the dataset records", () => {
    const mask = onDepth(read("masks", "mask-1")) as Mask;
    mask.ui.bounds = { x: 1, y: 1, width: 2, height: 1 };
    const thumbnail = defineAnnotationThumbnail(
      metasOf(WorkspaceType.IMAGE),
      { depth: recordedImage(640, 480) },
      mask,
      shown,
    );
    expect(thumbnail).toMatchObject({ kind: "still", rect: { x: 1, y: 1, width: 2, height: 1 } });
  });

  it("is none while the Workspace shows no image of the view, or for a shape outside it", () => {
    const views: MView = { depth: recordedImage(3, 2), other: recordedImage(3, 2) };
    const metas = metasOf(WorkspaceType.IMAGE);
    const onOther = boxOn([0.1, 0.1, 0.5, 0.5], true);
    onOther.data.view_name = "other";
    expect(defineAnnotationThumbnail(metas, views, onOther, shown)).toBeNull();
    expect(
      defineAnnotationThumbnail(metas, views, onDepth(boxOn([3, 0, 1, 1], false)), shown),
    ).toBeNull();
    expect(
      defineAnnotationThumbnail(metas, views, onDepth(boxOn([0, 0, 0, 1], false)), shown),
    ).toBeNull();
    expect(
      defineAnnotationThumbnail(undefined, views, onDepth(boxOn([0, 0, 1, 1], false)), shown),
    ).toBeNull();
  });
});

describe("the crop in the video and 3D workspaces, whose viewers do not show still images", () => {
  const noStillImage = (): ShownViewImage => {
    throw new Error("this workspace asks for no image shown");
  };

  it("is decoded from the frame's file and placed by the size that the dataset records, as before", () => {
    const frame = {
      id: "frame-1",
      table_info: {
        name: "sequence_frames",
        group: "views",
        base_schema: BaseSchema.SequenceFrame,
      },
      data: { url: "media/cam/0001.jpg", width: 200, height: 100, frame_index: 1 },
    } as unknown as SequenceFrame;
    const views: MView = { cam: [frame, frame] };
    const box = boxOn([20, 10, 40, 30], false);
    box.data.view_name = "cam";
    box.ui.frame_index = 1;

    expect(
      defineAnnotationThumbnail(metasOf(WorkspaceType.VIDEO), views, box, noStillImage),
    ).toEqual({
      kind: "file",
      baseImageDimensions: { width: 200, height: 100 },
      coords: [0.1, 0.1, 0.2, 0.3],
      uri: "media/cam/0001.jpg",
      view: "cam",
    });
  });

  it("is decoded from the image's file in the 3D workspace, as before", () => {
    const views: MView = { image: recordedImage(200, 100, "media/image.png") };
    expect(
      defineAnnotationThumbnail(
        metasOf(WorkspaceType.PCL_3D),
        views,
        read("bboxes", "box-3d", { coords: [20, 10, 40, 30], is_normalized: false }),
        noStillImage,
      ),
    ).toEqual({
      kind: "file",
      baseImageDimensions: { width: 200, height: 100 },
      coords: [0.1, 0.1, 0.2, 0.3],
      uri: "media/image.png",
      view: "image",
    });
  });
});
