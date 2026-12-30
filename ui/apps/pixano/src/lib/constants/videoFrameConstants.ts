/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of the frames of the video workspace: how many of them, and how much of them, one
 * request asks for, the browser keeps decoded, downloads ahead and waits for (UI-104), and how the
 * playback buffers them.
 *
 * A weight is the bytes of the numbers of value images (DATA-59), one number per pixel: an ordinary
 * frame, such as a JPEG or an 8-bit PNG, weighs nothing, so a video of ordinary frames is asked
 * for, kept and downloaded by the number of its frames alone, as before UI-104. The bounds on the
 * weights are To-decide points of PM-217: UI-104 names none.
 */

import { MAX_VALUE_IMAGE_PIXELS } from "../valueImages/valueImageConstants";

/** The bytes of a kibibyte, of a mebibyte and of a gibibyte. */
export const KIB = 2 ** 10;
export const MIB = 2 ** 20;
export const GIB = 2 ** 30;

// ─── Requests ───────────────────────────────────────────────────────────────────

/**
 * The most frames of a view that one request asks for (`get_record_sframe_batch`), whatever they
 * weigh. A view whose frames weigh nothing is asked for in chunks of this many frames, aligned on
 * it, as before UI-104.
 */
export const NETWORK_BATCH_SIZE = 128;

/**
 * The most weight of value images that one request asks for (UI-104): 8 frames of 1920 × 1080
 * numbers of 4 bytes, the frames that the playback decodes ahead of the frame shown. The server
 * holds the files of a request and the answer that it joins from them, about twice this, where 128
 * such frames took 2 GB. A frame heavier than this alone is asked for alone.
 */
export const VALUE_FRAMES_REQUEST_MAX_BYTES = 64 * MIB;

/**
 * The most requests of a view whose frames weigh something that run at once (UI-104): at most 128
 * MiB of value images per view on the network, whatever the buffering and the prefetch ask for.
 */
export const VALUE_FRAME_REQUESTS_IN_FLIGHT_PER_VIEW = 2;

/**
 * The bytes of the widest number of a value image, a 64-bit one (DATA-62): what a number of a
 * `.npy` or a TIFF frame weighs until its view has shown one of them.
 */
export const WIDEST_NUMBER_BYTES = 8;

/** The bytes of the widest number of a PNG, a 16-bit one. */
export const WIDEST_PNG_NUMBER_BYTES = 2;

/**
 * The pixels that a frame weighs when its row records no size and its view has shown no file yet:
 * those of the largest value image that the browser decodes, so that it is asked for alone.
 */
export const UNKNOWN_FRAME_PIXELS = MAX_VALUE_IMAGE_PIXELS;

/**
 * The first bytes of a frame that tell how to decode it (DATA-64): its format, and for a PNG its
 * size and its type, which its IHDR chunk gives in its first 33 bytes.
 */
export const FRAME_HEAD_BYTES = 64;

// ─── Decoded frames ─────────────────────────────────────────────────────────────

/** The most frames that a view keeps decoded, whatever they weigh. */
export const BASE_MEMORY_CACHE_SIZE = 96;

/**
 * The most weight of value images that a view keeps decoded, besides the 96 frames that it keeps
 * whatever they weigh (UI-104): 16 frames of 1920 × 1080 numbers of 4 bytes, enough for the 11
 * frames that the playback decodes around the frame shown, at a sixth of the 0.8 GB that 96 of
 * them took.
 */
export const VALUE_FRAMES_DECODED_MAX_BYTES_PER_VIEW = 128 * MIB;

/**
 * The frames around the frame shown that the playback decodes ahead, so that the next frames show
 * at once: 2 before it and 8 after it.
 */
export const WARM_DECODE_BEHIND = 2;
export const WARM_DECODE_AHEAD = 8;

/**
 * The decoded frames that a view keeps pinned while the playback steps from one frame to the next:
 * the frame that it shows, and the frame that loads to show next. Where its weight bound holds
 * fewer frames than the playback decodes around the frame shown, the frames decoded ahead fit
 * beside these two.
 */
export const FRAMES_PINNED_WHILE_STEPPING = 2;

/**
 * The most weight of the crops of frames that the inspector, the entity cards and the relink menu
 * keep (UI-93), apart from the frames that the views keep decoded: the bytes of the numbers of a
 * value frame under each crop, and of the colors of an ordinary one, at the scale of its canvas.
 */
