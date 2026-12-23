/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from "vitest";

import {
  FakeBitmap,
  installFakeFrameWorker,
  type FakeFrameFile,
  type FakeFrameServer,
  type FakeFrameWorker,
} from "./fakeFrameWorker";
import {
  BASE_MEMORY_CACHE_SIZE,
  KIB,
  MS_PER_SECOND,
  WORKER_RETIRE_TIMEOUT_MS,
} from "$lib/constants/videoFrameConstants";
import {
  PREVIEW_MAX_HEIGHT,
  PREVIEW_MAX_WIDTH,
  PREVIEW_MIN_SIDE,
} from "$lib/constants/workspaceConstants";
import { stubValueImageBrowser, type PaintedCanvas } from "$lib/stores/__tests__/valueImageBrowser";
import {
  resetValueImages,
  valueImageNotices,
  valueViewDisplays,
  viewCallRangeOf,
  type ValueViewDisplay,
} from "$lib/stores/valueImageStores.svelte";
import {
  currentFrameIndex,
  currentItemId,
  imagesPerView,
  lastFrameIndex,
  resetVideoStores,
  videoViewNames,
  viewFramesSeen,
} from "$lib/stores/videoStores.svelte";
import type { FrameCropFit, ShapeRegion } from "$lib/utils/imageCrops";
import {
  videoFrameSourcesOf,
  type FrameSize,
  type SequenceFrameRow,
} from "$lib/utils/videoFrameBudget";
import {
  bufferAheadLimit,
  decodedFramesOf,
  endVideoFrames,
  ensureFrameAvailable,
  frameCropOf,
  frameCropsKept,
  getReadyAheadFrames,
  isFrameReady,
  loadInitialFrames,
  primePlaybackPrefetch,
  setBufferSpecs,
  updateViewAndWait,
  waitForReadyAheadFrames,
  type FrameCrop,
  type FrameCropRequest,
  type OrdinaryFrameCrop,
  type ValueFrameCrop,
  type VideoFrameLimits,
} from "$lib/utils/videoOperations";
import { bufferWatermarksOf } from "$lib/utils/videoPlayback";
import { valueImageOf } from "$lib/valueImages/__tests__/shownImages";
import {
  readPixelValues,
  type PixelValuesJson,
  type ViewsPixelValues,
} from "$lib/valueImages/pixelValues";
import { valueAt, type PixelType } from "$lib/valueImages/valueImage";
import { PIXEL_CENTER } from "$lib/valueImages/valueImageConstants";
import type {
  FetchChunkRequest,
  FrameDecodeContext,
  FrameWorkerRequest,
} from "$lib/workers/videoFrameProtocol";

// The frames of the video workspace through the frame worker (UI-104): requests planned by the
// weight of value frames and by count for ordinary ones, at most 2 requests of a value view at
// once, the background download within its budget, each view's decoded frames within its bound
// with the frames shown pinned, the frames shown through the store of value images (UI-93, UI-97,
// UI-103), and the worker that ends the session of a record before it stops.

const DATASET = "dataset";
/** The side of the frames of a view of value images: 64 × 64 float32 numbers, 16 KiB. */
const SIDE = 64;
const FLOAT32_BYTES = 4;
const FRAME_BYTES = SIDE * SIDE * FLOAT32_BYTES;
const ORDINARY_HEIGHT = 48;
const ORDINARY_FRAMES = 300;
/** The chunks of today for 300 frames: frame 0 alone, then chunks of 128 frames. */
const ORDINARY_CHUNKS = ["0:1", "0:128", "128:128", "256:44"];
const FPS = 30;
/** The frame duration that the workspace plays a video of 30 frames a second at. */
const FRAME_DURATION_MS = Math.round(MS_PER_SECOND / FPS);
const FLOAT32_DEPTH: PixelValuesJson = { modality: "depth", dtype: "float32", unit: "m" };

let server: FakeFrameServer;

beforeEach(() => {
  stubValueImageBrowser();
  server = installFakeFrameWorker();
});

