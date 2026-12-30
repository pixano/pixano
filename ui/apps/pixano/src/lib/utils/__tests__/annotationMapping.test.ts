/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import { Annotation, BaseSchema, BBox, Entity, WorkspaceType } from "$lib/types/dataset";
import type { MView } from "$lib/types/workspace";
import { mapBBoxForDisplay } from "$lib/utils/annotationMapping";

// The label a box carries on the canvas: its object's name, and its score when it has one.

const VIEW_ID = "view-1";
const VIEW_NAME = "image";
const IMAGE_SIZE = 100;
/** What the data model stores today for a box with no score (DATA-13). */
const NO_SCORE_MARK = -1;

const MODEL = {
  source_type: "model",
  source_name: "detection",
  source_metadata: '{"model": "yolo26n"}',
};

const VIEWS = {
  [VIEW_NAME]: { data: { width: IMAGE_SIZE, height: IMAGE_SIZE } },
} as unknown as MView;

const dog = new Entity({
  id: "dog",
  created_at: "",
  updated_at: "",
  table_info: { name: "entities", group: "entities", base_schema: BaseSchema.Entity },
  data: { record_id: "record-1", parent_id: "", category: "dog" },
});

/** A model's box, read as the workspace reads it, on its object. */
function modelBox(confidence: number): BBox {
  const component = {
    id: "box-1",
    record_id: "record-1",
    view_id: VIEW_ID,
    entity_id: dog.id,
    created_at: "",
    updated_at: "",
    coords: [0.1, 0.1, 0.2, 0.2],
    format: "xywh",
    is_normalized: true,
    confidence,
    ...MODEL,
  } as RecordComponentResponse;
  const raw = toRawAnnotation(component, new Map([[VIEW_ID, VIEW_NAME]]), "bboxes");
  const box = Annotation.deepCreateInstanceArray({ bboxes: [raw] }).bboxes[0] as BBox;
  box.ui.datasetItemType = WorkspaceType.IMAGE;
  box.ui.top_entities = [dog];
  return box;
}

describe("a box's label", () => {
  it("shows the score the model gave the box", () => {
    expect(mapBBoxForDisplay(modelBox(0.8), VIEWS)?.ui.tooltip).toBe("dog 0.80");
  });

  it("shows no score for a box with none", () => {
    expect(mapBBoxForDisplay(modelBox(NO_SCORE_MARK), VIEWS)?.ui.tooltip).toBe("dog");
  });
});
