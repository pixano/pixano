/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The frame worker of the video workspace: it fetches the frames of a record's views, keeps them
 * still encoded, in the origin's private file system (OPFS) or else in its memory, and decodes
 * each one that the page asks for by what its file holds (DATA-64, `videoFrameDecoding.ts`). Its
 * messages are those of `videoFrameProtocol.ts`. It imports no store: a store imported here would
 * be a copy of its own, not the page's.
 */

import { nanoid } from "nanoid";

import { streamViewFrameBatch } from "../api/viewsApi";
import {
  FRAME_HEAD_BYTES,
  MEMORY_FALLBACK_MAX_BYTES,
  MEMORY_FALLBACK_MAX_ITEMS,
  SESSION_FOLDER_ID_LENGTH,
} from "../constants/videoFrameConstants";
import type { FrameFormatClass } from "../utils/videoFrameBudget";
import {
  frameFileFormatOf,
  frameReadingOf,
  readFrame,
  transferListOf,
  undecodableReasonOf,
} from "./videoFrameDecoding";
import type {
  DecodedFrame,
  DecodeFrameRequest,
  EndSessionRequest,
  FetchChunkFrameResult,
  FetchChunkRequest,
  FrameDecodeContext,
  FrameWorkerRequest,
  FrameWorkerResponse,
  InitSessionRequest,
  WithRequestId,
} from "./videoFrameProtocol";

const CACHE_ROOT_DIR_NAME = "pixano-video-cache";

function getErrorMessage(error: unknown): string {
  if (typeof error === "string") return error;
  if (error instanceof Error) return error.message;
  return "";
}

function isStorageQuotaLikeError(error: unknown): boolean {
  const message = getErrorMessage(error);
  if (error instanceof DOMException) {
    if (error.name === "QuotaExceededError") return true;
    if (error.name === "UnknownError" && /quota|storage|space|exceed/i.test(message)) return true;
    if (error.name === "InvalidStateError" && /quota|storage|space|exceed/i.test(message))
      return true;
  }
  return /storage quota|exceed(?:ed|s|ing)?.*quota|insufficient.*storage/i.test(message);
}

function isDirectoryHandle(value: unknown): value is FileSystemDirectoryHandle {
  return (
    value !== null &&
    typeof value === "object" &&
    "getDirectoryHandle" in value &&
    typeof value.getDirectoryHandle === "function"
  );
}

type SessionState = {
  datasetId: string;
  itemId: string;
};

class FrameDiskCache {
  private rootPromise: Promise<unknown> | null = null;
  private sessionDir = "";
  private frameWriteLocks = new Map<string, Promise<boolean>>();
  private cleanupQueue: Promise<void> = Promise.resolve();
  private diskCacheDisabled = false;

  private sanitizeSegment(value: string): string {
    return value.replace(/[^a-zA-Z0-9._-]/g, "_");
  }

  private disableDiskCache(): void {
    this.diskCacheDisabled = true;
    this.rootPromise = Promise.resolve(null);
  }

  private async getRoot(): Promise<FileSystemDirectoryHandle | null> {
    if (this.diskCacheDisabled) {
      return null;
    }

    const storage = typeof navigator === "undefined" ? undefined : navigator.storage;
    if (!storage || typeof storage.getDirectory !== "function") {
      return null;
    }

    if (this.rootPromise === null) {
      this.rootPromise = storage.getDirectory().catch((error) => {
        if (isStorageQuotaLikeError(error)) {
          this.disableDiskCache();
        }
        return null;
      });
    }

    const value = await this.rootPromise;
    return isDirectoryHandle(value) ? value : null;
  }

