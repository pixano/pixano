/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { streamViewFrameBatch, type StreamedFramePart } from "../viewsApi";
import {
  frameBatchResponse,
  multipartBody,
  readsOf,
  type FramePart,
  type MultipartBody,
} from "./multipartBodies";

// The parser of the frame batch route, which the frame worker runs for every batch of every video:
// its frames, their order, their types and their bytes, however the network cuts its reads, and
// what it copies to give them.

const KIB = 1024;

/** The parts of a batch whose bodies hold 0 bytes, 1 byte and 100 KiB. */
const PARTS: readonly FramePart[] = [
  { frameIndex: 0, contentType: "image/jpeg", body: new Uint8Array(0) },
  { frameIndex: 1, contentType: "image/png", body: Uint8Array.of(0x2d) },
  {
    frameIndex: 2,
    contentType: "application/octet-stream",
    body: Uint8Array.from({ length: 100 * KIB }, (_, at) => (at * 7 + 13) % 256),
  },
];

/** A frame as the parser gives it, its bytes read out, in base64, which compares at once. */
interface ParsedFrame {
  readonly frameIndex: number;
  readonly contentType: string;
  readonly blobType: string;
  readonly bytes: string;
}

function base64Of(bytes: Uint8Array): string {
  return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString("base64");
}

let answer: Response | null = null;

beforeEach(() => {
  vi.stubGlobal("fetch", () => Promise.resolve(answer));
});

