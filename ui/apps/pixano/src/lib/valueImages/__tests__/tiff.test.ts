/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { decodeTiff, isTiff, readTiffFile, tiffHeader } from "../tiff";
import {
  kindOf,
  PIXEL_TYPES,
  ValueImageError,
  type PixelType,
  type ValueImage,
} from "../valueImage";
import {
  fixtureBytes,
  TIFF_DATA_AFTER_FIXTURES,
  TIFF_FIXTURES,
  TIFF_PAST_END_FIXTURES,
  TIFF_REPEATED_TAG_FIXTURES,
  UINT8_MIN_IS_WHITE_FIXTURE,
  WRONG_ADLER_FIXTURES,
  type ImageFixture,
} from "./valueImageFixtures";
import {
  largestAllocation,
  numbersOf,
  pixelsOf,
  tiffOf,
  type TiffOptions,
} from "./valueImageTestFiles";

const ORDERS = [
  ["little-endian", true],
  ["big-endian", false],
] as const;

const TILES = { width: 16, length: 16 };

/** The compressions of TIFF, by the number of their tag. */
const LZW = 5;
const JPEG = 7;
const DEFLATE = 8;
const PACKBITS = 32773;
const OLD_DEFLATE = 32946;

/** The tags that the tests change. */
const IMAGE_WIDTH = 256;
const IMAGE_LENGTH = 257;
const COMPRESSION = 259;
const PHOTOMETRIC = 262;
const STRIP_OFFSETS = 273;
const ROWS_PER_STRIP = 278;
const STRIP_BYTE_COUNTS = 279;
const TILE_WIDTH = 322;
const TILE_LENGTH = 323;
const TILE_OFFSETS = 324;
const TILE_BYTE_COUNTS = 325;

/** The field type of signed whole numbers of 32 bits. */
const LONG = 4;
const SLONG = 9;

/** The PhotometricInterpretation of a palette. */
const TIFF_PALETTE_PHOTOMETRIC = 3;

/** The largest allocation of the decoding of a file of a few hundred bytes: 1 MiB. */
const SMALL_ALLOCATION = 2 ** 20;

/** Decode a TIFF from its bytes, as `readValueImage` does. */
async function decode(bytes: Uint8Array, name = "image.tif"): Promise<ValueImage> {
  const file = readTiffFile(bytes, name);
  return decodeTiff(bytes, file, tiffHeader(file, name), name);
}

async function refusal(bytes: Uint8Array, name = "image.tif"): Promise<string> {
  try {
    await decode(bytes, name);
  } catch (error) {
    expect(error).toBeInstanceOf(ValueImageError);
    return (error as Error).message;
  }
  throw new Error("the file was decoded");
}

function expectPixels(image: ValueImage, dtype: PixelType, height: number, width: number): void {
  expect(image).toMatchObject({ format: "TIFF", dtype, width, height });
  expect(numbersOf(image.data)).toEqual(numbersOf(pixelsOf(dtype, height, width)));
}

/** A TIFF of `pixelsOf(dtype, height, width)`. */
function tiffOfPixels(
  dtype: PixelType,
  height: number,
  width: number,
  options: TiffOptions = {},
): Uint8Array {
  return tiffOf(pixelsOf(dtype, height, width), dtype, width, height, options);
}

/** A copy of a classic little-endian TIFF whose tags of one value say these values instead. */
function withTags(bytes: Uint8Array, values: Readonly<Record<number, number>>): Uint8Array {
  const copy = bytes.slice();
  const view = new DataView(copy.buffer);
  const ifd = view.getUint32(4, true);
  for (let entry = 0; entry < view.getUint16(ifd, true); entry++) {
    const at = ifd + 2 + entry * 12;
    const value = values[view.getUint16(at, true)];
    if (value === undefined) continue;
    // A SHORT, or a LONG.
    if (view.getUint16(at + 2, true) === 3) view.setUint16(at + 8, value, true);
    else view.setUint32(at + 8, value, true);
  }
  return copy;
}

/** A copy of a classic little-endian TIFF whose tags of one value say these LONG values. */
function withLongTags(bytes: Uint8Array, values: Readonly<Record<number, number>>): Uint8Array {
  const copy = bytes.slice();
  const view = new DataView(copy.buffer);
  const ifd = view.getUint32(4, true);
  for (let entry = 0; entry < view.getUint16(ifd, true); entry++) {
    const at = ifd + 2 + entry * 12;
    const value = values[view.getUint16(at, true)];
    if (value === undefined) continue;
    view.setUint16(at + 2, LONG, true);
    view.setUint32(at + 8, value, true);
  }
  return copy;
}

/** A copy of a classic little-endian TIFF whose tags of one value say these SLONG values. */
function withSignedTags(bytes: Uint8Array, values: Readonly<Record<number, number>>): Uint8Array {
  const copy = bytes.slice();
  const view = new DataView(copy.buffer);
  const ifd = view.getUint32(4, true);
  for (let entry = 0; entry < view.getUint16(ifd, true); entry++) {
    const at = ifd + 2 + entry * 12;
    const value = values[view.getUint16(at, true)];
    if (value === undefined) continue;
    view.setUint16(at + 2, SLONG, true);
    view.setInt32(at + 8, value, true);
  }
  return copy;
}

/** Where the last strip or tile of a TIFF lies, and the bytes that its byte count says. */
function lastPart(bytes: Uint8Array): { offset: number; byteCount: number } {
  const { tags } = readTiffFile(bytes, "a.tif");
  const tiled = tags.has(TILE_OFFSETS);
  const offsets = tags.get(tiled ? TILE_OFFSETS : STRIP_OFFSETS) ?? [];
  const counts = tags.get(tiled ? TILE_BYTE_COUNTS : STRIP_BYTE_COUNTS) ?? [];
  return { offset: offsets[offsets.length - 1], byteCount: counts[counts.length - 1] };
}

