/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { readPixelValues, type PixelValuesJson } from "../pixelValues";
import {
  convertedValue,
  formatConvertedValue,
  formatExactNumber,
  formatPixelNumber,
  formatPixelReadout,
  formatValue,
  formatValueSuffix,
} from "../valueFormatting";
import { f16round } from "./valueImageTestFiles";

/** float32 numbers, and how numpy writes each one (`str(np.float32(x))`): the shortest decimal that reads back as it. */
const NUMPY_FLOAT32: ReadonlyArray<[number, string]> = [
  [0.10000000149011612, "0.1"],
  [0.3333333432674408, "0.33333334"],
  [0.6666666865348816, "0.6666667"],
  [3.4028234663852886e38, "3.4028235e+38"],
  [1.401298464324817e-45, "1e-45"],
  [1.1754943508222875e-38, "1.1754944e-38"],
  [16777216.0, "1.6777216e+07"],
  [0.30000001192092896, "0.3"],
  [1.0000000116860974e-7, "1e-07"],
  [100000000.0, "1e+08"],
  [123456.7890625, "123456.79"],
  [-9.999999747378752e-5, "-1e-04"],
  [7.006492321624085e-45, "7e-45"],
  [9.999999350456404e-39, "1e-38"],
  [1.0000000200408773e21, "1e+21"],
  [5.604622459101633e-17, "5.6046225e-17"],
  [-1.0034523472219805e23, "-1.00345235e+23"],
  [-4.014767169952393, "-4.014767"],
  [1.7531770456080813e29, "1.753177e+29"],
  [-1.074276246218804e27, "-1.07427625e+27"],
  [-32918.5703125, "-32918.57"],
  [8.394128689785824e-21, "8.394129e-21"],
  [1.4078651506860447e-14, "1.40786515e-14"],
  // Halfway between two decimals that read back as it: numpy takes the one whose last digit is even.
  [-1716473.25, "-1.7164732e+06"],
  [512313.625, "512313.62"],
];

/** float16 numbers, and how numpy writes each one (`str(np.float16(x))`). */
const NUMPY_FLOAT16: ReadonlyArray<[number, string]> = [
  [0.0999755859375, "0.1"],
  [0.333251953125, "0.3333"],
  [65504.0, "6.55e+04"],
  [5.960464477539063e-8, "6e-08"],
  [6.103515625e-5, "6.104e-05"],
  [1000.0, "1e+03"],
  [-2.5, "-2.5"],
  [0.0006999969482421875, "0.0007"],
  [3.140625, "3.14"],
  [60000.0, "6e+04"],
  [6.097555160522461e-5, "6.1e-05"],
  // Halfway between two decimals that read back as it: numpy takes the one whose last digit is even.
  [0.15625, "0.1562"],
  [2.0625, "2.062"],
  [0.0078125, "0.007812"],
  [-508.25, "-508.2"],
];

/** The significant digits of a decimal, as `1.5e+03` and `1500` both have 2. */
function significantDigits(text: string): number {
  return text
    .replace(/^-/, "")
    .replace(/e.*$/, "")
    .replace(".", "")
    .replace(/^0+/, "")
    .replace(/0+$/, "").length;
}

function pixelValues(fields: Omit<PixelValuesJson, "modality">) {
  return readPixelValues({ modality: "depth", ...fields });
}

