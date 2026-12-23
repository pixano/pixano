/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  clearRecordImages,
  modelCallRangeOf,
  recordShowsOrdinaryImages,
  resetValueImages,
  setValuePalette,
  setValueRange,
  shownViewImageOf,
  showRecordImages,
  useAutomaticRange,
  useDefaultDisplayRange,
  useWholeExtent,
  valueImageNotices,
  valuePaintRevision,
  valueViewDisplays,
  type RecordImages,
  type RecordViewImage,
  type ValueViewDisplay,
} from "../valueImageStores.svelte";
import { resetWorkspaceStores } from "../workspaceStores.svelte";
import type { LoadedImage } from "$lib/types/dataset";
import { memoryStorage, shownOf } from "$lib/valueImages/__tests__/shownImages";
import type { PixelValuesJson } from "$lib/valueImages/pixelValues";
import type { ShownValueImage } from "$lib/valueImages/shownValueImage";
import { valueDisplayStorageKey } from "$lib/valueImages/valueDisplaySettings";
import { paintValueImage } from "$lib/valueImages/valuePainting";
import { endText } from "$lib/valueImages/valueRangeControls";

// The value images of the record shown in the Workspace: painted once when it shows, painted again
// from the numbers that the browser holds on another range or palette (UI-99), and the range and
// the palette of each view, opened and remembered (UI-97, UI-98).

const DEPTH: PixelValuesJson = { modality: "depth", dtype: "uint16", invalid_values: [0] };
const DEPTH_WITH_DEFAULT: PixelValuesJson = { ...DEPTH, default_display_range: [2, 5] };

/** A canvas as the browser gives it, which keeps each painting put into it. */
interface PaintedCanvas {
  width: number;
  height: number;
  readonly paintings: Uint8ClampedArray[];
}

class StubImageData {
  constructor(
    readonly data: Uint8ClampedArray,
    readonly width: number,
    readonly height: number,
  ) {}
}

let storage: ReturnType<typeof memoryStorage>;
let pendingFrames: FrameRequestCallback[];

function flushFrames(): void {
  const callbacks = pendingFrames;
  pendingFrames = [];
  for (const callback of callbacks) callback(0);
}

beforeEach(() => {
  storage = memoryStorage();
  pendingFrames = [];
  vi.stubGlobal("window", { localStorage: storage });
  vi.stubGlobal("ImageData", StubImageData);
  const handles = new Map<number, FrameRequestCallback>();
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
    pendingFrames.push(callback);
    handles.set(handles.size + 1, callback);
    return handles.size;
  });
  vi.stubGlobal("cancelAnimationFrame", (handle: number) => {
    pendingFrames = pendingFrames.filter((callback) => callback !== handles.get(handle));
  });
  vi.stubGlobal("document", {
    createElement: (tag: string) => {
      expect(tag).toBe("canvas");
      const canvas: PaintedCanvas & { getContext(kind: string): unknown } = {
        width: 0,
        height: 0,
        paintings: [],
        getContext: (kind: string) => {
          expect(kind).toBe("2d");
          return {
            putImageData: (image: StubImageData, x: number, y: number) => {
              expect([image.width, image.height, x, y]).toEqual([
                canvas.width,
                canvas.height,
                0,
                0,
              ]);
              canvas.paintings.push(image.data.slice());
            },
          };
        },
      };
      return canvas;
    },
  });
  // Nothing that follows asks the server for anything.
  vi.stubGlobal(
    "fetch",
    vi.fn(() => Promise.reject(new Error("no request"))),
  );
});

afterEach(() => {
  resetValueImages();
  // A frame asked for and not painted goes with the record.
  expect(pendingFrames).toEqual([]);
  vi.unstubAllGlobals();
});

const ordinaryImageOf = (view: string): LoadedImage => ({
  id: `img-${view}`,
  element: { width: 4, height: 2 } as ImageBitmap,
});

const ordinary = (view: string): RecordViewImage => ({
  kind: "ordinary",
  view,
  image: ordinaryImageOf(view),
});

const value = (shown: ShownValueImage): RecordViewImage => ({
  kind: "value",
  view: shown.view,
  id: `img-${shown.view}`,
  shown,
});

const record = (...views: RecordViewImage[]): RecordImages => ({ views, notices: [] });

