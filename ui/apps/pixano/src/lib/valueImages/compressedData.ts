/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The compressed data of a strip, a tile or an image, decoded into exactly the bytes that it must
 * give. The caller checks that the data can give them (`checkExpansion`) before it allocates them.
 * The data is a strip or a tile of a TIFF, or the IDAT chunks of a PNG joined, and every reader of
 * value images, the server and the model server included, checks it in the same way, whatever
 * the library under it does: as zlib reads a whole stream given to it in one call. A decoder
 * writes the bytes, stops once they are full and leaves the data after them. Data that gives
 * fewer bytes, or that breaks before the last of them, is refused, with a message that names the
 * file and the part, and says to save it again. Past the bytes, a zlib stream is read on only
 * through what gives no byte more, the end of its Deflate data and then its Adler-32, which is
 * refused when it is not that of the bytes, wherever its 4 bytes lie. A stream that ends before
 * its Adler-32 or inside it, that holds bytes after a right one, or whose data gives more bytes
 * than it must, gives its bytes. Deflate data that breaks right after the bytes, where zlib
 * refuses it, gives them too, because the runtime cannot tell it from data that stops there
 * (`deflateEnd`).
 *
 * Data that the file cuts, a last IDAT chunk of a PNG or a strip or a tile of a TIFF that runs past
 * the end of the file, is the bytes that the file holds of it: it gives its bytes when these give
 * them, and is refused as a file cut short when they do not.
 *
 * Deflate goes through the browser's own `DecompressionStream`, which node and the workers have
 * too, in pieces, so that data that inflates far past what it must give is stopped early.
 */

import { ValueImageError } from "./valueImage";
import {
  ADLER32_BYTES,
  ADLER32_MODULUS,
  ADLER32_RUN_BYTES,
  BITS_PER_BYTE,
  BYTE_MASK,
  DEFLATE_PIECE_BYTES,
  DEFLATE_REFINED_PIECE_BYTES,
  ZLIB_DEFLATE_METHOD,
  ZLIB_HEADER_BYTES,
  ZLIB_HEADER_CHECK,
  ZLIB_MAX_WINDOW_INFO,
  ZLIB_METHOD_MASK,
  ZLIB_PRESET_DICTIONARY,
  ZLIB_WINDOW_SHIFT,
} from "./valueImageConstants";

/** Where compressed data lies, as a message says it. */
export interface CompressedPart {
  /** The name of the file. */
  readonly name: string;
  /** Its format, such as `TIFF` or `PNG`. */
  readonly format: string;
  /** The part of the file that the data is, such as `LZW strip at byte 8` or `image data`. */
  readonly part: string;
  /**
   * When the file ends inside the data, what the part says that it holds and what the file holds
   * of it, such as `1035 bytes of image data at 41, and it holds 35`: data that then gives fewer
   * bytes than it must is refused as a file cut short, however its last bytes end.
   */
  readonly cut?: string | null;
}

/** Decode compressed data into exactly the bytes of `output`, or refuse it. */
export type Decoder = (
  input: Uint8Array,
  output: Uint8Array,
  where: CompressedPart,
) => void | Promise<void>;

/**
 * Data that cannot give the bytes that it must give, and why. A file that ends inside the data
 * says so instead: the bytes that it holds give too few, whatever they hold. A writer of the
 * format writes the file whole again.
 */
function cutShortBecause(where: CompressedPart, why: string): ValueImageError {
  return new ValueImageError(
    `'${where.name}' is a ${where.format} cut short: ${where.cut ?? why}: save it again`,
  );
}

/** Data that ends before it gives the bytes that it must give. */
export function cutShort(where: CompressedPart, given: number, expected: number): ValueImageError {
  return cutShortBecause(
    where,
    `its ${where.part} gives ${given} bytes, where it must give ${expected}`,
  );
}

/**
 * Data that its compression does not decode, and what to do: by default, save the file again, as
 * a writer of its format writes data that decodes.
 */
