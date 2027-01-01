/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Whether a `.npy` or a TIFF file holds an image, judged in the browser from its first bytes, as
 * the import judges it from its header (`read_header`, `src/pixano/datasets/value_images.py`).
 *
 * The import judges a folder of such files on the first of them whose header reads, and leaves out
 * the folder when that file is not an image (IO-143): a broken file says nothing of the others. A
 * `.npy` must hold one real number per pixel, in rows and columns, where an axis of length 1 does
 * not count (IO-142): its header says so, and the size of its file says whether it holds them, so
 * its data is never read. A file of another format counts as an image here: the import reads TIFF
 * tags, and other formats with Pillow, which reads many, and reports a file that it cannot read.
 */

import {
  BITS_PER_BYTE,
  NPY_ANY_LENGTH_KINDS,
  NPY_HEAD_BYTES,
  NPY_HEADER_LENGTH_BYTES,
  NPY_HEADER_LENGTH_OFFSET,
  NPY_MAGIC,
  NPY_MAX_HEADER_LENGTH,
  NPY_OTHER_TYPE_SIZES,
  NPY_RECORDS_VERSION,
  NPY_VERSION_OFFSET,
  PIXEL_FLOAT_SIZES,
  PIXEL_INTEGER_SIZES,
} from "./wizardConstants";

/**
 * What the first bytes of a file say of it, as the import reads its header (`read_header`).
 *
 * - `image`: it holds an image, or the browser leaves it to the import, as a TIFF.
 * - `not_an_image`: it reads well, and is not an image (`NotAnImageError`): the import leaves out
 *   its folder (IO-143).
 * - `broken`: it cannot be read, or it is cut short, or its header gives a negative axis or does
 *   not parse (a plain `ImageFileError`): it says nothing of the files beside it, and the import
 *   refuses it (IO-142).
 *
 * The reason is worded as the import words it.
 */
export type ArrayVerdict =
  { kind: "image" } | { kind: "not_an_image"; reason: string } | { kind: "broken"; reason: string };

const IMAGE: ArrayVerdict = { kind: "image" };

