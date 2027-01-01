/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** The numbers that the bytes of a file write, in either byte order, as a value image holds them. */

import { float16FromBits } from "./floatBits";
import { bytesOf, newPixelArray, type PixelArray, type PixelType } from "./valueImage";

/** Whether this machine writes its numbers low byte first, as every browser's machine does today. */
export const MACHINE_IS_LITTLE_ENDIAN = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;

/** Reverse the bytes of each number of `itemBytes` bytes, in place. */
function swapBytes(bytes: Uint8Array, itemBytes: number): void {
  for (let start = 0; start + itemBytes <= bytes.length; start += itemBytes) {
    for (let low = start, high = start + itemBytes - 1; low < high; low++, high--) {
      const byte = bytes[low];
      bytes[low] = bytes[high];
      bytes[high] = byte;
    }
  }
}

/**
 * The numbers that bytes write, of a type, in a byte order: a copy, which keeps nothing of the
 * file. A float16 is read from its 16 bits into a `Float32Array`, exactly.
 *
 * @param bytes - The bytes of the numbers, as many as `count` numbers take.
 * @param dtype - The type of the numbers.
 * @param littleEndian - Whether the file writes them low byte first.
 * @param count - How many numbers to read.
 */
export function readNumbers(
  bytes: Uint8Array,
  dtype: PixelType,
  littleEndian: boolean,
  count: number,
): PixelArray {
  const itemBytes = bytesOf(dtype);
  // A copy starts its own buffer, at an offset that every typed array accepts.
  const copy = bytes.slice(0, count * itemBytes);
  if (itemBytes > 1 && littleEndian !== MACHINE_IS_LITTLE_ENDIAN) swapBytes(copy, itemBytes);
  if (dtype === "float16") {
    const bits = new Uint16Array(copy.buffer, 0, count);
    const numbers = new Float32Array(count);
    for (let index = 0; index < count; index++) numbers[index] = float16FromBits(bits[index]);
    return numbers;
  }
  switch (dtype) {
    case "int8":
      return new Int8Array(copy.buffer, 0, count);
    case "uint8":
      return copy;
    case "int16":
      return new Int16Array(copy.buffer, 0, count);
    case "uint16":
      return new Uint16Array(copy.buffer, 0, count);
    case "int32":
      return new Int32Array(copy.buffer, 0, count);
    case "uint32":
      return new Uint32Array(copy.buffer, 0, count);
    case "int64":
      return new BigInt64Array(copy.buffer, 0, count);
    case "uint64":
      return new BigUint64Array(copy.buffer, 0, count);
    case "float32":
      return new Float32Array(copy.buffer, 0, count);
    case "float64":
      return new Float64Array(copy.buffer, 0, count);
  }
}

/** Write access to the numbers of any pixel array, whose element type TypeScript cannot name. */
type Numbers = { [index: number]: number | bigint };

/**
 * The numbers of an array of `rows × columns` stored column by column (Fortran order), row by row.
 */
export function rowsFromColumns(
  data: PixelArray,
  dtype: PixelType,
  rows: number,
  columns: number,
): PixelArray {
  const result = newPixelArray(dtype, rows * columns);
  const source = data as unknown as Numbers;
  const target = result as unknown as Numbers;
  for (let column = 0; column < columns; column++) {
    for (let row = 0; row < rows; row++)
      target[row * columns + column] = source[column * rows + row];
  }
  return result;
}
