/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The PNG files of value images. Their size and their type come from their IHDR chunk, as the
 * server reads them (`_png_header`, `src/pixano/datasets/value_images.py`). Every reader of value
 * images checks that chunk as libpng does before it reads more: it holds 13 bytes, its CRC is that
 * of its type and its fields, and it says the one compression method and the one filter method of
 * PNG, and one of its two interlace methods, none or Adam7. The chunk of an ordinary image is left
 * to the decoder of ordinary images.
 *
 * Their numbers come from the decoder here, interlaced (Adam7) or not, which keeps the 16 bits of
 * a 16-bit PNG, where a browser's own decoder gives 8. The data of the image is its IDAT chunks
 * that follow one another, joined, whatever the other chunks hold, and every reader of value
 * images, the server and the model server included, checks it as zlib reads a whole stream given
 * to it in one call (`compressedData.ts`): it stops once it has the rows that the header says,
 * and reads on only through the end of the Deflate data and the Adler-32 after it. So a zlib
 * stream that lacks its Adler-32, or holds part of it, gives its numbers, where image-js, which
 * the workspace keeps for ordinary images, refuses it; and an Adler-32 that is not that of these
 * rows is refused wherever its 4 bytes lie, in the IDAT chunk of the rows or in later ones, where
 * Pillow, under the servers, does not read it.
 *
 * The data of the image must be able to give the numbers that the header says before anything is
 * allocated for them. Each refusal names the file, says why, and says how to save it.
 */

import { checkExpansion, inflate, undecodable, type CompressedPart } from "./compressedData";
import { ValueImageError, type ValueImage } from "./valueImage";
import {
  BITS_PER_BYTE,
  BYTE_MASK,
  CRC32_ONES,
  CRC32_POLYNOMIAL,
  MAX_DEFLATE_EXPANSION,
  PNG_ADAM7_INTERLACE,
  PNG_ADAM7_PASSES,
  PNG_ADAPTIVE_FILTERING,
  PNG_BYTE_DEPTH,
  PNG_CHANNELS,
  PNG_CHUNK_CRC_BYTES,
  PNG_CHUNK_LENGTH_BYTES,
  PNG_CHUNK_TYPE_BYTES,
  PNG_DEFLATE_COMPRESSION,
  PNG_FILTER_AVERAGE,
  PNG_FILTER_NONE,
  PNG_FILTER_PAETH,
  PNG_FILTER_SUB,
  PNG_FILTER_UP,
  PNG_HEADER_BYTES,
  PNG_IDAT,
  PNG_IEND,
  PNG_IHDR,
  PNG_IHDR_BIT_DEPTH_OFFSET,
  PNG_IHDR_COLOR_TYPE_OFFSET,
  PNG_IHDR_COMPRESSION_OFFSET,
  PNG_IHDR_CRC_OFFSET,
  PNG_IHDR_DATA_BYTES,
  PNG_IHDR_FILTER_OFFSET,
  PNG_IHDR_HEIGHT_OFFSET,
  PNG_IHDR_INTERLACE_OFFSET,
  PNG_IHDR_LENGTH_OFFSET,
  PNG_IHDR_TYPE_OFFSET,
  PNG_IHDR_WIDTH_OFFSET,
  PNG_NO_INTERLACE,
  PNG_ONE_PASS,
  PNG_PALETTE_COLOR_TYPE,
  PNG_SIGNATURE,
  PNG_WORD_DEPTH,
  type PngPass,
} from "./valueImageConstants";
import { checkShownSize } from "./valueImageSize";

/** What the IHDR chunk of a PNG says of it. */
export interface PngHeader {
  readonly width: number;
  readonly height: number;
  /** How many numbers each pixel holds. */
  readonly channels: number;
  /** The type of its numbers: PNG stores whole numbers without a sign. Null for a palette, or fewer than 8 bits. */
  readonly dtype: "uint8" | "uint16" | null;
  /**
   * Whether its rows are stored in seven passes (Adam7) rather than one after the other. A value
   * image of another interlace method is refused (`checkHeaderChunk`).
   */
  readonly interlaced: boolean;
}