describe("the number of a pixel as its file holds it (UI-101)", () => {
  it("shows a whole number in all its digits, beyond 2^53 too", () => {
    expect(formatPixelNumber(18446744073709551615n, "uint64")).toBe("18446744073709551615");
    expect(formatPixelNumber(18446744073709551614n, "uint64")).toBe("18446744073709551614");
    expect(formatPixelNumber(-9223372036854775808n, "int64")).toBe("-9223372036854775808");
    expect(formatPixelNumber(-2147483648, "int32")).toBe("-2147483648");
    expect(formatPixelNumber(65535, "uint16")).toBe("65535");
  });

  it("shows NaN, the infinities and -0 as they are", () => {
    expect(formatPixelNumber(NaN, "float32")).toBe("NaN");
    expect(formatPixelNumber(Infinity, "float64")).toBe("Infinity");
    expect(formatPixelNumber(-Infinity, "float16")).toBe("-Infinity");
    expect(formatPixelNumber(-0, "float32")).toBe("-0");
    expect(formatPixelNumber(0, "float32")).toBe("0");
  });

  it("shows a float64 as the shortest decimal that reads back as it", () => {
    expect(formatPixelNumber(0.1, "float64")).toBe("0.1");
    expect(formatPixelNumber(0.1 + 0.2, "float64")).toBe("0.30000000000000004");
    expect(formatPixelNumber(5e-324, "float64")).toBe("5e-324");
  });

  it.each(NUMPY_FLOAT32)("shows the float32 %d as numpy does: %s", (value, numpy) => {
    const shown = formatPixelNumber(value, "float32");
    expect(Number(shown)).toBe(Number(numpy));
    expect(Math.fround(Number(shown))).toBe(value);
  });

  it.each(NUMPY_FLOAT16)("shows the float16 %d as numpy does: %s", (value, numpy) => {
    const shown = formatPixelNumber(value, "float16");
    expect(Number(shown)).toBe(Number(numpy));
    expect(f16round(Number(shown))).toBe(value);
  });

  it("shows each float32 with the fewest digits that read back as it", () => {
    let state = 12345;
    for (let draw = 0; draw < 20000; draw++) {
      state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
      const bits = new Uint32Array([state]);
      const value = new Float32Array(bits.buffer)[0];
      if (!Number.isFinite(value)) continue;
      const shown = formatPixelNumber(value, "float32");
      expect(Math.fround(Number(shown))).toBe(value);
      // No decimal of one digit fewer reads back as it: neither the nearest of them, nor those beside it.
      const digits = significantDigits(shown);
      if (digits > 1) {
        const fewer = digits - 1;
        const [mantissa, exponent] = Math.abs(value)
          .toExponential(fewer - 1)
          .split("e");
        const whole = BigInt(mantissa.replace(".", ""));
        const scale = Number(exponent) - (fewer - 1);
        const sign = value < 0 ? "-" : "";
        for (const candidate of [whole - 1n, whole, whole + 1n]) {
          expect(Math.fround(Number(`${sign}${candidate}e${scale}`))).not.toBe(value);
        }
      }
    }
  });
});

