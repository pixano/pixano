/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The `.npy` files of value images, read in the browser as the server reads them (`_npy_header`,
 * `decode`, `src/pixano/datasets/value_images.py`).
 *
 * A `.npy` holds a header, the text of a Python dict that gives the type of its numbers, their
 * order and the shape of its array, then its numbers. Its versions 1.0 and 2.0 write the header in
 * Latin-1, its version 3.0 in UTF-8. The numbers are read in either byte order, in C or in
 * Fortran order, of every type of DATA-62. The shape is checked against the bytes that follow the
 * header before anything is read: a file cut short is refused. An axis of length 1 beside the
 * rows and the columns does not count (IO-142): (480, 640, 1) is 480 rows of 640 columns.
 */

import { MACHINE_IS_LITTLE_ENDIAN, readNumbers, rowsFromColumns } from "./pixelBytes";
import {
  bytesOf,
  isPixelType,
  ValueImageError,
  type PixelType,
  type ValueImage,
} from "./valueImage";
import {
  BITS_PER_BYTE,
  HEX_RADIX,
  NPY_FIRST_VERSION,
  NPY_HEADER_LENGTH_OFFSET,
  NPY_LONG_LENGTH_BYTES,
  NPY_MAGIC,
  NPY_MAX_HEADER_LENGTH,
  NPY_SECOND_VERSION,
  NPY_SHORT_LENGTH_BYTES,
  NPY_UTF8_VERSION,
  NPY_VERSION_OFFSET,
} from "./valueImageConstants";
import { checkShownSize } from "./valueImageSize";

// ─── The header, a Python literal ───────────────────────────────────────────────

/** A value of a Python literal, as `ast.literal_eval` reads the header of a `.npy`. */
type PythonValue = string | bigint | boolean | null | PythonSequence | PythonDict;

interface PythonSequence {
  readonly kind: "tuple" | "list";
  readonly items: readonly PythonValue[];
}

interface PythonDict {
  readonly kind: "dict";
  readonly entries: ReadonlyMap<string, PythonValue>;
}

class HeaderSyntaxError extends Error {}

const WHITESPACE = /\s/;
const DIGIT = /[0-9]/;
const NAME_START = /[A-Za-z_]/;
const NAME_PART = /\w/;
const ESCAPES: Readonly<Record<string, string>> = {
  n: "\n",
  t: "\t",
  r: "\r",
  "0": "\0",
  "\\": "\\",
  "'": "'",
  '"': '"',
};
const HEX_ESCAPE_DIGITS: Readonly<Record<string, number>> = { x: 2, u: 4 };
// Python 2 wrote a long integer with an `L` after its digits, which numpy reads past.
const PYTHON_2_LONG = /[lL]/;

/** A reader of the Python literals that numpy writes in the header of a `.npy`. */
class PythonLiteralReader {
  private position = 0;

  constructor(private readonly text: string) {}

  read(): PythonValue {
    const value = this.value();
    this.skipSpace();
    if (this.position < this.text.length) throw new HeaderSyntaxError("text follows the dict");
    return value;
  }

  private skipSpace(): void {
    while (this.position < this.text.length && WHITESPACE.test(this.text[this.position])) {
      this.position++;
    }
  }

  private peek(): string {
    this.skipSpace();
    return this.text[this.position] ?? "";
  }

  private expect(character: string): void {
    if (this.peek() !== character) throw new HeaderSyntaxError(`expected '${character}'`);
    this.position++;
  }

  private value(): PythonValue {
    const next = this.peek();
    if (next === "{") return this.dict();
    if (next === "(") return this.sequence("tuple", ")");
    if (next === "[") return this.sequence("list", "]");
    if (next === "'" || next === '"') return this.string(next);
    if (DIGIT.test(next) || next === "-" || next === "+") return this.integer();
    if (NAME_START.test(next)) return this.name();
    throw new HeaderSyntaxError(next === "" ? "it ends too soon" : `unexpected '${next}'`);
  }