/**
 * A TIFF of one row of `width` uint8 numbers, whose one strip, at byte 8, holds `strip` as it is,
 * under the tag of a compression.
 */
function tiffHolding(strip: ArrayLike<number>, width: number, compression: number): Uint8Array {
  return withTags(tiffOf(strip, "uint8", strip.length, 1), {
    [IMAGE_WIDTH]: width,
    [COMPRESSION]: compression,
  });
}

const CLEAR = 256;
const END = 257;

/**
 * LZW codes as libtiff writes them, the most significant bit first: 9 bits after a clear, one more
 * once the next string of the table would take the largest code of their length.
 */
function lzwOf(codes: readonly number[]): Uint8Array {
  let width = 9;
  let next = 258;
  let first = true;
  const bits: string[] = [];
  for (const code of codes) {
    bits.push(code.toString(2).padStart(width, "0"));
    if (code === CLEAR) [width, next, first] = [9, 258, true];
    else if (code === END) continue;
    else if (first) first = false;
    else if (++next === 2 ** width - 1 && width < 12) width++;
  }
  const padded = bits.join("").padEnd(Math.ceil(bits.join("").length / 8) * 8, "0");
  return Uint8Array.from({ length: padded.length / 8 }, (_, index) =>
    parseInt(padded.slice(index * 8, index * 8 + 8), 2),
  );
}

describe("the tags of a TIFF", () => {
  it.each(PIXEL_TYPES)(
    "give the type, the size and the channels of a TIFF of %s numbers",
    (dtype) => {
      for (const [, littleEndian] of ORDERS) {
        for (const bigTiff of [false, true]) {
          const bytes = tiffOfPixels(dtype, 5, 7, { littleEndian, bigTiff });
          expect(isTiff(bytes)).toBe(true);
          const file = readTiffFile(bytes, "a.tif");
          expect(file.littleEndian).toBe(littleEndian);
          expect(tiffHeader(file, "a.tif")).toEqual({ width: 7, height: 5, channels: 1, dtype });
        }
      }
    },
  );

  it("give no type for a palette, numbers of fewer than 8 bits, or sizes that differ", () => {
    const palette = readTiffFile(tiffOfPixels("uint8", 2, 2, { photometric: 3 }), "p.tif");
    expect(tiffHeader(palette, "p.tif").dtype).toBeNull();
    const fourBits = readTiffFile(tiffOfPixels("uint8", 2, 2, { bitsPerSample: [4] }), "b.tif");
    expect(tiffHeader(fourBits, "b.tif").dtype).toBeNull();
    const mixed = tiffOf([1, 2, 3, 4, 5, 6], "uint8", 2, 1, {
      samplesPerPixel: 3,
      bitsPerSample: [8, 8, 16],
    });
    expect(tiffHeader(readTiffFile(mixed, "m.tif"), "m.tif")).toMatchObject({
      channels: 3,
      dtype: null,
    });
  });

  it("read unsigned numbers of one bit when BitsPerSample and SampleFormat are missing", () => {
    const noFormat = readTiffFile(tiffOfPixels("uint16", 2, 2, { sampleFormat: null }), "n.tif");
    expect(tiffHeader(noFormat, "n.tif").dtype).toBe("uint16");
    const noBits = readTiffFile(tiffOfPixels("uint16", 2, 2, { bitsPerSample: [] }), "n.tif");
    expect(tiffHeader(noBits, "n.tif").dtype).toBeNull();
  });

  it("say the colors of a TIFF of three numbers per pixel", () => {
    const rgb = tiffOf(new Array(12).fill(1), "float32", 2, 2, {
      samplesPerPixel: 3,
      photometric: 2,
    });
    expect(tiffHeader(readTiffFile(rgb, "rgb.tif"), "rgb.tif")).toEqual({
      width: 2,
      height: 2,
      channels: 3,
      dtype: "float32",
    });
  });

  it.each(Object.entries(TIFF_REPEATED_TAG_FIXTURES))(
    "read a tag that the first image names twice by its first entry, as libtiff and the server read it: %s",
    async (name, fixture) => {
      const { dtype, height, width } = fixture;
      const bytes = fixtureBytes(fixture);
      const file = readTiffFile(bytes, `${name}.tif`);
      expect(tiffHeader(file, `${name}.tif`)).toEqual({ width, height, channels: 1, dtype });
      expectPixels(await decode(bytes, `${name}.tif`), dtype, height, width);
    },
  );

  it("leave unread the entries of a tag after its first, even past the end of the file", () => {
    const bytes = tiffOfPixels("uint16", 5, 7);
    const view = new DataView(bytes.buffer);
    const ifd = view.getUint32(4, true);
    // The entry after ImageWidth, ImageLength, becomes a second ImageWidth of 3 values that lie
    // past the end of the file.
    const second = ifd + 2 + 12;
    view.setUint16(second, IMAGE_WIDTH, true);
    view.setUint32(second + 4, 3, true);
    view.setUint32(second + 8, bytes.length, true);
    const file = readTiffFile(bytes, "twice.tif");
    expect(file.tags.get(IMAGE_WIDTH)).toEqual([7]);
    expect(file.tags.has(IMAGE_LENGTH)).toBe(false);
  });

  it("refuse a TIFF whose first image or one of whose tags lies past its end", () => {
    const bytes = tiffOfPixels("uint16", 5, 7);
    const view = new DataView(bytes.buffer);
    const pastEnd = bytes.slice();
    new DataView(pastEnd.buffer).setUint32(4, bytes.length + 10, true);
    expect(() => readTiffFile(pastEnd, "a.tif")).toThrow("its first image lies past its end");
    const noTags = bytes.slice();
    new DataView(noTags.buffer).setUint16(view.getUint32(4, true), 0, true);
    expect(() => readTiffFile(noTags, "a.tif")).toThrow("is a TIFF whose first image has 0 tags");
    // The strip byte counts lie outside the entry when there are 3 strips; send them past the end.
    const tagPastEnd = bytes.slice();
    const tags = new DataView(tagPastEnd.buffer);
    const ifd = tags.getUint32(4, true);
    for (let entry = 0; entry < tags.getUint16(ifd, true); entry++) {
      const at = ifd + 2 + entry * 12;
      if (tags.getUint16(at, true) === 279) tags.setUint32(at + 8, bytes.length, true);
    }
    expect(() => readTiffFile(tagPastEnd, "a.tif")).toThrow(
      "is a TIFF whose tag 279 lies past its end",
    );
  });

  it("refuse a TIFF without its width", () => {
    const bytes = tiffOfPixels("uint16", 5, 7);
    const view = new DataView(bytes.buffer);
    const ifd = view.getUint32(4, true);
    view.setUint16(ifd + 2, 999, true); // the first entry, ImageWidth, becomes an unknown tag
    expect(() => tiffHeader(readTiffFile(bytes, "w.tif"), "w.tif")).toThrow(
      "without its width or its height",
    );
  });

  it("tell a TIFF from other files by its first bytes", () => {
    expect(isTiff(new Uint8Array([0x49, 0x49, 42, 0]))).toBe(true);
    expect(isTiff(new Uint8Array([0x4d, 0x4d, 0, 43]))).toBe(true);
    expect(isTiff(new Uint8Array([0x49, 0x49, 0, 42]))).toBe(false);
    expect(isTiff(new Uint8Array([0x49, 0x49]))).toBe(false);
  });
});

