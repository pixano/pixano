/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { constants, deflateRawSync, deflateSync, inflateRawSync, inflateSync } from "node:zlib";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { inflate, type CompressedPart } from "../compressedData";
import { ValueImageError } from "../valueImage";
import { DEFLATE_PIECE_BYTES } from "../valueImageConstants";

const WHERE: CompressedPart = { name: "z.tif", format: "TIFF", part: "Deflate strip at byte 8" };

/** The bytes of a zlib stream before its Deflate data, and those of a stored block before its own. */
const ZLIB_HEADER = [0x78, 0x01];
const STORED_HEADER_BYTES = 5;
const ADLER_BYTES = 4;
const ADLER_MODULUS = 65521;

/** `length` bytes that Deflate cannot shrink, the same at each run. */
function noise(length: number): Uint8Array {
  const bytes = new Uint8Array(length);
  let state = 1;
  for (let index = 0; index < length; index++) {
    state = (Math.imul(state, 1103515245) + 12345) >>> 0;
    bytes[index] = state >>> 24;
  }
  return bytes;
}

function joined(first: Uint8Array, second: ArrayLike<number>): Uint8Array {
  const bytes = new Uint8Array(first.length + second.length);
  bytes.set(first);
  bytes.set(second, first.length);
  return bytes;
}

/** The Adler-32 of bytes (RFC 1950), its high byte first. */
function adler32Of(bytes: Uint8Array): number[] {
  let low = 1;
  let high = 0;
  for (const byte of bytes) {
    low = (low + byte) % ADLER_MODULUS;
    high = (high + low) % ADLER_MODULUS;
  }
  return [high >> 8, high & 0xff, low >> 8, low & 0xff];
}

/**
 * A zlib stream that holds `data` as it is, in one stored block, so that its Deflate data ends at
 * the byte `2 + 5 + data.length`, before its Adler-32.
 */
function storedZlibOf(data: Uint8Array): Uint8Array {
  const length = data.length;
  const block = [1, length & 0xff, length >> 8, ~length & 0xff, (~length >> 8) & 0xff];
  return joined(joined(Uint8Array.from([...ZLIB_HEADER, ...block]), data), adler32Of(data));
}

/**
 * The start of a zlib stream that holds `data` as it is, in a stored block that is not its last,
 * and `after` after it: Deflate data that goes on after the bytes of `data`.
 */
function storedNotLastOf(data: Uint8Array, after: ArrayLike<number>): Uint8Array {
  const length = data.length;
  const block = [0, length & 0xff, length >> 8, ~length & 0xff, (~length >> 8) & 0xff];
  return joined(joined(Uint8Array.from([...ZLIB_HEADER, ...block]), data), after);
}

/** The header of a last Deflate block of type 3, which Deflate does not have: its data breaks. */
const BROKEN_BLOCK = [0x07];

/**
 * A copy of a zlib stream whose Adler-32 has its byte `byte` wrong, the first of its 4 bytes being
 * 0. A copy: the `slice` of the Buffer that node's zlib gives shares its bytes.
 */
function withWrongAdler(stream: Uint8Array, byte: number): Uint8Array {
  const wrong = new Uint8Array(stream);
  wrong[wrong.length - ADLER_BYTES + byte] ^= 1;
  return wrong;
}

/** A copy of the 4 bytes of the Adler-32 of a zlib stream, or of `withWrongAdler(stream, 0)`. */
const adlerOf = (stream: Uint8Array) => new Uint8Array(stream.subarray(-ADLER_BYTES));
const wrongAdlerOf = (stream: Uint8Array) => adlerOf(withWrongAdler(stream, 0));

/** How a zlib stream ends, after its Deflate data, that libtiff decodes. */
const ENDINGS = {
  "with bytes after it": (stream: Uint8Array) => joined(stream, [0, 0, 7]),
  "without its Adler-32": (stream: Uint8Array) => stream.slice(0, -ADLER_BYTES),
  "with 3 bytes of a wrong Adler-32": (stream: Uint8Array) =>
    withWrongAdler(stream, 0).slice(0, -1),
  "with its Adler-32, then a wrong one": (stream: Uint8Array) =>
    joined(stream, wrongAdlerOf(stream)),
};

/** How a zlib stream ends, after its Deflate data, that libtiff refuses. */
const WRONG_ENDINGS = {
  "a wrong Adler-32": (stream: Uint8Array) => withWrongAdler(stream, ADLER_BYTES - 1),
  "a wrong Adler-32 with bytes after it": (stream: Uint8Array) =>
    joined(withWrongAdler(stream, 0), [0, 0, 7]),
  "a wrong Adler-32 with the right one after it": (stream: Uint8Array) =>
    joined(withWrongAdler(stream, 0), adlerOf(stream)),
};

