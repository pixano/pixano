/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { loadImagesFromViews } from "../imageLoadUtils";
import type { PixelValues } from "$lib/api/restTypes";
import type { RecordViewImage } from "$lib/stores/valueImageStores.svelte";
import { BaseSchema, type Image } from "$lib/types/dataset";
import { npyOf, pngOf } from "$lib/valueImages/__tests__/valueImageTestFiles";
import { readViewsPixelValues } from "$lib/valueImages/pixelValues";

// The images of a record's views, each file fetched once (UI-93): the numbers of a value image
// kept as its file holds them (DATA-64), an ordinary image decoded as the Workspace always decoded
// them, a 16-bit color one included (UI-103).

// image-js's ES modules import one another in a circle that node does not resolve: its CommonJS
// build is the same code.
vi.mock("image-js", () => import("image-js/lib/index.js") as Promise<typeof import("image-js")>);

/** An `ImageData` of the browser. */
class StubImageData {
  constructor(
    readonly data: Uint8ClampedArray,
    readonly width: number,
    readonly height: number,
  ) {}
}

/** The bitmap of an ordinary image, which keeps the RGBA bytes drawn into it. */
interface StubBitmap {
  readonly width: number;
  readonly height: number;
  readonly rgba: number[];
}

class StubOffscreenCanvas {
  drawn: StubImageData | null = null;
  constructor(
    readonly width: number,
    readonly height: number,
  ) {}
  getContext(kind: string) {
    expect(kind).toBe("2d");
    return { putImageData: (image: StubImageData) => (this.drawn = image) };
  }
}

let files: Map<string, Uint8Array>;
let fetched: string[];

beforeEach(() => {
  files = new Map();
  fetched = [];
  vi.stubGlobal("ImageData", StubImageData);
  vi.stubGlobal("OffscreenCanvas", StubOffscreenCanvas);
  vi.stubGlobal("createImageBitmap", (canvas: StubOffscreenCanvas) =>
    Promise.resolve({
      width: canvas.width,
      height: canvas.height,
      rgba: Array.from(canvas.drawn?.data ?? []),
    } satisfies StubBitmap),
  );
  vi.stubGlobal("fetch", (url: string) => {
    fetched.push(url);
    const bytes = files.get(url);
    return Promise.resolve(
      bytes
        ? new Response(bytes, { status: 200 })
        : new Response("missing", { status: 404, statusText: "Not Found" }),
    );
  });
});

afterEach(() => {
  vi.unstubAllGlobals();
});

/**
 * The image of a view, at this URL of the media folder, of the size that the dataset records; the
 * browser asks for it from the root of the app.
 */
function imageAt(id: string, url: string, bytes: Uint8Array | null, width = 0, height = 0): Image {
  if (bytes) files.set(`/${url}`, bytes);
  return {
    id,
    table_info: { name: "image", group: "views", base_schema: BaseSchema.Image },
    data: { url, width, height, format: "" },
  } as unknown as Image;
}

/** The pixel values of a view as `GET /datasets/{id}` answers them (API-95). */
const declared = (values: Pick<PixelValues, "modality" | "dtype"> & Partial<PixelValues>) => ({
  pixel_values: {
    unit: null,
    scale: 1,
    offset: 0,
    valid_range: null,
    invalid_values: [],
    default_display_range: null,
    ...values,
  },
});

const viewOf = (entries: readonly RecordViewImage[], view: string) =>
  entries.find((entry) => entry.view === view);

const bitmapOf = (entry: RecordViewImage | undefined): StubBitmap => {
  if (entry?.kind !== "ordinary") throw new Error("not an ordinary image");
  return entry.image.element as unknown as StubBitmap;
};

