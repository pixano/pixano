/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The frames of the video shown in the video workspace: fetched and decoded by the frame worker
 * (`lib/workers/videoFrameWorker.ts`, whose messages `videoFrameProtocol.ts` types), kept decoded
 * by each view, and shown on the canvas.
 *
 * Each view asks for its frames by the weight that they may have (UI-104,
 * `lib/utils/videoFrameBudget.ts`). A view whose frames all weigh nothing, such as a video of JPEG
 * or 8-bit PNG frames, is planned by count, as before: it asks for chunks of 128 frames aligned on
 * 128, downloads all of them in the background, and keeps 96 frames decoded. A view whose frames
 * may be value images (DATA-59) is planned by weight: one request asks for at most 64 MiB of them,
 * at most 2 of its requests run at once, the one nearest the frame shown first, its background
 * download stops after its first 1 GiB, and it keeps at most 128 MiB of them decoded. Its frames
 * not asked for yet are planned again each time that a decoded frame shows them heavier or lighter
 * than their rows said.
 *
 * The frames that a view shows are pinned in its cache, so that no bound evicts them while the
 * canvas draws them. They go through the store of value images (`showVideoFrames`), which opens the
 * range of a view on the frames shown only (UI-97), and paints a value frame on the range and the
 * palette of its view; `imagesPerView` then holds each frame in the shape that Canvas2D draws.
 *
 * The crops of the shapes on frames that the app decodes itself (UI-93, `frameCropOf`) are drawn
 * from the frame that a view keeps decoded, else from the frame decoded for them alone, one frame at
 * a time after the decodes of the playback, which its view does not keep. A crop keeps of its frame
 * only what it shows, at the scale of its canvas, in a cache of its own.
 */

import { nanoid } from "nanoid";

import {
  BASE_MEMORY_CACHE_SIZE,
  FRAME_CROP_DECODE_ATTEMPTS,
  FRAME_CROPS_MAX_BYTES,
  FRAME_CROPS_MAX_ENTRIES,
  NETWORK_BATCH_SIZE,
  PLAYBACK_EXTRA_PREFETCH_CHUNKS,
  PREFETCH_CHUNKS_AHEAD,
  PREFETCH_CHUNKS_BEHIND,
  VALUE_FRAME_REQUESTS_IN_FLIGHT_PER_VIEW,
  VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_MEMORY_BUFFER_BYTES,
  VALUE_FRAMES_REQUEST_MAX_BYTES,
  WORKER_RETIRE_TIMEOUT_MS,
} from "$lib/constants/videoFrameConstants";
import { WeightedLRUCache } from "$lib/services/WeightedLRUCache";
import {
  clearRecordImages,
  showVideoFrames,
  startVideoFrames,
  type ValueImageNotice,
  type VideoViewFrame,
} from "$lib/stores/valueImageStores.svelte";
import {
  currentFrameIndex,
  currentItemId,
  imagesPerView,
  lastFrameIndex,
  videoViewNames,
  viewFramesSeen,
  type ViewFramesSeenOfView,
} from "$lib/stores/videoStores.svelte";
import {
  Tracklet,
  type Annotation,
  type LoadedImage,
  type OrdinaryViewImage,
} from "$lib/types/dataset";
import type { BoundingBox, Size2D } from "$lib/types/geometry";
import { applyPixanoSourceFields } from "$lib/utils/entityLookupUtils";
import {
  cropCanvasSizeOf,
  frameCropLayoutOf,
  imageAreaCutOf,
  type FrameCropFit,
  type ShapeRegion,
} from "$lib/utils/imageCrops";
import { saveTo } from "$lib/utils/saveItemUtils";
import {
  frameSourceAt,
  largestRecordedSizeOf,
  memoryBufferFramesOf,
  nextBackgroundChunk,
  noFramesSeen,
  noteFrameSeen,
  planFrameChunks,
  prefetchTriggerReached,
  viewFrameWeights,
  warmDecodeWindowOf,
  type DecodedFrameSummary,
  type FrameChunk,
  type FrameChunkLimits,
  type FrameChunkPlan,
  type FrameWindow,
  type VideoFrameSource,
  type ViewFramesSeen,
} from "$lib/utils/videoFrameBudget";
import {
  pixelValuesErrorOfView,
  pixelValuesOfView,
  type ViewPixelValues,
  type ViewsPixelValues,
} from "$lib/valueImages/pixelValues";
import { imageFileName, type ShownValueImage } from "$lib/valueImages/shownValueImage";
import type { PixelType } from "$lib/valueImages/valueImage";
import { RGBA_CHANNELS } from "$lib/valueImages/valueImageConstants";
import { sampleValueArea } from "$lib/valueImages/valueImageCrops";
import type {
  DecodedFrame,
  FrameDecodeContext,
  FrameWorkerRequest,
  FrameWorkerRequestPayload,
  FrameWorkerResponse,
  FrameWorkerSuccessResponse,
} from "$lib/workers/videoFrameProtocol";

// ─── The bounds of a video ──────────────────────────────────────────────────────

/** The bounds of the frames of a video (UI-104), which the tests make smaller. */
export interface VideoFrameLimits {
  /** The most weight of value images that one request asks for. */
  readonly requestBytes: number;
  /** The most requests of a view planned by weight that run at once. */
  readonly requestsInFlightPerView: number;
  /** The most weight of value images that a view keeps decoded, besides the frames that it shows. */
  readonly decodedBytesPerView: number;
  /** The most weight that the background download of a view planned by weight asks for. */
  readonly backgroundBytesPerView: number;
  /**
   * The most weight of value frames that the playback waits for ahead in the views whose frames the
   * worker keeps in its memory only, shared among them.
   */
  readonly memoryBufferBytes: number;
  /** How long the worker of a record that closes may take to remove its frames from disk, in ms. */
  readonly retireTimeoutMs: number;
  /** The most weight of the crops of frames kept (UI-93), apart from the frames decoded. */
  readonly cropBytes: number;
}

/** The bounds of the frames of a video: the To-decide numbers of PM-217 (UI-104 names none). */
export const DEFAULT_VIDEO_FRAME_LIMITS: VideoFrameLimits = Object.freeze({
  requestBytes: VALUE_FRAMES_REQUEST_MAX_BYTES,
  requestsInFlightPerView: VALUE_FRAME_REQUESTS_IN_FLIGHT_PER_VIEW,
  decodedBytesPerView: VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW,
  backgroundBytesPerView: VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
  memoryBufferBytes: VALUE_FRAMES_MEMORY_BUFFER_BYTES,
  retireTimeoutMs: WORKER_RETIRE_TIMEOUT_MS,
  cropBytes: FRAME_CROPS_MAX_BYTES,
});

/** A video that the video workspace opens (`setBufferSpecs`). */
export interface VideoFramesSpec {
  /** Its dataset. */
  readonly datasetId: string;
  /** The frames of each of its views, as their rows tell them (`videoFrameSourcesOf`). */
  readonly views: Readonly<Record<string, readonly VideoFrameSource[]>>;
  /** The pixel values that the views of its dataset declare (DATA-62). */
  readonly pixelValues?: ViewsPixelValues | null;
  /** Its bounds; the defaults where it gives none. */
  readonly limits?: Partial<VideoFrameLimits>;
}

// ─── The state of a view ────────────────────────────────────────────────────────

/**
 * What a request of a view planned by weight is for, by which it waits for its turn: the frames
 * that the playback shows or waits for, then the crops of the inspector and of the relink menu,
 * then the background download.
 */
type RequestKind = "playback" | "crop" | "background";

const REQUEST_KIND_ORDER: Readonly<Record<RequestKind, number>> = Object.freeze({
  playback: 0,
  crop: 1,
  background: 2,
});

/** A request of frames of a view planned by weight that waits for its turn (UI-104). */
interface QueuedRequest {
  /** The first and the last frames that it is for. */
  readonly first: number;
  readonly last: number;
  kind: RequestKind;
  /** Whether it asks for its frame alone, rather than for the chunk of the plan that holds it. */
  readonly alone: boolean;
  /** Settles `done`. */
  readonly settle: () => void;
  /** Settled once its frames came, or once they need no request. */
  readonly done: Promise<void>;
}

/** A request of frames at the worker. */
interface InflightRequest {
  readonly range: FrameChunk;
  readonly promise: Promise<void>;
}

type FrameWaiter = (available: boolean) => void;

/** A frame that `imagesPerView` shows for a view, pinned in the view's cache while it does. */
interface ShownEntry {
  readonly frameIndex: number;
  readonly decoded: DecodedFrame;
}

interface ViewRuntime {
  readonly view: string;
  /** Its frames, as their rows tell them, in the order of their indexes. */
  readonly sources: readonly VideoFrameSource[];
  /** The pixel values that it declares, or null. */
  readonly pixelValues: ViewPixelValues | null;
  /** The frames that the worker keeps, on disk or in its memory. */
  readonly availableFrames: Set<number>;
  readonly persistedFrames: Set<number>;
  readonly frameMimeTypes: Map<number, string>;
  /** Whether the last frame that came is on disk, or null before the first. */
  lastPersisted: boolean | null;
  /** Its requests at the worker, by the frames that they ask for (`chunkKeyOf`). */
  readonly inflightChunks: Map<string, InflightRequest>;
  /** The chunks whose frames all came, by `chunkKeyOf`. */
  readonly completedChunks: Map<string, FrameChunk>;
  /** How many of its requests at the worker ask for each frame. */
  readonly fetchingFrames: Map<number, number>;
  /** How many of its requests run at the worker. */
  requestsRunning: number;
  /** Its requests that wait for their turn, while it is planned by weight. */
  readonly queue: QueuedRequest[];
  /** What waits for each frame to come. */
  readonly waiters: Map<number, Set<FrameWaiter>>;
  /** The decodes under way, by frame. */
  readonly decoding: Map<number, Promise<DecodedFrame | undefined>>;
  /** Its background download, while it runs. */
  backgroundDownload: Promise<void> | null;
  /** What its decoded frames have shown, by which its other frames weigh (UI-104). */
  seen: ViewFramesSeen;
  /** Its requests, planned by the weights of its frames. */
  plan: FrameChunkPlan;
  /** Its decoded frames, those that it shows pinned. */
  readonly cache: WeightedLRUCache<number, DecodedFrame>;
  /** The frames that `imagesPerView` shows for it, the frame shown last. */
  shown: readonly ShownEntry[];
}