export function undecodable(
  where: CompressedPart,
  why: string,
  advice = "save it again",
): ValueImageError {
  return new ValueImageError(
    `'${where.name}' is a ${where.format} whose ${where.part} cannot be decoded: ${why}: ${advice}`,
  );
}

/**
 * Refuse compressed data that cannot give the bytes that it must, before they are allocated: one
 * byte of it gives `maxExpansion` bytes at most.
 *
 * @throws ValueImageError for data cut short, naming the file and saying to save it again.
 */
export function checkExpansion(
  where: CompressedPart,
  held: number,
  expected: number,
  maxExpansion: number,
): void {
  if (expected > held * maxExpansion) {
    throw cutShortBecause(
      where,
      `its ${where.part} holds ${held} bytes, which cannot give the ${expected} bytes that it ` +
        "must give",
    );
  }
}

/** What an error says: its message, or that of its cause, where node puts the error of zlib. */
function reasonOf(error: unknown): string {
  if (typeof error === "string") return error;
  if (!(error instanceof Error)) return "an error that says nothing";
  if (error.message) return error.message;
  if (error.cause instanceof Error && error.cause.message) return error.cause.message;
  return error.name;
}

/** How the browser's decompression of Deflate data ended. */
interface Inflated {
  /** The bytes that it gave, those of `output` at most. */
  readonly given: number;
  /** Whether it gave a byte past those of `output`: its Deflate data then goes on after them. */
  readonly more: boolean;
  /**
   * The piece of data at which the runtime broke the stream, by its index; the last one when it
   * broke it at its end. Null when the stream ended, or gave a byte past `output`.
   */
  readonly brokenAt: number | null;
  /**
   * Whether the runtime broke the stream at a piece of its data, as a browser breaks it at bytes
   * after the end of Deflate data, rather than at the end of the data, where it breaks data that
   * does not end.
   */
  readonly brokenInData: boolean;
  /** What the runtime said of it. */
  readonly reason: string;
}

/** The ends of the pieces of `size` bytes from `start` to `end`: one piece at least. */
function pieceEnds(start: number, end: number, size: number): number[] {
  const ends: number[] = [];
  for (let at = start + size; at < end; at += size) ends.push(at);
  ends.push(end);
  return ends;
}

/** Whether a stream gives nothing more: it ends at its next read, or breaks there. */
async function endsAtNextRead(reader: ReadableStreamDefaultReader<Uint8Array>): Promise<boolean> {
  try {
    return (await reader.read()).done;
  } catch {
    return true;
  }
}

/**
 * Hand Deflate data to the browser's decompression from `start`, one piece at a time, each piece
 * ending where `ends` says, and read what it gives into `output` until `output` is full, then until
 * the stream ends, breaks or gives a byte more.
 */
async function inflatePieces(
  format: CompressionFormat,
  input: Uint8Array,
  start: number,
  ends: readonly number[],
  output: Uint8Array,
): Promise<Inflated> {
  const stream = new DecompressionStream(format);
  const writer = stream.writable.getWriter();
  const reader = stream.readable.getReader();
  // The pieces handed to the stream, and those that it took. A browser's stream takes each one
  // once the bytes of the one before are read, and refuses the one where it breaks. Once it took
  // them all, the writer closes it: a break then comes at the end of the data.
  let handed = 0;
  let taken = 0;
  let closing = false;
  const writing = (async () => {
    let from = start;
    for (const end of ends) {
      handed++;
      await writer.write(input.subarray(from, end));
      from = end;
      taken++;
    }
    closing = true;
    await writer.close();
  })();
  // A broken stream fails the writer and the reader alike: the reader says why.
  writing.catch(() => undefined);
  let given = 0;
  let more = false;
  try {
    while (given < output.length) {
      const { done, value } = await reader.read();
      if (done) return { given, more, brokenAt: null, brokenInData: false, reason: "" };
      // Past the bytes of `output`, the data is not kept: no reader keeps it.
      const kept = Math.min(value.length, output.length - given);
      output.set(value.subarray(0, kept), given);
      given += kept;
      more = kept < value.length;
    }
    // `output` is full. Whether the data gives a byte more says whether an Adler-32 is read after
    // its bytes (`checkAdler32`): the stream reads on, through the pieces left, until it ends,
    // breaks or gives a byte more.
    while (!more) {
      const { done, value } = await reader.read();
      if (done) return { given, more, brokenAt: null, brokenInData: false, reason: "" };
      more = value.length > 0;
    }
  } catch (error) {
    return {
      given,
      more,
      brokenAt: Math.min(taken, ends.length - 1),
      brokenInData: !closing,
      reason: reasonOf(error),
    };
  }
  // The data gives more bytes than `output` holds. A stream that holds the last piece mostly ends
  // at its next read, or breaks at the data after the bytes of `output`: either costs less than
  // cancelling it, which takes some 20 µs in Chrome, for each strip of a TIFF of thousands of them.
  // A stream that gives more bytes is cancelled, and so is one while pieces are left, so that it
  // inflates none of them.
  if (handed === ends.length && (await endsAtNextRead(reader))) {
    return { given, more, brokenAt: null, brokenInData: false, reason: "" };
  }
  await reader.cancel().catch(() => undefined);
  return { given, more, brokenAt: null, brokenInData: false, reason: "" };
}

