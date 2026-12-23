/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The TIFF files of value images. Every reader of value images reads their tags, their strips and
 * their tiles as the browser reads them here, the server (`_tiff_tags`, `_tiff_header`,
 * `src/pixano/datasets/value_images.py`) and the model server included, and decodes their
 * compressed data as libtiff does.
 *
 * The type, the size and the channels of a TIFF come from the tags of its first image, in either
 * byte order, classic or BigTIFF. Its numbers come from its strips or its tiles, in every type of
 * DATA-62, in the order that they store them, whatever its Orientation tag says, and as they are,
 * whatever its PhotometricInterpretation says: a palette alone makes it an ordinary image, whose
 * numbers stand for colors.
 *
 * Each strip or tile holds the bytes that its byte count gives, cut at the end of the file, and is
 * refused only if they do not give the bytes that its rows need: a strip, its rows of the image; a
 * tile, the whole tile. Strips and tiles alike, compressed or not. Stored without compression,
 * these bytes are its numbers, read as they are, whatever its Predictor tag says, as libtiff reads
 * them. Compressed with LZW, Deflate or PackBits, each strip or tile is decoded here, with no
 * library, its bits reversed first when its FillOrder says so, then its predictor undone:
 * horizontal differencing, or the floating-point predictor of floating-point numbers, after LZW
 * and Deflate only, as libtiff does. Every strip or tile must be able to give its numbers before
 * anything is allocated for them. As libtiff, each decoder stops once it has the bytes of its
 * strip or tile and leaves the data after them. Data that gives fewer is refused, and so is
 * Deflate data whose Adler-32, after the data that gives them, is not theirs, as zlib refuses it
 * inside libtiff, and every reader of value images with it, whatever the library under it does
 * (`compressedData.ts`). Any other compression is refused with a message that names the file and
 * the compression. Each refusal names the file, says why, and says how to save it.
 */

import { checkExpansion, inflate, type CompressedPart, type Decoder } from "./compressedData";
import { readNumbers } from "./pixelBytes";
import {
  decodeLzw,
  reversedBits,
  undoFloatingPointPredictor,
  undoHorizontalDifferencing,
  unpackBits,
} from "./tiffCompression";
import {
  bytesOf,
  isPixelType,
  kindOf,
  ValueImageError,
  type PixelType,
  type ValueImage,
} from "./valueImage";
import {
  MAX_DEFLATE_EXPANSION,
  MAX_LZW_EXPANSION,
  MAX_PACKBITS_EXPANSION,
  TIFF_BIG_ENDIAN,
  TIFF_BIG_ENTRY_BYTES,
  TIFF_BIG_IFD_POINTER,
  TIFF_BIG_INLINE_BYTES,
  TIFF_BIG_MAGIC,
  TIFF_BLACK_IS_ZERO,
  TIFF_CLASSIC_COUNT_BYTES,
  TIFF_CLASSIC_ENTRY_BYTES,
  TIFF_CLASSIC_IFD_POINTER,
  TIFF_CLASSIC_INLINE_BYTES,
  TIFF_CLASSIC_MAGIC,
  TIFF_COMPRESSION_NAMES,
  TIFF_DEFLATE,
  TIFF_ENTRY_COUNT_OFFSET,
  TIFF_ENTRY_TYPE_OFFSET,
  TIFF_FIELD_BYTES,
  TIFF_FLOATING_POINT_PREDICTOR,
  TIFF_HORIZONTAL_PREDICTOR,
  TIFF_LITTLE_ENDIAN,
  TIFF_LZW,
  TIFF_MAX_ENTRIES,
  TIFF_NO_COMPRESSION,
  TIFF_NO_PREDICTOR,
  TIFF_OLD_DEFLATE,
  TIFF_PACKBITS,
  TIFF_PALETTE,
  TIFF_REVERSED_FILL_ORDER,
  TIFF_SAMPLE_KINDS,
  TIFF_SIGNED_FIELDS,
  TIFF_TAG,
  TIFF_UNSIGNED_FORMAT,
} from "./valueImageConstants";
import { checkShownSize } from "./valueImageSize";