type WorkerPendingRequest = {
  resolve: (value: FrameWorkerSuccessResponse) => void;
  reject: (error: Error) => void;
};

const viewRuntimes = new Map<string, ViewRuntime>();

let limits: VideoFrameLimits = DEFAULT_VIDEO_FRAME_LIMITS;
// The dataset and the pixel values of the video shown, from `setBufferSpecs` to `endVideoFrames`.
let framesDatasetId: string | undefined;
let framesPixelValues: ViewsPixelValues | null = null;
// The frame that the playback shows or goes to: the requests of the frames nearest it start first.
let playbackFocus = 0;
// The updates of the view asked for, so that one that ends after a later one shows nothing.
let viewUpdates = 0;

let frameWorker: Worker | null = null;
let workerRequestCounter = 0;
const workerPendingRequests = new Map<number, WorkerPendingRequest>();
let sessionVersion = 0;
let activeSessionKey = "";

// The crops of frames kept (UI-93), by `frameCropKeyOf`, apart from the frames that the views keep.
let frameCrops = frameCropCacheOf(DEFAULT_VIDEO_FRAME_LIMITS.cropBytes);
// The crops asked for and not made yet, by `frameCropKeyOf`: each is made once.
const pendingFrameCrops = new Map<string, Promise<FrameCrop | null>>();
// The crop jobs not done yet, by `frameCropJobKeyOf`: the crops of one frame share its decode.
const frameCropJobs = new Map<string, FrameCropJob>();
// The crop jobs, one at a time, in the order in which they were asked for.
let frameCropQueue: Promise<void> = Promise.resolve();
// The requests of the crop jobs, by view: one at a time for each view, in the order in which the
// jobs were asked for, whatever their frames and their decodes wait for (`askFrameOfCropJob`).
const frameCropAsks = new Map<string, Promise<void>>();
// The load of the first frames of the record shown (`loadInitialFrames`), settled once they show or
// do not come: the crop jobs wait for it, as for the playback's decodes (UI-104).
let firstFramesLoad: Promise<void> = Promise.resolve();

function limitsOf(given: Partial<VideoFrameLimits> = {}): VideoFrameLimits {
  return { ...DEFAULT_VIDEO_FRAME_LIMITS, ...given };
}

function chunkLimits(): FrameChunkLimits {
  return { maxBytes: limits.requestBytes, maxFrames: NETWORK_BATCH_SIZE };
}

/** The key of the frames that a chunk or a request holds. */
function chunkKeyOf({ startFrame, batchSize }: FrameChunk): string {
  return `${startFrame}:${batchSize}`;
}

function framesOf({ startFrame, batchSize }: FrameChunk): number[] {
  return Array.from({ length: batchSize }, (_, offset) => startFrame + offset);
}

function getTotalFrames(): number {
  return (lastFrameIndex.value ?? -1) + 1;
}

function declaredTypeOf(runtime: ViewRuntime): PixelType | null {
  return runtime.pixelValues?.dtype ?? null;
}

// ─── Decoded frames ─────────────────────────────────────────────────────────────

/** What a decoded frame weighs in its view's cache: the bytes of the numbers of a value image. */
function decodedWeightOf(decoded: DecodedFrame): number {
  return decoded.kind === "value" ? decoded.shown.image.data.byteLength : 0;
}

/** Let a decoded frame go: the bitmap of an ordinary frame is closed. */
function releaseDecodedFrame(decoded: DecodedFrame): void {
  if (decoded.kind === "ordinary") decoded.bitmap.close();
}

/** What a view learns of a frame once decoded (`noteFrameSeen`). */
function summaryOf(decoded: DecodedFrame): DecodedFrameSummary {
  switch (decoded.kind) {
    case "value": {
      const { image } = decoded.shown;
      return {
        kind: "value",
        fileFormat: image.format,
        dtype: image.dtype,
        size: { width: image.width, height: image.height },
      };
    }
    case "ordinary":
      return {
        kind: "ordinary",
        fileFormat: decoded.fileFormat,
        dtype: null,
        size: { width: decoded.bitmap.width, height: decoded.bitmap.height },
      };
    case "unshowable":
      return { kind: "unshowable", fileFormat: decoded.fileFormat, dtype: null, size: null };
  }
}

function weightsOf(runtime: Pick<ViewRuntime, "sources" | "seen" | "pixelValues">): number[] {
  return viewFrameWeights(
    runtime.sources,
    getTotalFrames(),
    runtime.seen,
    runtime.pixelValues?.dtype ?? null,
  );
}

/** Plan the requests of a view again, keeping the chunks already asked for (UI-104). */
function planOf(runtime: ViewRuntime): FrameChunkPlan {
  const asked = [
    ...Array.from(runtime.inflightChunks.values(), ({ range }) => range),
    ...runtime.completedChunks.values(),
  ];
  return planFrameChunks(weightsOf(runtime), chunkLimits(), asked);
}

function createRuntime(
  view: string,
  sources: readonly VideoFrameSource[],
  pixelValues: ViewPixelValues | null,
): ViewRuntime {
  return {
    view,
    sources,
    pixelValues,
    availableFrames: new Set<number>(),
    persistedFrames: new Set<number>(),
    frameMimeTypes: new Map<number, string>(),
    lastPersisted: null,
    inflightChunks: new Map<string, InflightRequest>(),
    completedChunks: new Map<string, FrameChunk>(),
    fetchingFrames: new Map<number, number>(),
    requestsRunning: 0,
    queue: [],
    waiters: new Map<number, Set<FrameWaiter>>(),
    decoding: new Map<number, Promise<DecodedFrame | undefined>>(),
    backgroundDownload: null,
    seen: noFramesSeen,
    plan: planFrameChunks(weightsOf({ sources, seen: noFramesSeen, pixelValues }), chunkLimits()),
    cache: new WeightedLRUCache<number, DecodedFrame>({
      maxEntries: BASE_MEMORY_CACHE_SIZE,
      maxWeight: limits.decodedBytesPerView,
      weightOf: decodedWeightOf,
      onEvict: (_frameIndex, decoded) => releaseDecodedFrame(decoded),
    }),
    shown: [],
  };
}

/** The state of a view of the video shown; a view that the video does not name gets one too. */
function getOrCreateRuntime(viewName: string): ViewRuntime {
  const existing = viewRuntimes.get(viewName);
  if (existing) return existing;
  const created = createRuntime(viewName, [], pixelValuesOfView(framesPixelValues, viewName));
  viewRuntimes.set(viewName, created);
  return created;
}

function isCurrent(runtime: ViewRuntime): boolean {
  return viewRuntimes.get(runtime.view) === runtime;
}

function framesSeenOf(runtime: ViewRuntime): ViewFramesSeenOfView {
  return { seen: runtime.seen, declaredType: declaredTypeOf(runtime) };
}

/**
 * A view has decoded one of its frames: note what its file held, and plan the frames that the
 * view has not asked for yet again when this changes what they weigh (UI-104).
 */
function noteDecodedFrame(runtime: ViewRuntime, frameIndex: number, decoded: DecodedFrame): void {
  const source = frameSourceAt(runtime.sources, frameIndex);
  if (source === undefined) return;
  const seen = noteFrameSeen(runtime.seen, source, summaryOf(decoded));
  if (seen === runtime.seen) return;
  runtime.seen = seen;
  runtime.plan = planOf(runtime);
  viewFramesSeen.value = { ...viewFramesSeen.value, [runtime.view]: framesSeenOf(runtime) };
}

// ─── The frame worker ───────────────────────────────────────────────────────────

function rejectPendingWorkerRequests(error: Error): void {
  for (const pending of workerPendingRequests.values()) {
    pending.reject(error);
  }
  workerPendingRequests.clear();
}

function closeFrameWorker(): void {
  if (frameWorker) {
    frameWorker.terminate();
    frameWorker = null;
  }
}

/**
 * Stop the worker of the record that closes, once it has removed the frames that it kept on disk
 * (`endSession`), or after `retireTimeoutMs` if it does not answer. The next record's worker starts
 * at once, without waiting for it. Its answers go to nothing else.
 */
function retireFrameWorker(): void {
  const worker = frameWorker;
  if (worker === null) return;
  frameWorker = null;
  const requestId = ++workerRequestCounter;
  let stopped = false;
  const stop = () => {
    if (stopped) return;
    stopped = true;
    clearTimeout(timer);
    worker.terminate();
  };
  const timer = setTimeout(stop, limits.retireTimeoutMs);
  worker.onmessage = (event: MessageEvent<FrameWorkerResponse>) => {
    if (event.data?.requestId === requestId) stop();
  };
  worker.onerror = stop;
  try {
    worker.postMessage({ type: "endSession", requestId } satisfies FrameWorkerRequest);
  } catch {
    stop();
  }
}

