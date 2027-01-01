/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  cropCanvasSizeOf,
  drawImageCrop,
  drawOrdinaryCrop,
  paintValueCrop,
  type CropCanvas,
} from "../imageCropDrawing";
import {
  NO_VALUE_DARK_COLOR,
  NO_VALUE_DARK_RGB,
  NO_VALUE_LIGHT_COLOR,
  NO_VALUE_LIGHT_RGB,
} from "../konvaConstants";
import { checkerSquareOf } from "../valueImageDrawing";
import { toRawAnnotation } from "$lib/api/adapters";
import type { RecordComponentResponse } from "$lib/api/restTypes";
import {
  resetValueImages,
  setValueRange,
  showRecordImages,
  valueViewDisplays,
} from "$lib/stores/valueImageStores.svelte";
import {
  Annotation,
  BaseSchema,
  WorkspaceType,
  type Image,
  type OrdinaryViewImage,
  type PaintedViewImage,
} from "$lib/types/dataset";
import type { ItemsMeta } from "$lib/types/workspace";
import { defineAnnotationThumbnail } from "$lib/utils/entityLookupUtils";
import { loadImagesFromViews } from "$lib/utils/imageLoadUtils";
import { shownOf } from "$lib/valueImages/__tests__/shownImages";
import { npyOf, tiffOf } from "$lib/valueImages/__tests__/valueImageTestFiles";
import type { ValueRange } from "$lib/valueImages/exactNumbers";
import { PALETTE_NAMES, paletteOf } from "$lib/valueImages/palettes";
import { readViewsPixelValues, type PixelValuesJson } from "$lib/valueImages/pixelValues";
import { paintValueImage } from "$lib/valueImages/valuePainting";

// The crops of a still image in the inspector, an entity card and the relink menu (UI-93): drawn
// from the image that the Workspace shows, a value image's from the colors that it paints on the
// range and the palette of the view, never blended, over the checkerboard where it holds no value
// (UI-102), and painted again with them (UI-99); an ordinary image's smoothed, a TIFF's included.

// image-js's ES modules import one another in a circle that node does not resolve: its CommonJS
// build is the same code.
vi.mock("image-js", () => import("image-js/lib/index.js") as Promise<typeof import("image-js")>);

const DEPTH: PixelValuesJson = { modality: "depth", dtype: "uint16", invalid_values: [0] };

const DARK = [...NO_VALUE_DARK_RGB, 255];
const LIGHT = [...NO_VALUE_LIGHT_RGB, 255];
const TRANSPARENT = [0, 0, 0, 0];

/** The least distance, in units of red, green and blue, from the checkerboard to any palette. */
const MIN_PALETTE_DISTANCE = 120;

/** A value image of a view, as the Workspace paints it on a range and a palette. */
function paintedOf(
  numbers: ReadonlyArray<number | bigint>,
  width: number,
  declared: PixelValuesJson,
  range: ValueRange,
  palette: "gray" | "turbo" = "gray",
): PaintedViewImage {
  const shown = shownOf("depth", declared.dtype as "uint16", numbers, declared, { width });
  const rgba = paintValueImage(shown.image, range, palette, shown.applicable);
  return { kind: "value", view: "depth", width, height: numbers.length / width, rgba };
}

/** The color of the pixel (x, y) of colors of `width` pixels per row. */
function pixelAt(colors: Uint8ClampedArray, width: number, x: number, y: number): number[] {
  const at = (y * width + x) * 4;
  return Array.from(colors.subarray(at, at + 4));
}

/** An `ImageData` of the browser. */
class StubImageData {
  constructor(
    readonly data: Uint8ClampedArray,
    readonly width: number,
    readonly height: number,
  ) {}
}

