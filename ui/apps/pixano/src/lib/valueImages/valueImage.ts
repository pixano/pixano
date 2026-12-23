/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * A value image: one number per pixel, to read rather than to show as it is (DATA-59), decoded
 * by the type and the size that its file gives (DATA-64).
 *
 * Its numbers are kept exactly (DATA-66): whole numbers of 64 bits as `bigint`s, in a
 * `BigInt64Array` or a `BigUint64Array`; every other type as `number`s, each one the number of the
 * file. A float16 number is held in a `Float32Array`, which holds every float16 exactly.
 */

import { BITS_PER_BYTE } from "./valueImageConstants";

/** numpy's names of the types of the numbers of a value image (DATA-62), in the server's order. */
export const PIXEL_TYPES = [
  "int8",
  "int16",
  "int32",
  "int64",
  "uint8",
  "uint16",
  "uint32",
  "uint64",
  "float16",
  "float32",
  "float64",
] as const;

/** The type of the numbers of a value image, as numpy names it, whatever the order of its bytes. */
export type PixelType = (typeof PIXEL_TYPES)[number];

/** The kind of a type of numbers: signed or unsigned whole numbers, or floating-point numbers. */
export type PixelKind = "int" | "uint" | "float";

/** The numbers of a value image, row by row, in the byte order of this machine. */
export type PixelArray =
  | Int8Array
  | Uint8Array
  | Int16Array
  | Uint16Array
  | Int32Array
  | Uint32Array
  | BigInt64Array
  | BigUint64Array
  | Float32Array
  | Float64Array;

/** The format of the file of a value image, as an image row records it. */
export type ValueImageFormat = "NPY" | "PNG" | "TIFF";

/** A value image, decoded from its file. */
export interface ValueImage {
  /** The format of its file. */
  readonly format: ValueImageFormat;
  /** The type of its numbers, as its file gives it. */
  readonly dtype: PixelType;
  /** Its number of columns. */
  readonly width: number;
  /** Its number of rows. */
  readonly height: number;
  /** Its `width × height` numbers, row by row. */
  readonly data: PixelArray;
}

/** A file that the browser cannot show as an image. The message names the file and says why. */
export class ValueImageError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "ValueImageError";
  }
}

const PIXEL_TYPE_SET: ReadonlySet<string> = new Set(PIXEL_TYPES);

/** Whether a text is numpy's name of a type of DATA-62. */
export function isPixelType(value: unknown): value is PixelType {
  return typeof value === "string" && PIXEL_TYPE_SET.has(value);
}

/** The kind of the numbers of a type. */
export function kindOf(dtype: PixelType): PixelKind {
  if (dtype.startsWith("uint")) return "uint";
  if (dtype.startsWith("int")) return "int";
  return "float";
}

/** The bytes of each number of a type. */
export function bytesOf(dtype: PixelType): number {
  return Number(dtype.replace(/^\D+/, "")) / BITS_PER_BYTE;
}

/** Whether a type holds whole numbers. */
export function isWholeType(dtype: PixelType): boolean {
  return kindOf(dtype) !== "float";
}

/** Whether a type holds whole numbers of 64 bits, which a value image keeps as `bigint`s. */
export function isBigIntType(dtype: PixelType): boolean {
  return dtype === "int64" || dtype === "uint64";
}

/** The smallest and the largest numbers of a type of whole numbers, exactly. */
export function wholeTypeLimits(dtype: PixelType): { min: bigint; max: bigint } {
  const bits = BigInt(bytesOf(dtype) * BITS_PER_BYTE);
  if (kindOf(dtype) === "uint") return { min: 0n, max: (1n << bits) - 1n };
  return { min: -(1n << (bits - 1n)), max: (1n << (bits - 1n)) - 1n };
}

/** A new array of `length` numbers of a type, all 0. */
export function newPixelArray(dtype: PixelType, length: number): PixelArray {
  switch (dtype) {
    case "int8":
      return new Int8Array(length);
    case "uint8":
      return new Uint8Array(length);
    case "int16":
      return new Int16Array(length);
    case "uint16":
      return new Uint16Array(length);
    case "int32":
      return new Int32Array(length);
    case "uint32":
      return new Uint32Array(length);
    case "int64":
      return new BigInt64Array(length);
    case "uint64":
      return new BigUint64Array(length);
    case "float16":
    case "float32":
      return new Float32Array(length);
    case "float64":
      return new Float64Array(length);
  }
}

/**
 * The number of the pixel under a point given in image pixels, such as the pointer's, as the file
 * holds it (UI-101): a `bigint` for whole numbers of 64 bits, maybe NaN or an infinity among
 * floating-point numbers. The pixel at column `x` and row `y` covers `[x, x + 1) × [y, y + 1)`.
 *
 * @returns The number, or undefined for a point outside the image.
 */
export function valueAt(image: ValueImage, x: number, y: number): number | bigint | undefined {
  const column = Math.floor(x);
  const row = Math.floor(y);
  if (!(column >= 0 && row >= 0 && column < image.width && row < image.height)) return undefined;
  return image.data[row * image.width + column];
}
