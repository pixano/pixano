/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The compressions and the predictors of the strips and the tiles of a TIFF, decoded as libtiff
 * decodes them (`tif_lzw.c`, `tif_packbits.c`, `tif_predict.c`), which the server's OpenCV runs.
 *
 * A decoder fills exactly the bytes that it is given, stops once they are full and leaves the data
 * after them unread, as libtiff does (`compressedData.ts`). A predictor is undone after the
 * decoder, row by row, in place: a row of a strip is a row of the image, a row of a tile a row of
 * the tile.
 */

import { cutShort, undecodable, type CompressedPart } from "./compressedData";
import {
  BITS_PER_BYTE,
  LZW_CLEAR_CODE,
  LZW_END_CODE,
  LZW_FIRST_STRING_CODE,
  LZW_LIBTIFF_TABLE_SIZE,
  LZW_MAX_CODE_BITS,
  LZW_MIN_CODE_BITS,
  LZW_TABLE_SIZE,
  PACKBITS_NO_OPERATION,
} from "./valueImageConstants";

/** What the reader of LZW codes gives at the end of the data. */
const NO_MORE_CODES = -1;

/**
 * The strings of the table of LZW, where the output holds them, and their lengths. A string is the
 * string of a code and the first byte of the code after it, which the output holds one after the
 * other: it lies where the string of the first code starts. `decodeLzw` awaits nothing, so that
 * one table serves every call, each one filling it anew after each clear.
 */
const STRING_STARTS = new Int32Array(LZW_TABLE_SIZE);
const STRING_LENGTHS = new Uint16Array(LZW_TABLE_SIZE);

/**
 * Decode LZW data as libtiff writes it and reads it: codes of 9 to 12 bits, the most significant
 * bit first, each one bit longer once the table holds one string less than the largest code of
 * their length ("early change"). The data starts by clearing its table, as TIFF 6.0 says, and ends
 * with the end code, or with the bytes that it must give: as libtiff, the decoder stops once they
 * are full, in the middle of a string too, and reads no code after them.
 *
 * @throws ValueImageError for data cut short, that does not start by clearing its table, or that
 *   uses a code not yet in its table or past its full table, naming the file and saying how to
 *   save it.
 */
export function decodeLzw(input: Uint8Array, output: Uint8Array, where: CompressedPart): void {
  // libtiff reads the LZW of the first TIFFs, whose codes start with the least significant bit,
  // when the data starts with 0 then an odd byte. No writer of today writes it.
  if (input.length > 1 && input[0] === 0 && input[1] % 2 === 1) {
    throw undecodable(
      where,
      "it holds the LZW codes of the first TIFFs, which the browser does not read",
      "save it again with LZW or Deflate",
    );
  }
  const starts = STRING_STARTS;
  const lengths = STRING_LENGTHS;
  let next = LZW_FIRST_STRING_CODE;
  let bits = LZW_MIN_CODE_BITS;
  let read = 0;
  let buffer = 0;
  let buffered = 0;
  const readCode = (): number => {
    while (buffered < bits) {
      if (read === input.length) return NO_MORE_CODES;
      buffer = (buffer << BITS_PER_BYTE) | input[read++];
      buffered += BITS_PER_BYTE;
    }
    buffered -= bits;
    const code = buffer >>> buffered;
    buffer &= (1 << buffered) - 1;
    return code;
  };
  const clear = (): void => {
    next = LZW_FIRST_STRING_CODE;
    bits = LZW_MIN_CODE_BITS;
  };

  const expected = output.length;
  let given = 0;
  // The string of the code before, where the output holds it; none until the data clears its table.
  let previousStart = 0;
  let previousLength = 0;
  while (given < expected) {
    let code = readCode();
    if (code === LZW_CLEAR_CODE) {
      clear();
      do code = readCode();
      while (code === LZW_CLEAR_CODE);
      if (code === NO_MORE_CODES || code === LZW_END_CODE) break;
      // After a clear, the table holds bytes only.
      if (code > LZW_END_CODE) throw undecodable(where, `it uses the code ${code} after a clear`);
      previousStart = given;
      previousLength = 1;
      output[given++] = code;
      continue;
    }
    if (code === NO_MORE_CODES || code === LZW_END_CODE) break;
    if (previousLength === 0) {
      throw undecodable(where, `it starts with the code ${code}, where it must clear its table`);
    }
    if (code > next) throw undecodable(where, `it uses the code ${code}, not yet in its table`);
    if (next === LZW_LIBTIFF_TABLE_SIZE) {
      throw undecodable(where, `it uses the code ${code} past its full table, which it must clear`);
    }
    // The new string is the previous one and the first byte of this one. Past the table, libtiff
    // counts the strings that no code reaches: so does the browser.
    if (next < LZW_TABLE_SIZE) {
      starts[next] = previousStart;
      lengths[next] = previousLength + 1;
    }
    next++;
    if (next === (1 << bits) - 1 && bits < LZW_MAX_CODE_BITS) bits++;
    const start = given;
    if (code < LZW_CLEAR_CODE) {
      output[given++] = code;
    } else {
      // Byte by byte, from the first: the string of the code being added ends with its own first
      // byte, which the copy has just written. A string longer than the bytes left gives its
      // first bytes, and the decoder stops there, as libtiff stops.
      const end = Math.min(given + lengths[code], expected);
      for (let from = starts[code]; given < end; given++, from++) output[given] = output[from];
    }
    previousStart = start;
    previousLength = given - start;
  }
  if (given < expected) throw cutShort(where, given, expected);
}

