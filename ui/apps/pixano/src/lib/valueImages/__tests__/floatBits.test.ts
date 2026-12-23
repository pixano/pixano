/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { binaryParts, float16FromBits, nextDown, nextUp, roundToFloat16 } from "../floatBits";
import { f16round, float16BitsOf, float16OfBits } from "./valueImageTestFiles";

interface Float16View {
  getFloat16(offset: number, littleEndian?: boolean): number;
}

/** V8's own float16 functions, which Node has from version 24 on, and the CI's Node 23 has not. */
const v8Float16 = {
  read: (DataView.prototype as unknown as Partial<Float16View>).getFloat16,
  round: (Math as unknown as { f16round?: (x: number) => number }).f16round,
};

/** The same number, NaN included. */
function same(a: number, b: number): boolean {
  return Object.is(a, b) || (Number.isNaN(a) && Number.isNaN(b));
}

describe("nextUp and nextDown", () => {
  it.each([
    [1, 1 + 2 ** -52, 1 - 2 ** -53],
    [-1, -1 + 2 ** -53, -1 - 2 ** -52],
    [2, 2 + 2 ** -51, 2 - 2 ** -52],
    [0, Number.MIN_VALUE, -Number.MIN_VALUE],
    [Number.MAX_VALUE, Infinity, 1.7976931348623155e308],
    [-Number.MAX_VALUE, -1.7976931348623155e308, -Infinity],
    [2.225073858507201e-308, 2.2250738585072014e-308, 2.2250738585072004e-308],
    [1e17, 100000000000000020, 99999999999999980],
  ])("give the 64-bit floats beside %d, as Python's math.nextafter", (x, above, below) => {
    expect(nextUp(x)).toBe(above);
    expect(nextDown(x)).toBe(below);
  });

  it("go from the infinities to the largest finite numbers, and keep NaN", () => {
    expect(nextUp(Infinity)).toBe(Infinity);
    expect(nextUp(-Infinity)).toBe(-Number.MAX_VALUE);
    expect(nextDown(-Infinity)).toBe(-Infinity);
    expect(nextDown(Infinity)).toBe(Number.MAX_VALUE);
    expect(nextUp(NaN)).toBeNaN();
    expect(nextUp(-0)).toBe(Number.MIN_VALUE);
    expect(Object.is(nextUp(-Number.MIN_VALUE), -0)).toBe(true);
  });

  it("leave no 64-bit float between a number and the next one", () => {
    let state = 99;
    for (let draw = 0; draw < 10000; draw++) {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      const x = (state / 2 ** 32 - 0.5) * 10 ** ((state % 600) - 300);
      const above = nextUp(x);
      expect(above).toBeGreaterThan(x);
      const middle = x / 2 + above / 2;
      expect(middle === x || middle === above).toBe(true);
      expect(nextDown(above)).toBe(x);
    }
  });
});

describe("float16 numbers", () => {
  it("are read from each of the 65536 bit patterns by the formula of IEEE 754", () => {
    for (let bits = 0; bits < 65536; bits++)
      expect(same(float16FromBits(bits), float16OfBits(bits))).toBe(true);
  });

  it.runIf(v8Float16.read)("are read from each of the 65536 bit patterns as V8 reads them", () => {
    const view = new DataView(new ArrayBuffer(2));
    for (let bits = 0; bits < 65536; bits++) {
      view.setUint16(0, bits);
      const expected = (view as unknown as Float16View).getFloat16(0);
      expect(same(float16FromBits(bits), expected)).toBe(true);
    }
  });

  it("give back their own bits, through the nearest float16 of the tests", () => {
    for (let bits = 0; bits < 65536; bits++) {
      const value = float16OfBits(bits);
      if (!Number.isNaN(value)) expect(float16BitsOf(value)).toBe(bits);
    }
  });

  it("round as numpy and Math.f16round round, half to even, beyond 65504 to infinity", () => {
    const values = [
      0.1,
      1 / 3,
      65504,
      65519.99,
      65520,
      -65520,
      1e10,
      2 ** -24,
      2 ** -25,
      3 * 2 ** -26,
      2 ** -26,
      2 ** -14 - 2 ** -25,
      1 + 2 ** -11,
      1 + 3 * 2 ** -11,
      2049,
      2051,
      -0,
      0,
      Infinity,
      -Infinity,
    ];
    for (const value of values)
      expect(Object.is(roundToFloat16(value), f16round(value))).toBe(true);
    expect(roundToFloat16(NaN)).toBeNaN();
    // What np.float16 gives for some of them.
    expect(
      [65519.99, 65520, 2 ** -25, 3 * 2 ** -26, 1 + 2 ** -11, 1 + 3 * 2 ** -11, 2049, 2051].map(
        f16round,
      ),
    ).toEqual([65504, Infinity, 0, 2 ** -24, 1, 1 + 2 ** -9, 2048, 2052]);
  });

  it("round each number to the nearest of the 65536 float16s, on every scale", () => {
    let state = 7;
    for (let draw = 0; draw < 100000; draw++) {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      const x = (state / 2 ** 32 - 0.5) * 2 ** ((state % 50) - 30);
      expect(roundToFloat16(x)).toBe(f16round(x));
    }
  });

  it.runIf(v8Float16.round)("round each number as Math.f16round does, on every scale", () => {
    const round = v8Float16.round;
    let state = 7;
    for (let draw = 0; draw < 100000; draw++) {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      const x = (state / 2 ** 32 - 0.5) * 2 ** ((state % 50) - 30);
      expect(roundToFloat16(x)).toBe(round(x));
      expect(f16round(x)).toBe(round(x));
    }
  });
});

describe("binaryParts", () => {
  it.each([
    [0.75, 3n, -2],
    [1, 1n, 0],
    [-2.5, -5n, -1],
    [Number.MIN_VALUE, 1n, -1074],
    [Number.MAX_VALUE, 2n ** 53n - 1n, 971],
    [1e20, 95367431640625n, 20],
    [0, 0n, 0],
  ])("write %d as a whole number times a power of two", (x, mantissa, exponent) => {
    expect(binaryParts(x)).toEqual({ mantissa, exponent });
  });

  it("refuse an infinity and NaN", () => {
    expect(() => binaryParts(Infinity)).toThrow(RangeError);
    expect(() => binaryParts(NaN)).toThrow(RangeError);
  });
});