/**
 * Whether Deflate data starts with a zlib header that raw Deflate may skip (RFC 1950): the method
 * Deflate, a window that raw Deflate holds, its check, and no preset dictionary after it.
 */
function hasPlainZlibHeader(input: Uint8Array): boolean {
  if (input.length < ZLIB_HEADER_BYTES) return false;
  const [method, flags] = input;
  return (
    (method & ZLIB_METHOD_MASK) === ZLIB_DEFLATE_METHOD &&
    method >> ZLIB_WINDOW_SHIFT <= ZLIB_MAX_WINDOW_INFO &&
    ((method << BITS_PER_BYTE) | flags) % ZLIB_HEADER_CHECK === 0 &&
    (flags & ZLIB_PRESET_DICTIONARY) === 0
  );
}

/**
 * The ends of the pieces of data from `start`, with the one at which the stream broke cut into
 * pieces of `size` bytes.
 */
function refinedPieceEnds(
  ends: readonly number[],
  brokenAt: number,
  size: number,
  start: number,
): number[] {
  const from = brokenAt === 0 ? start : ends[brokenAt - 1];
  return [
    ...ends.slice(0, brokenAt),
    ...pieceEnds(from, ends[brokenAt], size),
    ...ends.slice(brokenAt + 1),
  ];
}

/**
 * Inflate Deflate data again after the runtime broke it before it gave the bytes of `output`, and
 * keep the bytes that it gives before it breaks.
 *
 * A runtime breaks the stream at bytes after the end of the data, at an Adler-32 that is wrong, or
 * at the end of data that never ends, where the Adler-32 is missing, and it drops the bytes that
 * the piece where it breaks gives. A reader stops once it has its bytes: past them, it reads only
 * the end of the Deflate data and the Adler-32 after it, which `checkAdler32` checks. So the data
 * after the zlib header is inflated again as raw Deflate, which checks no Adler-32, with the piece
 * where it broke handed over in smaller and smaller pieces, down to one byte: a browser's stream
 * takes each piece once the bytes of the one before are read, so that the bytes of the data
 * before the byte where it breaks are all read.
 */
async function inflateRefined(
  input: Uint8Array,
  output: Uint8Array,
  ends: readonly number[],
  broken: Inflated,
): Promise<Inflated> {
  let pieces = ends;
  let inflated = broken;
  for (const size of DEFLATE_REFINED_PIECE_BYTES) {
    if (inflated.brokenAt === null || inflated.given === output.length) break;
    pieces = refinedPieceEnds(pieces, inflated.brokenAt, size, ZLIB_HEADER_BYTES);
    inflated = await inflatePieces("deflate-raw", input, ZLIB_HEADER_BYTES, pieces, output);
  }
  // Each run writes the same first bytes. Raw Deflate says nothing of the zlib stream: the first
  // run says why it broke.
  return { ...inflated, given: Math.max(inflated.given, broken.given), reason: broken.reason };
}

