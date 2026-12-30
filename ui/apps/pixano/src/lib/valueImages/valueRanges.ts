/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Which pixels of a value image hold a value, and its ranges, computed as the server computes
 * them (`holds_value`, `automatic_range`, `src/pixano/datasets/value_ranges.py`).
 *
 * - A pixel holds no value when it is NaN, when its number is one of the invalid values that its
 *   view declares, or when it lies outside the valid range that its view declares (data-model.md).
 *   The invalid values compare as numbers of the declared type (DATA-62): in a `float32` view, the
 *   invalid value 0.1 is `Math.fround(0.1)`; in a `uint64` view, 18446744073709551615 and
 *   18446744073709551614 stay two numbers. The ends of the valid range compare exactly.
 * - The automatic range of an image goes from the 1st to the 99th percentile of its valid, finite
 *   values, by the nearest rank (DATA-60), the same for the browser, the small pictures and the
 *   models: `tests/assets/value_images/automatic_ranges.json` holds the cases that all three pass.
 * - The whole extent of an image goes from the smallest of its valid, finite values to the
 *   largest (UI-96).
 *
 * The pixel values of a view apply only to a file of the type that they declare (DATA-64): a file
 * of another type is read without them, every finite number valid.
 */

import { approximate, exactWhole, type ExactNumber, type ValueRange } from "./exactNumbers";
import { nextDown, nextUp, roundToFloat16 } from "./floatBits";
import { applicablePixelValues, type ViewPixelValues } from "./pixelValues";
import {
  bytesOf,
  isBigIntType,
  kindOf,
  wholeTypeLimits,
  type PixelArray,
  type PixelType,
  type ValueImage,
} from "./valueImage";
import {
  AUTOMATIC_HIGH_PERCENTILE,
  AUTOMATIC_LOW_PERCENTILE,
  MAX_COUNTED_TYPE_BYTES,
  PERCENT,
} from "./valueImageConstants";

// ─── Which pixels hold a value ──────────────────────────────────────────────────

/**
 * What a pixel of a type must be to hold a value, in the numbers of its type: its invalid values
 * rounded to the type, and the ends of the valid range made into the least and the greatest
 * numbers of the type's own kind that lie within it, so that each pixel compares with them
 * exactly, without arithmetic.
 */
export interface PixelValidity {
  /** Whether the numbers are floating-point numbers, of which NaN holds no value. */
  readonly floating: boolean;
  /** The invalid values, as numbers of the type: `bigint`s for whole numbers of 64 bits. */
  readonly invalid: ReadonlySet<number | bigint> | null;
  /** The least number that holds a value, or null when the view declares no valid range. */
  readonly least: number | bigint | null;
  /** The greatest number that holds a value, or null when the view declares no valid range. */
  readonly greatest: number | bigint | null;
}

/** The least 64-bit float not below an exact number. */
function leastFloatAtLeast(value: ExactNumber): number {
  if (typeof value === "number") return value;
  const nearest = Number(value);
  return nearest < value ? nextUp(nearest) : nearest;
}

/** The greatest 64-bit float not above an exact number. */
function greatestFloatAtMost(value: ExactNumber): number {
  if (typeof value === "number") return value;
  const nearest = Number(value);
  return nearest > value ? nextDown(nearest) : nearest;
}

/** The least whole number not below an exact number, exactly. */
function ceilWhole(value: ExactNumber): bigint {
  return typeof value === "bigint" ? value : BigInt(Math.ceil(value));
}

/** The greatest whole number not above an exact number, exactly. */
function floorWhole(value: ExactNumber): bigint {
  return typeof value === "bigint" ? value : BigInt(Math.floor(value));
}

/** An invalid value as a number of a type (DATA-62), or null when the type holds no such number. */
function asTypeNumber(value: ExactNumber, dtype: PixelType): number | bigint | null {
  switch (kindOf(dtype)) {
    case "float":
      if (dtype === "float32") return Math.fround(approximate(value));
      if (dtype === "float16") return roundToFloat16(approximate(value));
      return approximate(value);
    default: {
      if (typeof value === "number" && !Number.isInteger(value)) return null;
      const whole = typeof value === "bigint" ? value : BigInt(value);
      const { min, max } = wholeTypeLimits(dtype);
      if (whole < min || whole > max) return null;
      return isBigIntType(dtype) ? whole : Number(whole);
    }
  }
}

