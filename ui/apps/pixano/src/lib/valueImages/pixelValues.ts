/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The pixel values that a view declares (DATA-62), as the routes answer them (API-95), read with
 * their numbers exact (DATA-66): a whole number that JSON writes as the string of its digits is a
 * `bigint`, never a 64-bit float.
 */

import {
  isValueRange,
  readExactNumber,
  sameNumber,
  type ExactNumber,
  type ValueRange,
} from "./exactNumbers";
import { isPixelType, type PixelType } from "./valueImage";
import { DEFAULT_OFFSET, DEFAULT_SCALE } from "./valueImageConstants";
import type { PixelValues, SchemaDescriptor } from "$lib/api/restTypes";

/** The pixel values of a view, every number exact. */
export interface ViewPixelValues {
  /** What the numbers measure, such as `depth`, `thermal` or `intensity`. */
  readonly modality: string;
  /** The type of the numbers of the files. */
  readonly dtype: PixelType;
  /** The unit of the converted values, such as `m` or `°C`, or null. */
  readonly unit: string | null;
  /** The conversion: the converted value is `number × scale + offset`. */
  readonly scale: ExactNumber;
  readonly offset: ExactNumber;
  /** The smallest and the largest valid numbers, both included, or null. */
  readonly validRange: ValueRange | null;
  /** The numbers that stand for a missing or a bad measure. */
  readonly invalidValues: readonly ExactNumber[];
  /** The range to read the view on when nobody chose one, or null. */
  readonly defaultDisplayRange: ValueRange | null;
}

function readRange(value: unknown, field: string): ValueRange | null {
  if (value === null || value === undefined) return null;
  if (!Array.isArray(value) || value.length !== 2) {
    throw new TypeError(`${field} must be two numbers, got ${JSON.stringify(value)}`);
  }
  const min = readExactNumber(value[0]);
  const max = readExactNumber(value[1]);
  if (!isValueRange(min, max)) {
    throw new RangeError(
      `${field} must go from a number to a greater one, got ${String(min)} to ${String(max)}`,
    );
  }
  return { min, max };
}

/**
 * Pixel values as the routes answer them (API-95), or as `info.json` writes them, the fields left
 * at their defaults left out.
 */
export type PixelValuesJson = Pick<PixelValues, "modality" | "dtype"> &
  Partial<Omit<PixelValues, "modality" | "dtype">>;

/**
 * Read the pixel values that a view declares, as `GET /datasets/{id}` answers them in
 * `info.views.<name>.pixel_values` (API-95), every number exact (DATA-66). A field left out takes
 * its default, as `info.json` leaves it out.
 *
 * @param raw - The pixel values of the view, null or undefined when it declares none.
 * @returns The pixel values, or null for a view that declares none.
 * @throws TypeError or RangeError for pixel values that the server does not write: a type that
 *   DATA-62 does not name, a number that is neither a finite JSON number nor a string of digits, a
 *   range whose first number is not below its second, a scale of 0.
 */
export function readPixelValues(raw: PixelValuesJson | null | undefined): ViewPixelValues | null {
  if (raw === null || raw === undefined) return null;
  if (!isPixelType(raw.dtype))
    throw new TypeError(`the type ${String(raw.dtype)} is not one of DATA-62`);
  const scale = readExactNumber(raw.scale ?? DEFAULT_SCALE);
  if (sameNumber(scale, 0)) throw new RangeError("the scale of a conversion must not be 0");
  const invalidValues = raw.invalid_values ?? [];
  if (!Array.isArray(invalidValues))
    throw new TypeError("invalid_values must be a list of numbers");
  return {
    modality: String(raw.modality),
    dtype: raw.dtype,
    unit: typeof raw.unit === "string" && raw.unit !== "" ? raw.unit : null,
    scale,
    offset: readExactNumber(raw.offset ?? DEFAULT_OFFSET),
    validRange: readRange(raw.valid_range, "valid_range"),
    invalidValues: invalidValues.map(readExactNumber),
    defaultDisplayRange: readRange(raw.default_display_range, "default_display_range"),
  };
}

/**
 * The pixel values of the views of a dataset, by the view's logical name (DATA-62), as the
 * Workspace receives them from `GET /datasets/{id}` (API-95).
 */
export interface ViewsPixelValues {
  /**
   * The pixel values of each view: null for a view that declares none, and for one whose pixel
   * values cannot be read.
   */
  readonly views: Readonly<Record<string, ViewPixelValues | null>>;
  /** Why the pixel values of a view cannot be read, by the view's logical name. */
  readonly errors: Readonly<Record<string, string>>;
}

/** The pixel values of a dataset whose views declare none. */
export const NO_PIXEL_VALUES: ViewsPixelValues = Object.freeze({
  views: Object.freeze({}),
  errors: Object.freeze({}),
});

/**
 * Read the pixel values of every view of a dataset, by the view's logical name, from the `views`
 * of its description (`DatasetInfoResponse.views`). Pixel values that `readPixelValues` refuses,
 * which the server does not write, leave their view declaring none, and say why, so that its
 * images still open, and the rest of the dataset with them.
 */
export function readViewsPixelValues(
  views: Readonly<Record<string, SchemaDescriptor>> | null | undefined,
): ViewsPixelValues {
  const read: Array<[string, ViewPixelValues | null]> = [];
  const errors: Array<[string, string]> = [];
  for (const [name, descriptor] of Object.entries(views ?? {})) {
    try {
      read.push([name, readPixelValues(descriptor?.pixel_values)]);
    } catch (error) {
      const why = error instanceof Error ? error.message : String(error);
      read.push([name, null]);
      errors.push([name, `The pixel values of the view '${name}' cannot be read: ${why}`]);
    }
  }
  return { views: Object.fromEntries(read), errors: Object.fromEntries(errors) };
}

/** The pixel values of a view, by its logical name: null when it declares none. */
export function pixelValuesOfView(
  pixelValues: ViewsPixelValues | null | undefined,
  view: string,
): ViewPixelValues | null {
  if (!pixelValues || !Object.hasOwn(pixelValues.views, view)) return null;
  return pixelValues.views[view] ?? null;
}

/** Why the pixel values of a view cannot be read, or null when they can, or when it declares none. */
export function pixelValuesErrorOfView(
  pixelValues: ViewsPixelValues | null | undefined,
  view: string,
): string | null {
  if (!pixelValues || !Object.hasOwn(pixelValues.errors, view)) return null;
  return pixelValues.errors[view] ?? null;
}

/**
 * The pixel values of a view that apply to a file whose numbers are of type `dtype` (DATA-64):
 * those of the view when it declares this type, else none. A file of another type is read without
 * them: every number but NaN valid, none converted, on its own automatic range (UI-108).
 */
export function applicablePixelValues(
  pixelValues: ViewPixelValues | null | undefined,
  dtype: PixelType,
): ViewPixelValues | null {
  return pixelValues && pixelValues.dtype === dtype ? pixelValues : null;
}