function ensureFrameWorker(): Worker | null {
  if (typeof Worker === "undefined") {
    return null;
  }
  if (frameWorker) {
    return frameWorker;
  }

  const worker = new Worker(new URL("../workers/videoFrameWorker.ts", import.meta.url), {
    type: "module",
  });
  frameWorker = worker;

  worker.onmessage = (event: MessageEvent<FrameWorkerResponse>) => {
    const response = event.data;
    if (!response || typeof response.requestId !== "number") return;
    const pending = workerPendingRequests.get(response.requestId);
    if (!pending) return;

    workerPendingRequests.delete(response.requestId);
    if (!response.ok) {
      pending.reject(new Error("error" in response ? response.error : "Unknown worker error."));
      return;
    }
    pending.resolve(response);
  };

  worker.onerror = (event: ErrorEvent) => {
    const message = event.message || "Video frame worker failed while processing frame streaming.";
    rejectPendingWorkerRequests(new Error(message));
    closeFrameWorker();
  };

  return worker;
}

function requestWorker(payload: FrameWorkerRequestPayload): Promise<FrameWorkerSuccessResponse> {
  const worker = ensureFrameWorker();
  if (!worker) {
    return Promise.reject(new Error("Web Worker is not supported in this browser."));
  }

  const requestId = ++workerRequestCounter;
  const message: FrameWorkerRequest = { ...payload, requestId };

  return new Promise<FrameWorkerSuccessResponse>((resolve, reject) => {
    workerPendingRequests.set(requestId, { resolve, reject });
    try {
      worker.postMessage(message);
    } catch (error) {
      workerPendingRequests.delete(requestId);
      reject(error instanceof Error ? error : new Error(String(error)));
    }
  });
}

// ─── Frames that come ───────────────────────────────────────────────────────────

function resolveFrameWaiters(runtime: ViewRuntime, frameIndex: number, available: boolean): void {
  const waiters = runtime.waiters.get(frameIndex);
  if (!waiters) return;
  runtime.waiters.delete(frameIndex);
  for (const resolve of waiters) {
    resolve(available);
  }
}

function waitForFrameAvailable(runtime: ViewRuntime, frameIndex: number): Promise<boolean> {
  if (runtime.availableFrames.has(frameIndex)) return Promise.resolve(true);
  // The view of a record that closed: nothing comes for it any more.
  if (!isCurrent(runtime)) return Promise.resolve(false);

  return new Promise<boolean>((resolve) => {
    const waiters = runtime.waiters.get(frameIndex);
    if (waiters) {
      waiters.add(resolve);
      return;
    }
    runtime.waiters.set(frameIndex, new Set<FrameWaiter>([resolve]));
  });
}

function getSessionIdentifiers(
  datasetId?: string,
): { datasetId: string; itemId: string } | undefined {
  const resolvedDatasetId = datasetId ?? framesDatasetId;
  const itemId = currentItemId.value;
  if (!resolvedDatasetId || !itemId) return undefined;
  return { datasetId: resolvedDatasetId, itemId };
}

/**
 * The frames that a view decodes ahead around a frame (`warmDecodeWindowOf`): those that its weight
 * bound holds besides the frames that it shows and loads (UI-104).
 */
function warmDecodeWindowAt(runtime: ViewRuntime, frameIndex: number): FrameWindow {
  return warmDecodeWindowOf(runtime.plan, frameIndex, limits.decodedBytesPerView);
}

/** Whether a frame of a view that comes is decoded at once, near the frame shown. */
function shouldWarmDecode(runtime: ViewRuntime, frameIndex: number): boolean {
  const { first, last } = warmDecodeWindowAt(runtime, currentFrameIndex.value);
  return frameIndex >= first && frameIndex <= last;
}

function clampFrameIndex(frameIndex: number): number {
  const max = lastFrameIndex.value ?? 0;
  return Math.max(0, Math.min(frameIndex, max));
}

function isFrameAvailableInAllViews(frameIndex: number): boolean {
  const target = clampFrameIndex(frameIndex);
  const viewNames = videoViewNames.value;
  if (viewNames.length === 0) return false;

  for (const viewName of viewNames) {
    const runtime = getOrCreateRuntime(viewName);
    if (!runtime.availableFrames.has(target)) {
      return false;
    }
  }
  return true;
}

export function isFrameReady(frameIndex: number): boolean {
  if (lastFrameIndex.value === undefined) return false;

  const target = clampFrameIndex(frameIndex);
  const viewNames = videoViewNames.value;
  if (viewNames.length === 0) return false;

  for (const viewName of viewNames) {
    const runtime = getOrCreateRuntime(viewName);
    if (runtime.cache.has(target)) continue;
    if (!runtime.availableFrames.has(target)) {
      return false;
    }
  }

  return true;
}

export function getReadyAheadFrames(frameIndex: number, maxFrames: number): number {
  if (lastFrameIndex.value === undefined || maxFrames <= 0) return 0;

  const anchor = clampFrameIndex(frameIndex);
  const remaining = Math.max(0, (lastFrameIndex.value ?? anchor) - anchor);
  const limit = Math.min(maxFrames, remaining);

  let ready = 0;
  for (let offset = 1; offset <= limit; offset++) {
    if (!isFrameAvailableInAllViews(anchor + offset)) {
      break;
    }
    ready = offset;
  }

  return ready;
}

/**
 * The most frames ahead that the playback waits for (UI-104): what the worker's memory holds of
 * the heaviest frames of each view planned by weight whose frames it keeps in its memory only, as
 * when the browser gives no disk (OPFS) or its quota is used up, that memory shared among them.
 * Past it, the worker would drop the frames waited for before they show. No limit otherwise.
 */
export function bufferAheadLimit(): number {
  const inMemory = [...viewRuntimes.values()].filter(
    (runtime) => runtime.plan.byWeight && runtime.lastPersisted === false,
  );
  let limit = Number.POSITIVE_INFINITY;
  for (const runtime of inMemory) {
    limit = Math.min(
      limit,
      memoryBufferFramesOf(runtime.plan, inMemory.length, limits.memoryBufferBytes),
    );
  }
  return limit;
}

export async function ensureFrameAvailable(imageIndex: number): Promise<boolean> {
  if (lastFrameIndex.value === undefined) return false;

  const target = clampFrameIndex(imageIndex);
  playbackFocus = target;
  const loaded = await Promise.all(
    videoViewNames.value.map((viewName) => loadFrame(getOrCreateRuntime(viewName), target)),
  );

  preloadAround(target);
  return loaded.every((value) => value !== undefined);
}

export function primePlaybackPrefetch(frameIndex: number): void {
  if (lastFrameIndex.value === undefined) return;

  const anchor = clampFrameIndex(frameIndex);
  playbackFocus = anchor;
  preloadAround(anchor);

  // A quarter into the chunk of the frame: 32 frames into a chunk of 128 planned by count.
  for (const viewName of videoViewNames.value) {
    const runtime = getOrCreateRuntime(viewName);
    const { plan } = runtime;
    if (!prefetchTriggerReached(plan, anchor)) continue;
    const nextChunk = plan.chunkOf(anchor) + 1;
    for (let step = 0; step < PLAYBACK_EXTRA_PREFETCH_CHUNKS; step++) {
      void requestChunkAt(runtime, plan, nextChunk + step);
    }
  }
}

/**
 * Ask for the frames from the frame after `frameIndex` to `requiredAheadFrames` frames ahead of it,
 * and wait for them, as the playback buffers.
 *
 * In a view planned by count, it waits for the last of them, as before UI-104: its chunks of 128
 * frames come whole or not at all. In a view planned by weight, whose smaller requests may each
 * fail, it waits for every one of them, so that a frame that does not come stops the playback
 * rather than letting it play on into the same gap at every tick, asking for it again each time.
 *
 * @returns Whether they came, in every view.
 */
export async function waitForReadyAheadFrames(
  frameIndex: number,
  requiredAheadFrames: number,
): Promise<boolean> {
  if (lastFrameIndex.value === undefined || requiredAheadFrames <= 0) return true;

  const anchor = clampFrameIndex(frameIndex);
  const maxAhead = Math.max(0, (lastFrameIndex.value ?? anchor) - anchor);
  const targetAhead = Math.min(requiredAheadFrames, maxAhead);
  if (targetAhead <= 0) return true;

  const targetFrame = anchor + targetAhead;
  primePlaybackPrefetch(anchor);

  const ready = await Promise.all(
    videoViewNames.value.map(async (viewName) => {
      const runtime = getOrCreateRuntime(viewName);
      // Every chunk from the frame shown to the target; in a view planned by weight, through its
      // queue, a request at a time in the order of the frames.
      void requestFrames(runtime, anchor, targetFrame, "playback");
      if (!runtime.plan.byWeight) {
        if (runtime.availableFrames.has(targetFrame)) return true;
        return waitForFrameAvailable(runtime, targetFrame);
      }
      const waits: Promise<boolean>[] = [];
      for (let frame = anchor + 1; frame <= targetFrame; frame++) {
        if (!runtime.availableFrames.has(frame)) waits.push(waitForFrameAvailable(runtime, frame));
      }
      return (await Promise.all(waits)).every(Boolean);
    }),
  );

  return ready.every(Boolean);
}

/**
 * Read and decode one frame of a view into its cache, which keeps the frames used last.
 *
 * Memory policy:
 * - OPFS is the source of truth for long videos.
 * - The cache holds only recently rendered and adjacent frames, to keep the UI snappy, within 96
 *   frames and the weight bound of the view (UI-104).
 */
