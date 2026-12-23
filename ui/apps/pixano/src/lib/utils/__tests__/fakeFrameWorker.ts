/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * A frame worker for the tests of the frames of the video workspace (`videoOperations.ts`), in the
 * test's own thread: a stub of the global `Worker` that answers the messages of
 * `videoFrameProtocol.ts` from the files that the test gives for each frame of each view. Requests
 * and answers cross through `structuredClone`, the answers with their transfer list, as they cross
 * between threads; the answers come at once, each in a task of its own, or when the test releases
 * them. It records each message, each answer and each `terminate`.
 */

import { vi } from "vitest";

import type { FrameFormatClass } from "$lib/utils/videoFrameBudget";
import { valueImageOf } from "$lib/valueImages/__tests__/shownImages";
import { recordedSizeOf, showValueImage } from "$lib/valueImages/shownValueImage";
import type { PixelType } from "$lib/valueImages/valueImage";
import type {
  DecodedFrame,
  FetchChunkFrameResult,
  FetchChunkRequest,
  FrameDecodeContext,
  FrameWorkerRequest,
  FrameWorkerRequestType,
  FrameWorkerResponse,
} from "$lib/workers/videoFrameProtocol";

// Taken before a test fakes the timers: the fake worker answers in tasks of the real event loop.
const realSetImmediate = globalThis.setImmediate;

/** The rounds of the event loop with no answer on its way after which the fake worker is idle. */
const QUIET_ROUNDS = 3;
/** The most rounds that `idle` waits for, so that a test that never settles fails. */
const MAX_IDLE_ROUNDS = 100_000;
/** The numbers of a ramp repeat after this many, so that they fit every type. */
const RAMP_PERIOD = 101;
/** What the worker answers to a request of frames that the network failed. */
export const FAILED_FETCH_ERROR = "Failed to fetch the frames: the network connection was lost.";
/** The type of the part of a file that the app cannot show, by the class of its format. */
const UNSHOWABLE_MIME_TYPES: Readonly<Record<FrameFormatClass, string>> = {
  NPY: "application/octet-stream",
  PNG: "image/png",
  TIFF: "image/tiff",
  other: "image/jpeg",
};

/** The bitmap of an ordinary frame, which records whether it was closed. */
export class FakeBitmap {
  closed = false;
  constructor(
    readonly width: number,
    readonly height: number,
  ) {}
  close(): void {
    this.closed = true;
  }
}

/** What the file of a frame holds, as the fake worker decodes it. */
export type FakeFrameFile =
  | { readonly kind: "ordinary"; readonly width: number; readonly height: number }
  | {
      readonly kind: "value";
      readonly dtype: PixelType;
      readonly width: number;
      readonly height: number;
      /** Its numbers, row by row: a ramp when the test gives none. */
      readonly numbers?: ReadonlyArray<number | bigint>;
    }
  | {
      readonly kind: "unshowable";
      readonly reason: string;
      /** The class of its format: a TIFF by default, `other` for a JPEG. */
      readonly fileFormat?: FrameFormatClass;
    };

/** The files that the server holds, by view: the file of a frame, or undefined for none. */
export type FakeFrameFiles = Record<string, (frameIndex: number) => FakeFrameFile | undefined>;

/** What the fake worker got, and what it did. */
export type FakeWorkerEvent =
  | {
      readonly worker: number;
      readonly kind: "request" | "answer";
      readonly request: FrameWorkerRequest;
    }
  | { readonly worker: number; readonly kind: "terminate" };

