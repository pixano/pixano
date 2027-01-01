/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * What the frames of a view of a video weigh before they are read, and the requests that ask for
 * them by that weight (UI-104), with no store.
 *
 * A frame weighs the bytes of its numbers, its pixels times the bytes of a number, when it may be a
 * value image (DATA-59), and nothing when it is an ordinary image, such as a JPEG. Before its file
 * is read, the app knows its row alone: the format and the size that it records, 0 × 0 for none,
 * and the type that its view declares, if any (DATA-62). It learns the rest from the frames of the
 * view that it decodes (`noteFrameSeen`), each read by what its file holds, whatever its row says
 * (DATA-64). A view whose frames all weigh nothing, a video of JPEG or 8-bit PNG frames, is asked
 * for, kept and downloaded by the number of its frames alone, as before UI-104.
 */

import {
  FRAMES_PINNED_WHILE_STEPPING,
  NETWORK_BATCH_SIZE,
  PLAYBACK_PREFETCH_TRIGGER_FRACTION,
  SMALLEST_FRAME_SIDE,
  UNKNOWN_FRAME_PIXELS,
  VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_MEMORY_BUFFER_BYTES,
  VALUE_FRAMES_REQUEST_MAX_BYTES,
  WARM_DECODE_AHEAD,
  WARM_DECODE_BEHIND,
  WIDEST_NUMBER_BYTES,
  WIDEST_PNG_NUMBER_BYTES,
} from "../constants/videoFrameConstants";
import { imageFileName, recordedSizeOf } from "../valueImages/shownValueImage";
import { bytesOf, type PixelType } from "../valueImages/valueImage";

// ─── Formats ────────────────────────────────────────────────────────────────────

/**
 * The class of the format of a frame, as its row records it or as the first bytes of its file tell
 * it: a `.npy`, a PNG or a TIFF may hold a value image (DATA-59); any other format holds an
 * ordinary image.
 */
export type FrameFormatClass = "NPY" | "PNG" | "TIFF" | "other";

/**
 * The class of the format that the row of a frame records: NPY, PNG, TIFF or TIF in any case,
 * else other.
 */
export function formatClassOf(format: unknown): FrameFormatClass {
  const name = typeof format === "string" ? format.toUpperCase() : "";
  if (name === "NPY") return "NPY";
  if (name === "PNG") return "PNG";
  if (name === "TIFF" || name === "TIF") return "TIFF";
  return "other";
}

// ─── The frames of a view ───────────────────────────────────────────────────────

/** The size of an image, in pixels. */
export interface FrameSize {
  readonly width: number;
  readonly height: number;
}

/** The row of a frame, as the views of a record hold it (`SequenceFrame`), or any of its shape. */
export interface SequenceFrameRow {
  readonly id: string;
  readonly data: {
    readonly frame_index: number | string;
    readonly url?: unknown;
    readonly width?: unknown;
    readonly height?: unknown;
    readonly format?: unknown;
  };
}

/** A frame of a view, as its row tells it before its file is read. */
export interface VideoFrameSource {
  /** The logical name of its view. */
  readonly view: string;
  /** Its index in the video. */
  readonly frameIndex: number;
  /** The id of its row. */
  readonly id: string;
  /** The name of its file, as the notices name it (`imageFileName`). */
  readonly fileName: string;
  /** The class of the format that its row records. */
  readonly formatClass: FrameFormatClass;
  /** The size that its row records, or null when it records none, as 0 × 0 says (DATA-64). */
  readonly recorded: FrameSize | null;
}

function sourceOf(view: string, row: SequenceFrameRow): VideoFrameSource | null {
  const frameIndex = Number(row.data.frame_index);
  if (!Number.isSafeInteger(frameIndex) || frameIndex < 0) return null;
  const url = typeof row.data.url === "string" ? row.data.url : "";
  return {
    view,
    frameIndex,
    id: row.id,
    fileName: imageFileName(url, row.id),
    formatClass: formatClassOf(row.data.format),
    recorded: recordedSizeOf(row.data.width, row.data.height),
  };
}

