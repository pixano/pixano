/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** The texts of the Display settings of a view of value images (UI-94 to UI-100, UI-107). */

import type { ValueRange } from "./exactNumbers";
import type { ShownValueImage } from "./shownValueImage";
import type { RangeSource } from "./valueDisplaySession";
import { formatValue, formatValueSuffix } from "./valueFormatting";

/** Where the range of a view comes from, as the Display settings say it (DATA-63, UI-97). */
export const RANGE_SOURCE_LABELS: Readonly<Record<RangeSource, string>> = {
  set: "The range that you set, kept in this browser.",
  default: "The default display range of the view.",
  opened: "The automatic range of the first image of the view that holds values.",
  own: "The automatic range of this image.",
};

/** What the numbers of a view are, beside its name: what they measure, and their type. */
export function viewCaptionOf(shown: ShownValueImage): string {
  const modality = shown.applicable?.modality;
  return modality ? `${modality} · ${shown.image.dtype}` : shown.image.dtype;
}

/**
 * The ends of the scale of the palette (UI-100), each with its converted value and its unit where
 * the view declares them (UI-107): `1500 (1.5 m)`.
 */
export function scaleEndsOf(
  shown: ShownValueImage,
  range: ValueRange,
): { readonly min: string; readonly max: string } {
  return {
    min: formatValue(range.min, null, shown.applicable),
    max: formatValue(range.max, null, shown.applicable),
  };
}

/** What shows beside a typed end of the range: its converted value and its unit (UI-107). */
export function endSuffixOf(shown: ShownValueImage, value: ValueRange["min"]): string {
  return formatValueSuffix(value, shown.applicable);
}