/** The fake worker as the test drives it, and what it saw. */
export interface FakeFrameServer {
  /** The files of the frames of each view. */
  readonly files: FakeFrameFiles;
  /** Whether the worker keeps the frames that it fetches on disk, or in its memory only. */
  persisted: boolean;
  /** The workers made, in the order in which they were made. */
  readonly workers: readonly FakeFrameWorker[];
  /** What the workers got and did, in order. */
  readonly events: readonly FakeWorkerEvent[];
  /** Hold the answers to the requests of a type until the test releases them. */
  hold(type: FrameWorkerRequestType): void;
  /**
   * Release the first `count` answers held of a type, all of them by default, of the requests for
   * which `which` holds, if given.
   */
  release(
    type: FrameWorkerRequestType,
    count?: number,
    which?: (request: FrameWorkerRequest) => boolean,
  ): void;
  /** Answer the requests of a type at once again, those held first. */
  answerAtOnce(type: FrameWorkerRequestType): void;
  /** The requests of a type whose answers are held, the first first. */
  heldRequests(type: FrameWorkerRequestType): readonly FrameWorkerRequest[];
  /** The requests of frames of a view, in the order in which they came. */
  fetches(view: string): readonly FetchChunkRequest[];
  /** The frames of a view asked for, by a fetch request each, as `start:count`. */
  fetchRanges(view: string): readonly string[];
  /** The frames of a view asked to be decoded, in order. */
  decodes(view: string): readonly number[];
  /** The fetch requests of a view not answered yet. */
  pendingFetches(view: string): number;
  /** The most fetch requests of a view not answered at once. */
  maxPendingFetches(view: string): number;
  /** Drop a frame from the memory of the workers, as their memory fallback does. */
  drop(view: string, frameIndex: number): void;
  /**
   * Fail each request of frames of a view that asks for one for which `fails` holds, as a network
   * error or an error of the server fails it: the worker answers that it could not fetch them.
   * `undefined` answers them all again.
   */
  failFetches(view: string, fails: ((frameIndex: number) => boolean) | undefined): void;
  /** Wait until no answer is on its way and the page asks for nothing more. */
  idle(): Promise<void>;
}

/** One frame worker, as `new Worker(...)` makes it. */
export class FakeFrameWorker {
  onmessage: ((event: MessageEvent<FrameWorkerResponse>) => void) | null = null;
  onerror: ((event: ErrorEvent) => void) | null = null;
  terminated = false;
  /** The frames that it holds, by view. */
  readonly stored = new Map<string, Set<number>>();
  /** Its place among the workers of its server, in the order in which they were made. */
  readonly index: number;

  constructor(private readonly server: FakeServerState) {
    this.index = server.register(this);
  }

  postMessage(message: FrameWorkerRequest): void {
    if (this.terminated) return;
    this.server.receive(this, structuredClone(message));
  }

  terminate(): void {
    if (this.terminated) return;
    this.terminated = true;
    this.server.events.push({ worker: this.index, kind: "terminate" });
  }
}

function nextTask(): Promise<void> {
  return new Promise<void>((resolve) => realSetImmediate(resolve));
}

function rampOf(dtype: PixelType, count: number): Array<number | bigint> {
  const wide = dtype === "int64" || dtype === "uint64";
  return Array.from({ length: count }, (_, at) =>
    wide ? BigInt(at % RAMP_PERIOD) : at % RAMP_PERIOD,
  );
}

function decodedOf(file: FakeFrameFile, frame: FrameDecodeContext): DecodedFrame {
  switch (file.kind) {
    case "ordinary":
      return {
        kind: "ordinary",
        bitmap: new FakeBitmap(file.width, file.height) as unknown as ImageBitmap,
        fileFormat: "other",
      };
    case "unshowable":
      return { kind: "unshowable", reason: file.reason, fileFormat: file.fileFormat ?? "TIFF" };
    case "value": {
      const numbers = file.numbers ?? rampOf(file.dtype, file.width * file.height);
      const image = valueImageOf(file.dtype, numbers, file.width);
      // As the worker shows a value frame (`readFrame`).
      const recorded = recordedSizeOf(frame.recorded?.width, frame.recorded?.height);
      return {
        kind: "value",
        shown: showValueImage(frame.view, frame.fileName, image, frame.pixelValues, recorded),
      };
    }
  }
}