afterEach(() => {
  endVideoFrames();
  resetVideoStores();
  resetValueImages();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

// ─── Videos ─────────────────────────────────────────────────────────────────────

/** A view of a video: the rows of its frames, and the files that the server holds for them. */
interface TestView {
  readonly rows: readonly SequenceFrameRow[];
  readonly file: (frameIndex: number) => FakeFrameFile | undefined;
}

interface TestRow {
  readonly format: string;
  readonly size: FrameSize | null;
}

function rowsOf(
  view: string,
  count: number,
  rowOf: (frameIndex: number) => TestRow,
): SequenceFrameRow[] {
  return Array.from({ length: count }, (_, frameIndex) => {
    const { format, size } = rowOf(frameIndex);
    const extension = format === "JPEG" ? "jpg" : format.toLowerCase();
    return {
      id: `${view}-${frameIndex}`,
      data: {
        frame_index: frameIndex,
        url: `/media/${view}/${String(frameIndex).padStart(6, "0")}.${extension}`,
        // 0 × 0 records no size (DATA-64).
        width: size?.width ?? 0,
        height: size?.height ?? 0,
        format,
      },
    };
  });
}

/** A view of JPEG frames. */
function ordinaryView(view: string, count = ORDINARY_FRAMES): TestView {
  return {
    rows: rowsOf(view, count, () => ({
      format: "JPEG",
      size: { width: SIDE, height: ORDINARY_HEIGHT },
    })),
    file: (frameIndex) =>
      frameIndex < count ? { kind: "ordinary", width: SIDE, height: ORDINARY_HEIGHT } : undefined,
  };
}

interface ValueViewOptions {
  readonly dtype?: PixelType;
  /** The side of the frames that the rows record. */
  readonly side?: number;
  /** The side of the file of a frame: the side that its row records by default. */
  readonly fileSide?: (frameIndex: number) => number;
  /** The numbers of the file of a frame: a ramp by default. */
  readonly numbers?: (frameIndex: number) => ReadonlyArray<number | bigint> | undefined;
}

/** A view of `.npy` frames of float32 numbers, 64 × 64 by default. */
function valueView(view: string, count: number, options: ValueViewOptions = {}): TestView {
  const { dtype = "float32", side = SIDE, fileSide = () => side, numbers } = options;
  return {
    rows: rowsOf(view, count, () => ({ format: "NPY", size: { width: side, height: side } })),
    file: (frameIndex) => {
      if (frameIndex >= count) return undefined;
      const sideOfFile = fileSide(frameIndex);
      return {
        kind: "value",
        dtype,
        width: sideOfFile,
        height: sideOfFile,
        numbers: numbers?.(frameIndex),
      };
    },
  };
}

interface RecordOptions {
  readonly record?: string;
  /** Whether the worker keeps the frames on disk: in its memory only by default. */
  readonly persisted?: boolean;
  readonly limits?: Partial<VideoFrameLimits>;
  /** The pixel values that the views declare, by view (DATA-62). */
  readonly pixelValues?: Readonly<Record<string, PixelValuesJson>>;
}

function pixelValuesOf(declared: Readonly<Record<string, PixelValuesJson>>): ViewsPixelValues {
  return {
    views: Object.fromEntries(
      Object.entries(declared).map(([view, values]) => [view, readPixelValues(values)]),
    ),
    errors: {},
  };
}

/** Open a record of a video as the video workspace does, and load the first frame of each view. */
async function openRecord(
  views: Readonly<Record<string, TestView>>,
  options: RecordOptions = {},
): Promise<void> {
  await startRecord(views, options);
}

/** Open a record as the video workspace does: its first frames load while the page goes on. */
function startRecord(
  views: Readonly<Record<string, TestView>>,
  options: RecordOptions = {},
): Promise<void> {
  const { record = "record", persisted = false, limits, pixelValues = {} } = options;
  server.persisted = persisted;
  for (const [view, { file }] of Object.entries(views)) server.files[view] = file;
  const rows = Object.fromEntries(Object.entries(views).map(([view, { rows }]) => [view, rows]));
  currentFrameIndex.value = 0;
  currentItemId.value = record;
  videoViewNames.value = Object.keys(views);
  lastFrameIndex.value = Math.max(...Object.values(views).map(({ rows }) => rows.length)) - 1;
  setBufferSpecs({
    datasetId: DATASET,
    views: videoFrameSourcesOf(rows),
    pixelValues: pixelValuesOf(pixelValues),
    limits,
  });
  return loadInitialFrames(DATASET);
}

// ─── The playback ───────────────────────────────────────────────────────────────

/** Go to a frame as the playback and the step buttons do (`goToFrame` of VideoControls). */
async function play(frame: number): Promise<boolean> {
  primePlaybackPrefetch(frame);
  if (!isFrameReady(frame) && !(await ensureFrameAvailable(frame))) return false;
  currentFrameIndex.value = frame;
  return updateViewAndWait(frame);
}

/** Go to a frame as a seek on the timeline does. */
function seek(frame: number): Promise<boolean> {
  currentFrameIndex.value = frame;
  return updateViewAndWait(frame);
}

function framesFrom(first: number, last: number): number[] {
  const step = first <= last ? 1 : -1;
  return Array.from({ length: Math.abs(last - first) + 1 }, (_, at) => first + at * step);
}

/** The ids of the images that a view shows, the frame shown last. */
function idsOf(view: string): string[] {
  return (imagesPerView.value[view] ?? []).map(({ id }) => id);
}

function expectShown(frame: number, views: readonly string[]): void {
  for (const view of views) expect(idsOf(view).at(-1)).toBe(`${view}_${frame}`);
}

function bitmapsShownBy(view: string): FakeBitmap[] {
  return (imagesPerView.value[view] ?? []).map(({ element }) => element as unknown as FakeBitmap);
}

function decodedOf(view: string) {
  const decoded = decodedFramesOf(view);
  if (decoded === undefined) throw new Error(`no frames for ${view}`);
  return decoded;
}

function displayOf(view: string): ValueViewDisplay {
  const display = valueViewDisplays.value.find((candidate) => candidate.view === view);
  if (!display) throw new Error(`no display for ${view}`);
  return display;
}

// ─── What the worker saw ────────────────────────────────────────────────────────

function holds({ startFrame, batchSize }: FetchChunkRequest, frameIndex: number): boolean {
  return startFrame <= frameIndex && frameIndex < startFrame + batchSize;
}

function fetchedFramesOf(view: string): number[] {
  return server
    .fetches(view)
    .flatMap(({ startFrame, batchSize }) => framesFrom(startFrame, startFrame + batchSize - 1));
}

/** What a worker got and did, as `request <type>`, `answer <type>` and `terminate`. */
function historyOf(worker: FakeFrameWorker): string[] {
  return server.events
    .filter((event) => event.worker === worker.index)
    .map((event) =>
      event.kind === "terminate" ? "terminate" : `${event.kind} ${event.request.type}`,
    );
}

/** The index in the worker's history of the answer to the first decode of a frame of a view. */
function decodeAnsweredAt(view: string, frameIndex: number): number {
  return server.events.findIndex(
    (event) =>
      event.kind === "answer" &&
      event.request.type === "decodeFrame" &&
      event.request.frame.view === view &&
      event.request.frame.frameIndex === frameIndex,
  );
}

function decodeContextsOf(view: string): FrameDecodeContext[] {
  return server.events.flatMap((event) =>
    event.kind === "request" &&
    event.request.type === "decodeFrame" &&
    event.request.frame.view === view
      ? [event.request.frame]
      : [],
  );
}

/** Collect the garbage now: V8 lends a test its collector once the flag that exposes it is set. */
function collectGarbage(): void {
  setFlagsFromString("--expose-gc");
  (runInNewContext("gc") as () => void)();
}

/** A weak reference to the numbers of the value frame that a view shows. */
function numbersShownBy(view: string): WeakRef<object> {
  const shown = imagesPerView.value[view]?.[0]?.value;
  if (!shown) throw new Error(`${view} shows no value frame`);
  return new WeakRef(shown.image.data);
}

// ─── Ordinary frames ────────────────────────────────────────────────────────────

describe("a video of ordinary frames loads, prefetches and caches as before", () => {
  it("asks frame 0 alone, then chunks of 128 frames, and downloads all of them from disk", async () => {
    await openRecord({ cam: ordinaryView("cam") }, { persisted: true });
    await server.idle();

    expect(server.fetchRanges("cam")).toEqual(ORDINARY_CHUNKS);
    expect(idsOf("cam")).toEqual(["cam_0"]);
    expect(bufferAheadLimit()).toBe(Number.POSITIVE_INFINITY);
  });

  it("keeps the frame shown and the one before it, and decodes no frame twice within 96", async () => {
    await openRecord({ cam: ordinaryView("cam") });

    for (const frame of framesFrom(1, 60)) {
      expect(await play(frame)).toBe(true);
      expect(idsOf("cam")).toEqual([`cam_${frame - 1}`, `cam_${frame}`]);
    }
    for (const frame of framesFrom(59, 0)) {
      expect(await play(frame)).toBe(true);
      expect(idsOf("cam")).toEqual([`cam_${frame + 1}`, `cam_${frame}`]);
    }

    for (const bitmap of bitmapsShownBy("cam")) expect(bitmap.closed).toBe(false);
    const decodes = server.decodes("cam");
    expect(new Set(decodes).size).toBe(decodes.length);
    expect(decodedOf("cam").frames.length).toBeLessThanOrEqual(BASE_MEMORY_CACHE_SIZE);
  });

  it("asks again for a frame that the worker's memory dropped", async () => {
    await openRecord({ cam: ordinaryView("cam") });
    await server.idle();
    const dropped = 100;
    expect(isFrameReady(dropped)).toBe(true);
    expect(decodedOf("cam").frames).not.toContain(dropped);

    server.drop("cam", dropped);
    expect(await seek(dropped)).toBe(true);

    expectShown(dropped, ["cam"]);
    // The chunk that holds it, again, as today.
    expect(server.fetchRanges("cam").filter((range) => range === "0:128")).toHaveLength(2);
  });
});

// ─── Requests by weight ─────────────────────────────────────────────────────────

describe("a view of value frames asks for them by their weight (UI-104)", () => {
  it("asks frame 0 alone, then 2 frames at 8 bytes a number until an NPY frame is decoded, then 4", async () => {
    const count = 100;
    const mixed: TestView = {
      rows: rowsOf("mixed", count, (frameIndex) => ({
        format: frameIndex === 0 ? "JPEG" : "NPY",
        size: { width: SIDE, height: SIDE },
      })),
      file: (frameIndex) => {
        if (frameIndex >= count) return undefined;
        return frameIndex === 0
          ? { kind: "ordinary", width: SIDE, height: SIDE }
          : { kind: "value", dtype: "float32", width: SIDE, height: SIDE };
      },
    };
    await openRecord({ mixed }, { limits: { requestBytes: 64 * KIB } });
    for (const frame of framesFrom(1, 30)) expect(await play(frame)).toBe(true);
    await server.idle();

    expect(server.fetchRanges("mixed")[0]).toBe("0:1");
    const before: number[] = [];
    const after: number[] = [];
    let npyDecoded = false;
    for (const event of server.events) {
      if (event.kind === "terminate") continue;
      const { request } = event;
      if (event.kind === "answer" && request.type === "decodeFrame") {
        npyDecoded ||= request.frame.frameIndex > 0;
      }
      if (event.kind === "request" && request.type === "fetchChunk" && request.startFrame > 0) {
        (npyDecoded ? after : before).push(request.batchSize);
      }
    }
    expect(before.length).toBeGreaterThan(0);
    expect(before.every((size) => size <= 2)).toBe(true);
    expect(after.every((size) => size <= 4)).toBe(true);
    expect(after.some((size) => size > 2)).toBe(true);
    expect(viewFramesSeen.value.mixed.declaredType).toBeNull();
    expect(viewFramesSeen.value.mixed.seen.byClass.NPY.widestNumberBytes).toBe(FLOAT32_BYTES);
  });

  it("asks a frame larger than its row in the request planned by its row, then each frame alone", async () => {
    const larger = 5;
    const largerSide = 2 * SIDE;
    const requestBytes = 64 * KIB;
    const fileSide = (frameIndex: number) => (frameIndex === larger ? largerSide : SIDE);
    const fileBytes = (frameIndex: number) => fileSide(frameIndex) ** 2 * FLOAT32_BYTES;
    const bytesOf = ({ startFrame, batchSize }: FetchChunkRequest) =>
      framesFrom(startFrame, startFrame + batchSize - 1).reduce(
        (sum, frameIndex) => sum + fileBytes(frameIndex),
        0,
      );
    await openRecord({ depth: valueView("depth", 60, { fileSide }) }, { limits: { requestBytes } });
    for (const frame of framesFrom(1, 20)) expect(await play(frame)).toBe(true);
    await server.idle();

    const over = server.fetches("depth").filter((request) => bytesOf(request) > requestBytes);
    expect(over).toHaveLength(1);
    expect(holds(over[0], larger)).toBe(true);
    expect(bytesOf(over[0]) - requestBytes).toBeLessThanOrEqual(fileBytes(larger) - FRAME_BYTES);

    const decodedAt = decodeAnsweredAt("depth", larger);
    expect(decodedAt).toBeGreaterThan(0);
    const askedAfter = server.events
      .slice(decodedAt + 1)
      .flatMap((event) =>
        event.kind === "request" &&
        event.request.type === "fetchChunk" &&
        event.request.viewName === "depth"
          ? [event.request]
          : [],
      );
    expect(askedAfter.length).toBeGreaterThan(0);
    for (const request of askedAfter) expect(request.batchSize).toBe(1);
  });

  it("buffers at 30 fps with at most 2 requests of a value view at the worker, in frame order", async () => {
    const small = 16;
    await openRecord(
      { depth: valueView("depth", 200, { side: small }) },
      { limits: { requestBytes: 4 * KIB }, pixelValues: { depth: FLOAT32_DEPTH } },
    );
    await server.idle();
    const askedBefore = server.fetches("depth").length;
    const { highFrames } = bufferWatermarksOf(FRAME_DURATION_MS, bufferAheadLimit());
    expect(highFrames).toBe(76);

    // The worker answers one request at a time, when the test says.
    server.hold("fetchChunk");
    let resolved = false;
    const buffered = waitForReadyAheadFrames(0, highFrames).then((ready) => {
      resolved = true;
      return ready;
    });
    let targetReleased = false;
    for (;;) {
      await server.idle();
      expect(server.pendingFetches("depth")).toBeLessThanOrEqual(2);
      if (resolved) break;
      // It waits for the target frame, and no longer.
      expect(targetReleased).toBe(false);
      const [next] = server.heldRequests("fetchChunk");
      expect(next?.type).toBe("fetchChunk");
      if (next?.type === "fetchChunk" && holds(next, highFrames)) targetReleased = true;
      server.release("fetchChunk", 1);
    }

    expect(targetReleased).toBe(true);
    expect(await buffered).toBe(true);
    expect(getReadyAheadFrames(0, highFrames)).toBe(highFrames);
    expect(server.maxPendingFetches("depth")).toBeLessThanOrEqual(2);
    const starts = server
      .fetches("depth")
      .slice(askedBefore)
      .map(({ startFrame }) => startFrame);
    expect(starts.length).toBeGreaterThan(2);
    expect(starts).toEqual([...new Set(starts)].sort((a, b) => a - b));
  });

  it("waits ahead for what the worker's memory holds of the value frames when no disk keeps them", async () => {
    await openRecord(
      {
        depth: valueView("depth", 40),
        range: valueView("range", 40),
        cam: ordinaryView("cam", 40),
      },
      {
        // 128 MiB, as 128 KiB here, shared by the two views of value frames of 16 KiB each.
        limits: { memoryBufferBytes: 128 * KIB },
        pixelValues: { depth: FLOAT32_DEPTH, range: FLOAT32_DEPTH },
      },
    );

    expect(bufferAheadLimit()).toBe(4);
    expect(bufferWatermarksOf(FRAME_DURATION_MS, bufferAheadLimit()).highFrames).toBe(4);
  });

  it("does not limit what the playback waits for when a disk keeps the frames", async () => {
    await openRecord(
      { depth: valueView("depth", 40) },
      { persisted: true, limits: { memoryBufferBytes: 128 * KIB } },
    );

    expect(bufferAheadLimit()).toBe(Number.POSITIVE_INFINITY);
  });

  it("downloads the first frames of a value view within its budget, and an ordinary view whole", async () => {
    await openRecord(
      { depth: valueView("depth", 50), cam: ordinaryView("cam") },
      {
        persisted: true,
        // A request of one frame, and a budget of 5.
        limits: { requestBytes: FRAME_BYTES, backgroundBytesPerView: 5 * FRAME_BYTES },
        pixelValues: { depth: FLOAT32_DEPTH },
      },
    );
    await server.idle();

    expect(Math.max(...fetchedFramesOf("depth"))).toBeLessThan(5);
    expect(server.fetchRanges("cam")).toEqual(ORDINARY_CHUNKS);

    // The frames past the budget come when the playhead reaches them.
    for (const frame of framesFrom(1, 12)) {
      expect(await play(frame)).toBe(true);
      expectShown(frame, ["depth", "cam"]);
    }
    for (const frame of [40, 2]) {
      expect(await seek(frame)).toBe(true);
      expectShown(frame, ["depth", "cam"]);
    }
    expect(await seek(40)).toBe(true);
    for (const frame of framesFrom(41, 49)) {
      expect(await play(frame)).toBe(true);
      expectShown(frame, ["depth", "cam"]);
    }
  });

  it("starts the playback's requests first, those ahead of the frame shown nearest first, then those behind it, then a crop's, then the background download's", async () => {
    const side = 8;
    const frameBytes = side * side * FLOAT32_BYTES;
    // The worker answers the requests of frames when the test says.
    server.hold("fetchChunk");
    const opening = startRecord(
      { depth: valueView("depth", 300, { side }) },
      {
        persisted: true,
        // A request of one frame, and a background download of 200 frames.
        limits: { requestBytes: frameBytes, backgroundBytesPerView: 200 * frameBytes },
        pixelValues: { depth: FLOAT32_DEPTH },
      },
    );
    await vi.waitFor(() => expect(server.heldRequests("fetchChunk")).toHaveLength(1));
    server.release("fetchChunk", 1);
    await opening;
    await server.idle();
    // Frame 0 alone, then the next two, held at the worker: 2 requests of the view at once.
    expect(server.fetchRanges("depth")).toEqual(["0:1", "1:1", "2:1"]);
    const askedBefore = server.fetches("depth").length;

    // The playhead jumps to frame 100, and an entity card asks for a crop of frame 200.
    primePlaybackPrefetch(100);
    await server.idle();
    void frameCropOf(cropRequest("depth", 200, pixelBox(0, 0, 4, 4)));
    await server.idle();
    // Each answer frees a place, and the request queued first starts.
    for (let answer = 0; answer < 9; answer++) {
      server.release("fetchChunk", 1);
      await server.idle();
    }

    const asked = server.fetchRanges("depth").slice(askedBefore);
    expect(asked.slice(0, 7)).toEqual(["100:1", "101:1", "102:1", "103:1", "99:1", "200:1", "3:1"]);
  });

  it("stops waiting ahead, with false, when frames between the frame shown and the target do not come, though the target does", async () => {
    // The page warns of each request that fails.
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    onTestFinished(() => warn.mockRestore());
    // The request of frames 17 to 24 fails, as an error of the network or of the server fails it.
    server.failFetches("depth", (frameIndex) => frameIndex >= 17 && frameIndex <= 24);
    await openRecord(
      { depth: valueView("depth", 300) },
      {
        persisted: true,
        limits: { requestBytes: 8 * FRAME_BYTES },
        pixelValues: { depth: FLOAT32_DEPTH },
      },
    );
    await server.idle();
    expect(server.fetchRanges("depth")).toContain("17:8");
    const target = 76;
    expect(isFrameReady(target)).toBe(true);
    expect(framesFrom(17, 24).some(isFrameReady)).toBe(false);

    // The playback pauses there, rather than playing on into the frames that do not come and
    // asking for them again at each frame.
    expect(await waitForReadyAheadFrames(0, target)).toBe(false);
    expect(getReadyAheadFrames(0, target)).toBe(16);

    // Once the server answers them, it buffers on.
    server.failFetches("depth", undefined);
    expect(await waitForReadyAheadFrames(0, target)).toBe(true);
    expect(getReadyAheadFrames(0, target)).toBe(target);
  });
});

// ─── Frames kept decoded ────────────────────────────────────────────────────────

describe("each view keeps its decoded frames within its bounds (UI-104)", () => {
  it("keeps the numbers of a value view within its bound beside ordinary views, the frames shown pinned", async () => {
    const decodedBytesPerView = 128 * KIB;
    const ordinaryViews = ["left", "right"];
    await openRecord(
      {
        depth: valueView("depth", 60),
        left: ordinaryView("left", 60),
        right: ordinaryView("right", 60),
      },
      { limits: { decodedBytesPerView }, pixelValues: { depth: FLOAT32_DEPTH } },
    );

    for (const frame of [...framesFrom(1, 40), ...framesFrom(39, 0)]) {
      expect(await play(frame)).toBe(true);
      expectShown(frame, ["depth", ...ordinaryViews]);

      const depth = decodedOf("depth");
      expect(depth.weight - depth.pinnedWeight).toBeLessThanOrEqual(decodedBytesPerView);
      expect(depth.pinned).toEqual([frame]);
      expect(depth.frames).toContain(frame);
      for (const view of ordinaryViews) {
        const kept = decodedOf(view);
        expect(kept.frames.length).toBeLessThanOrEqual(BASE_MEMORY_CACHE_SIZE);
        const shown = idsOf(view).map((id) => Number(id.slice(view.length + 1)));
        expect(kept.pinned).toEqual([...shown].sort((a, b) => a - b));
        for (const bitmap of bitmapsShownBy(view)) expect(bitmap.closed).toBe(false);
      }
    }

    for (const view of ordinaryViews) {
      const decodes = server.decodes(view);
      expect(new Set(decodes).size).toBe(decodes.length);
    }
  });

  it("decodes each value frame once as the playback steps on, where its bound holds fewer frames than it decodes around the frame shown", async () => {
    // As 128 MiB holds 8 frames of 2048 × 2048 float32 numbers.
    const framesHeld = 8;
    const decodedBytesPerView = framesHeld * FRAME_BYTES;
    await openRecord(
      { depth: valueView("depth", 60) },
      {
        persisted: true,
        limits: { decodedBytesPerView, requestBytes: 4 * FRAME_BYTES },
        pixelValues: { depth: FLOAT32_DEPTH },
      },
    );
    await server.idle();

    for (const frame of framesFrom(1, 30)) {
      // Decoded ahead, so that it shows at once.
      expect(decodedOf("depth").frames).toContain(frame);
      expect(await play(frame)).toBe(true);
      await server.idle();
      expectShown(frame, ["depth"]);
      const depth = decodedOf("depth");
      expect(depth.weight - depth.pinnedWeight).toBeLessThanOrEqual(decodedBytesPerView);
    }

    const decodes = server.decodes("depth");
    expect(new Set(decodes).size).toBe(decodes.length);
  });
});

// ─── Frames shown ───────────────────────────────────────────────────────────────

describe("the views show their value frames (UI-93, UI-97, UI-103)", () => {
  it("shows every value frame, stepping, then seeking to frame 30 and back to 2, one entry a view", async () => {
    const views = ["depth", "range"];
    await openRecord({ depth: valueView("depth", 40), range: valueView("range", 40) });

    for (const frame of [...framesFrom(0, 39), 30, 2]) {
      expect(await updateViewAndWait(frame)).toBe(true);
      for (const view of views) {
        expect(idsOf(view)).toEqual([`${view}_${frame}`]);
        expect(imagesPerView.value[view][0].value?.view).toBe(view);
      }
    }
  });

  it("opens the range of a view on a frame when it shows, not when it is decoded ahead", async () => {
    const side = 8;
    const opening = 3;
    const constant = Array.from({ length: side * side }, () => 7);
    const ramp = Array.from({ length: side * side }, (_, at) => at);
    await openRecord(
      {
        depth: valueView("depth", 10, {
          dtype: "uint16",
          side,
          numbers: (frameIndex) => (frameIndex === opening ? ramp : constant),
        }),
      },
      { pixelValues: { depth: { modality: "depth", dtype: "uint16", invalid_values: [0] } } },
    );
    await server.idle();

    expect(decodedOf("depth").frames).toContain(opening);
    expect(displayOf("depth").source).toBe("own");

    expect(await play(opening)).toBe(true);
    expect(displayOf("depth")).toMatchObject({ source: "opened", range: { min: 1, max: 63 } });
  });

  it("sends the pixel values of a view to the worker with their numbers exact (DATA-66)", async () => {
    const topUint64 = 2n ** 64n - 1n;
    await openRecord(
      { counts: valueView("counts", 4, { dtype: "uint64", side: 8 }) },
      {
        pixelValues: {
          counts: { modality: "counts", dtype: "uint64", invalid_values: [topUint64.toString()] },
        },
      },
    );
    await server.idle();

    const contexts = decodeContextsOf("counts");
    expect(contexts.length).toBeGreaterThan(0);
    for (const { pixelValues } of contexts) {
      expect(pixelValues?.invalidValues).toEqual([topUint64]);
      expect(typeof pixelValues?.invalidValues[0]).toBe("bigint");
    }
  });

  it("loads a video whose frame 0 cannot show and records 0 × 0: its view shows it blank", async () => {
    const reason = "'000000.tif' cannot be shown.";
    const count = 10;
    const thermal: TestView = {
      rows: rowsOf("thermal", count, (frameIndex) => ({
        format: "TIFF",
        size: frameIndex === 0 ? null : { width: SIDE, height: SIDE },
      })),
      file: (frameIndex) => {
        if (frameIndex >= count) return undefined;
        return frameIndex === 0
          ? { kind: "unshowable", reason }
          : { kind: "value", dtype: "float32", width: SIDE, height: SIDE };
      },
    };
    await openRecord({ thermal });

    expect(idsOf("thermal")).toEqual(["thermal_0"]);
    const blank = imagesPerView.value.thermal[0].element as unknown as PaintedCanvas;
    // The largest size that the rows of its view record.
    expect([blank.width, blank.height]).toEqual([SIDE, SIDE]);
    expect(valueImageNotices.value).toContainEqual({ view: "thermal", text: reason });

    expect(await play(1)).toBe(true);
    expect(idsOf("thermal")).toEqual(["thermal_1"]);
    expect(valueImageNotices.value).not.toContainEqual({ view: "thermal", text: reason });
  });

  it("shows blank, with its notice, a JPEG frame that the browser cannot decode, frame 0 too, and plays on", async () => {
    const count = 10;
    const refused = [0, 5];
    const reasonOf = (frameIndex: number) =>
      `'${String(frameIndex).padStart(6, "0")}.jpg' cannot be decoded: The source image could not be decoded.`;
    const cam = ordinaryView("cam", count);
    const damaged: TestView = {
      rows: cam.rows,
      file: (frameIndex) =>
        refused.includes(frameIndex)
          ? { kind: "unshowable", reason: reasonOf(frameIndex), fileFormat: "other" }
          : cam.file(frameIndex),
    };
    await openRecord({ cam: damaged });

    expect(idsOf("cam")).toEqual(["cam_0"]);
    const blank = imagesPerView.value.cam[0].element as unknown as PaintedCanvas;
    expect([blank.width, blank.height]).toEqual([SIDE, ORDINARY_HEIGHT]);
    expect(valueImageNotices.value).toContainEqual({ view: "cam", text: reasonOf(0) });

    for (const frame of framesFrom(1, count - 1)) {
      expect(await play(frame)).toBe(true);
      expectShown(frame, ["cam"]);
      const notice = { view: "cam", text: reasonOf(5) };
      if (frame === 5) expect(valueImageNotices.value).toContainEqual(notice);
      else expect(valueImageNotices.value).not.toContainEqual(notice);
    }
    expect(idsOf("cam")).toEqual(["cam_8", "cam_9"]);
  });

  it("shows a value or blank frame alone, and an ordinary frame over the ordinary frame before it, in a view that mixes them", async () => {
    // JPEG frames of 64 × 48, .npy frames of 3 × 2, and a TIFF frame that cannot show, of no size.
    const kinds = ["o", "v", "o", "u", "o", "v", "o", "o", "v"] as const;
    const formats = { o: "JPEG", v: "NPY", u: "TIFF" } as const;
    const sizes: Record<(typeof kinds)[number], FrameSize | null> = {
      o: { width: SIDE, height: ORDINARY_HEIGHT },
      v: { width: 3, height: 2 },
      u: null,
    };
    const mixed: TestView = {
      rows: rowsOf("mixed", kinds.length, (frameIndex) => ({
        format: formats[kinds[frameIndex]],
        size: sizes[kinds[frameIndex]],
      })),
      file: (frameIndex) => {
        switch (kinds[frameIndex]) {
          case "o":
            return { kind: "ordinary", width: SIDE, height: ORDINARY_HEIGHT };
          case "v":
            return { kind: "value", dtype: "float32", width: 3, height: 2 };
          case "u":
            return { kind: "unshowable", reason: `'${frameIndex}.tif' cannot be shown.` };
          default:
            return undefined;
        }
      },
    };
    await openRecord({ mixed });

    const shown = [idsOf("mixed")];
    for (const frame of framesFrom(1, kinds.length - 1)) {
      expect(await play(frame)).toBe(true);
      shown.push(idsOf("mixed"));
    }
    expect(shown).toEqual([
      ["mixed_0"],
      ["mixed_1"],
      ["mixed_2"],
      ["mixed_3"],
      ["mixed_4"],
      ["mixed_5"],
      ["mixed_6"],
      ["mixed_6", "mixed_7"],
      ["mixed_8"],
    ]);
  });

  it("shows every frame of a view that declares a default display range on it, never on a range that it opens by itself (DATA-63)", async () => {
    const side = 4;
    const constant = Array.from({ length: side * side }, () => 7);
    const ramp = Array.from({ length: side * side }, (_, at) => at * 10);
    await openRecord(
      {
        depth: valueView("depth", 6, {
          dtype: "uint16",
          side,
          numbers: (frameIndex) => (frameIndex < 2 ? constant : ramp),
        }),
      },
      {
        pixelValues: {
          depth: { modality: "depth", dtype: "uint16", default_display_range: [100, 900] },
        },
      },
    );

    const onDefault = { source: "default", range: { min: 100, max: 900 } };
    expect(displayOf("depth")).toMatchObject(onDefault);
    for (const frame of framesFrom(1, 5)) {
      expect(await play(frame)).toBe(true);
      expect(displayOf("depth")).toMatchObject(onDefault);
    }
  });

  it("gives a model call the default display range that a view declares as soon as its record opens (UI-105)", async () => {
    const loading = startRecord(
      { depth: valueView("depth", 4, { dtype: "uint16" }), rgb: ordinaryView("rgb", 4) },
      {
        pixelValues: {
          depth: { modality: "depth", dtype: "uint16", default_display_range: [100, 900] },
        },
      },
    );
    // No frame shows yet.
    expect(valueViewDisplays.value).toEqual([]);
    expect(viewCallRangeOf("depth")).toEqual({ min: 100, max: 900 });
    expect(viewCallRangeOf("rgb")).toBeNull();
    await loading;
    expect(viewCallRangeOf("depth")).toEqual({ min: 100, max: 900 });
  });
});

// ─── The crops of frames ────────────────────────────────────────────────────────

/** The crop of an entity card, 36 CSS pixels a side, on a screen of 2 device pixels to one. */
const CARD_FIT: FrameCropFit = { area: "shape", side: 36 };
const PIXEL_RATIO = 2;
/** The inspector's preview. */
const PREVIEW_FIT: FrameCropFit = {
  area: "preview",
  limits: { minSide: PREVIEW_MIN_SIDE, maxWidth: PREVIEW_MAX_WIDTH, maxHeight: PREVIEW_MAX_HEIGHT },
};

/** A box in the pixels of a frame. */
function pixelBox(x: number, y: number, width: number, height: number): ShapeRegion {
  return { box: { x, y, width, height }, normalized: false };
}

/** The crop of a shape on a frame of a view whose rows are `rowsOf`'s. */
function cropRequest(
  view: string,
  frameIndex: number,
  region: ShapeRegion,
  fit: FrameCropFit = CARD_FIT,
): FrameCropRequest {
  return {
    view,
    frameIndex,
    frameId: `${view}-${frameIndex}`,
    region,
    fit,
    pixelRatio: PIXEL_RATIO,
  };
}

/** The numbers of a value frame of the tests: 1000 per frame, plus the pixel's place. */
function frameNumbers(frameIndex: number): number[] {
  return Array.from({ length: SIDE * SIDE }, (_, at) => frameIndex * 1000 + at);
}

function valueCrop(crop: FrameCrop | null): ValueFrameCrop {
  if (crop?.kind !== "value") throw new Error("no crop of a value frame");
  return crop;
}

function ordinaryCrop(crop: FrameCrop | null): OrdinaryFrameCrop {
  if (crop?.kind !== "ordinary") throw new Error("no crop of an ordinary frame");
  return crop;
}

/** The pixel under the center of each pixel of a canvas, as the crop drawn on it takes it. */
function pixelsUnder(start: number, length: number, cells: number): number[] {
  return Array.from({ length: cells }, (_, cell) =>
    Math.floor(start + (cell + PIXEL_CENTER) * (length / cells)),
  );
}

/**
 * The numbers that the canvas of a crop shows, row by row: those of the sample that the crop
 * keeps, as it is drawn on the canvas of its size on the test's screen.
 */
function numbersOnCanvas(crop: ValueFrameCrop): Array<number | bigint | undefined> {
  const width = Math.round(crop.size.width * PIXEL_RATIO);
  const height = Math.round(crop.size.height * PIXEL_RATIO);
  const columns = pixelsUnder(crop.crop.x, crop.crop.width, width);
  const rows = pixelsUnder(crop.crop.y, crop.crop.height, height);
  return rows.flatMap((y) => columns.map((x) => valueAt(crop.shown.image, x, y)));
}

/** The numbers that the canvas of a crop of `rect` on a frame shows, from the whole frame. */
function frameNumbersOnCanvas(
  frameIndex: number,
  rect: { x: number; y: number; width: number; height: number },
  size: FrameSize,
): Array<number | bigint | undefined> {
  const frame = valueImageOf("float32", frameNumbers(frameIndex), SIDE);
  const columns = pixelsUnder(rect.x, rect.width, Math.round(size.width * PIXEL_RATIO));
  const rows = pixelsUnder(rect.y, rect.height, Math.round(size.height * PIXEL_RATIO));
  return rows.flatMap((y) => columns.map((x) => valueAt(frame, x, y)));
}

interface BitmapCut {
  readonly source: FakeBitmap;
  readonly rect: readonly [number, number, number, number];
  readonly options: ImageBitmapOptions | undefined;
  readonly bitmap: FakeBitmap;
}

/** The browser's `createImageBitmap`, which cuts a part of a bitmap, as the crops call it. */
function stubBitmapCuts(): BitmapCut[] {
  const cuts: BitmapCut[] = [];
  vi.stubGlobal(
    "createImageBitmap",
    (
      source: FakeBitmap,
      sx: number,
      sy: number,
      sw: number,
      sh: number,
      options?: ImageBitmapOptions,
    ) => {
      if (source.closed) return Promise.reject(new Error("The source bitmap is closed."));
      const bitmap = new FakeBitmap(options?.resizeWidth ?? sw, options?.resizeHeight ?? sh);
      cuts.push({ source, rect: [sx, sy, sw, sh], options, bitmap });
      return Promise.resolve(bitmap);
    },
  );
  return cuts;
}

describe("the crops of frames that the app decodes itself (UI-93)", () => {
  /** A view of 40 value frames, asked for 4 at a time. */
  const depthVideo = () => valueView("depth", 40, { numbers: frameNumbers });
  const depthOptions: RecordOptions = {
    limits: { requestBytes: 4 * FRAME_BYTES },
    pixelValues: { depth: FLOAT32_DEPTH },
  };

  it("crops frames far from the playhead after its decodes, each frame fetched alone and decoded once, outside the view's cache", async () => {
    await openRecord({ depth: depthVideo() }, depthOptions);
    // The playhead at frame 0, its decode window under way.
    server.hold("decodeFrame");
    await server.idle();
    const playbackDecodes = server.heldRequests("decodeFrame").length;
    expect(playbackDecodes).toBeGreaterThan(0);
    const fetchedBefore = server.fetchRanges("depth").length;

    const asked = [
      cropRequest("depth", 20, pixelBox(2, 4, 16, 12)),
      cropRequest("depth", 25, pixelBox(2, 4, 16, 12)),
      cropRequest("depth", 25, pixelBox(30, 20, 20, 30), PREVIEW_FIT),
      cropRequest("depth", 30, pixelBox(2, 4, 16, 12)),
    ];
    const crops = Promise.all(asked.map(frameCropOf));
    await server.idle();
    // Nothing for the crops while the playback's decodes are under way.
    expect(server.fetchRanges("depth")).toHaveLength(fetchedBefore);
    expect(server.heldRequests("decodeFrame")).toHaveLength(playbackDecodes);

    server.answerAtOnce("decodeFrame");
    const made = (await crops).map(valueCrop);
    await server.idle();

    expect(server.fetchRanges("depth").slice(fetchedBefore)).toEqual(["20:1", "25:1", "30:1"]);
    const decodes = server.decodes("depth");
    expect(decodes.slice(-3)).toEqual([20, 25, 30]);
    expect(decodes.filter((frame) => frame >= 20)).toEqual([20, 25, 30]);
    // After the playback's decodes: the first request of the crops comes after their answers.
    const firstCropRequest = server.events.findIndex(
      (event) =>
        event.kind === "request" &&
        event.request.type === "fetchChunk" &&
        event.request.startFrame === 20,
    );
    const lastPlaybackAnswer = server.events.findLastIndex(
      (event) =>
        event.kind === "answer" &&
        event.request.type === "decodeFrame" &&
        event.request.frame.frameIndex < 20,
    );
    expect(firstCropRequest).toBeGreaterThan(lastPlaybackAnswer);

    // The view keeps its decode window, and none of the frames cropped.
    const kept = decodedOf("depth").frames;
    for (const frame of framesFrom(0, 8)) expect(kept).toContain(frame);
    for (const frame of [20, 25, 30]) expect(kept).not.toContain(frame);

    // Each crop shows the numbers of its frame, exactly, laid out by the size of the frame.
    for (const [at, crop] of made.entries()) {
      const { frameIndex, region } = asked[at];
      expect(crop.shown.view).toBe("depth");
      expect(crop.shown.statistics).toBeDefined();
      const rect = region.box;
      const shownRect = at === 2 ? { x: 26, y: 14, width: 28, height: 42 } : rect;
      expect(numbersOnCanvas(crop)).toEqual(frameNumbersOnCanvas(frameIndex, shownRect, crop.size));
    }
    expect(made[0].size).toEqual({ width: 36, height: 27 });
    expect(made[2].size).toEqual({ width: 120, height: 180 });
    // At most the frame's pixels under each crop.
    expect([made[0].shown.image.width, made[0].shown.image.height]).toEqual([16, 12]);

    // The same crops again come from the crops kept.
    const eventsBefore = server.events.length;
    const again = await Promise.all(asked.map(frameCropOf));
    await server.idle();
    expect(server.events).toHaveLength(eventsBefore);
    expect(again).toEqual(made);
    for (const [at, crop] of again.entries()) expect(crop).toBe(made[at]);
  });

  it("crops the frames asked for while a record opens after its first frames, a first frame from its view", async () => {
    const loading = startRecord({ depth: depthVideo() }, depthOptions);
    // Asked for as the cards of a record that opens ask for them, before its first frames show.
    const box = pixelBox(2, 4, 16, 12);
    const crops = Promise.all([
      frameCropOf(cropRequest("depth", 0, box)),
      frameCropOf(cropRequest("depth", 20, box)),
    ]);
    await loading;
    const [first, far] = (await crops).map(valueCrop);
    await server.idle();

    // Frame 0 alone first, then the frames of the playhead, and only then the frame of the crop.
    expect(server.fetchRanges("depth")).toEqual(["0:1", "1:4", "5:4", "20:1"]);
    // Frame 0 is decoded once, for the playback: its crop comes from the frame that its view shows.
    expect(server.decodes("depth").filter((frame) => frame === 0)).toHaveLength(1);
    expect(numbersOnCanvas(first)).toEqual(frameNumbersOnCanvas(0, box.box, first.size));
    expect(numbersOnCanvas(far)).toEqual(frameNumbersOnCanvas(20, box.box, far.size));
  });

  describe("asks for the frames of crops after the playback's requests and before the background download's (UI-104)", () => {
    const side = 8;
    const frameBytes = side * side * FLOAT32_BYTES;
    const box = pixelBox(0, 0, 4, 4);
    /** Requests of 4 frames, and a background download of 200 frames. */
    const options = (views: readonly string[]): RecordOptions => ({
      persisted: true,
      limits: { requestBytes: 4 * frameBytes, backgroundBytesPerView: 200 * frameBytes },
      pixelValues: Object.fromEntries(views.map((view) => [view, FLOAT32_DEPTH])),
    });
    const ofView = (view: string) => (request: FrameWorkerRequest) =>
      request.type === "fetchChunk" && request.viewName === view;

    /** Open a record of 300 value frames a view, the requests of frames held at the worker. */
    async function openHeld(views: readonly string[]): Promise<void> {
      server.hold("fetchChunk");
      const opening = startRecord(
        Object.fromEntries(views.map((view) => [view, valueView(view, 300, { side })])),
        options(views),
      );
      await vi.waitFor(() => expect(server.heldRequests("fetchChunk")).toHaveLength(views.length));
      server.release("fetchChunk", views.length);
      await opening;
      await server.idle();
      // The playhead's next frames, held at the worker: 2 requests of each view at once.
      for (const view of views) expect(server.fetchRanges(view)).toEqual(["0:1", "1:4", "5:4"]);
    }

    it("though the crop asked for before it waits for the playhead's frames, and never asks for a frame twice", async () => {
      await openHeld(["depth"]);
      // A card asks for a crop of frame 7, which the playhead's second request brings, then
      // another for a crop of frame 30, which nothing asks for.
      const crops = Promise.all([
        frameCropOf(cropRequest("depth", 7, box)),
        frameCropOf(cropRequest("depth", 30, box)),
      ]);
      await server.idle();

      // The place that the playhead's first request frees goes to the crop of frame 30.
      server.release("fetchChunk", 1);
      await server.idle();
      expect(server.fetchRanges("depth")).toEqual(["0:1", "1:4", "5:4", "30:1"]);

      server.answerAtOnce("fetchChunk");
      expect((await crops).map(valueCrop)).toHaveLength(2);
      await server.idle();
      // The background download asks for the frames around frame 30, and not for it again.
      const fetched = fetchedFramesOf("depth");
      expect(fetched).toEqual(expect.arrayContaining(framesFrom(0, 40)));
      expect(fetched).toHaveLength(new Set(fetched).size);
    });

    it("in each view, whatever the crops of another view wait for", async () => {
      await openHeld(["depth", "other"]);
      const crops = Promise.all(
        ["depth", "other"].map((view) => frameCropOf(cropRequest(view, 30, box))),
      );
      await server.idle();

      // The crop of depth's frame 30 takes the place that its playhead's first request frees, and
      // waits for its answer.
      server.release("fetchChunk", 1, ofView("depth"));
      await server.idle();
      expect(server.fetchRanges("depth")).toEqual(["0:1", "1:4", "5:4", "30:1"]);
      // The crop of the other view's frame 30 does not wait for it.
      server.release("fetchChunk", 1, ofView("other"));
      await server.idle();
      expect(server.fetchRanges("other")).toEqual(["0:1", "1:4", "5:4", "30:1"]);

      server.answerAtOnce("fetchChunk");
      expect((await crops).map(valueCrop)).toHaveLength(2);
    });
  });

  it("crops a frame that the view keeps decoded from it, with no request, and leaves it as it was", async () => {
    await openRecord({ depth: depthVideo() }, depthOptions);
    await server.idle();
    const eventsBefore = server.events.length;
    const pinnedBefore = decodedOf("depth").pinned;

    const crop = valueCrop(await frameCropOf(cropRequest("depth", 3, pixelBox(10, 10, 20, 10))));

    expect(server.events).toHaveLength(eventsBefore);
    expect(numbersOnCanvas(crop)).toEqual(
      frameNumbersOnCanvas(3, { x: 10, y: 10, width: 20, height: 10 }, crop.size),
    );
    expect(decodedOf("depth").frames).toContain(3);
    expect(decodedOf("depth").pinned).toEqual(pinnedBefore);
  });

  it("gives no crop of a frame that cannot show, nor of a shape outside its frame, and asks for neither again", async () => {
    const reason = "'000005.tif' cannot be shown.";
    const thermal: TestView = {
      rows: rowsOf("thermal", 20, () => ({ format: "TIFF", size: { width: SIDE, height: SIDE } })),
      file: (frameIndex) => {
        if (frameIndex >= 20) return undefined;
        return frameIndex === 15
          ? { kind: "unshowable", reason }
          : { kind: "value", dtype: "float32", width: SIDE, height: SIDE };
      },
    };
    await openRecord({ thermal }, { limits: { requestBytes: 4 * FRAME_BYTES } });
    await server.idle();

    expect(await frameCropOf(cropRequest("thermal", 15, pixelBox(1, 1, 8, 8)))).toBeNull();
    // A box past the frame's file, which the row's size could not tell.
    expect(await frameCropOf(cropRequest("thermal", 16, pixelBox(SIDE, 0, 8, 8)))).toBeNull();
    await server.idle();
    const decodes = server.decodes("thermal").filter((frame) => frame >= 15);
    expect(decodes).toEqual([15, 16]);
    expect(frameCropsKept().count).toBe(2);

    const eventsBefore = server.events.length;
    expect(await frameCropOf(cropRequest("thermal", 15, pixelBox(1, 1, 8, 8)))).toBeNull();
    expect(await frameCropOf(cropRequest("thermal", 16, pixelBox(SIDE, 0, 8, 8)))).toBeNull();
    await server.idle();
    expect(server.events).toHaveLength(eventsBefore);
  });

  it("crops an ordinary frame as a bitmap of the part under the crop, and lets the frame decoded for it go", async () => {
    const cuts = stubBitmapCuts();
    // 600 frames: the playback asks for the first 384.
    await openRecord({ cam: ordinaryView("cam", 600) });
    await server.idle();
    expect(fetchedFramesOf("cam")).not.toContain(500);

    const shownCrop = ordinaryCrop(
      await frameCropOf(cropRequest("cam", 0, pixelBox(8, 4, 32, 16))),
    );
    const farCrop = ordinaryCrop(
      await frameCropOf(cropRequest("cam", 500, pixelBox(8, 4, 32, 16))),
    );
    await server.idle();

    expect(cuts).toHaveLength(2);
    // The frame shown, cut where it is: it stays open, and shown.
    const [fromShown, fromFar] = cuts;
    expect(fromShown.source).toBe(bitmapsShownBy("cam").at(-1));
    expect(fromShown.source.closed).toBe(false);
    // The whole pixels under the crop, at the scale of its canvas: 36 × 18 CSS pixels at 2.
    expect(fromShown.rect).toEqual([8, 4, 32, 16]);
    expect(fromShown.options).toMatchObject({ resizeWidth: 32, resizeHeight: 16 });
    expect(shownCrop.size).toEqual({ width: 36, height: 18 });
    expect(shownCrop.image).toMatchObject({ kind: "ordinary", view: "cam", width: 32, height: 16 });
    expect(shownCrop.crop).toEqual({ x: 0, y: 0, width: 32, height: 16 });

    // A frame far from the playhead: fetched alone, decoded for the crop, then let go.
    expect(server.fetchRanges("cam").at(-1)).toBe("500:1");
    expect(server.decodes("cam").filter((frame) => frame === 500)).toHaveLength(1);
    expect(fromFar.source.closed).toBe(true);
    expect(fromFar.bitmap.closed).toBe(false);
    expect(farCrop.image.element).toBe(fromFar.bitmap);
    expect(decodedOf("cam").frames).not.toContain(500);
  });

  it("keeps its crops within their bound, and closes the bitmaps of those that leave", async () => {
    const cuts = stubBitmapCuts();
    // A crop of 32 × 16 pixels weighs 2 KiB: 4 of them fit in 8 KiB.
    await openRecord({ cam: ordinaryView("cam", 20) }, { limits: { cropBytes: 8 * KIB } });
    await server.idle();

    const crops: OrdinaryFrameCrop[] = [];
    for (const frame of framesFrom(0, 9)) {
      crops.push(
        ordinaryCrop(await frameCropOf(cropRequest("cam", frame, pixelBox(8, 4, 32, 16)))),
      );
      expect(frameCropsKept().weight).toBeLessThanOrEqual(8 * KIB);
    }
    expect(frameCropsKept().count).toBe(4);
    // The 6 crops made first left, their bitmaps closed; the last 4 stay.
    const closed = cuts.map(({ bitmap }) => bitmap.closed);
    expect(closed).toEqual(framesFrom(0, 9).map((frame) => frame < 6));
    expect(crops.at(-1)?.image.element).toBe(cuts.at(-1)?.bitmap);
  });

  it("gives no crop of a frame of another record, and none to a crop asked for while its record closes", async () => {
    await openRecord({ depth: depthVideo() }, depthOptions);
    await server.idle();
    const eventsBefore = server.events.length;
    const otherRecord = { ...cropRequest("depth", 3, pixelBox(1, 1, 8, 8)), frameId: "other-3" };
    expect(await frameCropOf(otherRecord)).toBeNull();
    expect(await frameCropOf(cropRequest("nowhere", 3, pixelBox(1, 1, 8, 8)))).toBeNull();
    expect(server.events).toHaveLength(eventsBefore);

    server.hold("fetchChunk");
    const pending = frameCropOf(cropRequest("depth", 30, pixelBox(1, 1, 8, 8)));
    await server.idle();
    expect(server.heldRequests("fetchChunk")).toContainEqual(
      expect.objectContaining({ startFrame: 30, batchSize: 1 }),
    );
    endVideoFrames();
    expect(await pending).toBeNull();
    expect(frameCropsKept()).toEqual({ count: 0, weight: 0 });
  });
});

// ─── The worker of a record ─────────────────────────────────────────────────────

describe("the worker of a record removes its frames when the record closes", () => {
  it("ends the session of a record before its worker stops, and starts the next one at once", async () => {
    await openRecord({ cam: ordinaryView("cam", 10) }, { persisted: true });
    await server.idle();
    const [first] = server.workers;
    server.hold("endSession");

    await openRecord({ cam: ordinaryView("cam", 10) }, { record: "next", persisted: true });

    expect(server.workers).toHaveLength(2);
    const [, second] = server.workers;
    expect(historyOf(first).at(-1)).toBe("request endSession");
    expect(first.terminated).toBe(false);
    expect(historyOf(second)[0]).toBe("request initSession");
    expect(idsOf("cam")).toEqual(["cam_0"]);

    server.answerAtOnce("endSession");
    await server.idle();
    expect(historyOf(first).slice(-3)).toEqual([
      "request endSession",
      "answer endSession",
      "terminate",
    ]);
    expect(second.terminated).toBe(false);
  });

  it("stops a worker that does not answer the end of its session after the timeout", async () => {
    await openRecord({ cam: ordinaryView("cam", 10) });
    await server.idle();
    const [worker] = server.workers;
    server.hold("endSession");
    vi.useFakeTimers();

    endVideoFrames();
    expect(historyOf(worker).at(-1)).toBe("request endSession");
    vi.advanceTimersByTime(WORKER_RETIRE_TIMEOUT_MS - 1);
    expect(worker.terminated).toBe(false);
    vi.advanceTimersByTime(1);
    expect(worker.terminated).toBe(true);
  });

  it("lets every frame go when the workspace closes", async () => {
    await openRecord({ depth: valueView("depth", 20), cam: ordinaryView("cam", 20) });
    expect(await play(1)).toBe(true);
    await server.idle();
    const [worker] = server.workers;
    const numbers = numbersShownBy("depth");
    const bitmaps = bitmapsShownBy("cam");
    expect(bitmaps.length).toBeGreaterThan(0);

    endVideoFrames();
    await server.idle();

    expect(historyOf(worker).slice(-3)).toEqual([
      "request endSession",
      "answer endSession",
      "terminate",
    ]);
    expect(imagesPerView.value).toEqual({});
    expect(viewFramesSeen.value).toEqual({});
    expect(valueViewDisplays.value).toEqual([]);
    expect(decodedFramesOf("depth")).toBeUndefined();
    for (const bitmap of bitmaps) expect(bitmap.closed).toBe(true);
    collectGarbage();
    expect(numbers.deref()).toBeUndefined();
  });
});