// numpy's description of a type of numbers: a byte order, a kind and a size in bytes, as `<u2`.
const KIND_AND_SIZE = /^[<>|=]?([A-Za-z])(\d+)$/;
// An array of Python objects, which numpy describes as `|O`.
const PYTHON_OBJECTS = /^[<>|=]?O\d*$/;
// Dates and durations, which numpy describes with their unit, as `<M8[ns]`.
const DATES = /^[<>|=]?([Mm])8(\[\w+\])$/;
// The keys of the header of a `.npy`, a Python dict: a type given as a string, else as a record.
const DESCR = /['"]descr['"]\s*:\s*(['"])(.*?)\1/;
const RECORD_DESCR = /['"]descr['"]\s*:\s*[[(]/;
const SHAPE = /['"]shape['"]\s*:\s*\(([^()]*)\)/;
// A length of the shape: a whole number, negative or not, with the `L` that Python 2 wrote after it
// or not. numpy writes no negative length, and loads none; the import refuses one.
const LENGTH = /^-?\d+L?$/;
const PYTHON_2_LONG = /L$/;

// numpy's names of the kinds of numbers, by the letter of their description.
const KIND_NAMES: Readonly<Record<string, string>> = {
  b: "bool",
  i: "int",
  u: "uint",
  f: "float",
  c: "complex",
};
const DATE_NAMES: Readonly<Record<string, string>> = { M: "datetime64", m: "timedelta64" };

/**
 * What the first bytes of a file say of it (`ArrayVerdict`).
 *
 * A file that the browser cannot read is broken: the import reads it again, and reports it.
 *
 * @param file - The file.
 * @param name - Its name, which the reason names.
 * @returns The verdict, with the reason of a file that is not an image, or is broken.
 */
export async function arrayVerdict(file: Blob, name: string): Promise<ArrayVerdict> {
  try {
    return await readVerdict(file, name);
  } catch {
    return broken(`'${name}' cannot be read by the browser`);
  }
}

async function readVerdict(file: Blob, name: string): Promise<ArrayVerdict> {
  const head = await bytesOf(file, 0, NPY_HEAD_BYTES);
  if (!startsWith(head, NPY_MAGIC)) return IMAGE;
  if (head.length < NPY_HEADER_LENGTH_OFFSET) return unreadable(name, "its header is cut short");
  const version = `${head[NPY_VERSION_OFFSET]}.${head[NPY_VERSION_OFFSET + 1]}`;
  if (version === NPY_RECORDS_VERSION) {
    return notAnImage(`'${name}' is a .npy of version ${version}, which holds no array of numbers`);
  }
  const lengthBytes = NPY_HEADER_LENGTH_BYTES[version];
  if (lengthBytes === undefined)
    return unreadable(name, `numpy writes no .npy of version ${version}`);
  const start = NPY_HEADER_LENGTH_OFFSET + lengthBytes;
  if (head.length < start) return unreadable(name, "its header is cut short");
  const view = new DataView(head.buffer, head.byteOffset, head.byteLength);
  const length =
    lengthBytes === NPY_HEADER_LENGTH_BYTES["1.0"]
      ? view.getUint16(NPY_HEADER_LENGTH_OFFSET, true)
      : view.getUint32(NPY_HEADER_LENGTH_OFFSET, true);
  if (length > file.size - start) return unreadable(name, "its header is cut short");
  if (length > NPY_MAX_HEADER_LENGTH) {
    // numpy writes such a header for a record of hundreds of named fields, where an array of
    // numbers needs a hundred characters or so (`_check_npy_header_length`).
    return notAnImage(
      `'${name}' has a header of ${length} characters, as numpy writes for records: an image ` +
        "holds one real number per pixel",
    );
  }
  const header = await bytesOf(file, start, start + length);
  if (header.length < length) return unreadable(name, "its header is cut short");
  // Versions 1.0 and 2.0 write their header in Latin-1: one character per byte. The numbers follow it.
  return npyHeaderVerdict(String.fromCharCode(...header), name, file.size - (start + length));
}

/**
 * What the header of a `.npy` says of it (`_npy_header`), checked in numpy's order: a header that
 * numpy does not read is broken before its type is judged.
 *
 * The type must be an integer or a floating-point number of 8 to 64 bits, and the shape hold rows
 * and columns, where an axis of length 1 does not count, and no axis has a negative length. Its
 * numbers must fit in the bytes that follow the header. A kind and a size that numpy does not
 * know make the file broken. A type that numpy describes otherwise than by its kind and its size,
 * by a name or a code, counts as one that a pixel may hold: the import judges it.
 *
 * @param header - The header: the text of a Python dict.
 * @param name - The name of the file, which the reason names.
 * @param dataBytes - How many bytes of the file follow the header; not compared when omitted.
 * @returns The verdict, with the reason of a file that is not an image, or is broken.
 */
export function npyHeaderVerdict(header: string, name: string, dataBytes?: number): ArrayVerdict {
  const descr = DESCR.exec(header);
  if (descr === null && !RECORD_DESCR.test(header)) {
    return unreadable(name, "its header does not give the type of its numbers");
  }
  // numpy reads the shape before the type.
  const lengths = SHAPE.exec(header)?.[1]
    .split(",")
    .map((length) => length.trim())
    .filter(Boolean);
  if (lengths === undefined || !lengths.every((length) => LENGTH.test(length))) {
    return unreadable(name, "its header does not give the shape of its array");
  }
  if (descr === null) {
    return notAnImage(
      `'${name}' holds records or sub-arrays, and an image holds one real number per pixel`,
    );
  }
  const type = descr[2];
  if (PYTHON_OBJECTS.test(type)) {
    return notAnImage(`'${name}' holds Python objects, which are never loaded`);
  }
  const kind = typeKind(type);
  if (kind === "unknown") {
    return unreadable(name, `its header gives the type ${type}, which numpy does not know`);
  }
  if (kind === "other") {
    return notAnImage(
      `'${name}' holds values of type ${typeName(type)}, and an image holds one real number per ` +
        "pixel: an integer or a floating-point number of 8 to 64 bits",
    );
  }
  const digits = lengths.map((length) => length.replace(PYTHON_2_LONG, ""));
  const shape = pythonTuple(digits);
  if (digits.some((length) => Number(length) < 0)) {
    return unreadable(
      name,
      `its header gives the shape ${shape}, and an axis has no negative length`,
    );
  }
  if (!holdsRowsAndColumns(digits.map(Number))) {
    return notAnImage(
      `'${name}' holds an array of shape ${shape}, and an image holds one number per pixel, in ` +
        "rows and columns",
    );
  }
  const itemBytes = KIND_AND_SIZE.exec(type)?.[2];
  if (dataBytes === undefined || itemBytes === undefined) return IMAGE;
  // Counted in whole numbers of any size, as Python counts them: a number of JavaScript counts
  // exactly no more than 2^53 bytes.
  const needed = digits.reduce((bytes, length) => bytes * BigInt(length), BigInt(itemBytes));
  if (BigInt(dataBytes) >= needed) return IMAGE;
  return broken(
    `'${name}' is a .npy cut short: its shape ${shape} of ${typeName(type)} numbers takes ` +
      `${needed} bytes, and it holds ${dataBytes} after its header`,
  );
}

/**
 * What numpy makes of a type (`descr_to_dtype`): one that a pixel may hold, another one that it
 * knows, a kind and a size that it does not know, or a type described otherwise than by its kind
 * and its size, by a name or a code, which counts as one that a pixel may hold.
 */
function typeKind(type: string): "pixel" | "other" | "unknown" {
  if (DATES.test(type)) return "other";
  const match = KIND_AND_SIZE.exec(type);
  if (match === null) return "pixel";
  const [, kind, size] = match;
  if (kind === "i" || kind === "u") return PIXEL_INTEGER_SIZES.includes(size) ? "pixel" : "unknown";
  if (kind === "f" && PIXEL_FLOAT_SIZES.includes(size)) return "pixel";
  if (NPY_ANY_LENGTH_KINDS.includes(kind)) return "other";
  return NPY_OTHER_TYPE_SIZES[kind]?.includes(size) ? "other" : "unknown";
}

/** numpy's name of a type, as `complex64` for `<c8`, or its description when it has none. */
function typeName(type: string): string {
  const date = DATES.exec(type);
  if (date !== null) return `${DATE_NAMES[date[1]]}${date[2]}`;
  const match = KIND_AND_SIZE.exec(type);
  const kind = match === null ? undefined : KIND_NAMES[match[1]];
  if (kind === undefined) return type;
  return kind === "bool" ? kind : `${kind}${Number(match[2]) * BITS_PER_BYTE}`;
}

/**
 * Whether a shape holds rows and columns, where an axis of length 1 does not count
 * (`_rows_and_columns`): at least two axes, none empty, and at most two longer than 1.
 */
function holdsRowsAndColumns(shape: readonly number[]): boolean {
  if (shape.length < 2 || shape.includes(0)) return false;
  return shape.filter((length) => length !== 1).length <= 2;
}

/** A shape as Python writes a tuple: `(512,)`, `(480, 640)`. */
function pythonTuple(lengths: readonly string[]): string {
  return `(${lengths.join(", ")}${lengths.length === 1 ? "," : ""})`;
}

function notAnImage(reason: string): ArrayVerdict {
  return { kind: "not_an_image", reason };
}

function broken(reason: string): ArrayVerdict {
  return { kind: "broken", reason };
}

/** A broken file, with the reason that the import gives of a file that it cannot read. */
function unreadable(name: string, why: string): ArrayVerdict {
  return broken(`'${name}' cannot be read as an image: ${why}`);
}

async function bytesOf(file: Blob, start: number, end: number): Promise<Uint8Array> {
  return new Uint8Array(await file.slice(start, end).arrayBuffer());
}

function startsWith(bytes: Uint8Array, signature: readonly number[]): boolean {
  return (
    bytes.length >= signature.length && signature.every((byte, index) => bytes[index] === byte)
  );
}