/** The tags of the first image of a TIFF that hold whole numbers, and the order of its bytes. */
export interface TiffFile {
  readonly littleEndian: boolean;
  readonly tags: ReadonlyMap<number, readonly number[]>;
}

/** What the tags of the first image of a TIFF say of it, without its pixels. */
export interface TiffHeader {
  readonly width: number;
  readonly height: number;
  /** How many numbers each pixel holds. */
  readonly channels: number;
  /**
   * The type of these numbers, or null when numpy has no type for them: a palette, numbers of
   * fewer than 8 bits or of a size that differs from channel to channel.
   */
  readonly dtype: PixelType | null;
}

const TIFF_SIGNATURE_BYTES = 4;
const WANTED_TAGS: ReadonlySet<number> = new Set(Object.values(TIFF_TAG));

/** Whether bytes start as a TIFF does, classic or BigTIFF, in either byte order. */
export function isTiff(bytes: Uint8Array): boolean {
  if (bytes.length < TIFF_SIGNATURE_BYTES) return false;
  const view = new DataView(bytes.buffer, bytes.byteOffset, TIFF_SIGNATURE_BYTES);
  const order = view.getUint16(0);
  if (order !== TIFF_LITTLE_ENDIAN && order !== TIFF_BIG_ENDIAN) return false;
  const magic = view.getUint16(2, order === TIFF_LITTLE_ENDIAN);
  return magic === TIFF_CLASSIC_MAGIC || magic === TIFF_BIG_MAGIC;
}

/** A TIFF whose tags cannot be read: a writer of TIFFs writes them whole again. */
function unreadable(name: string, why: string): ValueImageError {
  return new ValueImageError(`'${name}' cannot be read as an image: ${why}: save it again`);
}

/** Read one value of a tag of a field type of whole numbers, as a number. */
function fieldValue(view: DataView, at: number, fieldType: number, littleEndian: boolean): number {
  const bytes = TIFF_FIELD_BYTES[fieldType];
  const signed = TIFF_SIGNED_FIELDS.includes(fieldType);
  switch (bytes) {
    case 1:
      return signed ? view.getInt8(at) : view.getUint8(at);
    case 2:
      return signed ? view.getInt16(at, littleEndian) : view.getUint16(at, littleEndian);
    case 4:
      return signed ? view.getInt32(at, littleEndian) : view.getUint32(at, littleEndian);
    default:
      return Number(
        signed ? view.getBigInt64(at, littleEndian) : view.getBigUint64(at, littleEndian),
      );
  }
}

/**
 * Read the tags of the first image of a TIFF that hold whole numbers, in either byte order,
 * classic or BigTIFF (`_tiff_tags`). A tag of no value counts as a missing tag. A tag that the
 * image names twice or more is read by its first entry, whatever it holds, and its other entries
 * are left unread, as libtiff and the server read it (`_tiff_entries`).
 *
 * @throws ValueImageError for a TIFF whose first image or one of whose tags lies past its end, or
 *   whose first image holds no tag or more than 4096.
 */
