/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of the pixel values of a view and of a range, kept exactly in the browser (DATA-66).
 *
 * A 64-bit float, which `response.json()` makes of every number of JSON, holds a whole number
 * exactly only up to 2^53: beyond it, 18446744073709551615 and 18446744073709551614 both read as
 * 18446744073709551616. So a whole number beyond ±(2^53 − 1) is a `bigint` here, every other
 * number a `number`. JavaScript compares a `number` with a `bigint` exactly, and refuses to mix
 * them in arithmetic: the functions here do the arithmetic. In JSON, such a whole number is the
 * string of its decimal digits, which reads back as a `bigint`, never through `Number` or
 * `parseFloat`.
 */

import { binaryParts } from "./floatBits";
import {
  BITS_PER_HEX_DIGIT,
  FLOAT64_MANTISSA_BITS,
  FLOAT64_SUBNORMAL_EXPONENT,
  HEX_RADIX,
  MAX_FLOAT64_DIGITS,
  MAX_TYPED_NUMBER_LENGTH,
  POWER_OF_TWO_STEP,
  QUOTIENT_BITS,
} from "./valueImageConstants";

/**
 * A finite number, exact: a `bigint` for a whole number beyond ±(2^53 − 1), a `number` otherwise.
 * A `number` may be a whole number beyond these bounds too, when it is the 64-bit float of a
 * pixel or of a typed decimal: it is exact as it is.
 */
export type ExactNumber = number | bigint;

/** A range of numbers of the files: its minimum and its maximum, the first below the second. */
export interface ValueRange {
  readonly min: ExactNumber;
  readonly max: ExactNumber;
}

// A whole number as JSON writes it beyond ±(2^53 − 1) (DATA-66): its decimal digits, a minus
// sign before them or not.
const WHOLE_NUMBER_TEXT = /^-?[0-9]+$/;

// A number that a person types: a sign or not, digits with a decimal point or not, an exponent or not.
const TYPED_NUMBER = /^([+-]?)([0-9]*)(?:\.([0-9]*))?(?:[eE]([+-]?[0-9]+))?$/;
const TRAILING_ZEROS = /0+$/;
const LEADING_ZEROS = /^0+/;

const MAX_SAFE = BigInt(Number.MAX_SAFE_INTEGER);
const MAX_FLOAT64 = BigInt(Number.MAX_VALUE);
// The digits of the largest 64-bit float, a minus sign before them: no longer text is read.
const MAX_WHOLE_TEXT_LENGTH = MAX_FLOAT64_DIGITS + 1;
const TEN = 10n;
// The base in which `toString` writes the bits of a whole number, one digit per bit.
const BINARY_RADIX = 2;

/** A whole number, as a `number` when a 64-bit float holds it exactly, else as a `bigint`. */
export function exactWhole(value: bigint): ExactNumber {
  return value <= MAX_SAFE && value >= -MAX_SAFE ? Number(value) : value;
}

/** Whether a value is a finite `number` or a `bigint`. */
export function isExactNumber(value: unknown): value is ExactNumber {
  return typeof value === "bigint" || (typeof value === "number" && Number.isFinite(value));
}

/**
 * Read a number of the pixel values that the routes answer (API-95, DATA-66): a finite JSON
 * number, or a string of decimal digits, which is the whole number that it writes.
 *
 * @throws TypeError for anything else, an infinity or a text of another kind included, and for a
 *   whole number beyond the largest 64-bit float, which the server refuses too.
 */
export function readExactNumber(value: unknown): ExactNumber {
  if (typeof value === "number" && Number.isFinite(value)) return value === 0 ? 0 : value;
  if (
    typeof value === "string" &&
    WHOLE_NUMBER_TEXT.test(value) &&
    value.length <= MAX_WHOLE_TEXT_LENGTH
  ) {
    const whole = BigInt(value);
    if (whole <= MAX_FLOAT64 && whole >= -MAX_FLOAT64) return exactWhole(whole);
  }
  throw new TypeError(
    `expected a finite number, or a whole number as the string of its digits, got ${shown(value)}`,
  );
}

/** A value that is not a number of the routes, as a message names it. */
function shown(value: unknown): string {
  if (typeof value === "string") return JSON.stringify(value);
  if (typeof value === "number" || typeof value === "bigint" || typeof value === "boolean") {
    return String(value);
  }
  if (value === null) return "null";
  if (value === undefined) return "undefined";
  return Array.isArray(value) ? "an array" : `a value of type ${typeof value}`;
}

/**
 * Write a number for JSON as DATA-66 says: a `bigint`, a whole number beyond ±(2^53 − 1), as the
 * string of its decimal digits; a `number` as a JSON number, which `JSON.stringify` writes as the
 * shortest text that reads back as the same 64-bit float. So a `bigint` reads back as a `bigint`
 * (`readExactNumber`), and a `number` as the same `number`, 1e21 included.
 */
