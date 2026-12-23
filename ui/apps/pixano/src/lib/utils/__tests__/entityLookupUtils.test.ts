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
import {
  defineAnnotationThumbnail,
  sortChilds,
  type FramesSeenOf,
} from "$lib/utils/entityLookupUtils";
import {
  noFramesSeen,
  noteFrameSeen,
  type DecodedFrameSummary,
  type FrameFormatClass,
} from "$lib/utils/videoFrameBudget";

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

const noStillImage = (): ShownViewImage => {
  throw new Error("this workspace asks for no image shown");
};

describe("the crop in the video and 3D workspaces, whose viewers do not show still images", () => {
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

// The crop of a shape on a frame that the app decodes itself (UI-93): a `.npy` or a TIFF, which
// no `<img>` shows in every browser, or a PNG of a view known to hold value images; the frames of
// a JPEG or an 8-bit PNG video keep the crops of their files, as before.

describe("the crop of a frame that the app decodes itself (UI-93)", () => {
  const video = metasOf(WorkspaceType.VIDEO);

  /** The rows of the frames of a view, of one format, recording 200 × 100. */
  const framesOf = (view: string, format: string, count = 3): SequenceFrame[] =>
    Array.from(
      { length: count },
      (_, frameIndex) =>
        ({
          id: `${view}-${frameIndex}`,
          table_info: {
            name: "sequence_frames",
            group: "views",
            base_schema: BaseSchema.SequenceFrame,
          },
          data: {
            url: `media/${view}/${frameIndex}.${format.toLowerCase()}`,
            width: 200,
            height: 100,
            format,
            frame_index: frameIndex,
          },
        }) as unknown as SequenceFrame,
    );

  /** A box on a frame of a view. */
  const boxOnFrame = (view: string, frameIndex: number, coords: number[], normalized = false) => {
    const box = boxOn(coords, normalized);
    box.data.view_name = view;
    box.ui.frame_index = frameIndex;
    return box;
  };

  /** A view whose frames the app has not read yet, and that declares no pixel values. */
  const nothingSeen: FramesSeenOf = () => ({ seen: noFramesSeen, declaredType: null });

  /** A view whose frames of a class the app has read: what one of them held. */
  const seenOnce =
    (formatClass: FrameFormatClass, frame: DecodedFrameSummary): FramesSeenOf =>
    (view) => ({
      seen: noteFrameSeen(
        noFramesSeen,
        {
          view,
          frameIndex: 0,
          id: `${view}-0`,
          fileName: "0",
          formatClass,
          recorded: { width: 200, height: 100 },
        },
        frame,
      ),
      declaredType: null,
    });

  it("is a crop of the frame for a .npy or a TIFF row of a view that declares nothing, before any decode", () => {
    for (const format of ["NPY", "TIFF", "tif"]) {
      const thumbnail = defineAnnotationThumbnail(
        video,
        { depth: framesOf("depth", format) },
        boxOnFrame("depth", 2, [20, 10, 40, 30]),
        noStillImage,
        nothingSeen,
      );
      expect(thumbnail).toEqual({
        kind: "frame",
        view: "depth",
        frameIndex: 2,
        frameId: "depth-2",
        region: { box: { x: 20, y: 10, width: 40, height: 30 }, normalized: false },
      });
    }
    // Before the frames of the video are planned, the store knows nothing of the view.
    expect(
      defineAnnotationThumbnail(
        video,
        { depth: framesOf("depth", "NPY") },
        boxOnFrame("depth", 1, [0.1, 0.2, 0.3, 0.4], true),
        noStillImage,
        () => undefined,
      ),
    ).toEqual({
      kind: "frame",
      view: "depth",
      frameIndex: 1,
      frameId: "depth-1",
      region: { box: { x: 0.1, y: 0.2, width: 0.3, height: 0.4 }, normalized: true },
    });
  });

  it("keeps the crop of a PNG row from its file until its view has shown a value PNG", () => {
    const views: MView = { ir: framesOf("ir", "PNG") };
    const box = boxOnFrame("ir", 1, [20, 10, 40, 30]);
    const fromFile = {
      kind: "file",
      baseImageDimensions: { width: 200, height: 100 },
      coords: [0.1, 0.1, 0.2, 0.3],
      uri: "media/ir/1.png",
      view: "ir",
    };
    expect(defineAnnotationThumbnail(video, views, box, noStillImage, nothingSeen)).toEqual(
      fromFile,
    );
    // An 8-bit PNG shown by the browser's decoder teaches nothing.
    const ordinaryPng = seenOnce("PNG", {
      kind: "ordinary",
      fileFormat: "PNG",
      dtype: null,
      size: { width: 200, height: 100 },
    });
    expect(defineAnnotationThumbnail(video, views, box, noStillImage, ordinaryPng)).toEqual(
      fromFile,
    );
    // A 16-bit PNG, which the app read itself.
    const valuePng = seenOnce("PNG", {
      kind: "value",
      fileFormat: "PNG",
      dtype: "uint16",
      size: { width: 200, height: 100 },
    });
    expect(defineAnnotationThumbnail(video, views, box, noStillImage, valuePng)).toEqual({
      kind: "frame",
      view: "ir",
      frameIndex: 1,
      frameId: "ir-1",
      region: { box: { x: 20, y: 10, width: 40, height: 30 }, normalized: false },
    });
    // A view that declares a type holds value PNGs from its first frame.
    const declared: FramesSeenOf = () => ({ seen: noFramesSeen, declaredType: "uint16" });
    expect(defineAnnotationThumbnail(video, views, box, noStillImage, declared)).toMatchObject({
      kind: "frame",
      frameId: "ir-1",
    });
  });

  it("keeps the crop of a JPEG row from its file, field for field, whatever NPY frames its view has shown", () => {
    const views: MView = { cam: framesOf("cam", "JPEG") };
    const box = boxOnFrame("cam", 2, [20, 10, 40, 30]);
    const fromFile = {
      kind: "file",
      baseImageDimensions: { width: 200, height: 100 },
      coords: [0.1, 0.1, 0.2, 0.3],
      uri: "media/cam/2.jpeg",
      view: "cam",
    };
    const npyBefore = seenOnce("NPY", {
      kind: "value",
      fileFormat: "NPY",
      dtype: "float32",
      size: { width: 200, height: 100 },
    });
    for (const framesSeen of [nothingSeen, npyBefore, () => undefined]) {
      expect(defineAnnotationThumbnail(video, views, box, noStillImage, framesSeen)).toEqual(
        fromFile,
      );
    }
  });

  it("gives no crop of a frame to a shape that cannot lie in it", () => {
    const views: MView = { depth: framesOf("depth", "NPY") };
    for (const box of [
      boxOnFrame("depth", 1, [0, 0, 0, 10]),
      boxOnFrame("depth", 1, [-50, 0, 40, 10]),
      boxOnFrame("depth", 1, [1.2, 0.5, 0.1, 0.1], true),
    ]) {
      expect(defineAnnotationThumbnail(video, views, box, noStillImage, nothingSeen)).toBeNull();
    }
  });

  it("reads what the app has seen of the view of each frame's crop, so that it is derived again", () => {
    const views: MView = { depth: framesOf("depth", "NPY"), cam: framesOf("cam", "JPEG") };
    const asked: string[] = [];
    const framesSeen: FramesSeenOf = (view) => {
      asked.push(view);
      return undefined;
    };
    defineAnnotationThumbnail(
      video,
      views,
      boxOnFrame("depth", 0, [1, 1, 5, 5]),
      noStillImage,
      framesSeen,
    );
    defineAnnotationThumbnail(
      video,
      views,
      boxOnFrame("cam", 0, [1, 1, 5, 5]),
      noStillImage,
      framesSeen,
    );
    expect(asked).toEqual(["depth", "cam"]);
  });
});