/**
 * The frames of each view of a record, as their rows tell them, in the order of their indexes. A
 * row whose index is not a whole number, 0 or more, is left out, and so is a row whose index an
 * earlier row of its view already holds.
 */
export function videoFrameSourcesOf(
  views: Readonly<Record<string, readonly SequenceFrameRow[]>>,
): Record<string, VideoFrameSource[]> {
  const sources: Record<string, VideoFrameSource[]> = {};
  for (const [view, rows] of Object.entries(views)) {
    const frames = rows
      .map((row) => sourceOf(view, row))
      .filter((source): source is VideoFrameSource => source !== null)
      .sort((a, b) => a.frameIndex - b.frameIndex);
    sources[view] = frames.filter(
      (source, at) => at === 0 || frames[at - 1].frameIndex !== source.frameIndex,
    );
  }
  return sources;
}

/** The frame of a view at an index, among its frames in the order of their indexes. */
export function frameSourceAt(
  sources: readonly VideoFrameSource[],
  frameIndex: number,
): VideoFrameSource | undefined {
  // The frames of a view are most often numbered from 0 with no gap.
  if (sources[frameIndex]?.frameIndex === frameIndex) return sources[frameIndex];
  let low = 0;
  let high = sources.length - 1;
  while (low <= high) {
    const middle = (low + high) >>> 1;
    const at = sources[middle].frameIndex;
    if (at === frameIndex) return sources[middle];
    if (at < frameIndex) low = middle + 1;
    else high = middle - 1;
  }
  return undefined;
}

/** The largest size, in pixels, that the rows of the frames of a view record, or null for none. */
export function largestRecordedSizeOf(sources: readonly VideoFrameSource[]): FrameSize | null {
  let largest: FrameSize | null = null;
  for (const { recorded } of sources) {
    if (
      recorded !== null &&
      (largest === null || recorded.width * recorded.height > largest.width * largest.height)
    ) {
      largest = recorded;
    }
  }
  return largest;
}

// ─── What a view has shown ──────────────────────────────────────────────────────

/**
 * What a view learns of one of its frames once it has decoded it, for the playback or for a crop:
 * what its file holds, read by its bytes (DATA-64), whatever its row says.
 */
export interface DecodedFrameSummary {
  /** A value image, an ordinary image, or a file that the app cannot show (UI-103). */
  readonly kind: "value" | "ordinary" | "unshowable";
  /** The class of the format of its file, from its first bytes. */
  readonly fileFormat: FrameFormatClass;
  /** The type of its numbers, for a value image; null otherwise. */
  readonly dtype: PixelType | null;
  /** Its size as its file holds it, where its decoding gives it; null otherwise. */
  readonly size: FrameSize | null;
}

/** What the decoded frames of a view have shown of the files of the rows of one format class. */
export interface FormatClassSeen {
  /** The bytes of the widest number of the value images read from these rows, or 0 for none. */
  readonly widestNumberBytes: number;
  /** Whether an ordinary image was read from one of them. */
  readonly ordinary: boolean;
  /**
   * Whether the app read the file of one of them itself, rather than the browser's decoder: a value
   * image, a `.npy` or a TIFF, none of which an `<img>` shows in every browser.
   */
  readonly readByApp: boolean;
}

/**
 * What the decoded frames of a view have shown, by which its other frames weigh before they are
 * read (UI-104).
 */
export interface ViewFramesSeen {
  /** By the class of the format that the rows of the frames record. */
  readonly byClass: Readonly<Record<FrameFormatClass, FormatClassSeen>>;
  /** The pixels of the largest file seen, or 0. */
  readonly largestFilePixels: number;
  /** The largest ratio of the pixels of a file to the pixels that its row records, 1 at least. */
  readonly filePixelsRatio: number;
}