const WRONG_ADLER =
  "'z.tif' is a TIFF whose Deflate strip at byte 8 cannot be decoded: its Adler-32 checksum " +
  "does not match the bytes that it gives, so the file is damaged: save it again";

/**
 * 70, and the sizes of the data of stored zlib streams whose Deflate data ends a byte before the
 * end of a piece, at its end, and a byte after it.
 */
function storedSizes(): number[] {
  const ends = [-1, 0, 1].map((step) => DEFLATE_PIECE_BYTES + step);
  return [70, ...ends.map((end) => end - ZLIB_HEADER.length - STORED_HEADER_BYTES)];
}

/** The shortest start of a zlib stream that gives its first `bytes` bytes. */
function cutAfter(stream: Uint8Array, bytes: number): Uint8Array {
  let shortest = ZLIB_HEADER.length;
  let longest = stream.length;
  while (shortest < longest) {
    const middle = Math.floor((shortest + longest) / 2);
    const start = inflateSync(stream.subarray(0, middle), { finishFlush: constants.Z_SYNC_FLUSH });
    if (start.length < bytes) shortest = middle + 1;
    else longest = middle;
  }
  return stream.subarray(0, shortest);
}

async function inflated(
  stream: Uint8Array,
  bytes: number,
  where: CompressedPart = WHERE,
): Promise<Uint8Array> {
  const output = new Uint8Array(bytes);
  await inflate(stream, output, where);
  return output;
}

async function refusal(
  stream: Uint8Array,
  bytes: number,
  where: CompressedPart = WHERE,
): Promise<string> {
  try {
    await inflated(stream, bytes, where);
  } catch (error) {
    expect(error).toBeInstanceOf(ValueImageError);
    return (error as Error).message;
  }
  throw new Error("the data was decoded");
}

/** What node's zlib gives back with `info`. */
interface ZlibResult {
  readonly buffer: Uint8Array;
  readonly engine: { readonly bytesWritten: number };
}

/**
 * A `DecompressionStream` that breaks the stream where the browsers break it: at bytes after the
 * end of the data, at an Adler-32 that is wrong, at the end of data that never ends. It drops what
 * the piece where it breaks gives, as Safari drops it, the most that a browser drops. As theirs, it
 * is a `TransformStream`, whose readable side holds nothing: it takes a piece once the bytes of the
 * one before are read.
 */
class BrowserDecompressionStream extends TransformStream<Uint8Array, Uint8Array> {
  /** The pieces that the streams of this class took since it was set to 0. */
  static taken = 0;

  constructor(format: CompressionFormat) {
    const decode = format === "deflate-raw" ? inflateRawSync : inflateSync;
    let held: Uint8Array = new Uint8Array(0);
    let given = 0;
    super({
      transform(piece, controller) {
        BrowserDecompressionStream.taken++;
        held = joined(held, piece);
        // What the data held so far gives, and how much of it zlib read: less than all of it once
        // the data ended.
        const { buffer, engine } = decode(held, {
          finishFlush: constants.Z_SYNC_FLUSH,
          info: true,
        }) as unknown as ZlibResult;
        if (engine.bytesWritten < held.length) {
          throw new TypeError("Junk found after end of compressed data.");
        }
        controller.enqueue(buffer.slice(given));
        given = buffer.length;
      },
      flush() {
        // Throws when the data does not end.
        decode(held);
      },
    });
  }
}

