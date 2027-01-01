/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * A value image that a view of the Workspace shows, with what the browser computes of it once,
 * when it opens: its statistics, the pixel values that apply to it, and what the app says of it.
 * Its numbers stay as its file holds them, whatever the range and the palette (UI-99): a change
 * of either paints them again, and nothing is asked of the server.
 */

import { compareExact, type ValueRange } from "./exactNumbers";
import { applicablePixelValues, type ViewPixelValues } from "./pixelValues";
import { formatPixelReadout } from "./valueFormatting";
import { valueAt, type ValueImage } from "./valueImage";
import { BLOB_ROUTE_SEGMENT } from "./valueImageConstants";
import { valueStatistics, wholeExtent, type ValueStatistics } from "./valueRanges";

/** The size that the dataset records for an image. */
export interface RecordedSize {
  readonly width: number;
  readonly height: number;
}

/** A value image shown in a view of the Workspace. */
export interface ShownValueImage {
  /** The logical name of its view. */
  readonly view: string;
  /** The name of its file, as the notices name it. */
  readonly fileName: string;
  /** Its numbers, its type and its size, as its file holds them (DATA-64). */
  readonly image: ValueImage;
  /** The pixel values that its view declares, or null. */
  readonly declared: ViewPixelValues | null;
  /** Those that apply to its file: none for a file of another type than the declared one. */
  readonly applicable: ViewPixelValues | null;
  /** Whether its file holds another type than the one that its view declares (UI-108). */
  readonly otherType: boolean;
  /** Its automatic range and the extent of its valid, finite values, computed once (DATA-60). */
  readonly statistics: ValueStatistics;
  /** What the app says of it: another type, another size than the dataset says (UI-108). */
  readonly notices: readonly string[];
}

/**
 * The size that the dataset records for an image, from the `width` and the `height` of its row,
 * or null when it records none: 0 × 0 is none (DATA-64), and so is a size that is not two whole
 * numbers above 0.
 */
export function recordedSizeOf(width: unknown, height: unknown): RecordedSize | null {
  const valid = (side: unknown): side is number =>
    typeof side === "number" && Number.isInteger(side) && side > 0;
  return valid(width) && valid(height) ? { width, height } : null;
}

/**
 * The name of the file of an image, as a notice names it: the last part of its URL, or the image's
 * id where its URL names no file (an image stored in the dataset, served by its `/blob` route, or
 * a data URL).
 */
export function imageFileName(url: string, imageId: string): string {
  const fallback = `image ${imageId}`;
  if (url.startsWith("data:")) return fallback;
  const path = url.split(/[?#]/, 1)[0];
  const segment = path.slice(path.lastIndexOf("/") + 1);
  let name = segment;
  try {
    name = decodeURIComponent(segment);
  } catch {
    // A segment that is no valid escape is named as it is written.
  }
  return name === "" || name === BLOB_ROUTE_SEGMENT ? fallback : name;
}

/** What the app says of a file of another type than the one that its view declares (UI-108). */
export function otherTypeNotice(
  fileName: string,
  view: string,
  fileType: string,
  declaredType: string,
): string {
  return (
    `'${fileName}' holds ${fileType} numbers, while the view '${view}' declares ${declaredType}: ` +
    "it shows on its own automatic range, every number but NaN valid and none converted."
  );
}

/** What the app says of a file of another size than the one that the dataset records (UI-108). */
export function otherSizeNotice(
  fileName: string,
  width: number,
  height: number,
  recorded: RecordedSize,
): string {
  return (
    `'${fileName}' is ${width} × ${height} pixels, while the dataset records ` +
    `${recorded.width} × ${recorded.height}.`
  );
}

/**
 * A value image as its view shows it: its statistics computed once, with the pixel values that
 * apply to it (DATA-64), and the notices of UI-108 when its file holds another type than its view
 * declares, or another size than the dataset records.
 *
 * @param view - The logical name of its view.
 * @param fileName - The name of its file (`imageFileName`).
 * @param image - Its numbers, as its file holds them.
 * @param declared - The pixel values that its view declares, or null.
 * @param recordedSize - The size that the dataset records for it, or null (`recordedSizeOf`).
 */
export function showValueImage(
  view: string,
  fileName: string,
  image: ValueImage,
  declared: ViewPixelValues | null,
  recordedSize: RecordedSize | null,
): ShownValueImage {
  const applicable = applicablePixelValues(declared, image.dtype);
  const otherType = declared !== null && applicable === null;
  const notices: string[] = [];
  if (declared !== null && otherType)
    notices.push(otherTypeNotice(fileName, view, image.dtype, declared.dtype));
  if (
    recordedSize !== null &&
    (recordedSize.width !== image.width || recordedSize.height !== image.height)
  ) {
    notices.push(otherSizeNotice(fileName, image.width, image.height, recordedSize));
  }
  return {
    view,
    fileName,
    image,
    declared,
    applicable,
    otherType,
    statistics: valueStatistics(image, applicable),
    notices,
  };
}

/**
 * Whether an image holds two different valid, finite values: the first of a view to do so, but
 * one of another type, opens the view on its automatic range (UI-97).
 */
export function holdsTwoValues(shown: ShownValueImage): boolean {
  const { extent } = shown.statistics;
  return extent !== null && compareExact(extent.min, extent.max) < 0;
}

/**
 * The span of the slider of the range (UI-95): the valid range that the view declares, else the
 * valid, finite values of the image shown, from the smallest to the largest, whose automatic range
 * stands for them when it does not hold two different ones (UI-96). A file of another type than
 * the declared one takes its own values.
 */
export function sliderSpanOf(shown: ShownValueImage): ValueRange {
  return shown.applicable?.validRange ?? wholeExtent(shown.statistics);
}

/**
 * What the app shows of the pixel under the pointer (UI-101): its number as its file holds it,
 * whatever the range and the palette, with its converted value (UI-107), or that it holds no value.
 *
 * @param x - The pointer, in the pixels of the image, as `getRelativePointerPosition` of its view
 *   gives it.
 * @param y - Likewise.
 * @returns The text, or null when the pointer is not on the image.
 */
export function valueReadoutAt(shown: ShownValueImage, x: number, y: number): string | null {
  const value = valueAt(shown.image, x, y);
  if (value === undefined) return null;
  return formatPixelReadout(value, shown.image.dtype, shown.declared);
}