  private dict(): PythonDict {
    this.expect("{");
    const entries = new Map<string, PythonValue>();
    while (this.peek() !== "}") {
      const key = this.value();
      if (typeof key !== "string") throw new HeaderSyntaxError("a key of the dict is not a string");
      this.expect(":");
      entries.set(key, this.value());
      if (this.peek() !== ",") break;
      this.position++;
    }
    this.expect("}");
    return { kind: "dict", entries };
  }

  private sequence(kind: "tuple" | "list", end: string): PythonValue {
    this.position++;
    const items: PythonValue[] = [];
    let trailingComma = false;
    while (this.peek() !== end) {
      items.push(this.value());
      trailingComma = this.peek() === ",";
      if (!trailingComma) break;
      this.position++;
    }
    this.expect(end);
    // `(5)` is the number 5; `(5,)` is a tuple.
    if (kind === "tuple" && items.length === 1 && !trailingComma) return items[0];
    return { kind, items };
  }

  private string(quote: string): string {
    this.position++;
    let result = "";
    while (this.position < this.text.length) {
      const character = this.text[this.position++];
      if (character === quote) return result;
      if (character !== "\\") {
        result += character;
        continue;
      }
      const escaped = this.text[this.position++] ?? "";
      const hexDigits = HEX_ESCAPE_DIGITS[escaped];
      if (hexDigits !== undefined) {
        const code = this.text.slice(this.position, this.position + hexDigits);
        this.position += hexDigits;
        result += String.fromCharCode(Number.parseInt(code, HEX_RADIX));
      } else {
        result += ESCAPES[escaped] ?? `\\${escaped}`;
      }
    }
    throw new HeaderSyntaxError("a string is left open");
  }

  private integer(): bigint {
    const start = this.position;
    if (this.text[this.position] === "-" || this.text[this.position] === "+") this.position++;
    const digitsStart = this.position;
    while (DIGIT.test(this.text[this.position] ?? "")) this.position++;
    if (this.position === digitsStart) throw new HeaderSyntaxError("a sign without digits");
    const digits = this.text.slice(start, this.position);
    if (PYTHON_2_LONG.test(this.text[this.position] ?? "")) this.position++;
    return BigInt(digits);
  }

  private name(): boolean | null {
    const start = this.position;
    while (NAME_PART.test(this.text[this.position] ?? "")) this.position++;
    const name = this.text.slice(start, this.position);
    if (name === "True") return true;
    if (name === "False") return false;
    if (name === "None") return null;
    throw new HeaderSyntaxError(`the name ${name}`);
  }
}

// ─── The type of the numbers ────────────────────────────────────────────────────

// numpy's description of a type: a byte order, a kind and a size in bytes, as `<u2`.
const TYPE_DESCRIPTION = /^([<>|=]?)([A-Za-z])(\d+)$/;
const BIG_ENDIAN_ORDER = ">";
const LITTLE_ENDIAN_ORDER = "<";
// The kinds of numbers of DATA-62, by numpy's letter, and their sizes in bytes.
const PIXEL_KINDS: Readonly<Record<string, string>> = { i: "int", u: "uint", f: "float" };

interface NpyType {
  readonly dtype: PixelType;
  readonly littleEndian: boolean;
}

/**
 * The type that numpy's description gives, of DATA-62, in its byte order; null for a type that
 * numpy reads and an image does not hold. `|` and `=` give the byte order of the machine.
 */
function numberType(description: string): NpyType | null {
  if (isPixelType(description))
    return { dtype: description, littleEndian: MACHINE_IS_LITTLE_ENDIAN };
  const match = TYPE_DESCRIPTION.exec(description);
  if (match === null) return null;
  const [, order, letter, size] = match;
  const kind = PIXEL_KINDS[letter];
  const dtype = kind === undefined ? undefined : `${kind}${Number(size) * BITS_PER_BYTE}`;
  if (!isPixelType(dtype)) return null;
  const littleEndian =
    order === LITTLE_ENDIAN_ORDER || (order !== BIG_ENDIAN_ORDER && MACHINE_IS_LITTLE_ENDIAN);
  return { dtype, littleEndian };
}