const NOTHING_SEEN: FormatClassSeen = Object.freeze({
  widestNumberBytes: 0,
  ordinary: false,
  readByApp: false,
});

/** What a view has shown before it decodes any frame. */
export const noFramesSeen: ViewFramesSeen = Object.freeze({
  byClass: Object.freeze({
    NPY: NOTHING_SEEN,
    PNG: NOTHING_SEEN,
    TIFF: NOTHING_SEEN,
    other: NOTHING_SEEN,
  }),
  largestFilePixels: 0,
  filePixelsRatio: 1,
});

function pixelsOfSize(size: FrameSize | null): number {
  return size !== null && size.width > 0 && size.height > 0 ? size.width * size.height : 0;
}

/**
 * What a view has shown once it has decoded one more of its frames: `seen` itself when the frame
 * teaches nothing new, so that a view is planned again only when what it has shown changes.
 *
 * @param source - The frame, as its row tells it.
 * @param frame - What its file held.
 */
export function noteFrameSeen(
  seen: ViewFramesSeen,
  source: VideoFrameSource,
  frame: DecodedFrameSummary,
): ViewFramesSeen {
  const before = seen.byClass[source.formatClass];
  const widestNumberBytes =
    frame.kind === "value" && frame.dtype !== null
      ? Math.max(before.widestNumberBytes, bytesOf(frame.dtype))
      : before.widestNumberBytes;
  const ordinary = before.ordinary || frame.kind === "ordinary";
  const readByApp =
    before.readByApp ||
    frame.kind === "value" ||
    frame.fileFormat === "NPY" ||
    frame.fileFormat === "TIFF";
  const classChanged =
    widestNumberBytes !== before.widestNumberBytes ||
    ordinary !== before.ordinary ||
    readByApp !== before.readByApp;

  const filePixels = pixelsOfSize(frame.size);
  const recordedPixels = pixelsOfSize(source.recorded);
  const largestFilePixels = Math.max(seen.largestFilePixels, filePixels);
  const filePixelsRatio =
    filePixels > 0 && recordedPixels > 0
      ? Math.max(seen.filePixelsRatio, filePixels / recordedPixels)
      : seen.filePixelsRatio;

  if (
    !classChanged &&
    largestFilePixels === seen.largestFilePixels &&
    filePixelsRatio === seen.filePixelsRatio
  ) {
    return seen;
  }
  return {
    byClass: classChanged
      ? { ...seen.byClass, [source.formatClass]: { widestNumberBytes, ordinary, readByApp } }
      : seen.byClass,
    largestFilePixels,
    filePixelsRatio,
  };
}

// ─── Weights ────────────────────────────────────────────────────────────────────

/**
 * The bytes of a number of a frame before its file is read (UI-104), by the class of the format
 * that its row records, the type that its view declares and what its view has shown:
 * - in a view that declares a type, a `.npy`, a PNG or a TIFF takes the bytes of that type, or
 *   those of the widest number that the rows of its class have shown, when it is wider;
 * - otherwise, a `.npy` takes the widest number that the rows of its class have shown, else 8
 *   bytes; a PNG the widest shown, else none once an ordinary PNG has shown, else 2 bytes; a TIFF
 *   the widest shown, else none once an ordinary TIFF has shown, else 8 bytes;
 * - a row of any other format takes the widest number that the rows of its class have shown, else
 *   none: a JPEG holds no value image.
 */
export function frameNumberBytesOf(
  formatClass: FrameFormatClass,
  seen: ViewFramesSeen,
  declaredType: PixelType | null | undefined,
): number {
  const { widestNumberBytes: widest, ordinary } = seen.byClass[formatClass];
  if (formatClass === "other") return widest;
  if (declaredType !== null && declaredType !== undefined) {
    return Math.max(bytesOf(declaredType), widest);
  }
  if (widest > 0) return widest;
  if (formatClass === "NPY") return WIDEST_NUMBER_BYTES;
  if (ordinary) return 0;
  return formatClass === "PNG" ? WIDEST_PNG_NUMBER_BYTES : WIDEST_NUMBER_BYTES;
}

