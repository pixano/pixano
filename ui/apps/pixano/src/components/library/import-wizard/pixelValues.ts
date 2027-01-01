/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * What Review shows of the pixel values that a view declares (UI-109): they cannot change once the
 * dataset exists, so Review is where a wrong unit or a range in the wrong unit can still be seen.
 */

import { DEFAULT_PIXEL_OFFSET, DEFAULT_PIXEL_SCALE } from "./wizardConstants";
import type { PixelValueNumber, PixelValueRange, PixelValues } from "$lib/api/restTypes";

/** One line of the pixel values of a view: a field's label, and its value as text. */
export interface PixelValueLine {
  label: string;
  value: string;
}

/**
 * Write a number of the pixel values exactly (DATA-66): a whole number that JSON writes as a string,
 * as its digits; a JSON number, as the shortest text that reads back as that number.
 */
export function formatPixelValueNumber(value: PixelValueNumber): string {
  return typeof value === "string" ? value : String(value);
}

function formatRange([minimum, maximum]: PixelValueRange): string {
  return `${formatPixelValueNumber(minimum)} to ${formatPixelValueNumber(maximum)}`;
}

/**
 * The lines of the pixel values that a view declares, in the order of DATA-62: its modality and its
 * type, then each other field that differs from its default. None for a view that declares none.
 */
export function pixelValueLines(pixelValues: PixelValues | null | undefined): PixelValueLine[] {
  if (!pixelValues) return [];
  const lines: PixelValueLine[] = [
    { label: "Modality", value: pixelValues.modality },
    { label: "Type", value: pixelValues.dtype },
  ];
  if (pixelValues.unit) lines.push({ label: "Unit", value: pixelValues.unit });
  if (pixelValues.scale !== DEFAULT_PIXEL_SCALE) {
    lines.push({ label: "Scale", value: formatPixelValueNumber(pixelValues.scale) });
  }
  if (pixelValues.offset !== DEFAULT_PIXEL_OFFSET) {
    lines.push({ label: "Offset", value: formatPixelValueNumber(pixelValues.offset) });
  }
  if (pixelValues.valid_range) {
    lines.push({ label: "Valid range", value: formatRange(pixelValues.valid_range) });
  }
  if (pixelValues.invalid_values.length) {
    const invalid = pixelValues.invalid_values.map(formatPixelValueNumber).join(", ");
    lines.push({ label: "Invalid values", value: invalid });
  }
  if (pixelValues.default_display_range) {
    const range = formatRange(pixelValues.default_display_range);
    lines.push({ label: "Default display range", value: range });
  }
  return lines;
}

/**
 * Whether Review recalls that the ranges and the invalid values of a view are numbers as its files
 * hold them, before the conversion (DATA-62): when the view converts its numbers to a unit, and
 * declares some of them.
 */
export function readsBeforeConversion(pixelValues: PixelValues | null | undefined): boolean {
  if (!pixelValues) return false;
  const converts =
    !!pixelValues.unit ||
    pixelValues.scale !== DEFAULT_PIXEL_SCALE ||
    pixelValues.offset !== DEFAULT_PIXEL_OFFSET;
  const declaresNumbers =
    !!pixelValues.valid_range ||
    pixelValues.invalid_values.length > 0 ||
    !!pixelValues.default_display_range;
  return converts && declaresNumbers;
}