describe("a number with its converted value and its unit (UI-107)", () => {
  const millimeters = pixelValues({ dtype: "uint16", unit: "m", scale: 0.001 });

  it("shows the converted value beside the number, with 6 significant digits at most", () => {
    expect(formatValue(1500, "uint16", millimeters)).toBe("1500 (1.5 m)");
    expect(
      formatValue(1234567, "uint32", pixelValues({ dtype: "uint32", unit: "m", scale: 1 / 3 })),
    ).toBe("1234567 (411522 m)");
    const kelvin = pixelValues({ dtype: "uint16", unit: "°C", scale: 0.01, offset: -273.15 });
    expect(formatValue(29315, "uint16", kelvin)).toBe("29315 (20 °C)");
  });

  it("shows once, with its unit, a number that the conversion leaves as it is", () => {
    expect(formatValue(0, "uint16", millimeters)).toBe("0 m");
    const celsius = pixelValues({ dtype: "float32", unit: "°C" });
    expect(formatValue(Math.fround(20.5), "float32", celsius)).toBe("20.5 °C");
    expect(
      formatValue(18446744073709551615n, null, pixelValues({ dtype: "uint64", unit: "m" })),
    ).toBe("18446744073709551615 m");
  });

  it("shows a conversion without a unit, and nothing more without either", () => {
    expect(formatValue(1500, "uint16", pixelValues({ dtype: "uint16", scale: 0.001 }))).toBe(
      "1500 (1.5)",
    );
    expect(formatValue(1500, "uint16", pixelValues({ dtype: "uint16" }))).toBe("1500");
    expect(formatValue(1500, "uint16", null)).toBe("1500");
  });

  it("keeps the number exact beside its converted value", () => {
    const deep = pixelValues({ dtype: "uint64", unit: "nm", scale: 0.000001 });
    expect(formatValue(18446744073709551615n, "uint64", deep)).toBe(
      "18446744073709551615 (18446700000000 nm)",
    );
    const tenths = pixelValues({ dtype: "float32", unit: "mm", scale: 1000 });
    expect(formatValue(Math.fround(0.1), "float32", tenths)).toBe("0.1 (100 mm)");
  });

  it("shows the ends of a range in all their digits (UI-95)", () => {
    expect(formatValue(0.1, null, millimeters)).toBe("0.1 (0.0001 m)");
    expect(formatValue(1e21, null, null)).toBe("1e+21");
    expect(formatExactNumber(1000000000000000000000n)).toBe("1000000000000000000000");
    expect(formatExactNumber(-0)).toBe("0");
    expect(formatExactNumber(0.30000000000000004)).toBe("0.30000000000000004");
  });

  it("shows NaN and the infinities alone", () => {
    expect(formatValue(NaN, "float32", millimeters)).toBe("NaN");
    expect(formatValue(Infinity, "float32", millimeters)).toBe("Infinity");
  });

  it("writes beside a typed end what follows its number (UI-95, UI-107)", () => {
    expect(formatValueSuffix(1500, millimeters)).toBe("(1.5 m)");
    expect(formatValueSuffix(0, millimeters)).toBe("m");
    expect(formatValueSuffix(1500, pixelValues({ dtype: "uint16", scale: 0.001 }))).toBe("(1.5)");
    expect(formatValueSuffix(1500, pixelValues({ dtype: "uint16" }))).toBe("");
    expect(formatValueSuffix(1500, null)).toBe("");
    expect(formatValueSuffix(Infinity, millimeters)).toBe("");
    for (const value of [1500, 0, 0.1, 18446744073709551615n]) {
      const suffix = formatValueSuffix(value, millimeters);
      expect(formatValue(value, null, millimeters)).toBe(
        suffix === "" ? formatExactNumber(value) : `${formatExactNumber(value)} ${suffix}`,
      );
    }
  });

  it("computes the converted value as number × scale + offset", () => {
    expect(convertedValue(1500, millimeters)).toBeCloseTo(1.5, 12);
    expect(formatConvertedValue(1.5000000000000002)).toBe("1.5");
    expect(formatConvertedValue(0.000123456789)).toBe("0.000123457");
    expect(formatConvertedValue(-0)).toBe("0");
    expect(formatConvertedValue(1 / 3)).toBe("0.333333");
  });

  it("computes the converted value exactly, with numbers and offsets beyond 2^53 (DATA-66)", () => {
    const nanoseconds = pixelValues({ dtype: "int64", unit: "ns", offset: "-1700000000000000000" });
    expect(formatValue(1700000000000000123n, "int64", nanoseconds)).toBe(
      "1700000000000000123 (123 ns)",
    );
    expect(formatValue(1700000000000000255n, "int64", nanoseconds)).toBe(
      "1700000000000000255 (255 ns)",
    );
    expect(convertedValue(1700000000000000255n, nanoseconds)).toBe(255);

    const meters = pixelValues({ dtype: "uint64", unit: "m", offset: "-18446744073709551614" });
    expect(formatValue(18446744073709551613n, "uint64", meters)).toBe(
      "18446744073709551613 (-1 m)",
    );
    // An end of the range, or of the scale.
    expect(formatValue(18446744073709551000n, null, meters)).toBe("18446744073709551000 (-614 m)");
    expect(formatValueSuffix(18446744073709551614n, meters)).toBe("(0 m)");
  });

  it("tells a conversion that leaves a number as it is from one that moves it by less than a 64-bit float can tell", () => {
    const shifted = pixelValues({ dtype: "int64", unit: "ns", offset: 1 });
    // 2^60 + 1 and 2^60 + 2 round to the same 64-bit float, 2^60.
    expect(formatValue(1152921504606846977n, "int64", shifted)).toBe(
      "1152921504606846977 (1152920000000000000 ns)",
    );
    expect(formatValue(5, "int64", shifted)).toBe("5 (6 ns)");
    const scaled = pixelValues({ dtype: "uint64", unit: "m", scale: 1 });
    expect(formatValue(18446744073709551615n, "uint64", scaled)).toBe("18446744073709551615 m");
  });

  it("rounds the exact converted value once to the nearest 64-bit float", () => {
    // 0.1 × 3 is 0.30000000000000004 in 64-bit floats, and 0.3000000000000000166… exactly.
    const tenths = pixelValues({ dtype: "uint8", scale: 0.1 });
    expect(convertedValue(3, tenths)).toBe(0.30000000000000004);
    const tiny = pixelValues({ dtype: "float64", scale: 2 ** -1000, offset: 0 });
    expect(convertedValue(2 ** -70, tiny)).toBe(2 ** -1070);
    expect(convertedValue(3 * 2 ** -75, tiny)).toBe(2 ** -1074 * 2);
    const huge = pixelValues({ dtype: "float64", scale: 2 ** 1000 });
    expect(convertedValue(2 ** 30, huge)).toBe(Infinity);
    expect(formatValue(2 ** 30, "float64", huge)).toBe("1073741824 (Infinity)");
  });
});