/** Whether bytes start as a PNG does. */
export function isPng(bytes: Uint8Array): boolean {
  return PNG_SIGNATURE.every((byte, index) => bytes[index] === byte);
}

/**
 * Read the size, the channels and the type of a PNG from its IHDR chunk (`_png_header`), which
 * say whether it holds a value image. `decodePng` checks the rest of the chunk.
 *
 * @throws ValueImageError for a PNG without its header, or of an unknown color type.
 */
export function readPngHeader(bytes: Uint8Array, name: string): PngHeader {
  const chunkType = String.fromCharCode(
    ...bytes.subarray(PNG_IHDR_TYPE_OFFSET, PNG_IHDR_WIDTH_OFFSET),
  );
  if (bytes.length < PNG_HEADER_BYTES || chunkType !== PNG_IHDR) {
    throw new ValueImageError(`'${name}' is a PNG without its header: save it again`);
  }
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const bitDepth = view.getUint8(PNG_IHDR_BIT_DEPTH_OFFSET);
  const colorType = view.getUint8(PNG_IHDR_COLOR_TYPE_OFFSET);
  const channels = PNG_CHANNELS[colorType];
  if (channels === undefined) {
    throw new ValueImageError(
      `'${name}' is a PNG of an unknown color type ${colorType}: save it again`,
    );
  }
  let dtype: PngHeader["dtype"] = null;
  if (colorType !== PNG_PALETTE_COLOR_TYPE && bitDepth === PNG_BYTE_DEPTH) dtype = "uint8";
  if (colorType !== PNG_PALETTE_COLOR_TYPE && bitDepth === PNG_WORD_DEPTH) dtype = "uint16";
  return {
    width: view.getUint32(PNG_IHDR_WIDTH_OFFSET),
    height: view.getUint32(PNG_IHDR_HEIGHT_OFFSET),
    channels,
    dtype,
    interlaced: view.getUint8(PNG_IHDR_INTERLACE_OFFSET) === PNG_ADAM7_INTERLACE,
  };
}

/** The CRC of each byte, as the CRC of a chunk of a PNG adds it: one table for every call. */
const CRC_OF_BYTES = Uint32Array.from({ length: 2 ** BITS_PER_BYTE }, (_, byte) => {
  let crc = byte;
  for (let bit = 0; bit < BITS_PER_BYTE; bit++) {
    crc = crc & 1 ? (crc >>> 1) ^ CRC32_POLYNOMIAL : crc >>> 1;
  }
  return crc;
});

/** The CRC of bytes, as a chunk of a PNG ends with the CRC of its type and its data. */
function crc32Of(bytes: Uint8Array): number {
  let crc = CRC32_ONES;
  for (const byte of bytes) crc = CRC_OF_BYTES[(crc ^ byte) & BYTE_MASK] ^ (crc >>> BITS_PER_BYTE);
  return (crc ^ CRC32_ONES) >>> 0;
}

/**
 * Refuse the PNG of a value image whose IHDR chunk libpng refuses (`png_handle_IHDR`,
 * `png_check_IHDR`), as every reader of value images refuses it, whatever the library under it
 * reads: a chunk that does not hold 13 bytes, or that the file cuts, whose CRC is not that of its
 * type and its fields, or that says a compression, a filter or an interlace method that PNG does
 * not have. Pillow, for one, reads a chunk longer than 13 bytes and any compression method, and
 * takes any interlace method but 0 for Adam7.
 *
 * @throws ValueImageError naming the file, saying why, and to save it again.
 */
