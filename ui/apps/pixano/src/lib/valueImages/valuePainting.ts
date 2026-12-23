/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Paint a value image on a range with a palette (UI-93, UI-100, UI-102), into the RGBA bytes of
 * an `ImageData`, with no DOM: in the page or in a worker.
 *
 * A palette of N colors spreads them over the range as the gray palette spreads its 256 grays
 * (DATA-61): a number takes the color j, from 0 to N − 1, that is the count of the N − 1
 * thresholds `min + (k − 1/2) × (max − min) / (N − 1)`, k from 1 to N − 1, that it reaches. So
 * each number takes the nearest of the N colors, half up; the minimum and a number below it take
 * the first color, the maximum and a number above it the last one, an infinity included. With the
 * 256 grays, it is the gray of DATA-61, which the small pictures and the models get.
 *
 * The thresholds are exact fractions, and the numbers compare with them exactly (DATA-66), as the
 * server compares them (`_gray_thresholds`, `src/pixano/datasets/value_ranges.py`): a whole number
 * with the least whole number not below each threshold, a floating-point number with the least
 * 64-bit float not below it. A pixel that holds no value (`holdsValue`) is fully transparent: the
 * workspace draws a pattern behind it, which no palette gives (UI-102).
 */

import {
  approximate,
  approximateFraction,
  ceilDivide,
  compareExact,
  isValueRange,
  multiplyAdd,
  nearestFloat64,
  toBinaryRational,
  type ExactNumber,
  type ValueRange,
} from "./exactNumbers";
import { binaryParts, nextDown, nextUp } from "./floatBits";
import { NO_VALUE_COLOR, paletteOf, type PaletteName } from "./palettes";
import { MACHINE_IS_LITTLE_ENDIAN } from "./pixelBytes";
import type { ViewPixelValues } from "./pixelValues";
import {
  bytesOf,
  isBigIntType,
  kindOf,
  wholeTypeLimits,
  type PixelType,
  type ValueImage,
} from "./valueImage";
import {
  HALF,
  MAX_LISTED_INVALID_VALUES,
  MAX_LOOKUP_TYPE_BYTES,
  RGBA_CHANNELS,
  WORD_BITS,
  WORD_VALUES,
} from "./valueImageConstants";
import { holdsValueBy, pixelValidity, type PixelValidity } from "./valueRanges";

// ─── The thresholds between the colors ──────────────────────────────────────────

/** The thresholds between the colors of a palette on a range: `numerators[k − 1] × 2^shift / denominator`. */
interface ThresholdFractions {
  readonly numerators: readonly bigint[];
  readonly shift: number;
  readonly denominator: bigint;
}

/**
 * The N − 1 thresholds `min + (k − 1/2) × (max − min) / (N − 1)` of a palette of N colors on a
 * range, as exact fractions: with `min = L × 2^s` and `max = H × 2^s`, the k-th threshold is
 * `(2 (N − 1) L + (2k − 1) (H − L)) × 2^s / (2 (N − 1))`.
 */
function thresholdFractions(range: ValueRange, colors: number): ThresholdFractions {
  const low = toBinaryRational(range.min);
  const high = toBinaryRational(range.max);
  const shift = Math.min(low.exponent, high.exponent);
  const lowNumerator = low.numerator << BigInt(low.exponent - shift);
  const highNumerator = high.numerator << BigInt(high.exponent - shift);
  const steps = BigInt(colors - 1);
  const denominator = 2n * steps;
  const span = highNumerator - lowNumerator;
  const numerators: bigint[] = [];
  for (let k = 1n; k <= steps; k++)
    numerators.push(denominator * lowNumerator + (2n * k - 1n) * span);
  return { numerators, shift, denominator };
}

/** The least whole number not below each threshold. */
function wholeThresholds({ numerators, shift, denominator }: ThresholdFractions): bigint[] {
  return numerators.map((numerator) =>
    shift >= 0
      ? ceilDivide(numerator << BigInt(shift), denominator)
      : ceilDivide(numerator, denominator << BigInt(-shift)),
  );
}