describe("the readout of the pixel under the pointer (UI-101)", () => {
  const depth = pixelValues({
    dtype: "uint16",
    unit: "m",
    scale: 0.001,
    invalid_values: [65535],
    valid_range: [1, 10000],
  });

  it("shows the number of a pixel that holds a value, converted", () => {
    expect(formatPixelReadout(1500, "uint16", depth)).toBe("1500 (1.5 m)");
  });

  it("says when the pixel holds no value, beside its converted value and its unit (UI-107)", () => {
    expect(formatPixelReadout(65535, "uint16", depth)).toBe("65535 (65.535 m, no value)");
    expect(formatPixelReadout(15000, "uint16", depth)).toBe("15000 (15 m, no value)");
    // The conversion leaves 0 as it is: it shows once, with its unit.
    expect(formatPixelReadout(0, "uint16", depth)).toBe("0 m (no value)");
    expect(
      formatPixelReadout(
        65535,
        "uint16",
        pixelValues({ dtype: "uint16", scale: 0.001, invalid_values: [65535] }),
      ),
    ).toBe("65535 (65.535, no value)");
    expect(formatPixelReadout(NaN, "float32", null)).toBe("NaN (no value)");
    const celsius = pixelValues({ dtype: "float32", unit: "°C", scale: 0.01, offset: -273.15 });
    expect(formatPixelReadout(NaN, "float32", celsius)).toBe("NaN (no value)");
    const uint64 = pixelValues({ dtype: "uint64", invalid_values: ["18446744073709551615"] });
    expect(formatPixelReadout(18446744073709551615n, "uint64", uint64)).toBe(
      "18446744073709551615 (no value)",
    );
    expect(formatPixelReadout(18446744073709551614n, "uint64", uint64)).toBe(
      "18446744073709551614",
    );
  });

  it("shows the number of a file of another type unconverted, every number but NaN valid (UI-108)", () => {
    expect(formatPixelReadout(Math.fround(0.5), "float32", depth)).toBe("0.5");
    expect(formatPixelReadout(65535, "float32", depth)).toBe("65535");
  });
});
