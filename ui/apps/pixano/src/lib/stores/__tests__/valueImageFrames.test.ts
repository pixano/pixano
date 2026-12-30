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
  frameDisplayOf,
  recordShowsOrdinaryImages,
  resetValueImages,
  setValuePalette,
  setValueRange,
  shownViewImageOf,
  showRecordImages,
  showVideoFrames,
  startVideoFrames,
  valueImageNotices,
  valuePaintRevision,
  valueViewDisplays,
  viewCallRangeOf,
  type ValueImageNotice,
  type ValueViewDisplay,
  type VideoFramesView,
  type VideoViewFrame,
} from "../valueImageStores.svelte";
import {
  stubValueImageBrowser,
  type PaintedCanvas,
  type ValueImageBrowser,
} from "./valueImageBrowser";
import type { LoadedImage } from "$lib/types/dataset";
import type { FrameSize } from "$lib/utils/videoFrameBudget";
import { shownOf } from "$lib/valueImages/__tests__/shownImages";
import type { ValueRange } from "$lib/valueImages/exactNumbers";
import { readPixelValues, type PixelValuesJson } from "$lib/valueImages/pixelValues";
import { otherSizeNotice, type ShownValueImage } from "$lib/valueImages/shownValueImage";
import { paintValueImage } from "$lib/valueImages/valuePainting";

// The frames of a video in the store of value images: the frame that each view shows on the
// canvas, painted as a still value image is (UI-93), the range on which its view opens from the
// frames shown (UI-97), kept from frame to frame and from video to video (UI-98), painted again
// with no request (UI-99), and what the app says of the frames shown (UI-103, UI-108).

const DEPTH: PixelValuesJson = { modality: "depth", dtype: "uint16", invalid_values: [0] };
const RANGE: PixelValuesJson = { modality: "range", dtype: "float32", unit: "m" };
const DEEP: PixelValuesJson = { modality: "counts", dtype: "uint64" };
const TOP_UINT64 = 2n ** 64n - 1n;
const VGA: FrameSize = { width: 640, height: 480 };

let browser: ValueImageBrowser;

beforeEach(() => {
  browser = stubValueImageBrowser();
});

afterEach(() => {
  resetValueImages();
  // A painting asked for and not done goes with the video.
  expect(browser.pendingFrames()).toBe(0);
  vi.unstubAllGlobals();
});

const viewsOf = (...views: string[]): VideoFramesView[] =>
  views.map((view) => ({ view, largestRecorded: null }));

const valueFrame = (
  shown: ShownValueImage,
  frameIndex: number,
  recorded: FrameSize | null = null,
): VideoViewFrame => ({
  view: shown.view,
  frameIndex,
  recorded,
  decoded: { kind: "value", shown },
});

const bitmapOf = (width: number, height: number) => ({ width, height }) as ImageBitmap;

const ordinaryFrame = (
  view: string,
  frameIndex: number,
  bitmap: ImageBitmap = bitmapOf(4, 2),
): VideoViewFrame => ({
  view,
  frameIndex,
  recorded: null,
  decoded: { kind: "ordinary", bitmap, fileFormat: "other" },
});

const unshowableFrame = (
  view: string,
  frameIndex: number,
  recorded: FrameSize | null,
  reason = `'${view}_${frameIndex}.tif' cannot be shown.`,
): VideoViewFrame => ({
  view,
  frameIndex,
  recorded,
  decoded: { kind: "unshowable", reason, fileFormat: "TIFF" },
});

/** A frame of whole numbers from `low` to `high`, after a pixel that holds no value. */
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

function canvasOf(images: Readonly<Record<string, LoadedImage>>, view: string): PaintedCanvas {
  return images[view].element as unknown as PaintedCanvas;
}

/** A frame painted on a range in gray, as the store paints a frame that the person did not color. */
const painted = (shown: ShownValueImage, range: ValueRange) =>
  paintValueImage(shown.image, range, "gray", shown.applicable);

/** Collect the garbage now: V8 lends a test its collector once the flag that exposes it is set. */
function collectGarbage(): void {
  setFlagsFromString("--expose-gc");
  (runInNewContext("gc") as () => void)();
}

