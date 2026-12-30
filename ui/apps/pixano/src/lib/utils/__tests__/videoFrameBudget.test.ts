/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  GIB,
  KIB,
  MIB,
  NETWORK_BATCH_SIZE,
  UNKNOWN_FRAME_PIXELS,
  VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW,
  VALUE_FRAMES_MEMORY_BUFFER_BYTES,
  VALUE_FRAMES_REQUEST_MAX_BYTES,
} from "$lib/constants/videoFrameConstants";
import {
  blankFrameSizeOf,
  DEFAULT_FRAME_CHUNK_LIMITS,
  formatClassOf,
  frameCropKindOf,
  frameNumberBytesOf,
  framePixelsOf,
  frameSourceAt,
  frameWeightOf,
  largestRecordedSizeOf,
  memoryBufferFramesOf,
  nextBackgroundChunk,
  noFramesSeen,
  noteFrameSeen,
  planFrameChunks,
  prefetchTriggerReached,
  videoFrameSourcesOf,
  viewFrameWeights,
  warmDecodeWindowOf,
  type DecodedFrameSummary,
  type FrameChunk,
  type FrameChunkPlan,
  type FrameFormatClass,
  type FrameSize,
  type VideoFrameSource,
  type ViewFramesSeen,
} from "$lib/utils/videoFrameBudget";
import type { PixelType } from "$lib/valueImages/valueImage";

// The weights of the frames of a video before they are read, and the requests that they make
// (UI-104): today a request asks for 128 frames, whatever they weigh, in chunks aligned on 128.

/** Today's chunks (`chunkForFrame`, `getChunkRange`, `ui/apps/pixano/src/lib/utils/videoOperations.ts`). */
const todayChunkForFrame = (frameIndex: number): number =>
  Math.floor(frameIndex / NETWORK_BATCH_SIZE);
function todayGetChunkRange(chunkIndex: number, totalFrames: number): FrameChunk | undefined {
  if (totalFrames <= 0) return undefined;
  const startFrame = chunkIndex * NETWORK_BATCH_SIZE;
  if (startFrame >= totalFrames || chunkIndex < 0) return undefined;
  return { startFrame, batchSize: Math.min(NETWORK_BATCH_SIZE, totalFrames - startFrame) };
}
/** Today's trigger of the playback's prefetch (`primePlaybackPrefetch`). */
const todayPrefetchTriggered = (anchor: number): boolean =>
  !(anchor % NETWORK_BATCH_SIZE < Math.floor(NETWORK_BATCH_SIZE * 0.25));

const SIZE_640: FrameSize = { width: 640, height: 480 };
const SIZE_1080: FrameSize = { width: 1920, height: 1080 };
/** The bytes of a 1920 × 1080 frame of 4-byte numbers. */
const FULL_HD_FLOAT32 = 1920 * 1080 * 4;

function sourceOf(
  frameIndex: number,
  formatClass: FrameFormatClass,
  recorded: FrameSize | null = SIZE_640,
  view = "depth",
): VideoFrameSource {
  return {
    view,
    frameIndex,
    id: `${view}-${frameIndex}`,
    fileName: `frame_${frameIndex}`,
    formatClass,
    recorded,
  };
}

function sourcesOf(
  count: number,
  formatClass: FrameFormatClass,
  recorded: FrameSize | null = SIZE_640,
): VideoFrameSource[] {
  return Array.from({ length: count }, (_, frameIndex) =>
    sourceOf(frameIndex, formatClass, recorded),
  );
}

const valueFrame = (
  dtype: PixelType,
  fileFormat: FrameFormatClass,
  size: FrameSize | null = SIZE_640,
): DecodedFrameSummary => ({ kind: "value", fileFormat, dtype, size });
const ordinaryFrame = (
  fileFormat: FrameFormatClass,
  size: FrameSize | null = SIZE_640,
): DecodedFrameSummary => ({ kind: "ordinary", fileFormat, dtype: null, size });
const unshowableFrame = (fileFormat: FrameFormatClass): DecodedFrameSummary => ({
  kind: "unshowable",
  fileFormat,
  dtype: null,
  size: null,
});

/**
 * What a view has shown once it has decoded these frames, each on a row of this class that records
 * the size of its file, or 640 × 480 for a file of no size.
 */
function seenAfter(
  ...frames: ReadonlyArray<readonly [FrameFormatClass, DecodedFrameSummary]>
): ViewFramesSeen {
  return frames.reduce(
    (seen, [formatClass, frame], at) =>
      noteFrameSeen(seen, sourceOf(at, formatClass, frame.size ?? SIZE_640), frame),
    noFramesSeen,
  );
}

/** A generator of the same numbers at each run, from a seed. */
function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 2 ** 32;
  };
}

const weightOfChunk = (plan: FrameChunkPlan, chunk: FrameChunk): number =>
  plan.weights
    .slice(chunk.startFrame, chunk.startFrame + chunk.batchSize)
    .reduce((sum, weight) => sum + weight, 0);

