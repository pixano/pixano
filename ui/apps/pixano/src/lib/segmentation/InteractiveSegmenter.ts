/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { normalizeMaskToSaveShape } from "./maskNormalization";
import { toBoxPrompt } from "./promptSerialization";
import { segmentImage } from "$lib/api/inferenceApi";
import { embeddings } from "$lib/stores/workspaceStores.svelte";
import type { Reference } from "$lib/types/dataset";
import type {
  ImageSegmentationTaskInput,
  ImageSegmentationTaskResult,
  NDArrayPayload,
} from "$lib/types/inference";
import type { SaveMaskShape } from "$lib/types/shapeTypes";
import type { EmbeddingValue, InteractiveSegmentationEmbeddingCache } from "$lib/types/workspace";
import { rangeToWire, type ValueRange, type WireRange } from "$lib/valueImages/exactNumbers";

export type InteractivePromptMode = "positive" | "negative" | "box";

export interface InteractivePromptPoint {
  x: number;
  y: number;
  label: 0 | 1;
}

export interface InteractivePromptBox {
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface InteractivePromptState {
  points: InteractivePromptPoint[];
  box: InteractivePromptBox | null;
}

export interface InteractiveImageSource {
  width: number;
  height: number;
}

export interface InteractiveSegmentationPrediction {
  previewMask: SaveMaskShape;
  response: ImageSegmentationTaskResult;
  score: number | null;
}

interface InteractiveSegmentationSession {
  /**
   * The key of the range on which the model read the image when it computed the embedding and
   * the logits below (`rangeKeyOf`): a call on another range computes them again (UI-105).
   */
  rangeKey: string;
  embeddingCache: InteractiveSegmentationEmbeddingCache | null;
  maskLogits: NDArrayPayload | null;
  previewMask: SaveMaskShape | null;
  latestRequestToken: number;
}

/** The key of a call with no range, as on an ordinary image, and of an entry stored without one. */
const NO_RANGE_KEY = "";

/** The key of the range of a call: the JSON of its wire range, every digit exact, or none. */
function rangeKeyOf(range: WireRange | null): string {
  return range === null ? NO_RANGE_KEY : JSON.stringify(range);
}

/** The key of the range on which a stored embedding was computed; none for an entry without one. */
function entryRangeKeyOf(entry: InteractiveSegmentationEmbeddingCache): string {
  return entry.range_key ?? NO_RANGE_KEY;
}

/** An embedding to keep, with the key of the range of the call that computed it. */
function keyedEntry(
  entry: InteractiveSegmentationEmbeddingCache,
  rangeKey: string,
): InteractiveSegmentationEmbeddingCache {
  return rangeKey === NO_RANGE_KEY ? entry : { ...entry, range_key: rangeKey };
}

function isNDArrayPayload(value: EmbeddingValue | undefined): value is NDArrayPayload {
  return (
    value !== undefined &&
    value !== null &&
    typeof value === "object" &&
    "values" in value &&
    Array.isArray(value.values) &&
    "shape" in value &&
    Array.isArray(value.shape)
  );
}

function isEmbeddingCache(
  value: EmbeddingValue | undefined,
): value is InteractiveSegmentationEmbeddingCache {
  return (
    value !== undefined &&
    value !== null &&
    typeof value === "object" &&
    "image_embedding" in value &&
    isNDArrayPayload(value.image_embedding)
  );
}

function asCachedEmbedding(
  value: EmbeddingValue | undefined,
): InteractiveSegmentationEmbeddingCache | null {
  if (isEmbeddingCache(value)) {
    return value;
  }

  if (isNDArrayPayload(value)) {
    return { image_embedding: value };
  }

  if (
    value &&
    typeof value === "object" &&
    "dims" in value &&
    Array.isArray(value.dims) &&
    "data" in value &&
    value.data &&
    typeof value.data === "object" &&
    "length" in value.data
  ) {
    return {
      image_embedding: {
        values: Array.from(value.data as ArrayLike<number>),
        shape: value.dims as number[],
      },
    };
  }

  return null;
}

function hasReusableEmbedding(
  cache: InteractiveSegmentationEmbeddingCache | null,
): cache is InteractiveSegmentationEmbeddingCache & {
  high_resolution_features: NDArrayPayload[];
} {
  return (
    Array.isArray(cache?.high_resolution_features) && cache.high_resolution_features.length > 0
  );
}

function buildSegmentationRequest(
  model: string,
  providerName: string,
  datasetId: string,
  viewId: string,
  prompt: InteractivePromptState,
  cachedEmbedding: InteractiveSegmentationEmbeddingCache | null,
  maskInput: NDArrayPayload | null,
  range: WireRange | null,
): ImageSegmentationTaskInput {
  const points = prompt.points.length
    ? [prompt.points.map((point) => [Math.round(point.x), Math.round(point.y)])]
    : null;
  const labels = prompt.points.length ? [prompt.points.map((point) => point.label)] : null;
  // A box prompt is useful for seeding the first mask, but once we have
  // low-resolution mask logits and the user starts refining with point prompts,
  // re-sending the original box over-constrains SAM2 and can collapse the mask.
  // Keep the box in UI state, but refine from the current mask logits + points.
  const shouldSendBox = !(prompt.box && prompt.points.length > 0 && maskInput);
  const boxes = shouldSendBox ? toBoxPrompt(prompt.box) : null;
  const reusableEmbedding = hasReusableEmbedding(cachedEmbedding) ? cachedEmbedding : null;

  const request: ImageSegmentationTaskInput = {
    model,
    provider_name: providerName,
    dataset_id: datasetId,
    view_id: viewId,
    image_embedding: reusableEmbedding?.image_embedding ?? null,
    high_resolution_features: reusableEmbedding?.high_resolution_features ?? null,
    mask_input: maskInput,
    reset_predictor: true,
    points,
    labels,
    boxes,
    num_multimask_outputs: 1,
    multimask_output: false,
    return_image_embedding: reusableEmbedding === null,
    return_logits: true,
  };
  // A value image is read on the range on which it shows (UI-105); the call on an ordinary image
  // stays as it was.
  return range === null ? request : { ...request, range };
}

export class InteractiveSegmenter {
  private readonly sessions = new Map<string, InteractiveSegmentationSession>();