  /**
   * The folder of the frames of every session, to remove one from it: even once a used-up quota
   * stopped the writes (`disableDiskCache`), since the frames that it holds are what used it up.
   */
  private async getCacheRootToRemoveFrom(): Promise<FileSystemDirectoryHandle | null> {
    const storage = typeof navigator === "undefined" ? undefined : navigator.storage;
    if (!storage || typeof storage.getDirectory !== "function") return null;
    try {
      const root: unknown = await storage.getDirectory();
      if (!isDirectoryHandle(root)) return null;
      return await root.getDirectoryHandle(CACHE_ROOT_DIR_NAME);
    } catch {
      // No folder of frames: nothing to remove.
      return null;
    }
  }

  private async getCacheRoot(create: boolean): Promise<FileSystemDirectoryHandle | null> {
    const root = await this.getRoot();
    if (!root) return null;
    try {
      return await root.getDirectoryHandle(CACHE_ROOT_DIR_NAME, { create });
    } catch (error) {
      if (create && isStorageQuotaLikeError(error)) {
        this.disableDiskCache();
      }
      return null;
    }
  }

  private async waitForSessionWrites(sessionDir: string): Promise<void> {
    const pendingWrites = Array.from(this.frameWriteLocks.entries())
      .filter(([lockKey]) => lockKey.startsWith(`${sessionDir}/`))
      .map(([, writePromise]) =>
        writePromise.catch((error: unknown) => {
          console.warn("[VideoFrameWorker] Pending frame write failed:", error);
          return undefined;
        }),
      );

    if (pendingWrites.length > 0) {
      await Promise.all(pendingWrites);
    }
  }

  private enqueueSessionCleanup(sessionDir: string): void {
    if (!sessionDir) return;
    this.cleanupQueue = this.cleanupQueue
      .then(async () => {
        await this.waitForSessionWrites(sessionDir);
        const cacheRoot = await this.getCacheRootToRemoveFrom();
        if (!cacheRoot) return;
        try {
          await cacheRoot.removeEntry(sessionDir, { recursive: true });
        } catch {
          // No-op: directory may already be deleted.
        }
      })
      .catch((error: unknown) => {
        console.warn("[VideoFrameWorker] Session cleanup failed:", error);
      });
  }

  /**
   * Start the session of a record in a folder of its own: named after its dataset, its record and
   * its session, and a random name besides, since every tab of the site shares the origin's private
   * file system, and counts its sessions from the same numbers. So the folder that a worker removes
   * (`endSession`) never holds the frames of a video that another tab shows. `nanoid` draws it with
   * `crypto.getRandomValues`, which a worker has in a context that is not secure too.
   */
  async resetSession(datasetId: string, itemId: string, sessionToken: number): Promise<void> {
    const previousSessionDir = this.sessionDir;
    const ownName = nanoid(SESSION_FOLDER_ID_LENGTH);
    this.sessionDir = `${this.sanitizeSegment(datasetId)}__${this.sanitizeSegment(itemId)}__s${sessionToken}__${ownName}`;

    const cacheRoot = await this.getCacheRoot(true);
    if (!cacheRoot) return;

    try {
      await cacheRoot.getDirectoryHandle(this.sessionDir, { create: true });
    } catch (error) {
      if (isStorageQuotaLikeError(error)) {
        this.disableDiskCache();
        return;
      }
      throw error;
    }

    if (previousSessionDir && previousSessionDir !== this.sessionDir) {
      this.enqueueSessionCleanup(previousSessionDir);
    }
  }

  /**
   * End the session, before the worker is stopped: no write makes its folder again, since there
   * is no session any more (`writeFrame`), and its folder is removed from disk once the writes
   * under way are done. It resolves then.
   */
  async endSession(): Promise<void> {
    const sessionDir = this.sessionDir;
    this.sessionDir = "";
    this.enqueueSessionCleanup(sessionDir);
    await this.cleanupQueue;
  }