/** That the chunks of a plan hold each frame once, in order, and that its lookups agree with them. */
function expectTiles(plan: FrameChunkPlan): void {
  const starts = plan.chunks.map((chunk) => chunk.startFrame);
  const ends = plan.chunks.map((chunk) => chunk.startFrame + chunk.batchSize);
  expect(starts).toEqual(plan.chunks.length === 0 ? [] : [0, ...ends.slice(0, -1)]);
  expect(ends.at(-1) ?? 0).toBe(plan.totalFrames);
  expect(
    plan.chunks.every((chunk) => chunk.batchSize >= 1 && chunk.batchSize <= plan.maxFrames),
  ).toBe(true);
  expect(plan.chunks.every((chunk, index) => plan.rangeOf(index) === chunk)).toBe(true);
  const owners = plan.chunks.flatMap((chunk, index) =>
    new Array<number>(chunk.batchSize).fill(index),
  );
  expect(Array.from({ length: plan.totalFrames }, (_, frame) => plan.chunkOf(frame))).toEqual(
    owners,
  );
  expect(plan.chunkOf(-1)).toBe(-1);
  expect(plan.chunkOf(plan.totalFrames)).toBe(plan.chunks.length);
  expect(plan.rangeOf(-1)).toBeUndefined();
  expect(plan.rangeOf(plan.chunks.length)).toBeUndefined();
}

describe("formatClassOf", () => {
  it.each([
    ["NPY", "NPY"],
    ["npy", "NPY"],
    ["PNG", "PNG"],
    ["png", "PNG"],
    ["TIFF", "TIFF"],
    ["tiff", "TIFF"],
    ["TIF", "TIFF"],
    ["tif", "TIFF"],
    ["JPEG", "other"],
    ["jpg", "other"],
    ["WEBP", "other"],
    ["", "other"],
    [undefined, "other"],
    [null, "other"],
  ] as const)("classes the format %j of a row as %s", (format, formatClass) => {
    expect(formatClassOf(format)).toBe(formatClass);
  });
});

describe("videoFrameSourcesOf", () => {
  it("sorts the frames of each view by index, names their files, and records no size for 0 × 0", () => {
    const rows = [
      {
        id: "f2",
        data: {
          frame_index: 2,
          url: "media/clip/frame_002.npy",
          width: 0,
          height: 0,
          format: "NPY",
        },
      },
      {
        id: "f0",
        data: {
          frame_index: "0",
          url: "media/clip/frame_000.npy",
          width: 640,
          height: 480,
          format: "npy",
        },
      },
      {
        id: "f1",
        data: {
          frame_index: 1,
          url: "/datasets/d/views/f1/blob",
          width: 640,
          height: 480,
          format: "PNG",
        },
      },
    ];
    const sources = videoFrameSourcesOf({ depth: rows, rgb: [] });

    expect(Object.keys(sources)).toEqual(["depth", "rgb"]);
    expect(sources.rgb).toEqual([]);
    expect(sources.depth).toEqual([
      {
        view: "depth",
        frameIndex: 0,
        id: "f0",
        fileName: "frame_000.npy",
        formatClass: "NPY",
        recorded: { width: 640, height: 480 },
      },
      {
        view: "depth",
        frameIndex: 1,
        id: "f1",
        // A frame stored in the dataset, served by its `/blob` route, is named by its row.
        fileName: "image f1",
        formatClass: "PNG",
        recorded: { width: 640, height: 480 },
      },
      {
        view: "depth",
        frameIndex: 2,
        id: "f2",
        fileName: "frame_002.npy",
        formatClass: "NPY",
        recorded: null,
      },
    ]);
  });

  it("leaves out a row with no whole index, and a second row of one index", () => {
    const row = (id: string, frame_index: number | string) => ({
      id,
      data: { frame_index, url: `${id}.png`, width: 4, height: 4, format: "PNG" },
    });
    const sources = videoFrameSourcesOf({
      view: [row("a", 1), row("b", "x"), row("c", 1.5), row("d", -1), row("e", 1), row("f", 0)],
    });
    expect(sources.view.map((source) => [source.frameIndex, source.id])).toEqual([
      [0, "f"],
      [1, "a"],
    ]);
  });
});

describe("frameSourceAt and largestRecordedSizeOf", () => {
  it("finds a frame by its index, with or without gaps between indexes", () => {
    const sources = [0, 1, 2, 5, 9].map((frameIndex) => sourceOf(frameIndex, "NPY"));
    for (const source of sources) expect(frameSourceAt(sources, source.frameIndex)).toBe(source);
    for (const missing of [-1, 3, 4, 6, 10, 1.5, Number.NaN]) {
      expect(frameSourceAt(sources, missing)).toBeUndefined();
    }
  });

  it("gives the largest recorded size by its pixels, or null when no row records one", () => {
    expect(largestRecordedSizeOf([sourceOf(0, "NPY", null)])).toBeNull();
    expect(
      largestRecordedSizeOf([
        sourceOf(0, "NPY", { width: 100, height: 10 }),
        sourceOf(1, "NPY", null),
        sourceOf(2, "NPY", { width: 40, height: 40 }),
        sourceOf(3, "NPY", { width: 1600, height: 1 }),
      ]),
    ).toEqual({ width: 40, height: 40 });
  });
});