export function readTiffFile(bytes: Uint8Array, name: string): TiffFile {
  if (!isTiff(bytes)) throw unreadable(name, "it does not start as a TIFF");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const littleEndian = view.getUint16(0) === TIFF_LITTLE_ENDIAN;
  const big = view.getUint16(2, littleEndian) === TIFF_BIG_MAGIC;
  const countBytes = big ? TIFF_BIG_INLINE_BYTES : TIFF_CLASSIC_COUNT_BYTES;
  const entryBytes = big ? TIFF_BIG_ENTRY_BYTES : TIFF_CLASSIC_ENTRY_BYTES;
  const inlineBytes = big ? TIFF_BIG_INLINE_BYTES : TIFF_CLASSIC_INLINE_BYTES;
  const pointerAt = big ? TIFF_BIG_IFD_POINTER : TIFF_CLASSIC_IFD_POINTER;
  if (bytes.length < pointerAt + inlineBytes) throw unreadable(name, "its header is cut short");
  const pointer = (at: number): number =>
    big ? Number(view.getBigUint64(at, littleEndian)) : view.getUint32(at, littleEndian);

  const ifdOffset = pointer(pointerAt);
  if (ifdOffset + countBytes > bytes.length)
    throw unreadable(name, "its first image lies past its end");
  const entries = big
    ? Number(view.getBigUint64(ifdOffset, littleEndian))
    : view.getUint16(ifdOffset, littleEndian);
  if (!(entries > 0 && entries <= TIFF_MAX_ENTRIES)) {
    throw new ValueImageError(
      `'${name}' is a TIFF whose first image has ${entries} tags: save it again`,
    );
  }
  const tableStart = ifdOffset + countBytes;
  // A table cut short gives the entries that it holds, as the server reads it.
  const held = Math.min(entries, Math.floor((bytes.length - tableStart) / entryBytes));
  const tags = new Map<number, number[]>();
  // libtiff marks every entry of a tag after its first as one to ignore, before it reads any
  // (`TIFFReadDirectory`, tif_dirread.c), and the server keeps only the first too. A first entry
  // of no value, or of no whole number, leaves the tag missing: a later entry never gives it.
  const named = new Set<number>();
  for (let index = 0; index < held; index++) {
    const entry = tableStart + index * entryBytes;
    const tag = view.getUint16(entry, littleEndian);
    if (!WANTED_TAGS.has(tag) || named.has(tag)) continue;
    named.add(tag);
    const fieldType = view.getUint16(entry + TIFF_ENTRY_TYPE_OFFSET, littleEndian);
    const fieldBytes = TIFF_FIELD_BYTES[fieldType];
    if (fieldBytes === undefined) continue;
    const count = big
      ? Number(view.getBigUint64(entry + TIFF_ENTRY_COUNT_OFFSET, littleEndian))
      : view.getUint32(entry + TIFF_ENTRY_COUNT_OFFSET, littleEndian);
    if (count === 0) continue;
    const size = count * fieldBytes;
    const valueField = entry + entryBytes - inlineBytes;
    let start = valueField;
    if (size > inlineBytes) {
      start = pointer(valueField);
      if (start + size > bytes.length) {
        throw new ValueImageError(
          `'${name}' is a TIFF whose tag ${tag} lies past its end: save it again`,
        );
      }
    }
    const values: number[] = [];
    for (let value = 0; value < count; value++) {
      values.push(fieldValue(view, start + value * fieldBytes, fieldType, littleEndian));
    }
    tags.set(tag, values);
  }
  return { littleEndian, tags };
}

/**
 * The size, the channels and the type of the first image of a TIFF, from its tags, never from a
 * decoder's mode (`_tiff_header`).
 *
 * @throws ValueImageError for a TIFF without its width or its height.
 */
export function tiffHeader(file: TiffFile, name: string): TiffHeader {
  const width = file.tags.get(TIFF_TAG.imageWidth)?.[0];
  const height = file.tags.get(TIFF_TAG.imageLength)?.[0];
  if (width === undefined || height === undefined) {
    throw new ValueImageError(`'${name}' is a TIFF without its width or its height: save it again`);
  }
  const channels = file.tags.get(TIFF_TAG.samplesPerPixel)?.[0] ?? 1;
  // One bit per sample when the tag is missing, and unsigned numbers.
  const bits = new Set(file.tags.get(TIFF_TAG.bitsPerSample) ?? [1]);
  const formats = file.tags.get(TIFF_TAG.sampleFormat) ?? [TIFF_UNSIGNED_FORMAT];
  const kinds = new Set(formats.map((format) => TIFF_SAMPLE_KINDS[format]));
  const photometric = file.tags.get(TIFF_TAG.photometric)?.[0] ?? TIFF_BLACK_IS_ZERO;
  let dtype: PixelType | null = null;
  if (bits.size === 1 && kinds.size === 1 && photometric !== TIFF_PALETTE) {
    const [bitCount] = bits;
    const [kind] = kinds;
    const candidate = `${kind}${bitCount}`;
    if (kind !== undefined && isPixelType(candidate)) dtype = candidate;
  }
  return { width, height, channels, dtype };
}