/** An image of a view, of whole numbers from `low` to `high`, after a pixel that holds no value. */
const ramp = (view: string, low: number, high: number, declared: PixelValuesJson | null = DEPTH) =>
  shownOf(
    view,
    "uint16",
    [0, ...Array.from({ length: high - low + 1 }, (_, i) => low + i)],
    declared,
  );

function displayOf(view: string): ValueViewDisplay {
  const display = valueViewDisplays.value.find((candidate) => candidate.view === view);
  if (!display) throw new Error(`no display for ${view}`);
  return display;
}

function canvasOf(images: ReturnType<typeof showRecordImages>, view: string): PaintedCanvas {
  return images[view][0].element as unknown as PaintedCanvas;
}

const stored = (datasetId: string): unknown =>
  JSON.parse(storage.items.get(valueDisplayStorageKey(datasetId)) ?? "null");

/** Collect the garbage now: V8 lends a test its collector once the flag that exposes it is set. */
function collectGarbage(): void {
  setFlagsFromString("--expose-gc");
  (runInNewContext("gc") as () => void)();
}

/**
 * Show a record of a value image and a photo, which a view reads, and return weak references to
 * the numbers of the one and the element of the other. Made apart from the test, so that no
 * variable of the test holds them.
 */
function showRecordToLetGo(): WeakRef<object>[] {
  const depth = ramp("depth", 1, 6);
  const photo = { width: 4, height: 2 } as ImageBitmap;
  showRecordImages(
    "ds-let-go",
    record(value(depth), { kind: "ordinary", view: "rgb", image: { id: "i", element: photo } }),
  );
  expect(valueViewDisplays.value.length).toBe(1);
  return [new WeakRef(depth), new WeakRef(photo)];
}

describe("a record shows its value images (UI-93)", () => {
  it("paints each one once, with the table's gray, the pixels that hold no value transparent", () => {
    const depth = ramp("depth", 1, 6);
    const before = valuePaintRevision.value;
    const images = showRecordImages("ds-paint", record(ordinary("rgb"), value(depth)));

    expect(Object.keys(images)).toEqual(["rgb", "depth"]);
    expect(images.rgb).toEqual([ordinaryImageOf("rgb")]);
    expect(images.depth).toHaveLength(1);
    expect(images.depth[0].id).toBe("img-depth");
    expect(images.depth[0].value).toBe(depth);
    const canvas = canvasOf(images, "depth");
    expect([canvas.width, canvas.height]).toEqual([7, 1]);
    // Painted before Canvas2D draws its first frame.
    expect(canvas.paintings).toHaveLength(1);
    const [painting] = canvas.paintings;
    expect(Array.from(painting.subarray(0, 4))).toEqual([0, 0, 0, 0]);
    expect(Array.from(painting.subarray(4, 8))).toEqual([0, 0, 0, 255]);
    expect(Array.from(painting.subarray(24, 28))).toEqual([255, 255, 255, 255]);
    expect(painting).toEqual(
      paintValueImage(depth.image, { min: 1, max: 6 }, "gray", depth.applicable),
    );
    expect(valuePaintRevision.value).toBeGreaterThan(before);

    expect(valueViewDisplays.value).toEqual([
      {
        view: "depth",
        shown: depth,
        range: { min: 1, max: 6 },
        source: "opened",
        palette: "gray",
        span: { min: 1, max: 6 },
        typed: {},
      },
    ]);
    expect(recordShowsOrdinaryImages.value).toBe(true);
    expect(pendingFrames).toHaveLength(0);
  });

  it("says which of its views show ordinary images, to which the other settings apply", () => {
    showRecordImages("ds-kinds", record(value(ramp("depth", 1, 6))));
    expect(recordShowsOrdinaryImages.value).toBe(false);
    showRecordImages("ds-kinds", record(ordinary("rgb")));
    expect(recordShowsOrdinaryImages.value).toBe(true);
    expect(valueViewDisplays.value).toEqual([]);
    clearRecordImages();
    expect(recordShowsOrdinaryImages.value).toBe(true);
  });

  it("says what is wrong with its files: those that the loader could not show, and the others", () => {
    const otherType = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH, { fileName: "d.npy" });
    showRecordImages("ds-notices", {
      views: [value(otherType)],
      notices: [{ view: "thermal", text: "'t.tif' cannot be shown." }],
    });
    expect(valueImageNotices.value).toEqual([
      { view: "thermal", text: "'t.tif' cannot be shown." },
      { view: "depth", text: otherType.notices[0] },
    ]);
    clearRecordImages();
    expect(valueImageNotices.value).toEqual([]);
    expect(valueViewDisplays.value).toEqual([]);
  });
});