describe("the weight of a frame before it is read", () => {
  it("weighs a number of an NPY row 8 bytes, then the widest number shown: 4 after a float32 frame", () => {
    expect(frameNumberBytesOf("NPY", noFramesSeen, null)).toBe(8);
    expect(frameNumberBytesOf("NPY", seenAfter(["NPY", valueFrame("float32", "NPY")]), null)).toBe(
      4,
    );
    // A wider number shown later raises it; a narrower one does not lower it.
    const seen = seenAfter(
      ["NPY", valueFrame("float32", "NPY")],
      ["NPY", valueFrame("float64", "NPY")],
      ["NPY", valueFrame("uint8", "NPY")],
    );
    expect(frameNumberBytesOf("NPY", seen, null)).toBe(8);
    // An ordinary or unshowable file on an NPY row teaches nothing of its numbers.
    expect(
      frameNumberBytesOf(
        "NPY",
        seenAfter(["NPY", ordinaryFrame("other")], ["NPY", unshowableFrame("NPY")]),
        null,
      ),
    ).toBe(8);
  });

  it("weighs a number of a PNG row 2 bytes, none once an ordinary PNG has shown, 2 after a uint16 one", () => {
    expect(frameNumberBytesOf("PNG", noFramesSeen, null)).toBe(2);
    const ordinary = seenAfter(["PNG", ordinaryFrame("PNG")]);
    expect(frameNumberBytesOf("PNG", ordinary, null)).toBe(0);
    expect(
      frameNumberBytesOf(
        "PNG",
        noteFrameSeen(ordinary, sourceOf(1, "PNG"), valueFrame("uint16", "PNG")),
        null,
      ),
    ).toBe(2);
    expect(frameNumberBytesOf("PNG", seenAfter(["PNG", valueFrame("uint16", "PNG")]), null)).toBe(
      2,
    );
  });

  it("weighs a number of a TIFF row 8 bytes, none once an ordinary TIFF has shown, 4 after a float32 one", () => {
    expect(frameNumberBytesOf("TIFF", noFramesSeen, null)).toBe(8);
    const ordinary = seenAfter(["TIFF", ordinaryFrame("TIFF")]);
    expect(frameNumberBytesOf("TIFF", ordinary, null)).toBe(0);
    expect(
      frameNumberBytesOf(
        "TIFF",
        noteFrameSeen(ordinary, sourceOf(1, "TIFF"), valueFrame("float32", "TIFF")),
        null,
      ),
    ).toBe(4);
    // A file that the app cannot show, such as a color TIFF of floats, is not an ordinary one.
    expect(frameNumberBytesOf("TIFF", seenAfter(["TIFF", unshowableFrame("TIFF")]), null)).toBe(8);
  });

  it("weighs nothing for a JPEG row, unless such rows have shown a value image", () => {
    expect(frameNumberBytesOf("other", noFramesSeen, null)).toBe(0);
    expect(frameNumberBytesOf("other", noFramesSeen, "uint16")).toBe(0);
    expect(frameNumberBytesOf("other", seenAfter(["other", ordinaryFrame("other")]), null)).toBe(0);
    // A row that says JPEG while its file is a `.npy` (DATA-64).
    expect(
      frameNumberBytesOf("other", seenAfter(["other", valueFrame("float32", "NPY")]), null),
    ).toBe(4);
  });

  it("weighs a number in a view that declares uint16 2 bytes, or the widest shown if wider", () => {
    for (const formatClass of ["NPY", "PNG", "TIFF"] as const) {
      expect(frameNumberBytesOf(formatClass, noFramesSeen, "uint16")).toBe(2);
      expect(
        frameNumberBytesOf(
          formatClass,
          seenAfter([formatClass, ordinaryFrame(formatClass)]),
          "uint16",
        ),
      ).toBe(2);
      // A frame of another type than the declared one (UI-108).
      expect(
        frameNumberBytesOf(
          formatClass,
          seenAfter([formatClass, valueFrame("float32", formatClass)]),
          "uint16",
        ),
      ).toBe(4);
    }
    expect(frameNumberBytesOf("PNG", noFramesSeen, "uint8")).toBe(1);
  });

  it("weighs the pixels that the row records times the bytes of a number", () => {
    const seen = seenAfter(["NPY", valueFrame("float32", "NPY")]);
    expect(frameWeightOf(sourceOf(3, "NPY", SIZE_640), seen, null)).toBe(640 * 480 * 4);
    expect(frameWeightOf(sourceOf(3, "PNG", SIZE_640), noFramesSeen, null)).toBe(640 * 480 * 2);
    expect(frameWeightOf(sourceOf(3, "other", SIZE_640), noFramesSeen, null)).toBe(0);
  });

  it("raises the pixels of every frame of a view by 6.75 once a 1920 × 1080 file shows on a 640 × 480 row", () => {
    const seen = noteFrameSeen(
      noFramesSeen,
      sourceOf(5, "NPY", SIZE_640),
      valueFrame("float32", "NPY", SIZE_1080),
    );
    expect(seen.filePixelsRatio).toBe(6.75);
    expect(framePixelsOf(sourceOf(7, "NPY", SIZE_640), seen)).toBe(640 * 480 * 6.75);
    expect(frameWeightOf(sourceOf(7, "NPY", SIZE_640), seen, null)).toBe(1920 * 1080 * 4);
    expect(frameWeightOf(sourceOf(8, "PNG", SIZE_640), seen, null)).toBe(1920 * 1080 * 2);
    // A smaller file never lowers the weights of its view.
    const smaller = noteFrameSeen(
      seen,
      sourceOf(9, "NPY", SIZE_640),
      valueFrame("float32", "NPY", { width: 3, height: 2 }),
    );
    expect(smaller.filePixelsRatio).toBe(6.75);
    expect(
      noteFrameSeen(
        noFramesSeen,
        sourceOf(0, "NPY", SIZE_640),
        valueFrame("float32", "NPY", { width: 3, height: 2 }),
      ).filePixelsRatio,
    ).toBe(1);
  });

  it("weighs a frame whose row records no size as the largest file shown, else more than a request takes", () => {
    const sizeless = sourceOf(2, "NPY", null);
    expect(framePixelsOf(sizeless, noFramesSeen)).toBe(UNKNOWN_FRAME_PIXELS);
    expect(frameWeightOf(sizeless, noFramesSeen, null)).toBeGreaterThan(
      VALUE_FRAMES_REQUEST_MAX_BYTES,
    );
    // The smallest number makes it heavier than a request too.
    expect(frameWeightOf(sourceOf(2, "PNG", null), noFramesSeen, "uint8")).toBeGreaterThan(
      VALUE_FRAMES_REQUEST_MAX_BYTES,
    );
    const seen = seenAfter(
      ["NPY", valueFrame("float32", "NPY", { width: 64, height: 64 })],
      ["NPY", valueFrame("float32", "NPY", { width: 32, height: 32 })],
    );
    expect(seen.largestFilePixels).toBe(64 * 64);
    expect(frameWeightOf(sizeless, seen, null)).toBe(64 * 64 * 4);
  });

  it("gives back the same record when a frame teaches nothing new, so that a view is planned again only on a change", () => {
    const seen = seenAfter(["NPY", valueFrame("float32", "NPY")]);
    expect(noteFrameSeen(seen, sourceOf(4, "NPY"), valueFrame("float32", "NPY"))).toBe(seen);
    expect(noteFrameSeen(seen, sourceOf(4, "NPY"), valueFrame("uint8", "NPY"))).toBe(seen);
    expect(noteFrameSeen(seen, sourceOf(4, "NPY"), unshowableFrame("NPY"))).toBe(seen);
    expect(noteFrameSeen(seen, sourceOf(4, "NPY"), valueFrame("float64", "NPY"))).not.toBe(seen);
    expect(noteFrameSeen(seen, sourceOf(4, "PNG"), ordinaryFrame("PNG"))).not.toBe(seen);
    // What a view had shown stays as it was.
    expect(seen.byClass.NPY.widestNumberBytes).toBe(4);
    expect(noFramesSeen.byClass.NPY.widestNumberBytes).toBe(0);
  });

  it("gives each frame of a view its weight, and 0 where the view holds no frame", () => {
    const sources = [sourceOf(0, "other"), sourceOf(1, "NPY"), sourceOf(3, "NPY", null)];
    expect(viewFrameWeights(sources, 5, noFramesSeen, null)).toEqual([
      0,
      640 * 480 * 8,
      0,
      UNKNOWN_FRAME_PIXELS * 8,
      0,
    ]);
    expect(viewFrameWeights(sources, 2, noFramesSeen, null)).toEqual([0, 640 * 480 * 8]);
    expect(viewFrameWeights(sources, 0, noFramesSeen, null)).toEqual([]);
  });
});