// ─── The shape ──────────────────────────────────────────────────────────────────

/** A shape as Python writes a tuple: `(512,)`, `(480, 640)`. */
function pythonTuple(shape: readonly bigint[]): string {
  return `(${shape.join(", ")}${shape.length === 1 ? "," : ""})`;
}

/**
 * The rows and the columns of an array, and the axes that hold them, where an axis of length 1
 * beside them does not count (`_rows_and_columns`, IO-142). The rows come before the columns.
 * When a single axis is longer than 1, it is the columns if it is the last axis, and the rows
 * otherwise. Null for an array that is not one number per pixel in rows and columns.
 */
function rowsAndColumns(shape: readonly bigint[]): { rows: bigint; columns: bigint } | null {
  if (shape.length < 2 || shape.includes(0n)) return null;
  const longAxes = shape.flatMap((length, axis) => (length !== 1n ? [axis] : []));
  if (longAxes.length > 2) return null;
  if (longAxes.length === 2) return { rows: shape[longAxes[0]], columns: shape[longAxes[1]] };
  if (longAxes.length === 0) return { rows: 1n, columns: 1n };
  const axis = longAxes[0];
  return axis === shape.length - 1
    ? { rows: 1n, columns: shape[axis] }
    : { rows: shape[axis], columns: 1n };
}

// ─── The file ───────────────────────────────────────────────────────────────────

/** Whether bytes start as a `.npy` does. */
export function isNpy(bytes: Uint8Array): boolean {
  return NPY_MAGIC.every((byte, index) => bytes[index] === byte);
}

/** A `.npy` that numpy would not read, or would not write: numpy writes one that it reads. */
function unreadable(name: string, why: string): ValueImageError {
  return new ValueImageError(
    `'${name}' cannot be read as an image: ${why}: save it again with numpy`,
  );
}

/** The text of the header of a `.npy`, and where its numbers start. */
function headerOf(bytes: Uint8Array, name: string): { header: string; dataStart: number } {
  const major = bytes[NPY_VERSION_OFFSET];
  const minor = bytes[NPY_VERSION_OFFSET + 1];
  if (major === undefined || minor === undefined) throw unreadable(name, "its header is cut short");
  const known = [NPY_FIRST_VERSION, NPY_SECOND_VERSION, NPY_UTF8_VERSION].includes(major);
  if (!known || minor !== 0)
    throw unreadable(name, `numpy writes no .npy of version ${major}.${minor}`);
  const lengthBytes = major === NPY_FIRST_VERSION ? NPY_SHORT_LENGTH_BYTES : NPY_LONG_LENGTH_BYTES;
  const start = NPY_HEADER_LENGTH_OFFSET + lengthBytes;
  if (bytes.length < start) throw unreadable(name, "its header is cut short");
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  const length =
    lengthBytes === NPY_SHORT_LENGTH_BYTES
      ? view.getUint16(NPY_HEADER_LENGTH_OFFSET, true)
      : view.getUint32(NPY_HEADER_LENGTH_OFFSET, true);
  if (length > bytes.length - start) throw unreadable(name, "its header is cut short");
  if (length > NPY_MAX_HEADER_LENGTH) {
    throw new ValueImageError(
      `'${name}' has a header of ${length} characters, as numpy writes for records, and an ` +
        "image holds one real number per pixel: save it as an array of integers or " +
        "floating-point numbers",
    );
  }
  const headerBytes = bytes.subarray(start, start + length);
  let header: string;
  if (major === NPY_UTF8_VERSION) {
    try {
      header = new TextDecoder("utf-8", { fatal: true }).decode(headerBytes);
    } catch {
      throw unreadable(name, "its header is not UTF-8");
    }
  } else {
    // Latin-1: one character per byte.
    header = Array.from(headerBytes, (byte) => String.fromCharCode(byte)).join("");
  }
  return { header, dataStart: start + length };
}