function checkHeaderChunk(bytes: Uint8Array, name: string): void {
  const unreadable = (why: string) =>
    new ValueImageError(
      `'${name}' is a PNG whose IHDR chunk cannot be read: ${why}: save it again`,
    );
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const length = view.getUint32(PNG_IHDR_LENGTH_OFFSET);
  if (length !== PNG_IHDR_DATA_BYTES) {
    throw unreadable(`it holds ${length} bytes, where it must hold ${PNG_IHDR_DATA_BYTES}`);
  }
  if (bytes.length < PNG_IHDR_CRC_OFFSET + PNG_CHUNK_CRC_BYTES) {
    throw unreadable("the file ends inside it");
  }
  const crc = crc32Of(bytes.subarray(PNG_IHDR_TYPE_OFFSET, PNG_IHDR_CRC_OFFSET));
  if (view.getUint32(PNG_IHDR_CRC_OFFSET) !== crc) {
    throw unreadable("its CRC does not match its bytes, so the file is damaged");
  }
  const compression = view.getUint8(PNG_IHDR_COMPRESSION_OFFSET);
  if (compression !== PNG_DEFLATE_COMPRESSION) {
    throw unreadable(`it says the compression method ${compression}, which PNG does not have`);
  }
  const filter = view.getUint8(PNG_IHDR_FILTER_OFFSET);
  if (filter !== PNG_ADAPTIVE_FILTERING) {
    throw unreadable(`it says the filter method ${filter}, which PNG does not have`);
  }
  const interlace = view.getUint8(PNG_IHDR_INTERLACE_OFFSET);
  if (interlace !== PNG_NO_INTERLACE && interlace !== PNG_ADAM7_INTERLACE) {
    throw unreadable(`it says the interlace method ${interlace}, which PNG does not have`);
  }
}

// ─── The data of the image ──────────────────────────────────────────────────────

/** The data of the image of a PNG, as its file holds it. */
interface PngImageData {
  /** Its IDAT chunks, one after the other, the last one up to the end of the file at most. */
  readonly chunks: Uint8Array[];
  /**
   * When the file ends inside the last of them, what this chunk says that it holds and what the
   * file holds of it, as a message says why the file is cut short; null when it lies in the file.
   */
  readonly cut: string | null;
}

/**
 * The data of the image of a PNG, in its IDAT chunks, which follow one another. It ends at the
 * first other chunk after them, as Pillow reads it, or at the end of the file, inside the last of
 * them when it runs past there: Pillow reads the bytes that the file holds of this chunk, and so
 * does every reader of value images, which gives the numbers when these bytes give the rows, and
 * says that the file is cut short when they do not (`inflate`).
 */
function imageData(bytes: Uint8Array): PngImageData {
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const chunks: Uint8Array[] = [];
  let at = PNG_SIGNATURE.length;
  while (at + PNG_CHUNK_LENGTH_BYTES + PNG_CHUNK_TYPE_BYTES <= bytes.length) {
    const length = view.getUint32(at);
    const typeAt = at + PNG_CHUNK_LENGTH_BYTES;
    const start = typeAt + PNG_CHUNK_TYPE_BYTES;
    const type = String.fromCharCode(...bytes.subarray(typeAt, start));
    if (type === PNG_IDAT) {
      // A chunk that runs past the end of the file gives the bytes up to there, and ends the data.
      chunks.push(bytes.subarray(start, start + length));
      if (start + length > bytes.length) {
        const held = bytes.length - start;
        return { chunks, cut: `${length} bytes of image data at ${start}, and it holds ${held}` };
      }
    } else if (chunks.length > 0 || type === PNG_IEND) {
      break;
    }
    at = start + length + PNG_CHUNK_CRC_BYTES;
  }
  return { chunks, cut: null };
}

/** Chunks of data, as one: the chunk itself when there is one. */
function joined(chunks: readonly Uint8Array[], held: number): Uint8Array {
  if (chunks.length === 1) return chunks[0];
  const data = new Uint8Array(held);
  let filled = 0;
  for (const chunk of chunks) {
    data.set(chunk, filled);
    filled += chunk.length;
  }
  return data;
}