describe("planFrameChunks", () => {
  it.each([1, 127, 128, 129, 1000])(
    "plans %i frames that weigh nothing in today's chunks of 128",
    (totalFrames) => {
      const plan = planFrameChunks(new Array<number>(totalFrames).fill(0));
      expect(plan.byWeight).toBe(false);
      expect(plan.heaviestWeight).toBe(0);
      const frames = Array.from({ length: totalFrames }, (_, frame) => frame);
      expect(frames.map((frame) => plan.chunkOf(frame))).toEqual(frames.map(todayChunkForFrame));
      const chunkCount = Math.ceil(totalFrames / NETWORK_BATCH_SIZE);
      for (let chunk = -1; chunk <= chunkCount + 1; chunk++) {
        expect(plan.rangeOf(chunk)).toEqual(todayGetChunkRange(chunk, totalFrames));
      }
      expect(plan.chunks).toHaveLength(chunkCount);
      expectTiles(plan);
      // Planned by count, the chunks asked for change nothing.
      expect(
        planFrameChunks(new Array<number>(totalFrames).fill(0), DEFAULT_FRAME_CHUNK_LIMITS, [
          { startFrame: 0, batchSize: 1 },
        ]).chunks,
      ).toEqual(plan.chunks);
    },
  );

  it("plans a JPEG video, whose frames weigh nothing, by count", () => {
    const sources = sourcesOf(300, "other");
    const seen = seenAfter(["other", ordinaryFrame("other")]);
    const plan = planFrameChunks(viewFrameWeights(sources, 300, seen, null));
    expect(plan.byWeight).toBe(false);
    expect(plan.chunks.map((chunk) => chunk.batchSize)).toEqual([128, 128, 44]);
  });

  it("plans an 8-bit PNG video by count once its frame 0 shows as an ordinary image", () => {
    const sources = sourcesOf(300, "PNG");
    expect(planFrameChunks(viewFrameWeights(sources, 300, noFramesSeen, null)).byWeight).toBe(true);
    const seen = seenAfter(["PNG", ordinaryFrame("PNG")]);
    expect(planFrameChunks(viewFrameWeights(sources, 300, seen, null)).byWeight).toBe(false);
  });

  it("asks for 8 frames of 1920 × 1080 float32, 109 of 640 × 480 uint16, and 128 of 640 × 480 uint8 at once", () => {
    const cases = [
      {
        sources: sourcesOf(300, "NPY", SIZE_1080),
        seen: seenAfter(["NPY", valueFrame("float32", "NPY", SIZE_1080)]),
        declared: null,
        frames: 8,
      },
      {
        sources: sourcesOf(300, "PNG", SIZE_640),
        seen: seenAfter(["PNG", valueFrame("uint16", "PNG", SIZE_640)]),
        declared: null,
        frames: 109,
      },
      {
        sources: sourcesOf(300, "PNG", SIZE_640),
        seen: seenAfter(["PNG", valueFrame("uint8", "PNG", SIZE_640)]),
        declared: "uint8" as const,
        frames: 128,
      },
    ];
    for (const { sources, seen, declared, frames } of cases) {
      const plan = planFrameChunks(viewFrameWeights(sources, sources.length, seen, declared));
      expect(plan.byWeight).toBe(true);
      expect(plan.chunks.slice(0, -1).every((chunk) => chunk.batchSize === frames)).toBe(true);
      for (const chunk of plan.chunks) {
        expect(weightOfChunk(plan, chunk)).toBeLessThanOrEqual(VALUE_FRAMES_REQUEST_MAX_BYTES);
      }
      expectTiles(plan);
    }
    // One frame more than 8 of 1920 × 1080 float32 is over the bound.
    expect(9 * FULL_HD_FLOAT32).toBeGreaterThan(VALUE_FRAMES_REQUEST_MAX_BYTES);
  });

  it("asks alone for a frame heavier than the bound, and for frames of no size before any shows", () => {
    const plan = planFrameChunks([10, 10, 100, 10, 10, 0, 0], { maxBytes: 50, maxFrames: 128 });
    expect(plan.chunks).toEqual([
      { startFrame: 0, batchSize: 2 },
      { startFrame: 2, batchSize: 1 },
      { startFrame: 3, batchSize: 4 },
    ]);

    const sizeless = sourcesOf(5, "NPY", null);
    const unknown = planFrameChunks(viewFrameWeights(sizeless, 5, noFramesSeen, null));
    expect(unknown.chunks.map((chunk) => chunk.batchSize)).toEqual([1, 1, 1, 1, 1]);
    const known = planFrameChunks(
      viewFrameWeights(
        sizeless,
        5,
        seenAfter(["NPY", valueFrame("float32", "NPY", SIZE_640)]),
        null,
      ),
    );
    expect(known.chunks.map((chunk) => chunk.batchSize)).toEqual([5]);
  });

  it("counts frames as well as weight: at most 128 frames, whatever they weigh", () => {
    const plan = planFrameChunks(new Array<number>(300).fill(1));
    expect(plan.chunks.map((chunk) => chunk.batchSize)).toEqual([128, 128, 44]);
    const small = planFrameChunks(new Array<number>(10).fill(1), { maxBytes: 1000, maxFrames: 4 });
    expect(small.chunks.map((chunk) => chunk.batchSize)).toEqual([4, 4, 2]);
  });

  it("keeps the chunks asked for and cuts the frames between them by the new weights", () => {
    const limits = { maxBytes: 30, maxFrames: 128 };
    const first = planFrameChunks(new Array<number>(20).fill(10), limits, [
      { startFrame: 0, batchSize: 1 },
    ]);
    expect(first.chunks.slice(0, 4)).toEqual([
      { startFrame: 0, batchSize: 1 },
      { startFrame: 1, batchSize: 3 },
      { startFrame: 4, batchSize: 3 },
      { startFrame: 7, batchSize: 3 },
    ]);
    // Frames turn out to weigh twice as much: the chunks asked for stay, the others are cut again.
    const asked = [first.chunks[0], first.chunks[1], first.chunks[3]];
    const second = planFrameChunks(new Array<number>(20).fill(20), limits, asked);
    expect(second.chunks.slice(0, 6)).toEqual([
      { startFrame: 0, batchSize: 1 },
      { startFrame: 1, batchSize: 3 },
      { startFrame: 4, batchSize: 1 },
      { startFrame: 5, batchSize: 1 },
      { startFrame: 6, batchSize: 1 },
      { startFrame: 7, batchSize: 3 },
    ]);
    expect(second.chunks.slice(6).every((chunk) => chunk.batchSize === 1)).toBe(true);
    expectTiles(second);
  });

  it("keeps of the chunks asked for only those within the frames, the first of those that overlap", () => {
    const plan = planFrameChunks(new Array<number>(10).fill(1), { maxBytes: 4, maxFrames: 128 }, [
      { startFrame: 2, batchSize: 2 },
      { startFrame: 3, batchSize: 3 },
      { startFrame: 0, batchSize: 1 },
      { startFrame: 0, batchSize: 2 },
      { startFrame: 8, batchSize: 5 },
      { startFrame: -1, batchSize: 2 },
      { startFrame: 6, batchSize: 0 },
    ]);
    expect(plan.chunks).toEqual([
      { startFrame: 0, batchSize: 2 },
      { startFrame: 2, batchSize: 2 },
      { startFrame: 4, batchSize: 4 },
      { startFrame: 8, batchSize: 2 },
    ]);
  });

  it("holds each frame in exactly one chunk, in order, for any weights and chunks asked for", () => {
    const random = seeded(217);
    for (let run = 0; run < 100; run++) {
      const totalFrames = 1 + Math.floor(random() * 400);
      const maxBytes = 1 + Math.floor(random() * 1000);
      const maxFrames = 1 + Math.floor(random() * 130);
      const weights = Array.from({ length: totalFrames }, () =>
        random() < 0.2 ? 0 : Math.floor(random() * maxBytes * 1.5),
      );
      const limits = { maxBytes, maxFrames };
      const earlier = planFrameChunks(weights, limits);
      const asked = earlier.chunks.filter(() => random() < 0.3);
      const heavier = weights.map((weight) => weight * (1 + Math.floor(random() * 3)));
      const later = planFrameChunks(heavier, limits, asked);
      for (const plan of [earlier, later]) {
        expectTiles(plan);
        if (!plan.byWeight) continue;
        // Within the bound, but a frame alone and a chunk kept as it was asked for.
        const kept = plan === later ? asked : [];
        for (const chunk of plan.chunks) {
          const asAsked = kept.some(
            (one) => one.startFrame === chunk.startFrame && one.batchSize === chunk.batchSize,
          );
          if (chunk.batchSize === 1 || asAsked) continue;
          expect(weightOfChunk(plan, chunk)).toBeLessThanOrEqual(maxBytes);
        }
      }
      if (later.byWeight) {
        for (const chunk of asked) expect(later.chunks).toContainEqual(chunk);
      }
    }
  });

  it("gives no chunk for a video of no frame", () => {
    const plan = planFrameChunks([]);
    expect(plan.chunks).toEqual([]);
    expect(plan.chunkOf(0)).toBe(0);
    expect(plan.rangeOf(0)).toBeUndefined();
  });
});