  private async getViewDir(
    viewName: string,
    create: boolean,
  ): Promise<FileSystemDirectoryHandle | null> {
    const sessionDir = this.sessionDir;
    if (!sessionDir) return null;
    const cacheRoot = await this.getCacheRoot(create);
    // A session that ended meanwhile is not made again (`endSession`).
    if (!cacheRoot || this.sessionDir !== sessionDir) return null;

    try {
      const session = await cacheRoot.getDirectoryHandle(sessionDir, { create });
      if (this.sessionDir !== sessionDir) return null;
      return await session.getDirectoryHandle(this.sanitizeSegment(viewName), { create });
    } catch (error) {
      if (create && isStorageQuotaLikeError(error)) {
        this.disableDiskCache();
      }
      return null;
    }
  }

  async writeFrame(viewName: string, frameIndex: number, frame: Blob): Promise<boolean> {
    if (!this.sessionDir) return false;

    const lockKey = `${this.sessionDir}/${viewName}/${frameIndex}`;
    const previous = this.frameWriteLocks.get(lockKey);

    const writePromise = (async () => {
      if (previous !== undefined) {
        try {
          await previous;
        } catch {
          // Continue; new write attempts can recover transient lock conflicts.
        }
      }

      for (let attempt = 0; attempt < 4; attempt++) {
        try {
          const viewDir = await this.getViewDir(viewName, true);
          if (!viewDir) return false;

          const fileHandle = await viewDir.getFileHandle(`${frameIndex}.bin`, { create: true });
          const writable = await fileHandle.createWritable();
          await writable.write(frame);
          await writable.close();
          return true;
        } catch (error) {
          const isWriteLockError =
            error instanceof DOMException && error.name === "NoModificationAllowedError";
          const isQuotaError = isStorageQuotaLikeError(error);

          if (isQuotaError) {
            this.disableDiskCache();
            return false;
          }

          if (!isWriteLockError || attempt === 3) {
            throw error;
          }

          await new Promise<void>((resolve) => {
            setTimeout(resolve, 20 * (attempt + 1));
          });
        }
      }

      return false;
    })();

    this.frameWriteLocks.set(lockKey, writePromise);
    let wrote = false;
    try {
      wrote = await writePromise;
    } finally {
      if (this.frameWriteLocks.get(lockKey) === writePromise) {
        this.frameWriteLocks.delete(lockKey);
      }
    }

    return wrote;
  }

  async readFrame(
    viewName: string,
    frameIndex: number,
    mimeType?: string,
  ): Promise<Blob | undefined> {
    if (this.diskCacheDisabled) return undefined;

    const viewDir = await this.getViewDir(viewName, false);
    if (!viewDir) return undefined;

    try {
      const fileHandle = await viewDir.getFileHandle(`${frameIndex}.bin`);
      const file = await fileHandle.getFile();
      if (mimeType && !file.type) {
        return file.slice(0, file.size, mimeType);
      }
      return file;
    } catch {
      return undefined;
    }
  }
}

const worker = self as unknown as {
  postMessage: (message: FrameWorkerResponse, transfer?: Transferable[]) => void;
  onmessage: ((event: MessageEvent<FrameWorkerRequest>) => void) | null;
};
const frameDiskCache = new FrameDiskCache();
let session: SessionState | null = null;
let sessionAbortController = new AbortController();
const chunkInflight = new Map<string, Promise<FetchChunkFrameResult[]>>();
type MemoryFallbackEntry = { blob: Blob; size: number };
const memoryFallback = new Map<string, MemoryFallbackEntry>();
let memoryFallbackBytes = 0;

function frameKey(viewName: string, frameIndex: number): string {
  return `${viewName}:${frameIndex}`;
}

function deleteMemoryFallbackEntry(key: string): void {
  const entry = memoryFallback.get(key);
  if (!entry) return;
  memoryFallback.delete(key);
  memoryFallbackBytes = Math.max(0, memoryFallbackBytes - entry.size);
}

