/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The messages between the page (`lib/utils/videoOperations.ts`) and the frame worker
 * (`videoFrameWorker.ts`), typed once for both. Types only: the worker imports nothing of the page.
 *
 * Everything crosses `postMessage` by structured clone, which keeps numbers, `bigint`s and typed
 * arrays exactly, `BigUint64Array` and `BigInt64Array` included (DATA-66): the pixel values of a
 * view go to the worker as `readPixelValues` read them, and a value frame comes back with its
 * numbers in the typed array of its file's type, transferred, never converted. Nothing crosses as
 * JSON, through `Number()` or in a `Float64Array`, where 2^64 − 1 and 2^64 − 2 are one number.
 */

import type { FrameFormatClass } from "../utils/videoFrameBudget";
import type { ViewPixelValues } from "../valueImages/pixelValues";
import type { RecordedSize, ShownValueImage } from "../valueImages/shownValueImage";

// ─── Requests ───────────────────────────────────────────────────────────────────

/**
 * What the page tells the worker of a frame to decode: its row, and the pixel values of its view.
 * The worker decodes the frame by what its file holds (DATA-64), whatever the row says.
 */
export interface FrameDecodeContext {
  /** The logical name of its view. */
  readonly view: string;
  /** Its index in the video. */
  readonly frameIndex: number;
  /** The name of its file, as the notices name it (`imageFileName`). */
  readonly fileName: string;
  /** The size that its row records, or null when it records none, as 0 × 0 says (DATA-64). */
  readonly recorded: RecordedSize | null;
  /** The pixel values that its view declares (DATA-62), or null. */
  readonly pixelValues: ViewPixelValues | null;
}

/** Open the session of a record: the folder of its frames on disk. */
export interface InitSessionRequest {
  readonly type: "initSession";
  readonly datasetId: string;
  readonly itemId: string;
  readonly sessionToken: number;
}

/** Fetch frames of a view, `batchSize` of them from `startFrame`, and keep them still encoded. */
export interface FetchChunkRequest {
  readonly type: "fetchChunk";
  readonly viewName: string;
  readonly startFrame: number;
  readonly batchSize: number;
}

/** Decode a frame that a fetch kept. */
export interface DecodeFrameRequest {
  readonly type: "decodeFrame";
  readonly frame: FrameDecodeContext;
  /**
   * The type of the part that brought the frame (`FetchChunkFrameResult.mimeType`), which a frame
   * read back from disk lacks: the browser's decoder gets the frame's file with it, as before.
   */
  readonly mimeType?: string;
}

/** Forget the frames of the session, and keep its folder. */
export interface ClearSessionRequest {
  readonly type: "clearSession";
}

/**
 * End the session before the worker is stopped: stop its fetches, write no more frame, and remove
 * the folder of its frames from disk once the writes under way are done. The answer comes then.
 */
export interface EndSessionRequest {
  readonly type: "endSession";
}

/** A request, as the page writes it. */
export type FrameWorkerRequestPayload =
  | InitSessionRequest
  | FetchChunkRequest
  | DecodeFrameRequest
  | ClearSessionRequest
  | EndSessionRequest;

/** The kind of a request. */
export type FrameWorkerRequestType = FrameWorkerRequestPayload["type"];

/** A request with the number by which its answer comes back. */
export type WithRequestId<T> = T & { readonly requestId: number };

/** A request, as the worker receives it. */
export type FrameWorkerRequest = WithRequestId<FrameWorkerRequestPayload>;

// ─── Answers ────────────────────────────────────────────────────────────────────

/** A frame that a fetch kept, on disk or in the worker's memory. */
export interface FetchChunkFrameResult {
  readonly frameIndex: number;
  /** The type of the part that brought it, as the server names it. */
  readonly mimeType: string;
  /** Whether it is on disk (OPFS), rather than in the worker's memory only. */
  readonly persisted: boolean;
}

/**
 * What the worker made of the file of a frame (UI-93, UI-103): an ordinary image, decoded into a
 * bitmap; a value image, with its numbers as its file holds them, their statistics and the notices
 * of UI-108; or a file that the app cannot show, and why. `fileFormat` is the class of the format
 * that the first bytes of the file tell; a value image's is `shown.image.format`.
 */
export type DecodedFrame =
  | {
      readonly kind: "ordinary";
      readonly bitmap: ImageBitmap;
      readonly fileFormat: FrameFormatClass;
    }
  | { readonly kind: "value"; readonly shown: ShownValueImage }
  | {
      readonly kind: "unshowable";
      /** Why, in a message that names the file. */
      readonly reason: string;
      readonly fileFormat: FrameFormatClass;
    };

/** An answer of the worker. A frame that it keeps no more is `missing`: fetch it again. */
export type FrameWorkerResponse =
  | { readonly requestId: number; readonly ok: true; readonly type: "initSession" }
  | { readonly requestId: number; readonly ok: true; readonly type: "clearSession" }
  | { readonly requestId: number; readonly ok: true; readonly type: "endSession" }
  | {
      readonly requestId: number;
      readonly ok: true;
      readonly type: "fetchChunk";
      readonly frames: readonly FetchChunkFrameResult[];
    }
  | {
      readonly requestId: number;
      readonly ok: true;
      readonly type: "decodeFrame";
      readonly missing: true;
    }
  | {
      readonly requestId: number;
      readonly ok: true;
      readonly type: "decodeFrame";
      readonly missing: false;
      readonly decoded: DecodedFrame;
    }
  | {
      readonly requestId: number;
      readonly ok: false;
      readonly type: FrameWorkerRequestType;
      readonly error: string;
    };

/** An answer that the worker gives when it did what was asked. */
export type FrameWorkerSuccessResponse = Extract<FrameWorkerResponse, { ok: true }>;