describe("a value frame shows as a still value image does (UI-93)", () => {
  it("is the canvas of its view with its numbers, painted at once in the table's gray", () => {
    startVideoFrames("ds-paint", viewsOf("depth"));
    const depth = ramp("depth", 1, 6);
    const before = valuePaintRevision.value;
    const images = showVideoFrames([valueFrame(depth, 0)]);

    expect(Object.keys(images)).toEqual(["depth"]);
    expect(images.depth.id).toBe("depth_0");
    expect(images.depth.value).toBe(depth);
    const canvas = canvasOf(images, "depth");
    expect([canvas.width, canvas.height]).toEqual([7, 1]);
    // Painted before Canvas2D draws the frame, the pixel that holds no value transparent.
    expect(canvas.paintings).toHaveLength(1);
    const [painting] = canvas.paintings;
    expect(Array.from(painting.subarray(0, 4))).toEqual([0, 0, 0, 0]);
    expect(Array.from(painting.subarray(4, 8))).toEqual([0, 0, 0, 255]);
    expect(Array.from(painting.subarray(24, 28))).toEqual([255, 255, 255, 255]);
    expect(painting).toEqual(painted(depth, { min: 1, max: 6 }));
    expect(valuePaintRevision.value).toBeGreaterThan(before);
    expect(browser.pendingFrames()).toBe(0);
    expect(shownViewImageOf("depth")).toEqual({
      kind: "value",
      view: "depth",
      width: 7,
      height: 1,
      rgba: painting,
    });
  });

  it("paints the next frame of its size into the same canvas, and one of another size into its own", () => {
    startVideoFrames("ds-canvas", viewsOf("depth"));
    const first = showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)]);
    const image = shownViewImageOf("depth");

    const next = ramp("depth", 2, 7);
    const second = showVideoFrames([valueFrame(next, 1)]);
    expect(second.depth).toEqual({ id: "depth_1", element: first.depth.element, value: next });
    const canvas = canvasOf(second, "depth");
    expect(canvas.paintings).toHaveLength(2);
    // On the range on which the view opened with the first frame (UI-97).
    expect(canvas.paintings[1]).toEqual(painted(next, { min: 1, max: 6 }));
    expect(shownViewImageOf("depth")).toBe(image);

    const smaller = shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH, { width: 3 });
    const third = showVideoFrames([valueFrame(smaller, 2)]);
    expect(third.depth.element).not.toBe(first.depth.element);
    const own = canvasOf(third, "depth");
    expect([own.width, own.height]).toEqual([3, 2]);
    expect(own.paintings).toEqual([painted(smaller, { min: 1, max: 6 })]);
    expect(shownViewImageOf("depth")).toMatchObject({ kind: "value", width: 3, height: 2 });
    expect(browser.canvases).toHaveLength(2);
  });

  it("paints a frame shown again only when its range or its palette changed", () => {
    startVideoFrames("ds-again", viewsOf("depth"));
    const depth = ramp("depth", 1, 6);
    const images = showVideoFrames([valueFrame(depth, 0)]);
    const revision = valuePaintRevision.value;

    const again = showVideoFrames([valueFrame(depth, 0)]);
    expect(again.depth.element).toBe(images.depth.element);
    expect(canvasOf(images, "depth").paintings).toHaveLength(1);
    expect(valuePaintRevision.value).toBe(revision);
  });
});

