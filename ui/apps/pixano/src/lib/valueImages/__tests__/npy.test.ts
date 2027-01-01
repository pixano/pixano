/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { decodeNpy, isNpy } from "../npy";
import { PIXEL_TYPES, ValueImageError, type PixelType } from "../valueImage";
import { FILE_FIXTURES, fixtureBytes } from "./valueImageFixtures";
import {
  descrOf,
  npyBytes,
  npyHeader,
  npyOf,
  numberBytes,
  numbersOf,
  pixelsOf,
  pythonShape,
} from "./valueImageTestFiles";

const ARRAY_OF_TYPE: Record<PixelType, string> = {
  int8: "Int8Array",
  int16: "Int16Array",
  int32: "Int32Array",
  int64: "BigInt64Array",
  uint8: "Uint8Array",
  uint16: "Uint16Array",
  uint32: "Uint32Array",
  uint64: "BigUint64Array",
  float16: "Float32Array",
  float32: "Float32Array",
  float64: "Float64Array",
};

function refusal(bytes: Uint8Array, name = "image.npy"): string {
  try {
    decodeNpy(bytes, name);
  } catch (error) {
    expect(error).toBeInstanceOf(ValueImageError);
    return (error as Error).message;
  }
  throw new Error("the file was read");
}

describe("decodeNpy", () => {
  describe.each(PIXEL_TYPES)("an array of %s numbers", (dtype) => {
    it.each([
      ["little-endian", true],
      ["big-endian", false],
    ])("reads them %s, the smallest and the largest of the type exactly", (_, littleEndian) => {
      const pixels = pixelsOf(dtype, 5, 7);
      const image = decodeNpy(npyOf(pixels, dtype, 5, 7, { littleEndian }), "image.npy");
      expect(image).toMatchObject({ format: "NPY", dtype, width: 7, height: 5 });
      expect(image.data.constructor.name).toBe(ARRAY_OF_TYPE[dtype]);
      expect(numbersOf(image.data)).toEqual(numbersOf(pixels));
    });

    it("reads them in Fortran order, row by row", () => {
      const pixels = pixelsOf(dtype, 5, 7);
      const image = decodeNpy(
        npyOf(pixels, dtype, 5, 7, { fortranOrder: true, littleEndian: false }),
        "f.npy",
      );
      expect(numbersOf(image.data)).toEqual(numbersOf(pixels));
    });
  });

  it("reads the arrays that numpy writes, NaN, infinities, -0 and subnormals included", () => {
    const float32 = decodeNpy(fixtureBytes(FILE_FIXTURES.float32NanInfV1), "f32.npy");
    expect(float32).toMatchObject({ dtype: "float32", width: 3, height: 2 });
    expect(numbersOf(float32.data)).toEqual([Math.fround(0.1), NaN, Infinity, -Infinity, -0, 3.5]);
    expect(Object.is(float32.data[4], -0)).toBe(true);

    const float64 = decodeNpy(fixtureBytes(FILE_FIXTURES.float64BigEndianFortranV1), "f64.npy");
    expect(numbersOf(float64.data)).toEqual([
      1.5, -2.25, 3.0, 4.0, 5e-324, -1.7976931348623157e308,
    ]);

    const uint64 = decodeNpy(fixtureBytes(FILE_FIXTURES.uint64V2), "u64.npy");
    expect(numbersOf(uint64.data)).toEqual([
      0n,
      18446744073709551615n,
      18446744073709551614n,
      9007199254740993n,
    ]);

    const float16 = decodeNpy(fixtureBytes(FILE_FIXTURES.float16BigEndianV3), "f16.npy");
    // The float16 nearest to each: 0.1 is 0.0999755859375, and 6e-8 the subnormal 2^-24.
    expect(numbersOf(float16.data)).toEqual([0.0999755859375, 65504, -65504, 2 ** -24]);
  });

  it("does not count an axis of length 1 beside the rows and the columns (IO-142)", () => {
    const rowsColumnsOne = decodeNpy(fixtureBytes(FILE_FIXTURES.int16RowsColumnsOne), "a.npy");
    expect(rowsColumnsOne).toMatchObject({ width: 3, height: 2 });
    expect(numbersOf(rowsColumnsOne.data)).toEqual([-32768, 0, 32767, 1, -1, 2]);

    const oneRowsColumns = decodeNpy(
      fixtureBytes(FILE_FIXTURES.int8OneRowsColumnsFortran),
      "b.npy",
    );
    expect(oneRowsColumns).toMatchObject({ width: 3, height: 2 });
    expect(numbersOf(oneRowsColumns.data)).toEqual([0, 1, 2, 3, 4, 5]);
  });

  it.each([
    [[2, 1, 3], 2, 3],
    [[1, 640], 1, 640],
    [[480, 1], 480, 1],
    [[480, 1, 1], 480, 1],
    [[1, 1, 5], 1, 5],
    [[1, 1], 1, 1],
  ])("reads the shape %j as %i rows of %i columns", (shape, rows, columns) => {
    const pixels = Array.from({ length: rows * columns }, (_, index) => index);
    for (const fortranOrder of [false, true]) {
      const image = decodeNpy(
        npyOf(pixels, "uint16", rows, columns, { shape, fortranOrder }),
        "s.npy",
      );
      expect(image).toMatchObject({ width: columns, height: rows });
      expect(numbersOf(image.data)).toEqual(pixels);
    }
  });

  it.each(["1.0", "2.0", "3.0"])("reads a .npy of version %s", (version) => {
    const image = decodeNpy(npyOf([1, 2, 3, 4], "uint8", 2, 2, { version }), "v.npy");
    expect(numbersOf(image.data)).toEqual([1, 2, 3, 4]);
  });

  it("reads the descriptions of a type without a byte order, and numpy's names", () => {
    const data = numberBytes([1, 2, 3, 4], "uint16", true);
    for (const descr of ["=u2", "uint16"]) {
      const image = decodeNpy(npyBytes(npyHeader(descr, "(2, 2)"), data), "d.npy");
      expect(image.dtype).toBe("uint16");
      expect(numbersOf(image.data)).toEqual([1, 2, 3, 4]);
    }
    const bytes = decodeNpy(
      npyBytes(npyHeader("|i1", "(1, 2)"), new Uint8Array([255, 1])),
      "i.npy",
    );
    expect(numbersOf(bytes.data)).toEqual([-1, 1]);
  });

  it("reads a header as Python writes it: double quotes, a Python 2 long, no trailing comma", () => {
    const header = `{"shape": (2L, 2L), "fortran_order": False, "descr": "<u1"}`;
    const image = decodeNpy(npyBytes(header, new Uint8Array([1, 2, 3, 4])), "py.npy");
    expect(image).toMatchObject({ width: 2, height: 2 });
  });

  it("refuses an array of several numbers per pixel, naming the file and its shape", () => {
    expect(refusal(fixtureBytes(FILE_FIXTURES.uint16ThreePerPixel), "rgb.npy")).toBe(
      "'rgb.npy' holds an array of shape (2, 3, 3), and an image holds one number per pixel, in " +
        "rows and columns: save it as an array of rows and columns",
    );
    expect(refusal(npyOf([1, 2, 3], "uint8", 1, 3, { shape: [3] }))).toContain("shape (3,)");
    expect(refusal(npyBytes(npyHeader("<u2", "()"), new Uint8Array(2)))).toContain("shape ()");
    expect(refusal(npyBytes(npyHeader("<u2", "(0, 3)")))).toContain("shape (0, 3)");
  });

  it("refuses values that are not one real number per pixel", () => {
    for (const descr of ["|O", "<c8", "<U3", "|b1", "<M8[ns]", "|V4", "<f12"]) {
      const message = refusal(npyBytes(npyHeader(descr, "(2, 2)"), new Uint8Array(64)));
      expect(message).toContain(`holds values of type ${descr}`);
    }
    const records = `{'descr': [('a', '<i4')], 'fortran_order': False, 'shape': (2, 2), }`;
    expect(refusal(npyBytes(records, new Uint8Array(16)))).toContain("holds records");
  });

  it("refuses a header whose shape the bytes after it do not hold, before reading any number", () => {
    const header = npyHeader("<f8", "(100000, 100000)");
    expect(refusal(npyBytes(header, new Uint8Array(80)), "big.npy")).toBe(
      "'big.npy' is a .npy cut short: its shape (100000, 100000) of float64 numbers takes " +
        "80000000000 bytes, and it holds 80 after its header: save it again",
    );
  });

  it("refuses an image wider or taller than 32767 pixels, naming its size and the limit", () => {
    const numbers = new Array(40000).fill(7);
    expect(refusal(npyOf(numbers, "float32", 1, 40000), "wide.npy")).toBe(
      "'wide.npy' holds 40000 × 1 pixels, and the app shows an image of 32767 pixels at most on " +
        "each side: save it as smaller images",
    );
    expect(refusal(npyOf(numbers, "uint8", 40000, 1, { shape: [40000, 1, 1] }), "tall.npy")).toBe(
      "'tall.npy' holds 1 × 40000 pixels, and the app shows an image of 32767 pixels at most on " +
        "each side: save it as smaller images",
    );
  });

  it("refuses a file cut short, in its numbers or in its header", () => {
    const whole = npyOf(pixelsOf("float32", 5, 7), "float32", 5, 7);
    expect(refusal(whole.subarray(0, whole.length - 1))).toContain("is a .npy cut short");
    expect(refusal(whole.subarray(0, 20))).toContain("its header is cut short");
    expect(refusal(whole.subarray(0, 9))).toContain("its header is cut short");
    expect(refusal(whole.subarray(0, 7))).toContain("cannot be read as an image");
  });

  it("refuses a negative axis, which numpy never writes", () => {
    expect(refusal(npyBytes(npyHeader("<u2", "(-1, 3)"), new Uint8Array(6)))).toContain(
      "its header gives the shape (-1, 3), and an axis has no negative length",
    );
  });

  it("refuses a header that is not the dict that numpy writes", () => {
    const data = new Uint8Array(8);
    expect(refusal(npyBytes("[1, 2]", data))).toContain("its header is not a dictionary");
    expect(refusal(npyBytes("{'descr': '<u2', 'shape': (2, 2), }", data))).toContain(
      "the correct keys",
    );
    expect(
      refusal(npyBytes("{'descr': '<u2', 'fortran_order': False, 'shape': (2, 2), 'x': 1}", data)),
    ).toContain("the correct keys");
    expect(refusal(npyBytes(npyHeader("<u2", "[2, 2]"), data))).toContain("its shape is not valid");
    expect(refusal(npyBytes(npyHeader("<u2", "(2.0, 2)"), data))).toContain("does not parse");
    expect(
      refusal(npyBytes("{'descr': '<u2', 'fortran_order': 0, 'shape': (2, 2), }", data)),
    ).toContain("fortran_order is not a valid bool");
    expect(
      refusal(npyBytes("{'descr': '<u2', 'fortran_order': False, 'shape': (2, 2)", data)),
    ).toContain("does not parse");
    expect(refusal(npyBytes(`${npyHeader("<u2", "(2, 2)")} 7`, data))).toContain("does not parse");
  });

  it.each(["4.0", "1.1", "0.0"])(
    "refuses a .npy of version %s, which numpy does not write",
    (version) => {
      expect(refusal(npyBytes(npyHeader("<u2", "(1, 1)"), new Uint8Array(2), version))).toContain(
        `numpy writes no .npy of version ${version}`,
      );
    },
  );

  it("refuses a header longer than numpy reads, which records need", () => {
    const header = npyHeader("<u2", "(1, 1)") + " ".repeat(10001);
    expect(refusal(npyBytes(header, new Uint8Array(2)))).toContain("as numpy writes for records");
  });

  it("refuses a header that is not UTF-8 in a .npy of version 3.0", () => {
    const bytes = npyBytes(npyHeader("<u2", "(1, 1)"), new Uint8Array(2), "3.0");
    bytes[12] = 0xff;
    expect(refusal(bytes)).toContain("its header is not UTF-8");
  });

  it("says how to save each file that it refuses", () => {
    const data = new Uint8Array(8);
    const whole = npyOf(pixelsOf("float32", 5, 7), "float32", 5, 7);
    const refused: Record<string, [Uint8Array, string]> = {
      "a version that numpy does not write": [
        npyBytes(npyHeader("<u2", "(1, 1)"), new Uint8Array(2), "4.0"),
        "save it again with numpy",
      ],
      "a header cut short": [whole.subarray(0, 20), "save it again with numpy"],
      "a header that does not parse": [
        npyBytes(npyHeader("<u2", "(2.0, 2)"), data),
        "save it again with numpy",
      ],
      "a negative axis": [
        npyBytes(npyHeader("<u2", "(-1, 3)"), new Uint8Array(6)),
        "save it again with numpy",
      ],
      "a header longer than numpy reads": [
        npyBytes(npyHeader("<u2", "(1, 1)") + " ".repeat(10001), new Uint8Array(2)),
        "save it as an array of integers or floating-point numbers",
      ],
      records: [
        npyBytes(`{'descr': [('a', '<i4')], 'fortran_order': False, 'shape': (2, 2), }`, data),
        "save it as an array of integers or floating-point numbers",
      ],
      "values that are not numbers": [
        npyBytes(npyHeader("<c8", "(2, 2)"), new Uint8Array(64)),
        "save it as an array of integers or floating-point numbers of 8 to 64 bits",
      ],
      "several numbers per pixel": [
        fixtureBytes(FILE_FIXTURES.uint16ThreePerPixel),
        "save it as an array of rows and columns",
      ],
      "numbers cut short": [whole.subarray(0, whole.length - 1), "save it again"],
      "an image too wide to show": [
        npyOf(new Array(40000).fill(7), "uint8", 1, 40000),
        "save it as smaller images",
      ],
    };
    for (const [file, [bytes, advice]] of Object.entries(refused)) {
      expect(refusal(bytes, "a.npy"), file).toMatch(new RegExp(`[^:]: ${advice}$`));
    }
  });

  it("tells a .npy from other files by its first bytes", () => {
    expect(isNpy(npyOf([1], "uint8", 1, 1))).toBe(true);
    expect(isNpy(new Uint8Array([0x89, 0x50, 0x4e, 0x47]))).toBe(false);
    expect(isNpy(new Uint8Array())).toBe(false);
    expect(descrOf("uint8", false)).toBe("|u1");
    expect(pythonShape([3])).toBe("(3,)");
  });
});