function pushMemoryFallback(viewName: string, frameIndex: number, blob: Blob): void {
  const key = frameKey(viewName, frameIndex);
  deleteMemoryFallbackEntry(key);

  const nextSize = blob.size || 0;
  memoryFallback.set(key, { blob, size: nextSize });
  memoryFallbackBytes += nextSize;

  while (
    memoryFallback.size > MEMORY_FALLBACK_MAX_ITEMS ||
    memoryFallbackBytes > MEMORY_FALLBACK_MAX_BYTES
  ) {
    const oldest = memoryFallback.keys().next();
    if (oldest.done) break;
    deleteMemoryFallbackEntry(oldest.value);
  }
}

function postResponse(response: FrameWorkerResponse, transfer: Transferable[] = []): void {
  worker.postMessage(response, transfer);
}

function clearState(): void {
  sessionAbortController.abort();
  sessionAbortController = new AbortController();
  chunkInflight.clear();
  memoryFallback.clear();
  memoryFallbackBytes = 0;
}

async function handleInitSession(request: WithRequestId<InitSessionRequest>): Promise<void> {
  clearState();
  session = {
    datasetId: request.datasetId,
    itemId: request.itemId,
  };
  await frameDiskCache.resetSession(request.datasetId, request.itemId, request.sessionToken);
  postResponse({ requestId: request.requestId, ok: true, type: "initSession" });
}

async function handleFetchChunk(request: WithRequestId<FetchChunkRequest>): Promise<void> {
  if (!session) {
    throw new Error("Video frame session is not initialized.");
  }

  const chunkKey = `${request.viewName}:${request.startFrame}:${request.batchSize}`;
  const inflight = chunkInflight.get(chunkKey);
  if (inflight !== undefined) {
    const frames = await inflight;
    postResponse({ requestId: request.requestId, ok: true, type: "fetchChunk", frames });
    return;
  }

  const { datasetId, itemId } = session;
  const { signal } = sessionAbortController;
  const run = (async () => {
    const frames = new Map<number, FetchChunkFrameResult>();
    for await (const part of streamViewFrameBatch(
      datasetId,
      request.viewName,
      itemId,
      request.startFrame,
      request.batchSize,
      signal,
    )) {
      let persisted = false;
      try {
        persisted = await frameDiskCache.writeFrame(request.viewName, part.frameIndex, part.blob);
      } catch (error) {
        if (error instanceof DOMException && error.name === "AbortError") {
          throw error;
        }
      }
      // A frame whose session ended meanwhile is kept nowhere: it belongs to no session any more.
      signal.throwIfAborted();

      if (!persisted) {
        pushMemoryFallback(request.viewName, part.frameIndex, part.blob);
      } else {
        deleteMemoryFallbackEntry(frameKey(request.viewName, part.frameIndex));
      }

      frames.set(part.frameIndex, {
        frameIndex: part.frameIndex,
        mimeType: part.contentType,
        persisted,
      });
    }
    return Array.from(frames.values()).sort((a, b) => a.frameIndex - b.frameIndex);
  })();

  chunkInflight.set(chunkKey, run);
  try {
    const frames = await run;
    postResponse({ requestId: request.requestId, ok: true, type: "fetchChunk", frames });
  } finally {
    if (chunkInflight.get(chunkKey) === run) {
      chunkInflight.delete(chunkKey);
    }
  }
}

async function decodeFrameBlob(
  viewName: string,
  frameIndex: number,
  mimeType?: string,
): Promise<Blob | undefined> {
  const inMemory = memoryFallback.get(frameKey(viewName, frameIndex));
  if (inMemory) return inMemory.blob;
  return frameDiskCache.readFrame(viewName, frameIndex, mimeType);
}

function ensureBitmaps(): void {
  if (typeof createImageBitmap !== "function") {
    throw new Error("createImageBitmap is not available in worker scope.");
  }
}

function bitmapOf(source: ImageBitmapSource): Promise<ImageBitmap> {
  ensureBitmaps();
  return createImageBitmap(source);
}

