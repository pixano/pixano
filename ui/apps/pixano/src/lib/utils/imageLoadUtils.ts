/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { Image as ImageJS } from "image-js";

import type {
  RecordImages,
  RecordViewImage,
  ValueImageNotice,
} from "$lib/stores/valueImageStores.svelte";
import { itemMetas } from "$lib/stores/workspaceStores.svelte";
import { Image, isImage } from "$lib/types/dataset";
import { toClientAssetUrl } from "$lib/utils/coreUtils";
import {
  pixelValuesErrorOfView,
  pixelValuesOfView,
  type ViewPixelValues,
  type ViewsPixelValues,
} from "$lib/valueImages/pixelValues";
import { imageFileName, recordedSizeOf, showValueImage } from "$lib/valueImages/shownValueImage";
import { readValueImage } from "$lib/valueImages/valueImageFiles";

export const equalizeHistogram = (imageData: ImageData) => {
  const { width, height, data } = imageData;
  const nPixels = width * height;

  const histR: number[] = new Array(256).fill(0) as number[];
  const histG: number[] = new Array(256).fill(0) as number[];
  const histB: number[] = new Array(256).fill(0) as number[];

  for (let i = 0; i < nPixels * 4; i += 4) {
    histR[data[i]]++;
    histG[data[i + 1]]++;
    histB[data[i + 2]]++;
  }

  const cdfR: number[] = new Array(256).fill(0) as number[];
  const cdfG: number[] = new Array(256).fill(0) as number[];
  const cdfB: number[] = new Array(256).fill(0) as number[];
  cdfR[0] = histR[0];
  cdfG[0] = histG[0];
  cdfB[0] = histB[0];

  for (let i = 1; i < 256; i++) {
    cdfR[i] = cdfR[i - 1] + histR[i];
    cdfG[i] = cdfG[i - 1] + histG[i];
    cdfB[i] = cdfB[i - 1] + histB[i];
  }

  const cdfRMin = cdfR.find((value) => value > 0);
  const cdfGMin = cdfG.find((value) => value > 0);
  const cdfBMin = cdfB.find((value) => value > 0);

  for (let i = 0; i < 256; i++) {
    cdfR[i] = ((cdfR[i] - cdfRMin) / (nPixels - cdfRMin)) * 255;
    cdfG[i] = ((cdfG[i] - cdfGMin) / (nPixels - cdfGMin)) * 255;
    cdfB[i] = ((cdfB[i] - cdfBMin) / (nPixels - cdfBMin)) * 255;
  }

  for (let i = 0; i < nPixels * 4; i += 4) {
    data[i] = Math.round(cdfR[data[i]]);
    data[i + 1] = Math.round(cdfG[data[i + 1]]);
    data[i + 2] = Math.round(cdfB[data[i + 2]]);
  }
};

async function imageToBitmap(img: ImageJS): Promise<ImageBitmap> {
  const offscreen = new OffscreenCanvas(img.width, img.height);
  const ctx = offscreen.getContext("2d");
  if (!ctx) throw new Error("Failed to get 2d context");
  ctx.putImageData(
    new ImageData(new Uint8ClampedArray(img.getRGBAData()), img.width, img.height),
    0,
    0,
  );
  return createImageBitmap(offscreen);
}

export interface LoadImagesOptions {
  /** If true, sort result keys for deterministic ordering. */
  sortKeys?: boolean;
  /** If true, unwrap arrays (take first element). */
  unwrapArrays?: boolean;
  /** If true, filter views to only images (isImage check). */
  filterImages?: boolean;
  /**
   * The pixel values that the dataset's views declare (DATA-62): which files of a view are value
   * images, and how their numbers read.
   */
  pixelValues?: ViewsPixelValues | null;
}

/** An image that the app cannot show, and why (UI-103). */
interface UnshowableImage {
  readonly kind: "unshowable";
  readonly reason: string;
}

/**
 * Load the image of a view: fetch its file once, and read it as the file holds it (DATA-64). A
 * value image keeps its numbers, which the Workspace paints (UI-93); an ordinary image is decoded
 * as it always was, and shows its own colors (UI-103): a color image of 16-bit whole numbers each
 * channel from 0, black, to 65535, full.
 */
async function loadViewImage(
  view: string,
  image: Image,
  declared: ViewPixelValues | null,
): Promise<RecordViewImage | UnshowableImage> {
  const url = image.data.url;
  const response = await fetch(toClientAssetUrl(url));
  if (!response.ok) {
    throw new Error(
      `The image of the view '${view}' could not be loaded: ${response.status} ${response.statusText}`,
    );
  }
  const bytes = await response.arrayBuffer();
  const fileName = imageFileName(url, image.id);
  const reading = await readValueImage(bytes, fileName, declared?.dtype);
  if (reading.kind === "unshowable") return reading;
  if (reading.kind === "value") {
    const recorded = recordedSizeOf(image.data.width, image.data.height);
    const shown = showValueImage(view, fileName, reading.image, declared, recorded);
    return { kind: "value", view, id: image.id, shown };
  }
  // An ordinary image that image-js cannot decode, such as an interlaced color PNG or a TIFF
  // compressed with JPEG, leaves a notice, and the other views of the record show.
  let img: ImageJS;
  try {
    img = await ImageJS.load(bytes);
  } catch (error) {
    return {
      kind: "unshowable",
      reason: `'${fileName}' cannot be decoded: ${error instanceof Error ? error.message : String(error)}`,
    };
  }
  const color = img.channels === 4 ? "rgba" : img.channels === 3 ? "rgb" : "grayscale";
  itemMetas.update((metas) => (metas ? { ...metas, color } : metas));
  const bitmap = await imageToBitmap(img);
  return { kind: "ordinary", view, image: { id: image.id, element: bitmap } };
}

/**
 * Load the images of a record's views, each file fetched once: the ordinary ones decoded, the
 * value ones with their numbers (UI-93), which `showRecordImages` paints. A file that the app
 * cannot show, and pixel values that cannot be read, leave a notice that says why.
 *
 * @returns The images of the views, in the order in which they finished loading, or in the order
 *   of their names with `sortKeys`.
 */
export async function loadImagesFromViews(
  views: Record<string, Image | Image[]>,
  options: LoadImagesOptions = {},
): Promise<RecordImages> {
  const { sortKeys = false, unwrapArrays = false, filterImages = false } = options;
  const pixelValues = options.pixelValues ?? null;

  const loaded: RecordViewImage[] = [];
  const notices: ValueImageNotice[] = [];
  const promises: Promise<void>[] = Object.entries(views).map(async ([key, value]) => {
    const imageObject = unwrapArrays && Array.isArray(value) ? value[0] : value;
    if (Array.isArray(imageObject)) return;
    if (filterImages && !isImage(imageObject)) return;
    if (!isImage(imageObject)) return;
    if (!imageObject.data.url) return;

    const error = pixelValuesErrorOfView(pixelValues, key);
    if (error !== null) notices.push({ view: key, text: error });
    const entry = await loadViewImage(key, imageObject, pixelValuesOfView(pixelValues, key));
    if (entry.kind === "unshowable") notices.push({ view: key, text: entry.reason });
    else loaded.push(entry);
  });

  await Promise.all(promises);

  const byName = (a: { view: string }, b: { view: string }) =>
    a.view < b.view ? -1 : a.view > b.view ? 1 : 0;
  return {
    views: sortKeys ? [...loaded].sort(byName) : loaded,
    notices: [...notices].sort(byName),
  };
}