describe.each([
  ["node's decompression", null],
  ["a decompression that breaks the stream as the browsers do", BrowserDecompressionStream],
] as const)("inflate, through %s", (_, decompression) => {
  beforeEach(() => {
    if (decompression) vi.stubGlobal("DecompressionStream", decompression);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("gives the bytes that it must give, and leaves the data after them, as libtiff does", async () => {
    const data = noise(3 * DEFLATE_PIECE_BYTES + 100);
    const stream = deflateSync(data);
    for (const bytes of [70, DEFLATE_PIECE_BYTES, data.length - 1, data.length]) {
      expect(await inflated(stream, bytes)).toEqual(data.subarray(0, bytes));
    }
  });

  it.each(Object.entries(ENDINGS))(
    "gives every byte of a zlib stream %s, wherever its Deflate data ends, as libtiff does",
    async (_, ending) => {
      for (const size of storedSizes()) {
        const data = noise(size);
        expect(await inflated(ending(storedZlibOf(data)), size)).toEqual(data);
        expect(await inflated(ending(deflateSync(data)), size)).toEqual(data);
      }
      const large = noise(3 * DEFLATE_PIECE_BYTES + 100);
      expect(await inflated(ending(deflateSync(large)), large.length)).toEqual(large);
    },
  );

  it.each(Object.entries(WRONG_ENDINGS))(
    "is refused when %s comes right after the data that gave its bytes, wherever this data ends, as libtiff refuses it",
    async (_, ending) => {
      // Given the whole stream in one call, as libtiff gives it a strip, zlib reads the Adler-32
      // once it gave the bytes, and every reader of value images reads it so, wherever the data
      // that gave them ends: in the piece that gave the last of them or in the next one.
      for (const size of storedSizes()) {
        const data = noise(size);
        expect(await refusal(ending(storedZlibOf(data)), size)).toBe(WRONG_ADLER);
        expect(await refusal(ending(deflateSync(data)), size)).toBe(WRONG_ADLER);
      }
      const large = noise(3 * DEFLATE_PIECE_BYTES + 100);
      expect(await refusal(ending(deflateSync(large)), large.length)).toBe(WRONG_ADLER);
    },
  );

  it("is refused in a few runs when bytes after a wrong Adler-32 hold the right one again and again", async () => {
    const Decompression = globalThis.DecompressionStream;
    let runs = 0;
    vi.stubGlobal(
      "DecompressionStream",
      class extends Decompression {
        constructor(format: CompressionFormat) {
          super(format);
          runs++;
        }
      },
    );
    const data = noise(70);
    const stream = storedZlibOf(data);
    const again = joined(withWrongAdler(stream, 0), new Uint8Array(4000));
    for (let at = stream.length; at < again.length; at += ADLER_BYTES) {
      again.set(adlerOf(stream), at);
    }
    expect(await refusal(again, data.length)).toBe(WRONG_ADLER);
    // The first run, those that read again the piece where it broke, one at the first place of
    // the right Adler-32, and some 2 for each doubling of the 4004 bytes after the data: 26 in
    // node, where a run at each place of the right Adler-32 would make some 1000.
    expect(runs).toBeLessThan(40);
  });

  it("gives the bytes of Deflate data that breaks right after them, which the runtime cannot tell from data that stops there", async () => {
    // zlib refuses it, and so do the servers. Node's stream says that it breaks once it took
    // every piece, at its end, as it says that data stops, which every reader takes: a refusal in
    // the browsers alone, which break it at the piece that holds the break, would make the
    // runtimes differ.
    for (const size of storedSizes()) {
      const data = noise(size);
      expect(await inflated(storedNotLastOf(data, BROKEN_BLOCK), size)).toEqual(data);
    }
  });

  it("gives the bytes of Deflate data that stops right after them, before the end of its last block", async () => {
    // Node's stream takes a piece before it inflates it: when the writer closes, it inflates the
    // last piece that it holds as the end of the data, and drops what this piece gives when the
    // data stops there. A browser's stream gives it. So node gives them all from one piece only.
    const sizes = storedSizes().filter(
      (size) =>
        decompression !== null ||
        ZLIB_HEADER.length + STORED_HEADER_BYTES + size <= DEFLATE_PIECE_BYTES,
    );
    for (const size of sizes) {
      const data = noise(size);
      expect(await inflated(storedNotLastOf(data, []), size)).toEqual(data);
    }
  });

  it("is refused as a file cut short when the file ends inside its data, before the bytes that it must give", async () => {
    const cut = "1035 bytes of image data at 41, and it holds 35";
    const where: CompressedPart = { name: "z.png", format: "PNG", part: "image data", cut };
    const data = noise(70);
    // Data that stops, which the runtime breaks at its end, and data that breaks before the bytes.
    for (const held of [
      storedZlibOf(data).subarray(0, 40),
      deflateSync(data).subarray(0, 40),
      storedNotLastOf(data.subarray(0, 30), BROKEN_BLOCK),
    ]) {
      expect(await refusal(held, data.length, where)).toBe(
        `'z.png' is a PNG cut short: ${cut}: save it again`,
      );
    }
    // A file that holds the bytes, and the end of the Deflate data, but cuts the Adler-32.
    expect(await inflated(storedZlibOf(data).slice(0, -2), data.length, where)).toEqual(data);
  });

  it("leaves the Adler-32 after data that gives more bytes than it must give, as libtiff does", async () => {
    // zlib stops at the first byte past those that it must give, before the Adler-32.
    for (const size of [70, 3 * DEFLATE_PIECE_BYTES + 100]) {
      const data = noise(size);
      for (const ending of Object.values(WRONG_ENDINGS)) {
        for (const stream of [storedZlibOf(data), deflateSync(data)]) {
          expect(await inflated(ending(stream), size - 1)).toEqual(data.subarray(0, size - 1));
        }
      }
    }
  });

  it("reads a stream that holds its last piece to its end once it gave its bytes, rather than cancel it", async () => {
    // Cancelling a stream takes some 20 µs in Chrome: for each strip of a TIFF of thousands. A
    // stream that breaks after its bytes, at bytes after its end or at the end of its data, is
    // handed over again up to the byte where its data ends: each of these streams ends or breaks.
    const cancel = vi.spyOn(ReadableStreamDefaultReader.prototype, "cancel");
    for (const size of [70, 3 * DEFLATE_PIECE_BYTES + 100]) {
      const data = noise(size);
      const stream = deflateSync(data);
      expect(await inflated(stream, size)).toEqual(data);
      for (const ending of Object.values(ENDINGS)) {
        expect(await inflated(ending(stream), size)).toEqual(data);
      }
    }
    expect(cancel).not.toHaveBeenCalled();
  });

  it("cancels a stream that gave its bytes while pieces of its data are left, so that it takes none of them", async () => {
    const cancel = vi.spyOn(ReadableStreamDefaultReader.prototype, "cancel");
    BrowserDecompressionStream.taken = 0;
    // Its 4 pieces each give some 16384 bytes, the first of them the 70 that it must give.
    const data = noise(3 * DEFLATE_PIECE_BYTES + 100);
    expect(await inflated(storedZlibOf(data), 70)).toEqual(data.subarray(0, 70));
    expect(cancel).toHaveBeenCalledOnce();
    if (decompression) expect(BrowserDecompressionStream.taken).toBe(1);
  });

  it("gives the bytes that it must give of a last piece that gives more, and cancels the stream that gives them", async () => {
    const cancel = vi.spyOn(ReadableStreamDefaultReader.prototype, "cancel");
    // Some 300 bytes that give 327680: node's stream gives them 16384 at a time, and more after
    // the 70 that it must give. The other gives all of them at once, then ends.
    const data = new Uint8Array(20 * DEFLATE_PIECE_BYTES).fill(7);
    data[69] = 1;
    expect(await inflated(deflateSync(data), 70)).toEqual(data.subarray(0, 70));
    expect(cancel).toHaveBeenCalledTimes(decompression ? 0 : 1);
  });

  it("is refused when its data ends before the bytes that it must give, naming the part", async () => {
    expect(await refusal(deflateSync(noise(70)), 100)).toBe(
      "'z.tif' is a TIFF cut short: its Deflate strip at byte 8 gives 70 bytes, where it must " +
        "give 100: save it again",
    );
  });

  it("is refused when its data is cut before the bytes that it must give, naming the part", async () => {
    for (const size of [70, 3 * DEFLATE_PIECE_BYTES + 100]) {
      const stream = storedZlibOf(noise(size));
      const cut = stream.subarray(0, stream.length - ADLER_BYTES - 10);
      expect(await refusal(cut, size)).toMatch(
        new RegExp(
          "^'z.tif' is a TIFF whose Deflate strip at byte 8 cannot be decoded: it breaks after " +
            `\\d+ of its ${size} bytes \\(.+\\): save it again$`,
        ),
      );
    }
  });

  it("is refused as it is, when its zlib header is not one that raw Deflate may skip", async () => {
    // Raw Deflate data after the header would give the bytes: zlib refuses the header first, and
    // so does libtiff.
    const data = noise(70);
    const raw = deflateRawSync(data);
    const tail = adler32Of(data);
    for (const header of [
      // A preset dictionary, the check of the header wrong, and a method other than Deflate.
      [0x78, 0xbb],
      [0x78, 0x00],
      [0x7f, 0x07],
    ]) {
      const stream = joined(joined(Uint8Array.from(header), raw), tail);
      expect(inflateRawSync(stream.subarray(ZLIB_HEADER.length))).toEqual(Buffer.from(data));
      expect(await refusal(stream, data.length)).toContain(
        "'z.tif' is a TIFF whose Deflate strip at byte 8 cannot be decoded: it breaks after 0 of " +
          "its 70 bytes",
      );
    }
  });
});

describe("inflate, through a decompression that takes each piece as the browsers take it", () => {
  // Node's own decompression ends the stream on the last piece while that piece still waits: of
  // Deflate data that does not end, zlib then fails on it, and node drops what it gives. The
  // browsers take each piece once the bytes of the one before are read, before the stream ends.
  beforeEach(() => {
    vi.stubGlobal("DecompressionStream", BrowserDecompressionStream);
  });
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it("gives the bytes of Deflate data cut right after them, as libtiff does", async () => {
    // Bytes of 3 bits, which Deflate codes in some 3 bits each.
    const data = noise(3 * DEFLATE_PIECE_BYTES + 100).map((byte) => byte >> 5);
    const stream = deflateSync(data);
    expect(stream.length).toBeGreaterThan(DEFLATE_PIECE_BYTES);
    for (const bytes of [70, DEFLATE_PIECE_BYTES, data.length - 3]) {
      expect(await inflated(cutAfter(stream, bytes), bytes)).toEqual(data.subarray(0, bytes));
    }
  });
});