describe("an ordinary frame shows as before (UI-103)", () => {
  it("comes back as it was given, with no numbers, and gives its view no image in the store", () => {
    startVideoFrames("ds-ordinary", viewsOf("rgb"));
    const bitmap = bitmapOf(4, 2);
    const revision = valuePaintRevision.value;
    const images = showVideoFrames([ordinaryFrame("rgb", 3, bitmap)]);

    expect(images.rgb).toEqual({ id: "rgb_3", element: bitmap });
    expect(images.rgb.element).toBe(bitmap);
    expect("value" in images.rgb).toBe(false);
    // Its shapes are placed by the size that its rows record, and its crops drawn from its file.
    expect(shownViewImageOf("rgb")).toBeUndefined();
    expect(valueViewDisplays.value).toEqual([]);
    expect(recordShowsOrdinaryImages.value).toBe(true);
    expect(browser.canvases).toHaveLength(0);
    expect(valuePaintRevision.value).toBe(revision);
  });

  it("leaves what reads the store as it was, from one frame of an ordinary video to the next", () => {
    startVideoFrames("ds-ordinary-video", viewsOf("rgb", "ir"));
    showVideoFrames([ordinaryFrame("rgb", 0), ordinaryFrame("ir", 0)]);
    const displays = valueViewDisplays.value;
    const notices = valueImageNotices.value;
    const revision = valuePaintRevision.value;
    for (let frameIndex = 1; frameIndex < 5; frameIndex += 1) {
      showVideoFrames([ordinaryFrame("rgb", frameIndex), ordinaryFrame("ir", frameIndex)]);
      // The displays are computed again whenever the record changes.
      expect(valueViewDisplays.value).toBe(displays);
      expect(valueImageNotices.value).toBe(notices);
    }
    expect(valuePaintRevision.value).toBe(revision);
    expect(browser.pendingFrames()).toBe(0);
  });
});

describe("a frame that the app cannot show (UI-103)", () => {
  it("shows a blank canvas of the size that its row records, with no numbers, and says why", () => {
    startVideoFrames("ds-blank", viewsOf("thermal"));
    const reason = "'t_3.tif' cannot be shown: it holds 3 numbers in each pixel.";
    const images = showVideoFrames([unshowableFrame("thermal", 3, VGA, reason)]);

    expect(images.thermal.id).toBe("thermal_3");
    expect("value" in images.thermal).toBe(false);
    const blank = canvasOf(images, "thermal");
    expect([blank.width, blank.height]).toEqual([640, 480]);
    expect(blank.paintings).toEqual([]);
    expect(valueImageNotices.value).toEqual([{ view: "thermal", text: reason }]);
    expect(shownViewImageOf("thermal")).toBeUndefined();
    expect(valueViewDisplays.value).toEqual([]);
  });

  it("takes the size of the last frame of its view, else the largest that its view records, else one pixel", () => {
    startVideoFrames("ds-blank-size", [
      { view: "lone", largestRecorded: null },
      { view: "recorded", largestRecorded: VGA },
      { view: "after", largestRecorded: VGA },
    ]);
    showVideoFrames([
      valueFrame(shownOf("after", "uint16", [1, 2, 3, 4, 5, 6], null, { width: 3 }), 0),
    ]);
    const images = showVideoFrames([
      unshowableFrame("lone", 0, null),
      unshowableFrame("recorded", 0, null),
      unshowableFrame("after", 1, null),
    ]);
    const sizes = Object.fromEntries(
      Object.entries(images).map(([view, image]) => [
        view,
        [image.element.width, image.element.height],
      ]),
    );
    // Never 0: Canvas2D takes an image of width or height 0 for one that failed to load.
    expect(sizes).toEqual({ lone: [1, 1], recorded: [640, 480], after: [3, 2] });
  });

  it("keeps one blank canvas while the frames that cannot show keep their size", () => {
    startVideoFrames("ds-blank-run", viewsOf("thermal"));
    const first = showVideoFrames([unshowableFrame("thermal", 0, { width: 4, height: 2 })]);
    const second = showVideoFrames([unshowableFrame("thermal", 1, { width: 4, height: 2 })]);
    expect(second.thermal.element).toBe(first.thermal.element);
    const third = showVideoFrames([unshowableFrame("thermal", 2, { width: 2, height: 2 })]);
    expect(third.thermal.element).not.toBe(first.thermal.element);
    expect(browser.canvases).toHaveLength(2);
  });
});