describe("prefetchTriggerReached", () => {
  it("asks for the next chunks from frame 32 of each chunk of 128 in a view planned by count, as today", () => {
    const plan = planFrameChunks(new Array<number>(1000).fill(0));
    const anchors = Array.from({ length: 1000 }, (_, anchor) => anchor);
    expect(anchors.map((anchor) => prefetchTriggerReached(plan, anchor))).toEqual(
      anchors.map(todayPrefetchTriggered),
    );
  });

  it("asks for them a quarter into the chunk of the frame in a view planned by weight", () => {
    const plan = planFrameChunks(new Array<number>(30).fill(10), { maxBytes: 80, maxFrames: 128 }, [
      { startFrame: 0, batchSize: 1 },
    ]);
    expect(plan.chunks.slice(0, 3)).toEqual([
      { startFrame: 0, batchSize: 1 },
      { startFrame: 1, batchSize: 8 },
      { startFrame: 9, batchSize: 8 },
    ]);
    expect(prefetchTriggerReached(plan, 0)).toBe(true);
    expect([1, 2, 3, 4, 8].map((frame) => prefetchTriggerReached(plan, frame))).toEqual([
      false,
      false,
      true,
      true,
      true,
    ]);
    expect(prefetchTriggerReached(plan, 30)).toBe(false);
  });
});