describe("a TIFF stored without compression", () => {
  describe.each(PIXEL_TYPES)("of %s numbers", (dtype) => {
    it.each(ORDERS)("is read from its strips, %s, classic and BigTIFF", async (_, littleEndian) => {
      for (const bigTiff of [false, true]) {
        expectPixels(
          await decode(tiffOfPixels(dtype, 5, 7, { littleEndian, bigTiff })),
          dtype,
          5,
          7,
        );
      }
    });

    it.each(ORDERS)(
      "is read from its tiles, %s, the tiles past the image cut",
      async (_, littleEndian) => {
        for (const bigTiff of [false, true]) {
          expectPixels(
            await decode(tiffOfPixels(dtype, 9, 17, { littleEndian, bigTiff, tiles: TILES })),
            dtype,
            9,
            17,
          );
        }
      },
    );

    // libtiff reads past the Predictor tag of a TIFF without compression, as the server's OpenCV
    // does: a file of numbers stored as they are, under a predictor, reads as it holds them.
    it("is read as its strips and its tiles hold it, whatever its predictor, as libtiff reads it", async () => {
      for (const predictor of [2, 3]) {
        const options = { predictor, predictorTagOnly: true };
        expectPixels(await decode(tiffOfPixels(dtype, 5, 7, options)), dtype, 5, 7);
        expectPixels(
          await decode(tiffOfPixels(dtype, 9, 17, { ...options, tiles: TILES })),
          dtype,
          9,
          17,
        );
      }
    });
  });

  it("is refused by its decoder, saying how to save it, when it is not one number per pixel of a numpy type", async () => {
    // A palette, whose numbers stand for colors: `readValueImage` never hands it to the decoder.
    const palette = tiffOfPixels("uint8", 5, 7, { photometric: TIFF_PALETTE_PHOTOMETRIC });
    expect(await refusal(palette, "palette.tif")).toBe(
      "'palette.tif' is not an image of one number per pixel of a numpy type: save it with one " +
        "channel of a numpy type",
    );
  });

  it("is read from one strip without its byte counts", async () => {
    const bytes = tiffOfPixels("float64", 5, 7, { rowsPerStrip: 5, withoutByteCounts: true });
    expectPixels(await decode(bytes), "float64", 5, 7);
  });

  it("is read from strips or tiles without their byte counts, each one the bytes of its rows", async () => {
    const strips = tiffOfPixels("float64", 5, 7, { withoutByteCounts: true });
    expectPixels(await decode(strips), "float64", 5, 7);
    const tiles = tiffOfPixels("int16", 9, 17, { tiles: TILES, withoutByteCounts: true });
    expectPixels(await decode(tiles), "int16", 9, 17);
  });

  it("reads each strip or tile as the bytes of its rows, whatever its byte count holds after them, as libtiff reads it", async () => {
    // 3 bytes after the rows of each strip or tile, which its byte count counts.
    for (const dtype of ["uint8", "uint16", "float64"] as const) {
      expectPixels(await decode(tiffOfPixels(dtype, 5, 7, { padding: 3 })), dtype, 5, 7);
      const tiles = tiffOfPixels(dtype, 9, 17, { padding: 3, tiles: TILES });
      expectPixels(await decode(tiles), dtype, 9, 17);
    }
  });

  it("reads a strip or a tile whose byte count runs past the end of the file, once the bytes that the file holds give its rows", async () => {
    // A byte past the end, a thousand, and more than 2^31.
    for (const pastEnd of [1, 1000, 2 ** 31]) {
      const strips = tiffOfPixels("uint16", 5, 7, { lastAtEnd: { pastEnd } });
      expectPixels(await decode(strips), "uint16", 5, 7);
      const tiles = tiffOfPixels("float32", 9, 17, { tiles: TILES, lastAtEnd: { pastEnd } });
      expectPixels(await decode(tiles), "float32", 9, 17);
    }
    // A byte count of 3 bytes more than the rows, which the file ends before.
    const padded = tiffOfPixels("int32", 5, 7, { padding: 3, lastAtEnd: { cut: 3 } });
    expectPixels(await decode(padded), "int32", 5, 7);
  });

  it("is refused as cut short when the bytes that the file holds of a strip or a tile do not give its rows", async () => {
    // The last strip, 1 row of 7 uint16 numbers, takes 14 bytes: the file holds 13 of them.
    const strips = tiffOfPixels("uint16", 5, 7, { lastAtEnd: { pastEnd: 1000, cut: 1 } });
    expect(await refusal(strips, "cut.tif")).toBe(
      `'cut.tif' is a TIFF cut short: 1014 bytes at ${strips.length - 13}, and it holds 13: ` +
        "save it again",
    );
    // The last tile, 16 × 16 float32 numbers past the edges of the image too, takes 1024 bytes.
    const tiles = tiffOfPixels("float32", 9, 17, { tiles: TILES, lastAtEnd: { cut: 1 } });
    expect(await refusal(tiles, "cut.tif")).toBe(
      `'cut.tif' is a TIFF cut short: 1024 bytes at ${tiles.length - 1023}, and it holds 1023: ` +
        "save it again",
    );
  });

  it("is refused when a tile holds fewer bytes than the whole tile takes, whatever the file holds after it", async () => {
    // One tile of 16 × 16 uint16 numbers, 512 bytes, whose byte count says 511.
    const tile = withTags(tiffOfPixels("uint16", 9, 13, { tiles: TILES }), {
      [TILE_BYTE_COUNTS]: 511,
    });
    expect(await refusal(tile, "short.tif")).toBe(
      "'short.tif' is a TIFF whose tile at byte 8 holds 511 bytes, where it needs 512: save it again",
    );
  });

  it("is refused when it gives fewer strips than its rows take, as a compressed TIFF is", async () => {
    // One strip of 5 rows, under a RowsPerStrip of 2, where it needs 3.
    const one = withTags(tiffOfPixels("uint16", 5, 7, { rowsPerStrip: 5 }), {
      [ROWS_PER_STRIP]: 2,
    });
    expect(await refusal(one, "few.tif")).toBe(
      "'few.tif' is a TIFF with 1 strips, where it needs 3: save it again",
    );
  });

  it("is refused when a strip lies before the start of the file, or holds fewer than no bytes, as signed tags may say", async () => {
    const one = tiffOfPixels("uint16", 5, 7, { rowsPerStrip: 5 });
    expect(await refusal(withSignedTags(one, { [STRIP_OFFSETS]: -10 }), "signed.tif")).toBe(
      "'signed.tif' is a TIFF whose strip lies at -10, of 70 bytes: save it again",
    );
    expect(await refusal(withSignedTags(one, { [STRIP_BYTE_COUNTS]: -5 }), "signed.tif")).toBe(
      "'signed.tif' is a TIFF whose strip lies at 8, of -5 bytes: save it again",
    );
  });

  it("is refused when its RowsPerStrip says fewer than no rows, as a signed tag may say, compressed or not", async () => {
    // Strips of -3 rows would give the image none of its numbers.
    for (const compression of [undefined, DEFLATE, LZW, PACKBITS]) {
      const one = tiffOfPixels("uint16", 5, 7, { rowsPerStrip: 5, compression });
      expect(await refusal(withSignedTags(one, { [ROWS_PER_STRIP]: -3 }), "signed.tif")).toBe(
        "'signed.tif' is a TIFF of strips of -3 rows: save it again",
      );
    }
  });

  it.each<[string, ImageFixture]>([
    ["libtiff's big-endian tiles", TIFF_FIXTURES.int32NoneTilesBe],
    ["OpenCV's strips", TIFF_FIXTURES.opencvFloat64],
  ])("is read as the server reads it: %s", async (_, fixture) => {
    expectPixels(await decode(fixtureBytes(fixture)), fixture.dtype, fixture.height, fixture.width);
  });

  it("is refused when its strips or its tiles are cut short", async () => {
    const strips = tiffOfPixels("uint16", 5, 7);
    // The numbers come first: cut the file in its last strip, leaving the tags where they were.
    const cut = strips.slice();
    const view = new DataView(cut.buffer);
    const ifd = view.getUint32(4, true);
    for (let entry = 0; entry < view.getUint16(ifd, true); entry++) {
      const at = ifd + 2 + entry * 12;
      if (view.getUint16(at, true) === 273) {
        const offsets = view.getUint32(at + 8, true);
        view.setUint32(offsets + 8, cut.length - 4, true); // the third strip starts 4 bytes before the end
      }
    }
    expect(await refusal(cut, "cut.tif")).toBe(
      `'cut.tif' is a TIFF cut short: 14 bytes at ${cut.length - 4}, and it holds 4: save it again`,
    );

    const tiles = tiffOfPixels("uint16", 9, 17, { tiles: TILES });
    expect(await refusal(tiles.subarray(0, 600), "tiles.tif")).toContain("lies past its end");
  });

  it("is refused when a strip holds fewer bytes than its rows take, whatever the file holds after them", async () => {
    const bytes = tiffOfPixels("uint8", 5, 7, { rowsPerStrip: 5 });
    const view = new DataView(bytes.buffer);
    const ifd = view.getUint32(4, true);
    for (let entry = 0; entry < view.getUint16(ifd, true); entry++) {
      const at = ifd + 2 + entry * 12;
      if (view.getUint16(at, true) === 279) view.setUint32(at + 8, 20, true);
    }
    expect(await refusal(bytes, "short.tif")).toBe(
      "'short.tif' is a TIFF whose strip at byte 8 holds 20 bytes, where it needs 35: save it again",
    );
  });

  it("is refused before its numbers are allocated when a tile cannot give them", async () => {
    // A file of a few hundred bytes whose one tile says 16384 × 16384 float64 numbers, 2 GiB: its
    // byte count says the 2048 bytes of a tile of 16 × 16, or the 2 GiB, past the end of the file.
    const tile = withTags(tiffOfPixels("float64", 1, 1, { tiles: TILES }), {
      [IMAGE_WIDTH]: 16384,
      [IMAGE_LENGTH]: 16384,
      [TILE_WIDTH]: 16384,
      [TILE_LENGTH]: 16384,
    });
    const pastEnd = withTags(tile, { [TILE_BYTE_COUNTS]: 2 ** 31 });
    for (const [bytes, why] of [
      [tile, "is a TIFF whose tile at byte 8 holds 2048 bytes, where it needs 2147483648"],
      [pastEnd, `is a TIFF cut short: 2147483648 bytes at 8, and it holds ${tile.length - 8}`],
    ] as const) {
      let message = "";
      const largest = await largestAllocation(async () => {
        message = await refusal(bytes, "tiles.tif");
      });
      expect(message).toBe(`'tiles.tif' ${why}: save it again`);
      expect(largest).toBeLessThan(SMALL_ALLOCATION);
    }
  });

  it("names every digit of the bytes that a tile needs, beyond 2^53 too", async () => {
    // Tiles of 2^29 rows of 2^31 float64 numbers need 2^63 bytes, which a number prints rounded.
    const bytes = withLongTags(tiffOfPixels("float64", 1, 1, { tiles: TILES }), {
      [TILE_WIDTH]: 2 ** 31,
      [TILE_LENGTH]: 2 ** 29,
    });

    expect(await refusal(bytes, "tiles.tif")).toBe(
      "'tiles.tif' is a TIFF whose tile at byte 8 holds 2048 bytes, where it needs " +
        "9223372036854775808: save it again",
    );
  });
});