/**
 * What a pixel of a type must be to hold a value, by the pixel values of its view, which apply
 * only to pixels of the type that they declare (DATA-64).
 */
export function pixelValidity(
  dtype: PixelType,
  pixelValues: ViewPixelValues | null | undefined,
): PixelValidity {
  const declared = applicablePixelValues(pixelValues, dtype);
  const floating = kindOf(dtype) === "float";
  let invalid: Set<number | bigint> | null = null;
  if (declared && declared.invalidValues.length > 0) {
    invalid = new Set();
    for (const value of declared.invalidValues) {
      const typed = asTypeNumber(value, dtype);
      if (typed !== null) invalid.add(typed);
    }
  }
  const validRange = declared?.validRange ?? null;
  if (validRange === null) return { floating, invalid, least: null, greatest: null };
  if (floating) {
    return {
      floating,
      invalid,
      least: leastFloatAtLeast(validRange.min),
      greatest: greatestFloatAtMost(validRange.max),
    };
  }
  const least = ceilWhole(validRange.min);
  const greatest = floorWhole(validRange.max);
  if (isBigIntType(dtype)) return { floating, invalid, least, greatest };
  // Whole numbers of 32 bits or fewer compare as 64-bit floats, which hold each of them exactly;
  // an end far beyond them may round, and stays beyond them.
  return { floating, invalid, least: Number(least), greatest: Number(greatest) };
}

/** Whether a number of a pixel holds a value, by what its type must be (`pixelValidity`). */
export function holdsValueBy(value: number | bigint, validity: PixelValidity): boolean {
  if (validity.floating && Number.isNaN(value)) return false;
  if (validity.invalid !== null && validity.invalid.has(value)) return false;
  if (validity.least !== null && value < validity.least) return false;
  if (validity.greatest !== null && value > validity.greatest) return false;
  return true;
}

/**
 * Whether the number of a pixel, as the file holds it, holds a value (UI-101, UI-102): it is not
 * NaN, not one of the invalid values of its view, and within its valid range.
 *
 * @param value - The number, of type `dtype`: a `bigint` for whole numbers of 64 bits.
 * @param dtype - The type of the numbers of the file.
 * @param pixelValues - The pixel values of its view; they apply to a file of their type only.
 */
export function holdsValue(
  value: number | bigint,
  dtype: PixelType,
  pixelValues: ViewPixelValues | null | undefined,
): boolean {
  return holdsValueBy(value, pixelValidity(dtype, pixelValues));
}

/** Which pixels of an image hold a value: 1 where one does, 0 where none does, row by row. */
export function valueMask(
  image: ValueImage,
  pixelValues: ViewPixelValues | null | undefined,
): Uint8Array {
  const validity = pixelValidity(image.dtype, pixelValues);
  const mask = new Uint8Array(image.data.length);
  const data = image.data;
  for (let index = 0; index < data.length; index++)
    mask[index] = holdsValueBy(data[index], validity) ? 1 : 0;
  return mask;
}

// ─── The automatic range and the whole extent ───────────────────────────────────

/** The ranges of an image, computed from its valid, finite values. */
export interface ValueStatistics {
  /** How many pixels hold a valid, finite value. */
  readonly count: number;
  /** Its automatic range (DATA-60). */
  readonly automaticRange: ValueRange;
  /** Its smallest and its largest valid, finite values, which may be one; null when it holds none. */
  readonly extent: { readonly min: ExactNumber; readonly max: ExactNumber } | null;
}

/** The 0-based positions of the nearest ranks ⌈N/100⌉ and ⌈99N/100⌉ among N sorted values. */
function percentileRanks(count: number): [number, number] {
  const rank = (percentile: number) => Math.floor((percentile * count + PERCENT - 1) / PERCENT) - 1;
  return [rank(AUTOMATIC_LOW_PERCENTILE), rank(AUTOMATIC_HIGH_PERCENTILE)];
}