/**
 * The Adler-32 of bytes (RFC 1950), as a zlib stream ends with it: its 4 bytes, most significant
 * first.
 */
function adler32Of(bytes: Uint8Array): Uint8Array {
  let low = 1;
  let high = 0;
  for (let start = 0; start < bytes.length; start += ADLER32_RUN_BYTES) {
    const end = Math.min(start + ADLER32_RUN_BYTES, bytes.length);
    for (let at = start; at < end; at++) {
      low += bytes[at];
      high += low;
    }
    low %= ADLER32_MODULUS;
    high %= ADLER32_MODULUS;
  }
  return Uint8Array.of(
    high >> BITS_PER_BYTE,
    high & BYTE_MASK,
    low >> BITS_PER_BYTE,
    low & BYTE_MASK,
  );
}

/** Whether `input` holds the bytes of `word` from `at`. */
function holdsAt(input: Uint8Array, at: number, word: Uint8Array): boolean {
  return word.every((byte, index) => input[at + index] === byte);
}

/** The first place of `word` in the data of a zlib stream, after its header, or null. */
function firstPlaceOf(word: Uint8Array, input: Uint8Array): number | null {
  for (let at = ZLIB_HEADER_BYTES + 1; at + word.length <= input.length; at++) {
    if (input[at] === word[0] && holdsAt(input, at, word)) return at;
  }
  return null;
}

/**
 * How Deflate data handed to the runtime up to a byte ends there: it ends; the runtime breaks it
 * at a piece, as a browser breaks bytes after the end of the data, and data that is broken; it is
 * short, and the runtime breaks it at its end; or it gives a byte past those of `output`.
 */
type DataEnd = "ends" | "breaks" | "short" | "more";

/**
 * Where the Deflate data after the zlib header ends, when it gives the bytes of `output` and no
 * more, and 4 bytes follow it, those of an Adler-32; null when they do not all follow it, or when
 * the data does not end, but breaks.
 *
 * Handed to the runtime as raw Deflate, which reads no Adler-32, up to the byte where it ends or a
 * byte after it, the data ends, or the runtime breaks it at a piece: a browser breaks the bytes
 * after its end, node leaves them. Up to a byte before it, the data is short. So the bytes where
 * it ends or breaks lie past its end, and it ends at the first of them.
 */
async function deflateEnd(input: Uint8Array, output: Uint8Array): Promise<number | null> {
  const endAt = async (end: number): Promise<DataEnd> => {
    const pieces = pieceEnds(ZLIB_HEADER_BYTES, end, DEFLATE_PIECE_BYTES);
    const inflated = await inflatePieces("deflate-raw", input, ZLIB_HEADER_BYTES, pieces, output);
    if (inflated.more) return "more";
    if (inflated.brokenAt === null) return "ends";
    return inflated.brokenInData ? "breaks" : "short";
  };
  const last = input.length - ADLER32_BYTES;
  if (last <= ZLIB_HEADER_BYTES) return null;
  let high = last;
  let atHigh = await endAt(high);
  if (atHigh === "short" || atHigh === "more") return null;
  // The data mostly ends at `last`, before an Adler-32 that is wrong, or a few bytes before it.
  // Steps that double back from `last` find a byte where it is short, as raw Deflate of no byte
  // is, and halving between the two finds where it ends: a few runs for a few bytes after it,
  // rather than some 20 for a strip of a megabyte.
  let low = ZLIB_HEADER_BYTES;
  for (let step = 1; high - step > low; step *= 2) {
    const atStep = await endAt(high - step);
    if (atStep === "more") return null;
    if (atStep === "short") {
      low = high - step;
      break;
    }
    high -= step;
    atHigh = atStep;
  }
  while (high - low > 1) {
    const middle = Math.floor((low + high) / 2);
    const atMiddle = await endAt(middle);
    if (atMiddle === "more") return null;
    if (atMiddle === "short") {
      low = middle;
    } else {
      high = middle;
      atHigh = atMiddle;
    }
  }
  // Data that breaks right after the bytes of `output`, rather than ends, is not refused, though
  // zlib refuses it, and so do the servers: the runtime cannot tell it from data that stops there,
  // which every reader takes. Node's stream says both once it took every piece, at its end; a
  // browser's breaks at the piece that holds the break, and a refusal there alone would make the
  // runtimes differ.
  return atHigh === "ends" ? high : null;
}