async function decodeAndCacheFrame(
  runtime: ViewRuntime,
  frameIndex: number,
): Promise<DecodedFrame | undefined> {
  const inMemory = runtime.cache.get(frameIndex);
  if (inMemory) return inMemory;

  const inflight = runtime.decoding.get(frameIndex);
  if (inflight !== undefined) return inflight;

  const token = sessionVersion;
  const decodePromise = (async () => {
    const decodeResponse = await requestWorker({
      type: "decodeFrame",
      frame: decodeContextOf(runtime, frameIndex),
      mimeType: runtime.frameMimeTypes.get(frameIndex),
    });
    if (decodeResponse.type !== "decodeFrame" || decodeResponse.missing !== false) {
      return undefined;
    }
    const { decoded } = decodeResponse;
    // A frame of a record that closed meanwhile.
    if (token !== sessionVersion || !isCurrent(runtime)) {
      releaseDecodedFrame(decoded);
      return undefined;
    }
    noteDecodedFrame(runtime, frameIndex, decoded);
    runtime.cache.set(frameIndex, decoded);
    return decoded;
  })().finally(() => {
    if (runtime.decoding.get(frameIndex) === decodePromise) runtime.decoding.delete(frameIndex);
  });

  runtime.decoding.set(frameIndex, decodePromise);
  return decodePromise;
}

/**
 * Decode a frame ahead of the playback, so that it shows at once. One that fails to decode is
 * decoded again when it shows (`loadFrame`).
 */
function warmDecode(runtime: ViewRuntime, frameIndex: number): void {
  decodeAndCacheFrame(runtime, frameIndex).catch(() => undefined);
}

/**
 * What the worker needs to decode a frame by what its file holds (DATA-64): its row, and the
 * pixel values of its view, which cross to the worker exactly (DATA-66).
 */
function decodeContextOf(runtime: ViewRuntime, frameIndex: number): FrameDecodeContext {
  const source = frameSourceAt(runtime.sources, frameIndex);
  return {
    view: runtime.view,
    frameIndex,
    fileName: source?.fileName ?? imageFileName("", `${runtime.view}_${frameIndex}`),
    recorded: source?.recorded ?? null,
    pixelValues: runtime.pixelValues,
  };
}

function markFrameAvailable(
  runtime: ViewRuntime,
  frameIndex: number,
  mimeType: string,
  persisted: boolean,
): void {
  runtime.frameMimeTypes.set(frameIndex, mimeType);
  runtime.availableFrames.add(frameIndex);
  runtime.lastPersisted = persisted;
  if (persisted) {
    runtime.persistedFrames.add(frameIndex);
  }
  resolveFrameWaiters(runtime, frameIndex, true);
}

/** A frame that the worker no longer holds, as its memory dropped it: it must be fetched again. */
function forgetFrame(runtime: ViewRuntime, frameIndex: number): void {
  runtime.availableFrames.delete(frameIndex);
  runtime.persistedFrames.delete(frameIndex);
  runtime.frameMimeTypes.delete(frameIndex);
  for (const [key, chunk] of runtime.completedChunks) {
    if (chunk.startFrame <= frameIndex && frameIndex < chunk.startFrame + chunk.batchSize) {
      runtime.completedChunks.delete(key);
    }
  }
}

async function fetchAndMarkFrameRange(
  runtime: ViewRuntime,
  { startFrame, batchSize }: FrameChunk,
  token: number,
): Promise<Set<number>> {
  const availableFrames = new Set<number>();
  try {
    const response = await requestWorker({
      type: "fetchChunk",
      viewName: runtime.view,
      startFrame,
      batchSize,
    });
    if (token !== sessionVersion) return availableFrames;
    if (response.type !== "fetchChunk") return availableFrames;

    for (const frame of response.frames) {
      availableFrames.add(frame.frameIndex);
      markFrameAvailable(runtime, frame.frameIndex, frame.mimeType, frame.persisted);
      if (shouldWarmDecode(runtime, frame.frameIndex)) {
        warmDecode(runtime, frame.frameIndex);
      }
    }
  } catch (error) {
    if (token === sessionVersion) {
      console.warn(
        `Failed to fetch frames ${startFrame}-${startFrame + batchSize - 1} for view ${runtime.view}:`,
        error,
      );
    }
  }
  return availableFrames;
}

function holdsOnlyAvailableFrames(runtime: ViewRuntime, chunk: FrameChunk): boolean {
  const end = chunk.startFrame + chunk.batchSize;
  for (let frame = chunk.startFrame; frame < end; frame++) {
    if (!runtime.availableFrames.has(frame)) return false;
  }
  return true;
}

/**
 * Fetch frames of a view, `range`, as one progressive stream, unless a request at the worker asks
 * for them already. `chunk`, the chunk of the plan that holds them, is complete once all its frames
 * came.
 *
 * Flow per frame:
 * network chunk -> OPFS write -> waiter resolve -> optional warm decode.
 */
function fetchRange(
  runtime: ViewRuntime,
  chunk: FrameChunk,
  range: FrameChunk,
  token: number,
): Promise<void> {
  const key = chunkKeyOf(range);
  const inflight = runtime.inflightChunks.get(key);
  if (inflight !== undefined) return inflight.promise;

  const frames = framesOf(range);
  runtime.requestsRunning += 1;
  for (const frame of frames) {
    runtime.fetchingFrames.set(frame, (runtime.fetchingFrames.get(frame) ?? 0) + 1);
  }
  const promise: Promise<void> = (async () => {
    const availableFrames = await fetchAndMarkFrameRange(runtime, range, token);
    if (
      token === sessionVersion &&
      availableFrames.size > 0 &&
      holdsOnlyAvailableFrames(runtime, chunk)
    ) {
      runtime.completedChunks.set(chunkKeyOf(chunk), chunk);
    }
  })().finally(() => {
    runtime.requestsRunning -= 1;
    for (const frame of frames) {
      const count = runtime.fetchingFrames.get(frame) ?? 0;
      if (count > 1) runtime.fetchingFrames.set(frame, count - 1);
      else runtime.fetchingFrames.delete(frame);
    }
    if (runtime.inflightChunks.get(key)?.promise === promise) {
      runtime.inflightChunks.delete(key);
    }
    if (token !== sessionVersion) return;
    // A frame that did not come, and that no other request asks for, is not coming.
    for (const frame of frames) {
      if (!runtime.availableFrames.has(frame) && !runtime.fetchingFrames.has(frame)) {
        resolveFrameWaiters(runtime, frame, false);
      }
    }
    pumpRequests(runtime);
  });

  runtime.inflightChunks.set(key, { range, promise });
  return promise;
}

// ─── Requests ───────────────────────────────────────────────────────────────────

/**
 * Ask for the frames of a view from `first` to `last`: the chunks of its plan that hold them.
 *
 * A view planned by count asks for each of its chunks not complete at once, as before UI-104. A view
 * planned by weight queues the request (`enqueueRequest`): at most `requestsInFlightPerView` of its
 * requests run at once, and each asks, when it starts, for its first frame not asked for yet and
 * the frames next to it, within the chunk of the plan of that moment that holds it, up to those
 * that the worker holds or that a request under way asks for (`rangeToAsk`), so that a view
 * planned again never leaves a frame unasked, nor asks for one twice.
 *
 * @param alone - Ask for the frame `first` alone, as frame 0 is when a record opens.
 */
async function requestFrames(
  runtime: ViewRuntime,
  first: number,
  last: number,
  kind: RequestKind,
  alone = false,
): Promise<void> {
  let sessionToken: number | undefined;
  try {
    sessionToken = await ensureSessionReady();
  } catch (error) {
    console.warn(`Failed to open the video session for view ${runtime.view}:`, error);
  }
  if (sessionToken === undefined || sessionToken !== sessionVersion || !isCurrent(runtime)) {
    // Nothing comes for these frames: what waits for them stops waiting.
    for (let frame = first; frame <= (alone ? first : last); frame++) {
      if (!runtime.availableFrames.has(frame) && !runtime.fetchingFrames.has(frame)) {
        resolveFrameWaiters(runtime, frame, false);
      }
    }
    return;
  }

  if (runtime.plan.byWeight)
    return enqueueRequest(runtime, first, alone ? first : last, kind, alone);
  if (alone) {
    const single = { startFrame: first, batchSize: 1 };
    return fetchRange(runtime, single, single, sessionToken);
  }

  const { plan } = runtime;
  const lastChunk = plan.chunkOf(Math.min(last, plan.totalFrames - 1));
  const asked: Promise<void>[] = [];
  for (let chunkIndex = Math.max(0, plan.chunkOf(first)); chunkIndex <= lastChunk; chunkIndex++) {
    const chunk = plan.rangeOf(chunkIndex);
    if (chunk === undefined || runtime.completedChunks.has(chunkKeyOf(chunk))) continue;
    asked.push(fetchRange(runtime, chunk, chunk, sessionToken));
  }
  await Promise.all(asked);
}

/** Ask for a chunk of a plan of a view (`requestFrames`); nothing outside its chunks. */
function requestChunkAt(
  runtime: ViewRuntime,
  plan: FrameChunkPlan,
  chunkIndex: number,
  kind: RequestKind = "playback",
): Promise<void> {
  const chunk = plan.rangeOf(chunkIndex);
  if (chunk === undefined) return Promise.resolve();
  return requestFrames(runtime, chunk.startFrame, chunk.startFrame + chunk.batchSize - 1, kind);
}

/**
 * Queue a request of a view planned by weight, and start the requests that may start. A request
 * that waits for these frames already serves, and takes this kind when it comes first.
 *
 * @param start - Whether to start the requests that may start now; false from within that start.
 */