/** The columns or the rows of a pass of Adam7 over a side of an image. */
function passLength(side: number, first: number, step: number): number {
  return side > first ? Math.ceil((side - first) / step) : 0;
}

/** The passes of a PNG of this size that hold pixels, each with its columns and its rows. */
function passesOf(
  width: number,
  height: number,
  interlaced: boolean,
): Array<PngPass & { readonly columns: number; readonly rows: number }> {
  return (interlaced ? PNG_ADAM7_PASSES : PNG_ONE_PASS)
    .map((pass) => ({
      ...pass,
      columns: passLength(width, pass.left, pass.across),
      rows: passLength(height, pass.top, pass.down),
    }))
    .filter((pass) => pass.columns > 0 && pass.rows > 0);
}

/** The bytes that the data of an image inflates to: each row of each pass, after its filter byte. */
function filteredBytes(
  width: number,
  height: number,
  sampleBytes: number,
  interlaced: boolean,
): number {
  return passesOf(width, height, interlaced).reduce(
    (total, pass) => total + pass.rows * (1 + pass.columns * sampleBytes),
    0,
  );
}

/** The predictor of Paeth: of the bytes left, up and up-left, the nearest to left + up - up-left. */
function paeth(left: number, up: number, upLeft: number): number {
  const estimate = left + up - upLeft;
  const toLeft = Math.abs(estimate - left);
  const toUp = Math.abs(estimate - up);
  const toUpLeft = Math.abs(estimate - upLeft);
  if (toLeft <= toUp && toLeft <= toUpLeft) return left;
  return toUp <= toUpLeft ? up : upLeft;
}

/**
 * Undo the filter of a row in place, given the row before it in its pass, undone already, or zeros
 * for the first row of a pass. Each byte keeps the low 8 bits of its sum, as PNG wants.
 *
 * Sub, Average and Paeth add to each byte one that comes from the byte of the same place in the
 * pixel to its left, undone already, or 0 in the first pixel. They go along each place in turn and
 * keep that byte in a local: read back from the row, it would wait for the write of the step
 * before, which makes Sub and Average some twice as slow on a large image.
 */
function unfilter(
  filter: number,
  row: Uint8Array,
  above: Uint8Array,
  pixelBytes: number,
  where: CompressedPart,
): void {
  switch (filter) {
    case PNG_FILTER_NONE:
      return;
    case PNG_FILTER_SUB:
      for (let place = 0; place < pixelBytes; place++) {
        let left = 0;
        for (let at = place; at < row.length; at += pixelBytes) {
          left = (row[at] + left) & BYTE_MASK;
          row[at] = left;
        }
      }
      return;
    case PNG_FILTER_UP:
      for (let at = 0; at < row.length; at++) row[at] += above[at];
      return;
    case PNG_FILTER_AVERAGE:
      for (let place = 0; place < pixelBytes; place++) {
        let left = 0;
        for (let at = place; at < row.length; at += pixelBytes) {
          // Half of the sum of the bytes to the left and above, rounded down.
          left = (row[at] + ((left + above[at]) >> 1)) & BYTE_MASK;
          row[at] = left;
        }
      }
      return;
    case PNG_FILTER_PAETH:
      for (let place = 0; place < pixelBytes; place++) {
        let left = 0;
        let upLeft = 0;
        for (let at = place; at < row.length; at += pixelBytes) {
          const up = above[at];
          left = (row[at] + paeth(left, up, upLeft)) & BYTE_MASK;
          row[at] = left;
          upLeft = up;
        }
      }
      return;
    default:
      throw undecodable(where, `a row of it has the filter ${filter}, which PNG does not have`);
  }
}