export function exactToJson(value: ExactNumber): number | string {
  if (typeof value === "bigint")
    return value <= MAX_SAFE && value >= -MAX_SAFE ? Number(value) : value.toString();
  return value;
}

/**
 * A number as the JSON of a model call carries it (DATA-66): a JSON number, or the string of the
 * decimal digits of a whole number beyond ±(2^53 − 1).
 */
export type WireNumber = number | string;

/** A range as the JSON of a model call carries it: its minimum, then its maximum (UI-105). */
export type WireRange = readonly [WireNumber, WireNumber];

/**
 * Write a number for the JSON of a model call, which a server reads as an exact number (DATA-66):
 * a whole number beyond ±(2^53 − 1) as the string of its decimal digits, a `number` as much as a
 * `bigint`, and any other number as a JSON number. `JSON.stringify` writes a `number` beyond these
 * bounds as its shortest decimal, 2^64 as 18446744073709552000, which a reader of exact whole
 * numbers takes for another one; and it throws on a `bigint`. `exactToJson`, which writes the
 * numbers that the browser reads back itself, keeps a `number` as it is.
 */
export function exactToWire(value: ExactNumber): WireNumber {
  if (typeof value === "bigint") return exactToJson(value);
  return Number.isInteger(value) && !Number.isSafeInteger(value) ? BigInt(value).toString() : value;
}

/** Write a range for the JSON of a model call, each end exact (`exactToWire`). */
export function rangeToWire(range: ValueRange): WireRange {
  return [exactToWire(range.min), exactToWire(range.max)];
}