type NumberArray = Float32Array | Float64Array | Int32Array | Uint32Array;

/**
 * Put the `k`-th smallest number of `values[left..right]` at `k`, the smaller ones before it and
 * the greater ones after it (Hoare's selection, with the median of three as pivot).
 */
function select(values: NumberArray, k: number, left: number, right: number): void {
  let low = left;
  let high = right;
  while (high > low) {
    const a = values[low];
    const b = values[(low + high) >>> 1];
    const c = values[high];
    const pivot = a < b ? (b < c ? b : a < c ? c : a) : a < c ? a : b < c ? c : b;
    let i = low;
    let j = high;
    while (i <= j) {
      while (values[i] < pivot) i++;
      while (values[j] > pivot) j--;
      if (i <= j) {
        const swapped = values[i];
        values[i] = values[j];
        values[j] = swapped;
        i++;
        j--;
      }
    }
    if (k <= j) high = j;
    else if (k >= i) low = i;
    else return;
  }
}

/** A container for the valid, finite numbers of an image, of the kind of its numbers. */
function valuesArray(
  data: PixelArray,
  length: number,
): NumberArray | BigInt64Array | BigUint64Array {
  if (data instanceof Float64Array) return new Float64Array(length);
  if (data instanceof Float32Array) return new Float32Array(length);
  if (data instanceof BigInt64Array) return new BigInt64Array(length);
  if (data instanceof BigUint64Array) return new BigUint64Array(length);
  if (data instanceof Uint32Array) return new Uint32Array(length);
  return new Int32Array(length);
}

/** The automatic range from the two percentiles and the extent of the valid, finite values (DATA-60). */
function automaticFrom(
  dtype: PixelType,
  low: number | bigint,
  high: number | bigint,
  smallest: number | bigint,
  largest: number | bigint,
): ValueRange {
  let minimum = low;
  let maximum = high;
  if (minimum === maximum) {
    minimum = smallest;
    maximum = largest;
  }
  if (kindOf(dtype) !== "float") {
    // Exact, as whole numbers: 2^64 − 1 gives 2^64.
    const min = typeof minimum === "bigint" ? minimum : BigInt(minimum);
    const max = typeof maximum === "bigint" ? maximum : BigInt(maximum);
    return min < max
      ? { min: exactWhole(min), max: exactWhole(max) }
      : { min: exactWhole(min), max: exactWhole(min + 1n) };
  }
  // In 64-bit floats, whatever the type. `+ 0` writes −0 as 0.
  const min = Number(minimum) + 0;
  const max = Number(maximum) + 0;
  if (min < max) return { min, max };
  let above = min + 1;
  if (above === min) above = nextUp(min);
  if (!Number.isFinite(above)) return { min: nextDown(min), max: min };
  return { min, max: above };
}

/** The statistics of an image of whole numbers of 8 or 16 bits, from the count of each number. */
function countedStatistics(image: ValueImage, validity: PixelValidity): ValueStatistics {
  const { min: typeMin, max: typeMax } = wholeTypeLimits(image.dtype);
  const offset = -Number(typeMin);
  const size = Number(typeMax - typeMin) + 1;
  const holds = new Uint8Array(size);
  for (let index = 0; index < size; index++)
    holds[index] = holdsValueBy(index - offset, validity) ? 1 : 0;
  const counts = new Float64Array(size);
  const data = image.data as Int8Array | Uint8Array | Int16Array | Uint16Array;
  let count = 0;
  for (let index = 0; index < data.length; index++) {
    const slot = data[index] + offset;
    if (holds[slot] === 1) {
      counts[slot]++;
      count++;
    }
  }
  if (count === 0) return { count, automaticRange: { min: 0, max: 1 }, extent: null };
  const [lowRank, highRank] = percentileRanks(count);
  let smallest = -1;
  let largest = -1;
  let low = -1;
  let high = -1;
  let seen = 0;
  for (let slot = 0; slot < size; slot++) {
    if (counts[slot] === 0) continue;
    if (smallest < 0) smallest = slot;
    largest = slot;
    const before = seen;
    seen += counts[slot];
    if (low < 0 && lowRank < seen && lowRank >= before) low = slot;
    if (high < 0 && highRank < seen && highRank >= before) high = slot;
  }
  return {
    count,
    automaticRange: automaticFrom(
      image.dtype,
      low - offset,
      high - offset,
      smallest - offset,
      largest - offset,
    ),
    extent: { min: smallest - offset, max: largest - offset },
  };
}