describe("a TIFF whose last strip or tile runs past the end of the file", () => {
  it.each(Object.entries(TIFF_PAST_END_FIXTURES))(
    "is read from the bytes that the file holds, compressed or not, when they give its rows: %s",
    async (name, fixture) => {
      expectPixels(
        await decode(fixtureBytes(fixture), `${name}.tif`),
        fixture.dtype,
        fixture.height,
        fixture.width,
      );
    },
  );

  it.each(Object.entries(TIFF_PAST_END_FIXTURES))(
    "is refused as cut short, compressed or not, when the file holds one byte of it: %s",
    async (name, fixture) => {
      const whole = fixtureBytes(fixture);
      const { offset, byteCount } = lastPart(whole);
      expect(await refusal(whole.subarray(0, offset + 1), "cut.tif")).toBe(
        `'cut.tif' is a TIFF cut short: ${byteCount} bytes at ${offset}, and it holds 1: ` +
          "save it again",
      );
    },
  );

  it.each([
    ["Deflate", DEFLATE],
    ["PackBits", PACKBITS],
  ] as const)(
    "is read with %s from the bytes that the file holds, numbers of each type, in strips and in tiles",
    async (_, compression) => {
      for (const dtype of PIXEL_TYPES) {
        const lastAtEnd = { pastEnd: 1000 };
        const strips = tiffOfPixels(dtype, 5, 7, { compression, lastAtEnd });
        expectPixels(await decode(strips), dtype, 5, 7);
        const tiles = tiffOfPixels(dtype, 9, 17, { compression, lastAtEnd, tiles: TILES });
        expectPixels(await decode(tiles), dtype, 9, 17);
      }
    },
  );
});