/**
 * The pixels of a frame before its file is read: those that its row records, times the largest
 * ratio of a file to its row that its view has shown, so that a view whose files are larger than
 * their rows asks for fewer frames at once, never for heavier requests; else, for a row that
 * records no size, those of the largest file that its view has shown; else as many as the largest
 * value image that the browser decodes, so that the frame is asked for alone.
 */
export function framePixelsOf(source: VideoFrameSource, seen: ViewFramesSeen): number {
  const recordedPixels = pixelsOfSize(source.recorded);
  if (recordedPixels > 0) return recordedPixels * seen.filePixelsRatio;
  return seen.largestFilePixels > 0 ? seen.largestFilePixels : UNKNOWN_FRAME_PIXELS;
}

/** The weight of a frame before its file is read: its pixels times the bytes of its numbers. */
export function frameWeightOf(
  source: VideoFrameSource,
  seen: ViewFramesSeen,
  declaredType: PixelType | null | undefined,
): number {
  const bytes = frameNumberBytesOf(source.formatClass, seen, declaredType);
  return bytes === 0 ? 0 : bytes * framePixelsOf(source, seen);
}

/**
 * The weight of each frame of a view, from frame 0 to frame `totalFrames - 1`, before their files
 * are read: 0 for an index that the view holds no frame at, such as those past the end of a view
 * shorter than the video.
 */
export function viewFrameWeights(
  sources: readonly VideoFrameSource[],
  totalFrames: number,
  seen: ViewFramesSeen,
  declaredType: PixelType | null | undefined,
): number[] {
  const weights = new Array<number>(Math.max(0, totalFrames)).fill(0);
  for (const source of sources) {
    if (source.frameIndex < weights.length) {
      weights[source.frameIndex] = frameWeightOf(source, seen, declaredType);
    }
  }
  return weights;
}

// ─── Requests ───────────────────────────────────────────────────────────────────

/** The frames that one request of a view asks for: `batchSize` frames from `startFrame`. */
export interface FrameChunk {
  readonly startFrame: number;
  readonly batchSize: number;
}

/** The bounds of one request of a view (UI-104). */
export interface FrameChunkLimits {
  /** The most weight of its frames; a frame heavier than this alone is asked for alone. */
  readonly maxBytes: number;
  /** The most frames that it asks for, whatever they weigh. */
  readonly maxFrames: number;
}

/** The bounds of one request: 64 MiB of value images, 128 frames. */
export const DEFAULT_FRAME_CHUNK_LIMITS: FrameChunkLimits = Object.freeze({
  maxBytes: VALUE_FRAMES_REQUEST_MAX_BYTES,
  maxFrames: NETWORK_BATCH_SIZE,
});

/**
 * The requests that ask for the frames of a view, its chunks: each frame in one of them, in the
 * order of the frames, so that chunk `c + 1` holds the frames that follow those of chunk `c`.
 */
export interface FrameChunkPlan {
  /**
   * Whether the view is planned by the weight of its frames. One whose frames all weigh nothing is
   * planned by their number, as before UI-104: chunks of `maxFrames` frames, aligned on it.
   */
  readonly byWeight: boolean;
  /** The frames of the view, from frame 0. */
  readonly totalFrames: number;
  /** The most frames of a chunk. */
  readonly maxFrames: number;
  /** The weight of each frame, by which the plan was made. */
  readonly weights: readonly number[];
  /** The weight of the heaviest frame, 0 when they all weigh nothing. */
  readonly heaviestWeight: number;
  /** The chunks, in the order of their frames. */
  readonly chunks: readonly FrameChunk[];
  /**
   * The index in `chunks` of the chunk that holds a frame: -1 before frame 0, and `chunks.length`
   * past the last frame, where `rangeOf` gives none.
   */
  chunkOf(frameIndex: number): number;
  /** The chunk at an index of `chunks`, or undefined outside them. */
  rangeOf(chunkIndex: number): FrameChunk | undefined;
}