describe("what the app says of a video (UI-103, UI-108)", () => {
  it("is what it says of its views, then of the frames shown, replaced at the next frame", () => {
    const unread: ValueImageNotice = {
      view: "thermal",
      text: "The pixel values of the view 'thermal' cannot be read.",
    };
    startVideoFrames("ds-notices", viewsOf("depth", "thermal"), [unread]);
    expect(valueImageNotices.value).toEqual([unread]);

    const smaller = shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH, {
      width: 3,
      recorded: VGA,
      fileName: "d_0.png",
    });
    expect(smaller.notices).toEqual([otherSizeNotice("d_0.png", 3, 2, VGA)]);
    const reason = "'t_0.tif' cannot be shown.";
    showVideoFrames([valueFrame(smaller, 0, VGA), unshowableFrame("thermal", 0, null, reason)]);
    expect(valueImageNotices.value).toEqual([
      unread,
      { view: "depth", text: smaller.notices[0] },
      { view: "thermal", text: reason },
    ]);

    showVideoFrames([valueFrame(ramp("depth", 1, 6), 1), ordinaryFrame("thermal", 1)]);
    expect(valueImageNotices.value).toEqual([unread]);
  });

  it("draws a frame of another size than its row records as its file holds it (UI-108, DATA-64)", () => {
    startVideoFrames("ds-other-size", [{ view: "depth", largestRecorded: VGA }]);
    const smaller = shownOf("depth", "uint16", [1, 2, 3, 4, 5, 6], DEPTH, {
      width: 3,
      recorded: VGA,
    });
    const canvas = canvasOf(showVideoFrames([valueFrame(smaller, 10, VGA)]), "depth");
    expect([canvas.width, canvas.height]).toEqual([3, 2]);
    // The size by which its shapes are placed.
    expect(shownViewImageOf("depth")).toMatchObject({ kind: "value", width: 3, height: 2 });
  });
});