afterEach(() => {
  answer = null;
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

/** The parts that the parser gives of these bytes, delivered in reads that end at `cuts`. */
async function partsOf(bytes: Uint8Array, cuts: readonly number[] = []) {
  answer = frameBatchResponse(bytes, cuts);
  const parts: StreamedFramePart[] = [];
  for await (const part of streamViewFrameBatch("dataset", "view", "record", 0, 3)) {
    parts.push(part);
  }
  return parts;
}

async function contentOf(parts: readonly StreamedFramePart[]): Promise<ParsedFrame[]> {
  return Promise.all(
    parts.map(async (part) => ({
      frameIndex: part.frameIndex,
      contentType: part.contentType,
      blobType: part.blob.type,
      bytes: base64Of(new Uint8Array(await part.blob.arrayBuffer())),
    })),
  );
}

async function framesOf(bytes: Uint8Array, cuts: readonly number[] = []): Promise<ParsedFrame[]> {
  return contentOf(await partsOf(bytes, cuts));
}

/** The frames of parts that hold bytes, as the parser gives them. */
function expectedFrames(parts: readonly FramePart[]): ParsedFrame[] {
  return parts
    .filter((part) => part.body.length > 0)
    .map((part) => ({
      frameIndex: part.frameIndex,
      contentType: part.contentType,
      blobType: part.contentType,
      bytes: base64Of(part.body),
    }));
}

/**
 * Each byte of the boundaries, of the headers and of the line breaks of a batch, where a read may
 * end, and a few in its bodies.
 */
function cutsAcrossHeads(body: MultipartBody): number[] {
  const cuts: number[] = [];
  let previousEnd = 0;
  for (const { bodyStart, bodyEnd } of body.spans) {
    for (let at = previousEnd; at <= bodyStart; at++) cuts.push(at);
    if (bodyEnd > bodyStart + 1) cuts.push(bodyStart + 1, (bodyStart + bodyEnd) >> 1, bodyEnd - 1);
    previousEnd = bodyEnd;
  }
  for (let at = previousEnd; at <= body.bytes.length; at++) cuts.push(at);
  return cuts;
}

describe("streamViewFrameBatch", () => {
  it("gives each frame of a batch with its index, its type and its bytes, and no frame of a part of no bytes", async () => {
    const body = multipartBody(PARTS);
    expect(await framesOf(body.bytes)).toEqual(expectedFrames(PARTS));
  });

  it("gives the same frames when the batch comes in reads of 1 KiB", async () => {
    const body = multipartBody(PARTS);
    expect(await framesOf(body.bytes, readsOf(body.bytes.length, KIB))).toEqual(
      expectedFrames(PARTS),
    );
  });

  it("gives the same frames when a read ends at any byte of a boundary, of the headers or of a line break", async () => {
    const body = multipartBody(PARTS);
    const expected = expectedFrames(PARTS);
    const reads = readsOf(body.bytes.length, KIB);
    for (const cut of cutsAcrossHeads(body)) {
      expect(await framesOf(body.bytes, [cut]), `a read that ends at ${cut}`).toEqual(expected);
      expect(await framesOf(body.bytes, [...reads, cut]), `reads of 1 KiB and ${cut}`).toEqual(
        expected,
      );
    }
  });

  it("gives the same frames when every read holds one byte", async () => {
    const small: FramePart[] = [
      { frameIndex: 4, contentType: "image/jpeg", body: new Uint8Array(0) },
      { frameIndex: 5, contentType: "image/png", body: Uint8Array.of(7) },
      { frameIndex: 6, contentType: "image/tiff", body: Uint8Array.of(1, 2, 3, 4, 5) },
    ];
    const body = multipartBody(small);
    expect(await framesOf(body.bytes, readsOf(body.bytes.length, 1))).toEqual(
      expectedFrames(small),
    );
  });

  it("copies the bytes of each frame once, however many reads bring them", async () => {
    // Joining the bytes so far at each read copied the 100 KiB part some fifty times over.
    const body = multipartBody(PARTS);
    const bodyBytes = PARTS.reduce((total, part) => total + part.body.length, 0);
    answer = frameBatchResponse(body.bytes, readsOf(body.bytes.length, KIB));
    const sets = vi.spyOn(Uint8Array.prototype, "set");
    const slices = vi.spyOn(Uint8Array.prototype, "slice");
    const parts: StreamedFramePart[] = [];
    for await (const part of streamViewFrameBatch("dataset", "view", "record", 0, 3)) {
      parts.push(part);
    }
    const copied =
      sets.mock.calls.reduce((total, [source]) => total + source.length, 0) +
      slices.mock.results.reduce(
        (total, result) => total + (result.type === "return" ? result.value.length : 0),
        0,
      );
    sets.mockRestore();
    slices.mockRestore();
    expect(await contentOf(parts)).toEqual(expectedFrames(PARTS));
    expect(copied).toBeLessThan(3 * bodyBytes);
  });

  it("skips a part that names no frame, and the bytes before the first boundary", async () => {
    const parts: FramePart[] = [
      { frameIndex: 0, contentType: "image/png", body: Uint8Array.of(1, 2, 3) },
      { frameIndex: 1, contentType: "image/png", body: Uint8Array.of(4, 5) },
      { frameIndex: 2, contentType: "image/png", body: Uint8Array.of(6) },
    ];
    const body = multipartBody(parts, (part, index) =>
      index === 1
        ? `Content-Type: ${part.contentType}\r\nContent-Length: ${part.body.length}\r\n`
        : `Content-Type: ${part.contentType}\r\nContent-Length: ${part.body.length}\r\n` +
          `X-Frame-Index: ${part.frameIndex}\r\n`,
    );
    const garbage = new TextEncoder().encode("preamble\r\n");
    const bytes = Uint8Array.from([...garbage, ...body.bytes]);
    const expected = expectedFrames([parts[0], parts[2]]);
    expect(await framesOf(bytes)).toEqual(expected);
    expect(await framesOf(bytes, readsOf(bytes.length, 1))).toEqual(expected);
  });

  it("skips the boundary of a part whose length does not read, and gives the parts after it", async () => {
    const parts: FramePart[] = [
      { frameIndex: 0, contentType: "image/png", body: Uint8Array.of(1, 2, 3) },
      { frameIndex: 1, contentType: "image/png", body: Uint8Array.of(4, 5) },
      { frameIndex: 2, contentType: "image/png", body: Uint8Array.of(6) },
    ];
    for (const length of ["-5", "many"]) {
      const body = multipartBody(
        parts,
        (part, index) =>
          `Content-Type: ${part.contentType}\r\n` +
          `Content-Length: ${index === 1 ? length : part.body.length}\r\n` +
          `X-Frame-Index: ${part.frameIndex}\r\n`,
      );
      const expected = expectedFrames([parts[0], parts[2]]);
      expect(await framesOf(body.bytes), length).toEqual(expected);
      expect(await framesOf(body.bytes, readsOf(body.bytes.length, 1)), length).toEqual(expected);
    }
  });

  it("gives no frame of a part that the batch cuts short, and the frames before it", async () => {
    const body = multipartBody(PARTS);
    const large = body.spans[2];
    const before = expectedFrames(PARTS.slice(0, 2));
    // Inside the body of the last part, right after it, and inside the line break after it.
    for (const end of [large.bodyStart + KIB, large.bodyEnd, large.bodyEnd + 1]) {
      const cut = body.bytes.slice(0, end);
      expect(await framesOf(cut, readsOf(cut.length, KIB)), `cut at ${end}`).toEqual(before);
    }
    // A batch without its final boundary gives every part that it holds whole.
    const unended = body.bytes.slice(0, body.finalStart);
    expect(await framesOf(unended, readsOf(unended.length, KIB))).toEqual(expectedFrames(PARTS));
  });

  it("gives no frame of an answer that is not ok, and no frame of one with no body", async () => {
    const parts: StreamedFramePart[] = [];
    vi.spyOn(console, "error").mockImplementation(() => undefined);
    answer = new Response("Not found", { status: 404, statusText: "Not Found" });
    for await (const part of streamViewFrameBatch("dataset", "view", "record", 0, 3)) {
      parts.push(part);
    }
    answer = new Response(null, { status: 200 });
    for await (const part of streamViewFrameBatch("dataset", "view", "record", 0, 3)) {
      parts.push(part);
    }
    expect(parts).toEqual([]);
  });
});