describe("nextBackgroundChunk", () => {
  /** The chunks that the background download asks for, one after the other, from frame 0. */
  function walk(planAt: (step: number) => FrameChunkPlan, budgetBytes?: number): FrameChunk[] {
    const walked: FrameChunk[] = [];
    let frames = 0;
    for (let step = 0; ; step++) {
      const chunk = nextBackgroundChunk(planAt(step), frames, budgetBytes);
      if (chunk === undefined) return walked;
      walked.push(chunk);
      frames = chunk.startFrame + chunk.batchSize;
    }
  }

  it("stops a view of 1920 × 1080 float32 frames before 1 GiB: 129 frames", () => {
    const sources = sourcesOf(300, "NPY", SIZE_1080);
    const seen = seenAfter(["NPY", valueFrame("float32", "NPY", SIZE_1080)]);
    const plan = planFrameChunks(
      viewFrameWeights(sources, 300, seen, null),
      DEFAULT_FRAME_CHUNK_LIMITS,
      [{ startFrame: 0, batchSize: 1 }],
    );
    const walked = walk(() => plan);
    const frames = walked.reduce((sum, chunk) => sum + chunk.batchSize, 0);
    expect(frames).toBe(129);
    expect(frames * FULL_HD_FLOAT32).toBeLessThanOrEqual(
      VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW,
    );
    expect((frames + 8) * FULL_HD_FLOAT32).toBeGreaterThan(GIB);
    expect(walked).toEqual(plan.chunks.slice(0, walked.length));
  });

  it("walks every chunk of a view planned by count", () => {
    const plan = planFrameChunks(new Array<number>(1000).fill(0));
    expect(walk(() => plan)).toEqual(plan.chunks);
    expect(walk(() => plan, 0)).toEqual(plan.chunks);
  });

  it("weighs the frames walked by the plan of the moment, so a view planned again heavier stops at the budget too", () => {
    const limits = { maxBytes: 40, maxFrames: 128 };
    const light = planFrameChunks(new Array<number>(100).fill(10), limits);
    expect(walk(() => light, 200).reduce((sum, chunk) => sum + chunk.batchSize, 0)).toBe(20);

    // After two chunks, the frames turn out to weigh 20: the walk stops at 200 of the new weights.
    const asked = light.chunks.slice(0, 2);
    const heavy = planFrameChunks(new Array<number>(100).fill(20), limits, asked);
    const walked = walk((step) => (step < 2 ? light : heavy), 200);
    expect(walked.slice(0, 2)).toEqual(asked);
    expect(walked.reduce((sum, chunk) => sum + chunk.batchSize, 0)).toBe(10);
  });
});