describe("the range on which a view of frames opens (UI-97, DATA-60, DATA-66)", () => {
  it("is each frame's own until one holds two different valid, finite values, exact for 64-bit numbers", () => {
    startVideoFrames("ds-own", viewsOf("depth", "range", "deep"));
    const constant = shownOf("depth", "uint16", [7, 7, 7, 7], DEPTH);
    const holes = shownOf("range", "float32", [NaN, NaN, NaN, NaN], RANGE);
    const deep = shownOf("deep", "uint64", [TOP_UINT64, TOP_UINT64, TOP_UINT64, TOP_UINT64], DEEP);
    const images = showVideoFrames([
      valueFrame(constant, 0),
      valueFrame(holes, 0),
      valueFrame(deep, 0),
    ]);

    expect(displayOf("depth")).toMatchObject({ range: { min: 7, max: 8 }, source: "own" });
    expect(displayOf("range")).toMatchObject({ range: { min: 0, max: 1 }, source: "own" });
    const deepDisplay = displayOf("deep");
    expect(deepDisplay.source).toBe("own");
    expect(deepDisplay.range.min).toBe(TOP_UINT64);
    expect(deepDisplay.range.max).toBe(2n ** 64n);
    expect(canvasOf(images, "depth").paintings).toEqual([painted(constant, { min: 7, max: 8 })]);
    // A frame whose pixels hold no value shows the pattern alone (UI-102).
    expect(canvasOf(images, "range").paintings).toEqual([new Uint8ClampedArray(16)]);
    expect(canvasOf(images, "deep").paintings).toEqual([
      painted(deep, { min: TOP_UINT64, max: 2n ** 64n }),
    ]);

    // None of them opened its view: the next frames show on their own range too.
    const next = shownOf("depth", "uint16", [9, 9], DEPTH);
    showVideoFrames([valueFrame(next, 1)]);
    expect(displayOf("depth")).toMatchObject({ range: { min: 9, max: 10 }, source: "own" });
  });

  it("is not that of a frame of another type, and then that of the first frame that holds two values", () => {
    startVideoFrames("ds-open", viewsOf("depth"));
    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH, { fileName: "d_0.npy" });
    showVideoFrames([valueFrame(other, 0)]);
    expect(other.otherType).toBe(true);
    expect(displayOf("depth")).toMatchObject({ range: { min: 0.5, max: 2.5 }, source: "own" });
    expect(valueImageNotices.value).toEqual([{ view: "depth", text: other.notices[0] }]);

    const first = ramp("depth", 0, 1000);
    showVideoFrames([valueFrame(first, 1)]);
    const opening = first.statistics.automaticRange;
    expect(displayOf("depth")).toMatchObject({ range: opening, source: "opened" });

    const second = ramp("depth", 0, 2000);
    expect(second.statistics.automaticRange).not.toEqual(opening);
    const images = showVideoFrames([valueFrame(second, 2)]);
    expect(displayOf("depth")).toMatchObject({ range: opening, source: "opened" });
    expect(canvasOf(images, "depth").paintings.at(-1)).toEqual(painted(second, opening));
  });

  it("stays on the next video of the dataset and ends when the Workspace closes; what the person set stays", () => {
    const views = viewsOf("depth", "range");
    const rangeFrame = () => shownOf("range", "float32", [0.5, 1, 1.5, 2, 2.5], RANGE);
    startVideoFrames("ds-keep", views);
    const first = ramp("depth", 0, 1000);
    showVideoFrames([valueFrame(first, 0), valueFrame(rangeFrame(), 0)]);
    // A palette that the browser does not remember opens in gray.
    expect(displayOf("depth").palette).toBe("gray");
    expect(setValueRange("range", { min: 0, max: 2 }, { min: "0.0" })).toBe(true);
    setValuePalette("depth", "magma");
    browser.flushFrames();

    startVideoFrames("ds-keep", views);
    expect(valueViewDisplays.value).toEqual([]);
    const next = ramp("depth", 4000, 5000);
    showVideoFrames([valueFrame(next, 0), valueFrame(rangeFrame(), 0)]);
    expect(displayOf("depth")).toMatchObject({
      range: first.statistics.automaticRange,
      source: "opened",
      palette: "magma",
    });
    expect(displayOf("range")).toMatchObject({
      range: { min: 0, max: 2 },
      source: "set",
      typed: { min: "0.0" },
    });

    resetValueImages();
    startVideoFrames("ds-keep", views);
    showVideoFrames([valueFrame(next, 0), valueFrame(rangeFrame(), 0)]);
    expect(displayOf("depth")).toMatchObject({
      range: next.statistics.automaticRange,
      source: "opened",
      palette: "magma",
    });
    expect(displayOf("range")).toMatchObject({ range: { min: 0, max: 2 }, source: "set" });
    expect(displayOf("range").typed).toEqual({});
  });

  it("is kept for the next frames while a frame of another type shows, which takes no range (UI-108)", () => {
    startVideoFrames("ds-other-type", viewsOf("depth"));
    showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)]);
    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH);
    showVideoFrames([valueFrame(other, 1)]);
    expect(setValueRange("depth", { min: 0, max: 1 })).toBe(false);
    expect(displayOf("depth")).toMatchObject({ range: { min: 0.5, max: 2.5 }, source: "own" });
    expect(browser.storage.items.size).toBe(0);

    const next = ramp("depth", 2, 7);
    const images = showVideoFrames([valueFrame(next, 2)]);
    expect(displayOf("depth")).toMatchObject({ range: { min: 1, max: 6 }, source: "opened" });
    expect(canvasOf(images, "depth").paintings.at(-1)).toEqual(painted(next, { min: 1, max: 6 }));
  });
});

