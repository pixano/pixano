/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Value-image files for the tests, written here as numpy, libtiff and libpng lay them out: `.npy`
 * files of every type, TIFFs of every type in either byte order, in strips or in tiles, classic or
 * BigTIFF, stored as they are or compressed with Deflate (node's zlib) or PackBits, with or without
 * a predictor, and PNGs, interlaced or not.
 *
 * The numbers are written with `DataView`, and float16 ones from their bits, which this file finds
 * on its own, so that the tests do not read them back with the code that they test.
 */

import { readFileSync } from "node:fs";
import { crc32, deflateSync } from "node:zlib";

import { readExactNumber, type ValueRange } from "../exactNumbers";
import type { PixelValuesJson } from "../pixelValues";
import {
  bytesOf,
  kindOf,
  newPixelArray,
  wholeTypeLimits,
  type PixelArray,
  type PixelType,
  type ValueImage,
} from "../valueImage";
import { PNG_CHUNK_CRC_BYTES } from "../valueImageConstants";

/** The repository's root, from this folder. */
const REPOSITORY = new URL("../../../../../../../", import.meta.url);

/** The bytes of a file of the repository, such as `tests/assets/depth_images/000934.png`. */
export function repositoryFile(path: string): Uint8Array {
  return new Uint8Array(readFileSync(new URL(path, REPOSITORY)));
}

/** The text of a file of the repository. */
export function repositoryText(path: string): string {
  return readFileSync(new URL(path, REPOSITORY), "utf-8");
}

// ─── Numbers ────────────────────────────────────────────────────────────────────

/** The largest finite number of each floating-point type (`np.finfo(dtype).max`). */
export const FLOAT_MAX = {
  float16: 65504,
  float32: 3.4028234663852886e38,
  float64: Number.MAX_VALUE,
};

/** The bits of a float16 infinity, and of the quiet NaN that numpy writes. */
const FLOAT16_INFINITY_BITS = 0x7c00;
const FLOAT16_NAN_BITS = 0x7e00;

/**
 * The float16 of 16 bits, by the formula of IEEE 754 binary16, written here apart from `floatBits`
 * so that the tests check that module against something else.
 */
export function float16OfBits(bits: number): number {
  const sign = bits & 0x8000 ? -1 : 1;
  const exponent = (bits >> 10) & 0x1f;
  const fraction = bits & 0x3ff;
  if (exponent === 0x1f) return fraction ? NaN : sign * Infinity;
  if (exponent === 0) return sign * fraction * 2 ** -24;
  return sign * (1024 + fraction) * 2 ** (exponent - 25);
}

/**
 * The positive float16s and zero, in the order of their bits, which is the order of their values,
 * then 2^16 in the place of the infinity: IEEE 754 rounds past the largest float16 as if the next
 * one were 2^16, and gives an infinity where it would take that one.
 */
const FLOAT16_LADDER = Array.from({ length: FLOAT16_INFINITY_BITS + 1 }, (_, bits) =>
  bits === FLOAT16_INFINITY_BITS ? 2 ** 16 : float16OfBits(bits),
);

/** The bits of the float16 nearest to a number that is not negative, half to even, from the ladder. */
function nearestFloat16Bits(magnitude: number): number {
  if (magnitude >= 2 ** 16) return FLOAT16_INFINITY_BITS;
  // The last rung at or below the number.
  let low = 0;
  let high = FLOAT16_INFINITY_BITS;
  while (high - low > 1) {
    const middle = (low + high) >> 1;
    if (FLOAT16_LADDER[middle] <= magnitude) low = middle;
    else high = middle;
  }
  // Two float16s and their sum are exact in a 64-bit float, and so is half of it.
  const halfway = (FLOAT16_LADDER[low] + FLOAT16_LADDER[low + 1]) / 2;
  if (magnitude < halfway) return low;
  if (magnitude > halfway) return low + 1;
  return low % 2 === 0 ? low : low + 1;
}

/**
 * The bits of the float16 nearest to a number, as numpy casts a 64-bit float to `float16`. Node 23,
 * which the CI runs, has neither `DataView.prototype.setFloat16` nor `Math.f16round`.
 */
export function float16BitsOf(value: number): number {
  if (Number.isNaN(value)) return FLOAT16_NAN_BITS;
  const sign = value < 0 || Object.is(value, -0) ? 0x8000 : 0;
  return sign | nearestFloat16Bits(Math.abs(value));
}

/** The float16 nearest to a number, half to even, beyond 65504 an infinity (`Math.f16round`). */
export function f16round(value: number): number {
  return float16OfBits(float16BitsOf(value));
}

/** The numbers of an image, as an array that `toEqual` compares: `number`s, or `bigint`s for 64-bit whole types. */
export function numbersOf(data: PixelArray): Array<number | bigint> {
  return Array.from<number | bigint>(data);
}

/**
 * Pixels of a type, as the server's tests make them (`pixels_of`, tests/datasets/_value_image_files.py):
 * 0, 1, 2, … row by row, cast to the type as numpy casts them, the smallest number of the type first
 * and its largest last.
 */
export function pixelsOf(dtype: PixelType, height = 5, width = 7): PixelArray {
  const count = height * width;
  const pixels = newPixelArray(dtype, count);
  const writable = pixels as unknown as { [index: number]: number | bigint };
  const big = pixels instanceof BigInt64Array || pixels instanceof BigUint64Array;
  // A typed array keeps the low bits of a whole number, as numpy's cast does.
  for (let index = 0; index < count; index++) writable[index] = big ? BigInt(index) : index;
  if (kindOf(dtype) === "float") {
    const max = FLOAT_MAX[dtype as keyof typeof FLOAT_MAX];
    writable[0] = -max;
    writable[count - 1] = max;
  } else {
    const { min, max } = wholeTypeLimits(dtype);
    writable[0] = big ? min : Number(min);
    writable[count - 1] = big ? max : Number(max);
  }
  return pixels;
}

/** The bytes of numbers of a type, in a byte order, as a file holds them. */
export function numberBytes(
  numbers: ArrayLike<number | bigint>,
  dtype: PixelType,
  littleEndian: boolean,
): Uint8Array {
  const size = bytesOf(dtype);
  const bytes = new Uint8Array(numbers.length * size);
  const view = new DataView(bytes.buffer);
  for (let index = 0; index < numbers.length; index++) {
    const at = index * size;
    const value = numbers[index];
    switch (dtype) {
      case "int8":
        view.setInt8(at, Number(value));
        break;
      case "uint8":
        view.setUint8(at, Number(value));
        break;
      case "int16":
        view.setInt16(at, Number(value), littleEndian);
        break;
      case "uint16":
        view.setUint16(at, Number(value), littleEndian);
        break;
      case "int32":
        view.setInt32(at, Number(value), littleEndian);
        break;
      case "uint32":
        view.setUint32(at, Number(value), littleEndian);
        break;
      case "int64":
        view.setBigInt64(at, BigInt(value), littleEndian);
        break;
      case "uint64":
        view.setBigUint64(at, BigInt(value), littleEndian);
        break;
      case "float16":
        view.setUint16(at, float16BitsOf(Number(value)), littleEndian);
        break;
      case "float32":
        view.setFloat32(at, Number(value), littleEndian);
        break;
      case "float64":
        view.setFloat64(at, Number(value), littleEndian);
        break;
    }
  }
  return bytes;
}

/** numpy's description of a type in a byte order, as `<u2` or `>f8`; `|` for one byte. */
export function descrOf(dtype: PixelType, littleEndian: boolean): string {
  const letter = { int: "i", uint: "u", float: "f" }[kindOf(dtype)];
  const order = bytesOf(dtype) === 1 ? "|" : littleEndian ? "<" : ">";
  return `${order}${letter}${bytesOf(dtype)}`;
}

// ─── .npy ───────────────────────────────────────────────────────────────────────

const NPY_ALIGNMENT = 64;
const NPY_START = [0x93, 0x4e, 0x55, 0x4d, 0x50, 0x59];

/**
 * A `.npy` as numpy writes it: its magic, its version, the length of its header, its header padded
 * with spaces to a multiple of 64 bytes and ended by a newline, then `data`.
 *
 * @param header - The text of its header, such as `{'descr': '<u2', 'fortran_order': False, 'shape': (2, 3), }`.
 * @param data - The bytes after the header.
 * @param version - "1.0", "2.0" or "3.0" (UTF-8), or any other, written as it is.
 */
export function npyBytes(
  header: string,
  data: Uint8Array = new Uint8Array(),
  version = "1.0",
): Uint8Array {
  const [major, minor] = version.split(".").map(Number);
  const lengthBytes = major === 1 ? 2 : 4;
  const start = NPY_START.length + 2 + lengthBytes;
  const encoded = new TextEncoder().encode(header);
  const padding = (NPY_ALIGNMENT - ((start + encoded.length + 1) % NPY_ALIGNMENT)) % NPY_ALIGNMENT;
  const headerBytes = new Uint8Array(encoded.length + padding + 1);
  headerBytes.set(encoded);
  headerBytes.fill(0x20, encoded.length);
  headerBytes[headerBytes.length - 1] = 0x0a;
  const bytes = new Uint8Array(start + headerBytes.length + data.length);
  bytes.set([...NPY_START, major, minor]);
  const view = new DataView(bytes.buffer);
  if (lengthBytes === 2) view.setUint16(NPY_START.length + 2, headerBytes.length, true);
  else view.setUint32(NPY_START.length + 2, headerBytes.length, true);
  bytes.set(headerBytes, start);
  bytes.set(data, start + headerBytes.length);
  return bytes;
}

/** The header of a `.npy` as numpy writes it. */
export function npyHeader(descr: string, shape: string, fortranOrder = false): string {
  return `{'descr': '${descr}', 'fortran_order': ${fortranOrder ? "True" : "False"}, 'shape': ${shape}, }`;
}

/** A shape as Python writes a tuple. */
export function pythonShape(shape: readonly number[]): string {
  return `(${shape.join(", ")}${shape.length === 1 ? "," : ""})`;
}

/**
 * A `.npy` of an image of `rows × columns` numbers given row by row, in an array of `shape` (rows
 * and columns by default), in C or in Fortran order, in a byte order.
 */
export function npyOf(
  numbers: ArrayLike<number | bigint>,
  dtype: PixelType,
  rows: number,
  columns: number,
  options: {
    readonly littleEndian?: boolean;
    readonly fortranOrder?: boolean;
    readonly shape?: readonly number[];
    readonly version?: string;
  } = {},
): Uint8Array {
  const {
    littleEndian = true,
    fortranOrder = false,
    shape = [rows, columns],
    version = "1.0",
  } = options;
  const ordered: Array<number | bigint> = [];
  if (fortranOrder) {
    for (let column = 0; column < columns; column++) {
      for (let row = 0; row < rows; row++) ordered.push(numbers[row * columns + column]);
    }
  } else {
    for (let index = 0; index < rows * columns; index++) ordered.push(numbers[index]);
  }
  const header = npyHeader(descrOf(dtype, littleEndian), pythonShape(shape), fortranOrder);
  return npyBytes(header, numberBytes(ordered, dtype, littleEndian), version);
}

// ─── TIFF ───────────────────────────────────────────────────────────────────────

const TAG = {
  imageWidth: 256,
  imageLength: 257,
  bitsPerSample: 258,
  compression: 259,
  photometric: 262,
  stripOffsets: 273,
  samplesPerPixel: 277,
  rowsPerStrip: 278,
  stripByteCounts: 279,
  predictor: 317,
  tileWidth: 322,
  tileLength: 323,
  tileOffsets: 324,
  tileByteCounts: 325,
  sampleFormat: 339,
};
const SHORT = 3;
const LONG = 4;
const LONG8 = 16;
const FIELD_BYTES: Record<number, number> = { [SHORT]: 2, [LONG]: 4, [LONG8]: 8 };
const DEFLATE = 8;
const PACKBITS = 32773;
const OLD_DEFLATE = 32946;
const HORIZONTAL_PREDICTOR = 2;
const FLOATING_POINT_PREDICTOR = 3;
/** The longest run of PackBits, of equal bytes or of bytes copied as they are. */
const PACKBITS_MAX_RUN = 128;
/** The bytes that follow the data of a strip or a tile, with `padding`. */
const PADDING_BYTE = 0xee;
const SAMPLE_FORMATS = { uint: 1, int: 2, float: 3 };

/** How a TIFF is written. */
export interface TiffOptions {
  /** Its byte order: low byte first ("II") by default. */
  readonly littleEndian?: boolean;
  /** Whether it is a BigTIFF. */
  readonly bigTiff?: boolean;
  /** The size of its tiles; strips when omitted. */
  readonly tiles?: { readonly width: number; readonly length: number };
  /** The rows of each strip: 2 by default. */
  readonly rowsPerStrip?: number;
  /**
   * Its compression: 1 (none, the default), 8 or 32946 (Deflate, written here), 32773 (PackBits,
   * written here), or any other, written in its tag over numbers stored as they are.
   */
  readonly compression?: number;
  /**
   * Its predictor: 2 (horizontal differencing) and 3 (the floating-point predictor) are applied
   * here; any other is only written.
   */
  readonly predictor?: number;
  /** Write the predictor in its tag only, over numbers stored as they are. */
  readonly predictorTagOnly?: boolean;
  /** Its photometric interpretation: 1 (0 is black) by default. */
  readonly photometric?: number;
  /** The numbers of each pixel: 1 by default. */
  readonly samplesPerPixel?: number;
  /** BitsPerSample and SampleFormat, by default those of the type, one per sample. */
  readonly bitsPerSample?: readonly number[];
  readonly sampleFormat?: readonly number[] | null;
  /** Leave out the tag of the byte counts of the strips or the tiles. */
  readonly withoutByteCounts?: boolean;
  /**
   * Bytes of 0xee that follow the data of each strip or tile in the file, which its byte count
   * counts: none by default.
   */
  readonly padding?: number;
  /**
   * The data of the last strip or tile at the end of the file, after the tags, rather than with
   * the others: its byte count says `pastEnd` bytes more than its data (0 by default), and the
   * file ends `cut` bytes before the end of its data (0 by default).
   */
  readonly lastAtEnd?: { readonly pastEnd?: number; readonly cut?: number };
}

/** Each row's words less the word before them, as libtiff writes them with the predictor 2. */
function differenced(
  chunk: Uint8Array,
  itemBytes: number,
  rowItems: number,
  samples: number,
  littleEndian: boolean,
): Uint8Array {
  const result = chunk.slice();
  const view = new DataView(result.buffer);
  const rowBytes = rowItems * itemBytes;
  for (let rowStart = 0; rowStart + rowBytes <= result.length; rowStart += rowBytes) {
    for (let item = rowItems - 1; item >= samples; item--) {
      const at = rowStart + item * itemBytes;
      const before = at - samples * itemBytes;
      if (itemBytes === 1) view.setUint8(at, (view.getUint8(at) - view.getUint8(before)) & 0xff);
      else if (itemBytes === 2)
        view.setUint16(
          at,
          (view.getUint16(at, littleEndian) - view.getUint16(before, littleEndian)) & 0xffff,
          littleEndian,
        );
      else if (itemBytes === 4)
        view.setUint32(
          at,
          (view.getUint32(at, littleEndian) - view.getUint32(before, littleEndian)) >>> 0,
          littleEndian,
        );
      else
        view.setBigUint64(
          at,
          BigInt.asUintN(
            64,
            view.getBigUint64(at, littleEndian) - view.getBigUint64(before, littleEndian),
          ),
          littleEndian,
        );
    }
  }
  return result;
}

/**
 * Each row as libtiff writes it with the floating-point predictor (`fpDiff`): the most significant
 * byte of each of its numbers, then the next byte of each, and so on, each byte less the one before.
 */
function floatingPointPredicted(
  chunk: Uint8Array,
  itemBytes: number,
  rowItems: number,
  littleEndian: boolean,
): Uint8Array {
  const result = new Uint8Array(chunk.length);
  const rowBytes = rowItems * itemBytes;
  for (let rowStart = 0; rowStart + rowBytes <= result.length; rowStart += rowBytes) {
    for (let item = 0; item < rowItems; item++) {
      for (let plane = 0; plane < itemBytes; plane++) {
        const byte = littleEndian ? itemBytes - 1 - plane : plane;
        result[rowStart + plane * rowItems + item] = chunk[rowStart + item * itemBytes + byte];
      }
    }
    for (let at = rowStart + rowBytes - 1; at > rowStart; at--) {
      result[at] = (result[at] - result[at - 1]) & 0xff;
    }
  }
  return result;
}

/** Bytes compressed with PackBits: runs of equal bytes, and runs of bytes copied as they are. */
export function packBits(bytes: Uint8Array): Uint8Array {
  const packed: number[] = [];
  let at = 0;
  while (at < bytes.length) {
    let run = 1;
    while (at + run < bytes.length && run < PACKBITS_MAX_RUN && bytes[at + run] === bytes[at])
      run++;
    if (run > 1) {
      // The header 1 - run, as a signed byte.
      packed.push((1 - run) & 0xff, bytes[at]);
      at += run;
      continue;
    }
    const start = at;
    do at++;
    while (
      at < bytes.length &&
      at - start < PACKBITS_MAX_RUN &&
      !(at + 1 < bytes.length && bytes[at + 1] === bytes[at])
    );
    packed.push(at - start - 1, ...bytes.subarray(start, at));
  }
  return new Uint8Array(packed);
}

/**
 * A TIFF of one image of `width × height` pixels, whose numbers of type `dtype` are given row by row,
 * the samples of each pixel side by side.
 */
export function tiffOf(
  numbers: ArrayLike<number | bigint>,
  dtype: PixelType,
  width: number,
  height: number,
  options: TiffOptions = {},
): Uint8Array {
  const {
    littleEndian = true,
    bigTiff = false,
    tiles,
    rowsPerStrip = 2,
    compression = 1,
    predictor = 1,
    predictorTagOnly = false,
    photometric = 1,
    samplesPerPixel = 1,
    withoutByteCounts = false,
    padding = 0,
    lastAtEnd,
  } = options;
  const itemBytes = bytesOf(dtype);
  const bits =
    options.bitsPerSample ?? Array.from({ length: samplesPerPixel }, () => itemBytes * 8);
  const formats =
    options.sampleFormat === undefined
      ? Array.from({ length: samplesPerPixel }, () => SAMPLE_FORMATS[kindOf(dtype)])
      : options.sampleFormat;
  const pixelBytes = numberBytes(numbers, dtype, littleEndian);
  const pixelSize = itemBytes * samplesPerPixel;

  // The strips or the tiles, each one as the file stores it.
  const raw: Array<{ bytes: Uint8Array; rowItems: number }> = [];
  if (tiles) {
    const across = Math.ceil(width / tiles.width);
    const down = Math.ceil(height / tiles.length);
    for (let tile = 0; tile < across * down; tile++) {
      const top = Math.floor(tile / across) * tiles.length;
      const left = (tile % across) * tiles.width;
      const bytes = new Uint8Array(tiles.width * tiles.length * pixelSize);
      for (let row = 0; row < tiles.length && top + row < height; row++) {
        const columns = Math.min(tiles.width, width - left);
        const from = ((top + row) * width + left) * pixelSize;
        bytes.set(
          pixelBytes.subarray(from, from + columns * pixelSize),
          row * tiles.width * pixelSize,
        );
      }
      raw.push({ bytes, rowItems: tiles.width * samplesPerPixel });
    }
  } else {
    for (let top = 0; top < height; top += rowsPerStrip) {
      const rows = Math.min(rowsPerStrip, height - top);
      raw.push({
        bytes: pixelBytes.subarray(top * width * pixelSize, (top + rows) * width * pixelSize),
        rowItems: width * samplesPerPixel,
      });
    }
  }
  const encoded = raw.map(({ bytes, rowItems }) => {
    let predicted = bytes;
    if (predictor === HORIZONTAL_PREDICTOR && !predictorTagOnly)
      predicted = differenced(bytes, itemBytes, rowItems, samplesPerPixel, littleEndian);
    if (predictor === FLOATING_POINT_PREDICTOR && !predictorTagOnly)
      predicted = floatingPointPredicted(bytes, itemBytes, rowItems, littleEndian);
    if (compression === PACKBITS) return packBits(predicted);
    return compression === DEFLATE || compression === OLD_DEFLATE
      ? new Uint8Array(deflateSync(predicted))
      : predicted;
  });
  const chunks = encoded.map((chunk) =>
    joinedBytes([chunk, new Uint8Array(padding).fill(PADDING_BYTE)]),
  );
  const counts = chunks.map((chunk) => chunk.length);
  // The last strip or tile goes after the tags when it lies at the end of the file.
  const before = lastAtEnd === undefined ? chunks : chunks.slice(0, -1);
  if (lastAtEnd !== undefined) counts[counts.length - 1] += lastAtEnd.pastEnd ?? 0;

  const headerBytes = bigTiff ? 16 : 8;
  const offsets: number[] = [];
  let cursor = headerBytes;
  for (const chunk of before) {
    offsets.push(cursor);
    cursor += chunk.length;
  }
  if (lastAtEnd !== undefined) offsets.push(0);
  cursor += cursor % 2;
  const offsetType = bigTiff ? LONG8 : LONG;
  const entries: Array<[number, number, readonly number[]]> = [
    [TAG.imageWidth, LONG, [width]],
    [TAG.imageLength, LONG, [height]],
    [TAG.bitsPerSample, SHORT, bits],
    [TAG.compression, SHORT, [compression]],
    [TAG.photometric, SHORT, [photometric]],
    [TAG.samplesPerPixel, SHORT, [samplesPerPixel]],
  ];
  if (tiles) {
    entries.push([TAG.tileWidth, LONG, [tiles.width]], [TAG.tileLength, LONG, [tiles.length]]);
    entries.push([TAG.tileOffsets, offsetType, offsets]);
    if (!withoutByteCounts) entries.push([TAG.tileByteCounts, offsetType, counts]);
  } else {
    entries.push([TAG.stripOffsets, offsetType, offsets], [TAG.rowsPerStrip, LONG, [rowsPerStrip]]);
    if (!withoutByteCounts) entries.push([TAG.stripByteCounts, offsetType, counts]);
  }
  if (predictor !== 1) entries.push([TAG.predictor, SHORT, [predictor]]);
  if (formats !== null) entries.push([TAG.sampleFormat, SHORT, formats]);
  entries.sort((a, b) => a[0] - b[0]);

  const countBytes = bigTiff ? 8 : 2;
  const entryBytes = bigTiff ? 20 : 12;
  const inlineBytes = bigTiff ? 8 : 4;
  const ifdOffset = cursor;
  let external = ifdOffset + countBytes + entries.length * entryBytes + inlineBytes;
  const placed = entries.map(([tag, type, values]) => {
    const size = values.length * FIELD_BYTES[type];
    if (size <= inlineBytes) return { tag, type, values, at: -1 };
    const at = external;
    external += size + (size % 2);
    return { tag, type, values, at };
  });
  const last = chunks[chunks.length - 1];
  const held =
    lastAtEnd === undefined ? null : last.subarray(0, last.length - (lastAtEnd.cut ?? 0));
  if (held !== null) offsets[offsets.length - 1] = external;
  const bytes = new Uint8Array(external + (held?.length ?? 0));
  const view = new DataView(bytes.buffer);
  view.setUint16(0, littleEndian ? 0x4949 : 0x4d4d);
  view.setUint16(2, bigTiff ? 43 : 42, littleEndian);
  if (bigTiff) {
    view.setUint16(4, 8, littleEndian);
    view.setUint16(6, 0, littleEndian);
    view.setBigUint64(8, BigInt(ifdOffset), littleEndian);
  } else {
    view.setUint32(4, ifdOffset, littleEndian);
  }
  before.forEach((chunk, index) => bytes.set(chunk, offsets[index]));
  if (held !== null) bytes.set(held, external);
  const writeValue = (at: number, type: number, value: number) => {
    if (type === SHORT) view.setUint16(at, value, littleEndian);
    else if (type === LONG) view.setUint32(at, value, littleEndian);
    else view.setBigUint64(at, BigInt(value), littleEndian);
  };
  if (bigTiff) view.setBigUint64(ifdOffset, BigInt(entries.length), littleEndian);
  else view.setUint16(ifdOffset, entries.length, littleEndian);
  placed.forEach(({ tag, type, values, at }, index) => {
    const entry = ifdOffset + countBytes + index * entryBytes;
    view.setUint16(entry, tag, littleEndian);
    view.setUint16(entry + 2, type, littleEndian);
    if (bigTiff) view.setBigUint64(entry + 4, BigInt(values.length), littleEndian);
    else view.setUint32(entry + 4, values.length, littleEndian);
    const field = entry + entryBytes - inlineBytes;
    const start = at < 0 ? field : at;
    if (at >= 0) writeValue(field, bigTiff ? LONG8 : LONG, at);
    values.forEach((value, position) =>
      writeValue(start + position * FIELD_BYTES[type], type, value),
    );
  });
  return bytes;
}

// ─── PNG ────────────────────────────────────────────────────────────────────────

const PNG_SIGNATURE = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
const PNG_CHANNELS: Record<number, number> = { 0: 1, 2: 3, 3: 1, 4: 2, 6: 4 };

/** The passes of Adam7, as the PNG specification orders them: first column and row, then steps. */
const ADAM7_PASSES = [
  [0, 0, 8, 8],
  [4, 0, 8, 8],
  [0, 4, 4, 8],
  [2, 0, 4, 4],
  [0, 2, 2, 4],
  [1, 0, 2, 2],
  [0, 1, 1, 2],
] as const;

function pngChunk(type: string, data: Uint8Array): Uint8Array {
  const chunk = new Uint8Array(12 + data.length);
  const view = new DataView(chunk.buffer);
  view.setUint32(0, data.length);
  for (let index = 0; index < 4; index++) chunk[4 + index] = type.charCodeAt(index);
  chunk.set(data, 8);
  view.setUint32(8 + data.length, crc32(chunk.subarray(4, 8 + data.length)));
  return chunk;
}

/** The bytes of parts, one after the other. */
function joinedBytes(parts: readonly Uint8Array[]): Uint8Array {
  const bytes = new Uint8Array(parts.reduce((total, part) => total + part.length, 0));
  let at = 0;
  for (const part of parts) {
    bytes.set(part, at);
    at += part.length;
  }
  return bytes;
}

/**
 * A PNG of `width × height` pixels of 8 or 16 bits, whose numbers are given row by row, the
 * channels of each pixel side by side, each row stored without a filter: row by row, or in the
 * seven passes of Adam7 when it is interlaced.
 */
export function pngOf(
  numbers: ArrayLike<number>,
  width: number,
  height: number,
  options: {
    readonly bitDepth?: 8 | 16;
    readonly colorType?: number;
    readonly interlaced?: boolean;
    /** The IDAT chunks among which its data is split, in pieces of one size: 1 by default. */
    readonly idatChunks?: number;
    /** The data of each of its IDAT chunks, from its image data, rather than `idatChunks` pieces. */
    readonly idats?: (data: Uint8Array) => readonly Uint8Array[];
    /**
     * The bytes that its last IDAT chunk says that it holds past the end of the file, which then
     * ends with the data of that chunk, without its CRC and the IEND chunk: none by default.
     */
    readonly pastEnd?: number;
    /** The size that its IHDR chunk says, the size of its pixels by default. */
    readonly header?: { readonly width: number; readonly height: number };
    /** The bytes that its image data inflates to, the filtered rows of its pixels by default. */
    readonly filtered?: Uint8Array;
    /** Its image data from the zlib stream that holds these bytes, the stream itself by default. */
    readonly ending?: (stream: Uint8Array) => Uint8Array;
    /**
     * The data of its IHDR chunk from the 13 bytes of its fields, these by default: its CRC is
     * that of the data given.
     */
    readonly ihdr?: (fields: Uint8Array) => Uint8Array;
  } = {},
): Uint8Array {
  const { bitDepth = 16, colorType = 0, interlaced = false, idatChunks = 1 } = options;
  const channels = PNG_CHANNELS[colorType];
  const itemBytes = bitDepth / 8;
  const pixelBytes = channels * itemBytes;
  const passes = interlaced ? ADAM7_PASSES : ([[0, 0, 1, 1]] as const);
  const rows: Uint8Array[] = [];
  for (const [left, top, across, down] of passes) {
    const columns = width > left ? Math.ceil((width - left) / across) : 0;
    if (columns === 0) continue;
    for (let row = top; row < height; row += down) {
      // The filter byte, 0, then the pixels of the pass in this row.
      const bytes = new Uint8Array(1 + columns * pixelBytes);
      const view = new DataView(bytes.buffer);
      for (let index = 0; index < columns; index++) {
        for (let channel = 0; channel < channels; channel++) {
          const at = 1 + index * pixelBytes + channel * itemBytes;
          const value = numbers[(row * width + left + index * across) * channels + channel];
          if (itemBytes === 1) view.setUint8(at, value);
          else view.setUint16(at, value);
        }
      }
      rows.push(bytes);
    }
  }
  const stream = new Uint8Array(deflateSync(options.filtered ?? joinedBytes(rows)));
  const data = options.ending?.(stream) ?? stream;
  const header = new Uint8Array(13);
  const headerView = new DataView(header.buffer);
  headerView.setUint32(0, options.header?.width ?? width);
  headerView.setUint32(4, options.header?.height ?? height);
  header.set([bitDepth, colorType, 0, 0, interlaced ? 1 : 0], 8);
  const pieceBytes = Math.ceil(data.length / idatChunks);
  const pieces =
    options.idats?.(data) ??
    Array.from({ length: idatChunks }, (_, piece) =>
      data.subarray(piece * pieceBytes, (piece + 1) * pieceBytes),
    );
  const chunks = pieces.map((piece) => pngChunk("IDAT", piece));
  const head = [new Uint8Array(PNG_SIGNATURE), pngChunk("IHDR", options.ihdr?.(header) ?? header)];
  if (options.pastEnd === undefined) {
    return joinedBytes([...head, ...chunks, pngChunk("IEND", new Uint8Array())]);
  }
  // The last chunk without its CRC, and with its length grown by `pastEnd`.
  const last = chunks[chunks.length - 1].slice(0, -PNG_CHUNK_CRC_BYTES);
  new DataView(last.buffer).setUint32(0, pieces[pieces.length - 1].length + options.pastEnd);
  return joinedBytes([...head, ...chunks.slice(0, -1), last]);
}

// ─── Allocations ────────────────────────────────────────────────────────────────

/** The constructors of buffers and typed arrays whose allocations `largestAllocation` records. */
const ALLOCATING = [
  "ArrayBuffer",
  "Uint8Array",
  "Uint8ClampedArray",
  "Int8Array",
  "Uint16Array",
  "Int16Array",
  "Uint32Array",
  "Int32Array",
  "Float32Array",
  "Float64Array",
  "BigInt64Array",
  "BigUint64Array",
] as const;

/** The largest allocation that `largestAllocation` lets through: 64 MiB. */
const ALLOCATION_LIMIT = 2 ** 26;

/**
 * The bytes of the largest buffer or typed array that `run` allocates by its length. One larger than
 * 64 MiB throws a RangeError instead, so that a test never takes the memory that it checks.
 */
export async function largestAllocation(run: () => Promise<void>): Promise<number> {
  const globals = globalThis as unknown as Record<string, unknown>;
  const originals = new Map<string, unknown>();
  let largest = 0;
  for (const name of ALLOCATING) {
    const original = globals[name] as {
      new (...args: unknown[]): object;
      BYTES_PER_ELEMENT?: number;
    };
    originals.set(name, original);
    const elementBytes = original.BYTES_PER_ELEMENT ?? 1;
    globals[name] = new Proxy(original, {
      construct(target, args, newTarget) {
        if (typeof args[0] === "number") {
          const bytes = args[0] * elementBytes;
          largest = Math.max(largest, bytes);
          if (bytes > ALLOCATION_LIMIT) throw new RangeError(`an allocation of ${bytes} bytes`);
        }
        return Reflect.construct(target, args, newTarget) as object;
      },
    });
  }
  try {
    await run();
  } finally {
    for (const [name, original] of originals) globals[name] = original;
  }
  return largest;
}

// ─── The tables of the specs ────────────────────────────────────────────────────

/** A case of `tests/assets/value_images/automatic_ranges.json` or `gray_levels.json`. */
export interface TableCase {
  readonly name: string;
  readonly about: string;
  readonly dtype: PixelType;
  readonly pixel_values: PixelValuesJson | null;
  readonly range: readonly [number | string, number | string];
  readonly pixels: ReadonlyArray<ReadonlyArray<number | string>>;
  readonly grays?: ReadonlyArray<ReadonlyArray<number>>;
}

/** The cases of a table of `tests/assets/value_images/`. */
export function tableCases(name: string): TableCase[] {
  return (JSON.parse(repositoryText(`tests/assets/value_images/${name}`)) as { cases: TableCase[] })
    .cases;
}

const NON_FINITE: Record<string, number> = { NaN: NaN, Infinity: Infinity, "-Infinity": -Infinity };

/**
 * The number that a pixel of a table holds, as the table's `numbers` say: NaN and the infinities
 * as strings, a whole number beyond ±(2^53 − 1) as the string of its digits, and a float16 or a
 * float32 as the number of that type nearest to the one written.
 */
export function tableNumber(written: number | string, dtype: PixelType): number | bigint {
  if (typeof written === "string" && Object.hasOwn(NON_FINITE, written)) return NON_FINITE[written];
  const exact = readExactNumber(written);
  if (dtype === "int64" || dtype === "uint64") return BigInt(exact);
  const value = Number(exact);
  if (dtype === "float32") return Math.fround(value);
  if (dtype === "float16") return f16round(value);
  return value;
}

/** The range of a case, its numbers exact. */
export function tableRange(range: TableCase["range"]): ValueRange {
  return { min: readExactNumber(range[0]), max: readExactNumber(range[1]) };
}

/** The pixels of a case, as a value image of their type. */
export function tableImage(tableCase: TableCase): ValueImage {
  const height = tableCase.pixels.length;
  const width = tableCase.pixels[0].length;
  const data = newPixelArray(tableCase.dtype, width * height);
  const writable = data as unknown as { [index: number]: number | bigint };
  tableCase.pixels.flat().forEach((written, index) => {
    writable[index] = tableNumber(written, tableCase.dtype);
  });
  return { format: "NPY", dtype: tableCase.dtype, width, height, data };
}
