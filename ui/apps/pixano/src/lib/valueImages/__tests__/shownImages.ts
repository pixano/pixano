/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** Value images shown in a view, and a local storage, for the tests of the Workspace's state. */

import { readPixelValues, type PixelValuesJson } from "../pixelValues";
import { showValueImage, type RecordedSize, type ShownValueImage } from "../shownValueImage";
import { newPixelArray, type PixelType, type ValueImage } from "../valueImage";
import type { KeyValueStorage } from "$lib/coloring/colorBySettings";

/** A value image of these numbers, given row by row, `width` of them in each row. */
export function valueImageOf(
  dtype: PixelType,
  numbers: ReadonlyArray<number | bigint>,
  width = numbers.length,
): ValueImage {
  const data = newPixelArray(dtype, numbers.length);
  (data as unknown as { set(values: ArrayLike<number | bigint>): void }).set(numbers);
  return { format: "NPY", dtype, width, height: numbers.length / width, data };
}

/** The image of a file of a view, shown with the pixel values that its view declares. */
export function shownOf(
  view: string,
  dtype: PixelType,
  numbers: ReadonlyArray<number | bigint>,
  declared: PixelValuesJson | null = null,
  options: {
    readonly width?: number;
    readonly recorded?: RecordedSize | null;
    readonly fileName?: string;
  } = {},
): ShownValueImage {
  const { width = numbers.length, recorded = null, fileName = `${view}.npy` } = options;
  return showValueImage(
    view,
    fileName,
    valueImageOf(dtype, numbers, width),
    readPixelValues(declared),
    recorded,
  );
}

/** A local storage held in memory, which can be made to fail. */
export function memoryStorage(): KeyValueStorage & {
  readonly items: Map<string, string>;
  failing: boolean;
} {
  const items = new Map<string, string>();
  const storage = {
    items,
    failing: false,
    getItem: (key: string) => items.get(key) ?? null,
    setItem: (key: string, value: string) => {
      if (storage.failing) throw new Error("The quota is exceeded.");
      items.set(key, value);
    },
    removeItem: (key: string) => {
      if (storage.failing) throw new Error("The storage is denied.");
      items.delete(key);
    },
  };
  return storage;
}