function mimeTypeOf(file: FakeFrameFile): string {
  if (file.kind === "ordinary") return "image/jpeg";
  if (file.kind === "value") return "application/octet-stream";
  return UNSHOWABLE_MIME_TYPES[file.fileFormat ?? "TIFF"];
}

/**
 * An answer as the page receives it: cloned, the buffer of the numbers of a value frame
 * transferred, and the bitmap of an ordinary frame moved as it is, as an `ImageBitmap` is.
 */
function receivedAnswerOf(answer: FrameWorkerResponse): FrameWorkerResponse {
  if (!answer.ok || answer.type !== "decodeFrame" || answer.missing !== false) {
    return structuredClone(answer);
  }
  const { decoded } = answer;
  if (decoded.kind === "value") {
    const { buffer } = decoded.shown.image.data;
    return structuredClone(answer, { transfer: buffer instanceof ArrayBuffer ? [buffer] : [] });
  }
  if (decoded.kind === "ordinary") {
    const { bitmap, ...rest } = decoded;
    const cloned = structuredClone({ ...answer, decoded: rest });
    return { ...cloned, decoded: { ...cloned.decoded, bitmap } };
  }
  return structuredClone(answer);
}

class FakeServerState implements FakeFrameServer {
  readonly files: FakeFrameFiles = {};
  persisted = false;
  readonly workers: FakeFrameWorker[] = [];
  readonly events: FakeWorkerEvent[] = [];
  private readonly holding = new Set<FrameWorkerRequestType>();
  private readonly held: Array<{ worker: FakeFrameWorker; request: FrameWorkerRequest }> = [];
  private readonly pending = new Map<string, number>();
  private readonly maxPending = new Map<string, number>();
  private readonly failing = new Map<string, (frameIndex: number) => boolean>();
  private scheduled = 0;

  register(worker: FakeFrameWorker): number {
    this.workers.push(worker);
    return this.workers.length - 1;
  }

  receive(worker: FakeFrameWorker, request: FrameWorkerRequest): void {
    this.events.push({ worker: worker.index, kind: "request", request });
    if (request.type === "fetchChunk") {
      const count = (this.pending.get(request.viewName) ?? 0) + 1;
      this.pending.set(request.viewName, count);
      this.maxPending.set(
        request.viewName,
        Math.max(count, this.maxPending.get(request.viewName) ?? 0),
      );
    }
    if (this.holding.has(request.type)) {
      this.held.push({ worker, request });
      return;
    }
    this.schedule(worker, request);
  }

  hold(type: FrameWorkerRequestType): void {
    this.holding.add(type);
  }

  release(
    type: FrameWorkerRequestType,
    count = Number.POSITIVE_INFINITY,
    which: (request: FrameWorkerRequest) => boolean = () => true,
  ): void {
    let released = 0;
    for (let at = 0; at < this.held.length && released < count;) {
      const { worker, request } = this.held[at];
      if (request.type !== type || !which(request)) {
        at += 1;
        continue;
      }
      this.held.splice(at, 1);
      this.schedule(worker, request);
      released += 1;
    }
  }

  answerAtOnce(type: FrameWorkerRequestType): void {
    this.holding.delete(type);
    this.release(type);
  }

  heldRequests(type: FrameWorkerRequestType): readonly FrameWorkerRequest[] {
    return this.held.filter(({ request }) => request.type === type).map(({ request }) => request);
  }

  fetches(view: string): readonly FetchChunkRequest[] {
    return this.events.flatMap((event) =>
      event.kind === "request" &&
      event.request.type === "fetchChunk" &&
      event.request.viewName === view
        ? [event.request]
        : [],
    );
  }

  fetchRanges(view: string): readonly string[] {
    return this.fetches(view).map(({ startFrame, batchSize }) => `${startFrame}:${batchSize}`);
  }

  decodes(view: string): readonly number[] {
    return this.events.flatMap((event) =>
      event.kind === "request" &&
      event.request.type === "decodeFrame" &&
      event.request.frame.view === view
        ? [event.request.frame.frameIndex]
        : [],
    );
  }

