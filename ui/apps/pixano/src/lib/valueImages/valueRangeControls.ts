/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The two ends of a range in the Display settings (UI-95): a slider over a span, and two fields
 * where the person types them.
 *
 * - The slider runs over positions 0 to `steps`, each one a number of the span: a whole number of
 *   the files for an image of whole numbers, computed exactly, beyond 2^53 too; a decimal of as
 *   few digits as its position needs otherwise. When one thumb moves, the other end stays as it
 *   was, exactly, even outside the span, where its thumb stops at the edge.
 * - A typed end is read exactly (`parseTypedNumber`), may lie outside the span, and shows as it
 *   was typed for as long as it is the end of the range.
 * - A range whose minimum is not below its maximum is not taken.
 */

import {
  approximate,
  compareExact,
  exactWhole,
  isValueRange,
  parseTypedNumber,
  sameNumber,
  sameRange,
  type ExactNumber,
  type ValueRange,
} from "./exactNumbers";
import { formatExactNumber } from "./valueFormatting";
import { isWholeType, type PixelType } from "./valueImage";
import { FLOAT64_SIGNIFICANT_DIGITS, RANGE_SLIDER_STEPS } from "./valueImageConstants";

/** The positions of a slider over a span of numbers. */
export interface SliderScale {
  /** The last position: the slider runs from 0 to it, by steps of 1. */
  readonly steps: number;
  /** The number at a position, exact. */
  valueAt(position: number): ExactNumber;
  /** The position nearest to a number, at an edge for a number outside the span. */
  positionOf(value: ExactNumber): number;
}

/** An end of a range. */
export type RangeEnd = "min" | "max";

/** What the person typed for the ends of a range of a view, as they typed it. */
export type TypedEnds = Readonly<Partial<Record<RangeEnd, string>>>;

function clampPosition(position: number, steps: number): number {
  if (!Number.isFinite(position)) return position > 0 ? steps : 0;
  return Math.min(steps, Math.max(0, Math.round(position)));
}

/** The least whole number not below a number, exactly. */
function ceilWhole(value: ExactNumber): bigint {
  return typeof value === "bigint" ? value : BigInt(Math.ceil(value));
}

/** The greatest whole number not above a number, exactly. */
function floorWhole(value: ExactNumber): bigint {
  return typeof value === "bigint" ? value : BigInt(Math.floor(value));
}

/** A slider over the whole numbers from `low` to `high`, `low` below `high`. */
function wholeScale(low: bigint, high: bigint): SliderScale {
  const span = high - low;
  const maxSteps = BigInt(RANGE_SLIDER_STEPS);
  const everyNumber = span <= maxSteps;
  const steps = everyNumber ? Number(span) : RANGE_SLIDER_STEPS;
  const stepsBig = BigInt(steps);
  const lowNumber = Number(low);
  const spanNumber = Number(span);
  return {
    steps,
    valueAt(position) {
      const at = BigInt(clampPosition(position, steps));
      // The whole number nearest to low + span × at / steps, half up, exactly.
      const offset = everyNumber ? at : (2n * span * at + stepsBig) / (2n * stepsBig);
      return exactWhole(low + offset);
    },
    positionOf(value) {
      const offset = typeof value === "bigint" ? Number(value - low) : value - lowNumber;
      return clampPosition((offset / spanNumber) * steps, steps);
    },
  };
}

/** A number near `value` with as few significant digits as a slider of steps of `step` needs. */
function roundToStep(value: number, step: number): number {
  if (value === 0 || !(step > 0) || !Number.isFinite(step)) return value;
  const digits = Math.floor(Math.log10(Math.abs(value))) - Math.floor(Math.log10(step)) + 1;
  const precision = Math.min(FLOAT64_SIGNIFICANT_DIGITS, Math.max(1, digits));
  return Number(value.toPrecision(precision));
}

/** A slider over the 64-bit floats from `low` to `high`, `low` below `high`. */
function floatScale(low: number, high: number): SliderScale {
  const steps = RANGE_SLIDER_STEPS;
  // Halved first, the span stays finite between the two largest floats of opposite signs.
  const halfSpan = high / 2 - low / 2;
  const step = (halfSpan / steps) * 2;
  return {
    steps,
    valueAt(position) {
      const at = clampPosition(position, steps);
      if (at === 0) return low;
      if (at === steps) return high;
      const place = at / steps;
      const exact = low * (1 - place) + high * place;
      const rounded = roundToStep(exact, step);
      const value = rounded > low && rounded < high ? rounded : exact;
      return value === 0 ? 0 : value;
    },
    positionOf(value) {
      return clampPosition(((approximate(value) / 2 - low / 2) / halfSpan) * steps, steps);
    },
  };
}

/**
 * The slider over a span (UI-95): its whole numbers for an image of whole numbers, every one of
 * them where the span holds no more than `RANGE_SLIDER_STEPS`; its 64-bit floats otherwise.
 *
 * @param span - The span, its minimum below its maximum (`sliderSpanOf`).
 * @param dtype - The type of the numbers of the image shown.
 */
export function sliderScaleOf(span: ValueRange, dtype: PixelType): SliderScale {
  if (isWholeType(dtype)) {
    const low = ceilWhole(span.min);
    const high = floorWhole(span.max);
    if (low < high) return wholeScale(low, high);
  }
  return floatScale(approximate(span.min), approximate(span.max));
}