describe("the range that a model call on the frames of a view sends (UI-105)", () => {
  const DEPTH_WITH_DEFAULT: PixelValuesJson = { ...DEPTH, default_display_range: [2, 5] };
  const declaring = (view: string, declared: PixelValuesJson): VideoFramesView => ({
    view,
    largestRecorded: null,
    declared: readPixelValues(declared),
  });

  it("is none until the view has a range, then the range on which it opened, whatever frame shows", () => {
    startVideoFrames("ds-call-opened", viewsOf("depth"));
    expect(viewCallRangeOf("depth")).toBeNull();
    // Constant frames show on their own range, and give the view none (UI-97).
    showVideoFrames([valueFrame(shownOf("depth", "uint16", [7, 7, 7], DEPTH), 0)]);
    expect(displayOf("depth").source).toBe("own");
    expect(viewCallRangeOf("depth")).toBeNull();

    const first = ramp("depth", 0, 1000);
    showVideoFrames([valueFrame(first, 1)]);
    const opening = first.statistics.automaticRange;
    expect(viewCallRangeOf("depth")).toEqual(opening);

    // A frame of another type shows on its own range, and leaves the view its range (UI-108).
    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH);
    showVideoFrames([valueFrame(other, 2)]);
    expect(displayOf("depth")).toMatchObject({ range: { min: 0.5, max: 2.5 }, source: "own" });
    expect(viewCallRangeOf("depth")).toEqual(opening);
    // So does a frame that cannot show.
    showVideoFrames([unshowableFrame("depth", 3, null)]);
    expect(viewCallRangeOf("depth")).toEqual(opening);
  });

  it("is the range that the person set, remembered from video to video and after the Workspace closes", () => {
    startVideoFrames("ds-call-set", viewsOf("depth"));
    showVideoFrames([valueFrame(ramp("depth", 0, 1000), 0)]);
    expect(setValueRange("depth", { min: 9007199254740991, max: 18446744073709551615n })).toBe(
      true,
    );
    browser.flushFrames();
    const set = viewCallRangeOf("depth");
    expect(set?.min).toBe(9007199254740991);
    expect(set?.max).toBe(18446744073709551615n);

    startVideoFrames("ds-call-set", viewsOf("depth"));
    expect(viewCallRangeOf("depth")).toEqual(set);
    resetValueImages();
    startVideoFrames("ds-call-set", viewsOf("depth"));
    expect(viewCallRangeOf("depth")).toEqual(set);
  });

  it("is the default display range that the view declares, before any frame shows", () => {
    startVideoFrames("ds-call-default", [declaring("depth", DEPTH_WITH_DEFAULT)]);
    expect(viewCallRangeOf("depth")).toEqual({ min: 2, max: 5 });
    showVideoFrames([valueFrame(shownOf("depth", "float32", [0.5, 1.5], DEPTH_WITH_DEFAULT), 0)]);
    expect(viewCallRangeOf("depth")).toEqual({ min: 2, max: 5 });
    showVideoFrames([valueFrame(ramp("depth", 0, 1000, DEPTH_WITH_DEFAULT), 1)]);
    expect(displayOf("depth").source).toBe("default");
    expect(setValueRange("depth", { min: 3, max: 4 })).toBe(true);
    browser.flushFrames();
    expect(viewCallRangeOf("depth")).toEqual({ min: 3, max: 4 });
  });

  it("is the default display range read by the frames shown, for a view that the video did not name", () => {
    startVideoFrames("ds-call-unnamed", viewsOf("depth"));
    showVideoFrames([valueFrame(shownOf("extra", "float32", [0.5, 1.5], DEPTH_WITH_DEFAULT), 0)]);
    expect(viewCallRangeOf("extra")).toEqual({ min: 2, max: 5 });
  });

  it("is none for a view of ordinary frames", () => {
    startVideoFrames("ds-call-ordinary", viewsOf("rgb"));
    showVideoFrames([ordinaryFrame("rgb", 0)]);
    expect(viewCallRangeOf("rgb")).toBeNull();
  });
});

