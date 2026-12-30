/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi, type Mock } from "vitest";

import type {
  DecodedFrame,
  FrameDecodeContext,
  FrameWorkerRequest,
  FrameWorkerRequestPayload,
  FrameWorkerResponse,
} from "../videoFrameProtocol";
import { FakeOpfs } from "./fakeOpfs";
import {
  frameBatchResponse,
  multipartBody,
  readsOf,
  type FramePart,
} from "$lib/api/__tests__/multipartBodies";
import { FRAME_HEAD_BYTES, SESSION_FOLDER_ID_LENGTH } from "$lib/constants/videoFrameConstants";
import { FILE_FIXTURES, fixtureBytes } from "$lib/valueImages/__tests__/valueImageFixtures";
import {
  npyOf,
  numbersOf,
  pngOf,
  repositoryFile,
  tiffOf,
} from "$lib/valueImages/__tests__/valueImageTestFiles";
import { readPixelValues } from "$lib/valueImages/pixelValues";
import { readValueImage } from "$lib/valueImages/valueImageFiles";

// The frame worker as the page drives it, in its own scope: it fetches the frames of a view in
// batches, keeps them in the origin's private file system (OPFS) or else in its memory, decodes
// each one by what its file holds (DATA-64), and ends its session before the page stops it.

// image-js's ES modules import one another in a circle that node does not resolve: its CommonJS
// build is the same code.
vi.mock("image-js", () => import("image-js/lib/index.js") as Promise<typeof import("image-js")>);

const DATASET = "set one";
const ITEM = "item/1";
const SESSION_TOKEN = 7;
/**
 * The start of the folder of the session: its dataset and its item written as the worker writes
 * them, and its token. A random name of its own follows.
 */
const SESSION_FOLDER_START = "pixano-video-cache/set_one__item_1__s7__";
const VIEW = "camera";
const KIB = 1024;

/** A bitmap of the stubbed `createImageBitmap`, which keeps what it was made of. */
interface FakeBitmap {
  readonly source: ImageBitmapSource;
  close(): void;
}

class FakeImageData {
  constructor(
    readonly data: Uint8ClampedArray,
    readonly width: number,
    readonly height: number,
  ) {}
}

/** What the worker posted, and what it transferred with it. */
interface Posted {
  readonly message: FrameWorkerResponse;
  readonly transfer: readonly Transferable[];
}

/** The scope of a worker as the frame worker sees it: the page's requests, and its answers. */
class FakeWorkerScope {
  onmessage: ((event: MessageEvent<FrameWorkerRequest>) => void) | null = null;
  readonly posted: Posted[] = [];
  private readonly waiting = new Map<number, (posted: Posted) => void>();
  private nextRequestId = 1;

  postMessage(message: FrameWorkerResponse, transfer: Transferable[] = []): void {
    const posted = { message, transfer };
    this.posted.push(posted);
    this.waiting.get(message.requestId)?.(posted);
    this.waiting.delete(message.requestId);
  }

  /** Send a request, as the page does, and get the worker's answer to it. */
  send(payload: FrameWorkerRequestPayload): Promise<Posted> {
    const requestId = this.nextRequestId++;
    const answer = new Promise<Posted>((resolve) => this.waiting.set(requestId, resolve));
    const data = { ...payload, requestId } as FrameWorkerRequest;
    this.onmessage?.({ data } as MessageEvent<FrameWorkerRequest>);
    return answer;
  }
}

let scope: FakeWorkerScope;
let opfs: FakeOpfs;
let served: Uint8Array;
let bitmaps: Mock<(source: ImageBitmapSource) => Promise<FakeBitmap>>;

beforeEach(async () => {
  vi.resetModules();
  scope = new FakeWorkerScope();
  opfs = new FakeOpfs();
  served = multipartBody([]).bytes;
  bitmaps = vi.fn((source: ImageBitmapSource) => Promise.resolve({ source, close: () => {} }));
  vi.stubGlobal("self", scope);
  vi.stubGlobal("navigator", { storage: opfs.storage() });
  // The frame batch route, its answer in reads of 1 KiB, as the network cuts it.
  vi.stubGlobal("fetch", (_url: string, init?: RequestInit) =>
    Promise.resolve(frameBatchResponse(served, readsOf(served.length, KIB), init?.signal)),
  );
  vi.stubGlobal("createImageBitmap", bitmaps);
  vi.stubGlobal("ImageData", FakeImageData);
  await import("../videoFrameWorker");
});

afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

async function startSession(on: FakeWorkerScope = scope): Promise<void> {
  const { message } = await on.send({
    type: "initSession",
    datasetId: DATASET,
    itemId: ITEM,
    sessionToken: SESSION_TOKEN,
  });
  expect(message).toMatchObject({ ok: true, type: "initSession" });
}

/** The folders of the sessions on disk, of the session's dataset, item and token. */
function sessionFolders(): string[] {
  return opfs
    .paths()
    .filter(
      (path) =>
        path.startsWith(SESSION_FOLDER_START) &&
        path.indexOf("/", SESSION_FOLDER_START.length) === path.length - 1,
    )
    .map((path) => path.slice(0, -1));
}

/** The folder of the session on disk: the one folder of its dataset, item and token. */
function sessionFolder(): string {
  const folders = sessionFolders();
  expect(folders).toHaveLength(1);
  return folders[0];
}

/** Fetch a batch of the view whose answer holds these parts. */
function fetchFrames(parts: readonly FramePart[], on: FakeWorkerScope = scope): Promise<Posted> {
  served = multipartBody(parts).bytes;
  return on.send({ type: "fetchChunk", viewName: VIEW, startFrame: 0, batchSize: parts.length });
}

/** Ask for a frame of the view, as the page asks for it. */
function decodeFrame(
  frame: Partial<FrameDecodeContext>,
  mimeType?: string,
  on: FakeWorkerScope = scope,
): Promise<Posted> {
  const context: FrameDecodeContext = {
    view: VIEW,
    frameIndex: 0,
    fileName: "000000.png",
    recorded: null,
    pixelValues: null,
    ...frame,
  };
  return on.send({ type: "decodeFrame", frame: context, mimeType });
}

function decodedOf({ message }: Posted): DecodedFrame {
  if (!message.ok || message.type !== "decodeFrame" || message.missing !== false) {
    throw new Error(`expected a decoded frame, got ${JSON.stringify(message)}`);
  }
  return message.decoded;
}

function base64Of(bytes: Uint8Array): string {
  return Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength).toString("base64");
}

function offsetIn(size: number, at: number | undefined): number {
  if (at === undefined) return 0;
  return at < 0 ? Math.max(size + at, 0) : Math.min(at, size);
}

/** A part of the bytes of a file that the worker read. */
interface StoredRead {
  readonly path: string;
  readonly start: number;
  readonly end: number;
}

/** The parts of the files on disk that the worker reads, and how to stop watching them. */
interface StoredReads {
  reads(): StoredRead[];
  stop(): void;
}

/** A spy of a method of Blob: the blobs that it was called on. */
interface BlobSpy {
  readonly mock: { readonly contexts: readonly unknown[] };
  mockRestore(): void;
}

/**
 * Watch the parts of the files on disk that the worker reads from now on: those of the blobs that
 * their handles give, and of the blobs sliced of them. `slice`, `arrayBuffer`, `bytes`, `text` and
 * `stream` of Blob are spied, and still do what they do.
 */
