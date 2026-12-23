/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { beforeEach, describe, expect, it, vi } from "vitest";

import { InteractiveSegmenter } from "../InteractiveSegmenter";
import { toBoxPrompt } from "../promptSerialization";
import type { ImageSegmentationTaskInput, ImageSegmentationTaskResult } from "$lib/types/inference";
import { ShapeType, type SaveMaskShape } from "$lib/types/shapeTypes";
import type { ValueRange } from "$lib/valueImages/exactNumbers";

const { embeddingsMock } = vi.hoisted(() => ({
  embeddingsMock: {
    value: {},
    update(updater: (current: Record<string, unknown>) => Record<string, unknown>) {
      this.value = updater(this.value);
    },
  },
}));

const { segmentImageMock, normalizeMaskToSaveShapeMock } = vi.hoisted(() => ({
  segmentImageMock:
    vi.fn<(input: ImageSegmentationTaskInput) => Promise<ImageSegmentationTaskResult>>(),
  normalizeMaskToSaveShapeMock:
    vi.fn<(args: { viewRef: { id: string; name: string }; itemId: string }) => SaveMaskShape>(),
}));

vi.mock("$lib/api/inferenceApi", () => ({
  segmentImage: segmentImageMock,
}));

vi.mock("$lib/stores/workspaceStores.svelte", () => ({
  embeddings: embeddingsMock,
}));

vi.mock("../maskNormalization", () => ({
  normalizeMaskToSaveShape: normalizeMaskToSaveShapeMock,
}));

const embeddings = embeddingsMock;

function makePreviewMask(viewId: string, viewName: string, itemId: string): SaveMaskShape {
  return {
    status: "saving",
    type: ShapeType.mask,
    viewRef: { id: viewId, name: viewName },
    itemId,
    imageWidth: 8,
    imageHeight: 8,
    maskDataUrl: "data:image/png;base64,AAAA",
    maskMimeType: "image/png",
    maskBounds: { x: 1, y: 1, width: 4, height: 4 },
    rle: {
      counts: [4, 8, 52],
      size: [8, 8],
    },
  };
}