export const FRAME_CROPS_MAX_BYTES = 32 * MIB;

/**
 * The most crops of frames kept, whatever they weigh: a crop of a frame that cannot show, or of a
 * shape that lies outside its frame, weighs nothing.
 */
export const FRAME_CROPS_MAX_ENTRIES = 1024;

/**
 * The decodes that a crop asks of a frame that its view does not keep decoded: the first, and one
 * more when the worker's memory dropped the frame meanwhile, which is then asked for again.
 */
export const FRAME_CROP_DECODE_ATTEMPTS = 2;

/**
 * The side of the smallest image that a view of frames shows, in pixels: Canvas2D takes an image
 * of width or height 0 for one that failed to load, and `drawImage` refuses a canvas of that size.
 */
export const SMALLEST_FRAME_SIDE = 1;

// ─── Downloads ahead ────────────────────────────────────────────────────────────

/**
 * The most weight of the frames that the background download of a view whose frames weigh
 * something asks for, from frame 0 (UI-104): 129 frames of 1920 × 1080 numbers of 4 bytes, about 4
 * seconds at 30 frames per second. The frames past it are asked for as the playhead or a crop
 * reaches them. A view whose frames weigh nothing downloads all of them, as before.
 */
export const VALUE_FRAMES_BACKGROUND_MAX_BYTES_PER_VIEW = GIB;

/**
 * The chunks of a view that the playback asks for around the frame shown, besides the chunk that
 * holds it: the 2 chunks after it, and the one before it.
 */
export const PREFETCH_CHUNKS_AHEAD = 2;
export const PREFETCH_CHUNKS_BEHIND = 1;

/**
 * Where in the chunk of the frame shown the playback asks for the next chunks: a quarter into it,
 * the frame at 32 of a chunk of 128.
 */
export const PLAYBACK_PREFETCH_TRIGGER_FRACTION = 0.25;

/** The chunks after the chunk of the frame shown that the playback then asks for. */
export const PLAYBACK_EXTRA_PREFETCH_CHUNKS = 3;

// ─── The worker's memory ────────────────────────────────────────────────────────

/**
 * The most frames, and bytes of frames, that the frame worker keeps in its memory, still encoded,
 * when it cannot keep them on disk (OPFS). It drops its oldest frames first.
 */
export const MEMORY_FALLBACK_MAX_ITEMS = 768;
export const MEMORY_FALLBACK_MAX_BYTES = 256 * MIB;

/**
 * The characters of the random name that ends the folder of a session of the frame worker on disk,
 * 6 bits each: every tab of the site shares that disk, so that two tabs that show the same record
 * never share a folder, which the first to leave it would remove.
 */
export const SESSION_FOLDER_ID_LENGTH = 10;

/**
 * The most weight of value frames that the playback waits for ahead when the worker keeps them in
 * its memory only, shared among the views that do: half of that memory. The worker drops its
 * oldest frames first, so a frame waited for past it would be dropped before it shows.
 */
export const VALUE_FRAMES_MEMORY_BUFFER_BYTES = MEMORY_FALLBACK_MAX_BYTES / 2;

/**
 * How long the frame worker of a record that closes may take to remove its frames from disk
 * before it is stopped, in milliseconds.
 */
export const WORKER_RETIRE_TIMEOUT_MS = 5000;

// ─── Buffering ──────────────────────────────────────────────────────────────────

/**
 * The seconds of frames ahead under which the playback pauses to buffer, and up to which it then
 * buffers before it plays on.
 */
export const LOW_BUFFER_SECONDS = 0.8;
export const HIGH_BUFFER_SECONDS = 2.5;

/** The fewest and the most frames of each of the two. */
export const MIN_LOW_BUFFER_FRAMES = 2;
export const MIN_HIGH_BUFFER_FRAMES = 8;
export const MAX_LOW_BUFFER_FRAMES = 120;
export const MAX_HIGH_BUFFER_FRAMES = 240;

/** The shortest time of a frame that the buffering counts with, in milliseconds. */
export const MIN_FRAME_DURATION_MS = 1;

/** The milliseconds of a second. */
export const MS_PER_SECOND = 1000;