describe("a compressed TIFF", () => {
  it.each(Object.entries(TIFF_FIXTURES))(
    "is decoded as the server or libtiff decodes it: %s",
    async (name, fixture) => {
      expectPixels(
        await decode(fixtureBytes(fixture), `${name}.tif`),
        fixture.dtype,
        fixture.height,
        fixture.width,
      );
    },
  );

  it.each(Object.entries(TIFF_DATA_AFTER_FIXTURES))(
    "is decoded as the server decodes it, past the data after its numbers: %s",
    async (name, fixture) => {
      expectPixels(
        await decode(fixtureBytes(fixture), `${name}.tif`),
        fixture.dtype,
        fixture.height,
        fixture.width,
      );
    },
  );

  describe.each(PIXEL_TYPES)("of %s numbers", (dtype) => {
    const predictors = kindOf(dtype) === "float" ? [1, 2, 3] : [1, 2];

    it.each(ORDERS)(
      "is decoded from Deflate strips and tiles, %s, with each predictor",
      async (_, littleEndian) => {
        for (const compression of [DEFLATE, OLD_DEFLATE]) {
          for (const predictor of predictors) {
            const options = { littleEndian, compression, predictor };
            expectPixels(await decode(tiffOfPixels(dtype, 5, 7, options)), dtype, 5, 7);
            const tiled = { ...options, tiles: TILES, bigTiff: true };
            expectPixels(await decode(tiffOfPixels(dtype, 9, 17, tiled)), dtype, 9, 17);
          }
        }
      },
    );

    it.each(ORDERS)("is decoded from PackBits strips and tiles, %s", async (_, littleEndian) => {
      const options = { littleEndian, compression: PACKBITS };
      expectPixels(await decode(tiffOfPixels(dtype, 5, 7, options)), dtype, 5, 7);
      const tiled = { ...options, tiles: TILES, bigTiff: true };
      expectPixels(await decode(tiffOfPixels(dtype, 9, 17, tiled)), dtype, 9, 17);
    });
  });

  it("keeps the numbers of a TIFF where 0 is white, as the server does", async () => {
    const bytes = tiffOfPixels("uint16", 5, 7, { compression: DEFLATE, photometric: 0 });
    expectPixels(await decode(bytes), "uint16", 5, 7);
  });

  it("keeps the numbers that a compressed TIFF of uint8 numbers where 0 is white stores", async () => {
    // As libtiff gives them, and as the server's reader of uncompressed TIFFs reads them: OpenCV
    // inverts them.
    const fixture = UINT8_MIN_IS_WHITE_FIXTURE;
    expect(readTiffFile(fixtureBytes(fixture), "white.tif").tags.get(PHOTOMETRIC)).toEqual([0]);
    expect(readTiffFile(fixtureBytes(fixture), "white.tif").tags.get(COMPRESSION)).toEqual([LZW]);
    expectPixels(await decode(fixtureBytes(fixture), "white.tif"), "uint8", 5, 7);
  });

  it("reads PackBits past its Predictor tag, as libtiff does", async () => {
    for (const predictor of [2, 3, 7]) {
      const options = { compression: PACKBITS, predictor, predictorTagOnly: true };
      expectPixels(await decode(tiffOfPixels("float32", 5, 7, options)), "float32", 5, 7);
    }
  });

  it("is refused for a compression that the browser does not decode, naming it", async () => {
    expect(await refusal(tiffOfPixels("uint16", 5, 7, { compression: JPEG }), "j.tif")).toBe(
      "'j.tif' is a TIFF compressed with JPEG, which the browser cannot decode: save it without " +
        "compression, or with LZW, Deflate or PackBits",
    );
    expect(await refusal(tiffOfPixels("uint8", 5, 7, { compression: 34712 }))).toContain(
      "compressed with the compression 34712",
    );
  });

  it("is refused for a predictor that libtiff does not undo: 3 on whole numbers, or another", async () => {
    expect(
      await refusal(tiffOfPixels("int16", 5, 7, { compression: DEFLATE, predictor: 3 }), "p.tif"),
    ).toBe(
      "'p.tif' is a TIFF of int16 numbers stored with the predictor 3, which the browser cannot " +
        "decode: save it without a predictor",
    );
    expect(
      await refusal(tiffOfPixels("float32", 5, 7, { compression: LZW, predictor: 5 }), "p.tif"),
    ).toContain("'p.tif' is a TIFF of float32 numbers stored with the predictor 5");
  });

  it("is refused when its strips do not give their byte counts", async () => {
    const bytes = tiffOfPixels("uint16", 5, 7, { compression: DEFLATE, withoutByteCounts: true });
    expect(await refusal(bytes, "n.tif")).toBe(
      "'n.tif' is a compressed TIFF whose strips do not say where they lie and what they hold: " +
        "save it again",
    );
  });

  describe("with Deflate", () => {
    it("is refused when a strip gives fewer bytes than its rows take", async () => {
      // One strip of 4 rows of 7 uint16 numbers, 56 bytes, in an image of 5 rows.
      const four = tiffOfPixels("uint16", 4, 7, { compression: DEFLATE, rowsPerStrip: 5 });
      expect(await refusal(withTags(four, { [IMAGE_LENGTH]: 5 }), "short.tif")).toBe(
        "'short.tif' is a TIFF cut short: its Deflate strip at byte 8 gives 56 bytes, where it " +
          "must give 70: save it again",
      );
    });

    it("gives the rows that a strip must give, and leaves the rows after them, as libtiff does", async () => {
      // One strip of 6 rows of 7 uint16 numbers, in an image of 5 rows.
      const six = tiffOfPixels("uint16", 6, 7, { compression: DEFLATE, rowsPerStrip: 6 });
      const image = await decode(withTags(six, { [IMAGE_LENGTH]: 5, [ROWS_PER_STRIP]: 5 }));
      expect(image).toMatchObject({ dtype: "uint16", width: 7, height: 5 });
      expect(numbersOf(image.data)).toEqual(numbersOf(pixelsOf("uint16", 6, 7)).slice(0, 35));
    });

    it("is refused when a strip or a tile ends with a wrong Adler-32 right after its rows, its bits reversed or not, as libtiff refuses it", async () => {
      // The second of 3 strips, at byte 23, and the last of 2 tiles, at byte 116, whose bits are
      // least significant first: they are reversed before the Adler-32 is read, as libtiff does.
      for (const [fixture, part] of [
        [WRONG_ADLER_FIXTURES.uint16Deflate2StripsWrongAdler, "Deflate strip at byte 23"],
        [WRONG_ADLER_FIXTURES.float32Deflate3TilesLsbFirstWrongAdler, "Deflate tile at byte 116"],
      ] as const) {
        expect(await refusal(fixtureBytes(fixture), "damaged.tif")).toBe(
          `'damaged.tif' is a TIFF whose ${part} cannot be decoded: its Adler-32 checksum does ` +
            "not match the bytes that it gives, so the file is damaged: save it again",
        );
      }
    });

    it("is refused when a strip is broken", async () => {
      const bytes = tiffOfPixels("uint16", 5, 7, { compression: DEFLATE, rowsPerStrip: 5 });
      // Spoil the Deflate stream, which starts right after the 8 bytes of the header.
      bytes.fill(0xff, 8, 20);
      expect(await refusal(bytes, "spoiled.tif")).toContain(
        "'spoiled.tif' is a TIFF whose Deflate strip at byte 8 cannot be decoded: it breaks after " +
          "0 of its 70 bytes",
      );
    });

    it("is refused before its numbers are allocated when a strip cannot give them", async () => {
      // A strip of a few bytes, in a file that says 16384 × 16384 uint16 numbers, 512 MiB.
      const small = tiffOfPixels("uint16", 1, 1, { compression: DEFLATE });
      const bytes = withTags(small, {
        [IMAGE_WIDTH]: 16384,
        [IMAGE_LENGTH]: 16384,
        [ROWS_PER_STRIP]: 16384,
      });
      const held = readTiffFile(bytes, "bomb.tif").tags.get(279)?.[0];
      let message = "";
      const largest = await largestAllocation(async () => {
        message = await refusal(bytes, "bomb.tif");
      });
      expect(message).toBe(
        `'bomb.tif' is a TIFF cut short: its Deflate strip at byte 8 holds ${held} bytes, which ` +
          "cannot give the 536870912 bytes that it must give: save it again",
      );
      expect(largest).toBeLessThan(SMALL_ALLOCATION);
    });

    it("is refused before its numbers are allocated when a tile lies past its end", async () => {
      // One tile that says 16384 × 16384 float32 numbers, 1 GiB, and more bytes than the file.
      const small = tiffOfPixels("float32", 1, 1, { compression: DEFLATE, tiles: TILES });
      const bytes = withTags(small, {
        [IMAGE_WIDTH]: 16384,
        [IMAGE_LENGTH]: 16384,
        [TILE_WIDTH]: 16384,
        [TILE_LENGTH]: 16384,
        [TILE_BYTE_COUNTS]: 1000000,
      });
      let message = "";
      const largest = await largestAllocation(async () => {
        message = await refusal(bytes, "tiles.tif");
      });
      expect(message).toBe(
        `'tiles.tif' is a TIFF cut short: 1000000 bytes at 8, and it holds ${bytes.length - 8}: ` +
          "save it again",
      );
      expect(largest).toBeLessThan(SMALL_ALLOCATION);
    });
  });

  describe("with LZW", () => {
    it("is decoded from codes that end with a clear, or without the end code, as libtiff decodes them", async () => {
      for (const codes of [
        [CLEAR, 1, 2, 3, END],
        [CLEAR, 1, 2, 3, CLEAR, END],
        [CLEAR, 1, 2, 3],
      ]) {
        const image = await decode(tiffHolding(lzwOf(codes), 3, LZW));
        expect(numbersOf(image.data)).toEqual([1, 2, 3]);
      }
      // 258 is the first string that the table adds: 1 then 2 add "1 2".
      const string = await decode(tiffHolding(lzwOf([CLEAR, 1, 2, 258, END]), 4, LZW));
      expect(numbersOf(string.data)).toEqual([1, 2, 1, 2]);
      // A code may be the one that its string adds: 258 after 1 is "1 1".
      const itself = await decode(tiffHolding(lzwOf([CLEAR, 1, 258, END]), 3, LZW));
      expect(numbersOf(itself.data)).toEqual([1, 1, 1]);
    });

    it("is refused when a strip gives fewer bytes than its rows take", async () => {
      for (const codes of [
        [CLEAR, 1, 2, END],
        [CLEAR, 1, 2],
      ]) {
        expect(await refusal(tiffHolding(lzwOf(codes), 3, LZW), "lzw.tif")).toBe(
          "'lzw.tif' is a TIFF cut short: its LZW strip at byte 8 gives 2 bytes, where it must " +
            "give 3: save it again",
        );
      }
    });

    it("gives the bytes that a strip must give, in the middle of a string too, and reads no code after them, as libtiff does", async () => {
      for (const { codes, numbers } of [
        { codes: [CLEAR, 1, 2, 3, 4, END], numbers: [1, 2, 3] },
        // 258 is "1 2": its first byte ends the strip.
        { codes: [CLEAR, 1, 2, 258, END], numbers: [1, 2, 1] },
        // 300 is not in the table, and 258 after a clear neither.
        { codes: [CLEAR, 1, 2, 3, 300, END], numbers: [1, 2, 3] },
        { codes: [CLEAR, 1, 2, 3, CLEAR, 258], numbers: [1, 2, 3] },
      ]) {
        const image = await decode(tiffHolding(lzwOf(codes), 3, LZW));
        expect(numbersOf(image.data)).toEqual(numbers);
      }
    });

    it("is refused when a strip does not start by clearing its table, as libtiff refuses it", async () => {
      expect(await refusal(tiffHolding(lzwOf([1, 2, 3, END]), 3, LZW), "lzw.tif")).toBe(
        "'lzw.tif' is a TIFF whose LZW strip at byte 8 cannot be decoded: it starts with the code " +
          "1, where it must clear its table: save it again",
      );
    });

    it("is refused when a strip uses a code not in its table, naming it", async () => {
      expect(await refusal(tiffHolding(lzwOf([CLEAR, 1, 300, END]), 3, LZW), "lzw.tif")).toBe(
        "'lzw.tif' is a TIFF whose LZW strip at byte 8 cannot be decoded: it uses the code 300, " +
          "not yet in its table: save it again",
      );
      expect(await refusal(tiffHolding(lzwOf([CLEAR, 258, END]), 3, LZW), "lzw.tif")).toBe(
        "'lzw.tif' is a TIFF whose LZW strip at byte 8 cannot be decoded: it uses the code 258 " +
          "after a clear: save it again",
      );
    });

    it("reads 4861 codes after a clear and the first byte, past its full table, then refuses one, as libtiff does", async () => {
      // Each code 1 gives the byte 1, and adds a string to the table.
      const ones = (count: number) => [CLEAR, ...new Array<number>(count).fill(1)];
      const image = await decode(tiffHolding(lzwOf(ones(4862)), 4862, LZW));
      expect(numbersOf(image.data).every((value) => value === 1)).toBe(true);
      expect(await refusal(tiffHolding(lzwOf([...ones(4863), END]), 4863, LZW), "lzw.tif")).toBe(
        "'lzw.tif' is a TIFF whose LZW strip at byte 8 cannot be decoded: it uses the code 1 past " +
          "its full table, which it must clear: save it again",
      );
    });

    it("is refused when a strip holds the LZW of the first TIFFs, naming it", async () => {
      expect(await refusal(tiffHolding([0, 1, 0, 0], 3, LZW), "old.tif")).toBe(
        "'old.tif' is a TIFF whose LZW strip at byte 8 cannot be decoded: it holds the LZW codes " +
          "of the first TIFFs, which the browser does not read: save it again with LZW or Deflate",
      );
    });

    it("is refused before its numbers are allocated when a strip cannot give them", async () => {
      // 4 bytes of codes give fewer than 4 × 4096 bytes.
      const codes = lzwOf([CLEAR, 1, END]);
      expect(codes).toHaveLength(4);
      expect(await refusal(tiffHolding(codes, 20000, LZW), "lzw.tif")).toBe(
        "'lzw.tif' is a TIFF cut short: its LZW strip at byte 8 holds 4 bytes, which cannot give " +
          "the 20000 bytes that it must give: save it again",
      );
    });
  });

  describe("with PackBits", () => {
    it("is decoded from runs of equal bytes and of bytes as they are, past headers of nothing", async () => {
      // 1 + 1 bytes as they are, then -2: 3 times the byte 7, then -128 twice, which stand for nothing.
      const image = await decode(tiffHolding([1, 1, 2, 254, 7, 128, 128], 5, PACKBITS));
      expect(numbersOf(image.data)).toEqual([1, 2, 7, 7, 7]);
    });

    it("is refused when a strip gives fewer bytes than its rows take", async () => {
      expect(await refusal(tiffHolding([1, 1, 2], 4, PACKBITS), "pb.tif")).toBe(
        "'pb.tif' is a TIFF cut short: its PackBits strip at byte 8 gives 2 bytes, where it must " +
          "give 4: save it again",
      );
      expect(await refusal(tiffHolding([3, 1, 2], 4, PACKBITS), "pb.tif")).toBe(
        "'pb.tif' is a TIFF cut short: its PackBits strip at byte 8 gives 0 bytes, where it must " +
          "give 4: save it again",
      );
    });

    it("gives the bytes that a strip must give, in the middle of a run too, and reads no header after them, as libtiff does", async () => {
      for (const { strip, numbers } of [
        // -2: 3 times the byte 7.
        { strip: [254, 7], numbers: [7, 7] },
        // 3 bytes as they are, of which the strip holds 2.
        { strip: [2, 1, 2], numbers: [1, 2] },
        // Then a byte as it is, or a header whose bytes are missing.
        { strip: [1, 1, 2, 0, 9], numbers: [1, 2] },
        { strip: [1, 1, 2, 5], numbers: [1, 2] },
      ]) {
        const image = await decode(tiffHolding(strip, 2, PACKBITS));
        expect(numbersOf(image.data)).toEqual(numbers);
      }
    });

    it("is refused before its numbers are allocated when a strip cannot give them", async () => {
      // 2 bytes give 128 at most.
      expect(await refusal(tiffHolding([129, 7], 129, PACKBITS), "pb.tif")).toBe(
        "'pb.tif' is a TIFF cut short: its PackBits strip at byte 8 holds 2 bytes, which cannot " +
          "give the 129 bytes that it must give: save it again",
      );
    });
  });
});