/** The statistics of any other image, from its valid, finite values. */
function selectedStatistics(image: ValueImage, validity: PixelValidity): ValueStatistics {
  const data = image.data;
  const values = valuesArray(data, data.length);
  let count = 0;
  let smallest: number | bigint | null = null;
  let largest: number | bigint | null = null;
  const writable = values as unknown as { [index: number]: number | bigint };
  for (let index = 0; index < data.length; index++) {
    const value = data[index];
    if (!holdsValueBy(value, validity)) continue;
    if (validity.floating && (value === Infinity || value === -Infinity)) continue;
    writable[count++] = value;
    if (smallest === null || value < smallest) smallest = value;
    if (largest === null || value > largest) largest = value;
  }
  if (count === 0 || smallest === null || largest === null) {
    return { count: 0, automaticRange: { min: 0, max: 1 }, extent: null };
  }
  const [lowRank, highRank] = percentileRanks(count);
  let low: number | bigint;
  let high: number | bigint;
  if (values instanceof BigInt64Array || values instanceof BigUint64Array) {
    // The native sort of 64-bit whole numbers is faster than a selection of `bigint`s.
    const sorted = values.subarray(0, count).sort();
    low = sorted[lowRank];
    high = sorted[highRank];
  } else {
    select(values, lowRank, 0, count - 1);
    low = values[lowRank];
    select(values, highRank, lowRank, count - 1);
    high = values[highRank];
  }
  const extent = isBigIntType(image.dtype)
    ? { min: exactWhole(smallest as bigint), max: exactWhole(largest as bigint) }
    : { min: Number(smallest) + 0, max: Number(largest) + 0 };
  return {
    count,
    automaticRange: automaticFrom(image.dtype, low, high, smallest, largest),
    extent,
  };
}

/**
 * The automatic range of an image (DATA-60) and the extent of its valid, finite values (UI-96),
 * which the pixel values of its view leave out when they apply to its type (DATA-64).
 *
 * The automatic range goes from the 1st to the 99th percentile of the valid, finite values, each
 * taken by the nearest rank, so that it is one of these values; from the smallest to the largest
 * when the two are equal. When they all equal `v`, it goes from `v` to `v + 1`: exactly for whole
 * numbers, so that 2^64 − 1 gives 2^64; in 64-bit floats otherwise, to the next 64-bit float above
 * `v` where adding 1 gives `v` again, and from the one below `v` to `v` where that one is not
 * finite. With no valid, finite value, it goes from 0 to 1.
 */
export function valueStatistics(
  image: ValueImage,
  pixelValues?: ViewPixelValues | null,
): ValueStatistics {
  const validity = pixelValidity(image.dtype, pixelValues);
  const counted = kindOf(image.dtype) !== "float" && bytesOf(image.dtype) <= MAX_COUNTED_TYPE_BYTES;
  return counted ? countedStatistics(image, validity) : selectedStatistics(image, validity);
}

/** The automatic range of an image (DATA-60): see `valueStatistics`. */
export function automaticRange(
  image: ValueImage,
  pixelValues?: ViewPixelValues | null,
): ValueRange {
  return valueStatistics(image, pixelValues).automaticRange;
}

/**
 * The whole extent of an image's valid, finite values, from the smallest to the largest (UI-96).
 * When the image does not hold two different ones, its automatic range stands for it.
 */
export function wholeExtent(statistics: ValueStatistics): ValueRange {
  const { extent, automaticRange: automatic } = statistics;
  return extent !== null && extent.min < extent.max ? extent : automatic;
}