function chunksByCount(totalFrames: number, maxFrames: number): FrameChunk[] {
  const chunks: FrameChunk[] = [];
  for (let startFrame = 0; startFrame < totalFrames; startFrame += maxFrames) {
    chunks.push({ startFrame, batchSize: Math.min(maxFrames, totalFrames - startFrame) });
  }
  return chunks;
}

/**
 * The chunks already asked for that a new plan keeps, in the order of their frames: those that lie
 * within the frames of the view, the first of those that hold the same frames.
 */
function keptChunksOf(asked: readonly FrameChunk[], totalFrames: number): FrameChunk[] {
  const valid = asked
    .filter(
      ({ startFrame, batchSize }) =>
        Number.isSafeInteger(startFrame) &&
        Number.isSafeInteger(batchSize) &&
        startFrame >= 0 &&
        batchSize >= 1 &&
        startFrame + batchSize <= totalFrames,
    )
    .sort((a, b) => a.startFrame - b.startFrame || b.batchSize - a.batchSize);
  const kept: FrameChunk[] = [];
  let end = 0;
  for (const { startFrame, batchSize } of valid) {
    if (startFrame < end) continue;
    kept.push({ startFrame, batchSize });
    end = startFrame + batchSize;
  }
  return kept;
}

/**
 * Cut the frames from `start` to `end`, excluded, into chunks, in order: each chunk takes the
 * frames that follow while it holds fewer than `maxFrames` and their weight stays within
 * `maxBytes`, and its first frame whatever it weighs.
 */
function cutRun(
  weights: readonly number[],
  start: number,
  end: number,
  limits: { readonly maxBytes: number; readonly maxFrames: number },
  chunks: FrameChunk[],
): void {
  let first = start;
  while (first < end) {
    let next = first + 1;
    let weight = weights[first];
    while (
      next < end &&
      next - first < limits.maxFrames &&
      weight + weights[next] <= limits.maxBytes
    ) {
      weight += weights[next];
      next += 1;
    }
    chunks.push({ startFrame: first, batchSize: next - first });
    first = next;
  }
}

function chunksByWeight(
  weights: readonly number[],
  limits: { readonly maxBytes: number; readonly maxFrames: number },
  asked: readonly FrameChunk[],
): FrameChunk[] {
  const chunks: FrameChunk[] = [];
  let next = 0;
  for (const kept of keptChunksOf(asked, weights.length)) {
    cutRun(weights, next, kept.startFrame, limits, chunks);
    chunks.push(kept);
    next = kept.startFrame + kept.batchSize;
  }
  cutRun(weights, next, weights.length, limits, chunks);
  return chunks;
}

/**
 * Plan the requests of a view from the weights of its frames (UI-104).
 *
 * When every frame weighs nothing, the view is planned by count, as before: chunks of
 * `maxFrames` frames aligned on it, whatever was asked for. Otherwise it is planned by weight: the
 * chunks already asked for stay as they are, and the frames between them are cut in order, each
 * chunk within `maxFrames` frames and `maxBytes` of weight, a frame heavier than that alone. So a
 * view planned again once its frames turn out heavier or lighter asks for no frame twice.
 *
 * @param weights - The weight of each frame, from frame 0 (`viewFrameWeights`).
 * @param asked - The chunks of earlier plans already asked for, whose requests run or have run.
 */