function compressionOf(file: TiffFile): number {
  return file.tags.get(TIFF_TAG.compression)?.[0] ?? TIFF_NO_COMPRESSION;
}

function predictorOf(file: TiffFile): number {
  return file.tags.get(TIFF_TAG.predictor)?.[0] ?? TIFF_NO_PREDICTOR;
}

function checkPixelCount(width: number, height: number, name: string): void {
  if (!(width > 0 && height > 0)) {
    throw new ValueImageError(`'${name}' is a TIFF of ${width} × ${height} pixels: save it again`);
  }
  checkShownSize(width, height, name);
}

// ─── Strips and tiles ───────────────────────────────────────────────────────────

/** A strip or a tile: where its data lies, its bytes, and where its numbers go. */
interface TiffPart {
  readonly kind: "strip" | "tile";
  /** Where its data starts in the file. */
  readonly offset: number;
  /** The bytes of its data that its byte count gives, which may run past the end of the file. */
  readonly byteCount: number;
  /**
   * The rows and the columns of numbers that its data gives: a strip, its rows of the image; a
   * tile, the whole tile, past the edges of the image too, as libtiff decodes it.
   */
  readonly rows: number;
  readonly columns: number;
  /** The row and the column of the image where its first number goes. */
  readonly top: number;
  readonly left: number;
}

/**
 * The strips or the tiles of a TIFF, as many as its image needs, from their offsets, their byte
 * counts and the size of its tiles. A TIFF of numbers stored without compression may leave out
 * the byte counts: each strip or tile then holds the bytes of its rows, as libtiff estimates them.
 * A compressed one must give them, as nothing else says where its data ends.
 *
 * @throws ValueImageError for a TIFF that does not say where its strips or its tiles lie, or the
 *   size of its tiles or of its strips, or that gives fewer than its image needs, naming the file
 *   and saying to save it again.
 */
function tiffParts(
  file: TiffFile,
  header: TiffHeader,
  itemBytes: number,
  compressed: boolean,
  name: string,
): TiffPart[] {
  const { width, height } = header;
  const tiled = file.tags.has(TIFF_TAG.tileOffsets);
  const kind: TiffPart["kind"] = tiled ? "tile" : "strip";
  const offsets = file.tags.get(tiled ? TIFF_TAG.tileOffsets : TIFF_TAG.stripOffsets);
  const counts = file.tags.get(tiled ? TIFF_TAG.tileByteCounts : TIFF_TAG.stripByteCounts);
  // A strip is as wide as the image, and holds RowsPerStrip of its rows: all of them by default,
  // and when the tag says 0.
  const rows = tiled
    ? (file.tags.get(TIFF_TAG.tileLength)?.[0] ?? 0)
    : Math.min(file.tags.get(TIFF_TAG.rowsPerStrip)?.[0] ?? height, height) || height;
  const columns = tiled ? (file.tags.get(TIFF_TAG.tileWidth)?.[0] ?? 0) : width;
  const sizeless = tiled && !(rows > 0 && columns > 0);
  if (compressed && (offsets === undefined || counts === undefined || sizeless)) {
    throw new ValueImageError(
      tiled
        ? `'${name}' is a compressed TIFF whose tiles do not say their size and what they hold: ` +
            "save it again"
        : `'${name}' is a compressed TIFF whose strips do not say where they lie and what they ` +
            "hold: save it again",
    );
  }
  if (offsets === undefined) {
    throw new ValueImageError(`'${name}' is a TIFF without strips or tiles: save it again`);
  }
  if (sizeless) {
    throw new ValueImageError(
      `'${name}' is a TIFF of tiles that do not give their size: save it again`,
    );
  }
  // A RowsPerStrip of a field type of signed numbers can say fewer than no rows, which no strip
  // holds: such strips would give the image none of its numbers.
  if (rows < 0) {
    throw new ValueImageError(`'${name}' is a TIFF of strips of ${rows} rows: save it again`);
  }
  const across = Math.ceil(width / columns);
  const needed = across * Math.ceil(height / rows);
  const given = Math.min(offsets.length, counts?.length ?? offsets.length);
  if (given < needed) {
    throw new ValueImageError(
      `'${name}' is a TIFF with ${given} ${kind}s, where it needs ${needed}: save it again`,
    );
  }
  return Array.from({ length: needed }, (_, index) => {
    const top = Math.floor(index / across) * rows;
    // The last strip ends with the image; a tile is whole.
    const partRows = tiled ? rows : Math.min(rows, height - top);
    return {
      kind,
      offset: offsets[index],
      byteCount: counts?.[index] ?? partRows * columns * itemBytes,
      rows: partRows,
      columns,
      top,
      left: (index % across) * columns,
    };
  });
}

