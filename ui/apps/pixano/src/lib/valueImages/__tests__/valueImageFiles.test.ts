/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { decodePng, isPng, readPngHeader } from "../png";
import { ValueImageError } from "../valueImage";
import {
  isValueImageType,
  pngReadingKindOf,
  readValueImage,
  type ValueImageReading,
} from "../valueImageFiles";
import {
  FILE_FIXTURES,
  fixtureBytes,
  fixtureNumbers,
  PAETH_PNG_FIXTURES,
  PAST_END_PNG_FIXTURES,
  PLAIN_PNG_FIXTURES,
  PNG_FIXTURES,
  TIFF_FIXTURES,
  WRONG_ADLER_FIXTURES,
} from "./valueImageFixtures";
import {
  largestAllocation,
  npyOf,
  numbersOf,
  pixelsOf,
  pngOf,
  repositoryFile,
  tiffOf,
} from "./valueImageTestFiles";

/** The bytes of the Adler-32 that ends a zlib stream. */
const ADLER_BYTES = 4;

/** Half of them, where the Adler-32 is split, or cut. */
const HALF_ADLER_BYTES = ADLER_BYTES / 2;

/** How the zlib stream of the image data of a PNG ends, after its Deflate data. */
const ENDINGS = {
  "with bytes after it": (stream: Uint8Array) => Uint8Array.from([...stream, 0, 0, 7]),
  "without its Adler-32": (stream: Uint8Array) => stream.slice(0, -ADLER_BYTES),
};

/** A zlib stream whose Adler-32, right after its Deflate data, has its last byte wrong. */
function withWrongAdler(stream: Uint8Array): Uint8Array {
  const wrong = Uint8Array.from(stream);
  wrong[wrong.length - 1] ^= 1;
  return wrong;
}

/** Why the app cannot show `damaged.png`, whose zlib stream ends with a wrong Adler-32. */
const WRONG_ADLER =
  "'damaged.png' is a PNG whose image data cannot be decoded: its Adler-32 checksum does not " +
  "match the bytes that it gives, so the file is damaged: save it again";

/**
 * Where the 4 bytes of the Adler-32 of a PNG lie among its IDAT chunks, after the Deflate data of
 * its rows, as options of `pngOf`: every reader of value images reads them wherever they lie.
 */
const ADLER_PLACES = {
  "in the IDAT chunk that ends the rows": { idatChunks: 1 },
  "in the last of three IDAT chunks": { idatChunks: 3 },
  "in an IDAT chunk of their own": {
    idats: (data: Uint8Array) => [data.subarray(0, -ADLER_BYTES), data.subarray(-ADLER_BYTES)],
  },
  "split over two IDAT chunks": {
    idats: (data: Uint8Array) => [
      data.subarray(0, -HALF_ADLER_BYTES),
      data.subarray(-HALF_ADLER_BYTES),
    ],
  },
  "after an empty IDAT chunk": {
    idats: (data: Uint8Array) => [
      data.subarray(0, -ADLER_BYTES),
      new Uint8Array(),
      data.subarray(-ADLER_BYTES),
    ],
  },
  "at the end of a file that ends inside its last IDAT chunk": { pastEnd: 1000 },
};

/**
 * How the file of a PNG ends inside its last IDAT chunk, its zlib stream given whole: after the
 * Adler-32, with bytes after it, or inside it or before it, which no reader can check.
 */
const PAST_END_ENDINGS = {
  "after its Adler-32": (stream: Uint8Array) => stream,
  "after bytes past its Adler-32": ENDINGS["with bytes after it"],
  "inside its Adler-32": (stream: Uint8Array) => stream.slice(0, -HALF_ADLER_BYTES),
  "inside its Adler-32, after 2 bytes that are wrong": (stream: Uint8Array) => {
    const wrong = stream.slice(0, -HALF_ADLER_BYTES);
    wrong[wrong.length - 2] ^= 1;
    return wrong;
  },
  "before its Adler-32": ENDINGS["without its Adler-32"],
};

const LAYOUTS = [
  ["not interlaced", false],
  ["interlaced", true],
] as const;

function valueOf(reading: ValueImageReading) {
  if (reading.kind !== "value")
    throw new Error(`expected a value image, got ${JSON.stringify(reading)}`);
  return reading.image;
}