describe("another range or palette paints the frame shown again, with no request (UI-99)", () => {
  it("at the next animation frame, once, and the next frames show on it", () => {
    startVideoFrames("ds-repaint", viewsOf("depth"));
    const depth = ramp("depth", 1, 6);
    const canvas = canvasOf(showVideoFrames([valueFrame(depth, 0)]), "depth");

    expect(setValueRange("depth", { min: 1, max: 4 })).toBe(true);
    expect(setValueRange("depth", { min: 1, max: 3 })).toBe(true);
    expect(canvas.paintings).toHaveLength(1);
    const revision = valuePaintRevision.value;
    browser.flushFrames();
    expect(canvas.paintings).toHaveLength(2);
    expect(canvas.paintings[1]).toEqual(painted(depth, { min: 1, max: 3 }));
    expect(valuePaintRevision.value).toBe(revision + 1);

    setValuePalette("depth", "turbo");
    browser.flushFrames();
    expect(canvas.paintings[2]).toEqual(
      paintValueImage(depth.image, { min: 1, max: 3 }, "turbo", depth.applicable),
    );
    const next = ramp("depth", 2, 7);
    showVideoFrames([valueFrame(next, 1)]);
    expect(canvas.paintings[3]).toEqual(
      paintValueImage(next.image, { min: 1, max: 3 }, "turbo", next.applicable),
    );
    expect(canvas.paintings).toHaveLength(4);
    expect(fetch).not.toHaveBeenCalled();
  });

  it("paints a view that keeps its frame while another view shows its next one", () => {
    startVideoFrames("ds-repaint-kept", viewsOf("depth", "thermal"));
    const thermal = ramp("thermal", 10, 20);
    const images = showVideoFrames([valueFrame(ramp("depth", 1, 6), 0), valueFrame(thermal, 0)]);
    // A shorter view, say, has no frame here: it keeps its own.
    showVideoFrames([valueFrame(ramp("depth", 2, 7), 1)]);
    expect(displayOf("thermal").shown).toBe(thermal);

    setValuePalette("thermal", "viridis");
    browser.flushFrames();
    expect(canvasOf(images, "thermal").paintings.at(-1)).toEqual(
      paintValueImage(thermal.image, displayOf("thermal").range, "viridis", thermal.applicable),
    );
  });

  it("paints nothing for a view that shows no value frame, whose canvas waits for its next one", () => {
    startVideoFrames("ds-mixed", viewsOf("depth"));
    const first = ramp("depth", 1, 6);
    const images = showVideoFrames([valueFrame(first, 0)]);
    const canvas = canvasOf(images, "depth");

    showVideoFrames([ordinaryFrame("depth", 1)]);
    expect(valueViewDisplays.value).toEqual([]);
    expect(shownViewImageOf("depth")).toBeUndefined();
    setValuePalette("depth", "turbo");
    expect(browser.pendingFrames()).toBe(0);
    expect(canvas.paintings).toHaveLength(1);

    const back = ramp("depth", 2, 7);
    const again = showVideoFrames([valueFrame(back, 2)]);
    expect(again.depth.element).toBe(images.depth.element);
    expect(canvas.paintings).toEqual([
      painted(first, { min: 1, max: 6 }),
      painted(back, { min: 1, max: 6 }),
    ]);
  });
});

describe("the Display settings of a video (UI-94)", () => {
  it("hold one display per view that shows a value frame, in the order of the views", () => {
    startVideoFrames("ds-displays", viewsOf("rgb", "depth", "thermal"));
    const depth = ramp("depth", 1, 6);
    const thermal = ramp("thermal", 10, 20);
    showVideoFrames([ordinaryFrame("rgb", 0), valueFrame(thermal, 0), valueFrame(depth, 0)]);
    const shownBy = () => valueViewDisplays.value.map((display) => [display.view, display.shown]);
    expect(shownBy()).toEqual([
      ["depth", depth],
      ["thermal", thermal],
    ]);

    const next = ramp("depth", 2, 7);
    showVideoFrames([valueFrame(next, 1)]);
    expect(shownBy()).toEqual([
      ["depth", next],
      ["thermal", thermal],
    ]);
    // A view that the video did not name shows after the others.
    const extra = ramp("extra", 1, 6);
    showVideoFrames([valueFrame(extra, 0)]);
    expect(shownBy().map(([view]) => view)).toEqual(["depth", "thermal", "extra"]);
  });

  it("show the settings of ordinary images while a view shows an ordinary frame", () => {
    startVideoFrames("ds-ordinary-settings", viewsOf("depth", "rgb"));
    // Nothing shows yet.
    expect(recordShowsOrdinaryImages.value).toBe(true);
    showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)]);
    expect(recordShowsOrdinaryImages.value).toBe(false);
    showVideoFrames([ordinaryFrame("rgb", 0)]);
    expect(recordShowsOrdinaryImages.value).toBe(true);
    showVideoFrames([unshowableFrame("rgb", 1, null)]);
    expect(recordShowsOrdinaryImages.value).toBe(false);
  });
});

