/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  applicablePixelValues,
  pixelValuesErrorOfView,
  pixelValuesOfView,
  readPixelValues,
  readViewsPixelValues,
} from "../pixelValues";
import {
  bytesOf,
  isBigIntType,
  isPixelType,
  kindOf,
  PIXEL_TYPES,
  valueAt,
  wholeTypeLimits,
  type ValueImage,
} from "../valueImage";
import type { PixelValues, SchemaDescriptor } from "$lib/api/restTypes";

/** Pixel values as `GET /datasets/{id}` answers them, every field given (API-95). */
const DEPTH: PixelValues = {
  modality: "depth",
  dtype: "uint64",
  unit: "mm",
  scale: 0.001,
  offset: 0,
  valid_range: [1, "18446744073709551614"],
  invalid_values: [0, "18446744073709551615"],
  default_display_range: [500, "9007199254740993"],
};

describe("readPixelValues", () => {
  it("reads the pixel values of a view, its whole numbers beyond 2^53 as bigints (DATA-66)", () => {
    expect(readPixelValues(DEPTH)).toEqual({
      modality: "depth",
      dtype: "uint64",
      unit: "mm",
      scale: 0.001,
      offset: 0,
      validRange: { min: 1, max: 18446744073709551614n },
      invalidValues: [0, 18446744073709551615n],
      defaultDisplayRange: { min: 500, max: 9007199254740993n },
    });
  });

  it("gives the fields that info.json leaves out their defaults", () => {
    expect(readPixelValues({ modality: "thermal", dtype: "float32" })).toEqual({
      modality: "thermal",
      dtype: "float32",
      unit: null,
      scale: 1,
      offset: 0,
      validRange: null,
      invalidValues: [],
      defaultDisplayRange: null,
    });
    expect(readPixelValues({ modality: "thermal", dtype: "float32", unit: "" })?.unit).toBeNull();
    expect(readPixelValues(null)).toBeNull();
    expect(readPixelValues(undefined)).toBeNull();
  });

  it("refuses pixel values that the server does not write", () => {
    expect(() => readPixelValues({ ...DEPTH, dtype: "complex64" })).toThrow(TypeError);
    expect(() => readPixelValues({ ...DEPTH, scale: 0 })).toThrow(RangeError);
    expect(() => readPixelValues({ ...DEPTH, valid_range: [5, 5] })).toThrow(RangeError);
    expect(() => readPixelValues({ ...DEPTH, default_display_range: ["10", 1] })).toThrow(
      RangeError,
    );
    expect(() => readPixelValues({ ...DEPTH, invalid_values: ["1.5"] })).toThrow(TypeError);
    expect(() => readPixelValues({ ...DEPTH, valid_range: [1] as never })).toThrow(TypeError);
  });
});

describe("readViewsPixelValues", () => {
  it("reads the pixel values of each view of a dataset, by its logical name", () => {
    const views = {
      depth: { type: "image", pixel_values: DEPTH },
      rgb: { type: "image" },
    } as unknown as Record<string, SchemaDescriptor>;
    const read = readViewsPixelValues(views);
    expect(Object.keys(read.views)).toEqual(["depth", "rgb"]);
    expect(read.views.depth?.dtype).toBe("uint64");
    expect(read.views.rgb).toBeNull();
    expect(read.errors).toEqual({});
    expect(readViewsPixelValues(undefined)).toEqual({ views: {}, errors: {} });
  });

  it("leaves a view whose pixel values it cannot read declaring none, and says why", () => {
    const views = {
      thermal: { pixel_values: { ...DEPTH, scale: 0 } },
      depth: { pixel_values: DEPTH },
    } as unknown as Record<string, SchemaDescriptor>;
    const read = readViewsPixelValues(views);
    expect(read.views.thermal).toBeNull();
    expect(read.views.depth?.dtype).toBe("uint64");
    expect(pixelValuesErrorOfView(read, "thermal")).toMatch(
      /^The pixel values of the view 'thermal' cannot be read: /,
    );
    expect(pixelValuesErrorOfView(read, "depth")).toBeNull();
  });

  it("finds a view by its logical name, whatever the name", () => {
    const views = JSON.parse(
      `{"__proto__": {"pixel_values": ${JSON.stringify(DEPTH)}}, "rgb": {}}`,
    ) as Record<string, SchemaDescriptor>;
    const read = readViewsPixelValues(views);
    expect(pixelValuesOfView(read, "__proto__")?.dtype).toBe("uint64");
    expect(pixelValuesOfView(read, "rgb")).toBeNull();
    expect(pixelValuesOfView(read, "constructor")).toBeNull();
    expect(pixelValuesOfView(undefined, "rgb")).toBeNull();
  });
});

describe("applicablePixelValues", () => {
  it("applies the pixel values of a view to a file of their type only (DATA-64)", () => {
    const depth = readPixelValues(DEPTH);
    expect(applicablePixelValues(depth, "uint64")).toBe(depth);
    expect(applicablePixelValues(depth, "uint16")).toBeNull();
    expect(applicablePixelValues(null, "uint64")).toBeNull();
  });
});

describe("the types of the numbers (DATA-62)", () => {
  it("are numpy's names, in the server's order", () => {
    expect(PIXEL_TYPES).toEqual([
      "int8",
      "int16",
      "int32",
      "int64",
      "uint8",
      "uint16",
      "uint32",
      "uint64",
      "float16",
      "float32",
      "float64",
    ]);
    expect(isPixelType("float16")).toBe(true);
    expect(isPixelType("bool")).toBe(false);
    expect(PIXEL_TYPES.map(bytesOf)).toEqual([1, 2, 4, 8, 1, 2, 4, 8, 2, 4, 8]);
    expect(PIXEL_TYPES.map(kindOf)).toEqual([
      "int",
      "int",
      "int",
      "int",
      "uint",
      "uint",
      "uint",
      "uint",
      "float",
      "float",
      "float",
    ]);
    expect(PIXEL_TYPES.filter(isBigIntType)).toEqual(["int64", "uint64"]);
  });

  it("hold the whole numbers between their limits", () => {
    expect(wholeTypeLimits("int8")).toEqual({ min: -128n, max: 127n });
    expect(wholeTypeLimits("uint16")).toEqual({ min: 0n, max: 65535n });
    expect(wholeTypeLimits("int64")).toEqual({ min: -(2n ** 63n), max: 2n ** 63n - 1n });
    expect(wholeTypeLimits("uint64")).toEqual({ min: 0n, max: 2n ** 64n - 1n });
  });
});

describe("valueAt", () => {
  const image: ValueImage = {
    format: "NPY",
    dtype: "uint64",
    width: 2,
    height: 2,
    data: new BigUint64Array([1n, 2n, 3n, 18446744073709551615n]),
  };

  it("gives the number of the pixel under a point, as the file holds it (UI-101)", () => {
    expect(valueAt(image, 0, 0)).toBe(1n);
    expect(valueAt(image, 1.99, 0.5)).toBe(2n);
    expect(valueAt(image, 1, 1)).toBe(18446744073709551615n);
  });

  it("gives nothing outside the image", () => {
    expect(valueAt(image, -0.01, 0)).toBeUndefined();
    expect(valueAt(image, 2, 0)).toBeUndefined();
    expect(valueAt(image, 0, 2)).toBeUndefined();
    expect(valueAt(image, NaN, 0)).toBeUndefined();
  });
});
