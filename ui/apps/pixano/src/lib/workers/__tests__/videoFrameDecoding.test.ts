/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it, vi } from "vitest";

import {
  frameFileFormatOf,
  frameReadingOf,
  readFrame,
  transferListOf,
  withOwnBuffer,
  type FrameReadResult,
} from "../videoFrameDecoding";
import type { FrameDecodeContext, FrameWorkerResponse } from "../videoFrameProtocol";
import { FRAME_HEAD_BYTES } from "$lib/constants/videoFrameConstants";
import {
  FILE_FIXTURES,
  fixtureBytes,
  PAETH_PNG_FIXTURES,
  PAST_END_PNG_FIXTURES,
  PLAIN_PNG_FIXTURES,
  PNG_FIXTURES,
  WRONG_ADLER_FIXTURES,
} from "$lib/valueImages/__tests__/valueImageFixtures";
import {
  npyOf,
  numbersOf,
  pngOf,
  repositoryFile,
  tiffOf,
} from "$lib/valueImages/__tests__/valueImageTestFiles";
import { readPixelValues, type PixelValuesJson } from "$lib/valueImages/pixelValues";
import { isPng } from "$lib/valueImages/png";
import {
  otherSizeNotice,
  otherTypeNotice,
  valueReadoutAt,
  type ShownValueImage,
} from "$lib/valueImages/shownValueImage";
import { readValueImage } from "$lib/valueImages/valueImageFiles";
import { valueStatistics } from "$lib/valueImages/valueRanges";

// A frame of a video is decoded by what its file holds (DATA-64), in the worker, with no DOM: its
// first bytes say whether the browser's own decoder gets it, as every frame did before, or whether
// the worker reads it whole (UI-93, UI-103). Its numbers reach the page exactly (DATA-66).

// image-js's ES modules import one another in a circle that node does not resolve: its CommonJS
// build is the same code.
vi.mock("image-js", () => import("image-js/lib/index.js") as Promise<typeof import("image-js")>);

const DEPTH_PNG = "tests/assets/depth_images/000067.png";
const SMALL_DEPTH_PNG = "tests/assets/depth_images/000934.png";
const UINT64_MAX = 2n ** 64n - 1n;

/** The frame of a view, as the page tells it to the worker. */
function contextOf(
  options: Partial<Omit<FrameDecodeContext, "pixelValues">> & {
    readonly declared?: PixelValuesJson | null;
  } = {},
): FrameDecodeContext {
  const { declared = null, ...frame } = options;
  return {
    view: "depth",
    frameIndex: 0,
    fileName: "000000.npy",
    recorded: null,
    pixelValues: readPixelValues(declared),
    ...frame,
  };
}

const headOf = (bytes: Uint8Array) => bytes.subarray(0, FRAME_HEAD_BYTES);

function shownOf(read: FrameReadResult): ShownValueImage {
  if (read.kind !== "value") throw new Error(`expected a value frame, got ${read.kind}`);
  return read.shown;
}

/** The answer of the worker that hands a value frame to the page. */
function valueAnswerOf(shown: ShownValueImage): FrameWorkerResponse {
  return {
    requestId: 1,
    ok: true,
    type: "decodeFrame",
    missing: false,
    decoded: { kind: "value", shown },
  };
}

/** What the page receives of an answer, as `postMessage` hands it over with its transfer list. */
function received(message: FrameWorkerResponse): ShownValueImage {
  const clone = structuredClone(message, { transfer: transferListOf(message) });
  if (!clone.ok || clone.type !== "decodeFrame" || clone.missing !== false) {
    throw new Error("expected a decoded frame");
  }
  if (clone.decoded.kind !== "value") throw new Error("expected a value frame");
  return clone.decoded.shown;
}