const EXPECTED_KEYS = ["descr", "fortran_order", "shape"];

/**
 * Decode a `.npy` of one number per pixel (DATA-59, DATA-64), by the type and the shape that its
 * header gives, checked against the bytes that follow it.
 *
 * @param bytes - The bytes of the file.
 * @param name - Its name, which a message names.
 * @returns The value image: its rows are the rows of the array, its columns its columns.
 * @throws ValueImageError for a file whose header does not read, that holds another type of
 *   values or several numbers per pixel, or that is cut short. The message names the file and
 *   says how to save it.
 */
export function decodeNpy(bytes: Uint8Array, name: string): ValueImage {
  if (!isNpy(bytes)) throw unreadable(name, "it does not start as a .npy");
  const { header, dataStart } = headerOf(bytes, name);
  let parsed: PythonValue;
  try {
    parsed = new PythonLiteralReader(header).read();
  } catch (error) {
    if (!(error instanceof HeaderSyntaxError)) throw error;
    throw unreadable(name, `its header does not parse: ${error.message}`);
  }
  if (typeof parsed !== "object" || parsed === null || parsed.kind !== "dict") {
    throw unreadable(name, "its header is not a dictionary");
  }
  const keys = [...parsed.entries.keys()].sort();
  if (keys.join() !== EXPECTED_KEYS.join()) {
    throw unreadable(name, "its header does not contain the correct keys");
  }
  const shapeValue = parsed.entries.get("shape");
  const fortranOrder = parsed.entries.get("fortran_order");
  const description = parsed.entries.get("descr");
  if (
    typeof shapeValue !== "object" ||
    shapeValue === null ||
    shapeValue.kind !== "tuple" ||
    !shapeValue.items.every((length) => typeof length === "bigint")
  ) {
    throw unreadable(name, "its shape is not valid");
  }
  const shape = shapeValue.items;
  if (typeof fortranOrder !== "boolean")
    throw unreadable(name, "fortran_order is not a valid bool");
  if (typeof description !== "string") {
    throw new ValueImageError(
      `'${name}' holds records or sub-arrays, and an image holds one real number per pixel: ` +
        "save it as an array of integers or floating-point numbers",
    );
  }
  const type = numberType(description);
  if (type === null) {
    throw new ValueImageError(
      `'${name}' holds values of type ${description}, and an image holds one real number per ` +
        "pixel: save it as an array of integers or floating-point numbers of 8 to 64 bits",
    );
  }
  if (shape.some((length) => length < 0n)) {
    throw unreadable(
      name,
      `its header gives the shape ${pythonTuple(shape)}, and an axis has no negative length`,
    );
  }
  const size = rowsAndColumns(shape);
  if (size === null) {
    throw new ValueImageError(
      `'${name}' holds an array of shape ${pythonTuple(shape)}, and an image holds one number ` +
        "per pixel, in rows and columns: save it as an array of rows and columns",
    );
  }
  // The numbers must fit in the bytes that follow the header, before any is read.
  const itemBytes = BigInt(bytesOf(type.dtype));
  const needed = shape.reduce((total, length) => total * length, itemBytes);
  const held = BigInt(bytes.length - dataStart);
  if (held < needed) {
    throw new ValueImageError(
      `'${name}' is a .npy cut short: its shape ${pythonTuple(shape)} of ${type.dtype} numbers ` +
        `takes ${needed} bytes, and it holds ${held} after its header: save it again`,
    );
  }
  checkShownSize(size.columns, size.rows, name);
  const rows = Number(size.rows);
  const columns = Number(size.columns);
  const numbers = readNumbers(
    bytes.subarray(dataStart),
    type.dtype,
    type.littleEndian,
    rows * columns,
  );
  // An axis of length 1 changes no position: in Fortran order, the rows run first.
  const data =
    fortranOrder && rows > 1 && columns > 1
      ? rowsFromColumns(numbers, type.dtype, rows, columns)
      : numbers;
  return { format: "NPY", dtype: type.dtype, width: columns, height: rows, data };
}