function makeSegmentationResponse(options?: {
  imageEmbedding?: { values: number[]; shape: number[] } | null;
  highResolutionFeatures?: Array<{ values: number[]; shape: number[] }> | null;
  maskLogits?: { values: number[]; shape: number[] } | null;
}) {
  return {
    data: {
      masks: [[{ size: [8, 8], counts: [64] }]],
      scores: { values: [0.95], shape: [1, 1] },
      image_embedding: options?.imageEmbedding ?? null,
      high_resolution_features: options?.highResolutionFeatures ?? null,
      mask_logits: options?.maskLogits ?? null,
    },
    timestamp: "2026-03-20T10:00:00",
    processing_time: 0.12,
    metadata: { backend: "mock" },
    id: "seg-1",
    status: "SUCCESS",
  };
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

describe("InteractiveSegmenter", () => {
  beforeEach(() => {
    segmentImageMock.mockReset();
    normalizeMaskToSaveShapeMock.mockReset();
    normalizeMaskToSaveShapeMock.mockImplementation(
      (args: { viewRef: { id: string; name: string }; itemId: string }) =>
        makePreviewMask(args.viewRef.id, args.viewRef.name, args.itemId),
    );
    embeddings.value = {};
  });

  it("rounds rectangle prompts to integer xyxy coordinates", () => {
    expect(
      toBoxPrompt({
        x: 10.4,
        y: 20.6,
        width: 30.2,
        height: 40.7,
      }),
    ).toEqual([[10, 21, 41, 61]]);
  });

  it("normalizes negative drag directions before serialization", () => {
    expect(
      toBoxPrompt({
        x: 50.9,
        y: 60.2,
        width: -20.6,
        height: -10.8,
      }),
    ).toEqual([[30, 49, 51, 60]]);
  });

  it("caches embeddings and low-resolution logits across refinement requests", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock
      .mockResolvedValueOnce(
        makeSegmentationResponse({
          imageEmbedding: { values: [1, 2], shape: [1, 2] },
          highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
          maskLogits: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
        }),
      )
      .mockResolvedValueOnce(
        makeSegmentationResponse({
          maskLogits: { values: [0.4, 0.3, 0.2, 0.1], shape: [1, 2, 2] },
        }),
      );

    await segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [{ x: 10, y: 20, label: 1 }],
        box: null,
      },
    });

    await segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [
          { x: 10, y: 20, label: 1 },
          { x: 30, y: 40, label: 0 },
        ],
        box: null,
      },
    });

    expect(segmentImageMock).toHaveBeenNthCalledWith(1, {
      model: "sam2",
      provider_name: "pixano-inference@127.0.0.1:7463",
      dataset_id: "dataset-1",
      view_id: "view-1",
      image_embedding: null,
      high_resolution_features: null,
      mask_input: null,
      reset_predictor: true,
      points: [[[10, 20]]],
      labels: [[1]],
      boxes: null,
      num_multimask_outputs: 1,
      multimask_output: false,
      return_image_embedding: true,
      return_logits: true,
    });
    expect(segmentImageMock).toHaveBeenNthCalledWith(2, {
      model: "sam2",
      provider_name: "pixano-inference@127.0.0.1:7463",
      dataset_id: "dataset-1",
      view_id: "view-1",
      image_embedding: { values: [1, 2], shape: [1, 2] },
      high_resolution_features: [{ values: [0.5], shape: [1, 1] }],
      mask_input: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
      reset_predictor: true,
      points: [
        [
          [10, 20],
          [30, 40],
        ],
      ],
      labels: [[1, 0]],
      boxes: null,
      num_multimask_outputs: 1,
      multimask_output: false,
      return_image_embedding: false,
      return_logits: true,
    });
  });

  it("ignores stale responses when a newer refinement finishes first", async () => {
    const segmenter = new InteractiveSegmenter();
    const firstResponse = deferred<ReturnType<typeof makeSegmentationResponse>>();
    const secondResponse = deferred<ReturnType<typeof makeSegmentationResponse>>();
    segmentImageMock
      .mockReturnValueOnce(firstResponse.promise)
      .mockReturnValueOnce(secondResponse.promise);

    const firstPrediction = segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [{ x: 10, y: 20, label: 1 }],
        box: null,
      },
    });

    const secondPrediction = segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [
          { x: 10, y: 20, label: 1 },
          { x: 12, y: 22, label: 1 },
        ],
        box: null,
      },
    });

    secondResponse.resolve(
      makeSegmentationResponse({
        imageEmbedding: { values: [1, 2], shape: [1, 2] },
        highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
        maskLogits: { values: [0.4, 0.3, 0.2, 0.1], shape: [1, 2, 2] },
      }),
    );
    firstResponse.resolve(
      makeSegmentationResponse({
        imageEmbedding: { values: [1, 2], shape: [1, 2] },
        highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
        maskLogits: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
      }),
    );

    const latest = await secondPrediction;
    const stale = await firstPrediction;

    expect(latest?.previewMask.viewRef.id).toBe("view-1");
    expect(stale).toBeNull();
  });

  it("uses binary masks for preview while caching low-resolution logits for refinement", async () => {
    const segmenter = new InteractiveSegmenter();
    const binaryMask = { size: [8, 8], counts: [64] };

    segmentImageMock.mockResolvedValueOnce({
      ...makeSegmentationResponse({
        imageEmbedding: { values: [1, 2], shape: [1, 2] },
        highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
        maskLogits: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
      }),
      data: {
        ...makeSegmentationResponse({
          imageEmbedding: { values: [1, 2], shape: [1, 2] },
          highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
          maskLogits: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
        }).data,
        masks: [[binaryMask]],
      },
    });

    await segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [{ x: 10, y: 20, label: 1 }],
        box: null,
      },
    });

    expect(normalizeMaskToSaveShapeMock).toHaveBeenCalledWith(
      expect.objectContaining({
        mask: binaryMask,
      }),
    );
    expect(segmentImageMock).toHaveBeenCalledWith(
      expect.objectContaining({
        return_logits: true,
      }),
    );
  });

  it("uses the box only to seed the session before point refinement", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock
      .mockResolvedValueOnce(
        makeSegmentationResponse({
          imageEmbedding: { values: [1, 2], shape: [1, 2] },
          highResolutionFeatures: [{ values: [0.5], shape: [1, 1] }],
          maskLogits: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
        }),
      )
      .mockResolvedValueOnce(
        makeSegmentationResponse({
          maskLogits: { values: [0.4, 0.3, 0.2, 0.1], shape: [1, 2, 2] },
        }),
      );

    await segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [],
        box: { x: 15, y: 25, width: 20, height: 10 },
      },
    });

    await segmenter.predictMask({
      datasetId: "dataset-1",
      viewRef: { id: "view-1", name: "camera" },
      itemId: "item-1",
      image: { width: 8, height: 8 },
      model: "sam2",
      providerName: "pixano-inference@127.0.0.1:7463",
      prompt: {
        points: [{ x: 30, y: 35, label: 1 }],
        box: { x: 15, y: 25, width: 20, height: 10 },
      },
    });

    expect(segmentImageMock).toHaveBeenNthCalledWith(
      2,
      expect.objectContaining({
        mask_input: { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] },
        points: [[[30, 35]]],
        labels: [[1]],
        boxes: null,
      }),
    );
  });
});