export function planFrameChunks(
  weights: readonly number[],
  limits: FrameChunkLimits = DEFAULT_FRAME_CHUNK_LIMITS,
  asked: readonly FrameChunk[] = [],
): FrameChunkPlan {
  const totalFrames = weights.length;
  const maxFrames = Math.max(1, Math.floor(limits.maxFrames));
  let heaviestWeight = 0;
  for (const weight of weights) {
    if (weight > heaviestWeight) heaviestWeight = weight;
  }
  const byWeight = heaviestWeight > 0;
  const chunks = byWeight
    ? chunksByWeight(weights, { maxBytes: limits.maxBytes, maxFrames }, asked)
    : chunksByCount(totalFrames, maxFrames);

  const chunkOf = (frameIndex: number): number => {
    if (!(frameIndex >= 0)) return -1;
    if (frameIndex >= totalFrames) return chunks.length;
    if (!byWeight) return Math.floor(frameIndex / maxFrames);
    let low = 0;
    let high = chunks.length - 1;
    while (low < high) {
      const middle = (low + high + 1) >>> 1;
      if (chunks[middle].startFrame <= frameIndex) low = middle;
      else high = middle - 1;
    }
    return low;
  };
  const rangeOf = (chunkIndex: number): FrameChunk | undefined =>
    Number.isInteger(chunkIndex) && chunkIndex >= 0 && chunkIndex < chunks.length
      ? chunks[chunkIndex]
      : undefined;

  return { byWeight, totalFrames, maxFrames, weights, heaviestWeight, chunks, chunkOf, rangeOf };
}

/**
 * Whether the playback, on a frame, asks for the chunks that follow its chunk: once it is a quarter
 * into it. A quarter of `maxFrames` in a view planned by count, as before UI-104: from frame 32 of
 * each chunk of 128. A quarter of its own chunk in a view planned by weight, from its first frame
 * in a chunk of fewer than 4 frames.
 */
export function prefetchTriggerReached(plan: FrameChunkPlan, frameIndex: number): boolean {
  const chunk = plan.rangeOf(plan.chunkOf(frameIndex));
  if (chunk === undefined) return false;
  const span = plan.byWeight ? chunk.batchSize : plan.maxFrames;
  return frameIndex - chunk.startFrame >= Math.floor(span * PLAYBACK_PREFETCH_TRIGGER_FRACTION);
}

/**
 * The next chunk that the background download of a view asks for, once it has walked its first
 * `walkedFrames` frames, or undefined when it stops: the chunk that holds the first frame past
 * them. A view planned by count walks every chunk, as before UI-104. A view planned by weight
 * stops before the chunk that would take the weight of the frames walked, from frame 0, past
 * `budgetBytes`, weighed by the plan of the moment: a view planned again, heavier, during its
 * download stops at the budget too.
 */
export function nextBackgroundChunk(
  plan: FrameChunkPlan,
  walkedFrames: number,
  budgetBytes = VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
): FrameChunk | undefined {
  const chunk = plan.rangeOf(plan.chunkOf(Math.max(0, walkedFrames)));
  if (chunk === undefined || !plan.byWeight) return chunk;
  let walked = 0;
  const end = chunk.startFrame + chunk.batchSize;
  for (let frame = 0; frame < end; frame++) walked += plan.weights[frame];
  return walked > budgetBytes ? undefined : chunk;
}

/**
 * The most frames ahead that the playback waits for in a view whose frames the worker keeps in
 * its memory only (UI-104): as many of the heaviest frames of the view as its share of
 * `budgetBytes` holds, shared among `sharingViews` views, and one at least. A view planned by count
 * has no such limit.
 */
export function memoryBufferFramesOf(
  plan: FrameChunkPlan,
  sharingViews: number,
  budgetBytes = VALUE_FRAMES_MEMORY_BUFFER_BYTES,
): number {
  if (!plan.byWeight) return Number.POSITIVE_INFINITY;
  const share = budgetBytes / Math.max(1, sharingViews);
  return Math.max(1, Math.floor(share / plan.heaviestWeight));
}

// ─── Decodes ahead ──────────────────────────────────────────────────────────────

/** The frames of a view from `first` to `last`, both included. */
export interface FrameWindow {
  readonly first: number;
  readonly last: number;
}

