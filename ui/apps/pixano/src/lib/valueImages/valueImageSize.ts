/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** The size of a value image that the app shows, checked before its numbers are read. */

import { ValueImageError } from "./valueImage";
import { MAX_VALUE_IMAGE_PIXELS, MAX_VALUE_IMAGE_SIDE } from "./valueImageConstants";

/**
 * Refuse a value image that the app cannot show: wider or taller than `MAX_VALUE_IMAGE_SIDE`, or
 * of more than `MAX_VALUE_IMAGE_PIXELS` pixels, since each one is painted on a canvas of its size.
 *
 * @param width - Its columns, as its file gives them: a `bigint` for a `.npy`, whose axes can be
 *   longer than a `number` holds exactly.
 * @param height - Its rows.
 * @param name - The name of its file, which the message names.
 * @throws ValueImageError naming the file, its size and the limit, and saying to save it as
 *   smaller images, which the app shows.
 */
export function checkShownSize(
  width: number | bigint,
  height: number | bigint,
  name: string,
): void {
  const columns = BigInt(width);
  const rows = BigInt(height);
  const side = BigInt(MAX_VALUE_IMAGE_SIDE);
  if (columns > side || rows > side) {
    throw new ValueImageError(
      `'${name}' holds ${width} × ${height} pixels, and the app shows an image of ` +
        `${MAX_VALUE_IMAGE_SIDE} pixels at most on each side: save it as smaller images`,
    );
  }
  if (columns * rows > BigInt(MAX_VALUE_IMAGE_PIXELS)) {
    throw new ValueImageError(
      `'${name}' holds ${width} × ${height} pixels, and the app shows an image of ` +
        `${MAX_VALUE_IMAGE_PIXELS} pixels at most: save it as smaller images`,
    );
  }
}
