/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  commitTypedEnd,
  EMPTY_END_FIELDS,
  endText,
  fieldTextOf,
  NOT_A_NUMBER_MESSAGE,
  NOT_A_RANGE_MESSAGE,
  rangeFromSlider,
  rangeWithTypedEnd,
  sliderPositionsOf,
  sliderScaleOf,
  withDraft,
} from "../valueRangeControls";

// The two ends of a range in the Display settings: a slider and two typed numbers (UI-95).

describe("the slider of a range (UI-95)", () => {
  it("takes every whole number of a span that holds few, and no other", () => {
    // 000934.png holds 1 to 6.
    const scale = sliderScaleOf({ min: 1, max: 6 }, "uint16");
    expect(scale.steps).toBe(5);
    expect(Array.from({ length: 6 }, (_, position) => scale.valueAt(position))).toEqual([
      1, 2, 3, 4, 5, 6,
    ]);
    expect(scale.positionOf(3)).toBe(2);
    expect(scale.positionOf(-100)).toBe(0);
    expect(scale.positionOf(65535)).toBe(5);
  });

  it("runs over whole numbers exactly beyond 2^53", () => {
    const scale = sliderScaleOf({ min: 0, max: 18446744073709551615n }, "uint64");
    expect(scale.steps).toBe(1000);
    expect(scale.valueAt(0)).toBe(0);
    expect(scale.valueAt(1000)).toBe(18446744073709551615n);
    // 18446744073709551615 × 500 / 1000, to the nearest whole number, half up.
    expect(scale.valueAt(500)).toBe(9223372036854775808n);
    expect(scale.valueAt(1)).toBe(18446744073709552n);
    expect(scale.positionOf(18446744073709551614n)).toBe(1000);
  });

  it("gives the decimals of its positions with no more digits than they need", () => {
    const scale = sliderScaleOf({ min: 0, max: 1 }, "float32");
    expect(scale.steps).toBe(1000);
    expect(scale.valueAt(437)).toBe(0.437);
    expect(scale.valueAt(300)).toBe(0.3);
    expect(scale.valueAt(0)).toBe(0);
    expect(scale.valueAt(1000)).toBe(1);
    expect(scale.positionOf(0.437)).toBe(437);
    const negative = sliderScaleOf({ min: -40, max: 60 }, "float64");
    expect(negative.valueAt(250)).toBe(-15);
    const widest = sliderScaleOf({ min: -Number.MAX_VALUE, max: Number.MAX_VALUE }, "float64");
    expect(Number.isFinite(widest.valueAt(999))).toBe(true);
    expect(widest.positionOf(0)).toBe(500);
  });

  it("runs over the decimals of a span that holds fewer than two whole numbers", () => {
    const scale = sliderScaleOf({ min: 0.25, max: 0.75 }, "uint16");
    expect(scale.valueAt(500)).toBe(0.5);
  });

  it("moves one end and keeps the other exactly as it was, outside the span too", () => {
    const scale = sliderScaleOf({ min: 1, max: 6 }, "uint16");
    const typed = { min: 0.25, max: 18446744073709551615n };
    expect(sliderPositionsOf(scale, typed)).toEqual([0, 5]);
    expect(rangeFromSlider(scale, typed, [2, 5])).toEqual({ min: 3, max: 18446744073709551615n });
    expect(rangeFromSlider(scale, typed, [0, 3])).toEqual({ min: 0.25, max: 4 });
  });

  it("takes no range whose minimum is not below its maximum", () => {
    const scale = sliderScaleOf({ min: 1, max: 6 }, "uint16");
    const range = { min: 2, max: 4 };
    expect(rangeFromSlider(scale, range, [3, 3])).toBeNull();
    expect(rangeFromSlider(scale, range, [4, 3])).toBeNull();
    expect(rangeFromSlider(scale, range, [1, 3])).toBe(range);
  });

  it("never stacks the two thumbs, so that the pointer moves either end (UI-95)", () => {
    // The Why of UI-97: a view opened on 1000 to 1200 shows an image of 4000 to 5000, the span of
    // its slider; both ends lie below it.
    const below = sliderScaleOf({ min: 4000, max: 5000 }, "uint16");
    const opened = { min: 1000, max: 1200 };
    expect(sliderPositionsOf(below, opened)).toEqual([0, 1]);
    // The maximum moves up, and the minimum stays exactly as it was.
    expect(rangeFromSlider(below, opened, [0, 500])).toEqual({ min: 1000, max: 4500 });
    expect(rangeFromSlider(below, opened, [0, 1])).toBe(opened);

    // A narrow range in a wide valid range: both ends fall within one step.
    const wide = sliderScaleOf({ min: 0, max: 65535 }, "uint16");
    const narrow = { min: 100, max: 120 };
    expect(sliderPositionsOf(wide, narrow)).toEqual([2, 3]);
    expect(rangeFromSlider(wide, narrow, [2, 10])).toEqual({ min: 100, max: 655 });
    expect(rangeFromSlider(wide, narrow, [0, 3])).toEqual({ min: 0, max: 120 });

    // Both ends above the span: the minimum stands one step below the top.
    const above = { min: 7000, max: 8000 };
    expect(sliderPositionsOf(below, above)).toEqual([below.steps - 1, below.steps]);
    expect(rangeFromSlider(below, above, [200, below.steps])).toEqual({ min: 4200, max: 8000 });
  });

  it("keeps an end whose thumb, shown one step off it, moves the other way of its number", () => {
    // The thumb of the maximum moved down, to a number above the maximum, or to the end of a span
    // above it; that of the minimum moved up, to the end of a span below it.
    const wide = sliderScaleOf({ min: 0, max: 65535 }, "uint16");
    const narrow = { min: 100, max: 120 };
    expect(rangeFromSlider(wide, narrow, [2, 2])).toBe(narrow);
    const below = sliderScaleOf({ min: 4000, max: 5000 }, "uint16");
    const opened = { min: 1000, max: 1200 };
    expect(rangeFromSlider(below, opened, [0, 0])).toBe(opened);
    const above = { min: 7000, max: 8000 };
    expect(rangeFromSlider(below, above, [below.steps, below.steps])).toBe(above);
  });
});