  private getSession(viewId: string): InteractiveSegmentationSession {
    const existing = this.sessions.get(viewId);
    if (existing) {
      return existing;
    }

    const session: InteractiveSegmentationSession = {
      rangeKey: NO_RANGE_KEY,
      embeddingCache: null,
      maskLogits: null,
      previewMask: null,
      latestRequestToken: 0,
    };
    this.sessions.set(viewId, session);
    return session;
  }

  /**
   * The session of a view, for a call on the range of this key. What it computed on another range
   * goes, since the model read another image there (UI-105), and an answer still to come for
   * another range is not taken.
   */
  private sessionOnRange(viewId: string, rangeKey: string): InteractiveSegmentationSession {
    const session = this.getSession(viewId);
    if (session.rangeKey !== rangeKey) {
      session.rangeKey = rangeKey;
      session.embeddingCache = null;
      session.maskLogits = null;
      session.previewMask = null;
      session.latestRequestToken += 1;
    }
    return session;
  }

  /** The embedding of a view computed on the range of this key: the stored one, else the session's. */
  private syncStoredEmbedding(
    viewId: string,
    rangeKey: string,
  ): InteractiveSegmentationEmbeddingCache | null {
    const stored = asCachedEmbedding(embeddings.value[viewId]);
    const session = this.sessionOnRange(viewId, rangeKey);
    if (stored && entryRangeKeyOf(stored) === rangeKey) {
      session.embeddingCache = stored;
      return stored;
    }

    return session.embeddingCache;
  }

  /**
   * Keep the embedding that a call on the range of this key computed, with its key: the session
   * keeps it only while it stays on that range, so that a late answer is not reused on another.
   */
  private persistEmbedding(
    viewId: string,
    rangeKey: string,
    cacheEntry: InteractiveSegmentationEmbeddingCache,
  ): InteractiveSegmentationEmbeddingCache {
    const entry = keyedEntry(cacheEntry, rangeKey);
    const session = this.getSession(viewId);
    if (session.rangeKey === rangeKey) session.embeddingCache = entry;
    embeddings.update((current) => ({
      ...current,
      [viewId]: entry,
    }));
    return entry;
  }