/**
 * Decode PackBits data: each signed header byte n is followed by n + 1 bytes to copy when n is 0 or
 * more, or by one byte to repeat 1 - n times; -128 stands for nothing. As libtiff, the decoder
 * stops once the bytes of `output` are full, in the middle of a run too, and reads no header after
 * them.
 *
 * @throws ValueImageError for data cut short, naming the file and saying to save it again.
 */
export function unpackBits(input: Uint8Array, output: Uint8Array, where: CompressedPart): void {
  const headers = new Int8Array(input.buffer, input.byteOffset, input.byteLength);
  const expected = output.length;
  let read = 0;
  let given = 0;
  while (given < expected && read < input.length) {
    const header = headers[read++];
    if (header === PACKBITS_NO_OPERATION) continue;
    // A run longer than the bytes left gives its first bytes.
    const count = Math.min(header < 0 ? 1 - header : header + 1, expected - given);
    if (header < 0) {
      if (read === input.length) break;
      output.fill(input[read++], given, given + count);
    } else {
      if (read + count > input.length) break;
      output.set(input.subarray(read, read + count), given);
      read += count;
    }
    given += count;
  }
  if (given < expected) throw cutShort(where, given, expected);
}

/** Each byte with its bits in the reverse order, by byte. */
const REVERSED_BYTES = Uint8Array.from({ length: 2 ** BITS_PER_BYTE }, (_, byte) => {
  let reversed = 0;
  for (let bit = 0; bit < BITS_PER_BYTE; bit++)
    reversed |= ((byte >> bit) & 1) << (BITS_PER_BYTE - 1 - bit);
  return reversed;
});

/**
 * A copy of compressed data whose bits are reversed in each byte, as libtiff reverses those of a
 * TIFF whose FillOrder is 2 before it decodes them.
 */
export function reversedBits(data: Uint8Array): Uint8Array {
  return data.map((byte) => REVERSED_BYTES[byte]);
}

/**
 * Undo horizontal differencing (the predictor 2) in place: each number of a row was written less
 * the number before it, as a whole number of its size in the byte order of the file, a
 * floating-point number by its bits (`horAcc8`, `horAcc16`, `horAcc32`, `horAcc64`).
 *
 * @param data - Rows of `rowBytes` bytes.
 * @param itemBytes - The bytes of each number: 1, 2, 4 or 8.
 * @param littleEndian - The byte order of the file.
 */
export function undoHorizontalDifferencing(
  data: Uint8Array,
  rowBytes: number,
  itemBytes: number,
  littleEndian: boolean,
): void {
  const view = new DataView(data.buffer, data.byteOffset, data.byteLength);
  // Each sum is kept modulo 2^bits: a typed array and DataView's setters keep its low bits.
  for (let row = 0; row < data.length; row += rowBytes) {
    const end = row + rowBytes;
    for (let at = row + itemBytes; at < end; at += itemBytes) {
      const before = at - itemBytes;
      switch (itemBytes) {
        case Uint8Array.BYTES_PER_ELEMENT:
          data[at] += data[before];
          break;
        case Uint16Array.BYTES_PER_ELEMENT:
          view.setUint16(
            at,
            view.getUint16(at, littleEndian) + view.getUint16(before, littleEndian),
            littleEndian,
          );
          break;
        case Uint32Array.BYTES_PER_ELEMENT:
          view.setUint32(
            at,
            view.getUint32(at, littleEndian) + view.getUint32(before, littleEndian),
            littleEndian,
          );
          break;
        default:
          view.setBigUint64(
            at,
            view.getBigUint64(at, littleEndian) + view.getBigUint64(before, littleEndian),
            littleEndian,
          );
      }
    }
  }
}

/**
 * Undo the floating-point predictor (the predictor 3) in place (`fpAcc`): a row holds the most
 * significant byte of each of its numbers, then the next byte of each, and so on, each byte written
 * less the byte before it. The numbers come back in the byte order of the file, whichever it is:
 * the predictor orders the bytes the same way in both.
 *
 * @param data - Rows of `rowBytes` bytes.
 * @param itemBytes - The bytes of each number: 2, 4 or 8.
 * @param littleEndian - The byte order of the file.
 */
export function undoFloatingPointPredictor(
  data: Uint8Array,
  rowBytes: number,
  itemBytes: number,
  littleEndian: boolean,
): void {
  const items = rowBytes / itemBytes;
  const planes = new Uint8Array(rowBytes);
  for (let row = 0; row < data.length; row += rowBytes) {
    const end = row + rowBytes;
    for (let at = row + 1; at < end; at++) data[at] += data[at - 1];
    planes.set(data.subarray(row, end));
    for (let plane = 0; plane < itemBytes; plane++) {
      const byte = littleEndian ? itemBytes - 1 - plane : plane;
      const from = plane * items;
      for (let item = 0; item < items; item++) {
        data[row + item * itemBytes + byte] = planes[from + item];
      }
    }
  }
}