/** Compare a 64-bit float with `numerator × 2^shift / denominator`, exactly: its sign. */
function compareWithFraction(
  value: number,
  numerator: bigint,
  shift: number,
  denominator: bigint,
): number {
  if (value === Infinity) return 1;
  if (value === -Infinity) return -1;
  const { mantissa, exponent } = binaryParts(value);
  // value × denominator against numerator × 2^shift, both as whole numbers.
  const common = Math.min(exponent, shift);
  const left = (mantissa * denominator) << BigInt(exponent - common);
  const right = numerator << BigInt(shift - common);
  return compareExact(left, right);
}

/** The least 64-bit float not below each threshold. */
function floatThresholds({ numerators, shift, denominator }: ThresholdFractions): number[] {
  return numerators.map((numerator) => {
    let least = approximateFraction(numerator, shift, denominator);
    while (compareWithFraction(least, numerator, shift, denominator) < 0) least = nextUp(least);
    for (;;) {
      const below = nextDown(least);
      if (compareWithFraction(below, numerator, shift, denominator) < 0) return least;
      least = below;
    }
  });
}

// ─── Painting ───────────────────────────────────────────────────────────────────

/** The count of the thresholds that a number reaches, found by halves among `bounds[1..]`. */
function searchColor(bounds: Float64Array, value: number, last: number): number {
  let low = 0;
  let high = last;
  while (low < high) {
    const middle = (low + high + 1) >>> 1;
    if (value >= bounds[middle]) low = middle;
    else high = middle - 1;
  }
  return low;
}

/** The line that guesses the color of a number from where it lies on the range: `⌊value × slope + intercept⌋`. */
function colorGuessOf(range: ValueRange, last: number): { slope: number; intercept: number } {
  const low = approximate(range.min);
  const high = approximate(range.max);
  let slope = last / (high - low);
  if (!Number.isFinite(slope) || slope === 0) slope = (last * HALF) / (high * HALF - low * HALF);
  return { slope, intercept: HALF - low * slope };
}

/** Whether a whole number of 8 or 16 bits: their colors are looked up, one per number of the type. */
function isLookedUp(image: ValueImage): boolean {
  return kindOf(image.dtype) !== "float" && bytesOf(image.dtype) <= MAX_LOOKUP_TYPE_BYTES;
}

/** Paint whole numbers of 8 or 16 bits: the color of each number of the type, looked up. */
function paintByLookup(
  image: ValueImage,
  validity: PixelValidity,
  colors: Uint32Array,
  fractions: ThresholdFractions,
  pixels: Uint32Array,
): void {
  const { min, max } = wholeTypeLimits(image.dtype);
  const smallest = Number(min);
  const size = Number(max - min) + 1;
  // Each threshold as a number, those beyond the type made one below or one above it.
  const thresholds = wholeThresholds(fractions).map((threshold) =>
    threshold < min ? smallest - 1 : threshold > max ? Number(max) + 1 : Number(threshold),
  );
  const lookup = new Uint32Array(size);
  let reached = 0;
  for (let slot = 0; slot < size; slot++) {
    const value = smallest + slot;
    while (reached < thresholds.length && thresholds[reached] <= value) reached++;
    lookup[slot] = holdsValueBy(value, validity) ? colors[reached] : NO_VALUE_COLOR;
  }
  const data = image.data as Int8Array | Uint8Array | Int16Array | Uint16Array;
  const offset = -smallest;
  for (let index = 0; index < pixels.length; index++) pixels[index] = lookup[data[index] + offset];
}

/**
 * Paint numbers that a 64-bit float holds exactly: whole numbers of 32 bits and floating-point
 * numbers. Each one's color is guessed from where it lies on the range, then checked against the
 * thresholds on either side, and searched for by halves when the guess misses.
 */
