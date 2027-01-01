/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of value images as the app shows them: the number of a pixel as its file holds it
 * (UI-101), and with its converted value and its unit where its view declares them (UI-107), as
 * in `1500 (1.5 m)`.
 *
 * A number of the file shows exactly: a whole number in all its digits, beyond ±(2^53 − 1) too; a
 * float32 or a float16 as the shortest decimal that reads back as the same number of its type,
 * `0.1` and not `0.10000000149011612`, the nearest of them, and of two as near the one whose last
 * digit is even, as numpy writes it; a float64 as the shortest decimal that reads back as it. A
 * converted value is computed exactly, then shows with 6 significant digits at most.
 */

import {
  compareRationals,
  multiplyAdd,
  nearestFloat64,
  toBinaryRational,
  type ExactNumber,
  type ExactRational,
} from "./exactNumbers";
import { binaryParts, roundToFloat16 } from "./floatBits";
import { applicablePixelValues, type ViewPixelValues } from "./pixelValues";
import type { PixelType } from "./valueImage";
import {
  CONVERTED_SIGNIFICANT_DIGITS,
  FLOAT16_MAX_DIGITS,
  FLOAT32_MAX_DIGITS,
} from "./valueImageConstants";
import { holdsValue } from "./valueRanges";

/** What the readout of a pixel says after its number when the pixel holds no value (UI-101). */
export const NO_VALUE_TEXT = "no value";

// The digits and the exponent of a number written by `toExponential`, as `1.25e-7`.
const EXPONENTIAL_TEXT = /^(-?)(\d)(?:\.(\d+))?e([+-]\d+)$/;

const DECIMAL_BASE = 10n;

/** A finite 64-bit float as the shortest decimal that reads back as it; -0 as `-0`. */
function float64Text(value: number): string {
  if (Number.isNaN(value)) return "NaN";
  if (Object.is(value, -0)) return "-0";
  return String(value);
}

/**
 * Whether a number above 0 lies exactly halfway between `low × 10^exponent` and
 * `(low + 1) × 10^exponent`: whether `magnitude × 2 = (2 low + 1) × 10^exponent`, compared as
 * whole numbers.
 */
function isHalfway(magnitude: number, low: bigint, exponent: number): boolean {
  const binary = binaryParts(magnitude);
  let left = binary.mantissa;
  let right = 2n * low + 1n;
  const twos = binary.exponent + 1;
  if (twos >= 0) left <<= BigInt(twos);
  else right <<= BigInt(-twos);
  if (exponent >= 0) right *= DECIMAL_BASE ** BigInt(exponent);
  else left *= DECIMAL_BASE ** BigInt(-exponent);
  return left === right;
}

/**
 * The shortest decimal that reads back as a number of a type of fewer bits than a 64-bit float:
 * among the decimals of 1, 2, … digits, the first that the type rounds back to it, the nearest to
 * it, and of two as near the one whose last digit is even, as numpy writes the number, and as
 * JavaScript's own `Number.prototype.toString` writes a 64-bit float.
 *
 * Of `digits` digits, `toExponential` gives the decimal nearest to the number, the greater one of
 * two as near. When the type does not round it back to the number, the one beyond it, on the side
 * where the gaps between the numbers of the type are wider, may.
 */
function shortestDecimal(
  value: number,
  maxDigits: number,
  roundToType: (x: number) => number,
): string {
  if (value === 0) return float64Text(value);
  for (let digits = 1; digits <= maxDigits; digits++) {
    const match = EXPONENTIAL_TEXT.exec(value.toExponential(digits - 1));
    if (match === null) break;
    const [, sign, first, rest = "", exponentText] = match;
    const nearest = BigInt(first + rest);
    const exponent = Number(exponentText) - rest.length;
    const decimalOf = (candidate: bigint) => Number(`${sign}${candidate}e${exponent}`);
    const readsBack = (candidate: bigint) => roundToType(decimalOf(candidate)) === value;
    if (readsBack(nearest)) {
      const below = nearest - 1n;
      const even =
        nearest % 2n !== 0n && isHalfway(Math.abs(value), below, exponent) && readsBack(below);
      return float64Text(decimalOf(even ? below : nearest));
    }
    for (const candidate of [nearest - 1n, nearest + 1n])
      if (readsBack(candidate)) return float64Text(decimalOf(candidate));
  }
  return float64Text(value);
}

/**
 * The number of a pixel as its file holds it (UI-101): a whole number in all its digits, a
 * floating-point number as the shortest decimal that reads back as the same number of its type,
 * NaN and the infinities as `NaN`, `Infinity` and `-Infinity`.
 *
 * @param value - The number, of type `dtype`: a `bigint` for whole numbers of 64 bits.
 * @param dtype - The type of the numbers of the file.
 */
export function formatPixelNumber(value: number | bigint, dtype: PixelType): string {
  if (typeof value === "bigint") return value.toString();
  if (!Number.isFinite(value)) return float64Text(value);
  if (dtype === "float32") return shortestDecimal(value, FLOAT32_MAX_DIGITS, Math.fround);
  if (dtype === "float16") return shortestDecimal(value, FLOAT16_MAX_DIGITS, roundToFloat16);
  return float64Text(value);
}

/**
 * An exact number, such as an end of a range, in all its digits (DATA-66): a whole number beyond
 * ±(2^53 − 1) in all its digits too, any other as the shortest decimal that reads back as it.
 */
export function formatExactNumber(value: ExactNumber): string {
  if (typeof value === "bigint") return value.toString();
  return value === 0 ? "0" : float64Text(value);
}

