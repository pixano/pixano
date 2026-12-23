/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Answers of the frame batch route (`get_record_sframe_batch`, `src/pixano/api/routers/views.py`)
 * as the server writes them (`iter_multipart_frames`, `src/pixano/api/media.py`), delivered in
 * reads of chosen sizes, for the tests of their parser and of the frame worker.
 */

/** The boundary between the parts of a frame batch (`MULTIPART_BOUNDARY`). */
export const FRAME_BOUNDARY = "frame_boundary";

/** The type of the answer of the frame batch route. */
export const FRAME_BATCH_CONTENT_TYPE = `multipart/x-mixed-replace; boundary=${FRAME_BOUNDARY}`;

/** A part of a frame batch: a frame, its type and its bytes. */
export interface FramePart {
  readonly frameIndex: number;
  readonly contentType: string;
  readonly body: Uint8Array;
}

/** Where the body of a part lies in the bytes of a frame batch, up to the line break after it. */
export interface PartSpan {
  readonly bodyStart: number;
  readonly bodyEnd: number;
}

/** The bytes of a frame batch, and where each of its parts lies. */
export interface MultipartBody {
  readonly bytes: Uint8Array;
  readonly spans: readonly PartSpan[];
  /** Where its final boundary starts. */
  readonly finalStart: number;
}

const encoder = new TextEncoder();

/**
 * A frame batch as the server writes it: each part, its boundary line, its type, its length and
 * its frame index, a blank line, its bytes and a line break, then the final boundary.
 *
 * @param headers - The headers of each part, given by its index, instead of those of the server.
 */
export function multipartBody(
  parts: readonly FramePart[],
  headers?: (part: FramePart, index: number) => string,
): MultipartBody {
  const pieces: Uint8Array[] = [];
  const spans: PartSpan[] = [];
  let length = 0;
  const push = (piece: Uint8Array) => {
    pieces.push(piece);
    length += piece.length;
  };
  parts.forEach((part, index) => {
    const head =
      headers?.(part, index) ??
      `Content-Type: ${part.contentType}\r\n` +
        `Content-Length: ${part.body.length}\r\n` +
        `X-Frame-Index: ${part.frameIndex}\r\n`;
    push(encoder.encode(`--${FRAME_BOUNDARY}\r\n${head}\r\n`));
    const bodyStart = length;
    push(part.body);
    spans.push({ bodyStart, bodyEnd: length });
    push(encoder.encode("\r\n"));
  });
  const finalStart = length;
  push(encoder.encode(`--${FRAME_BOUNDARY}--\r\n`));
  const bytes = new Uint8Array(length);
  let at = 0;
  for (const piece of pieces) {
    bytes.set(piece, at);
    at += piece.length;
  }
  return { bytes, spans, finalStart };
}

/** The ends of reads of `size` bytes each over `length` bytes. */
export function readsOf(length: number, size: number): number[] {
  const ends: number[] = [];
  for (let end = size; end < length; end += size) ends.push(end);
  return ends;
}

/**
 * A stream of bytes delivered in reads that end at `cuts`, each read a new array of its own, as
 * the network gives them, all cut before the first read: reading copies nothing. Once `signal`
 * aborts, the next read fails as `fetch`'s does.
 */
export function streamOf(
  bytes: Uint8Array,
  cuts: readonly number[] = [],
  signal?: AbortSignal | null,
): ReadableStream<Uint8Array> {
  const ends = [...new Set(cuts)]
    .filter((cut) => cut > 0 && cut < bytes.length)
    .sort((a, b) => a - b);
  const reads = [...ends, bytes.length].map((end, index) =>
    bytes.slice(index === 0 ? 0 : ends[index - 1], end),
  );
  let next = 0;
  return new ReadableStream<Uint8Array>({
    pull(controller) {
      if (signal?.aborted) {
        controller.error(signal.reason);
        return;
      }
      if (next >= reads.length) {
        controller.close();
        return;
      }
      controller.enqueue(reads[next++]);
    },
  });
}

/** The answer of the frame batch route, its body delivered in reads that end at `cuts`. */
export function frameBatchResponse(
  bytes: Uint8Array,
  cuts: readonly number[] = [],
  signal?: AbortSignal | null,
): Response {
  return new Response(streamOf(bytes, cuts, signal), {
    status: 200,
    headers: { "content-type": FRAME_BATCH_CONTENT_TYPE },
  });
}