function enqueueRequest(
  runtime: ViewRuntime,
  first: number,
  last: number,
  kind: RequestKind,
  alone: boolean,
  start = true,
): Promise<void> {
  const waiting = runtime.queue.find(
    (request) => request.alone === alone && request.first <= first && last <= request.last,
  );
  if (waiting !== undefined) {
    if (REQUEST_KIND_ORDER[kind] < REQUEST_KIND_ORDER[waiting.kind]) waiting.kind = kind;
    return waiting.done;
  }
  let settle: () => void = () => {};
  const done = new Promise<void>((resolve) => {
    settle = resolve;
  });
  runtime.queue.push({ first, last, kind, alone, settle, done });
  if (start) pumpRequests(runtime);
  return done;
}

function isBehindFocus(request: QueuedRequest): boolean {
  return request.last < playbackFocus;
}

function distanceToFocus(request: QueuedRequest): number {
  if (request.first > playbackFocus) return request.first - playbackFocus;
  if (request.last < playbackFocus) return playbackFocus - request.last;
  return 0;
}

/**
 * Whether a queued request starts before another (UI-104): the playback's before the crops', and
 * those before the background download's; then those of the frames from the frame shown on before
 * those of the frames behind it, and the nearest to it first.
 */
function startsBefore(request: QueuedRequest, other: QueuedRequest): boolean {
  const kind = REQUEST_KIND_ORDER[request.kind] - REQUEST_KIND_ORDER[other.kind];
  if (kind !== 0) return kind < 0;
  const behind = Number(isBehindFocus(request)) - Number(isBehindFocus(other));
  if (behind !== 0) return behind < 0;
  return distanceToFocus(request) < distanceToFocus(other);
}

/** Start the queued requests of a view, the first ones first, while fewer than its bound run. */
function pumpRequests(runtime: ViewRuntime): void {
  if (!isCurrent(runtime)) return;
  // One request at least, or the queue would wait for ever.
  const bound = Math.max(1, limits.requestsInFlightPerView);
  while (runtime.requestsRunning < bound && runtime.queue.length > 0) {
    let next = 0;
    for (let at = 1; at < runtime.queue.length; at++) {
      if (startsBefore(runtime.queue[at], runtime.queue[next])) next = at;
    }
    const [request] = runtime.queue.splice(next, 1);
    startRequest(runtime, request);
  }
}

/** Whether a frame of a view is neither held by the worker nor asked for by a request under way. */
function needsAsking(runtime: ViewRuntime, frameIndex: number): boolean {
  return !runtime.availableFrames.has(frameIndex) && !runtime.fetchingFrames.has(frameIndex);
}

function firstFrameToAsk(runtime: ViewRuntime, first: number, last: number): number | undefined {
  const end = Math.min(last, getTotalFrames() - 1);
  for (let frame = Math.max(0, first); frame <= end; frame++) {
    if (needsAsking(runtime, frame)) return frame;
  }
  return undefined;
}

/**
 * The frames of a chunk to ask for, around a frame of it that needs asking: those next to it that
 * need asking too, up to the frames that the worker holds or that a request under way asks for, so
 * that no frame is asked for twice.
 */
function rangeToAsk(runtime: ViewRuntime, chunk: FrameChunk, frame: number): FrameChunk {
  const end = chunk.startFrame + chunk.batchSize;
  let first = frame;
  while (first > chunk.startFrame && needsAsking(runtime, first - 1)) first -= 1;
  let last = frame;
  while (last + 1 < end && needsAsking(runtime, last + 1)) last += 1;
  return { startFrame: first, batchSize: last - first + 1 };
}

/**
 * Start a queued request: it asks for the frames around its first frame that needs asking, within
 * the chunk of the current plan that holds it (`rangeToAsk`), and its frames past them wait for
 * their turn again.
 */
function startRequest(runtime: ViewRuntime, request: QueuedRequest): void {
  const token = sessionVersion;
  const frame = firstFrameToAsk(runtime, request.first, request.last);
  if (frame === undefined) {
    request.settle();
    return;
  }
  if (request.alone) {
    const single = { startFrame: frame, batchSize: 1 };
    void fetchRange(runtime, single, single, token).then(request.settle);
    return;
  }
  const { plan } = runtime;
  const chunk = plan.rangeOf(plan.chunkOf(frame));
  if (chunk === undefined) {
    request.settle();
    return;
  }
  const range = rangeToAsk(runtime, chunk, frame);
  const end = range.startFrame + range.batchSize;
  const rest =
    request.last >= end
      ? enqueueRequest(runtime, end, request.last, request.kind, false, false)
      : Promise.resolve();
  void Promise.all([fetchRange(runtime, chunk, range, token), rest]).then(request.settle);
}

/**
 * Ensure one frame of a view is ready for rendering.
 *
 * Lookup order:
 * 1) its cache (fastest)
 * 2) the worker: OPFS (disk), or its memory
 * 3) network chunk stream (then OPFS)
 */
async function ensureFrameReady(
  runtime: ViewRuntime,
  frameIndex: number,
): Promise<DecodedFrame | undefined> {
  const inMemory = runtime.cache.get(frameIndex);
  if (inMemory) return inMemory;

  if (runtime.availableFrames.has(frameIndex)) {
    const availableFrame = await decodeAndCacheFrame(runtime, frameIndex);
    if (availableFrame) {
      return availableFrame;
    }
    forgetFrame(runtime, frameIndex);
  }

  void requestFrames(runtime, frameIndex, frameIndex, "playback");

  const available = await waitForFrameAvailable(runtime, frameIndex);
  if (!available) return undefined;

  const loaded = await decodeAndCacheFrame(runtime, frameIndex);
  if (loaded) {
    return loaded;
  }

  forgetFrame(runtime, frameIndex);
  return undefined;
}

/**
 * `ensureFrameReady`, for a frame to show: one that fails to decode, or whose record closes
 * meanwhile, does not load, as one that does not come.
 */
async function loadFrame(
  runtime: ViewRuntime,
  frameIndex: number,
): Promise<DecodedFrame | undefined> {
  const token = sessionVersion;
  try {
    return await ensureFrameReady(runtime, frameIndex);
  } catch (error) {
    if (token === sessionVersion) {
      console.warn(`Failed to load frame ${frameIndex} of view ${runtime.view}:`, error);
    }
    return undefined;
  }
}

/**
 * Ask for the chunks of each view around a frame, and decode the frames around it that the worker
 * holds: from 2 frames before it to 8 after it, or the nearest frames after it that the view's
 * weight bound holds (`warmDecodeWindowAt`), so that the decodes ahead never evict the next frames
 * to show (UI-104).
 */
function preloadAround(frameIndex: number): void {
  const total = getTotalFrames();
  if (total <= 0) return;

  for (const viewName of videoViewNames.value) {
    const runtime = getOrCreateRuntime(viewName);
    const { plan } = runtime;
    const anchorChunk = plan.chunkOf(frameIndex);

    for (let offset = 0; offset <= PREFETCH_CHUNKS_AHEAD; offset++) {
      void requestChunkAt(runtime, plan, anchorChunk + offset);
    }
    for (let offset = 1; offset <= PREFETCH_CHUNKS_BEHIND; offset++) {
      void requestChunkAt(runtime, plan, anchorChunk - offset);
    }

    const warm = warmDecodeWindowAt(runtime, frameIndex);
    for (let idx = warm.first; idx <= warm.last; idx++) {
      if (runtime.availableFrames.has(idx)) {
        warmDecode(runtime, idx);
      }
    }
  }
}

/**
 * Download the frames of a view in the background, from frame 0, chunk by chunk of its plan: every
 * chunk of a view planned by count, as before; the first `backgroundBytesPerView` of a view planned
 * by weight, its requests after all others (UI-104). The plan is read again at each chunk.
 */
function startBackgroundDownload(runtime: ViewRuntime, token = sessionVersion): void {
  if (runtime.backgroundDownload !== null) return;

  const run = (async () => {
    let walkedFrames = 0;
    for (;;) {
      if (token !== sessionVersion) return;
      const chunk = nextBackgroundChunk(runtime.plan, walkedFrames, limits.backgroundBytesPerView);
      if (chunk === undefined) return;
      await requestFrames(
        runtime,
        chunk.startFrame,
        chunk.startFrame + chunk.batchSize - 1,
        "background",
      );
      walkedFrames = chunk.startFrame + chunk.batchSize;
    }
  })().finally(() => {
    if (runtime.backgroundDownload === run) runtime.backgroundDownload = null;
  });

  runtime.backgroundDownload = run;
}

function canBackgroundDownload(runtime: ViewRuntime): boolean {
  // Background full-download only makes sense when frames persist on disk.
  // In memory-only fallback mode, this creates churn and evicts hot frames.
  return runtime.persistedFrames.size > 0;
}

async function ensureSessionReady(datasetId?: string): Promise<number | undefined> {
  const ids = getSessionIdentifiers(datasetId);
  if (!ids) return undefined;

  const sessionKey = `${ids.datasetId}:${ids.itemId}`;
  if (activeSessionKey === sessionKey) {
    return sessionVersion;
  }

  activeSessionKey = sessionKey;
  const token = sessionVersion;
  let response: FrameWorkerSuccessResponse;
  try {
    response = await requestWorker({
      type: "initSession",
      datasetId: ids.datasetId,
      itemId: ids.itemId,
      sessionToken: token,
    });
  } catch (error) {
    if (token === sessionVersion) {
      activeSessionKey = "";
    }
    throw error;
  }
  if (response.type !== "initSession") {
    if (token === sessionVersion) {
      activeSessionKey = "";
    }
    return undefined;
  }

  if (token !== sessionVersion) return undefined;

  for (const viewName of videoViewNames.value) {
    getOrCreateRuntime(viewName);
  }

  return token;
}