function watchStoredReads(): StoredReads {
  const files = new Map<Blob, string>();
  opfs.onGetFile = (file, path) => files.set(file, path);
  const slices = vi.spyOn(Blob.prototype, "slice");
  const readers: BlobSpy[] = [
    vi.spyOn(Blob.prototype, "arrayBuffer"),
    vi.spyOn(Blob.prototype, "text"),
    vi.spyOn(Blob.prototype, "stream"),
  ];
  const withBytes = Blob.prototype as unknown as { bytes?: () => Promise<Uint8Array> };
  if (withBytes.bytes !== undefined) {
    readers.push(vi.spyOn(withBytes as { bytes: () => Promise<Uint8Array> }, "bytes"));
  }
  const reads = (): StoredRead[] => {
    // Where each blob of a stored file starts in it, slice after slice, in the order made.
    const spans = new Map<unknown, { readonly path: string; readonly start: number }>();
    for (const [file, path] of files) spans.set(file, { path, start: 0 });
    slices.mock.calls.forEach(([start], index) => {
      const sliced = slices.mock.contexts[index] as Blob;
      const span = spans.get(sliced);
      const result = slices.mock.results[index];
      if (span === undefined || result.type !== "return") return;
      spans.set(result.value, {
        path: span.path,
        start: span.start + offsetIn(sliced.size, start),
      });
    });
    return readers.flatMap((reader) =>
      reader.mock.contexts.flatMap((context) => {
        const span = spans.get(context);
        if (span === undefined) return [];
        const { size } = context as Blob;
        return [{ path: span.path, start: span.start, end: span.start + size }];
      }),
    );
  };
  return {
    reads,
    stop: () => {
      slices.mockRestore();
      for (const reader of readers) reader.mockRestore();
      opfs.onGetFile = null;
    },
  };
}

/** Wait for the calls that pass by now, and those that they make in turn. */
async function settle(): Promise<void> {
  await new Promise<void>((resolve) => setTimeout(resolve, 10));
}