/** A strip or a tile, the bytes of its data that the file holds, and how a message names it. */
interface HeldPart {
  readonly part: TiffPart;
  readonly data: Uint8Array;
  readonly where: CompressedPart;
}

/**
 * The bytes of rows of numbers, written with every digit: a count beyond 2^53 is printed rounded
 * as a number, such as 9223372036854776000 for 2^63.
 *
 * @param rows - The number of rows.
 * @param columns - The number of numbers in a row.
 * @param itemBytes - The bytes of one number.
 * @returns The count of bytes, in decimal digits.
 */
function exactBytes(rows: number, columns: number, itemBytes: number): string {
  return (BigInt(rows) * BigInt(columns) * BigInt(itemBytes)).toString();
}

/**
 * Each strip or tile, with the bytes that its byte count gives, cut at the end of the file, once
 * these can give the bytes of its rows, before anything is allocated for them: stored without
 * compression, they hold them; compressed, one byte of them gives the `maxExpansion` of its codec
 * at most. A file that ends inside a strip or a tile, cut short or with a byte count past its end,
 * gives its numbers when the bytes that it holds give them.
 *
 * @param codec - Its compression, or null for numbers stored without compression.
 * @throws ValueImageError for a strip or a tile that lies before the start of the file, or whose
 *   bytes cannot give its rows, naming the file and saying to save it again.
 */
function heldParts(
  bytes: Uint8Array,
  parts: readonly TiffPart[],
  itemBytes: number,
  codec: TiffCodec | null,
  name: string,
): HeldPart[] {
  return parts.map((part) => {
    const { kind, offset, byteCount } = part;
    if (offset < 0 || byteCount < 0) {
      // Of a field type of signed numbers, which libtiff refuses.
      throw new ValueImageError(
        `'${name}' is a TIFF whose ${kind} lies at ${offset}, of ${byteCount} bytes: save it again`,
      );
    }
    const end = Math.min(offset + byteCount, bytes.length);
    const data = bytes.subarray(Math.min(offset, end), end);
    const cut =
      data.length < byteCount
        ? `${byteCount} bytes at ${offset}, and it holds ${data.length}`
        : null;
    const needed = part.rows * part.columns * itemBytes;
    if (codec === null) {
      if (data.length < needed) {
        throw new ValueImageError(
          cut === null
            ? `'${name}' is a TIFF whose ${kind} at byte ${offset} holds ${data.length} bytes, ` +
                `where it needs ${exactBytes(part.rows, part.columns, itemBytes)}: save it again`
            : `'${name}' is a TIFF cut short: ${cut}: save it again`,
        );
      }
      return { part, data, where: { name, format: "TIFF", part: `${kind} at byte ${offset}` } };
    }
    const where: CompressedPart = {
      name,
      format: "TIFF",
      part: `${codec.name} ${kind} at byte ${offset}`,
      cut,
    };
    checkExpansion(where, data.length, needed, codec.maxExpansion);
    return { part, data, where };
  });
}