// The smart segmentation of a value image, which the model reads on the range on which the image
// shows (UI-105): the range goes with each call, exact (DATA-66), and what the model computed on
// one range is never reused on another.
describe("InteractiveSegmenter on a value image (UI-105)", () => {
  const DEPTH_VIEW = { id: "depth-1", name: "depth" };
  const NEAR: ValueRange = { min: 9007199254740991, max: 9007199254740992n };
  const FAR: ValueRange = { min: 500, max: 4000 };
  const EMBEDDING_ON_NEAR = { values: [1, 2], shape: [1, 2] };
  const FEATURES_ON_NEAR = [{ values: [0.5], shape: [1, 1] }];
  const LOGITS_ON_NEAR = { values: [0.1, 0.2, 0.3, 0.4], shape: [1, 2, 2] };
  const EMBEDDING_ON_FAR = { values: [3, 4], shape: [1, 2] };
  const FEATURES_ON_FAR = [{ values: [0.25], shape: [1, 1] }];
  const LOGITS_ON_FAR = { values: [0.9, 0.8, 0.7, 0.6], shape: [1, 2, 2] };

  const click = (range: ValueRange | null | undefined, x = 10) => ({
    datasetId: "dataset-1",
    viewRef: DEPTH_VIEW,
    itemId: "item-1",
    image: { width: 8, height: 8 },
    model: "sam2",
    providerName: "pixano-inference@127.0.0.1:7463",
    prompt: { points: [{ x, y: 20, label: 1 as const }], box: null },
    range,
  });

  const sent = (call: number): ImageSegmentationTaskInput => segmentImageMock.mock.calls[call][0];

  const computed = (on: "near" | "far") =>
    makeSegmentationResponse(
      on === "near"
        ? {
            imageEmbedding: EMBEDDING_ON_NEAR,
            highResolutionFeatures: FEATURES_ON_NEAR,
            maskLogits: LOGITS_ON_NEAR,
          }
        : {
            imageEmbedding: EMBEDDING_ON_FAR,
            highResolutionFeatures: FEATURES_ON_FAR,
            maskLogits: LOGITS_ON_FAR,
          },
    );

  const computesAgain = {
    image_embedding: null,
    high_resolution_features: null,
    mask_input: null,
    return_image_embedding: true,
  };

  beforeEach(() => {
    segmentImageMock.mockReset();
    normalizeMaskToSaveShapeMock.mockReset();
    normalizeMaskToSaveShapeMock.mockImplementation(
      (args: { viewRef: { id: string; name: string }; itemId: string }) =>
        makePreviewMask(args.viewRef.id, args.viewRef.name, args.itemId),
    );
    embeddings.value = {};
  });

  it("sends the range on which the view shows, a whole number beyond 2^53 as its digits", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock.mockResolvedValueOnce(computed("near"));

    await segmenter.predictMask(click(NEAR));

    expect(sent(0)).toEqual({
      model: "sam2",
      provider_name: "pixano-inference@127.0.0.1:7463",
      dataset_id: "dataset-1",
      view_id: "depth-1",
      image_embedding: null,
      high_resolution_features: null,
      mask_input: null,
      reset_predictor: true,
      points: [[[10, 20]]],
      labels: [[1]],
      boxes: null,
      num_multimask_outputs: 1,
      multimask_output: false,
      return_image_embedding: true,
      return_logits: true,
      range: [9007199254740991, "9007199254740992"],
    });
    expect(JSON.stringify(sent(0).range)).toBe('[9007199254740991,"9007199254740992"]');
  });

  it("sends no range for an ordinary image, whose call stays as it was", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock.mockResolvedValue(computed("near"));

    await segmenter.predictMask(click(null));
    await segmenter.predictMask(click(undefined));

    expect(sent(0)).not.toHaveProperty("range");
    expect(sent(1)).not.toHaveProperty("range");
  });

  it("computes the embedding and the logits again after the range of its view changes", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock
      .mockResolvedValueOnce(computed("near"))
      .mockResolvedValueOnce(makeSegmentationResponse({ maskLogits: LOGITS_ON_NEAR }))
      .mockResolvedValueOnce(computed("far"))
      .mockResolvedValueOnce(makeSegmentationResponse({ maskLogits: LOGITS_ON_FAR }))
      .mockResolvedValueOnce(computed("near"));

    await segmenter.predictMask(click(NEAR));
    await segmenter.predictMask(click(NEAR, 11));
    await segmenter.predictMask(click(FAR, 12));
    await segmenter.predictMask(click(FAR, 13));

    // The second call, on the same range, reuses what the first computed.
    expect(sent(1)).toMatchObject({
      image_embedding: EMBEDDING_ON_NEAR,
      high_resolution_features: FEATURES_ON_NEAR,
      mask_input: LOGITS_ON_NEAR,
      return_image_embedding: false,
      range: [9007199254740991, "9007199254740992"],
    });
    // On another range, the model reads another image: it computes them again.
    expect(sent(2)).toMatchObject({ ...computesAgain, range: [500, 4000] });
    // And the calls on that range reuse what it computed there.
    expect(sent(3)).toMatchObject({
      image_embedding: EMBEDDING_ON_FAR,
      high_resolution_features: FEATURES_ON_FAR,
      mask_input: LOGITS_ON_FAR,
      return_image_embedding: false,
      range: [500, 4000],
    });
    expect(embeddings.value).toEqual({
      "depth-1": {
        image_embedding: EMBEDDING_ON_FAR,
        high_resolution_features: FEATURES_ON_FAR,
        range_key: "[500,4000]",
      },
    });

    // Back on the range before, the model computes them again: one embedding is kept per view.
    await segmenter.predictMask(click(NEAR, 14));
    expect(sent(4)).toMatchObject({
      ...computesAgain,
      range: [9007199254740991, "9007199254740992"],
    });
  });

  it.each<[string, (segmenter: InteractiveSegmenter) => void]>([
    ["while the prompt stays", () => {}],
    // Escape, or a change of tool or model, clears the prompt while the call runs.
    ["after the prompt is cleared", (segmenter) => segmenter.clear(DEPTH_VIEW)],
  ])(
    "does not reuse on the new range an answer that comes late from the range before, %s",
    async (_case, between) => {
      const segmenter = new InteractiveSegmenter();
      const late = deferred<ReturnType<typeof makeSegmentationResponse>>();
      segmentImageMock
        .mockReturnValueOnce(late.promise)
        .mockResolvedValueOnce(computed("far"))
        .mockResolvedValueOnce(makeSegmentationResponse({ maskLogits: LOGITS_ON_FAR }));

      // The person changes the range while the call on the range before runs, and that call
      // answers after the call on the new range.
      const onNear = segmenter.predictMask(click(NEAR));
      between(segmenter);
      await segmenter.predictMask(click(FAR, 11));
      late.resolve(computed("near"));

      expect(await onNear).toBeNull();
      expect(embeddings.value).toEqual({
        "depth-1": {
          image_embedding: EMBEDDING_ON_FAR,
          high_resolution_features: FEATURES_ON_FAR,
          range_key: "[500,4000]",
        },
      });
      // The next call on the new range sends what the model computed there.
      await segmenter.predictMask(click(FAR, 12));
      expect(sent(2)).toMatchObject({
        image_embedding: EMBEDDING_ON_FAR,
        high_resolution_features: FEATURES_ON_FAR,
        mask_input: LOGITS_ON_FAR,
        return_image_embedding: false,
        range: [500, 4000],
      });
    },
  );

  it("takes no stored embedding without a range key for a value image shown on a range", async () => {
    const segmenter = new InteractiveSegmenter();
    embeddings.value = {
      "depth-1": { image_embedding: EMBEDDING_ON_NEAR, high_resolution_features: FEATURES_ON_NEAR },
      // An embedding of the dataset's table, as loadViewEmbeddings stores it: an ort.Tensor.
      "depth-2": { dims: [1, 2], data: new Float32Array([5, 6]) },
    };
    segmentImageMock.mockResolvedValue(computed("far"));

    await segmenter.predictMask(click(FAR));
    await segmenter.predictMask({ ...click(FAR), viewRef: { id: "depth-2", name: "depth" } });

    expect(sent(0)).toMatchObject({ ...computesAgain, range: [500, 4000] });
    expect(sent(1)).toMatchObject({ ...computesAgain, range: [500, 4000] });
  });

  it("takes a stored embedding without a range key for an ordinary image, as before", async () => {
    const segmenter = new InteractiveSegmenter();
    embeddings.value = {
      "camera-1": {
        image_embedding: EMBEDDING_ON_NEAR,
        high_resolution_features: FEATURES_ON_NEAR,
      },
      "camera-2": { dims: [1, 2], data: new Float32Array([5, 6]) },
    };
    segmentImageMock.mockResolvedValue(makeSegmentationResponse({ maskLogits: LOGITS_ON_NEAR }));

    await segmenter.predictMask({ ...click(null), viewRef: { id: "camera-1", name: "camera" } });
    await segmenter.predictMask({ ...click(null), viewRef: { id: "camera-2", name: "camera" } });

    expect(sent(0)).toMatchObject({
      image_embedding: EMBEDDING_ON_NEAR,
      high_resolution_features: FEATURES_ON_NEAR,
      return_image_embedding: false,
    });
    expect(sent(0)).not.toHaveProperty("range");
    // A tensor holds no high-resolution features, which SAM 2 needs: it computes them, as before.
    expect(sent(1)).toMatchObject(computesAgain);
    expect(sent(1)).not.toHaveProperty("range");
  });

  it("computes the embedding of a view on the range of its call", async () => {
    const segmenter = new InteractiveSegmenter();
    segmentImageMock.mockResolvedValueOnce(computed("near")).mockResolvedValueOnce(computed("far"));

    const onNear = await segmenter.ensureEmbedding(DEPTH_VIEW, "dataset-1", "sam2", "p", NEAR);
    expect(await segmenter.ensureEmbedding(DEPTH_VIEW, "dataset-1", "sam2", "p", NEAR)).toBe(
      onNear,
    );
    const onFar = await segmenter.ensureEmbedding(DEPTH_VIEW, "dataset-1", "sam2", "p", FAR);

    expect(segmentImageMock).toHaveBeenCalledTimes(2);
    expect(sent(0)).toMatchObject({
      return_image_embedding: true,
      range: [9007199254740991, "9007199254740992"],
    });
    expect(sent(1)).toMatchObject({ return_image_embedding: true, range: [500, 4000] });
    expect(onFar).toEqual({
      image_embedding: EMBEDDING_ON_FAR,
      high_resolution_features: FEATURES_ON_FAR,
      range_key: "[500,4000]",
    });
  });
});
