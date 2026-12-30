/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  ceilDivide,
  compareExact,
  compareRationals,
  exactToJson,
  exactToWire,
  exactWhole,
  floorDivide,
  isValueRange,
  multiplyAdd,
  nearestFloat64,
  parseTypedNumber,
  rangeToWire,
  readExactNumber,
  sameNumber,
  sameRange,
  toBinaryRational,
} from "../exactNumbers";

describe("the numbers of the routes (DATA-66)", () => {
  it("read a whole number written as the string of its digits as a bigint beyond 2^53", () => {
    expect(readExactNumber("18446744073709551615")).toBe(18446744073709551615n);
    expect(readExactNumber("18446744073709551614")).toBe(18446744073709551614n);
    expect(readExactNumber("-9007199254740993")).toBe(-9007199254740993n);
    expect(readExactNumber("9007199254740991")).toBe(9007199254740991);
    expect(readExactNumber("12")).toBe(12);
  });

  it("read a JSON number as it is, -0 as 0", () => {
    expect(readExactNumber(0.1)).toBe(0.1);
    expect(readExactNumber(1e20)).toBe(1e20);
    expect(Object.is(readExactNumber(-0), 0)).toBe(true);
  });

  it.each([
    "1.5",
    "1e3",
    " 12",
    "0x10",
    "",
    "abc",
    Infinity,
    NaN,
    null,
    undefined,
    true,
    "9".repeat(400),
  ])("refuse %s", (value) => {
    expect(() => readExactNumber(value)).toThrow(TypeError);
  });

  it("write a bigint as the string of its digits, and a number as a JSON number", () => {
    expect(exactToJson(18446744073709551615n)).toBe("18446744073709551615");
    expect(exactToJson(-9007199254740993n)).toBe("-9007199254740993");
    expect(exactToJson(5n)).toBe(5);
    expect(exactToJson(0.5)).toBe(0.5);
    expect(exactToJson(1e21)).toBe(1e21);
    const written = JSON.stringify(
      [18446744073709551614n, 18446744073709551615n, 1e21].map(exactToJson),
    );
    expect(written).toBe('["18446744073709551614","18446744073709551615",1e+21]');
    expect((JSON.parse(written) as unknown[]).map(readExactNumber)).toEqual([
      18446744073709551614n,
      18446744073709551615n,
      1e21,
    ]);
  });

  it("write a whole number beyond 2^53 for a model call as its digits, a number as much as a bigint", () => {
    expect(exactToWire(2n ** 64n - 1n)).toBe("18446744073709551615");
    // JSON.stringify writes 2^64 as 18446744073709552000, another whole number.
    expect(exactToWire(2 ** 64)).toBe("18446744073709551616");
    expect(exactToWire(2 ** 53)).toBe("9007199254740992");
    expect(exactToWire(-(2 ** 60))).toBe("-1152921504606846976");
    expect(exactToWire(-9007199254740993n)).toBe("-9007199254740993");
    expect(exactToWire(9007199254740991)).toBe(9007199254740991);
    expect(exactToWire(-9007199254740991)).toBe(-9007199254740991);
    expect(exactToWire(9007199254740991n)).toBe(9007199254740991);
    expect(exactToWire(0.5)).toBe(0.5);
    expect(Object.is(exactToWire(-0), -0)).toBe(true);
    expect(exactToWire(1e21)).toBe("1000000000000000000000");
  });

  it("write a range for a model call with the same writer, which JSON writes with every digit", () => {
    expect(rangeToWire({ min: 9007199254740991, max: 9007199254740992n })).toEqual([
      9007199254740991,
      "9007199254740992",
    ]);
    expect(rangeToWire({ min: -0.25, max: 2 ** 64 })).toEqual([-0.25, "18446744073709551616"]);
    const request = {
      view_id: "depth",
      range: rangeToWire({ min: 18446744073709551614n, max: 18446744073709551615n }),
    };
    const written = JSON.stringify(request);
    expect(written).toBe(
      '{"view_id":"depth","range":["18446744073709551614","18446744073709551615"]}',
    );
    expect((JSON.parse(written) as { range: unknown[] }).range.map(readExactNumber)).toEqual([
      18446744073709551614n,
      18446744073709551615n,
    ]);
  });

  it("keep a whole number a number while a 64-bit float holds it exactly", () => {
    expect(exactWhole(9007199254740991n)).toBe(9007199254740991);
    expect(exactWhole(-9007199254740991n)).toBe(-9007199254740991);
    expect(exactWhole(9007199254740992n)).toBe(9007199254740992n);
  });

  it("compare a bigint with a number exactly", () => {
    expect(sameNumber(9007199254740993n, 9007199254740992)).toBe(false);
    expect(sameNumber(9007199254740992n, 9007199254740992)).toBe(true);
    expect(compareExact(18446744073709551615n, 18446744073709551616)).toBe(-1);
    expect(compareExact(2, 1n)).toBe(1);
    expect(sameRange({ min: 1, max: 2n }, { min: 1n, max: 2 })).toBe(true);
    expect(isValueRange(1, 2n)).toBe(true);
    expect(isValueRange(2, 2)).toBe(false);
    expect(isValueRange(0, Infinity)).toBe(false);
    expect(isValueRange("0", 1)).toBe(false);
  });
});