/**
 * Refuse a zlib stream whose Deflate data gave the bytes of `output`, those and no more, and whose
 * Adler-32, the 4 bytes after the end of this data, is not theirs. Given the whole stream in one
 * call, zlib reads on once it gave the bytes, as long as it gives none, and reads the Adler-32
 * where the data ends: every reader of value images refuses a wrong one there, wherever these
 * bytes lie in the file, in the IDAT chunk of a PNG that gave the last byte or in a later one,
 * where Pillow does not read them; and takes the bytes after a right one, and a stream whose 4
 * bytes do not all follow the data. The caller calls it when the runtime broke the stream after
 * these bytes, past a zlib header that raw Deflate may skip.
 *
 * @throws ValueImageError for a stream whose Adler-32 is wrong, naming the file and the part.
 */
async function checkAdler32(
  input: Uint8Array,
  output: Uint8Array,
  where: CompressedPart,
): Promise<void> {
  const adler32 = adler32Of(output);
  // Bytes after a right Adler-32, mostly: the data ends at the first place of its 4 bytes when
  // the zlib stream that ends with them is whole. One run tells, where finding the end of the
  // data takes some; it is tried at that one place only, so that bytes after the data that hold
  // the 4 bytes again and again do not run it again and again.
  const at = firstPlaceOf(adler32, input);
  if (at !== null) {
    const pieces = pieceEnds(0, at + ADLER32_BYTES, DEFLATE_PIECE_BYTES);
    const inflated = await inflatePieces("deflate", input, 0, pieces, output);
    if (inflated.brokenAt === null && !inflated.more && inflated.given === output.length) return;
  }
  const end = await deflateEnd(input, output);
  if (end === null || holdsAt(input, end, adler32)) return;
  throw undecodable(
    where,
    "its Adler-32 checksum does not match the bytes that it gives, so the file is damaged",
  );
}

/**
 * Inflate zlib data (Deflate) into exactly the bytes of `output`, and leave the data after them.
 *
 * @throws ValueImageError for data that gives fewer bytes than `output` holds, cut short or
 *   broken, or whose Adler-32, after the Deflate data that gave them, is not theirs, naming the
 *   file and saying to save it again.
 */
export async function inflate(
  input: Uint8Array,
  output: Uint8Array,
  where: CompressedPart,
): Promise<void> {
  const ends = pieceEnds(0, input.length, DEFLATE_PIECE_BYTES);
  const first = await inflatePieces("deflate", input, 0, ends, output);
  let inflated = first;
  if (first.brokenAt !== null && first.given < output.length && hasPlainZlibHeader(input)) {
    inflated = await inflateRefined(input, output, ends, first);
  }
  if (inflated.given < output.length) {
    // A file that ends inside the data is cut short (`cutShort`): the data that it holds gives too
    // few bytes, whether the runtime says that it ends, stops or breaks.
    if (where.cut || inflated.brokenAt === null) {
      throw cutShort(where, inflated.given, output.length);
    }
    throw undecodable(
      where,
      `it breaks after ${inflated.given} of its ${output.length} bytes (${inflated.reason})`,
    );
  }
  // The runtime broke the zlib stream after the data that gave these bytes and no more: at an
  // Adler-32 that is wrong, at bytes after a right one, or at the end of data whose Adler-32 is
  // missing or cut, which every reader takes.
  if (first.brokenAt !== null && !inflated.more && hasPlainZlibHeader(input)) {
    await checkAdler32(input, output, where);
  }
}