describe("loadImagesFromViews", () => {
  it("keeps the numbers of a value image as its file holds them, each file fetched once", async () => {
    const pixelValues = readViewsPixelValues({
      depth: declared({ modality: "depth", dtype: "uint16", invalid_values: [0] }),
    });
    const views = {
      rgb: imageAt(
        "img-rgb",
        "media/rgb.png",
        pngOf([10, 20, 30, 40, 50, 60], 2, 1, {
          bitDepth: 8,
          colorType: 2,
        }),
      ),
      depth: imageAt(
        "img-d",
        "media/depth.npy",
        npyOf([0, 1, 2, 3, 4, 65535], "uint16", 2, 3),
        3,
        2,
      ),
    };

    const { views: entries, notices } = await loadImagesFromViews(views, {
      sortKeys: true,
      filterImages: true,
      pixelValues,
    });

    expect(fetched.sort()).toEqual(["/media/depth.npy", "/media/rgb.png"]);
    expect(entries.map((entry) => entry.view)).toEqual(["depth", "rgb"]);
    const depth = viewOf(entries, "depth");
    if (depth?.kind !== "value") throw new Error("not a value image");
    expect(depth.id).toBe("img-d");
    expect(depth.shown.fileName).toBe("depth.npy");
    expect(depth.shown.image.dtype).toBe("uint16");
    expect(Array.from(depth.shown.image.data as Uint16Array)).toEqual([0, 1, 2, 3, 4, 65535]);
    expect(depth.shown.applicable?.invalidValues).toEqual([0]);
    expect(depth.shown.notices).toEqual([]);
    expect(notices).toEqual([]);
    // An ordinary image of 8 bits shows its own colors, as it always did.
    expect(bitmapOf(viewOf(entries, "rgb"))).toEqual({
      width: 2,
      height: 1,
      rgba: [10, 20, 30, 255, 40, 50, 60, 255],
    });
  });

  it("shows each channel of a 16-bit color image from 0, black, to 65535, full (UI-103)", async () => {
    const views = {
      color: imageAt(
        "img-c",
        "media/color16.png",
        pngOf([0, 32768, 65535, 256, 511, 40000], 2, 1, { bitDepth: 16, colorType: 2 }),
      ),
    };
    const { views: entries } = await loadImagesFromViews(views);
    expect(bitmapOf(viewOf(entries, "color")).rgba).toEqual([0, 128, 255, 255, 1, 1, 156, 255]);
  });

  it("says why it cannot show a file or read the pixel values of a view, and shows the others", async () => {
    const pixelValues = readViewsPixelValues({
      thermal: declared({ modality: "thermal", dtype: "float32", scale: 0 }),
    });
    const views = {
      thermal: imageAt("img-t", "media/thermal.npy", npyOf([1.5, 2.5], "float32", 1, 2)),
      flow: imageAt(
        "img-f",
        "media/flow.npy",
        npyOf([1, 2, 3, 4], "float32", 1, 2, { shape: [1, 2, 2] }),
      ),
    };
    const { views: entries, notices } = await loadImagesFromViews(views, { pixelValues });
    expect(entries.map((entry) => entry.view)).toEqual(["thermal"]);
    const thermal = viewOf(entries, "thermal");
    // Pixel values that cannot be read are none: the file shows as it holds its numbers.
    expect(thermal?.kind === "value" && thermal.shown.declared).toBeNull();
    expect(notices.map((notice) => notice.view)).toEqual(["flow", "thermal"]);
    expect(notices[0].text).toContain("'flow.npy'");
    expect(notices[1].text).toBe(
      "The pixel values of the view 'thermal' cannot be read: the scale of a conversion must not be 0",
    );
  });

  it("shows the other views of a record beside an ordinary image that image-js cannot decode, which it names", async () => {
    const views = {
      depth: imageAt("img-d", "media/depth.npy", npyOf([1, 2], "uint16", 1, 2)),
      // A color PNG is an ordinary image, which image-js decodes, and it decodes no interlaced PNG.
      rgb: imageAt(
        "img-rgb",
        "media/rgb.png",
        pngOf([10, 20, 30, 40, 50, 60], 2, 1, { bitDepth: 8, colorType: 2, interlaced: true }),
      ),
    };
    const { views: entries, notices } = await loadImagesFromViews(views);
    expect(entries.map((entry) => entry.view)).toEqual(["depth"]);
    expect(notices).toEqual([
      { view: "rgb", text: "'rgb.png' cannot be decoded: Interlace method 1 not supported" },
    ]);
  });

  it("shows the other views of a record beside a value image of no pixel, which it names", async () => {
    const views = {
      depth: imageAt("img-d", "media/empty.npy", npyOf([], "uint16", 0, 5)),
      thermal: imageAt("img-t", "media/t.npy", npyOf([1, 2], "uint16", 1, 2)),
    };
    const { views: entries, notices } = await loadImagesFromViews(views);
    expect(entries.map((entry) => entry.view)).toEqual(["thermal"]);
    expect(notices).toHaveLength(1);
    expect(notices[0].view).toBe("depth");
    expect(notices[0].text).toContain("'empty.npy' holds an array of shape (0, 5)");
  });

  it("names both sizes when a file is of another size than the dataset records (UI-108)", async () => {
    const views = {
      depth: imageAt("img-d", "media/d.npy", npyOf([1, 2, 3, 4, 5, 6], "uint16", 2, 3), 640, 480),
    };
    const { views: entries } = await loadImagesFromViews(views);
    const depth = viewOf(entries, "depth");
    expect(depth?.kind === "value" && depth.shown.notices).toEqual([
      "'d.npy' is 3 × 2 pixels, while the dataset records 640 × 480.",
    ]);
  });

  it("fails as before when a file cannot be fetched", async () => {
    const views = { rgb: imageAt("img-rgb", "media/gone.png", null) };
    await expect(loadImagesFromViews(views)).rejects.toThrow(
      "The image of the view 'rgb' could not be loaded: 404 Not Found",
    );
  });
});