describe("readValueImage", () => {
  it("reads a .npy as a value image, whatever its view declares", async () => {
    const reading = await readValueImage(fixtureBytes(FILE_FIXTURES.uint64V2), "u64.npy", "uint8");
    expect(valueOf(reading)).toMatchObject({ format: "NPY", dtype: "uint64", width: 2, height: 2 });
  });

  it("reads the bytes of an ArrayBuffer as those of a Uint8Array", async () => {
    const bytes = npyOf([1, 2, 3, 4], "uint16", 2, 2);
    const copy = bytes.slice().buffer;
    expect(numbersOf(valueOf(await readValueImage(copy, "a.npy")).data)).toEqual([1, 2, 3, 4]);
  });

  it("says that it cannot show a .npy of several numbers per pixel, and why", async () => {
    expect(
      await readValueImage(fixtureBytes(FILE_FIXTURES.uint16ThreePerPixel), "rgb.npy"),
    ).toEqual({
      kind: "unshowable",
      reason:
        "'rgb.npy' holds an array of shape (2, 3, 3), and an image holds one number per pixel, " +
        "in rows and columns: save it as an array of rows and columns",
    });
  });

  it("reads a 16-bit gray PNG as a value image, with its 16 bits", async () => {
    const image = valueOf(
      await readValueImage(repositoryFile("tests/assets/depth_images/000934.png"), "000934.png"),
    );
    expect(image).toMatchObject({ format: "PNG", dtype: "uint16", width: 3, height: 2 });
    expect(numbersOf(image.data)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(image.data).toBeInstanceOf(Uint16Array);

    const large = valueOf(
      await readValueImage(repositoryFile("tests/assets/depth_images/000067.png"), "000067.png"),
    );
    expect(large).toMatchObject({ dtype: "uint16", width: 640, height: 480 });
    let largest = 0;
    for (const value of large.data as Uint16Array) largest = Math.max(largest, value);
    expect(largest).toBe(1695);
  });

  it("reads the whole range of a 16-bit gray PNG written here", async () => {
    const numbers = [0, 1, 255, 256, 32768, 65535];
    const image = valueOf(await readValueImage(pngOf(numbers, 3, 2), "g.png"));
    expect(numbersOf(image.data)).toEqual(numbers);
  });

  it("reads an 8-bit gray PNG or TIFF as a value image only in a view that declares uint8", async () => {
    const png = pngOf([0, 1, 254, 255], 2, 2, { bitDepth: 8 });
    expect(await readValueImage(png, "g8.png")).toEqual({ kind: "ordinary" });
    expect(await readValueImage(png, "g8.png", "uint16")).toEqual({ kind: "ordinary" });
    expect(numbersOf(valueOf(await readValueImage(png, "g8.png", "uint8")).data)).toEqual([
      0, 1, 254, 255,
    ]);

    const tiff = tiffOf([0, 1, 254, 255], "uint8", 2, 2);
    expect(await readValueImage(tiff, "g8.tif")).toEqual({ kind: "ordinary" });
    expect(valueOf(await readValueImage(tiff, "g8.tif", "uint8"))).toMatchObject({
      format: "TIFF",
      dtype: "uint8",
    });

    const signed = tiffOf([-128, -1, 0, 127], "int8", 2, 2);
    expect(await readValueImage(signed, "i8.tif", "uint8")).toEqual({ kind: "ordinary" });
    expect(numbersOf(valueOf(await readValueImage(signed, "i8.tif", "int8")).data)).toEqual([
      -128, -1, 0, 127,
    ]);
  });

  it("shows color PNGs, and 16-bit ones, as ordinary images (UI-103)", async () => {
    expect(await readValueImage(fixtureBytes(FILE_FIXTURES.png16bitColor), "c16.png")).toEqual({
      kind: "ordinary",
    });
    const grayAlpha = pngOf([1000, 65535, 2000, 65535], 2, 1, { colorType: 4 });
    expect(await readValueImage(grayAlpha, "ga.png")).toEqual({ kind: "ordinary" });
    const rgb8 = pngOf(new Array(12).fill(128), 2, 2, { bitDepth: 8, colorType: 2 });
    expect(await readValueImage(rgb8, "rgb.png", "uint8")).toEqual({ kind: "ordinary" });
    const palette = pngOf([0, 1, 2, 3], 2, 2, { bitDepth: 8, colorType: 3 });
    expect(await readValueImage(palette, "p.png", "uint8")).toEqual({ kind: "ordinary" });
  });

  it("shows a JPEG, and a file of a format of its own, as ordinary images", async () => {
    expect(await readValueImage(fixtureBytes(FILE_FIXTURES.jpeg), "photo.jpg")).toEqual({
      kind: "ordinary",
    });
    const gif = new TextEncoder().encode("GIF89a");
    expect(await readValueImage(gif, "a.gif")).toEqual({ kind: "ordinary" });
    expect(await readValueImage(new Uint8Array(), "empty")).toEqual({ kind: "ordinary" });
  });

  it("shows a color TIFF of 8 or 16 unsigned bits as an ordinary image, and says that it cannot show others", async () => {
    const rgb = (dtype: "uint8" | "uint16" | "int16" | "float32" | "uint32") =>
      tiffOf(new Array(12).fill(7), dtype, 2, 2, { samplesPerPixel: 3, photometric: 2 });
    expect(await readValueImage(rgb("uint8"), "c8.tif")).toEqual({ kind: "ordinary" });
    expect(await readValueImage(rgb("uint16"), "c16.tif")).toEqual({ kind: "ordinary" });
    expect(await readValueImage(rgb("float32"), "cf.tif")).toEqual({
      kind: "unshowable",
      reason: "'cf.tif' is an image of 3 float32 numbers per pixel, which the app cannot show",
    });
    expect((await readValueImage(rgb("int16"), "ci.tif")).kind).toBe("unshowable");
    expect((await readValueImage(rgb("uint32"), "cu.tif")).kind).toBe("unshowable");
  });

  it("reads every TIFF of one number per pixel of more than 8 bits as a value image", async () => {
    for (const dtype of [
      "int16",
      "uint16",
      "int32",
      "uint32",
      "int64",
      "uint64",
      "float16",
      "float32",
      "float64",
    ] as const) {
      const image = valueOf(
        await readValueImage(tiffOf(pixelsOf(dtype, 5, 7), dtype, 7, 5), `${dtype}.tif`),
      );
      expect(numbersOf(image.data)).toEqual(numbersOf(pixelsOf(dtype, 5, 7)));
    }
  });

  it("reads a compressed TIFF of each type as a value image, as the server or libtiff decodes it", async () => {
    for (const fixture of [
      TIFF_FIXTURES.int32LzwStrips,
      TIFF_FIXTURES.float64Deflate3Tiles,
      TIFF_FIXTURES.uint64PackbitsTilesBe,
    ]) {
      const image = valueOf(await readValueImage(fixtureBytes(fixture), "depth.tif"));
      expect(image).toMatchObject({ format: "TIFF", dtype: fixture.dtype });
      expect(numbersOf(image.data)).toEqual(
        numbersOf(pixelsOf(fixture.dtype, fixture.height, fixture.width)),
      );
    }
  });

  it("says why it cannot show a TIFF that the browser cannot decode", async () => {
    const jpeg = tiffOf(pixelsOf("int32", 5, 7), "int32", 7, 5, { compression: 7 });
    expect(await readValueImage(jpeg, "depth.tif")).toEqual({
      kind: "unshowable",
      reason:
        "'depth.tif' is a TIFF compressed with JPEG, which the browser cannot decode: save it " +
        "without compression, or with LZW, Deflate or PackBits",
    });
  });

  it("says why it cannot show a TIFF whose first image lies past its end", async () => {
    const reading = await readValueImage(
      new Uint8Array([0x49, 0x49, 42, 0, 0xff, 0xff, 0, 0]),
      "x.tif",
    );
    expect(reading).toEqual({
      kind: "unshowable",
      reason:
        "'x.tif' cannot be read as an image: its first image lies past its end: save it again",
    });
  });
});

describe("PNG", () => {
  it("gives the size and the type of a PNG from its header", () => {
    const png = pngOf([1, 2, 3, 4, 5, 6], 3, 2);
    expect(isPng(png)).toBe(true);
    expect(readPngHeader(png, "a.png")).toEqual({
      width: 3,
      height: 2,
      channels: 1,
      dtype: "uint16",
      interlaced: false,
    });
    const palette = pngOf([0, 1], 2, 1, { bitDepth: 8, colorType: 3 });
    expect(readPngHeader(palette, "p.png")).toMatchObject({ channels: 1, dtype: null });
  });

  it("refuses a PNG without its header", () => {
    const png = pngOf([1, 2], 2, 1);
    expect(() => readPngHeader(png.subarray(0, 20), "cut.png")).toThrow(
      "'cut.png' is a PNG without its header",
    );
    const unknown = png.slice();
    unknown[25] = 5;
    expect(() => readPngHeader(unknown, "u.png")).toThrow(
      "'u.png' is a PNG of an unknown color type 5",
    );
  });

  it("refuses a PNG of a value image whose IHDR chunk libpng refuses, saying why and to save it again", async () => {
    const pixels = pixelsOf("uint16", 3, 5) as Uint16Array;
    const refusedFor = (why: string) => ({
      kind: "unshowable",
      reason: `'h.png' is a PNG whose IHDR chunk cannot be read: ${why}: save it again`,
    });
    /** A PNG of these pixels whose IHDR chunk holds one field of another value, its CRC right. */
    const withField = (at: number, value: number) =>
      pngOf(pixels, 5, 3, {
        ihdr: (fields) => Uint8Array.from(fields, (byte, index) => (index === at ? value : byte)),
      });
    // A chunk of 14 bytes, which Pillow reads, and one of 12.
    const longer = pngOf(pixels, 5, 3, { ihdr: (fields) => Uint8Array.from([...fields, 0]) });
    expect(await readValueImage(longer, "h.png")).toEqual(
      refusedFor("it holds 14 bytes, where it must hold 13"),
    );
    const shorter = pngOf(pixels, 5, 3, { ihdr: (fields) => fields.slice(0, 12) });
    expect(await readValueImage(shorter, "h.png")).toEqual(
      refusedFor("it holds 12 bytes, where it must hold 13"),
    );
    // Its CRC, after its 13 bytes, wrong in its last bit.
    const damaged = pngOf(pixels, 5, 3);
    damaged[32] ^= 1;
    expect(await readValueImage(damaged, "h.png")).toEqual(
      refusedFor("its CRC does not match its bytes, so the file is damaged"),
    );
    // The compression, the filter and the interlace methods: the 11th, 12th and 13th field bytes.
    for (const [method, at, value] of [
      ["compression", 10, 1],
      ["filter", 11, 1],
      ["filter", 11, 64],
      ["interlace", 12, 2],
      ["interlace", 12, 255],
    ] as const) {
      expect(await readValueImage(withField(at, value), "h.png"), `${method} ${value}`).toEqual(
        refusedFor(`it says the ${method} method ${value}, which PNG does not have`),
      );
    }
    // A file that ends inside the chunk, after its fields, inside its CRC.
    expect(await readValueImage(pngOf(pixels, 5, 3).subarray(0, 31), "h.png")).toEqual(
      refusedFor("the file ends inside it"),
    );
  });

  it("reads a PNG of a value image whose IHDR chunk libpng reads, Adam7 or not, its methods 0", async () => {
    const pixels = pixelsOf("uint16", 3, 5) as Uint16Array;
    for (const interlaced of [false, true]) {
      const png = pngOf(pixels, 5, 3, { interlaced });
      expect(Array.from(png.subarray(26, 29))).toEqual([0, 0, interlaced ? 1 : 0]);
      expect(numbersOf(valueOf(await readValueImage(png, "h.png")).data)).toEqual(
        numbersOf(pixels),
      );
    }
  });

  it("leaves the IHDR chunk of an ordinary PNG to the decoder of ordinary images", async () => {
    // A gray PNG of 8 bits in a view that declares no type, and a PNG of 16-bit colors.
    const gray = pngOf([1, 2, 3, 4], 2, 2, { bitDepth: 8 });
    const color = pngOf(new Array(12).fill(9), 2, 2, { colorType: 2 });
    for (const png of [gray, color]) {
      const damaged = png.slice();
      damaged[32] ^= 1;
      expect(await readValueImage(damaged, "o.png")).toEqual({ kind: "ordinary" });
      const filtered = png.slice();
      filtered[27] = 1;
      expect(await readValueImage(filtered, "o.png")).toEqual({ kind: "ordinary" });
    }
  });

  it.each(Object.entries(PNG_FIXTURES))(
    "decodes an interlaced PNG, each of its filters undone, as Pillow decodes it: %s",
    async (name, fixture) => {
      const { dtype, height, width } = fixture;
      const image = valueOf(await readValueImage(fixtureBytes(fixture), `${name}.png`, dtype));
      expect(image).toMatchObject({ format: "PNG", dtype, width, height });
      expect(image.data).toBeInstanceOf(dtype === "uint8" ? Uint8Array : Uint16Array);
      expect(numbersOf(image.data)).toEqual(numbersOf(pixelsOf(dtype, height, width)));
    },
  );

  it.each(Object.entries(PLAIN_PNG_FIXTURES))(
    "decodes a PNG that is not interlaced, each of its filters undone, as Pillow decodes it: %s",
    async (name, fixture) => {
      const { dtype, height, width } = fixture;
      const image = valueOf(await readValueImage(fixtureBytes(fixture), `${name}.png`, dtype));
      expect(image).toMatchObject({ format: "PNG", dtype, width, height });
      expect(image.data).toBeInstanceOf(dtype === "uint8" ? Uint8Array : Uint16Array);
      expect(numbersOf(image.data)).toEqual(numbersOf(pixelsOf(dtype, height, width)));
    },
  );

  it.each(Object.entries(PAETH_PNG_FIXTURES))(
    "decodes a PNG of numbers that are no ramp, its rows filtered with Paeth, as Pillow decodes it: %s",
    async (name, fixture) => {
      const { dtype, height, width } = fixture;
      const image = valueOf(await readValueImage(fixtureBytes(fixture), `${name}.png`, dtype));
      expect(image).toMatchObject({ format: "PNG", dtype, width, height });
      expect(numbersOf(image.data)).toEqual(fixtureNumbers(fixture));
    },
  );

  it.each([
    ["not interlaced", WRONG_ADLER_FIXTURES.uint16WrongAdler],
    ["interlaced", WRONG_ADLER_FIXTURES.uint16Adam7WrongAdler],
  ] as const)(
    "says why it cannot show a PNG %s whose zlib stream ends with a wrong Adler-32 right after its rows, as the server refuses it",
    async (_, fixture) => {
      expect(await readValueImage(fixtureBytes(fixture), "damaged.png")).toEqual({
        kind: "unshowable",
        reason: WRONG_ADLER,
      });
    },
  );

  it.each(LAYOUTS)(
    "refuses a PNG %s whose Adler-32 is wrong, wherever its 4 bytes lie among its IDAT chunks, as every reader of value images refuses it",
    async (_, interlaced) => {
      // Pillow reads the Adler-32 only in the IDAT chunk that ends the rows: the servers check it
      // themselves, as zlib reads the IDAT chunks joined.
      const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
      for (const [place, options] of Object.entries(ADLER_PLACES)) {
        const png = pngOf(pixels, 11, 9, { interlaced, ...options, ending: withWrongAdler });
        expect(await readValueImage(png, "damaged.png"), place).toEqual({
          kind: "unshowable",
          reason: WRONG_ADLER,
        });
      }
    },
  );

  it.each(LAYOUTS)(
    "decodes a PNG %s whose Adler-32 is right, wherever its 4 bytes lie among its IDAT chunks",
    async (_, interlaced) => {
      const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
      for (const [place, options] of Object.entries(ADLER_PLACES)) {
        const png = pngOf(pixels, 11, 9, { interlaced, ...options });
        const image = valueOf(await readValueImage(png, "whole.png"));
        expect(numbersOf(image.data), place).toEqual(numbersOf(pixels));
      }
    },
  );

  it.each(Object.entries(PAST_END_PNG_FIXTURES))(
    "decodes a PNG whose last IDAT chunk runs past the end of the file, once the bytes that the file holds give its rows, as Pillow decodes it: %s",
    async (name, fixture) => {
      const { dtype, height, width } = fixture;
      const image = valueOf(await readValueImage(fixtureBytes(fixture), `${name}.png`, dtype));
      expect(image).toMatchObject({ format: "PNG", dtype, width, height });
      expect(numbersOf(image.data)).toEqual(fixtureNumbers(fixture));
    },
  );

  it.each(LAYOUTS)(
    "decodes a PNG %s whose last IDAT chunk runs past the end of the file, however its zlib stream ends after its rows, as Pillow does",
    async (_, interlaced) => {
      const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
      // The last chunk says that it holds a byte more than the file holds of it, 1000 more, or so
      // many more that its length passes 2^31 - 1, which PNG forbids.
      for (const pastEnd of [1, 1000, 2 ** 31]) {
        for (const idatChunks of [1, 3]) {
          for (const [ending, endsWith] of Object.entries(PAST_END_ENDINGS)) {
            const png = pngOf(pixels, 11, 9, { interlaced, idatChunks, ending: endsWith, pastEnd });
            const image = valueOf(await readValueImage(png, "cut.png"));
            expect(numbersOf(image.data), ending).toEqual(numbersOf(pixels));
          }
        }
      }
    },
  );

  it.each(LAYOUTS)(
    "says that a PNG %s whose last IDAT chunk runs past the end of the file is cut short, when the bytes that the file holds do not give its rows",
    async (_, interlaced) => {
      const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
      // Half of the zlib stream of the rows, its first bytes in an IDAT chunk of their own and the
      // others in a last one that runs past the end of the file: the file ends with them.
      const firstBytes = 20;
      const pastEnd = 1000;
      let held = 0;
      const half = (stream: Uint8Array) => stream.slice(0, stream.length >> 1);
      const idats = (data: Uint8Array) => {
        held = data.length - firstBytes;
        return [data.subarray(0, firstBytes), data.subarray(firstBytes)];
      };
      const cut = pngOf(pixels, 11, 9, { interlaced, ending: half, idats, pastEnd });
      expect(await readValueImage(cut, "cut.png")).toEqual({
        kind: "unshowable",
        reason:
          `'cut.png' is a PNG cut short: ${held + pastEnd} bytes of image data at ` +
          `${cut.length - held}, and it holds ${held}: save it again`,
      });
    },
  );

  it.each(LAYOUTS)(
    "decodes a PNG %s whose zlib stream has bytes after it, or lacks its Adler-32, as Pillow does",
    async (_, interlaced) => {
      const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
      for (const ending of Object.values(ENDINGS)) {
        const png = pngOf(pixels, 11, 9, { interlaced, idatChunks: 2, ending });
        const image = valueOf(await readValueImage(png, "ends.png"));
        expect(image).toMatchObject({ format: "PNG", dtype: "uint16", width: 11, height: 9 });
        expect(numbersOf(image.data)).toEqual(numbersOf(pixels));
      }
    },
  );

  it("decodes an interlaced PNG of any size, whose passes may be empty, in several IDAT chunks", async () => {
    for (const [width, height] of [
      [1, 1],
      [2, 3],
      [5, 5],
      [8, 8],
      [9, 17],
      [33, 2],
    ]) {
      for (const bitDepth of [8, 16] as const) {
        const dtype = bitDepth === 8 ? "uint8" : "uint16";
        const pixels = pixelsOf(dtype, height, width);
        const png = pngOf(pixels as Uint8Array | Uint16Array, width, height, {
          bitDepth,
          interlaced: true,
          idatChunks: 3,
        });
        const image = valueOf(await readValueImage(png, "i.png", dtype));
        expect(image).toMatchObject({ format: "PNG", dtype, width, height });
        expect(numbersOf(image.data)).toEqual(numbersOf(pixels));
      }
    }
  });

  it.each([
    // The rows of 2 × 2 pixels of 8 bits take 6 bytes, those of 2 × 3 pixels 9, and their passes
    // of Adam7 7 and 11.
    ["not interlaced", false, 6, 9],
    ["interlaced", true, 7, 11],
  ] as const)(
    "refuses a PNG %s whose data gives fewer bytes than its header says",
    async (_, interlaced, gives, must) => {
      const fewer = pngOf([1, 2, 3, 4], 2, 2, {
        bitDepth: 8,
        interlaced,
        header: { width: 2, height: 3 },
      });
      expect(await readValueImage(fewer, "short.png", "uint8")).toEqual({
        kind: "unshowable",
        reason:
          `'short.png' is a PNG cut short: its image data gives ${gives} bytes, where it must ` +
          `give ${must}: save it again`,
      });
    },
  );

  it("reads the rows that the header of a PNG says, and leaves the rows after them, as Pillow does", async () => {
    const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
    for (const ending of [undefined, ENDINGS["without its Adler-32"]]) {
      const more = pngOf(pixels, 11, 9, { header: { width: 11, height: 7 }, ending });
      const image = valueOf(await readValueImage(more, "long.png"));
      expect(image).toMatchObject({ format: "PNG", dtype: "uint16", width: 11, height: 7 });
      expect(numbersOf(image.data)).toEqual(numbersOf(pixels).slice(0, 7 * 11));
    }
  });

  it("reads the passes that the header of an interlaced PNG says, and leaves its data after them, as Pillow does", async () => {
    // The passes of 2 × 3 pixels, 11 bytes, hold the rows 1, 5, 2, 6 and 3 4, each after its
    // filter byte. Those of 2 × 2 pixels take the first 7: 1, 5, then 2 and the filter byte of 6.
    const more = pngOf([1, 2, 3, 4, 5, 6], 2, 3, {
      bitDepth: 8,
      interlaced: true,
      header: { width: 2, height: 2 },
    });
    const image = valueOf(await readValueImage(more, "long.png", "uint8"));
    expect(image).toMatchObject({ format: "PNG", dtype: "uint8", width: 2, height: 2 });
    expect(numbersOf(image.data)).toEqual([1, 5, 2, 0]);
  });

  it.each([
    // The rows of 2 × 2 numbers of 16 bits take 10 bytes, and their passes of Adam7 11.
    ["not interlaced", false, 10],
    ["interlaced", true, 11],
  ] as const)(
    "refuses a PNG %s whose data is broken, or a row of which has no filter of PNG",
    async (_, interlaced, bytes) => {
      const broken = pngOf([1, 2, 3, 4], 2, 2, { interlaced });
      // The first bytes of its image data, after the signature, the IHDR chunk and the head of
      // the IDAT chunk.
      broken.fill(0xff, 41, 47);
      const reading = await readValueImage(broken, "broken.png");
      expect(reading.kind === "unshowable" && reading.reason).toContain(
        "'broken.png' is a PNG whose image data cannot be decoded: it breaks after 0 of its " +
          `${bytes} bytes`,
      );
      const unknown = pngOf([7], 1, 1, {
        bitDepth: 8,
        interlaced,
        filtered: new Uint8Array([5, 7]),
      });
      expect(await readValueImage(unknown, "filter.png", "uint8")).toEqual({
        kind: "unshowable",
        reason:
          "'filter.png' is a PNG whose image data cannot be decoded: a row of it has the filter " +
          "5, which PNG does not have: save it again",
      });
    },
  );

  it("refuses a PNG whose data cannot give the pixels of its header, before it allocates them", async () => {
    // A file of a few dozen bytes whose header says 16000 × 16000 numbers of 16 bits: 512000000
    // bytes, and a filter byte before each row, of the image or of each pass of Adam7.
    for (const [interlaced, filtered] of [
      [false, 512016000],
      [true, 512030000],
    ] as const) {
      const bytes = pngOf([0], 1, 1, { interlaced, header: { width: 16000, height: 16000 } });
      // The length of the IDAT chunk, after the signature and the IHDR chunk.
      const held = new DataView(bytes.buffer).getUint32(33);
      let reading: ValueImageReading | null = null;
      const largest = await largestAllocation(async () => {
        reading = await readValueImage(bytes, "bomb.png");
      });
      expect(reading).toEqual({
        kind: "unshowable",
        reason:
          `'bomb.png' is a PNG cut short: its image data holds ${held} bytes, which cannot give ` +
          `the ${filtered} bytes that it must give: save it again`,
      });
      expect(largest).toBeLessThan(2 ** 20);
    }
  });

  it("refuses a PNG wider or taller than 32767 pixels, or of more than 268435456, naming its size and the limit", async () => {
    expect(await readValueImage(pngOf(new Array(40000).fill(7), 40000, 1), "wide.png")).toEqual({
      kind: "unshowable",
      reason:
        "'wide.png' holds 40000 × 1 pixels, and the app shows an image of 32767 pixels at most " +
        "on each side: save it as smaller images",
    });
    expect(await readValueImage(pngOf(new Array(40000).fill(7), 1, 40000), "tall.png")).toEqual({
      kind: "unshowable",
      reason:
        "'tall.png' holds 1 × 40000 pixels, and the app shows an image of 32767 pixels at most " +
        "on each side: save it as smaller images",
    });
    const large = pngOf([1, 2, 3, 4], 2, 2, { header: { width: 20000, height: 15000 } });
    expect(await readValueImage(large, "large.png")).toEqual({
      kind: "unshowable",
      reason:
        "'large.png' holds 20000 × 15000 pixels, and the app shows an image of 268435456 pixels " +
        "at most: save it as smaller images",
    });
  });

  it("refuses in its decoder a PNG that is not one number per pixel of a numpy type, saying how to save it", async () => {
    // A PNG of colors, which `readValueImage` never hands to the decoder of value images.
    const color = pngOf(new Array(12).fill(9), 2, 2, { colorType: 2 });
    await expect(decodePng(color, readPngHeader(color, "c.png"), "c.png")).rejects.toThrow(
      "'c.png' is not an image of one number per pixel of a numpy type: save it with one " +
        "channel of a numpy type",
    );
  });

  it("refuses a PNG whose pixels do not decode as its header says", async () => {
    const png = pngOf([1, 2, 3, 4], 2, 2);
    const header = { ...readPngHeader(png, "a.png"), width: 3 };
    await expect(decodePng(png, header, "lies.png")).rejects.toThrow(ValueImageError);
    const spoiled = png.slice();
    spoiled.fill(0, 41, 50);
    const reading = await readValueImage(spoiled, "spoiled.png");
    expect(reading.kind).toBe("unshowable");
  });

  it("says how to save each value image that it cannot show, cut short or damaged", async () => {
    const pixels = pixelsOf("uint16", 9, 11) as Uint16Array;
    const png = pngOf(pixels, 11, 9);
    const tiff = tiffOf(pixels, "uint16", 11, 9, { compression: 8 });
    const npy = npyOf(pixels, "uint16", 9, 11);
    const files: Record<string, Uint8Array> = {
      "a PNG cut inside its image data": png.subarray(0, 60),
      "a PNG without its header": png.subarray(0, 20),
      "a PNG of no pixel": pngOf([], 0, 3),
      "a PNG whose image data breaks": Uint8Array.from(png, (byte, at) =>
        at >= 41 && at < 47 ? 0xff : byte,
      ),
      "a TIFF cut inside a strip": tiff.subarray(0, 40),
      "a TIFF of a compression that the browser does not decode": tiffOf(pixels, "uint16", 11, 9, {
        compression: 7,
      }),
      "a TIFF whose first image lies past its end": new Uint8Array([73, 73, 42, 0, 255, 255, 0, 0]),
      "a .npy cut short": npy.subarray(0, npy.length - 1),
      "a .npy too wide to show": npyOf(new Array(40000).fill(7), "uint8", 1, 40000),
    };
    for (const [file, bytes] of Object.entries(files)) {
      const reading = await readValueImage(bytes, "v.img");
      expect(reading.kind, file).toBe("unshowable");
      expect(reading.kind === "unshowable" && reading.reason, file).toMatch(/[^:]: save it [^:]+$/);
    }
  });

  it("says that a gray image of 8 bits is a value image only of the declared type", () => {
    expect(isValueImageType("uint8", null)).toBe(false);
    expect(isValueImageType("uint8", "uint8")).toBe(true);
    expect(isValueImageType("int8", "uint8")).toBe(false);
    expect(isValueImageType("uint16", null)).toBe(true);
    expect(isValueImageType("float16", undefined)).toBe(true);
  });
});

describe("pngReadingKindOf", () => {
  /** Every PNG of the fixtures of this file, and PNGs of each color type and depth, by name. */
  function everyPng(): Array<[string, Uint8Array]> {
    const fixtures = {
      ...PNG_FIXTURES,
      ...PLAIN_PNG_FIXTURES,
      ...PAETH_PNG_FIXTURES,
      ...WRONG_ADLER_FIXTURES,
      ...PAST_END_PNG_FIXTURES,
      ...FILE_FIXTURES,
    };
    const pngs = Object.entries(fixtures)
      .map(([name, fixture]): [string, Uint8Array] => [name, fixtureBytes(fixture)])
      .filter(([, bytes]) => isPng(bytes));
    return [
      ...pngs,
      ["gray8", pngOf([0, 1, 254, 255], 2, 2, { bitDepth: 8 })],
      ["gray16", pngOf([0, 1, 65534, 65535], 2, 2)],
      ["interlacedGray16", pngOf([0, 1, 2, 65535, 4, 5], 3, 2, { interlaced: true })],
      ["grayAlpha8", pngOf([1, 255, 2, 255], 2, 1, { bitDepth: 8, colorType: 4 })],
      ["rgb8", pngOf(new Array(12).fill(128), 2, 2, { bitDepth: 8, colorType: 2 })],
      ["rgb16", pngOf(new Array(12).fill(4096), 2, 2, { colorType: 2 })],
      ["palette", pngOf([0, 1, 2, 3], 2, 2, { bitDepth: 8, colorType: 3 })],
      ["rgba8", pngOf(new Array(16).fill(200), 2, 2, { bitDepth: 8, colorType: 6 })],
      ["depth", repositoryFile("tests/assets/depth_images/000067.png")],
    ];
  }

  it("calls a PNG ordinary exactly where readValueImage reads it as an ordinary image", async () => {
    const kinds = new Set<string>();
    for (const [name, bytes] of everyPng()) {
      const header = readPngHeader(bytes, `${name}.png`);
      for (const declared of [null, "uint8", "uint16", "float32"]) {
        const reading = await readValueImage(bytes, `${name}.png`, declared);
        const kind = pngReadingKindOf(header, declared);
        kinds.add(kind);
        expect(kind, `${name}, declared ${declared}`).toBe(
          reading.kind === "ordinary" ? "ordinary" : "value",
        );
      }
    }
    expect([...kinds].sort()).toEqual(["ordinary", "value"]);
  });

  it("calls an 8-bit gray PNG a value image only where its view declares uint8", () => {
    const header = readPngHeader(pngOf([0, 1, 254, 255], 2, 2, { bitDepth: 8 }), "gray8.png");
    expect(pngReadingKindOf(header, null)).toBe("ordinary");
    expect(pngReadingKindOf(header, undefined)).toBe("ordinary");
    expect(pngReadingKindOf(header, "uint8")).toBe("value");
    expect(pngReadingKindOf(header, "int8")).toBe("ordinary");
    expect(pngReadingKindOf(header, "uint16")).toBe("ordinary");
  });

  it("calls a 16-bit gray PNG a value image, and a color PNG ordinary, whatever the view declares", () => {
    const gray = readPngHeader(
      repositoryFile("tests/assets/depth_images/000067.png"),
      "000067.png",
    );
    const color = readPngHeader(fixtureBytes(FILE_FIXTURES.png16bitColor), "color.png");
    for (const declared of [null, "uint8", "uint16"]) {
      expect(pngReadingKindOf(gray, declared)).toBe("value");
      expect(pngReadingKindOf(color, declared)).toBe("ordinary");
    }
  });
});