  async ensureEmbedding(
    viewRef: Reference,
    datasetId: string,
    model: string,
    providerName: string,
    range: ValueRange | null = null,
  ): Promise<InteractiveSegmentationEmbeddingCache | null> {
    const wireRange = range === null ? null : rangeToWire(range);
    const rangeKey = rangeKeyOf(wireRange);
    const existing = this.syncStoredEmbedding(viewRef.id, rangeKey);
    if (hasReusableEmbedding(existing)) {
      return existing;
    }

    const request: ImageSegmentationTaskInput = {
      model,
      provider_name: providerName,
      dataset_id: datasetId,
      view_id: viewRef.id,
      reset_predictor: true,
      return_image_embedding: true,
      return_logits: false,
      num_multimask_outputs: 1,
      multimask_output: false,
    };
    const response = await segmentImage(
      wireRange === null ? request : { ...request, range: wireRange },
    );

    if (!response?.data.image_embedding || !response.data.high_resolution_features) {
      return null;
    }

    const cacheEntry: InteractiveSegmentationEmbeddingCache = {
      image_embedding: response.data.image_embedding,
      high_resolution_features: response.data.high_resolution_features,
    };
    return this.persistEmbedding(viewRef.id, rangeKey, cacheEntry);
  }

  async predictMask(args: {
    datasetId: string;
    viewRef: Reference;
    itemId: string;
    image: InteractiveImageSource;
    model: string;
    providerName: string;
    prompt: InteractivePromptState;
    /** The range on which the value image of the view shows (UI-105); none for an ordinary image. */
    range?: ValueRange | null;
  }): Promise<InteractiveSegmentationPrediction | null> {
    const wireRange = args.range ? rangeToWire(args.range) : null;
    const rangeKey = rangeKeyOf(wireRange);
    const cachedEmbedding = this.syncStoredEmbedding(args.viewRef.id, rangeKey);
    const session = this.getSession(args.viewRef.id);
    const requestToken = session.latestRequestToken + 1;
    session.latestRequestToken = requestToken;
    const response = await segmentImage(
      buildSegmentationRequest(
        args.model,
        args.providerName,
        args.datasetId,
        args.viewRef.id,
        args.prompt,
        cachedEmbedding,
        session.maskLogits,
        wireRange,
      ),
    );

    if (!response) {
      return null;
    }

    // A late answer is not taken. Nor is one computed on another range than the session's: after
    // `clear`, a new session counts its tokens from the start again, and the first call on another
    // range may get the token of the call that answers late (UI-105).
    const currentSession = this.sessions.get(args.viewRef.id);
    if (
      !currentSession ||
      currentSession.rangeKey !== rangeKey ||
      currentSession.latestRequestToken !== requestToken
    ) {
      return null;
    }

    if (response.data.image_embedding && response.data.high_resolution_features) {
      const cacheEntry: InteractiveSegmentationEmbeddingCache = {
        image_embedding: response.data.image_embedding,
        high_resolution_features: response.data.high_resolution_features,
      };
      this.persistEmbedding(args.viewRef.id, rangeKey, cacheEntry);
    }

    const firstMask = response.data.masks[0]?.[0];
    if (!firstMask) {
      currentSession.maskLogits = response.data.mask_logits ?? null;
      currentSession.previewMask = null;
      return null;
    }

    const score = response.data.scores.values[0] ?? null;
    const previewMask = normalizeMaskToSaveShape({
      mask: firstMask,
      viewRef: args.viewRef,
      itemId: args.itemId,
      imageWidth: args.image.width,
      imageHeight: args.image.height,
    });
    currentSession.maskLogits = response.data.mask_logits ?? null;
    currentSession.previewMask = previewMask;

    return {
      previewMask,
      response,
      score,
    };
  }

  clear(viewRef?: Reference): void {
    if (viewRef) {
      this.sessions.delete(viewRef.id);
      if (isEmbeddingCache(embeddings.value[viewRef.id])) {
        embeddings.update((current) => {
          const next = { ...current };
          delete next[viewRef.id];
          return next;
        });
      }
      return;
    }

    const cachedViewIds = Object.entries(embeddings.value)
      .filter(([, value]) => isEmbeddingCache(value))
      .map(([viewId]) => viewId);
    this.sessions.clear();
    if (cachedViewIds.length > 0) {
      embeddings.update((current) => {
        const next = { ...current };
        for (const viewId of cachedViewIds) {
          delete next[viewId];
        }
        return next;
      });
    }
  }
}
