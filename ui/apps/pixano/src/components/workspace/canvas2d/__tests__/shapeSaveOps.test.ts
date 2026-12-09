/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { buildRectangleSaveShape } from "../shapeSaveOps";
import type { Reference } from "$lib/types/dataset";
import { ShapeType, type Shape } from "$lib/types/shapeTypes";

const viewRef: Reference = { id: "view-1", name: "image" };
const image = { width: 200, height: 100 } as ImageBitmap;

function attrsOf(shape: Shape | null) {
  expect(shape).not.toBeNull();
  if (!shape || shape.status !== "saving" || shape.type !== ShapeType.bbox) {
    throw new Error("expected a box to save");
  }
  return shape.attrs;
}

describe("buildRectangleSaveShape", () => {
  it("keeps a box drawn inside the image as it is", () => {
    const shape = buildRectangleSaveShape(
      { x: 10, y: 20, width: 50, height: 30 },
      null,
      viewRef,
      "item-1",
      image,
    );
    expect(attrsOf(shape)).toEqual({ x: 10, y: 20, width: 50, height: 30 });
  });

  it("cuts a box drawn past the left and top edges, which the server would refuse", () => {
    const shape = buildRectangleSaveShape(
      { x: -40, y: -10, width: 100, height: 50 },
      null,
      viewRef,
      "item-1",
      image,
    );
    expect(attrsOf(shape)).toEqual({ x: 0, y: 0, width: 60, height: 40 });
  });

  it("cuts a box drawn past the right and bottom edges, which would be stored past the image", () => {
    const shape = buildRectangleSaveShape(
      { x: 150, y: 80, width: 100, height: 50 },
      null,
      viewRef,
      "item-1",
      image,
    );
    expect(attrsOf(shape)).toEqual({ x: 150, y: 80, width: 50, height: 20 });
  });

  it("cuts the draft a resize left, drawn up and to the left past the edges", () => {
    const draft: Shape = {
      status: "creating",
      type: ShapeType.bbox,
      x: 30,
      y: 20,
      width: -60,
      height: -40,
      viewRef,
    };
    const shape = buildRectangleSaveShape(
      { x: 0, y: 0, width: 1, height: 1 },
      draft,
      viewRef,
      "item-1",
      image,
    );
    expect(attrsOf(shape)).toEqual({ x: 0, y: 0, width: 30, height: 20 });
  });

  it("creates nothing for a box drawn wholly off the image", () => {
    expect(
      buildRectangleSaveShape(
        { x: -80, y: 10, width: 50, height: 30 },
        null,
        viewRef,
        "item-1",
        image,
      ),
    ).toBeNull();
  });

  it("creates nothing without an image", () => {
    expect(
      buildRectangleSaveShape(
        { x: 10, y: 10, width: 50, height: 30 },
        null,
        viewRef,
        "item-1",
        undefined,
      ),
    ).toBeNull();
  });
});