function paintNumbers(
  image: ValueImage,
  range: ValueRange,
  validity: PixelValidity,
  colors: Uint32Array,
  fractions: ThresholdFractions,
  pixels: Uint32Array,
): void {
  const last = colors.length - 1;
  // bounds[0] is reached by every number, bounds[k] is the k-th threshold, bounds[N] by none: NaN.
  const bounds = new Float64Array(colors.length + 1);
  bounds[0] = -Infinity;
  bounds[colors.length] = NaN;
  if (kindOf(image.dtype) === "float") bounds.set(floatThresholds(fractions), 1);
  else {
    const { min, max } = wholeTypeLimits(image.dtype);
    const thresholds = wholeThresholds(fractions).map((threshold) =>
      threshold <= min ? -Infinity : threshold > max ? Infinity : Number(threshold),
    );
    bounds.set(thresholds, 1);
  }
  const { slope, intercept } = colorGuessOf(range, last);

  const data = image.data as Float64Array;
  const floating = validity.floating;
  // A few invalid values compare one by one, faster than a set looks them up; -0 equals 0 either way.
  const invalid = Float64Array.from(validity.invalid ?? [], Number);
  const invalidSet = invalid.length > MAX_LISTED_INVALID_VALUES ? validity.invalid : null;
  const least = validity.least === null ? -Infinity : Number(validity.least);
  const greatest = validity.greatest === null ? Infinity : Number(validity.greatest);
  for (let index = 0; index < pixels.length; index++) {
    const value = data[index];
    let holds = !(floating && value !== value) && value >= least && value <= greatest;
    if (holds && invalidSet !== null) holds = !invalidSet.has(value);
    else
      for (let other = 0; holds && other < invalid.length; other++)
        holds = value !== invalid[other];
    if (!holds) {
      pixels[index] = NO_VALUE_COLOR;
      continue;
    }
    let color = Math.floor(value * slope + intercept);
    if (!(color >= 0)) color = 0;
    else if (color > last) color = last;
    if (!(value >= bounds[color]) || value >= bounds[color + 1])
      color = searchColor(bounds, value, last);
    pixels[index] = colors[color];
  }
}

// ─── Whole numbers of 64 bits ───────────────────────────────────────────────────

// A whole number of 64 bits is read as its two words of 32 bits, never as a `bigint`, which is slow
// to make and to compare: its low word unsigned, its high word signed for int64 and unsigned for
// uint64, in the order of the bytes of the machine, which the numbers of the file were put in.
const WORDS_PER_NUMBER = 2;
const LOW_WORD = MACHINE_IS_LITTLE_ENDIAN ? 0 : 1;
const HIGH_WORD = WORDS_PER_NUMBER - 1 - LOW_WORD;
const WORD_SHIFT = BigInt(WORD_BITS);
const LOW_WORD_MASK = BigInt(WORD_VALUES - 1);

/**
 * Whole numbers of 64 bits, each as its nearest 64-bit float and its two words. Two numbers
 * compare by their nearest floats, which rounding keeps in the order of the numbers, and by their
 * words when these floats are the same: the high words first, then the low words.
 */
interface SplitNumbers {
  readonly nearest: Float64Array;
  readonly high: Float64Array;
  readonly low: Float64Array;
}

/** Whole numbers of a type of 64 bits, split. */
function splitNumbersOf(values: readonly bigint[]): SplitNumbers {
  const nearest = new Float64Array(values.length);
  const high = new Float64Array(values.length);
  const low = new Float64Array(values.length);
  values.forEach((value, index) => {
    nearest[index] = Number(value);
    high[index] = Number(value >> WORD_SHIFT);
    low[index] = Number(value & LOW_WORD_MASK);
  });
  return { nearest, high, low };
}

/**
 * Bounds that the numbers of a type of 64 bits reach or not, split. A bound that every number of
 * the type reaches has -Infinity as its nearest float and its high word, and one that none reaches
 * +Infinity: each number tells them by its first comparison.
 */
function splitBoundsOf(bounds: readonly bigint[], dtype: PixelType): SplitNumbers {
  const { min, max } = wholeTypeLimits(dtype);
  const split = splitNumbersOf(bounds);
  bounds.forEach((bound, index) => {
    if (bound > min && bound <= max) return;
    const beyond = bound <= min ? -Infinity : Infinity;
    split.nearest[index] = beyond;
    split.high[index] = beyond;
  });
  return split;
}