/** Let the frames of a view go: its requests and its waiters end, and its cache closes its bitmaps. */
function releaseRuntime(runtime: ViewRuntime): void {
  for (const request of runtime.queue.splice(0)) request.settle();
  for (const waiters of runtime.waiters.values()) {
    for (const resolve of waiters) resolve(false);
  }
  runtime.waiters.clear();
  runtime.decoding.clear();
  runtime.shown = [];
  runtime.cache.clear();
}

function resetFrameRuntime(): void {
  rejectPendingWorkerRequests(new Error("Video frame session was reset."));
  retireFrameWorker();
  sessionVersion += 1;
  activeSessionKey = "";

  for (const runtime of viewRuntimes.values()) releaseRuntime(runtime);
  viewRuntimes.clear();
  imagesPerView.value = {};
  releaseFrameCrops();
}

// ─── Frames shown ───────────────────────────────────────────────────────────────

/**
 * Show on the canvas the frames that the views decoded for one index: through the store of value
 * images (`showVideoFrames`), which opens a view's range on the frames shown only (UI-97) and paints
 * a value frame, then in `imagesPerView`, once. A value frame, and the blank of a frame that cannot
 * show, replace the frames of their view; an ordinary frame shows over the ordinary frame before it,
 * as before. The frames that `imagesPerView` holds are pinned in their view's cache, so that no
 * bound evicts them, nor closes their bitmaps, while the canvas draws them (UI-104). A view whose
 * frame did not load keeps the frame that it shows.
 */
function showFrames(
  runtimes: readonly ViewRuntime[],
  frameIndex: number,
  decoded: ReadonlyArray<DecodedFrame | undefined>,
): void {
  const frames: VideoViewFrame[] = [];
  const shownRuntimes: ViewRuntime[] = [];
  runtimes.forEach((runtime, at) => {
    const frame = decoded[at];
    if (frame === undefined || isShowing(runtime, frameIndex, frame)) return;
    frames.push({
      view: runtime.view,
      frameIndex,
      recorded: frameSourceAt(runtime.sources, frameIndex)?.recorded ?? null,
      decoded: frame,
    });
    shownRuntimes.push(runtime);
  });
  if (frames.length === 0) return;

  const images = showVideoFrames(frames);
  const changed: Array<[string, LoadedImage[]]> = [];
  frames.forEach((frame, at) => {
    const loaded = images[frame.view];
    if (loaded === undefined) return;
    const runtime = shownRuntimes[at];
    const previous = runtime.shown;
    const last = previous[previous.length - 1];
    const lastImage = currentImageOf(frame.view);
    // Keep only current + previous ordinary frames for transition rendering.
    const overLast =
      frame.decoded.kind === "ordinary" &&
      last?.decoded.kind === "ordinary" &&
      last.frameIndex !== frameIndex &&
      lastImage?.id === frameImageId(frame.view, last.frameIndex);
    const entry: ShownEntry = { frameIndex, decoded: frame.decoded };
    const shown = overLast ? [last, entry] : [entry];
    for (const { frameIndex: held } of shown) runtime.cache.pin(held);
    for (const { frameIndex: left } of previous) runtime.cache.unpin(left);
    runtime.shown = shown;
    changed.push([frame.view, overLast && lastImage ? [lastImage, loaded] : [loaded]]);
  });
  if (changed.length === 0) return;
  imagesPerView.update((state) => ({ ...state, ...Object.fromEntries(changed) }));
}

/** The id of the image of a frame of a view in `imagesPerView`. */
function frameImageId(view: string, frameIndex: number): string {
  return `${view}_${frameIndex}`;
}

/** The image that `imagesPerView` shows last for a view. */
function currentImageOf(view: string): LoadedImage | undefined {
  const images = imagesPerView.value[view] ?? [];
  return images[images.length - 1];
}

/** Whether a view shows this decoded frame already. */
function isShowing(runtime: ViewRuntime, frameIndex: number, decoded: DecodedFrame): boolean {
  const last = runtime.shown[runtime.shown.length - 1];
  return (
    last?.frameIndex === frameIndex &&
    last.decoded === decoded &&
    currentImageOf(runtime.view)?.id === frameImageId(runtime.view, frameIndex)
  );
}

export const splitTrackInTwo = (track2split: Tracklet, prev: number, next: number): Annotation => {
  const rightTrackOrig = structuredClone(track2split);
  const { ui, ...noUIfieldsTrack } = rightTrackOrig;
  const rightTrack = new Tracklet(noUIfieldsTrack);
  rightTrack.id = nanoid(10);
  rightTrack.data.start_frame = next;
  rightTrack.ui = ui;
  //note: get object links from original object, as structuredClone lose class specifics
  rightTrack.ui.childs = track2split.ui.childs.filter((ann) => ann.ui.frame_index >= next);
  rightTrack.ui.childs.forEach((ann) => {
    ann.data.tracklet_id = rightTrack.id;
  });
  rightTrack.ui.top_entities = track2split.ui.top_entities;
  //track2split become left track
  track2split.data.end_frame = prev;
  track2split.ui.childs = track2split.ui.childs.filter((ann) => ann.ui.frame_index <= prev);
  track2split.ui.childs.forEach((ann) => {
    ann.data.tracklet_id = track2split.id;
  });

  applyPixanoSourceFields(track2split);
  saveTo("update", track2split);
  applyPixanoSourceFields(rightTrack);
  saveTo("add", rightTrack);
  // The moved keyframes now belong to the new track. Save that: on load, annotations are
  // attached to the track their saved tracklet_id names.
  for (const ann of rightTrack.ui.childs) {
    saveTo("update", ann);
  }
  return rightTrack;
};

/**
 * Entry point called when video item context changes: a record of a video opens.
 * It tears down all in-flight network/decode tasks and the frames of the record before, retires its
 * worker, and plans the frames of each view of this one by what their rows tell (UI-104).
 *
 * Call it once `currentItemId`, `videoViewNames` and `lastFrameIndex` hold the record.
 */
export const setBufferSpecs = (spec: VideoFramesSpec): void => {
  resetFrameRuntime();

  limits = limitsOf(spec.limits);
  frameCrops = frameCropCacheOf(limits.cropBytes);
  framesDatasetId = spec.datasetId;
  framesPixelValues = spec.pixelValues ?? null;
  playbackFocus = 0;
  const viewNames = videoViewNames.value;
  const seen: Record<string, ViewFramesSeenOfView> = {};
  for (const viewName of viewNames) {
    const runtime = createRuntime(
      viewName,
      spec.views[viewName] ?? [],
      pixelValuesOfView(framesPixelValues, viewName),
    );
    viewRuntimes.set(viewName, runtime);
    seen[viewName] = framesSeenOf(runtime);
  }
  viewFramesSeen.value = seen;

  const notices: ValueImageNotice[] = viewNames.flatMap((view) => {
    const text = pixelValuesErrorOfView(framesPixelValues, view);
    return text === null ? [] : [{ view, text }];
  });
  startVideoFrames(
    spec.datasetId,
    viewNames.map((view) => ({
      view,
      largestRecorded: largestRecordedSizeOf(spec.views[view] ?? []),
      declared: pixelValuesOfView(framesPixelValues, view),
    })),
    notices,
  );
};

/**
 * The video workspace closes, or shows a record with no frames: the frames of the video go. Its
 * requests, decodes and waits end, each view's decoded frames are let go (the bitmaps closed),
 * its worker removes the frames that it kept on disk and stops, and the canvas and the store of
 * value images show no frame. The ranges on which views opened stay until the Workspace closes
 * (UI-98, `resetValueImages`).
 */
export function endVideoFrames(): void {
  resetFrameRuntime();
  framesDatasetId = undefined;
  framesPixelValues = null;
  viewFramesSeen.value = {};
  clearRecordImages();
}

/**
 * Load first renderable frame for every view, then continue full download in background.
 * A frame that the app cannot show loads too: its view shows it blank, with a notice (UI-103).
 * The crops of frames asked for meanwhile wait for it (`frameCropOf`), so that their requests and
 * their decodes come after the playhead's, and a crop of a first frame comes from its view.
 */
export function loadInitialFrames(datasetId: string): Promise<void> {
  const loading = loadFirstFrames(datasetId);
  // Settled whether the first frames come or not: the caller reports what fails.
  firstFramesLoad = loading.catch((): void => undefined);
  return loading;
}

async function loadFirstFrames(datasetId: string): Promise<void> {
  const totalFrames = getTotalFrames();
  const viewNames = videoViewNames.value;
  if (totalFrames <= 0 || viewNames.length === 0) {
    throw new Error("No video frames available.");
  }

  const sessionToken = await ensureSessionReady(datasetId);
  if (sessionToken === undefined) {
    throw new Error("Video session could not be initialized.");
  }

  playbackFocus = 0;
  const runtimes = viewNames.map(getOrCreateRuntime);
  // Held while it loads: no decode of another frame evicts it before it shows.
  for (const runtime of runtimes) runtime.cache.pin(0);
  const firstFrames = await Promise.all(
    runtimes.map(async (runtime) => {
      await requestFrames(runtime, 0, 0, "playback", true);
      let first = await loadFrame(runtime, 0);
      if (!first) {
        await requestFrames(runtime, 0, 0, "playback");
        first = await loadFrame(runtime, 0);
      }
      return first;
    }),
  );

  if (sessionToken !== sessionVersion) return;
  showFrames(runtimes, 0, firstFrames);
  for (const runtime of runtimes) runtime.cache.unpin(0);
  if (!firstFrames.every((first) => first !== undefined)) {
    throw new Error("Failed to load the first frame for one or more video views.");
  }

  for (const runtime of runtimes) {
    if (canBackgroundDownload(runtime)) {
      startBackgroundDownload(runtime, sessionToken);
    }
  }

  preloadAround(0);
}