/** The 8-bit gray PNG, color PNGs and the other PNGs of the tests, by name. */
function everyPng(): Array<[string, Uint8Array]> {
  const fixtures = {
    ...PNG_FIXTURES,
    ...PLAIN_PNG_FIXTURES,
    ...PAETH_PNG_FIXTURES,
    ...WRONG_ADLER_FIXTURES,
    ...PAST_END_PNG_FIXTURES,
    png16bitColor: FILE_FIXTURES.png16bitColor,
  };
  const pngs: Array<[string, Uint8Array]> = Object.entries(fixtures)
    .map(([name, fixture]): [string, Uint8Array] => [name, fixtureBytes(fixture)])
    .filter(([, bytes]) => isPng(bytes));
  return [
    ...pngs,
    ["gray8", pngOf([0, 1, 254, 255], 2, 2, { bitDepth: 8 })],
    ["rgb8", pngOf(new Array(12).fill(128), 2, 2, { bitDepth: 8, colorType: 2 })],
    ["grayAlpha16", pngOf([1000, 65535, 2000, 65535], 2, 1, { colorType: 4 })],
    ["palette", pngOf([0, 1, 2, 3], 2, 2, { bitDepth: 8, colorType: 3 })],
    ["depth", repositoryFile(DEPTH_PNG)],
    ["smallDepth", repositoryFile(SMALL_DEPTH_PNG)],
  ];
}

describe("frameFileFormatOf", () => {
  it("tells a .npy, a PNG and a TIFF by their first bytes, and any other file as other", () => {
    expect(frameFileFormatOf(npyOf([1, 2], "uint16", 1, 2))).toBe("NPY");
    expect(frameFileFormatOf(pngOf([1, 2], 2, 1))).toBe("PNG");
    expect(frameFileFormatOf(tiffOf([1, 2], "float32", 2, 1))).toBe("TIFF");
    expect(frameFileFormatOf(tiffOf([1, 2], "float32", 2, 1, { littleEndian: false }))).toBe(
      "TIFF",
    );
    expect(frameFileFormatOf(fixtureBytes(FILE_FIXTURES.jpeg))).toBe("other");
    expect(frameFileFormatOf(new Uint8Array())).toBe("other");
  });
});

describe("frameReadingOf", () => {
  it("reads a .npy whole, whatever the name of its file", () => {
    const npy = npyOf([1, 2, 3, 4], "float32", 2, 2);
    expect(frameReadingOf(headOf(npy), contextOf({ fileName: "000003.png" }))).toBe("whole");
  });

  it("leaves a JPEG and the PNGs of ordinary images to the browser, as before", () => {
    const context = contextOf({ fileName: "frame" });
    expect(frameReadingOf(headOf(fixtureBytes(FILE_FIXTURES.jpeg)), context)).toBe("browser");
    const rgb8 = pngOf(new Array(12).fill(128), 2, 2, { bitDepth: 8, colorType: 2 });
    expect(frameReadingOf(headOf(rgb8), context)).toBe("browser");
    // A color PNG of 16 bits shows each channel from 0 to 65535 in the browser's decoder too.
    expect(frameReadingOf(headOf(fixtureBytes(FILE_FIXTURES.png16bitColor)), context)).toBe(
      "browser",
    );
  });

  it("reads a gray PNG of 16 bits whole", () => {
    expect(frameReadingOf(headOf(repositoryFile(DEPTH_PNG)), contextOf())).toBe("whole");
  });

  it("reads a gray PNG of 8 bits whole only where its view declares uint8", () => {
    const gray8 = headOf(pngOf([0, 1, 254, 255], 2, 2, { bitDepth: 8 }));
    expect(frameReadingOf(gray8, contextOf())).toBe("browser");
    const uint8 = { modality: "intensity", dtype: "uint8" };
    expect(frameReadingOf(gray8, contextOf({ declared: uint8 }))).toBe("whole");
    const uint16 = { modality: "depth", dtype: "uint16" };
    expect(frameReadingOf(gray8, contextOf({ declared: uint16 }))).toBe("browser");
  });

  it("reads a TIFF whole, of a value image or of an ordinary one", () => {
    expect(frameReadingOf(headOf(tiffOf([1, 2], "float32", 2, 1)), contextOf())).toBe("whole");
    const rgb = tiffOf(new Array(12).fill(7), "uint8", 2, 2, {
      samplesPerPixel: 3,
      photometric: 2,
    });
    expect(frameReadingOf(headOf(rgb), contextOf())).toBe("whole");
  });

  it("reads whole a PNG whose header does not read, which says why it cannot show", async () => {
    const cut = pngOf([1, 2], 2, 1).subarray(0, 20);
    expect(frameReadingOf(cut, contextOf({ fileName: "cut.png" }))).toBe("whole");
    const read = await readFrame(cut, contextOf({ fileName: "cut.png" }));
    expect(read).toMatchObject({ kind: "unshowable", fileFormat: "PNG" });
    expect(read.kind === "unshowable" && read.reason).toContain("'cut.png'");
  });

  it("leaves to the browser exactly the PNGs that read whole as ordinary images", async () => {
    const readings = new Set<string>();
    for (const [name, bytes] of everyPng()) {
      for (const dtype of [null, "uint8", "uint16"]) {
        const declared = dtype === null ? null : { modality: "depth", dtype };
        const context = contextOf({ fileName: `${name}.png`, declared });
        const whole = await readValueImage(bytes, `${name}.png`, dtype);
        const reading = frameReadingOf(headOf(bytes), context);
        readings.add(reading);
        expect(reading, `${name}, ${dtype}`).toBe(whole.kind === "ordinary" ? "browser" : "whole");
      }
    }
    expect([...readings].sort()).toEqual(["browser", "whole"]);
  });
});

