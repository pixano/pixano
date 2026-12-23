/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The number of the pixel under the pointer on a value image (UI-101), as the canvas shows it. It
 * follows the pointer as it moves, and the images that the views show as they change under a
 * pointer at rest, such as the frames of a video that plays: the number shown is always that of
 * the image on the canvas, never that of the frame shown before it (UI-102).
 */

import type { LoadedImagesPerView } from "$lib/types/dataset";
import { valueReadoutAt, type ShownValueImage } from "$lib/valueImages/shownValueImage";

/** The number under the pointer, with the view and the pixel that it is on. */
export interface ValueReadout {
  readonly view: string;
  readonly x: number;
  readonly y: number;
  readonly text: string;
}

/** The pointer, in the pixels of the image of a view, as `getRelativePointerPosition` gives it. */
export interface PointerPoint {
  readonly x: number;
  readonly y: number;
}

/** Where the pointer is on the image of a view, or nothing when the canvas does not know it. */
export type PointerOnView = (view: string) => PointerPoint | null | undefined;

/** The numbers of the image that a view shows last, or undefined for an ordinary image. */
export function shownValueOf(
  images: LoadedImagesPerView,
  view: string,
): ShownValueImage | undefined {
  const viewImages = images[view];
  if (!Array.isArray(viewImages) || viewImages.length === 0) return undefined;
  return viewImages[viewImages.length - 1]?.value;
}

/**
 * The number of the pixel under the pointer on the value image of the view that it is on, or
 * null where it is on none: on an ordinary image, a blank frame, or past the pixels of the image.
 */
export function valueReadoutOf(
  images: LoadedImagesPerView,
  pointerOn: PointerOnView,
): ValueReadout | null {
  let readout: ValueReadout | null = null;
  for (const view of Object.keys(images)) {
    const shown = shownValueOf(images, view);
    if (!shown) continue;
    const point = pointerOn(view);
    if (!point) continue;
    const text = valueReadoutAt(shown, point.x, point.y);
    if (text !== null) readout = { view, x: Math.floor(point.x), y: Math.floor(point.y), text };
  }
  return readout;
}

/** Whether two readouts show the same thing, so that the canvas need not show it again. */
export function sameValueReadout(a: ValueReadout | null, b: ValueReadout | null): boolean {
  return a?.text === b?.text && a?.view === b?.view && a?.x === b?.x && a?.y === b?.y;
}

/** The readout of a canvas, told what the pointer and the images do. */
export interface ValueReadoutTracker {
  /** The pointer moved on the canvas: read the number under it. */
  pointerMoved(): void;
  /** The pointer left the canvas: show no number until it comes back. */
  pointerLeft(): void;
  /** The images that the views show changed: read the number under a pointer at rest again. */
  imagesChanged(): void;
  /** Show no number until the pointer moves again, as the canvas clears its inputs. */
  clear(): void;
}

/**
 * Track the number under the pointer of a canvas.
 *
 * @param imagesOf - The images that the views show now.
 * @param pointerOn - Where the pointer is now on the image of a view.
 * @param show - Show a readout, or none: called only when what shows changes.
 */
export function createValueReadout(
  imagesOf: () => LoadedImagesPerView,
  pointerOn: PointerOnView,
  show: (readout: ValueReadout | null) => void,
): ValueReadoutTracker {
  let shown: ValueReadout | null = null;
  // The canvas keeps the last place of the pointer after it leaves: only a pointer on it counts.
  let onCanvas = false;

  const showReadout = (readout: ValueReadout | null) => {
    if (sameValueReadout(readout, shown)) return;
    shown = readout;
    show(readout);
  };
  const read = () => showReadout(valueReadoutOf(imagesOf(), pointerOn));

  return {
    pointerMoved() {
      onCanvas = true;
      read();
    },
    pointerLeft() {
      onCanvas = false;
      showReadout(null);
    },
    imagesChanged() {
      if (onCanvas) read();
    },
    clear() {
      showReadout(null);
    },
  };
}