/**
 * Copy the numbers of a strip or a tile that lie in the image to their place in its bytes, row by
 * row: a strip, at once.
 */
function place(
  image: Uint8Array,
  numbers: Uint8Array,
  part: TiffPart,
  header: TiffHeader,
  itemBytes: number,
): void {
  const imageRowBytes = header.width * itemBytes;
  const rowBytes = part.columns * itemBytes;
  const rows = Math.min(part.rows, header.height - part.top);
  const shownBytes = Math.min(part.columns, header.width - part.left) * itemBytes;
  const start = part.top * imageRowBytes + part.left * itemBytes;
  if (rowBytes === imageRowBytes) {
    image.set(numbers.subarray(0, rows * rowBytes), start);
    return;
  }
  for (let row = 0; row < rows; row++) {
    const from = row * rowBytes;
    image.set(numbers.subarray(from, from + shownBytes), start + row * imageRowBytes);
  }
}

// ─── Stored without compression ─────────────────────────────────────────────────

/** The bytes of the numbers of a TIFF stored without compression, row by row, in its byte order. */
function uncompressedBytes(
  bytes: Uint8Array,
  file: TiffFile,
  header: TiffHeader,
  itemBytes: number,
  name: string,
): Uint8Array {
  const parts = tiffParts(file, header, itemBytes, false, name);
  const held = heldParts(bytes, parts, itemBytes, null, name);
  const result = new Uint8Array(header.width * header.height * itemBytes);
  for (const { part, data } of held) place(result, data, part, header, itemBytes);
  return result;
}

// ─── Compressed ─────────────────────────────────────────────────────────────────

/** A compression that the browser decodes, as libtiff decodes it. */
interface TiffCodec {
  /** Its name, as a message says it. */
  readonly name: string;
  readonly decode: Decoder;
  /** The most bytes that one byte of its data gives. */
  readonly maxExpansion: number;
  /** Whether libtiff undoes a predictor after it: it reads past the Predictor tag of the others. */
  readonly takesPredictor: boolean;
}

const DEFLATE_CODEC: TiffCodec = {
  name: "Deflate",
  decode: inflate,
  maxExpansion: MAX_DEFLATE_EXPANSION,
  takesPredictor: true,
};

/** The compressions that the browser decodes, by the number of their tag. */
const TIFF_CODECS: ReadonlyMap<number, TiffCodec> = new Map([
  [
    TIFF_LZW,
    { name: "LZW", decode: decodeLzw, maxExpansion: MAX_LZW_EXPANSION, takesPredictor: true },
  ],
  [TIFF_DEFLATE, DEFLATE_CODEC],
  [TIFF_OLD_DEFLATE, DEFLATE_CODEC],
  [
    TIFF_PACKBITS,
    {
      name: "PackBits",
      decode: unpackBits,
      maxExpansion: MAX_PACKBITS_EXPANSION,
      takesPredictor: false,
    },
  ],
]);

/** Whether libtiff undoes this predictor on numbers of this type. */
function undoesPredictor(predictor: number, dtype: PixelType): boolean {
  if (predictor === TIFF_NO_PREDICTOR || predictor === TIFF_HORIZONTAL_PREDICTOR) return true;
  return predictor === TIFF_FLOATING_POINT_PREDICTOR && kindOf(dtype) === "float";
}

/**
 * The bytes of the numbers of a compressed TIFF, row by row, in its byte order: each strip or tile
 * decoded, its predictor undone, then put in its place.
 */