  pendingFetches(view: string): number {
    return this.pending.get(view) ?? 0;
  }

  maxPendingFetches(view: string): number {
    return this.maxPending.get(view) ?? 0;
  }

  drop(view: string, frameIndex: number): void {
    for (const worker of this.workers) worker.stored.get(view)?.delete(frameIndex);
  }

  failFetches(view: string, fails: ((frameIndex: number) => boolean) | undefined): void {
    if (fails === undefined) this.failing.delete(view);
    else this.failing.set(view, fails);
  }

  async idle(): Promise<void> {
    let quiet = 0;
    for (let round = 0; round < MAX_IDLE_ROUNDS; round++) {
      await nextTask();
      quiet = this.scheduled === 0 ? quiet + 1 : 0;
      if (quiet >= QUIET_ROUNDS) return;
    }
    throw new Error("The fake frame worker never went idle.");
  }

  private schedule(worker: FakeFrameWorker, request: FrameWorkerRequest): void {
    this.scheduled += 1;
    realSetImmediate(() => {
      this.scheduled -= 1;
      this.deliver(worker, request);
    });
  }

  private deliver(worker: FakeFrameWorker, request: FrameWorkerRequest): void {
    if (request.type === "fetchChunk") {
      this.pending.set(request.viewName, (this.pending.get(request.viewName) ?? 1) - 1);
    }
    // A worker stopped answers nothing.
    if (worker.terminated) return;
    const answer = this.answerOf(worker, request);
    this.events.push({ worker: worker.index, kind: "answer", request });
    worker.onmessage?.({ data: receivedAnswerOf(answer) } as MessageEvent<FrameWorkerResponse>);
  }

  private answerOf(worker: FakeFrameWorker, request: FrameWorkerRequest): FrameWorkerResponse {
    const { requestId } = request;
    switch (request.type) {
      case "initSession":
        return { requestId, ok: true, type: "initSession" };
      case "clearSession":
        worker.stored.clear();
        return { requestId, ok: true, type: "clearSession" };
      case "endSession":
        worker.stored.clear();
        return { requestId, ok: true, type: "endSession" };
      case "fetchChunk": {
        const { viewName, startFrame, batchSize } = request;
        const fails = this.failing.get(viewName);
        const asked = Array.from({ length: batchSize }, (_, at) => startFrame + at);
        if (fails !== undefined && asked.some((frameIndex) => fails(frameIndex))) {
          return { requestId, ok: false, type: "fetchChunk", error: FAILED_FETCH_ERROR };
        }
        const stored = worker.stored.get(viewName) ?? new Set<number>();
        worker.stored.set(viewName, stored);
        const frames: FetchChunkFrameResult[] = [];
        for (let frameIndex = startFrame; frameIndex < startFrame + batchSize; frameIndex++) {
          const file = this.files[viewName]?.(frameIndex);
          if (file === undefined) continue;
          stored.add(frameIndex);
          frames.push({ frameIndex, mimeType: mimeTypeOf(file), persisted: this.persisted });
        }
        return { requestId, ok: true, type: "fetchChunk", frames };
      }
      case "decodeFrame": {
        const { frame } = request;
        const file = this.files[frame.view]?.(frame.frameIndex);
        if (file === undefined || !worker.stored.get(frame.view)?.has(frame.frameIndex)) {
          return { requestId, ok: true, type: "decodeFrame", missing: true };
        }
        return {
          requestId,
          ok: true,
          type: "decodeFrame",
          missing: false,
          decoded: decodedOf(file, frame),
        };
      }
    }
  }
}

/**
 * Stub the global `Worker` with fake frame workers that answer from one server, before the module
 * of the frames makes its first worker; `vi.unstubAllGlobals()` takes it back.
 */
export function installFakeFrameWorker(): FakeFrameServer {
  const server = new FakeServerState();
  vi.stubGlobal(
    "Worker",
    class extends FakeFrameWorker {
      constructor() {
        super(server);
      }
    },
  );
  return server;
}