/** Whether a number of 64 bits reaches the bound `k` whose nearest float is that of the number. */
function reachesByWords(bounds: SplitNumbers, k: number, high: number, low: number): boolean {
  const bound = bounds.high[k];
  return high > bound || (high === bound && low >= bounds.low[k]);
}

/** The count of the thresholds that a number of 64 bits reaches, found by halves among `bounds[1..]`. */
function searchSplitColor(
  bounds: SplitNumbers,
  nearest: number,
  high: number,
  low: number,
  last: number,
): number {
  let lowest = 0;
  let highest = last;
  while (lowest < highest) {
    const middle = (lowest + highest + 1) >>> 1;
    const bound = bounds.nearest[middle];
    if (nearest > bound || (nearest === bound && reachesByWords(bounds, middle, high, low)))
      lowest = middle;
    else highest = middle - 1;
  }
  return lowest;
}

/** The whole number of a type at or below an end of a range, or the end of the type beyond it. */
function wholeWithin(value: ExactNumber, min: bigint, max: bigint): bigint {
  if (typeof value === "number" && value <= Number(min)) return min;
  if (typeof value === "number" && value >= Number(max)) return max;
  const whole = typeof value === "bigint" ? value : BigInt(Math.floor(value));
  return whole < min ? min : whole > max ? max : whole;
}

/**
 * The line that guesses the color of a whole number of 64 bits from its offset to `base`, a number
 * of the type at the minimum of the range: on a narrow range of large numbers, the offset is exact
 * where the nearest 64-bit float of the number lies up to 1024 away from it.
 */
function offsetGuessOf(
  range: ValueRange,
  base: bigint,
  last: number,
): { slope: number; intercept: number } {
  const slope = last / nearestFloat64(multiplyAdd(range.min, -1, range.max));
  const intercept = HALF + nearestFloat64(multiplyAdd(range.min, -1, base)) * slope;
  // A range too wide for a 64-bit float guesses nothing: each number is searched for.
  return Number.isFinite(slope) && Number.isFinite(intercept)
    ? { slope, intercept }
    : { slope: 0, intercept: 0 };
}

/**
 * Paint whole numbers of 64 bits, compared exactly by their nearest floats and their words of 32
 * bits. Each one's color is guessed from where it lies on the range, as `paintNumbers` does, then
 * checked against the thresholds on either side, and searched for by halves when the guess misses.
 */