async function compressedBytes(
  bytes: Uint8Array,
  file: TiffFile,
  header: TiffHeader,
  dtype: PixelType,
  name: string,
): Promise<Uint8Array> {
  const compression = compressionOf(file);
  const codec = TIFF_CODECS.get(compression);
  if (codec === undefined) {
    const compressionName = TIFF_COMPRESSION_NAMES[compression] ?? `the compression ${compression}`;
    throw new ValueImageError(
      `'${name}' is a TIFF compressed with ${compressionName}, which the browser cannot decode: ` +
        "save it without compression, or with LZW, Deflate or PackBits",
    );
  }
  const predictor = codec.takesPredictor ? predictorOf(file) : TIFF_NO_PREDICTOR;
  if (!undoesPredictor(predictor, dtype)) {
    throw new ValueImageError(
      `'${name}' is a TIFF of ${dtype} numbers stored with the predictor ${predictor}, which the ` +
        "browser cannot decode: save it without a predictor",
    );
  }
  const itemBytes = bytesOf(dtype);
  const parts = tiffParts(file, header, itemBytes, true, name);
  const held = heldParts(bytes, parts, itemBytes, codec, name);
  const { width, height } = header;
  const reversed = file.tags.get(TIFF_TAG.fillOrder)?.[0] === TIFF_REVERSED_FILL_ORDER;
  const imageRowBytes = width * itemBytes;
  const result = new Uint8Array(height * imageRowBytes);
  // A strip is decoded in its place; a tile apart, then the part of it in the image is copied.
  const [first] = parts;
  const tile =
    first.kind === "tile" ? new Uint8Array(first.rows * first.columns * itemBytes) : null;
  for (const { part, data, where } of held) {
    const rowBytes = part.columns * itemBytes;
    const start = part.top * imageRowBytes + part.left * itemBytes;
    const decoded = tile ?? result.subarray(start, start + part.rows * rowBytes);
    await codec.decode(reversed ? reversedBits(data) : data, decoded, where);
    if (predictor === TIFF_HORIZONTAL_PREDICTOR) {
      undoHorizontalDifferencing(decoded, rowBytes, itemBytes, file.littleEndian);
    } else if (predictor === TIFF_FLOATING_POINT_PREDICTOR) {
      undoFloatingPointPredictor(decoded, rowBytes, itemBytes, file.littleEndian);
    }
    if (tile !== null) place(result, tile, part, header, itemBytes);
  }
  return result;
}

/**
 * Decode the first image of a TIFF of one number per pixel (DATA-64), by the type and the size
 * that its tags give.
 *
 * @param bytes - The bytes of the file.
 * @param file - Its tags (`readTiffFile`).
 * @param header - What they say of it (`tiffHeader`): one channel, of a type of DATA-62.
 * @param name - The name of the file, which a message names.
 * @throws ValueImageError for a TIFF cut short, or stored so that the app cannot decode it: the
 *   message names the file, says why, and says how to save it.
 */
export async function decodeTiff(
  bytes: Uint8Array,
  file: TiffFile,
  header: TiffHeader,
  name: string,
): Promise<ValueImage> {
  const { width, height, channels, dtype } = header;
  if (channels !== 1 || dtype === null) {
    throw new ValueImageError(
      `'${name}' is not an image of one number per pixel of a numpy type: save it with one ` +
        "channel of a numpy type",
    );
  }
  checkPixelCount(width, height, name);
  // Without compression, libtiff reads past the Predictor tag: so does the browser.
  const stored =
    compressionOf(file) === TIFF_NO_COMPRESSION
      ? uncompressedBytes(bytes, file, header, bytesOf(dtype), name)
      : await compressedBytes(bytes, file, header, dtype, name);
  const data = readNumbers(stored, dtype, file.littleEndian, width * height);
  return { format: "TIFF", dtype, width, height, data };
}