/**
 * An ordinary frame, decoded by the browser's own decoder from its file, as before (UI-103). A file
 * that the decoder refuses, such as a damaged JPEG, is a frame that the app cannot show: its view
 * shows it blank, with a notice that names it, as the Workspace says it of a still image, and the
 * video plays on.
 *
 * @throws When the worker has no `createImageBitmap` at all.
 */
async function decodedByBrowser(
  blob: Blob,
  fileFormat: FrameFormatClass,
  frame: FrameDecodeContext,
): Promise<DecodedFrame> {
  ensureBitmaps();
  try {
    return { kind: "ordinary", bitmap: await createImageBitmap(blob), fileFormat };
  } catch (error) {
    const why = error instanceof Error ? error.message : String(error);
    return { kind: "unshowable", reason: undecodableReasonOf(frame.fileName, why), fileFormat };
  }
}

/**
 * A frame read whole (DATA-64): a value image with its numbers, an ordinary TIFF decoded here, or
 * a file that the app cannot show, and why (UI-103).
 */
async function decodedWhole(blob: Blob, frame: FrameDecodeContext): Promise<DecodedFrame> {
  const read = await readFrame(new Uint8Array(await blob.arrayBuffer()), frame);
  switch (read.kind) {
    case "value":
      return { kind: "value", shown: read.shown };
    case "unshowable":
      return { kind: "unshowable", reason: read.reason, fileFormat: read.fileFormat };
    case "rgba": {
      const bitmap = await bitmapOf(new ImageData(read.rgba, read.width, read.height));
      return { kind: "ordinary", bitmap, fileFormat: read.fileFormat };
    }
    case "browser":
      return decodedByBrowser(blob, read.fileFormat, frame);
  }
}

/**
 * Decode a frame by what its file holds (DATA-64): its first bytes say whether the browser's own
 * decoder gets its file, unread past them, as before, or whether the worker reads it whole.
 */
async function handleDecodeFrame(request: WithRequestId<DecodeFrameRequest>): Promise<void> {
  const { frame } = request;
  const blob = await decodeFrameBlob(frame.view, frame.frameIndex, request.mimeType);
  if (!blob) {
    postResponse({
      requestId: request.requestId,
      ok: true,
      type: "decodeFrame",
      missing: true,
    });
    return;
  }

  const head = new Uint8Array(await blob.slice(0, FRAME_HEAD_BYTES).arrayBuffer());
  const decoded =
    frameReadingOf(head, frame) === "browser"
      ? await decodedByBrowser(blob, frameFileFormatOf(head), frame)
      : await decodedWhole(blob, frame);
  const response: FrameWorkerResponse = {
    requestId: request.requestId,
    ok: true,
    type: "decodeFrame",
    missing: false,
    decoded,
  };
  postResponse(response, transferListOf(response));
}

/**
 * End the session before the page stops the worker: stop its fetches, keep none of its frames, and
 * remove its folder of frames from disk once the writes under way are done, then answer.
 */
async function handleEndSession(request: WithRequestId<EndSessionRequest>): Promise<void> {
  clearState();
  session = null;
  await frameDiskCache.endSession();
  postResponse({ requestId: request.requestId, ok: true, type: "endSession" });
}

worker.onmessage = (event: MessageEvent<FrameWorkerRequest>) => {
  const request = event.data;
  const requestType = request.type;

  void (async () => {
    try {
      if (requestType === "initSession") {
        await handleInitSession(request);
        return;
      }
      if (requestType === "fetchChunk") {
        await handleFetchChunk(request);
        return;
      }
      if (requestType === "decodeFrame") {
        await handleDecodeFrame(request);
        return;
      }
      if (requestType === "clearSession") {
        clearState();
        session = null;
        postResponse({ requestId: request.requestId, ok: true, type: "clearSession" });
        return;
      }
      if (requestType === "endSession") {
        await handleEndSession(request);
      }
    } catch (error) {
      const message = error instanceof Error ? error.message : String(error);
      postResponse({
        requestId: request.requestId,
        ok: false,
        type: requestType,
        error: message,
      });
    }
  })();
};