/** A converted value with 6 significant digits at most, its trailing zeros dropped: `1.5`, `1234570`. */
export function formatConvertedValue(value: number): string {
  if (!Number.isFinite(value)) return float64Text(value);
  const rounded = Number(value.toPrecision(CONVERTED_SIGNIFICANT_DIGITS));
  return rounded === 0 ? "0" : String(rounded);
}

/**
 * The converted value of a number of the files, `number × scale + offset` (DATA-62), exactly: a
 * number, a scale or an offset beyond ±(2^53 − 1) keeps every digit (DATA-66).
 */
function exactConvertedValue(value: number | bigint, pixelValues: ViewPixelValues): ExactRational {
  return multiplyAdd(value, pixelValues.scale, pixelValues.offset);
}

/**
 * The converted value of a number of the files, `number × scale + offset` (DATA-62): computed
 * exactly, then rounded once to the nearest 64-bit float.
 */
export function convertedValue(value: number | bigint, pixelValues: ViewPixelValues): number {
  return nearestFloat64(exactConvertedValue(value, pixelValues));
}

/** What a view declares beside a number of its files (UI-107). */
interface Conversion {
  /** The converted value, as `formatConvertedValue` writes it; null when it is the number itself. */
  readonly converted: string | null;
  /** The unit of the converted value, or "" when the view declares none. */
  readonly unit: string;
}

/**
 * The converted value and the unit of a number of the files (UI-107): null when the view declares
 * neither a unit nor a conversion, and for NaN and the infinities. Whether the conversion leaves
 * the number as it is is decided on the exact converted value: an offset of 1 changes a number
 * beyond 2^53, which a 64-bit float would round back to it.
 */
function conversionOf(
  value: number | bigint,
  pixelValues: ViewPixelValues | null | undefined,
): Conversion | null {
  if (!pixelValues) return null;
  if (typeof value === "number" && !Number.isFinite(value)) return null;
  const exact = exactConvertedValue(value, pixelValues);
  const unchanged = compareRationals(exact, toBinaryRational(value)) === 0;
  const unit = pixelValues.unit ?? "";
  if (unchanged && unit === "") return null;
  return { converted: unchanged ? null : formatConvertedValue(nearestFloat64(exact)), unit };
}

/** A text and a unit after it, when there is one. */
function withUnit(text: string, unit: string): string {
  return unit === "" ? text : `${text} ${unit}`;
}

/**
 * A number of the files with its converted value and its unit, where its view declares them
 * (UI-107): `1500 (1.5 m)`; `20 °C` for a number that the conversion leaves as it is, which shows
 * once, with its unit; `1500 (1.5)` for a conversion without a unit; `1500` for a view that
 * declares neither. NaN and the infinities show alone.
 *
 * @param value - The number: of a pixel, or an end of a range or of the scale.
 * @param dtype - The type of the numbers of the file, to show a pixel's number as its file holds it;
 *   null for an end of a range, which shows in all its digits (`formatExactNumber`).
 * @param pixelValues - The pixel values that apply to the image (`applicablePixelValues`): none for
 *   a file of another type than the declared one, whose numbers show unconverted (UI-108).
 */
export function formatValue(
  value: number | bigint,
  dtype: PixelType | null,
  pixelValues: ViewPixelValues | null | undefined,
): string {
  const text = dtype === null ? formatExactNumber(value) : formatPixelNumber(value, dtype);
  const suffix = formatValueSuffix(value, pixelValues);
  return suffix === "" ? text : `${text} ${suffix}`;
}

/**
 * What follows a number of the files where its view declares a unit or a conversion (UI-107), as
 * `formatValue` writes it after the number: `(1.5 m)` after `1500`, `°C` after a number that the
 * conversion leaves as it is, `(1.5)` for a conversion without a unit; nothing for a view that
 * declares neither, nor after NaN and the infinities. A field that holds the number itself, such
 * as an end of a range that the person types, shows it beside the field.
 *
 * @param value - The number, as the file holds it.
 * @param pixelValues - The pixel values that apply to the image (`applicablePixelValues`).
 */
export function formatValueSuffix(
  value: number | bigint,
  pixelValues: ViewPixelValues | null | undefined,
): string {
  const conversion = conversionOf(value, pixelValues);
  if (conversion === null) return "";
  if (conversion.converted === null) return conversion.unit;
  return `(${withUnit(conversion.converted, conversion.unit)})`;
}

/**
 * What the app shows of the pixel under the pointer (UI-101, UI-107): its number as its file
 * holds it, with its converted value and its unit. When the pixel holds no value, NaN, an invalid
 * value or a number outside the valid range, it says so beside them: `65535 (65.535 m, no value)`,
 * `0 m (no value)` for a number that the conversion leaves as it is, `NaN (no value)`.
 *
 * @param value - The number of the pixel (`valueAt`).
 * @param dtype - The type of the numbers of the file.
 * @param pixelValues - The pixel values of the view; they apply to a file of their type only.
 */
export function formatPixelReadout(
  value: number | bigint,
  dtype: PixelType,
  pixelValues: ViewPixelValues | null | undefined,
): string {
  const applicable = applicablePixelValues(pixelValues, dtype);
  if (holdsValue(value, dtype, applicable)) return formatValue(value, dtype, applicable);
  const text = formatPixelNumber(value, dtype);
  const conversion = conversionOf(value, applicable);
  if (conversion === null) return `${text} (${NO_VALUE_TEXT})`;
  if (conversion.converted === null) return `${withUnit(text, conversion.unit)} (${NO_VALUE_TEXT})`;
  return `${text} (${withUnit(conversion.converted, conversion.unit)}, ${NO_VALUE_TEXT})`;
}