describe("the frame worker", () => {
  it("keeps the frames of a batch on disk, in the folder of its session, of its view and of each frame", async () => {
    await startSession();
    const parts: FramePart[] = [
      { frameIndex: 0, contentType: "image/jpeg", body: fixtureBytes(FILE_FIXTURES.jpeg) },
      {
        frameIndex: 1,
        contentType: "image/png",
        body: repositoryFile("tests/assets/depth_images/000067.png"),
      },
      {
        frameIndex: 2,
        contentType: "application/octet-stream",
        body: npyOf([1, 2], "uint16", 1, 2),
      },
    ];
    const { message } = await fetchFrames(parts);
    expect(message).toMatchObject({
      ok: true,
      type: "fetchChunk",
      frames: [
        { frameIndex: 0, mimeType: "image/jpeg", persisted: true },
        { frameIndex: 1, mimeType: "image/png", persisted: true },
        { frameIndex: 2, mimeType: "application/octet-stream", persisted: true },
      ],
    });
    const folder = sessionFolder();
    // A random name of nanoid's characters, which a folder's name may hold.
    const ownName = new RegExp(`^[A-Za-z0-9_-]{${SESSION_FOLDER_ID_LENGTH}}$`);
    expect(folder.slice(SESSION_FOLDER_START.length)).toMatch(ownName);
    expect(opfs.paths()).toEqual([
      "pixano-video-cache/",
      `${folder}/`,
      `${folder}/${VIEW}/`,
      `${folder}/${VIEW}/0.bin`,
      `${folder}/${VIEW}/1.bin`,
      `${folder}/${VIEW}/2.bin`,
    ]);
    for (const part of parts) {
      const stored = opfs.fileAt(`${folder}/${VIEW}/${part.frameIndex}.bin`);
      expect(base64Of(stored), `frame ${part.frameIndex}`).toBe(base64Of(part.body));
    }
  });

  it("decodes a stored JPEG and a stored 8-bit RGB PNG with the browser's decoder, from the stored file, reading no byte past its first 64", async () => {
    await startSession();
    const rgb = pngOf(
      Array.from({ length: 32 * 32 * 3 }, (_, at) => (at * 37) % 256),
      32,
      32,
      { bitDepth: 8, colorType: 2 },
    );
    const parts: FramePart[] = [
      { frameIndex: 0, contentType: "image/jpeg", body: fixtureBytes(FILE_FIXTURES.jpeg) },
      { frameIndex: 1, contentType: "image/png", body: rgb },
    ];
    await fetchFrames(parts);
    for (const [part, fileName, fileFormat] of [
      [parts[0], "000000.jpg", "other"],
      [parts[1], "000001.png", "PNG"],
    ] as const) {
      expect(part.body.length).toBeGreaterThan(FRAME_HEAD_BYTES);
      bitmaps.mockClear();
      const watched = watchStoredReads();
      const answer = await decodeFrame({ frameIndex: part.frameIndex, fileName }, part.contentType);
      const workerReads = watched.reads();
      watched.stop();

      const path = `${sessionFolder()}/${VIEW}/${part.frameIndex}.bin`;
      expect(workerReads).toEqual([{ path, start: 0, end: FRAME_HEAD_BYTES }]);
      expect(bitmaps).toHaveBeenCalledTimes(1);
      const [source] = bitmaps.mock.calls[0];
      expect(source).toBeInstanceOf(Blob);
      const blob = source as Blob;
      expect(blob.type).toBe(part.contentType);
      expect(base64Of(new Uint8Array(await blob.arrayBuffer()))).toBe(base64Of(part.body));
      const decoded = decodedOf(answer);
      if (decoded.kind !== "ordinary")
        throw new Error(`expected an ordinary frame, got ${decoded.kind}`);
      expect(decoded.fileFormat).toBe(fileFormat);
      const bitmap = decoded.bitmap as unknown as FakeBitmap;
      expect(bitmap.source).toBe(source);
      expect(answer.transfer).toEqual([bitmap]);
    }
  });

  it("decodes a .npy frame by its bytes, though its part says application/octet-stream and its name .png, and hands its numbers over", async () => {
    await startSession();
    const numbers = [0.5, 1.5, Number.NaN, 4];
    const npy = npyOf(numbers, "float32", 2, 2);
    await fetchFrames([{ frameIndex: 3, contentType: "application/octet-stream", body: npy }]);
    const pixelValues = readPixelValues({ modality: "depth", dtype: "float32", unit: "m" });
    const answer = await decodeFrame(
      {
        view: VIEW,
        frameIndex: 3,
        fileName: "000003.png",
        recorded: { width: 2, height: 2 },
        pixelValues,
      },
      "application/octet-stream",
    );
    const decoded = decodedOf(answer);
    if (decoded.kind !== "value") throw new Error(`expected a value frame, got ${decoded.kind}`);
    const { shown } = decoded;
    expect(shown.view).toBe(VIEW);
    expect(shown.fileName).toBe("000003.png");
    expect(shown.image).toMatchObject({ format: "NPY", dtype: "float32", width: 2, height: 2 });
    expect(numbersOf(shown.image.data)).toEqual(numbers);
    expect(shown.applicable).toEqual(pixelValues);
    expect(shown.notices).toEqual([]);
    expect(answer.transfer).toEqual([shown.image.data.buffer]);
    expect(bitmaps).not.toHaveBeenCalled();
  });

  it("decodes 000067.png, a 16-bit gray PNG, as a value frame", async () => {
    await startSession();
    const png = repositoryFile("tests/assets/depth_images/000067.png");
    await fetchFrames([{ frameIndex: 0, contentType: "image/png", body: png }]);
    const answer = await decodeFrame({ fileName: "000067.png" }, "image/png");
    const decoded = decodedOf(answer);
    if (decoded.kind !== "value") throw new Error(`expected a value frame, got ${decoded.kind}`);
    expect(decoded.shown.image).toMatchObject({
      format: "PNG",
      dtype: "uint16",
      width: 640,
      height: 480,
    });
    expect(answer.transfer).toEqual([decoded.shown.image.data.buffer]);
    expect(bitmaps).not.toHaveBeenCalled();
  });

  it("decodes an ordinary TIFF frame with image-js into a bitmap of its colors", async () => {
    await startSession();
    const tiff = tiffOf([10, 20, 30, 40, 50, 60], "uint8", 2, 1, {
      samplesPerPixel: 3,
      photometric: 2,
    });
    await fetchFrames([{ frameIndex: 0, contentType: "image/tiff", body: tiff }]);
    const answer = await decodeFrame({ fileName: "000000.tif" }, "image/tiff");
    expect(bitmaps).toHaveBeenCalledTimes(1);
    const [source] = bitmaps.mock.calls[0];
    expect(source).toBeInstanceOf(FakeImageData);
    const imageData = source as unknown as FakeImageData;
    expect(Array.from(imageData.data)).toEqual([10, 20, 30, 255, 40, 50, 60, 255]);
    expect([imageData.width, imageData.height]).toEqual([2, 1]);
    const decoded = decodedOf(answer);
    if (decoded.kind !== "ordinary")
      throw new Error(`expected an ordinary frame, got ${decoded.kind}`);
    expect(decoded.fileFormat).toBe("TIFF");
    const bitmap = decoded.bitmap as unknown as FakeBitmap;
    expect(bitmap.source).toBe(source);
    expect(answer.transfer).toEqual([bitmap]);
  });

  it("says why a frame cannot show, as the Workspace says it of a still image", async () => {
    await startSession();
    const tiff = tiffOf(new Array(12).fill(0.5), "float32", 2, 2, {
      samplesPerPixel: 3,
      photometric: 2,
    });
    await fetchFrames([{ frameIndex: 0, contentType: "image/tiff", body: tiff }]);
    const answer = await decodeFrame({ fileName: "000000.tif" }, "image/tiff");
    const still = await readValueImage(tiff, "000000.tif");
    if (still.kind !== "unshowable") throw new Error("a color TIFF of floats cannot show");
    expect(decodedOf(answer)).toEqual({
      kind: "unshowable",
      reason: still.reason,
      fileFormat: "TIFF",
    });
    expect(answer.transfer).toEqual([]);
    expect(bitmaps).not.toHaveBeenCalled();
  });

  it("says that a frame that the browser's decoder refuses cannot be decoded, and names its file, as the Workspace says it of a still image", async () => {
    await startSession();
    const jpeg = fixtureBytes(FILE_FIXTURES.jpeg);
    const rgb = pngOf([200, 100, 0, 0, 100, 200], 2, 1, { bitDepth: 8, colorType: 2 });
    await fetchFrames([
      { frameIndex: 0, contentType: "image/jpeg", body: jpeg },
      { frameIndex: 1, contentType: "image/png", body: rgb },
    ]);
    const why = "The source image could not be decoded.";
    bitmaps.mockImplementation(() => Promise.reject(new DOMException(why, "InvalidStateError")));
    for (const [frameIndex, fileName, mimeType, fileFormat] of [
      [0, "000000.jpg", "image/jpeg", "other"],
      [1, "000001.png", "image/png", "PNG"],
    ] as const) {
      const answer = await decodeFrame({ frameIndex, fileName }, mimeType);
      expect(answer.message).toMatchObject({ ok: true, type: "decodeFrame", missing: false });
      expect(decodedOf(answer)).toEqual({
        kind: "unshowable",
        reason: `'${fileName}' cannot be decoded: ${why}`,
        fileFormat,
      });
      expect(answer.transfer).toEqual([]);
    }

    // A worker with no decoder at all still fails its decodes.
    vi.stubGlobal("createImageBitmap", undefined);
    const { message } = await decodeFrame({ fileName: "000000.jpg" }, "image/jpeg");
    expect(message).toMatchObject({
      ok: false,
      type: "decodeFrame",
      error: "createImageBitmap is not available in worker scope.",
    });
  });

  it("answers that a frame that it does not hold is missing", async () => {
    await startSession();
    const { message } = await decodeFrame({ frameIndex: 9 }, "image/png");
    expect(message).toMatchObject({ ok: true, type: "decodeFrame", missing: true });
  });

  it("keeps the frames in its memory where the browser gives no file system, and decodes them from there", async () => {
    vi.stubGlobal("navigator", {});
    await startSession();
    const jpeg = fixtureBytes(FILE_FIXTURES.jpeg);
    const { message } = await fetchFrames([
      { frameIndex: 0, contentType: "image/jpeg", body: jpeg },
    ]);
    expect(message).toMatchObject({ ok: true, frames: [{ frameIndex: 0, persisted: false }] });
    const answer = await decodeFrame({ fileName: "000000.jpg" }, "image/jpeg");
    const [source] = bitmaps.mock.calls[0];
    expect(base64Of(new Uint8Array(await (source as Blob).arrayBuffer()))).toBe(base64Of(jpeg));
    expect(decodedOf(answer)).toMatchObject({ kind: "ordinary", fileFormat: "other" });
    expect(opfs.paths()).toEqual([]);
  });
});