describe("memoryBufferFramesOf", () => {
  const sources = sourcesOf(200, "NPY", SIZE_1080);
  const seen = seenAfter(["NPY", valueFrame("float32", "NPY", SIZE_1080)]);
  const plan = planFrameChunks(viewFrameWeights(sources, 200, seen, null));

  it("holds 16 frames of 1920 × 1080 float32 for one view, and 8 for each of two", () => {
    expect(memoryBufferFramesOf(plan, 1)).toBe(16);
    expect(memoryBufferFramesOf(plan, 2)).toBe(8);
    expect(16 * FULL_HD_FLOAT32).toBeLessThanOrEqual(VALUE_FRAMES_MEMORY_BUFFER_BYTES);
    expect(17 * FULL_HD_FLOAT32).toBeGreaterThan(VALUE_FRAMES_MEMORY_BUFFER_BYTES);
  });

  it("counts by the heaviest frame, holds one frame at least, and sets no limit on a view planned by count", () => {
    const mixed = planFrameChunks([KIB, 4 * KIB, 2 * KIB]);
    expect(memoryBufferFramesOf(mixed, 1, 64 * KIB)).toBe(16);
    expect(memoryBufferFramesOf(mixed, 1, KIB)).toBe(1);
    expect(memoryBufferFramesOf(planFrameChunks([0, 0, 0]), 3)).toBe(Number.POSITIVE_INFINITY);
    expect(memoryBufferFramesOf(plan, 0)).toBe(16);
    expect(VALUE_FRAMES_MEMORY_BUFFER_BYTES).toBe(128 * MIB);
  });
});