function paintBigInts(
  image: ValueImage,
  range: ValueRange,
  validity: PixelValidity,
  colors: Uint32Array,
  fractions: ThresholdFractions,
  pixels: Uint32Array,
): void {
  const last = colors.length - 1;
  const { min, max } = wholeTypeLimits(image.dtype);
  // bounds[0] is reached by every number, bounds[k] is the k-th threshold, bounds[N] by none.
  const bounds = splitBoundsOf([min, ...wholeThresholds(fractions), max + 1n], image.dtype);
  const boundNearest = bounds.nearest;
  // A number holds a value from the least of the valid range on, and none from above its greatest.
  const valid = splitBoundsOf(
    [
      validity.least === null ? min : BigInt(validity.least),
      validity.greatest === null ? max + 1n : BigInt(validity.greatest) + 1n,
    ],
    image.dtype,
  );
  const leastNearest = valid.nearest[0];
  const aboveNearest = valid.nearest[1];
  // A few invalid values compare one by one. More are looked up by their nearest float, and then
  // as `bigint`s for a number that may be one of them.
  const invalid = Array.from(validity.invalid ?? [], (value) => BigInt(value));
  const listed = invalid.length <= MAX_LISTED_INVALID_VALUES;
  const {
    nearest: invalidNearest,
    high: invalidHigh,
    low: invalidLow,
  } = splitNumbersOf(listed ? invalid : []);
  const invalidSet = listed ? null : validity.invalid;
  const nearInvalid = listed ? null : new Set(invalid.map(Number));
  const base = wholeWithin(range.min, min, max);
  const baseHigh = Number(base >> WORD_SHIFT);
  const baseLow = Number(base & LOW_WORD_MASK);
  const { slope, intercept } = offsetGuessOf(range, base, last);

  const data = image.data as BigInt64Array | BigUint64Array;
  const words = new Uint32Array(data.buffer, data.byteOffset, data.length * WORDS_PER_NUMBER);
  const signed = image.dtype === "int64";
  for (let index = 0; index < pixels.length; index++) {
    const word = index * WORDS_PER_NUMBER;
    const high = signed ? words[word + HIGH_WORD] | 0 : words[word + HIGH_WORD];
    const low = words[word + LOW_WORD];
    // The nearest float of the number, rounded once as `Number` rounds a bigint.
    const nearest = high * WORD_VALUES + low;
    let holds =
      (nearest > leastNearest ||
        (nearest === leastNearest && reachesByWords(valid, 0, high, low))) &&
      !(
        nearest > aboveNearest ||
        (nearest === aboveNearest && reachesByWords(valid, 1, high, low))
      );
    if (holds && nearInvalid !== null) {
      if (nearInvalid.has(nearest)) holds = !(invalidSet?.has(data[index]) ?? false);
    } else
      for (let other = 0; holds && other < invalidNearest.length; other++)
        holds =
          nearest !== invalidNearest[other] ||
          high !== invalidHigh[other] ||
          low !== invalidLow[other];
    if (!holds) {
      pixels[index] = NO_VALUE_COLOR;
      continue;
    }
    let color = Math.floor(((high - baseHigh) * WORD_VALUES + (low - baseLow)) * slope + intercept);
    if (!(color >= 0)) color = 0;
    else if (color > last) color = last;
    const below = boundNearest[color];
    const above = boundNearest[color + 1];
    if (
      !(nearest > below || (nearest === below && reachesByWords(bounds, color, high, low))) ||
      nearest > above ||
      (nearest === above && reachesByWords(bounds, color + 1, high, low))
    )
      color = searchSplitColor(bounds, nearest, high, low, last);
    pixels[index] = colors[color];
  }
}

/**
 * Paint a value image on a range with a palette (UI-93), its pixels that hold no value fully
 * transparent (UI-102), into the RGBA bytes of an `ImageData` of its size.
 *
 * @param image - The value image.
 * @param range - The range: the numbers below its minimum take the first color of the palette,
 *   those above its maximum the last one.
 * @param palette - The palette.
 * @param pixelValues - The pixel values of its view, which say which pixels hold no value; they
 *   apply to an image of their type only (DATA-64).
 * @param target - Bytes to paint into, `width × height × 4` of them, reused from one painting to
 *   the next; new ones when omitted.
 * @returns The RGBA bytes, row by row: `target` when given.
 * @throws RangeError for a range whose minimum is not below its maximum, or a target of another size.
 */
export function paintValueImage(
  image: ValueImage,
  range: ValueRange,
  palette: PaletteName,
  pixelValues?: ViewPixelValues | null,
  target?: Uint8ClampedArray,
): Uint8ClampedArray {
  if (!isValueRange(range.min, range.max)) {
    throw new RangeError(
      `a range goes from a minimum to a greater maximum, got ${String(range.min)} to ${String(range.max)}`,
    );
  }
  const count = image.width * image.height;
  const output = target ?? new Uint8ClampedArray(count * RGBA_CHANNELS);
  if (
    output.length !== count * RGBA_CHANNELS ||
    output.byteOffset % Uint32Array.BYTES_PER_ELEMENT !== 0
  ) {
    throw new RangeError(
      `an image of ${image.width} × ${image.height} pixels is painted into ${count * RGBA_CHANNELS} bytes ` +
        `that start on a multiple of 4, got ${output.length} at ${output.byteOffset}`,
    );
  }
  const pixels = new Uint32Array(output.buffer, output.byteOffset, count);
  const colors = paletteOf(palette).packed;
  const validity = pixelValidity(image.dtype, pixelValues);
  const fractions = thresholdFractions(range, colors.length);
  if (isBigIntType(image.dtype)) paintBigInts(image, range, validity, colors, fractions, pixels);
  else if (isLookedUp(image)) paintByLookup(image, validity, colors, fractions, pixels);
  else paintNumbers(image, range, validity, colors, fractions, pixels);
  return output;
}