async function updateViewInternal(imageIndex: number): Promise<boolean> {
  if (lastFrameIndex.value === undefined) return false;

  const target = clampFrameIndex(imageIndex);
  const token = sessionVersion;
  const update = ++viewUpdates;
  playbackFocus = target;
  const runtimes = videoViewNames.value.map(getOrCreateRuntime);
  // Held while it loads: no decode of another frame evicts it before it shows.
  for (const runtime of runtimes) runtime.cache.pin(target);
  const loadedFrames = await Promise.all(runtimes.map((runtime) => loadFrame(runtime, target)));
  if (token !== sessionVersion) return false;

  // A later update shows its own frames: these would show over them.
  if (update === viewUpdates) showFrames(runtimes, target, loadedFrames);
  for (const runtime of runtimes) runtime.cache.unpin(target);

  preloadAround(target);
  return loadedFrames.every((loaded) => loaded !== undefined);
}

export async function updateViewAndWait(imageIndex: number): Promise<boolean> {
  return updateViewInternal(imageIndex);
}

export const updateView = (imageIndex: number): void => {
  void updateViewInternal(imageIndex);
};

// ─── The crops of frames ────────────────────────────────────────────────────────

/**
 * The crop of a shape on a frame of a view that the inspector, an entity card or the relink menu
 * asks for (UI-93), whichever frame the video shows.
 */
export interface FrameCropRequest {
  /** The logical name of the view. */
  readonly view: string;
  /** The index of the frame in the video. */
  readonly frameIndex: number;
  /** The id of the frame's row: a frame of another record at that index has no crop here. */
  readonly frameId: string;
  /** The rectangle of the shape, as its annotation holds it. */
  readonly region: ShapeRegion;
  /** How the crop fits on the screen. */
  readonly fit: FrameCropFit;
  /** The pixels of the device of the screen per CSS pixel. */
  readonly pixelRatio: number;
}

/**
 * The crop of a shape on a value frame, ready to paint on the range and the palette of its view
 * (`frameDisplayOf`) and to draw (`ImageCrop`).
 */
export interface ValueFrameCrop {
  readonly kind: "value";
  /**
   * The numbers of the frame under the pixels of the crop's canvas, exact (`sampleValueArea`), as a
   * value image that keeps the statistics, the pixel values and the notices of the whole frame:
   * painted, it shows what the frame would show there.
   */
  readonly shown: ShownValueImage;
  /** Where the crop lies, in the pixels of these numbers. */
  readonly crop: BoundingBox;
  /** The size of the crop on the screen, in CSS pixels. */
  readonly size: Size2D;
}

/** The crop of a shape on an ordinary frame, ready to draw (`ImageCrop`). */
export interface OrdinaryFrameCrop {
  readonly kind: "ordinary";
  /**
   * The pixels of the frame under the crop, at the scale of its canvas and no finer, as a bitmap
   * of their own (`imageAreaCutOf`), closed once the crop leaves the cache of the crops.
   */
  readonly image: OrdinaryViewImage;
  /** Where the crop lies, in the pixels of that bitmap. */
  readonly crop: BoundingBox;
  /** The size of the crop on the screen, in CSS pixels. */
  readonly size: Size2D;
}

/**
 * The crop of a shape on a frame (UI-93), which keeps of its frame only what it shows, so that the
 * frame itself can go.
 */
export type FrameCrop = ValueFrameCrop | OrdinaryFrameCrop;

/** A crop asked for, and what gives it to those who asked. */
interface FrameCropAsk {
  readonly key: string;
  readonly request: FrameCropRequest;
  readonly resolve: (crop: FrameCrop | null) => void;
}

/** The crops of a frame that its view does not keep decoded, which one decode of it serves. */
interface FrameCropJob {
  readonly runtime: ViewRuntime;
  readonly frameIndex: number;
  /** The session of the record whose frame it decodes. */
  readonly token: number;
  /** The crops asked for: those asked for before it is done are served by its decode. */
  readonly asks: FrameCropAsk[];
}

/** What a crop of a frame weighs in the cache of the crops: the bytes that it keeps. */
function frameCropWeightOf(crop: FrameCrop | null): number {
  if (crop === null) return 0;
  return crop.kind === "value"
    ? crop.shown.image.data.byteLength
    : crop.image.width * crop.image.height * RGBA_CHANNELS;
}

/** Let a crop of a frame go: the bitmap of an ordinary frame's crop is closed. */
function releaseFrameCrop(crop: FrameCrop | null): void {
  if (crop?.kind !== "ordinary") return;
  const { element } = crop.image;
  if ("close" in element) element.close();
}

/** The cache of the crops of frames, bounded by their number and by their weight. */
function frameCropCacheOf(maxWeight: number): WeightedLRUCache<string, FrameCrop | null> {
  return new WeightedLRUCache<string, FrameCrop | null>({
    maxEntries: FRAME_CROPS_MAX_ENTRIES,
    maxWeight,
    weightOf: frameCropWeightOf,
    onEvict: (_key, crop) => releaseFrameCrop(crop),
  });
}

/** The key of a crop of a frame: the frame, the shape, how the crop fits, and the screen. */
function frameCropKeyOf({
  view,
  frameIndex,
  frameId,
  region,
  fit,
  pixelRatio,
}: FrameCropRequest): string {
  const { x, y, width, height } = region.box;
  const fitted =
    fit.area === "shape"
      ? [fit.area, fit.side]
      : [fit.area, fit.limits.minSide, fit.limits.maxWidth, fit.limits.maxHeight];
  return JSON.stringify([
    view,
    frameIndex,
    frameId,
    x,
    y,
    width,
    height,
    region.normalized,
    ...fitted,
    pixelRatio,
  ]);
}

/** The key of the crop job of a frame of a view. */
function frameCropJobKeyOf(view: string, frameIndex: number): string {
  return JSON.stringify([view, frameIndex]);
}

/** The crops of the record shown go: those asked for and not made get none. */
function releaseFrameCrops(): void {
  for (const job of frameCropJobs.values()) {
    for (const ask of job.asks) ask.resolve(null);
  }
  frameCropJobs.clear();
  pendingFrameCrops.clear();
  frameCropQueue = Promise.resolve();
  frameCropAsks.clear();
  firstFramesLoad = Promise.resolve();
  frameCrops.clear();
}

/**
 * The crop of a shape on a decoded frame, laid out by the size of the frame's file (DATA-64,
 * `frameCropLayoutOf`) and kept at the scale of its canvas: the numbers of a value frame under it,
 * exact, or the pixels of an ordinary frame under it, as a bitmap of their own.
 *
 * @returns Null for a frame that cannot show (UI-103), and for a shape that has no crop in it.
 * @throws When the browser cannot cut the bitmap of an ordinary frame.
 */
async function cropOfDecodedFrame(
  decoded: DecodedFrame,
  request: FrameCropRequest,
): Promise<FrameCrop | null> {
  if (decoded.kind === "unshowable") return null;
  const source = decoded.kind === "value" ? decoded.shown.image : decoded.bitmap;
  const size = { width: source.width, height: source.height };
  const layout = frameCropLayoutOf(request.region, size, request.fit);
  if (layout === null) return null;
  const target = cropCanvasSizeOf(layout.size, request.pixelRatio);
  if (decoded.kind === "value") {
    const sample = sampleValueArea(decoded.shown.image, layout.crop, target);
    if (sample === null) return null;
    return {
      kind: "value",
      shown: { ...decoded.shown, image: sample.image },
      crop: sample.crop,
      size: layout.size,
    };
  }
  const cut = imageAreaCutOf(layout.crop, size, target);
  if (cut === null) return null;
  const bitmap = await createImageBitmap(
    decoded.bitmap,
    cut.source.x,
    cut.source.y,
    cut.source.width,
    cut.source.height,
    { resizeWidth: cut.size.width, resizeHeight: cut.size.height, resizeQuality: "high" },
  );
  return {
    kind: "ordinary",
    image: {
      kind: "ordinary",
      view: request.view,
      element: bitmap,
      width: cut.size.width,
      height: cut.size.height,
    },
    crop: cut.crop,
    size: layout.size,
  };
}

/**
 * Keep a crop made for the record shown, and give it to those who asked, a crop of nothing too:
 * its frame would give no other. One made for a record that closed meanwhile is let go, and those
 * who asked get none.
 */
function keepFrameCrop(ask: FrameCropAsk, crop: FrameCrop | null, token: number): void {
  if (token !== sessionVersion) {
    releaseFrameCrop(crop);
    ask.resolve(null);
    return;
  }
  frameCrops.set(ask.key, crop);
  ask.resolve(crop);
}

/** Make a crop of a frame that its view keeps decoded, pinned there while it is copied. */
async function cropFromViewCache(runtime: ViewRuntime, ask: FrameCropAsk): Promise<void> {
  const { frameIndex } = ask.request;
  const token = sessionVersion;
  const decoded = runtime.cache.peek(frameIndex);
  if (decoded === undefined) {
    queueFrameCrop(runtime, ask);
    return;
  }
  runtime.cache.pin(frameIndex);
  try {
    keepFrameCrop(ask, await cropOfDecodedFrame(decoded, ask.request), token);
  } catch (error) {
    if (token === sessionVersion) console.warn(`Failed to crop frame ${frameIndex}:`, error);
    ask.resolve(null);
  } finally {
    runtime.cache.unpin(frameIndex);
  }
}