/**
 * The frames around a frame that the playback decodes ahead, so that the next frames show at once,
 * within what the view keeps decoded (UI-104): from 2 frames before it to 8 after it, as before,
 * where the view's weight bound holds them all, its heaviest frames counted; else the frame and as
 * many frames after it as the bound holds besides the frame shown and the frame that loads, none
 * before it. A window that the bound did not hold would evict, as it is decoded, the next frames to
 * show, each of which would then be decoded again and again. A view planned by count, whose frames
 * weigh nothing, keeps the whole window.
 *
 * @param plan - The plan of the view, whose heaviest frame tells how many frames its bound holds.
 * @param frameIndex - The frame shown, or the frame that the playback goes to.
 * @param decodedBytes - The most weight of the frames that the view keeps decoded.
 */
export function warmDecodeWindowOf(
  plan: Pick<FrameChunkPlan, "byWeight" | "heaviestWeight" | "totalFrames">,
  frameIndex: number,
  decodedBytes = VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW,
): FrameWindow {
  const last = plan.totalFrames - 1;
  const held = plan.byWeight
    ? Math.floor(decodedBytes / plan.heaviestWeight)
    : Number.POSITIVE_INFINITY;
  if (held >= WARM_DECODE_BEHIND + 1 + WARM_DECODE_AHEAD) {
    return {
      first: Math.max(0, frameIndex - WARM_DECODE_BEHIND),
      last: Math.min(last, frameIndex + WARM_DECODE_AHEAD),
    };
  }
  const ahead = Math.min(WARM_DECODE_AHEAD, Math.max(0, held - FRAMES_PINNED_WHILE_STEPPING));
  return { first: frameIndex, last: Math.min(last, frameIndex + ahead) };
}

// ─── What a view shows of a frame ───────────────────────────────────────────────

function isFrameSize(size: FrameSize | null): size is FrameSize {
  return (
    size !== null &&
    Number.isSafeInteger(size.width) &&
    Number.isSafeInteger(size.height) &&
    size.width >= SMALLEST_FRAME_SIDE &&
    size.height >= SMALLEST_FRAME_SIDE
  );
}

/**
 * The size of the blank image that a view shows for a frame that the app cannot show (UI-103): the
 * size that its row records, else that of the last frame that its view showed, else the largest
 * that the rows of its view record, else one pixel. Never 0: Canvas2D takes an image of width or
 * height 0 for one that failed to load.
 */
export function blankFrameSizeOf(
  recorded: FrameSize | null,
  lastShown: FrameSize | null,
  largestRecorded: FrameSize | null,
): FrameSize {
  for (const size of [recorded, lastShown, largestRecorded]) {
    if (isFrameSize(size)) return { width: size.width, height: size.height };
  }
  return { width: SMALLEST_FRAME_SIDE, height: SMALLEST_FRAME_SIDE };
}

/**
 * How the crop of a shape on a frame is drawn (UI-93): from the frame as the canvas shows it,
 * decoded by the app, or from its file, which the browser decodes in an `<img>`, as before.
 */
export type FrameCropKind = "frame" | "file";

/**
 * How the crop of a shape on a frame is drawn, by the class of the format that the frame's row
 * records: from the frame for a `.npy` or a TIFF, which no `<img>` shows in every browser; for a
 * PNG, where the view declares a type, or has shown a PNG row whose file the app read itself, a
 * value image; for a row of any other class, once the view has shown such a row whose file the app
 * read itself. From the file otherwise, so that a video of JPEG or 8-bit PNG frames keeps its crops
 * as they were.
 */
export function frameCropKindOf(
  formatClass: FrameFormatClass,
  seen: ViewFramesSeen,
  declaredType: PixelType | null | undefined,
): FrameCropKind {
  if (formatClass === "NPY" || formatClass === "TIFF") return "frame";
  if (formatClass === "PNG" && declaredType !== null && declaredType !== undefined) return "frame";
  return seen.byClass[formatClass].readByApp ? "frame" : "file";
}