describe("readFrame", () => {
  it("reads 000067.png as a value frame of 16-bit numbers, ranked as a still image is", async () => {
    const bytes = repositoryFile(DEPTH_PNG);
    const declared = { modality: "depth", dtype: "uint16", invalid_values: [0] };
    const context = contextOf({
      fileName: "000067.png",
      recorded: { width: 640, height: 480 },
      declared,
    });
    const shown = shownOf(await readFrame(bytes, context));
    expect(shown.image).toMatchObject({ format: "PNG", dtype: "uint16", width: 640, height: 480 });
    expect(shown.image.data).toBeInstanceOf(Uint16Array);
    expect(shown.applicable).toEqual(readPixelValues(declared));
    expect(shown.notices).toEqual([]);
    const still = await readValueImage(bytes, "000067.png", "uint16");
    if (still.kind !== "value") throw new Error("000067.png holds a value image");
    expect(shown.statistics).toEqual(valueStatistics(still.image, readPixelValues(declared)));
  });

  it("reads a .npy and a TIFF of one float32 channel as value frames, a NaN pixel holding no value", async () => {
    const numbers = [0.5, Number.NaN, 2.5, 4];
    for (const [fileName, bytes] of [
      ["000001.npy", npyOf(numbers, "float32", 2, 2)],
      ["000001.tif", tiffOf(numbers, "float32", 2, 2)],
    ] as const) {
      const shown = shownOf(await readFrame(bytes, contextOf({ fileName })));
      expect(shown.image).toMatchObject({ dtype: "float32", width: 2, height: 2 });
      expect(numbersOf(shown.image.data)).toEqual(numbers);
      expect(valueReadoutAt(shown, 1.5, 0.5)).toBe("NaN (no value)");
      expect(valueReadoutAt(shown, 0.5, 1.5)).toBe("2.5");
      expect(shown.statistics.count).toBe(3);
    }
  });

  it("reads an 8-bit gray PNG and TIFF as value frames where their view declares uint8, and as ordinary images where it declares nothing (UI-103)", async () => {
    const numbers = [0, 1, 254, 255];
    const png = pngOf(numbers, 2, 2, { bitDepth: 8 });
    const tiff = tiffOf(numbers, "uint8", 2, 2);
    const declared = { modality: "intensity", dtype: "uint8" };
    for (const [fileName, bytes, format] of [
      ["000002.png", png, "PNG"],
      ["000002.tif", tiff, "TIFF"],
    ] as const) {
      const shown = shownOf(await readFrame(bytes, contextOf({ fileName, declared })));
      expect(shown.image).toMatchObject({ format, dtype: "uint8", width: 2, height: 2 });
      expect(shown.image.data).toBeInstanceOf(Uint8Array);
      expect(numbersOf(shown.image.data)).toEqual(numbers);
      expect(shown.otherType).toBe(false);
      expect(shown.applicable).toEqual(readPixelValues(declared));
    }

    // Where the view declares nothing, the PNG goes to the browser's own decoder, and the TIFF
    // shows its grays.
    expect(await readFrame(png, contextOf({ fileName: "000002.png" }))).toEqual({
      kind: "browser",
      fileFormat: "PNG",
    });
    expect(await readFrame(tiff, contextOf({ fileName: "000002.tif" }))).toEqual({
      kind: "rgba",
      rgba: Uint8ClampedArray.from([
        0, 0, 0, 255, 1, 1, 1, 255, 254, 254, 254, 255, 255, 255, 255, 255,
      ]),
      width: 2,
      height: 2,
      fileFormat: "TIFF",
    });
  });

  it("decodes an ordinary TIFF in its colors, a 16-bit channel as its high byte (UI-103)", async () => {
    const rgb = { samplesPerPixel: 3, photometric: 2 };
    const eight = tiffOf([10, 20, 30, 40, 50, 60, 70, 80, 90, 100, 110, 120], "uint8", 2, 2, rgb);
    expect(await readFrame(eight, contextOf({ fileName: "c8.tif" }))).toEqual({
      kind: "rgba",
      rgba: Uint8ClampedArray.from([
        10, 20, 30, 255, 40, 50, 60, 255, 70, 80, 90, 255, 100, 110, 120, 255,
      ]),
      width: 2,
      height: 2,
      fileFormat: "TIFF",
    });
    const words = [0, 0x00ff, 0x0100, 0x1234, 0x8000, 0xffff];
    const sixteen = tiffOf(words, "uint16", 2, 1, rgb);
    expect(await readFrame(sixteen, contextOf({ fileName: "c16.tif" }))).toEqual({
      kind: "rgba",
      rgba: Uint8ClampedArray.of(0, 0, 1, 255, 0x12, 0x80, 0xff, 255),
      width: 2,
      height: 1,
      fileFormat: "TIFF",
    });
  });

  it("says why the app cannot show a color TIFF of floats and a .npy of several numbers per pixel, naming the file", async () => {
    const floats = tiffOf(new Array(12).fill(0.5), "float32", 2, 2, {
      samplesPerPixel: 3,
      photometric: 2,
    });
    const numbers = npyOf(new Array(12).fill(7), "uint16", 2, 6, { shape: [2, 2, 3] });
    for (const [fileName, bytes, fileFormat] of [
      ["cf.tif", floats, "TIFF"],
      ["rgb.npy", numbers, "NPY"],
    ] as const) {
      const still = await readValueImage(bytes, fileName);
      if (still.kind !== "unshowable") throw new Error(`${fileName} cannot show`);
      expect(still.reason).toContain(`'${fileName}'`);
      expect(await readFrame(bytes, contextOf({ fileName }))).toEqual({
        kind: "unshowable",
        reason: still.reason,
        fileFormat,
      });
    }
  });

  it("says why it cannot show an ordinary TIFF that image-js cannot decode, as the Workspace says of a still one", async () => {
    // A color TIFF compressed with JPEG, which image-js does not decode.
    const jpeg = tiffOf(new Array(12).fill(7), "uint8", 2, 2, {
      samplesPerPixel: 3,
      photometric: 2,
      compression: 7,
    });
    const read = await readFrame(jpeg, contextOf({ fileName: "jpeg.tif" }));
    expect(read).toMatchObject({ kind: "unshowable", fileFormat: "TIFF" });
    expect(read.kind === "unshowable" && read.reason).toMatch(/^'jpeg\.tif' cannot be decoded: ./);
  });

  it("leaves a JPEG to the browser", async () => {
    expect(await readFrame(fixtureBytes(FILE_FIXTURES.jpeg), contextOf())).toEqual({
      kind: "browser",
      fileFormat: "other",
    });
  });

  it("says that 000934.png is 3 × 2 pixels while its row records 640 × 480, and shows it as its file holds it (UI-108)", async () => {
    const recorded = { width: 640, height: 480 };
    const context = contextOf({ fileName: "000934.png", recorded });
    const shown = shownOf(await readFrame(repositoryFile(SMALL_DEPTH_PNG), context));
    expect(shown.image).toMatchObject({ width: 3, height: 2 });
    expect(numbersOf(shown.image.data)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(shown.notices).toEqual([otherSizeNotice("000934.png", 3, 2, recorded)]);
    expect(shown.notices[0]).toContain("3 × 2");
    expect(shown.notices[0]).toContain("640 × 480");
  });

  it("records no size for a row of 0 × 0, and says nothing of the size of its file", async () => {
    for (const recorded of [null, { width: 0, height: 0 }]) {
      const context = contextOf({ fileName: "000934.png", recorded });
      const shown = shownOf(await readFrame(repositoryFile(SMALL_DEPTH_PNG), context));
      expect(shown.notices).toEqual([]);
    }
  });

  it("says that a float64 frame in a float32 view holds another type, naming both, and reads it unconverted (UI-108)", async () => {
    const declared = {
      modality: "depth",
      dtype: "float32",
      unit: "m",
      scale: 2,
      invalid_values: [1],
    };
    const context = contextOf({ view: "depth", fileName: "000020.npy", declared });
    const shown = shownOf(await readFrame(npyOf([1, 2, 3, 4], "float64", 2, 2), context));
    expect(shown.image.dtype).toBe("float64");
    expect(shown.otherType).toBe(true);
    expect(shown.applicable).toBeNull();
    expect(shown.notices).toEqual([otherTypeNotice("000020.npy", "depth", "float64", "float32")]);
    expect(shown.notices[0]).toContain("float64");
    expect(shown.notices[0]).toContain("float32");
    // Every number but NaN is valid, and none is converted.
    expect(valueReadoutAt(shown, 0.5, 0.5)).toBe("1");
  });
});

describe("a value frame, as the page receives it", () => {
  it("keeps the numbers of a constant uint64 frame and its range 2^64 − 1 to 2^64 exact, and hands them over with no copy", async () => {
    const bytes = npyOf(new Array(16).fill(UINT64_MAX), "uint64", 4, 4);
    const shown = shownOf(await readFrame(bytes, contextOf({ fileName: "u64.npy" })));
    const sent = shown.image.data;
    const message = valueAnswerOf(shown);
    expect(transferListOf(message)).toEqual([sent.buffer]);

    const page = received(message);
    // The worker's numbers are the page's now: the buffer moved, with no copy.
    expect(sent.byteLength).toBe(0);
    expect(page.image.data).toBeInstanceOf(BigUint64Array);
    expect(numbersOf(page.image.data)).toEqual(new Array(16).fill(UINT64_MAX));
    expect(page.statistics.automaticRange).toEqual({ min: UINT64_MAX, max: 2n ** 64n });
    expect(typeof page.statistics.automaticRange.max).toBe("bigint");
    expect(page.statistics.extent).toEqual({ min: UINT64_MAX, max: UINT64_MAX });
  });

  it("keeps a declared invalid value of 18446744073709551615 a bigint", async () => {
    const declared = {
      modality: "depth",
      dtype: "uint64",
      invalid_values: ["18446744073709551615"],
    };
    const bytes = npyOf([UINT64_MAX, UINT64_MAX - 1n], "uint64", 1, 2);
    const shown = shownOf(await readFrame(bytes, contextOf({ fileName: "u64.npy", declared })));
    const page = received(valueAnswerOf(shown));
    expect(page.declared?.invalidValues).toEqual([UINT64_MAX]);
    expect(typeof page.declared?.invalidValues[0]).toBe("bigint");
    expect(valueReadoutAt(page, 0.5, 0.5)).toBe("18446744073709551615 (no value)");
    expect(valueReadoutAt(page, 1.5, 0.5)).toBe("18446744073709551614");
  });

  it("keeps the default display range that its view declares, on which the page shows it, exact (DATA-63)", async () => {
    const declared: PixelValuesJson = {
      modality: "depth",
      dtype: "uint16",
      default_display_range: [100, 900],
    };
    const bytes = npyOf([7, 7, 7, 7], "uint16", 2, 2);
    const page = received(valueAnswerOf(shownOf(await readFrame(bytes, contextOf({ declared })))));
    expect(page.applicable?.defaultDisplayRange).toEqual({ min: 100, max: 900 });

    const wide: PixelValuesJson = {
      modality: "counts",
      dtype: "uint64",
      default_display_range: ["18446744073709551000", "18446744073709551615"],
    };
    const counts = npyOf([UINT64_MAX, 1n], "uint64", 1, 2);
    const shown = shownOf(await readFrame(counts, contextOf({ declared: wide })));
    const range = received(valueAnswerOf(shown)).applicable?.defaultDisplayRange;
    expect(range).toEqual({ min: 18446744073709551000n, max: UINT64_MAX });
    expect(typeof range?.min).toBe("bigint");
  });

  it("gives the number under the pointer on the page with its converted value and its unit (UI-107)", async () => {
    const declared = { modality: "depth", dtype: "uint16", unit: "m", scale: 0.001 };
    const bytes = pngOf([1500, 0, 7, 65535], 2, 2);
    const context = contextOf({ fileName: "000001.png", declared });
    const page = received(valueAnswerOf(shownOf(await readFrame(bytes, context))));
    expect(valueReadoutAt(page, 0.5, 0.5)).toBe("1500 (1.5 m)");
  });

  it("copies into a buffer of their own the numbers of a value image that fill part of theirs", async () => {
    const shown = shownOf(await readFrame(npyOf([1, 2, 3, 4], "uint16", 2, 2), contextOf()));
    expect(withOwnBuffer(shown)).toBe(shown);

    const wider = new Uint16Array([9, 1, 2, 3, 4, 9]);
    const part = { ...shown, image: { ...shown.image, data: wider.subarray(1, 5) } };
    const own = withOwnBuffer(part);
    expect(numbersOf(own.image.data)).toEqual([1, 2, 3, 4]);
    expect(own.image.data.byteOffset).toBe(0);
    expect(own.image.data.buffer.byteLength).toBe(own.image.data.byteLength);
    expect(transferListOf(valueAnswerOf(own))).toEqual([own.image.data.buffer]);
    expect(Array.from(wider)).toEqual([9, 1, 2, 3, 4, 9]);
  });

  it("hands over the bitmap of an ordinary frame, and nothing of the other answers", () => {
    const bitmap = { width: 2, height: 2, close: () => undefined } as unknown as ImageBitmap;
    const decodeAnswer = (decoded: Extract<FrameWorkerResponse, { decoded: unknown }>["decoded"]) =>
      ({
        requestId: 2,
        ok: true,
        type: "decodeFrame",
        missing: false,
        decoded,
      }) satisfies FrameWorkerResponse;
    expect(transferListOf(decodeAnswer({ kind: "ordinary", bitmap, fileFormat: "other" }))).toEqual(
      [bitmap],
    );
    expect(
      transferListOf(decodeAnswer({ kind: "unshowable", reason: "no", fileFormat: "TIFF" })),
    ).toEqual([]);
    expect(transferListOf({ requestId: 3, ok: true, type: "decodeFrame", missing: true })).toEqual(
      [],
    );
    expect(transferListOf({ requestId: 4, ok: true, type: "fetchChunk", frames: [] })).toEqual([]);
    expect(
      transferListOf({ requestId: 5, ok: false, type: "decodeFrame", error: "broken" }),
    ).toEqual([]);
  });
});
