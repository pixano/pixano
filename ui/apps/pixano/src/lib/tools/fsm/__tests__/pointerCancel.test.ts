/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { InteractiveSegmenterToolFSM } from "../InteractiveSegmenterToolFSM";
import { RectangleToolFSM } from "../RectangleToolFSM";
import type { ToolContext, ToolEvent, ToolFSM, ToolSideEffect, ToolState } from "$lib/types/tools";

// The FSMs read only the view's name and id, to address an inference request.
const context = {
  selectedIds: new Set(),
  viewName: "image",
  viewId: "image-1",
  canvasWidth: 100,
  canvasHeight: 100,
} as unknown as ToolContext;

/** Runs events through a tool, from the state given; returns the last state and every effect. */
function run(tool: ToolFSM, events: ToolEvent[], from: ToolState = tool.getInitialState()) {
  let state = from;
  const effects: ToolSideEffect[] = [];
  for (const event of events) {
    const transition = tool.transition(state, event, context);
    state = transition.newState;
    effects.push(...transition.sideEffects);
  }
  return { state, effects };
}

/** A box prompt begun, then taken away by the browser. */
const cancelledBox: ToolEvent[] = [
  { type: "pointerDown", position: { x: 10, y: 10 }, button: 0 },
  { type: "pointerMove", position: { x: 60, y: 50 } },
  { type: "pointerCancel" },
];

const predictions = (effects: ToolSideEffect[]) => effects.filter((e) => e.type === "requestAI");

/** The last preview an interactive segmenter showed. */
function lastPreview(effects: ToolSideEffect[]) {
  const previews = effects.filter((e) => e.type === "updatePreview");
  const last = previews[previews.length - 1];
  return last?.type === "updatePreview" ? last.preview : undefined;
}

describe("InteractiveSegmenterToolFSM, when a box prompt is cancelled", () => {
  it("drops the box being drawn and predicts nothing", () => {
    const tool = new InteractiveSegmenterToolFSM("box");
    const { state, effects } = run(tool, cancelledBox);
    expect(state.phase).toBe("idle");
    expect(predictions(effects)).toEqual([]);
    expect(lastPreview(effects)).toMatchObject({ box: null, draftBox: null });
  });

  it("keeps the points placed before", () => {
    const tool = new InteractiveSegmenterToolFSM("positive");
    const placed = run(tool, [{ type: "pointerDown", position: { x: 5, y: 5 }, button: 0 }]);
    tool.transition(placed.state, { type: "setInteractivePromptMode", promptMode: "box" }, context);

    const { state, effects } = run(tool, cancelledBox, placed.state);
    expect(state.phase).toBe("collectingPoints");
    expect(predictions(effects)).toEqual([]);
    expect(lastPreview(effects)).toMatchObject({
      points: [{ x: 5, y: 5, label: 1 }],
      draftBox: null,
    });
  });

  it("keeps the box placed before", () => {
    const tool = new InteractiveSegmenterToolFSM("box");
    const placed = run(tool, [
      { type: "pointerDown", position: { x: 10, y: 10 }, button: 0 },
      { type: "pointerUp", position: { x: 40, y: 30 } },
    ]);
    expect(predictions(placed.effects)).toHaveLength(1);

    const { state, effects } = run(tool, cancelledBox, placed.state);
    expect(state.phase).toBe("collectingPoints");
    expect(predictions(effects)).toEqual([]);
    expect(lastPreview(effects)).toMatchObject({
      box: { x: 10, y: 10, width: 30, height: 20 },
      draftBox: null,
    });
  });
});

describe("RectangleToolFSM, when the box being drawn is cancelled", () => {
  it("drops it, and leaves no draft to edit", () => {
    const { state, effects } = run(new RectangleToolFSM(), cancelledBox);
    expect(state.phase).toBe("idle");
    expect(effects[effects.length - 1]).toEqual({ type: "updatePreview", preview: null });
  });

  it("drops a smart box without asking for its mask", () => {
    const { state, effects } = run(new RectangleToolFSM({ isSmart: true }), cancelledBox);
    expect(state.phase).toBe("idle");
    expect(predictions(effects)).toEqual([]);
  });
});