/**
 * The positions of the two thumbs of a slider for a range, never the same one. When both ends fall
 * on one position, such as a range that lies wholly outside the span or within one step of it, the
 * thumb of the maximum stands one step above that of the minimum, one step below at the top:
 * stacked, the thumbs would leave the slider to move the first one alone, which could neither
 * pass the other end nor go below the span, and the pointer could not change the range (UI-95).
 */
export function sliderPositionsOf(scale: SliderScale, range: ValueRange): [number, number] {
  const min = scale.positionOf(range.min);
  const max = scale.positionOf(range.max);
  if (min !== max) return [min, max];
  return min < scale.steps ? [min, min + 1] : [min - 1, min];
}

/**
 * The range after the person moved a thumb of the slider: the end of that thumb at its new place,
 * the other one as it was, exactly.
 *
 * A thumb shown one step off its end (`sliderPositionsOf`) may move one way while the number at
 * its new place lies the other way of its end, such as the thumb of a maximum moved down to a
 * number above it: that end stays as it was.
 *
 * @param positions - The positions of the thumbs, the one of the minimum first, as the slider
 *   gives them.
 * @returns The new range; the range itself when no end changes; null when the new range would not
 *   go from a minimum to a greater maximum, which is not taken (UI-95).
 */
export function rangeFromSlider(
  scale: SliderScale,
  range: ValueRange,
  positions: readonly number[],
): ValueRange | null {
  const [minPosition, maxPosition] = sliderPositionsOf(scale, range);
  let min = positions[0] === minPosition ? range.min : scale.valueAt(positions[0]);
  let max = positions[1] === maxPosition ? range.max : scale.valueAt(positions[1]);
  if (positions[0] > minPosition && compareExact(min, range.min) <= 0) min = range.min;
  if (positions[1] < maxPosition && compareExact(max, range.max) >= 0) max = range.max;
  const next = { min, max };
  if (sameRange(next, range)) return range;
  return isValueRange(min, max) ? next : null;
}

/** Why a typed end is not taken. */
export const NOT_A_NUMBER_MESSAGE = "Type a number, such as 1500, -0.25 or 1.5e3.";
export const NOT_A_RANGE_MESSAGE = "The minimum must be below the maximum.";

/**
 * The range with one of its ends typed by the person (UI-95), read exactly: a whole number stays
 * a whole number, beyond ±(2^53 − 1) too (DATA-66).
 *
 * @returns The new range, or why it is not taken: a text that writes no finite number, or a
 *   minimum that would not be below the maximum.
 */
export function rangeWithTypedEnd(
  range: ValueRange,
  end: RangeEnd,
  text: string,
): { readonly range: ValueRange } | { readonly error: string } {
  const value = parseTypedNumber(text);
  if (value === null) return { error: NOT_A_NUMBER_MESSAGE };
  const next = end === "min" ? { min: value, max: range.max } : { min: range.min, max: value };
  if (compareExact(next.min, next.max) >= 0) return { error: NOT_A_RANGE_MESSAGE };
  return { range: next };
}

/**
 * The text of an end of a range in its field: as the person typed it, for as long as it is that
 * end (UI-95); else the number in all its digits.
 */
export function endText(value: ExactNumber, typed: string | undefined): string {
  if (typed !== undefined) {
    const parsed = parseTypedNumber(typed);
    if (parsed !== null && sameNumber(parsed, value)) return typed.trim();
  }
  return formatExactNumber(value);
}

/** The two fields of the ends of a range, while the person types in them. */
export interface EndFields {
  /** What the person typed in a field and is not taken yet. */
  readonly drafts: Readonly<Partial<Record<RangeEnd, string>>>;
  /** Why the text of a field was not taken. */
  readonly errors: Readonly<Partial<Record<RangeEnd, string>>>;
}

/** Two fields that show the ends of the range, with nothing typed in them. */
export const EMPTY_END_FIELDS: EndFields = Object.freeze({
  drafts: Object.freeze({}),
  errors: Object.freeze({}),
});

function without<T>(
  record: Readonly<Partial<Record<RangeEnd, T>>>,
  end: RangeEnd,
): Partial<Record<RangeEnd, T>> {
  const rest = { ...record };
  delete rest[end];
  return rest;
}

/** The fields with a text typed in one of them, not taken yet. */
export function withDraft(fields: EndFields, end: RangeEnd, text: string): EndFields {
  return { drafts: { ...fields.drafts, [end]: text }, errors: fields.errors };
}

/**
 * Take what the person typed in the field of an end (UI-95), when they press Enter or leave it.
 *
 * @returns The fields after it; with the new range and the text as it was typed when it is taken.
 *   A text that is not taken stays in its field, with why.
 */
export function commitTypedEnd(
  range: ValueRange,
  fields: EndFields,
  end: RangeEnd,
): { readonly fields: EndFields; readonly taken?: { range: ValueRange; text: string } } {
  const text = fields.drafts[end];
  if (text === undefined) return { fields };
  const result = rangeWithTypedEnd(range, end, text);
  if ("error" in result) {
    return { fields: { drafts: fields.drafts, errors: { ...fields.errors, [end]: result.error } } };
  }
  return {
    fields: { drafts: without(fields.drafts, end), errors: without(fields.errors, end) },
    taken: { range: result.range, text },
  };
}

/** The text of the field of an end: what the person is typing in it, else the end (`endText`). */
export function fieldTextOf(
  fields: EndFields,
  end: RangeEnd,
  range: ValueRange,
  typed: TypedEnds,
): string {
  return fields.drafts[end] ?? endText(range[end], typed[end]);
}