describe("warmDecodeWindowOf", () => {
  /** A view of 100 frames that each weigh `weight`, 0 for a view planned by count. */
  const planOf = (weight: number) => planFrameChunks(new Array<number>(100).fill(weight));

  it("decodes from 2 frames before the frame to 8 after it, as before, in a view planned by count", () => {
    const byCount = planOf(0);
    expect(byCount.byWeight).toBe(false);
    expect(warmDecodeWindowOf(byCount, 50, KIB)).toEqual({ first: 48, last: 58 });
    expect(warmDecodeWindowOf(byCount, 0, KIB)).toEqual({ first: 0, last: 8 });
    expect(warmDecodeWindowOf(byCount, 95, KIB)).toEqual({ first: 93, last: 99 });
  });

  it("decodes as before in a view of value frames whose bound holds the 11 frames, as 128 MiB holds 1920 × 1080 float32 ones", () => {
    const fullHd = planOf(FULL_HD_FLOAT32);
    expect(Math.floor(VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW / FULL_HD_FLOAT32)).toBe(16);
    expect(warmDecodeWindowOf(fullHd, 50)).toEqual({ first: 48, last: 58 });
    expect(warmDecodeWindowOf(planOf(KIB), 50, 11 * KIB)).toEqual({ first: 48, last: 58 });
  });

  it("decodes none behind the frame, and ahead of it only what the bound holds besides the frames shown and loading", () => {
    // 128 MiB holds 8 frames of 2048 × 2048 float32 numbers, and 2 of 3840 × 2160 float64 ones.
    const heavy = planOf(16 * MIB);
    expect(warmDecodeWindowOf(heavy, 50)).toEqual({ first: 50, last: 56 });
    expect(warmDecodeWindowOf(planOf(3840 * 2160 * 8), 50)).toEqual({ first: 50, last: 50 });
    for (const [held, ahead] of [
      [10, 8],
      [9, 7],
      [3, 1],
      [2, 0],
      [1, 0],
      [0.5, 0],
    ] as const) {
      expect(warmDecodeWindowOf(planOf(KIB), 50, held * KIB), `${held} frames held`).toEqual({
        first: 50,
        last: 50 + ahead,
      });
    }
    expect(warmDecodeWindowOf(heavy, 97)).toEqual({ first: 97, last: 99 });
  });

  it("counts the frames that the bound holds by the heaviest frame of the view", () => {
    const mixed = planFrameChunks([KIB, 4 * KIB, ...new Array<number>(98).fill(KIB)]);
    expect(warmDecodeWindowOf(mixed, 50, 16 * KIB)).toEqual({ first: 50, last: 52 });
    expect(warmDecodeWindowOf(mixed, 50, 44 * KIB)).toEqual({ first: 48, last: 58 });
  });
});

describe("blankFrameSizeOf", () => {
  const recorded = { width: 640, height: 480 };
  const lastShown = { width: 3, height: 2 };
  const largest = { width: 1920, height: 1080 };

  it("takes the recorded size, else the last size shown, else the largest recorded in the view, else 1 × 1", () => {
    expect(blankFrameSizeOf(recorded, lastShown, largest)).toEqual(recorded);
    expect(blankFrameSizeOf(null, lastShown, largest)).toEqual(lastShown);
    expect(blankFrameSizeOf(null, null, largest)).toEqual(largest);
    expect(blankFrameSizeOf(null, null, null)).toEqual({ width: 1, height: 1 });
  });

  it("never gives a side of 0", () => {
    expect(blankFrameSizeOf({ width: 0, height: 480 }, { width: 3, height: 0 }, null)).toEqual({
      width: 1,
      height: 1,
    });
  });
});

describe("frameCropKindOf", () => {
  const valueSeen = (formatClass: FrameFormatClass) =>
    seenAfter([formatClass, valueFrame("uint16", formatClass === "other" ? "NPY" : formatClass)]);
  const ordinarySeen = (formatClass: FrameFormatClass) =>
    seenAfter([formatClass, ordinaryFrame(formatClass === "NPY" ? "other" : formatClass)]);

  it.each([
    // [class, declared type, what the view has shown, crop]
    ["NPY", null, "nothing", "frame"],
    ["NPY", "float32", "ordinary", "frame"],
    ["TIFF", null, "nothing", "frame"],
    ["TIFF", null, "ordinary", "frame"],
    ["PNG", null, "nothing", "file"],
    ["PNG", null, "ordinary", "file"],
    ["PNG", null, "value", "frame"],
    ["PNG", "uint16", "nothing", "frame"],
    ["PNG", "uint8", "ordinary", "frame"],
    ["other", null, "nothing", "file"],
    ["other", "uint16", "nothing", "file"],
    ["other", null, "ordinary", "file"],
    ["other", null, "value", "frame"],
  ] as const)(
    "crops a shape on a %s row, %s declared, after %s, from the %s",
    (formatClass, declared, shown, kind) => {
      const seen =
        shown === "nothing"
          ? noFramesSeen
          : shown === "value"
            ? valueSeen(formatClass)
            : ordinarySeen(formatClass);
      expect(frameCropKindOf(formatClass, seen, declared)).toBe(kind);
    },
  );

  it("crops from the frame a JPEG row whose file is a TIFF, which no <img> shows in Chrome", () => {
    const seen = seenAfter(["other", ordinaryFrame("TIFF")]);
    expect(frameCropKindOf("other", seen, null)).toBe("frame");
    // What a row of one class shows says nothing of the rows of another.
    expect(frameCropKindOf("PNG", seen, null)).toBe("file");
  });
});