describe("the range and the palette of a frame that may not be shown, for its crops (UI-93)", () => {
  it("are those on which it shows on the canvas now, and reading them opens nothing", () => {
    startVideoFrames("ds-crops", viewsOf("depth"));
    const ahead = ramp("depth", 1, 100);
    expect(frameDisplayOf(ahead)).toEqual({
      range: ahead.statistics.automaticRange,
      source: "own",
      palette: "gray",
    });
    // The view did not open on it: a constant frame shown next takes its own range.
    showVideoFrames([valueFrame(shownOf("depth", "uint16", [7, 7], DEPTH), 0)]);
    expect(displayOf("depth")).toMatchObject({ range: { min: 7, max: 8 }, source: "own" });

    showVideoFrames([valueFrame(ramp("depth", 1, 6), 1)]);
    expect(frameDisplayOf(ahead)).toEqual({
      range: { min: 1, max: 6 },
      source: "opened",
      palette: "gray",
    });
    setValuePalette("depth", "viridis");
    setValueRange("depth", { min: 2, max: 5 });
    browser.flushFrames();
    expect(frameDisplayOf(ahead)).toEqual({
      range: { min: 2, max: 5 },
      source: "set",
      palette: "viridis",
    });
    const other = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH);
    expect(frameDisplayOf(other)).toEqual({
      range: { min: 0.5, max: 2.5 },
      source: "own",
      palette: "viridis",
    });
  });
});

describe("before a video starts, and once its frames are cleared", () => {
  it("no frame shows", () => {
    expect(showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)])).toEqual({});
    expect(valueViewDisplays.value).toEqual([]);

    startVideoFrames("ds-cleared", viewsOf("depth"));
    showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)]);
    clearRecordImages();
    expect(showVideoFrames([valueFrame(ramp("depth", 2, 7), 1)])).toEqual({});
    expect(valueViewDisplays.value).toEqual([]);
    expect(shownViewImageOf("depth")).toBeUndefined();
    expect(browser.canvases).toHaveLength(1);
  });

  it("no frame shows once a record of still images takes the place of the video", () => {
    startVideoFrames("ds-still", viewsOf("depth"));
    showVideoFrames([valueFrame(ramp("depth", 1, 6), 0)]);
    const still = ramp("depth", 3, 9);
    showRecordImages("ds-still", {
      views: [{ kind: "value", view: "depth", id: "img-depth", shown: still }],
      notices: [],
    });
    expect(showVideoFrames([valueFrame(ramp("depth", 2, 7), 1)])).toEqual({});
    expect(valueViewDisplays.value.map((display) => display.shown)).toEqual([still]);
  });
});

describe("the frames that leave", () => {
  // Their numbers are as large as their files: the browser must be able to free them while the
  // video plays, and once it closes.

  /** Show a value frame, and return weak references to it and to its numbers. */
  function showFrameToLetGo(): WeakRef<object>[] {
    const frame = ramp("depth", 1, 6);
    showVideoFrames([valueFrame(frame, 0)]);
    expect(valueViewDisplays.value).toHaveLength(1);
    return [new WeakRef(frame), new WeakRef(frame.image.data)];
  }

  it.each([
    [
      "the next frame of its view shows",
      () => void showVideoFrames([valueFrame(ramp("depth", 2, 7), 1)]),
    ],
    ["its view shows an ordinary frame", () => void showVideoFrames([ordinaryFrame("depth", 1)])],
    ["the frames of the video are cleared", clearRecordImages],
    ["the next video starts", () => startVideoFrames("ds-let-go", viewsOf("depth"))],
    ["the Workspace closes", resetValueImages],
  ])("are let go when %s, though no view reads the displays again", async (_, leave) => {
    startVideoFrames("ds-let-go", viewsOf("depth"));
    const frame = showFrameToLetGo();
    leave();
    // A weak reference holds its target to the end of the task in which it was made.
    await new Promise((resolve) => setTimeout(resolve, 0));
    collectGarbage();
    expect(frame.map((reference) => reference.deref() === undefined)).toEqual([true, true]);
  });
});