describe("a number that a person types (UI-95)", () => {
  it.each<[string, number | bigint]>([
    ["1500", 1500],
    ["-0.25", -0.25],
    ["0.1", 0.1],
    [".5", 0.5],
    ["5.", 5],
    ["+7", 7],
    [" 42 ", 42],
    ["1.5e3", 1500],
    ["1e-3", 0.001],
    ["-1E2", -100],
    ["18446744073709551615", 18446744073709551615n],
    ["1.8446744073709551615e19", 18446744073709551615n],
    ["9007199254740993", 9007199254740993n],
    ["1e20", 100000000000000000000n],
    ["1e308", 10n ** 308n],
    ["0e5", 0],
    ["000123", 123],
  ])("reads %s exactly", (text, expected) => {
    expect(parseTypedNumber(text)).toBe(expected);
  });

  it("reads -0 as 0", () => {
    expect(Object.is(parseTypedNumber("-0"), 0)).toBe(true);
    expect(Object.is(parseTypedNumber("-0.0"), 0)).toBe(true);
  });

  it.each([
    "",
    " ",
    ".",
    "-",
    "e5",
    "1e",
    "abc",
    "1,5",
    "1_000",
    "0x10",
    "Infinity",
    "NaN",
    "2e308",
    "1e400",
    "1".repeat(401),
  ])("reads no number in %j", (text) => {
    expect(parseTypedNumber(text)).toBeNull();
  });
});

describe("exact arithmetic", () => {
  it.each([
    [7n, 2n, 4n, 3n],
    [-7n, 2n, -3n, -4n],
    [7n, -2n, -3n, -4n],
    [-7n, -2n, 4n, 3n],
    [6n, 3n, 2n, 2n],
    [0n, 5n, 0n, 0n],
  ])("divides %d by %d, rounding up and down", (numerator, denominator, ceiling, floor) => {
    expect(ceilDivide(numerator, denominator)).toBe(ceiling);
    expect(floorDivide(numerator, denominator)).toBe(floor);
  });

  it("writes a number as a whole number times a power of two", () => {
    expect(toBinaryRational(0.75)).toEqual({ numerator: 3n, exponent: -2 });
    expect(toBinaryRational(18446744073709551615n)).toEqual({
      numerator: 18446744073709551615n,
      exponent: 0,
    });
  });
});

describe("a converted value, computed exactly (DATA-66)", () => {
  it("keeps every digit of number × scale + offset", () => {
    expect(multiplyAdd(1700000000000000123n, 1, -1700000000000000000n)).toEqual({
      numerator: 123n,
      exponent: 0,
    });
    // 0.1 is 3602879701896397 × 2^-55 as a 64-bit float.
    expect(multiplyAdd(3, 0.1, 0)).toEqual({ numerator: 3n * 3602879701896397n, exponent: -55 });
    expect(compareRationals(multiplyAdd(2n ** 60n, 1, 1), toBinaryRational(2n ** 60n))).toBe(1);
    expect(compareRationals(multiplyAdd(-1, 0.5, 0.5), toBinaryRational(0))).toBe(0);
  });

  it("rounds once to the nearest 64-bit float, half to even, subnormals and infinities included", () => {
    const of = (numerator: bigint, exponent = 0) => nearestFloat64({ numerator, exponent });
    expect(of(123n)).toBe(123);
    expect(of(-(2n ** 53n) - 1n)).toBe(-(2 ** 53));
    // Halfway between two 64-bit floats: the even one.
    expect(of(2n ** 53n + 1n)).toBe(2 ** 53);
    expect(of(2n ** 53n + 3n)).toBe(2 ** 53 + 4);
    // 2^53 + 1.5, past halfway: the one above.
    expect(of(2n ** 54n + 3n, -1)).toBe(2 ** 53 + 2);
    expect(of(1n, -1075)).toBe(0);
    expect(of(3n, -1076)).toBe(2 ** -1074);
    expect(of(5n, -1076)).toBe(2 ** -1074);
    expect(of(1n, 1024)).toBe(Infinity);
    expect(of(-1n, 1024)).toBe(-Infinity);
    expect(of(0n, 7)).toBe(0);
  });
});