describe("another range or palette paints the numbers again, with no request (UI-99)", () => {
  it("paints at the next frame, once for the changes of a frame, and redraws the canvas", () => {
    const depth = ramp("depth", 1, 6);
    const canvas = canvasOf(showRecordImages("ds-repaint", record(value(depth))), "depth");

    expect(setValueRange("depth", { min: 1, max: 4 })).toBe(true);
    expect(setValueRange("depth", { min: 1, max: 3 })).toBe(true);
    expect(canvas.paintings).toHaveLength(1);
    const revision = valuePaintRevision.value;
    flushFrames();
    expect(canvas.paintings).toHaveLength(2);
    expect(canvas.paintings[1]).toEqual(
      paintValueImage(depth.image, { min: 1, max: 3 }, "gray", depth.applicable),
    );
    expect(valuePaintRevision.value).toBe(revision + 1);

    setValuePalette("depth", "turbo");
    flushFrames();
    expect(canvas.paintings).toHaveLength(3);
    expect(canvas.paintings[2]).toEqual(
      paintValueImage(depth.image, { min: 1, max: 3 }, "turbo", depth.applicable),
    );
    // The same palette again paints nothing.
    setValuePalette("depth", "turbo");
    flushFrames();
    expect(canvas.paintings).toHaveLength(3);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("takes no range whose minimum is not below its maximum", () => {
    showRecordImages("ds-refuse", record(value(ramp("depth", 1, 6))));
    expect(setValueRange("depth", { min: 4, max: 4 })).toBe(false);
    expect(setValueRange("depth", { min: 5, max: 2 })).toBe(false);
    expect(setValueRange("thermal", { min: 1, max: 2 })).toBe(false);
    expect(displayOf("depth").range).toEqual({ min: 1, max: 6 });
    expect(pendingFrames).toHaveLength(0);
    expect(storage.items.size).toBe(0);
  });
});

describe("the range and the palette of a view (UI-96, UI-97, UI-98)", () => {
  it("stay from record to record, and only what the person sets is remembered", () => {
    showRecordImages("ds-keep", record(value(ramp("depth", 1, 6))));
    const next = ramp("depth", 4000, 5000);
    const canvas = canvasOf(showRecordImages("ds-keep", record(value(next))), "depth");
    expect(displayOf("depth")).toMatchObject({ range: { min: 1, max: 6 }, source: "opened" });
    expect(canvas.paintings[0]).toEqual(
      paintValueImage(next.image, { min: 1, max: 6 }, "gray", next.applicable),
    );
    expect(storage.items.size).toBe(0);

    setValuePalette("depth", "magma");
    expect(stored("ds-keep")).toEqual({ v: 1, views: { depth: { palette: "magma" } } });
    setValueRange("depth", { min: 4100, max: 4900 });
    expect(stored("ds-keep")).toEqual({
      v: 1,
      views: { depth: { range: [4100, 4900], palette: "magma" } },
    });
    expect(displayOf("depth")).toMatchObject({
      range: { min: 4100, max: 4900 },
      source: "set",
      palette: "magma",
    });
  });

  it("end, the range on which the view opened by itself, when the Workspace closes", () => {
    showRecordImages("ds-close", record(value(ramp("depth", 1, 6)), value(ramp("thermal", 1, 6))));
    setValuePalette("thermal", "viridis");
    setValueRange("thermal", { min: 2, max: 3 });
    resetWorkspaceStores();
    expect(valueViewDisplays.value).toEqual([]);

    showRecordImages(
      "ds-close",
      record(value(ramp("depth", 4000, 5000)), value(ramp("thermal", 4000, 5000))),
    );
    // 4000 to 5000: the 11th and the 991st of the 1001 values, by the nearest rank (DATA-60).
    expect(displayOf("depth")).toMatchObject({
      range: { min: 4010, max: 4990 },
      source: "opened",
      palette: "gray",
    });
    expect(displayOf("thermal")).toMatchObject({
      range: { min: 2, max: 3 },
      source: "set",
      palette: "viridis",
    });
  });

  it("open on the default display range that the view declares, which its button gives back", () => {
    const depth = ramp("depth", 1, 100, DEPTH_WITH_DEFAULT);
    showRecordImages("ds-buttons", record(value(depth)));
    expect(displayOf("depth")).toMatchObject({ range: { min: 2, max: 5 }, source: "default" });

    useAutomaticRange("depth");
    expect(displayOf("depth")).toMatchObject({ range: { min: 1, max: 99 }, source: "set" });
    useWholeExtent("depth");
    expect(displayOf("depth")).toMatchObject({ range: { min: 1, max: 100 }, source: "set" });
    expect(stored("ds-buttons")).toEqual({ v: 1, views: { depth: { range: [1, 100] } } });

    useDefaultDisplayRange("depth");
    expect(displayOf("depth")).toMatchObject({ range: { min: 2, max: 5 }, source: "default" });
    // Nothing is left to remember.
    expect(stored("ds-buttons")).toBeNull();
  });

  it("are not taken by the image of a file of another type, which shows on its own range (UI-108)", () => {
    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH_WITH_DEFAULT);
    const canvas = canvasOf(showRecordImages("ds-other", record(value(other))), "depth");
    expect(displayOf("depth")).toMatchObject({ range: { min: 0.5, max: 2.5 }, source: "own" });
    expect(setValueRange("depth", { min: 0, max: 1 })).toBe(false);
    useAutomaticRange("depth");
    useWholeExtent("depth");
    useDefaultDisplayRange("depth");
    expect(storage.items.size).toBe(0);
    expect(displayOf("depth").source).toBe("own");
    // It takes the palette of its view still.
    setValuePalette("depth", "viridis");
    flushFrames();
    expect(canvas.paintings.at(-1)).toEqual(
      paintValueImage(other.image, { min: 0.5, max: 2.5 }, "viridis", null),
    );
  });

  it("read back a typed range unchanged, a whole number beyond 2^53 included (UI-95, DATA-66)", () => {
    const declared: PixelValuesJson = { modality: "depth", dtype: "uint64" };
    const deep = () => shownOf("deep", "uint64", [1n, 2n, 3n], declared);
    showRecordImages("ds-typed", record(value(deep())));
    const range = { min: -0.25, max: 18446744073709551615n };
    expect(setValueRange("deep", range, { min: "-0.250" })).toBe(true);
    expect(setValueRange("deep", range, { max: "18446744073709551615" })).toBe(true);
    const typed = displayOf("deep").typed;
    expect(typed).toEqual({ min: "-0.250", max: "18446744073709551615" });
    expect(endText(displayOf("deep").range.min, typed.min)).toBe("-0.250");

    resetValueImages();
    showRecordImages("ds-typed", record(value(deep())));
    const read = displayOf("deep");
    expect(read.source).toBe("set");
    expect(read.range.min).toBe(-0.25);
    expect(read.range.max).toBe(18446744073709551615n);
    expect(read.typed).toEqual({});
    expect(endText(read.range.min, read.typed.min)).toBe("-0.25");
  });
});

describe("the image that each view shows, which its crops are drawn from (UI-93)", () => {
  it("is an ordinary image as the Workspace decoded it, and a value image as it paints it", () => {
    const depth = ramp("depth", 1, 6);
    showRecordImages("ds-crops", record(ordinary("rgb"), value(depth)));

    expect(shownViewImageOf("rgb")).toEqual({
      kind: "ordinary",
      view: "rgb",
      element: ordinaryImageOf("rgb").element,
      width: 4,
      height: 2,
    });
    const painted = shownViewImageOf("depth");
    expect(painted).toMatchObject({ kind: "value", view: "depth", width: 7, height: 1 });
    expect(painted?.kind === "value" && painted.rgba).toEqual(
      paintValueImage(depth.image, { min: 1, max: 6 }, "gray", depth.applicable),
    );
    expect(shownViewImageOf("thermal")).toBeUndefined();
  });

  it("is painted again in place on another range or palette, with no request (UI-99)", () => {
    const depth = ramp("depth", 1, 6);
    showRecordImages("ds-crops-repaint", record(value(depth)));
    const painted = shownViewImageOf("depth");
    const revision = valuePaintRevision.value;

    setValueRange("depth", { min: 1, max: 3 });
    setValuePalette("depth", "turbo");
    flushFrames();

    expect(shownViewImageOf("depth")).toBe(painted);
    expect(painted?.kind === "value" && painted.rgba).toEqual(
      paintValueImage(depth.image, { min: 1, max: 3 }, "turbo", depth.applicable),
    );
    expect(valuePaintRevision.value).toBe(revision + 1);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("has the size of its file, whatever size the dataset records (DATA-64)", () => {
    const depth = shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH, {
      width: 3,
      recorded: { width: 640, height: 480 },
    });
    class StubImageElement {
      readonly width = 40;
      readonly height = 20;
      readonly naturalWidth = 400;
      readonly naturalHeight = 200;
    }
    vi.stubGlobal("HTMLImageElement", StubImageElement);
    const photo = new StubImageElement() as unknown as HTMLImageElement;
    showRecordImages(
      "ds-crops-size",
      record(value(depth), { kind: "ordinary", view: "rgb", image: { id: "i", element: photo } }),
    );

    expect(shownViewImageOf("depth")).toMatchObject({ width: 3, height: 2 });
    expect(shownViewImageOf("rgb")).toMatchObject({ element: photo, width: 400, height: 200 });
  });

  it("is none once the record goes, or while another one loads", () => {
    showRecordImages("ds-crops-gone", record(ordinary("rgb"), value(ramp("depth", 1, 6))));
    clearRecordImages();
    expect(shownViewImageOf("rgb")).toBeUndefined();
    expect(shownViewImageOf("depth")).toBeUndefined();
  });
});

describe("the range that a model call on a still image sends (UI-105)", () => {
  it("is the range on which its value image shows, whether the person set it or not", () => {
    showRecordImages("ds-call", record(ordinary("rgb"), value(ramp("depth", 1, 6))));
    expect(displayOf("depth").source).toBe("opened");
    expect(modelCallRangeOf("depth")).toEqual({ min: 1, max: 6 });

    setValueRange("depth", { min: 2, max: 4 });
    expect(displayOf("depth").source).toBe("set");
    expect(modelCallRangeOf("depth")).toEqual({ min: 2, max: 4 });

    showRecordImages("ds-call-default", record(value(ramp("depth", 1, 100, DEPTH_WITH_DEFAULT))));
    expect(displayOf("depth").source).toBe("default");
    expect(modelCallRangeOf("depth")).toEqual({ min: 2, max: 5 });
    useAutomaticRange("depth");
    useDefaultDisplayRange("depth");
    expect(modelCallRangeOf("depth")).toEqual({ min: 2, max: 5 });
  });

  it("is the image's own range before its view opens, and for a file of another type (UI-108)", () => {
    // A constant image opens nothing: it shows on its own automatic range, which is widened.
    showRecordImages("ds-call-own", record(value(shownOf("depth", "uint16", [7, 7, 7], DEPTH))));
    expect(displayOf("depth").source).toBe("own");
    expect(modelCallRangeOf("depth")).toEqual({ min: 7, max: 8 });

    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH_WITH_DEFAULT);
    showRecordImages("ds-call-other", record(value(other)));
    expect(displayOf("depth").source).toBe("own");
    expect(modelCallRangeOf("depth")).toEqual({ min: 0.5, max: 2.5 });
  });

  it("is exact, a whole number beyond 2^53 included (DATA-66)", () => {
    const declared: PixelValuesJson = { modality: "counts", dtype: "uint64" };
    showRecordImages("ds-call-exact", record(value(shownOf("deep", "uint64", [1n, 2n], declared))));
    setValueRange("deep", { min: 9007199254740991, max: 18446744073709551615n });
    expect(modelCallRangeOf("deep")?.max).toBe(18446744073709551615n);
  });

  it("is none for a view that shows an ordinary image, or no image", () => {
    showRecordImages("ds-call-none", record(ordinary("rgb"), value(ramp("depth", 1, 6))));
    expect(modelCallRangeOf("rgb")).toBeNull();
    expect(modelCallRangeOf("thermal")).toBeNull();
    clearRecordImages();
    expect(modelCallRangeOf("depth")).toBeNull();
  });
});

describe("the images of a record that goes", () => {
  // Their numbers and their colors are as large as their files: the browser must be able to free
  // them while the next record loads, and once the Workspace closes.
  it.each([
    ["the record goes, or another one starts to load", clearRecordImages],
    ["the Workspace closes", resetValueImages],
  ])("are let go when %s, though no view reads the displays again", async (_, close) => {
    const images = showRecordToLetGo();
    close();
    // A weak reference holds its target to the end of the task in which it was made.
    await new Promise((resolve) => setTimeout(resolve, 0));
    collectGarbage();
    expect(images.map((image) => image.deref() === undefined)).toEqual([true, true]);
  });
});
