/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Which files hold value images, and their numbers (DATA-59, DATA-64, UI-103), decoded in the
 * browser with no DOM, so that a worker can decode them too.
 *
 * A value image holds one number per pixel: a `.npy` always, a PNG or a TIFF of one channel whose
 * numbers are whole numbers of more than 8 bits or floating-point numbers, and a gray PNG or TIFF
 * of 8 bits in a view that declares that type, such as `uint8`. The format comes from the first
 * bytes of the file, not from its name, and the type and the size from the file, whatever the
 * dataset says (DATA-64).
 *
 * Any other image is an ordinary image, which shows its own colors (UI-103): a JPEG, an 8-bit
 * color PNG or TIFF, a 16-bit color one, which shows each channel from 0, black, to 65535, full,
 * and a format that the browser decodes itself. A color image of floating-point numbers, or of
 * whole numbers other than 8 or 16 unsigned bits, and a `.npy` of several numbers per pixel cannot
 * be shown, until an open question decides their colors: the reading says so.
 */

import { decodeNpy, isNpy } from "./npy";
import { decodePng, isPng, readPngHeader, type PngHeader } from "./png";
import { decodeTiff, isTiff, readTiffFile, tiffHeader } from "./tiff";
import { bytesOf, kindOf, ValueImageError, type PixelType, type ValueImage } from "./valueImage";

/** What a file holds, for the workspace. */
export type ValueImageReading =
  /** A value image, with its numbers. */
  | { readonly kind: "value"; readonly image: ValueImage }
  /** An ordinary image, to show as the workspace shows images. */
  | { readonly kind: "ordinary" }
  /** A file that the app cannot show, and why, in a message that names the file. */
  | { readonly kind: "unshowable"; readonly reason: string };

const ORDINARY: ValueImageReading = Object.freeze({ kind: "ordinary" });

/**
 * Whether an image of one channel whose numbers are of type `dtype` is a value image in a view
 * that declares `declaredType` (`ImageHeader.is_value_image`): whole numbers of more than 8 bits,
 * floating-point numbers, or 8-bit numbers of the declared type.
 */
export function isValueImageType(
  dtype: PixelType,
  declaredType: string | null | undefined,
): boolean {
  return bytesOf(dtype) > 1 || kindOf(dtype) === "float" || dtype === declaredType;
}

/**
 * Whether a color image of these numbers is an ordinary image (UI-103): 8 bits, or 16-bit
 * unsigned whole numbers, which show from 0, black, to 65535, full.
 */
function isOrdinaryColorType(dtype: PixelType | null): boolean {
  return dtype === null || bytesOf(dtype) === 1 || dtype === "uint16";
}

/**
 * Whether a PNG holds a value image or an ordinary image, from its header alone (`readPngHeader`),
 * which its first bytes hold: a value image is of one channel, of a type of numbers, and of a value
 * type in its view (`isValueImageType`). The frames of a video take it from the head of a file to
 * leave its ordinary PNGs to the browser's own decoder, unread (UI-103).
 *
 * @param declaredType - The type that the pixel values of its view declare (DATA-62), if any.
 */
export function pngReadingKindOf(
  header: PngHeader,
  declaredType: string | null | undefined,
): "value" | "ordinary" {
  return header.channels === 1 &&
    header.dtype !== null &&
    isValueImageType(header.dtype, declaredType)
    ? "value"
    : "ordinary";
}

async function read(
  bytes: Uint8Array,
  name: string,
  declaredType: string | null | undefined,
): Promise<ValueImageReading> {
  if (isNpy(bytes)) return { kind: "value", image: decodeNpy(bytes, name) };
  if (isPng(bytes)) {
    const header = readPngHeader(bytes, name);
    if (pngReadingKindOf(header, declaredType) === "ordinary") return ORDINARY;
    return { kind: "value", image: await decodePng(bytes, header, name) };
  }
  if (isTiff(bytes)) {
    const file = readTiffFile(bytes, name);
    const header = tiffHeader(file, name);
    if (header.channels !== 1) {
      if (isOrdinaryColorType(header.dtype)) return ORDINARY;
      return {
        kind: "unshowable",
        reason: `'${name}' is an image of ${header.channels} ${header.dtype} numbers per pixel, which the app cannot show`,
      };
    }
    if (header.dtype === null || !isValueImageType(header.dtype, declaredType)) return ORDINARY;
    return { kind: "value", image: await decodeTiff(bytes, file, header, name) };
  }
  return ORDINARY;
}

/**
 * Read the file of an image: say whether it holds a value image, with its numbers, an ordinary
 * image, or what the app cannot show, and why.
 *
 * @param source - The bytes of the file.
 * @param name - Its name, which a message names.
 * @param declaredType - The type that the pixel values of its view declare (DATA-62), if any: a
 *   gray PNG or TIFF of 8 bits is a value image only when its view declares its type.
 */
export async function readValueImage(
  source: ArrayBuffer | Uint8Array,
  name: string,
  declaredType?: string | null,
): Promise<ValueImageReading> {
  const bytes = source instanceof Uint8Array ? source : new Uint8Array(source);
  try {
    return await read(bytes, name, declaredType);
  } catch (error) {
    if (error instanceof ValueImageError) return { kind: "unshowable", reason: error.message };
    // A file whose bytes the readers here do not expect, whatever they are, is refused with its
    // name, never thrown at the workspace, and saved again by a writer of its format.
    const why = error instanceof Error ? error.message : String(error);
    return {
      kind: "unshowable",
      reason: `'${name}' cannot be read as an image: ${why}: save it again`,
    };
  }
}