/** Compare two exact numbers: negative when `a` is below `b`, 0 when they are equal, positive above. */
export function compareExact(a: ExactNumber, b: ExactNumber): number {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

/** Whether two exact numbers are the same number, a `bigint` and a `number` included. */
export function sameNumber(a: ExactNumber, b: ExactNumber): boolean {
  return compareExact(a, b) === 0;
}

/** A 64-bit float near an exact number, to compute with: exact up to 2^53, rounded beyond. */
export function approximate(value: ExactNumber): number {
  return typeof value === "bigint" ? Number(value) : value;
}

/** Whether two numbers make a range: both finite, the first below the second. */
export function isValueRange(min: unknown, max: unknown): boolean {
  return isExactNumber(min) && isExactNumber(max) && min < max;
}

/** Whether two ranges are the same, number for number. */
export function sameRange(a: ValueRange, b: ValueRange): boolean {
  return sameNumber(a.min, b.min) && sameNumber(a.max, b.max);
}

/**
 * Read a number that a person typed, exactly (UI-95, DATA-66): `1500`, `-0.25`, `1.5e3`,
 * `18446744073709551615`. A whole number stays a whole number, a `bigint` beyond ±(2^53 − 1),
 * whether it is written with an exponent or not; any other number is the 64-bit float nearest to
 * it, which reads back as the text typed.
 *
 * @returns The number, or null for a text that writes no number, an infinity, NaN, or a number
 *   beyond the largest 64-bit float.
 */
export function parseTypedNumber(text: string): ExactNumber | null {
  const typed = text.trim();
  if (typed === "" || typed.length > MAX_TYPED_NUMBER_LENGTH) return null;
  const match = TYPED_NUMBER.exec(typed);
  if (match === null) return null;
  const [, sign, whole, fraction = "", exponentText = "0"] = match;
  if (whole === "" && fraction === "") return null;
  const digits = (whole + fraction).replace(LEADING_ZEROS, "");
  if (digits === "" || /^0*$/.test(digits)) return 0;
  // The number is `digits × 10^exponent`, its digits without their trailing zeros.
  const significant = digits.replace(TRAILING_ZEROS, "");
  const exponent = Number(exponentText) - fraction.length + (digits.length - significant.length);
  if (!Number.isFinite(exponent)) return null;
  if (exponent >= 0) {
    // A whole number: computed exactly, unless beyond any 64-bit float.
    if (significant.length + exponent > MAX_FLOAT64_DIGITS) return null;
    const magnitude = BigInt(significant) * TEN ** BigInt(exponent);
    if (magnitude > MAX_FLOAT64) return null;
    return exactWhole(sign === "-" ? -magnitude : magnitude);
  }
  const value = Number(typed);
  if (!Number.isFinite(value)) return null;
  return value === 0 ? 0 : value;
}

/** The exact value of a finite number, `numerator × 2^exponent`, to compute with exactly. */
export interface ExactRational {
  readonly numerator: bigint;
  readonly exponent: number;
}

/** Write an exact number as a whole number times a power of two, exactly. */
export function toBinaryRational(value: ExactNumber): ExactRational {
  if (typeof value === "bigint") return { numerator: value, exponent: 0 };
  const { mantissa, exponent } = binaryParts(value);
  return { numerator: mantissa, exponent };
}

/**
 * `a × b + c`, exactly, whatever the size of the three numbers: the converted value of a number of
 * the files, `number × scale + offset` (DATA-62), keeps every digit of each (DATA-66).
 */
export function multiplyAdd(a: ExactNumber, b: ExactNumber, c: ExactNumber): ExactRational {
  const x = toBinaryRational(a);
  const y = toBinaryRational(b);
  const z = toBinaryRational(c);
  const productExponent = x.exponent + y.exponent;
  const exponent = Math.min(productExponent, z.exponent);
  const numerator =
    ((x.numerator * y.numerator) << BigInt(productExponent - exponent)) +
    (z.numerator << BigInt(z.exponent - exponent));
  return { numerator, exponent };
}

/** Compare two exact rationals: negative when `a` is below `b`, 0 when they are equal, positive above. */
export function compareRationals(a: ExactRational, b: ExactRational): number {
  const exponent = Math.min(a.exponent, b.exponent);
  return compareExact(
    a.numerator << BigInt(a.exponent - exponent),
    b.numerator << BigInt(b.exponent - exponent),
  );
}

/** `x × 2^exponent`, without computing a power of two beyond the 64-bit floats. */
export function timesPowerOfTwo(x: number, exponent: number): number {
  let result = x;
  let remaining = exponent;
  while (remaining > POWER_OF_TWO_STEP) {
    result *= 2 ** POWER_OF_TWO_STEP;
    remaining -= POWER_OF_TWO_STEP;
  }
  while (remaining < -POWER_OF_TWO_STEP) {
    result *= 2 ** -POWER_OF_TWO_STEP;
    remaining += POWER_OF_TWO_STEP;
  }
  return result * 2 ** remaining;
}

/**
 * The 64-bit float nearest to an exact rational, the even one of two as near, as IEEE 754 rounds
 * the result of an operation: rounded once, to a subnormal number too, and to an infinity beyond
 * the largest 64-bit float.
 */
export function nearestFloat64({ numerator, exponent }: ExactRational): number {
  if (numerator === 0n) return 0;
  const magnitude = numerator < 0n ? -numerator : numerator;
  // The exponent of the highest bit, and that of the last bit that a 64-bit float keeps of the
  // number: 52 bits below the highest, never below the last bit of the subnormal numbers.
  const highest = magnitude.toString(BINARY_RADIX).length - 1 + exponent;
  const last = Math.max(highest - FLOAT64_MANTISSA_BITS, FLOAT64_SUBNORMAL_EXPONENT);
  let kept: bigint;
  if (exponent >= last) kept = magnitude << BigInt(exponent - last);
  else {
    const dropped = BigInt(last - exponent);
    kept = magnitude >> dropped;
    const rest = magnitude - (kept << dropped);
    const half = 1n << (dropped - 1n);
    if (rest > half || (rest === half && (kept & 1n) === 1n)) kept += 1n;
  }
  // At most 2^53, which a 64-bit float holds exactly, times a power of two that keeps it exact.
  const nearest = timesPowerOfTwo(Number(kept), last);
  return numerator < 0n ? -nearest : nearest;
}

/** The count of the bits of a whole number, give or take 3. */
function roughBitLength(value: bigint): number {
  return (value < 0n ? -value : value).toString(HEX_RADIX).length * BITS_PER_HEX_DIGIT;
}

/** A 64-bit float within a few units in the last place of `numerator × 2^shift / denominator`. */
export function approximateFraction(numerator: bigint, shift: number, denominator: bigint): number {
  if (numerator === 0n) return 0;
  // A quotient of some 64 bits, which `Number` rounds to 53.
  const scale = QUOTIENT_BITS - roughBitLength(numerator) + roughBitLength(denominator);
  const quotient =
    scale >= 0
      ? (numerator << BigInt(scale)) / denominator
      : numerator / (denominator << BigInt(-scale));
  return timesPowerOfTwo(Number(quotient), shift - scale);
}

/** Divide two whole numbers, rounding up: the least whole number not below `numerator / denominator`. */
export function ceilDivide(numerator: bigint, denominator: bigint): bigint {
  const quotient = numerator / denominator;
  const exact = quotient * denominator === numerator;
  return !exact && numerator > 0n === denominator > 0n ? quotient + 1n : quotient;
}

/** Divide two whole numbers, rounding down: the greatest whole number not above `numerator / denominator`. */
export function floorDivide(numerator: bigint, denominator: bigint): bigint {
  const quotient = numerator / denominator;
  const exact = quotient * denominator === numerator;
  return !exact && numerator > 0n !== denominator > 0n ? quotient - 1n : quotient;
}