describe("the size of a TIFF", () => {
  it("is refused wider or taller than 32767 pixels, naming its size and the limit", async () => {
    const wide = tiffOfPixels("uint16", 1, 40000, { rowsPerStrip: 1 });
    expect(await refusal(wide, "wide.tif")).toBe(
      "'wide.tif' holds 40000 × 1 pixels, and the app shows an image of 32767 pixels at most on " +
        "each side: save it as smaller images",
    );
    const tall = withTags(tiffOfPixels("uint16", 1, 1, { rowsPerStrip: 1 }), {
      [IMAGE_LENGTH]: 40000,
    });
    expect(await refusal(tall, "tall.tif")).toBe(
      "'tall.tif' holds 1 × 40000 pixels, and the app shows an image of 32767 pixels at most on " +
        "each side: save it as smaller images",
    );
  });

  it("is refused over 268435456 pixels, naming its size and the limit", async () => {
    const large = withTags(tiffOfPixels("float32", 1, 1, { rowsPerStrip: 1 }), {
      [IMAGE_WIDTH]: 20000,
      [IMAGE_LENGTH]: 15000,
    });
    expect(await refusal(large, "large.tif")).toBe(
      "'large.tif' holds 20000 × 15000 pixels, and the app shows an image of 268435456 pixels at " +
        "most: save it as smaller images",
    );
  });
});