/** A canvas of the browser, which keeps what is drawn on it. */
function stubCanvas(): CropCanvas & { readonly calls: unknown[][] } {
  const calls: unknown[][] = [];
  const context = {
    set imageSmoothingEnabled(smoothing: boolean) {
      calls.push(["smoothing", smoothing]);
    },
    set imageSmoothingQuality(quality: string) {
      calls.push(["quality", quality]);
    },
    drawImage: (...args: unknown[]) => calls.push(["drawImage", ...args]),
    putImageData: (image: StubImageData, x: number, y: number) =>
      calls.push(["putImageData", image, x, y]),
  } as unknown as CanvasRenderingContext2D;
  return { width: 0, height: 0, calls, getContext: () => context };
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("the canvas of a crop", () => {
  it("has the size of the crop on the screen in the pixels of the device, one at least", () => {
    expect(cropCanvasSizeOf({ width: 36, height: 18 }, 2)).toEqual({ width: 72, height: 36 });
    expect(cropCanvasSizeOf({ width: 36, height: 13.5 }, 1.25)).toEqual({ width: 45, height: 17 });
    expect(cropCanvasSizeOf({ width: 36, height: 18 }, 0)).toEqual({ width: 36, height: 18 });
    expect(cropCanvasSizeOf({ width: 0.2, height: 0.2 }, 1)).toEqual({ width: 1, height: 1 });
  });

  it("is checkered in the colors of the canvas behind a value image", () => {
    const hex = (rgb: readonly number[]) =>
      `#${rgb.map((byte) => byte.toString(16).padStart(2, "0")).join("")}`;
    expect(hex(NO_VALUE_DARK_RGB)).toBe(NO_VALUE_DARK_COLOR);
    expect(hex(NO_VALUE_LIGHT_RGB)).toBe(NO_VALUE_LIGHT_COLOR);
  });

  it("shows a pixel that holds no value in colors that no palette gives nor comes near (UI-102)", () => {
    // A NaN between two grays of a ramp, in a crop of one canvas pixel per image pixel: smaller
    // than a square of the checkerboard, it shows one of its colors alone.
    const ramp = shownOf("depth", "float32", [0, 0.5, NaN, 0.75, 1]);
    const rgba = paintValueImage(ramp.image, { min: 0, max: 1 }, "gray", ramp.applicable);
    const painted: PaintedViewImage = { kind: "value", view: "depth", width: 5, height: 1, rgba };
    const crop = { x: 0, y: 0, width: 5, height: 1 };
    const squares = [1, 2].map((square) =>
      pixelAt(paintValueCrop(painted, crop, { width: 5, height: 1 }, square), 5, 2, 0),
    );
    expect(squares[0]).not.toEqual(squares[1]);
    for (const [red, green, blue, alpha] of squares) {
      expect(alpha).toBe(255);
      for (const palette of PALETTE_NAMES) {
        const { rgb } = paletteOf(palette);
        let nearest = Infinity;
        for (let index = 0; index < rgb.length; index += 3) {
          const distance = Math.hypot(
            rgb[index] - red,
            rgb[index + 1] - green,
            rgb[index + 2] - blue,
          );
          nearest = Math.min(nearest, distance);
        }
        expect(nearest, `${[red, green, blue].join(",")} from ${palette}`).toBeGreaterThanOrEqual(
          MIN_PALETTE_DISTANCE,
        );
      }
    }
  });
});

describe("the crop of a value image (UI-93, UI-102)", () => {
  // 3 × 2 numbers: 0 holds no value, and 10 to 50 lie on the range 10 to 50.
  const image = paintedOf([0, 10, 20, 30, 40, 50], 3, DEPTH, { min: 10, max: 50 });
  const whole = { x: 0, y: 0, width: 3, height: 2 };

  it("gives each pixel of its canvas the color of the pixel of the image under it, never blended", () => {
    const colors = paintValueCrop(image, whole, { width: 6, height: 4 }, 1);
    for (let y = 0; y < 4; y++) {
      for (let x = 0; x < 6; x++) {
        const source = pixelAt(image.rgba, 3, Math.floor(x / 2), Math.floor(y / 2));
        if (source[3] !== 0) expect(pixelAt(colors, 6, x, y)).toEqual(source);
      }
    }
    // In gray, the minimum black and the maximum white (DATA-61).
    expect(pixelAt(colors, 6, 2, 0)).toEqual([0, 0, 0, 255]);
    expect(pixelAt(colors, 6, 5, 3)).toEqual([255, 255, 255, 255]);
    // Reduced, it takes the pixel under the center of each pixel of its canvas.
    expect(pixelAt(paintValueCrop(image, whole, { width: 1, height: 1 }, 1), 1, 0, 0)).toEqual(
      pixelAt(image.rgba, 3, 1, 1),
    );
  });

  it("shows the checkerboard where the image holds no value, a dark square first, as the canvas does", () => {
    const fine = paintValueCrop(image, whole, { width: 6, height: 4 }, 1);
    expect([0, 1].flatMap((y) => [0, 1].map((x) => pixelAt(fine, 6, x, y)))).toEqual([
      DARK,
      LIGHT,
      LIGHT,
      DARK,
    ]);
    // The squares keep their size on the screen, whatever the size of the image's pixels.
    const empty = paintedOf([0], 1, DEPTH, { min: 1, max: 2 });
    const coarse = paintValueCrop(
      empty,
      { x: 0, y: 0, width: 1, height: 1 },
      { width: 8, height: 8 },
      2,
    );
    for (let y = 0; y < 8; y++) {
      for (let x = 0; x < 8; x++) {
        const dark = (Math.floor(x / 2) + Math.floor(y / 2)) % 2 === 0;
        expect(pixelAt(coarse, 8, x, y)).toEqual(dark ? DARK : LIGHT);
      }
    }
  });

  it("leaves transparent what lies beyond the image, and nothing else", () => {
    const colors = paintValueCrop(
      image,
      { x: -1, y: 1, width: 3, height: 2 },
      { width: 3, height: 2 },
      1,
    );
    expect(pixelAt(colors, 3, 0, 0)).toEqual(TRANSPARENT);
    expect(pixelAt(colors, 3, 1, 0)).toEqual(pixelAt(image.rgba, 3, 0, 1));
    expect(pixelAt(colors, 3, 2, 0)).toEqual(pixelAt(image.rgba, 3, 1, 1));
    for (let x = 0; x < 3; x++) expect(pixelAt(colors, 3, x, 1)).toEqual(TRANSPARENT);
    // A crop of no area shows nothing.
    const none = paintValueCrop(
      image,
      { x: 0, y: 0, width: 0, height: 2 },
      { width: 2, height: 2 },
      1,
    );
    expect(Array.from(none).every((byte) => byte === 0)).toBe(true);
  });

  it("shows the pattern on an invalid 18446744073709551615 of a uint64 view, a color on the number below (DATA-66)", () => {
    const declared: PixelValuesJson = {
      modality: "depth",
      dtype: "uint64",
      invalid_values: ["18446744073709551615"],
    };
    const shown = shownOf(
      "deep",
      "uint64",
      [18446744073709551614n, 18446744073709551615n],
      declared,
    );
    const rgba = paintValueImage(
      shown.image,
      { min: 0, max: 18446744073709551614n },
      "turbo",
      shown.applicable,
    );
    const deep: PaintedViewImage = { kind: "value", view: "deep", width: 2, height: 1, rgba };
    const colors = paintValueCrop(
      deep,
      { x: 0, y: 0, width: 2, height: 1 },
      { width: 2, height: 1 },
      1,
    );
    expect(pixelAt(colors, 2, 0, 0)).toEqual(pixelAt(rgba, 2, 0, 0));
    expect(pixelAt(colors, 2, 0, 0)[3]).toBe(255);
    expect(pixelAt(colors, 2, 1, 0)).toEqual(LIGHT);
  });

  it("is drawn on its canvas in the pixels of the device, checkered in squares of the screen", () => {
    vi.stubGlobal("ImageData", StubImageData);
    const canvas = stubCanvas();
    drawImageCrop(canvas, image, whole, { width: 3, height: 1.5 }, 2);
    expect([canvas.width, canvas.height]).toEqual([6, 3]);
    expect(canvas.calls).toHaveLength(1);
    const [call, painted, x, y] = canvas.calls[0] as [string, StubImageData, number, number];
    expect([call, x, y, painted.width, painted.height]).toEqual(["putImageData", 0, 0, 6, 3]);
    expect(painted.data).toEqual(
      paintValueCrop(image, whole, { width: 6, height: 3 }, checkerSquareOf(2)),
    );
  });
});

describe("the crop of an ordinary image (UI-103)", () => {
  const element = { width: 640, height: 480 } as ImageBitmap;
  const photo: OrdinaryViewImage = {
    kind: "ordinary",
    view: "rgb",
    element,
    width: 640,
    height: 480,
  };

  it("is drawn smoothed from the image that the Workspace decoded, the part beyond it left empty", () => {
    const canvas = stubCanvas();
    drawOrdinaryCrop(
      canvas.getContext("2d"),
      photo,
      { x: -10, y: 470, width: 40, height: 20 },
      { width: 80, height: 40 },
    );
    expect(canvas.calls).toEqual([
      ["smoothing", true],
      ["quality", "high"],
      ["drawImage", element, 0, 470, 30, 10, 20, 0, 60, 20],
    ]);
  });

  it("draws nothing of a crop beyond the image", () => {
    const canvas = stubCanvas();
    drawImageCrop(
      canvas,
      photo,
      { x: 640, y: 0, width: 40, height: 20 },
      { width: 36, height: 18 },
      1,
    );
    expect([canvas.width, canvas.height]).toEqual([36, 18]);
    expect(canvas.calls).toEqual([]);
  });
});

describe("the crops of the images of a record, from its files to their canvases", () => {
  let files: Map<string, Uint8Array>;
  let fetched: string[];
  let pendingFrames: FrameRequestCallback[];

  beforeEach(() => {
    files = new Map();
    fetched = [];
    pendingFrames = [];
    vi.stubGlobal("ImageData", StubImageData);
    // An ordinary image is decoded into a bitmap, which keeps its size and its colors.
    vi.stubGlobal(
      "OffscreenCanvas",
      class {
        drawn: StubImageData | null = null;
        constructor(
          readonly width: number,
          readonly height: number,
        ) {}
        getContext() {
          return { putImageData: (image: StubImageData) => (this.drawn = image) };
        }
      },
    );
    vi.stubGlobal(
      "createImageBitmap",
      (canvas: { width: number; height: number; drawn: StubImageData | null }) =>
        Promise.resolve({
          width: canvas.width,
          height: canvas.height,
          rgba: Array.from(canvas.drawn?.data ?? []),
        }),
    );
    // A value image is painted on a canvas of its size.
    vi.stubGlobal("document", {
      createElement: () => ({
        width: 0,
        height: 0,
        getContext: () => ({ putImageData: () => undefined }),
      }),
    });
    vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) => {
      pendingFrames.push(callback);
      return pendingFrames.length;
    });
    vi.stubGlobal("cancelAnimationFrame", () => (pendingFrames = []));
    vi.stubGlobal("fetch", (url: string) => {
      fetched.push(url);
      const bytes = files.get(url);
      return Promise.resolve(
        bytes ? new Response(bytes, { status: 200 }) : new Response("missing", { status: 404 }),
      );
    });
  });

  afterEach(() => {
    resetValueImages();
  });

  /** The image of a view, at this URL, of which the dataset records no size. */
  function imageAt(id: string, url: string, bytes: Uint8Array): Image {
    files.set(`/${url}`, bytes);
    return {
      id,
      table_info: { name: "images", group: "views", base_schema: BaseSchema.Image },
      data: { url, width: 0, height: 0, format: "" },
    } as unknown as Image;
  }

  /** A box of a view, as the Workspace reads it. */
  function boxOn(view: string, coords: number[], is_normalized: boolean): Annotation {
    const component = {
      id: `box-${view}`,
      record_id: "record-1",
      view_id: `view-${view}`,
      entity_id: "entity-1",
      source_type: "human",
      source_name: "Pixano",
      source_metadata: "{}",
      created_at: "",
      updated_at: "",
      coords,
      format: "xywh",
      is_normalized,
      confidence: 1,
    } as RecordComponentResponse;
    const raw = toRawAnnotation(component, new Map([[`view-${view}`, view]]), "bboxes");
    return Annotation.deepCreateInstanceArray({ bboxes: [raw] }).bboxes[0];
  }

  it("draws a value image's crop on its view's range, and again on another one, with no request", async () => {
    // 2 × 2 numbers: 0 holds no value; the view opens on 1000 to 3000, its automatic range.
    const views = {
      depth: imageAt("img-d", "media/depth.npy", npyOf([0, 1000, 2000, 3000], "uint16", 2, 2)),
    };
    const pixelValues = readViewsPixelValues({
      depth: {
        pixel_values: {
          modality: "depth",
          dtype: "uint16",
          unit: null,
          scale: 1,
          offset: 0,
          valid_range: null,
          invalid_values: [0],
          default_display_range: null,
        },
      },
    });
    showRecordImages("ds-crop", await loadImagesFromViews(views, { pixelValues }));
    const shown = valueViewDisplays.value[0].shown;

    const thumbnail = defineAnnotationThumbnail(
      { type: WorkspaceType.IMAGE } as ItemsMeta,
      views,
      boxOn("depth", [0, 0, 2, 2], false),
    );
    if (thumbnail?.kind !== "still") throw new Error("no crop of the still image");
    const drawn = (): Uint8ClampedArray => {
      const canvas = stubCanvas();
      drawImageCrop(canvas, thumbnail.image, thumbnail.rect, { width: 2, height: 2 }, 1);
      return (canvas.calls[0][1] as StubImageData).data;
    };
    const colorsOn = (range: ValueRange) =>
      paintValueImage(shown.image, range, "gray", shown.applicable);

    const before = drawn();
    expect(pixelAt(before, 2, 0, 0)).toEqual(DARK);
    for (const [x, y] of [
      [1, 0],
      [0, 1],
      [1, 1],
    ]) {
      expect(pixelAt(before, 2, x, y)).toEqual(
        pixelAt(colorsOn({ min: 1000, max: 3000 }), 2, x, y),
      );
    }

    expect(setValueRange("depth", { min: 1000, max: 2000 })).toBe(true);
    for (const frame of pendingFrames.splice(0)) frame(0);
    const after = drawn();
    expect(pixelAt(after, 2, 0, 1)).toEqual([255, 255, 255, 255]);
    expect(after).not.toEqual(before);
    for (const [x, y] of [
      [1, 0],
      [0, 1],
      [1, 1],
    ]) {
      expect(pixelAt(after, 2, x, y)).toEqual(pixelAt(colorsOn({ min: 1000, max: 2000 }), 2, x, y));
    }
    expect(fetched).toEqual(["/media/depth.npy"]);
  });

  it("draws an ordinary TIFF's crop from the image that the Workspace decoded", async () => {
    // 4 × 2 pixels of 8-bit RGB, which an <img> of Chrome would not decode.
    const rgb = Array.from({ length: 4 * 2 * 3 }, (_, index) => index * 10);
    const views = {
      rgb: imageAt(
        "img-rgb",
        "media/rgb.tif",
        tiffOf(rgb, "uint8", 4, 2, { samplesPerPixel: 3, photometric: 2 }),
      ),
    };
    const loaded = showRecordImages("ds-tiff", await loadImagesFromViews(views));
    const bitmap = loaded.rgb[0].element;

    const thumbnail = defineAnnotationThumbnail(
      { type: WorkspaceType.IMAGE } as ItemsMeta,
      views,
      boxOn("rgb", [0.5, 0, 0.5, 1], true),
    );
    expect(thumbnail).toMatchObject({
      kind: "still",
      image: { kind: "ordinary", element: bitmap, width: 4, height: 2 },
      rect: { x: 2, y: 0, width: 2, height: 2 },
    });
    if (thumbnail?.kind !== "still") return;
    const canvas = stubCanvas();
    drawImageCrop(canvas, thumbnail.image, thumbnail.rect, { width: 18, height: 18 }, 2);
    expect(canvas.calls).toEqual([
      ["smoothing", true],
      ["quality", "high"],
      ["drawImage", bitmap, 2, 0, 2, 2, 0, 0, 36, 36],
    ]);
    // The decoded bitmap holds the TIFF's colors, and its file was fetched once.
    expect((bitmap as unknown as { rgba: number[] }).rgba.slice(0, 4)).toEqual([0, 10, 20, 255]);
    expect(fetched).toEqual(["/media/rgb.tif"]);
  });
});
