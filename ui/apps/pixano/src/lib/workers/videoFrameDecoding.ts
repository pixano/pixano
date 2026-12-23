/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * How the frame worker decodes the file of a frame, with no store and no DOM: by what its first
 * bytes say that it is (DATA-64), whatever the type of the part that brought it or its name.
 *
 * A frame that is not a `.npy`, a PNG or a TIFF, such as a JPEG, and a PNG whose header says that
 * it holds an ordinary image go to the browser's own decoder (`createImageBitmap`), unread past
 * their first bytes, as every frame did before: no JPEG or PNG frame changes decoder (UI-103). A
 * `.npy`, a TIFF and the PNG of a value image are read whole by the readers of the value images of
 * the Workspace (`readValueImage`), which tell a value image, with its numbers, from an ordinary
 * image and from a file that the app cannot show. The values of a value image are ranked here, in
 * the worker (`showValueImage`), never on the page. An ordinary TIFF, which Chrome's own decoder
 * does not decode, is decoded by image-js, as the Workspace decodes a still one.
 */

import { Image as ImageJS, Stack } from "image-js";

import type { FrameFormatClass } from "../utils/videoFrameBudget";
import { isNpy } from "../valueImages/npy";
import { isPng, readPngHeader } from "../valueImages/png";
import {
  recordedSizeOf,
  showValueImage,
  type ShownValueImage,
} from "../valueImages/shownValueImage";
import { isTiff } from "../valueImages/tiff";
import { pngReadingKindOf, readValueImage } from "../valueImages/valueImageFiles";
import type { FrameDecodeContext, FrameWorkerResponse } from "./videoFrameProtocol";

/**
 * How the worker reads a frame: `browser`, the browser's own decoder gets its file, unread past its
 * first bytes; `whole`, the worker reads its file whole (`readFrame`).
 */
export type FrameReading = "browser" | "whole";

/** The class of the format of a file, from its first bytes: a `.npy`, a PNG, a TIFF, or other. */
export function frameFileFormatOf(head: Uint8Array): FrameFormatClass {
  if (isNpy(head)) return "NPY";
  if (isPng(head)) return "PNG";
  if (isTiff(head)) return "TIFF";
  return "other";
}

/**
 * How the worker reads a frame, from the first bytes of its file (`FRAME_HEAD_BYTES`), whatever its
 * name and the type of the part that brought it: a file of another format than a `.npy`, a PNG or
 * a TIFF, and a PNG whose header says that it holds an ordinary image (`pngReadingKindOf`), which
 * the IHDR chunk in its first 33 bytes tells, go to the browser; the others are read whole. A PNG
 * whose header does not read is read whole too, which says why the app cannot show it.
 *
 * @param head - The first bytes of the file, or the whole of a shorter one.
 * @param context - The frame, of which this reads the name of its file and the type that its view
 *   declares: an 8-bit gray PNG is a value image only where its view declares that type.
 */
export function frameReadingOf(
  head: Uint8Array,
  context: Pick<FrameDecodeContext, "fileName" | "pixelValues">,
): FrameReading {
  const format = frameFileFormatOf(head);
  if (format === "other") return "browser";
  if (format !== "PNG") return "whole";
  try {
    const header = readPngHeader(head, context.fileName);
    return pngReadingKindOf(header, context.pixelValues?.dtype) === "ordinary"
      ? "browser"
      : "whole";
  } catch {
    return "whole";
  }
}

/** An ordinary image decoded here, as 8-bit RGBA, row by row. */
export interface OrdinaryFrameRgba {
  readonly kind: "rgba";
  readonly rgba: Uint8ClampedArray;
  readonly width: number;
  readonly height: number;
}

/** A file that the app cannot show, and why, in a message that names the file (UI-103). */
export interface UnshowableFrame {
  readonly kind: "unshowable";
  readonly reason: string;
}

/**
 * Why the app cannot show a file that its decoder refused, as the Workspace says it of a still
 * image (`imageLoadUtils.ts`): `'<file>' cannot be decoded: <what the decoder said>`.
 */
export function undecodableReasonOf(fileName: string, why: string): string {
  return `'${fileName}' cannot be decoded: ${why}`;
}

/**
 * Decode an ordinary TIFF with image-js, as the Workspace decodes a still one: in 8-bit RGBA, a
 * 16-bit channel as its high byte, so that each channel shows from 0, black, to 65535, full
 * (UI-103). image-js reads the bytes of a TIFF with no DOM, so it decodes in a worker. Of a TIFF
 * of several images, the first one shows, as the readers of value images read it.
 *
 * @returns The colors, or why the file cannot be decoded, as the Workspace says it of a still one.
 */