describe("the end of the frame worker's session", () => {
  const FRAME: FramePart = {
    frameIndex: 0,
    contentType: "image/jpeg",
    body: fixtureBytes(FILE_FIXTURES.jpeg),
  };

  it("removes the folder of its session, and answers once the write under way is done", async () => {
    await startSession();
    opfs.gates.close.close();
    const fetched = fetchFrames([FRAME]);
    await vi.waitFor(() => expect(opfs.gates.close.held).toBe(1));

    let ended = false;
    const end = scope.send({ type: "endSession" }).then((posted) => {
      ended = true;
      return posted;
    });
    await settle();
    expect(ended).toBe(false);
    expect(opfs.paths()).toContain(`${sessionFolder()}/${VIEW}/0.bin`);

    opfs.gates.close.open();
    expect((await end).message).toMatchObject({ ok: true, type: "endSession" });
    expect(opfs.paths()).toEqual(["pixano-video-cache/"]);
    // The frame of the session that ended is kept nowhere.
    expect((await fetched).message).toMatchObject({ ok: false, type: "fetchChunk" });
    const { message } = await decodeFrame({ frameIndex: 0 }, "image/jpeg");
    expect(message).toMatchObject({ ok: true, type: "decodeFrame", missing: true });
  });

  it("makes no folder again with a write that goes on after it", async () => {
    await startSession();
    opfs.gates.getDirectoryHandle.close();
    const fetched = fetchFrames([FRAME]);
    await vi.waitFor(() => expect(opfs.gates.getDirectoryHandle.held).toBe(1));

    const end = scope.send({ type: "endSession" });
    await settle();
    const madeBefore = opfs.made.length;
    opfs.gates.getDirectoryHandle.open();
    expect((await end).message).toMatchObject({ ok: true, type: "endSession" });
    await fetched;
    expect(opfs.made.slice(madeBefore)).toEqual([]);
    expect(opfs.paths()).toEqual(["pixano-video-cache/"]);
  });

  it("removes the folder of its session though a used-up quota stopped the writes", async () => {
    await startSession();
    opfs.failures.createWritable = new DOMException(
      "The quota has been exceeded.",
      "QuotaExceededError",
    );
    const { message } = await fetchFrames([FRAME]);
    expect(message).toMatchObject({ ok: true, frames: [{ frameIndex: 0, persisted: false }] });
    expect(decodedOf(await decodeFrame({ frameIndex: 0 }, "image/jpeg")).kind).toBe("ordinary");
    expect(opfs.paths()).toContain(`${sessionFolder()}/`);

    expect((await scope.send({ type: "endSession" })).message).toMatchObject({
      ok: true,
      type: "endSession",
    });
    expect(opfs.paths()).toEqual(["pixano-video-cache/"]);
  });

  it("leaves on disk the frames of another tab that shows the same record, in a session of the same number", async () => {
    // Every tab of the site shares its private file system, and counts its sessions from 1.
    vi.resetModules();
    const otherTab = new FakeWorkerScope();
    vi.stubGlobal("self", otherTab);
    await import("../videoFrameWorker");
    await startSession();
    const ownFolder = sessionFolder();
    await startSession(otherTab);
    const otherFolder = sessionFolders().find((folder) => folder !== ownFolder);
    expect(otherFolder).toBeDefined();
    for (const tab of [scope, otherTab]) {
      expect((await fetchFrames([FRAME], tab)).message).toMatchObject({
        ok: true,
        frames: [{ frameIndex: 0, persisted: true }],
      });
    }
    expect(opfs.fileAt(`${ownFolder}/${VIEW}/0.bin`)).toBeDefined();

    expect((await scope.send({ type: "endSession" })).message).toMatchObject({
      ok: true,
      type: "endSession",
    });
    expect(sessionFolders()).toEqual([otherFolder]);
    expect(opfs.fileAt(`${otherFolder}/${VIEW}/0.bin`)).toBeDefined();
    const answer = await decodeFrame({ fileName: "000000.jpg" }, "image/jpeg", otherTab);
    expect(answer.message).toMatchObject({ ok: true, type: "decodeFrame", missing: false });
    expect(decodedOf(answer).kind).toBe("ordinary");
  });

  it("answers when the worker holds no session", async () => {
    expect((await scope.send({ type: "endSession" })).message).toMatchObject({
      ok: true,
      type: "endSession",
    });
    expect(opfs.paths()).toEqual([]);
  });
});
