/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { render } from "svelte/server";
import { describe, expect, it, vi } from "vitest";

import ChildCardHarness from "./ChildCardHarness.svelte";
import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import { Annotation, BaseSchema, Entity, WorkspaceType } from "$lib/types/dataset";

// What an object's card shows of one of its boxes, rendered as the server renders it: these
// tests read the markup, not a click.

vi.mock("$lib/workspace/context", () => ({ getWorkspaceContext: () => ({ manifest: {} }) }));
// Loaded through the card's imports, it needs a browser window that these tests do not have.
vi.mock("chartjs-plugin-zoom", () => ({ default: {} }));

const VIEW_ID = "view-1";
/** What the data model stores today for a box with no score (DATA-13). */
const NO_SCORE_MARK = -1;

const MODEL = {
  source_type: "model",
  source_name: "detection",
  source_metadata: '{"model": "yolo26n"}',
};

const noop = () => {};

const dog = new Entity({
  id: "dog",
  created_at: "",
  updated_at: "",
  table_info: { name: "entities", group: "entities", base_schema: BaseSchema.Entity },
  data: { record_id: "record-1", parent_id: "", category: "dog" },
});

/** A model's box, read as the workspace reads it. */
function modelBox(confidence: number): Annotation {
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
    review_status: "pending",
    ...MODEL,
  } as RecordComponentResponse;
  const raw = toRawAnnotation(component, new Map([[VIEW_ID, "image"]]), "bboxes");
  const box = Annotation.deepCreateInstanceArray({ bboxes: [raw] }).bboxes[0];
  box.ui.datasetItemType = WorkspaceType.IMAGE;
  return box;
}

/** The text a person reads, tags and the spacing between them dropped. */
const text = (markup: string): string =>
  markup
    .replace(/<!--.*?-->/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();

const card = (child: Annotation): string =>
  text(
    render(ChildCardHarness, {
      props: { entity: dog, child, handleSetDisplayControl: noop, onEditIconClick: noop },
    }).body,
  );

describe("a box in its object's card", () => {
  it("shows the score the model gave it", () => {
    expect(card(modelBox(0.8))).toContain("confidence 80.0%");
  });

  it("shows no score when it has none", () => {
    const shown = card(modelBox(NO_SCORE_MARK));

    expect(shown).not.toContain("confidence");
    expect(shown).not.toContain("-100.0%");
  });
});