export async function ordinaryFrameRgba(
  bytes: Uint8Array,
  fileName: string,
): Promise<OrdinaryFrameRgba | UnshowableFrame> {
  try {
    const loaded = await ImageJS.load(bytes);
    const image = loaded instanceof Stack ? loaded[0] : loaded;
    const colors = image.getRGBAData({ clamped: true });
    return {
      kind: "rgba",
      rgba: colors instanceof Uint8ClampedArray ? colors : new Uint8ClampedArray(colors),
      width: image.width,
      height: image.height,
    };
  } catch (error) {
    const why = error instanceof Error ? error.message : String(error);
    return { kind: "unshowable", reason: undecodableReasonOf(fileName, why) };
  }
}

/**
 * A value image whose numbers fill a buffer of their own, so that the worker hands them to the
 * page by transferring that buffer, with no copy and nothing else in it: the value image itself
 * when they do already, as the readers give them, else a value image of a copy of them.
 */
export function withOwnBuffer(shown: ShownValueImage): ShownValueImage {
  const { data } = shown.image;
  if (
    data.buffer instanceof ArrayBuffer &&
    data.byteOffset === 0 &&
    data.byteLength === data.buffer.byteLength
  ) {
    return shown;
  }
  return { ...shown, image: { ...shown.image, data: data.slice() } };
}

/** What the worker makes of a frame that it reads whole (`readFrame`). */
export type FrameReadResult =
  /** A value image, its numbers in a buffer of their own (`withOwnBuffer`). */
  | { readonly kind: "value"; readonly shown: ShownValueImage }
  /** An ordinary image decoded here, which the worker turns into a bitmap. */
  | (Omit<OrdinaryFrameRgba, "kind"> & {
      readonly kind: "rgba";
      readonly fileFormat: FrameFormatClass;
    })
  /** An ordinary image for the browser's own decoder. */
  | { readonly kind: "browser"; readonly fileFormat: FrameFormatClass }
  /** A file that the app cannot show, and why. */
  | {
      readonly kind: "unshowable";
      readonly reason: string;
      readonly fileFormat: FrameFormatClass;
    };

/**
 * Read the whole file of a frame by its bytes (DATA-64), whatever its name and the type of the
 * part that brought it: a `.npy` part comes as `application/octet-stream`. A value image is shown
 * as a still one is (`showValueImage`): its numbers as its file holds them, its statistics ranked
 * here, the pixel values of its view that apply to its type, and the notices of UI-108 when its
 * file holds another type than its view declares, or another size than its row records. A TIFF
 * of an ordinary image is decoded here (`ordinaryFrameRgba`); another ordinary image goes to the
 * browser.
 *
 * @param bytes - The bytes of the file.
 * @param context - The frame: its view, the name of its file, the size that its row records, and
 *   the pixel values that its view declares.
 */
export async function readFrame(
  bytes: Uint8Array,
  context: FrameDecodeContext,
): Promise<FrameReadResult> {
  const fileFormat = frameFileFormatOf(bytes);
  const declared = context.pixelValues ?? null;
  const reading = await readValueImage(bytes, context.fileName, declared?.dtype);
  if (reading.kind === "value") {
    // 0 × 0, or any size that is not two whole numbers above 0, records none (DATA-64).
    const recorded = recordedSizeOf(context.recorded?.width, context.recorded?.height);
    const shown = showValueImage(context.view, context.fileName, reading.image, declared, recorded);
    return { kind: "value", shown: withOwnBuffer(shown) };
  }
  if (reading.kind === "unshowable") {
    return { kind: "unshowable", reason: reading.reason, fileFormat };
  }
  if (fileFormat !== "TIFF") return { kind: "browser", fileFormat };
  const decoded = await ordinaryFrameRgba(bytes, context.fileName);
  if (decoded.kind === "unshowable") {
    return { kind: "unshowable", reason: decoded.reason, fileFormat };
  }
  const { rgba, width, height } = decoded;
  return { kind: "rgba", rgba, width, height, fileFormat };
}

/**
 * What an answer of the worker hands to the page without a copy: the bitmap of an ordinary frame,
 * and the buffer of the numbers of a value frame, which the worker no longer holds once it posts.
 */
export function transferListOf(message: FrameWorkerResponse): Transferable[] {
  if (!message.ok || message.type !== "decodeFrame" || message.missing !== false) return [];
  const { decoded } = message;
  if (decoded.kind === "ordinary") return [decoded.bitmap];
  if (decoded.kind === "value") {
    const { buffer } = decoded.shown.image.data;
    return buffer instanceof ArrayBuffer ? [buffer] : [];
  }
  return [];
}