/** Put the numbers of a row of a pass in the image, from the pixel `first`, `across` apart. */
function placeRow(
  row: Uint8Array,
  pixels: Uint8Array | Uint16Array,
  first: number,
  across: number,
): void {
  if (pixels instanceof Uint8Array && across === 1) {
    pixels.set(row, first);
    return;
  }
  if (pixels instanceof Uint8Array) {
    for (let column = 0; column < row.length; column++) {
      pixels[first + column * across] = row[column];
    }
    return;
  }
  // A PNG writes a number of 16 bits most significant byte first.
  const columns = row.length / Uint16Array.BYTES_PER_ELEMENT;
  for (let column = 0; column < columns; column++) {
    const byte = column * Uint16Array.BYTES_PER_ELEMENT;
    pixels[first + column * across] = (row[byte] << BITS_PER_BYTE) | row[byte + 1];
  }
}

/**
 * Decode the image data of a PNG of one channel: inflate it, undo the filter of each row, pass by
 * pass, and place each pass in the image, an interlaced PNG in the seven passes of Adam7, any other
 * in one pass of all its rows. As Pillow, it takes the rows of the passes that its header says and
 * leaves the data after them.
 */
async function decodeImageData(
  data: Uint8Array,
  header: PngHeader,
  sampleBytes: number,
  where: CompressedPart,
): Promise<Uint8Array | Uint16Array> {
  const { width, height, interlaced } = header;
  const filtered = new Uint8Array(filteredBytes(width, height, sampleBytes, interlaced));
  await inflate(data, filtered, where);
  const pixels =
    sampleBytes === 1 ? new Uint8Array(width * height) : new Uint16Array(width * height);
  // What the first row of a pass has above it: no pass is wider than the image.
  const zeros = new Uint8Array(width * sampleBytes);
  let at = 0;
  for (const pass of passesOf(width, height, interlaced)) {
    const rowBytes = pass.columns * sampleBytes;
    let above = zeros.subarray(0, rowBytes);
    for (let passRow = 0; passRow < pass.rows; passRow++) {
      const rowStart = at + 1;
      const row = filtered.subarray(rowStart, rowStart + rowBytes);
      unfilter(filtered[at], row, above, sampleBytes, where);
      placeRow(row, pixels, (pass.top + passRow * pass.down) * width + pass.left, pass.across);
      above = row;
      at = rowStart + rowBytes;
    }
  }
  return pixels;
}

// ─── Decoding ───────────────────────────────────────────────────────────────────

/**
 * Decode a PNG of one number per pixel, of 8 or 16 bits (DATA-64), interlaced or not, by the size
 * and the type that its header says, once its IHDR chunk is one that libpng reads.
 *
 * @throws ValueImageError for a PNG whose IHDR chunk libpng refuses, too large to show, whose data
 *   cannot give its pixels, or that does not decode as its header says. The message names the
 *   file, says why, and says how to save it.
 */
export async function decodePng(
  bytes: Uint8Array,
  header: PngHeader,
  name: string,
): Promise<ValueImage> {
  const { width, height, dtype } = header;
  if (header.channels !== 1 || dtype === null) {
    throw new ValueImageError(
      `'${name}' is not an image of one number per pixel of a numpy type: save it with one ` +
        "channel of a numpy type",
    );
  }
  checkHeaderChunk(bytes, name);
  if (!(width > 0 && height > 0)) {
    throw new ValueImageError(`'${name}' is a PNG of ${width} × ${height} pixels: save it again`);
  }
  checkShownSize(width, height, name);
  const sampleBytes = dtype === "uint16" ? Uint16Array.BYTES_PER_ELEMENT : 1;
  // The data must be able to give the rows that the header says, before they are allocated.
  const { chunks, cut } = imageData(bytes);
  const held = chunks.reduce((total, chunk) => total + chunk.length, 0);
  const where: CompressedPart = { name, format: "PNG", part: "image data", cut };
  const expected = filteredBytes(width, height, sampleBytes, header.interlaced);
  checkExpansion(where, held, expected, MAX_DEFLATE_EXPANSION);
  const pixels = await decodeImageData(joined(chunks, held), header, sampleBytes, where);
  return { format: "PNG", dtype, width, height, data: pixels };
}