describe("a typed end of a range (UI-95)", () => {
  const range = { min: 0, max: 1000 };

  it("is read exactly: a decimal, a negative number, a whole number beyond 2^53", () => {
    expect(rangeWithTypedEnd(range, "min", "-0.25")).toEqual({ range: { min: -0.25, max: 1000 } });
    expect(rangeWithTypedEnd(range, "max", "1.5e3")).toEqual({ range: { min: 0, max: 1500 } });
    expect(rangeWithTypedEnd(range, "max", " 18446744073709551615 ")).toEqual({
      range: { min: 0, max: 18446744073709551615n },
    });
  });

  it("is not taken when it writes no number, or when the minimum is not below the maximum", () => {
    expect(rangeWithTypedEnd(range, "min", "abc")).toEqual({ error: NOT_A_NUMBER_MESSAGE });
    expect(rangeWithTypedEnd(range, "min", "")).toEqual({ error: NOT_A_NUMBER_MESSAGE });
    expect(rangeWithTypedEnd(range, "min", "Infinity")).toEqual({ error: NOT_A_NUMBER_MESSAGE });
    expect(rangeWithTypedEnd(range, "min", "1000")).toEqual({ error: NOT_A_RANGE_MESSAGE });
    expect(rangeWithTypedEnd(range, "max", "-1")).toEqual({ error: NOT_A_RANGE_MESSAGE });
  });

  it("stays as it was typed for as long as it is the end of the range", () => {
    expect(endText(1.5, "1.50")).toBe("1.50");
    expect(endText(0.25, "0.25")).toBe("0.25");
    expect(endText(18446744073709551615n, "18446744073709551615")).toBe("18446744073709551615");
    // Moved by the slider since, the end shows its number.
    expect(endText(2, "1.50")).toBe("2");
    expect(endText(0.30000000000000004, undefined)).toBe("0.30000000000000004");
    expect(endText(18446744073709551614n, undefined)).toBe("18446744073709551614");
  });
});

describe("the two fields of the ends of a range (UI-95)", () => {
  const range = { min: 1000, max: 4000 };

  it("show the ends, and what the person types until it is taken", () => {
    expect(fieldTextOf(EMPTY_END_FIELDS, "min", range, {})).toBe("1000");
    expect(fieldTextOf(EMPTY_END_FIELDS, "max", range, { max: "4e3" })).toBe("4e3");
    const typing = withDraft(EMPTY_END_FIELDS, "min", "-0.5");
    expect(fieldTextOf(typing, "min", range, {})).toBe("-0.5");
    expect(fieldTextOf(typing, "max", range, {})).toBe("4000");
  });

  it("take a typed end with its text, and keep one that is not taken with why", () => {
    const typed = withDraft(withDraft(EMPTY_END_FIELDS, "min", "5000"), "max", "6000.0");
    const refused = commitTypedEnd(range, typed, "min");
    expect(refused.taken).toBeUndefined();
    expect(refused.fields.errors).toEqual({ min: NOT_A_RANGE_MESSAGE });
    expect(fieldTextOf(refused.fields, "min", range, {})).toBe("5000");

    const max = commitTypedEnd(range, refused.fields, "max");
    expect(max.taken).toEqual({ range: { min: 1000, max: 6000 }, text: "6000.0" });
    expect(max.fields).toEqual({ drafts: { min: "5000" }, errors: { min: NOT_A_RANGE_MESSAGE } });

    // The minimum is taken now that the maximum is above it.
    const min = commitTypedEnd({ min: 1000, max: 6000 }, max.fields, "min");
    expect(min.taken).toEqual({ range: { min: 5000, max: 6000 }, text: "5000" });
    expect(min.fields).toEqual({ drafts: {}, errors: {} });
  });

  it("take nothing from a field where nothing was typed", () => {
    expect(commitTypedEnd(range, EMPTY_END_FIELDS, "max")).toEqual({ fields: EMPTY_END_FIELDS });
    const wrong = commitTypedEnd(range, withDraft(EMPTY_END_FIELDS, "max", "1,5"), "max");
    expect(wrong.fields.errors).toEqual({ max: NOT_A_NUMBER_MESSAGE });
  });
});