/** Ask for a crop of a frame that its view does not keep decoded: through the frame's crop job. */
function queueFrameCrop(runtime: ViewRuntime, ask: FrameCropAsk): void {
  const { frameIndex } = ask.request;
  const jobKey = frameCropJobKeyOf(runtime.view, frameIndex);
  const job = frameCropJobs.get(jobKey);
  if (job !== undefined && job.runtime === runtime && job.token === sessionVersion) {
    job.asks.push(ask);
    return;
  }
  const created: FrameCropJob = { runtime, frameIndex, token: sessionVersion, asks: [ask] };
  frameCropJobs.set(jobKey, created);
  // Its frame is asked for after those of the crops of its view asked for before it, not after
  // their frames come; it is decoded in turn, once asked for.
  const asked = (frameCropAsks.get(runtime.view) ?? Promise.resolve())
    .then(() => askFrameOfCropJob(created))
    .catch((): void => undefined);
  frameCropAsks.set(runtime.view, asked);
  frameCropQueue = frameCropQueue.then(() => asked).then(() => runFrameCropJob(jobKey, created));
}

/**
 * Ask for the frame of a crop job once the first frames of the record have loaded and the
 * playback's decodes under way are done, unless its view keeps it decoded, the worker holds it, or
 * a request under way asks for it: alone, after the playback's requests and before the background
 * download's (UI-104). Settled when that request ends, so that the crops add one request at a time
 * to those of each view.
 */
async function askFrameOfCropJob({ runtime, frameIndex, token }: FrameCropJob): Promise<void> {
  await firstFramesLoad;
  if (token !== sessionVersion || !isCurrent(runtime)) return;
  await Promise.allSettled(decodesUnderWay());
  if (token !== sessionVersion || !isCurrent(runtime)) return;
  if (runtime.cache.has(frameIndex) || !needsAsking(runtime, frameIndex)) return;
  await requestFrames(runtime, frameIndex, frameIndex, "crop", true);
}

/** The decodes of frames under way, those of the playback: the crops wait for them. */
function decodesUnderWay(): Array<Promise<DecodedFrame | undefined>> {
  return [...viewRuntimes.values()].flatMap((runtime) => [...runtime.decoding.values()]);
}

/**
 * Decode a frame of a view for its crops alone, outside the view's cache: asked for alone, through
 * the view's queue after the playback's requests (UI-104), when the worker does not hold it and no
 * request asks for it any more, as when the worker's memory dropped it meanwhile.
 *
 * @returns The frame decoded, or undefined when it does not come or decode, or its record closes.
 */
async function decodeFrameForCrops(
  runtime: ViewRuntime,
  frameIndex: number,
  token: number,
): Promise<DecodedFrame | undefined> {
  for (let attempt = 0; attempt < FRAME_CROP_DECODE_ATTEMPTS; attempt++) {
    if (needsAsking(runtime, frameIndex)) {
      await requestFrames(runtime, frameIndex, frameIndex, "crop", true);
    }
    if (token !== sessionVersion || !isCurrent(runtime)) return undefined;
    if (!runtime.availableFrames.has(frameIndex)) {
      // Nothing asks for it any more: it is not coming.
      if (!runtime.fetchingFrames.has(frameIndex)) return undefined;
      const available = await waitForFrameAvailable(runtime, frameIndex);
      if (!available || token !== sessionVersion || !isCurrent(runtime)) return undefined;
    }
    const response = await requestWorker({
      type: "decodeFrame",
      frame: decodeContextOf(runtime, frameIndex),
      mimeType: runtime.frameMimeTypes.get(frameIndex),
    });
    if (response.type !== "decodeFrame") return undefined;
    if (response.missing === false) {
      const { decoded } = response;
      if (token !== sessionVersion || !isCurrent(runtime)) {
        releaseDecodedFrame(decoded);
        return undefined;
      }
      noteDecodedFrame(runtime, frameIndex, decoded);
      return decoded;
    }
    // The worker's memory dropped it: fetch it again.
    forgetFrame(runtime, frameIndex);
  }
  return undefined;
}

/**
 * Make the crops of a frame that its view does not keep decoded, once the first frames of the
 * record have loaded and the decodes of the playback under way are done: from the frame that its
 * view decoded meanwhile, else from the frame decoded once for all of them, which is let go after,
 * and never enters the view's cache.
 */
async function runFrameCropJob(jobKey: string, job: FrameCropJob): Promise<void> {
  const { runtime, frameIndex, token } = job;
  let decoded: DecodedFrame | undefined;
  let fromView = false;
  let served = 0;
  try {
    if (token !== sessionVersion || !isCurrent(runtime)) return;
    await firstFramesLoad;
    if (token !== sessionVersion || !isCurrent(runtime)) return;
    await Promise.allSettled(decodesUnderWay());
    if (token !== sessionVersion || !isCurrent(runtime)) return;
    decoded = runtime.cache.peek(frameIndex);
    if (decoded !== undefined) {
      runtime.cache.pin(frameIndex);
      fromView = true;
    } else {
      decoded = await decodeFrameForCrops(runtime, frameIndex, token);
    }
    if (decoded === undefined) return;
    // The crops asked for while one is made are served by the same frame.
    for (; served < job.asks.length; served++) {
      const ask = job.asks[served];
      try {
        keepFrameCrop(ask, await cropOfDecodedFrame(decoded, ask.request), token);
      } catch (error) {
        if (token === sessionVersion) console.warn(`Failed to crop frame ${frameIndex}:`, error);
        ask.resolve(null);
      }
    }
  } catch (error) {
    if (token === sessionVersion) {
      console.warn(
        `Failed to decode frame ${frameIndex} of view ${runtime.view} for its crops:`,
        error,
      );
    }
  } finally {
    if (frameCropJobs.get(jobKey) === job) frameCropJobs.delete(jobKey);
    for (const ask of job.asks.slice(served)) ask.resolve(null);
    if (fromView) runtime.cache.unpin(frameIndex);
    else if (decoded !== undefined) releaseDecodedFrame(decoded);
  }
}

/**
 * The crop of a shape on a frame of a view (UI-93), whichever frame the video shows: from the
 * frame that the view keeps decoded, pinned while it is copied; else from the frame decoded for its
 * crops alone, a frame at a time, each after the first frames of the record and the decodes of the
 * playback under way, and never kept by its view. A frame that nothing holds or asks for is asked
 * for alone, after the playback's requests and before the background download's: one request at a
 * time for the crops of each view, whatever the frames of the crops before it wait for. A value
 * frame gives the numbers under the pixels of the crop's canvas, exact; an ordinary frame its
 * pixels there, at that scale.
 *
 * The crops are kept, by frame, shape, fit and screen, up to `cropBytes` (32 MiB) and 1024 of them:
 * one asked for again comes from them, and one asked for while it is made comes with it.
 *
 * @returns The crop; null for a frame that cannot show (UI-103) or a shape that has no crop in its
 *   frame, kept as such; null for a frame that is not the record's (`frameId`), or that does not
 *   come or decode, which is asked for again the next time.
 */
export function frameCropOf(request: FrameCropRequest): Promise<FrameCrop | null> {
  const runtime = viewRuntimes.get(request.view);
  if (
    runtime === undefined ||
    frameSourceAt(runtime.sources, request.frameIndex)?.id !== request.frameId
  ) {
    return Promise.resolve(null);
  }
  const key = frameCropKeyOf(request);
  const kept = frameCrops.get(key);
  if (kept !== undefined) return Promise.resolve(kept);
  const pending = pendingFrameCrops.get(key);
  if (pending !== undefined) return pending;
  const asked = new Promise<FrameCrop | null>((resolve) => {
    const ask: FrameCropAsk = { key, request, resolve };
    if (runtime.cache.has(request.frameIndex)) void cropFromViewCache(runtime, ask);
    else queueFrameCrop(runtime, ask);
  });
  pendingFrameCrops.set(key, asked);
  void asked.then(() => {
    if (pendingFrameCrops.get(key) === asked) pendingFrameCrops.delete(key);
  });
  return asked;
}

// ─── For the tests ──────────────────────────────────────────────────────────────

/** What a view of the video shown keeps decoded (UI-104). */
export interface DecodedFramesOfView {
  /** The frames, in the order of their indexes. */
  readonly frames: readonly number[];
  /** The weight of their numbers, those of the frames pinned included. */
  readonly weight: number;
  /** The frames pinned, which no bound evicts: those shown, and those loading to show. */
  readonly pinned: readonly number[];
  /** The weight of the numbers of the frames pinned. */
  readonly pinnedWeight: number;
}

/**
 * What a view of the video shown keeps decoded, for the tests of its bounds (UI-104), or undefined
 * for a view that it does not show.
 */
export function decodedFramesOf(view: string): DecodedFramesOfView | undefined {
  const runtime = viewRuntimes.get(view);
  if (runtime === undefined) return undefined;
  const frames: number[] = [];
  const pinned: number[] = [];
  let pinnedWeight = 0;
  for (let frame = 0; frame < getTotalFrames(); frame++) {
    const decoded = runtime.cache.peek(frame);
    if (decoded !== undefined) frames.push(frame);
    if (runtime.cache.isPinned(frame)) {
      pinned.push(frame);
      if (decoded !== undefined) pinnedWeight += decodedWeightOf(decoded);
    }
  }
  return { frames, weight: runtime.cache.weight, pinned, pinnedWeight };
}

/** What the cache of the crops of frames keeps (UI-93): its crops, and their weight. */
export interface FrameCropsKept {
  readonly count: number;
  readonly weight: number;
}

/** What the cache of the crops of frames keeps, for the tests of its bound. */
export function frameCropsKept(): FrameCropsKept {
  return { count: frameCrops.size, weight: frameCrops.weight };
}
