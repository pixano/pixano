/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Client-side folder-layout preflight for raw-media imports.
 *
 * Mirrors the backend's media-only discovery (`media_only.py`) over the picked
 * FileList so layout problems surface BEFORE gigabytes upload, not after. The
 * rules must stay in lockstep with the backend: split vocabulary, one media
 * kind per folder, per-view subfolders matched by stem, snake_case view names,
 * and the `.npy` and TIFF files that a source of other media leaves out
 * (IO-143, `_arrays_left_out`).
 */

import { arrayVerdict, type ArrayVerdict } from "./arrayHeaders";
import { LEFT_OUT_SAMPLES } from "./wizardConstants";

/** What the user is building — maps 1:1 onto the backend workspace values. */
export type RawTask = "image" | "video" | "image_vqa" | "image_text_entity_linking";

/** On-disk media kinds the media-only importer scans. */
export type MediaFileKind = "image" | "video" | "text";

/** The images of the formats that hold pictures (mirrors `_ORDINARY_IMAGE_SUFFIXES`). */
export const ORDINARY_IMAGE_EXTENSIONS = [".jpg", ".jpeg", ".png", ".bmp", ".gif", ".webp"];

/**
 * The images that hold arrays: a `.npy`, and a TIFF under either of its extensions (mirrors
 * `ARRAY_SUFFIXES`, `src/pixano/datasets/value_images.py`). An import takes them as images
 * (IO-141), and a source of other media leaves out those that would change how it reads the
 * others (IO-143).
 */
export const ARRAY_EXTENSIONS = [".npy", ".tif", ".tiff"];

/** File extensions per media kind (mirrors `media_only.py` suffix sets). */
export const FILE_KIND_EXTENSIONS: Record<MediaFileKind, string[]> = {
  image: [...ORDINARY_IMAGE_EXTENSIONS, ...ARRAY_EXTENSIONS],
  video: [".mp4", ".avi", ".mov", ".mkv", ".webm", ".flv", ".vob"],
  text: [".txt", ".md"],
};

/** The media kinds each task imports (MEL pairs images with texts). */
export const TASK_FILE_KINDS: Record<RawTask, MediaFileKind[]> = {
  image: ["image"],
  video: ["video"],
  image_vqa: ["image"],
  image_text_entity_linking: ["image", "text"],
};

/** Split folder vocabulary (mirrors `_SPLIT_DIR_NAMES`). */
const SPLIT_DIR_NAMES = new Set([
  "train",
  "training",
  "val",
  "valid",
  "validation",
  "test",
  "testing",
]);

/** Classify a file name by extension (case-insensitive); null = not media. */
export function classifyMediaName(name: string): MediaFileKind | null {
  const lower = name.toLowerCase();
  for (const [kind, extensions] of Object.entries(FILE_KIND_EXTENSIONS)) {
    if (extensions.some((ext) => lower.endsWith(ext))) return kind as MediaFileKind;
  }
  return null;
}

/** True when a file name is that of an array: a `.npy` or a TIFF (case-insensitive). */
export function isArrayName(name: string): boolean {
  const lower = name.toLowerCase();
  return ARRAY_EXTENSIONS.some((extension) => lower.endsWith(extension));
}

function isOrdinaryImageName(name: string): boolean {
  const lower = name.toLowerCase();
  return ORDINARY_IMAGE_EXTENSIONS.some((extension) => lower.endsWith(extension));
}

/** True when a file belongs to the task's upload (drives the upload filter). */
export function matchesTask(name: string, task: RawTask): boolean {
  const kind = classifyMediaName(name);
  return kind !== null && TASK_FILE_KINDS[task].includes(kind);
}

/**
 * How the video task's source encodes its videos: video FILES (.mp4 …) or one
 * FOLDER of pre-extracted frame images per video. Detected by the preflight;
 * always "files" for the other tasks.
 */
export type RawVideoEncoding = "files" | "folders";

/** The upload filter, encoding-aware: frame-folder videos upload images, not videos. */
export function matchesUpload(name: string, task: RawTask, encoding: RawVideoEncoding): boolean {
  if (task !== "video") return matchesTask(name, task);
  const kind = classifyMediaName(name);
  return kind === (encoding === "folders" ? "image" : "video");
}

/** Mirror of the backend's `to_snake_case` (folder → view name). */
export function toSnakeCase(value: string): string {
  return value
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, "_")
    .replace(/_+/g, "_")
    .replace(/^_+|_+$/g, "");
}

export interface LayoutFinding {
  code: string;
  severity: "error" | "warning";
  message: string;
}

export interface LayoutView {
  name: string;
  kind: MediaFileKind;
  fileCount: number; // frame count in the folders encoding
  groupCount?: number; // video folders in this view (folders encoding only)
}

export interface LayoutSplit {
  name: string;
  recordCount: number;
}

/** What the preflight derived from the picked folder. */
export interface LayoutPreflight {
  views: LayoutView[];
  splits: LayoutSplit[];
  totalRecords: number;
  keptFiles: number;
  ignoredFiles: number;
  findings: LayoutFinding[];
  ok: boolean;
  encoding: RawVideoEncoding;
  /**
   * The `.npy` and TIFF files that the import leaves out (IO-143), by their path in the picked
   * folder: the wizard does not upload them.
   */
  leftOutArrays: string[];
}

interface KeptFile {
  path: string; // the file's path inside the picked folder, as the selection gives it
  segments: string[]; // path segments inside the picked folder, or inside its split
  kind: MediaFileKind;
}

/**
 * Derive the layout the backend will discover from the picked selection.
 *
 * `entries` are the files' paths inside the picked folder (the folder's own
 * name already stripped, as `splitFolderSelection` does). Only files matching
 * the task's media kinds are laid out — everything else is counted as
 * ignored, exactly like the upload filter drops it.
 *
 * `verdicts` gives, by its path, what the header of each array that
 * `preflightFolder` read says of it. A folder of arrays is judged on the first
 * of them whose header reads, in the order of the import: its `.npy` and TIFF
 * files are left out when that file is not an image (IO-143). A broken file
 * says nothing of the others, and a file without a verdict counts as an image.
 */
export function preflightLayout(
  entries: readonly { relPath: string }[],
  task: RawTask,
  verdicts: ReadonlyMap<string, ArrayVerdict> = new Map(),
): LayoutPreflight {
  const findings: LayoutFinding[] = [];
  const selection = selectMedia(entries, task);
  if (selection === null) {
    findings.push({
      code: "mixed_video_encodings",
      severity: "error",
      message:
        "The folder mixes video files and frame images; import either video files OR one folder " +
        "of frame images per video, not both.",
    });
    return result(null, 0, entries.length, findings, "files");
  }
  const { encoding, kept, ignoredFiles, wrongKindCounts } = selection;

  for (const [kind, count] of wrongKindCounts) {
    findings.push({
      code: "ignored_files",
      severity: "warning",
      message: `${count} ${kind} file${count === 1 ? "" : "s"} will not be uploaded for this task.`,
    });
  }

  if (!kept.length) {
    findings.push({
      code: "no_media_found",
      severity: "error",
      message: "The selected folder has no importable media files for this task.",
    });
    return result(null, kept.length, ignoredFiles, findings, encoding);
  }

  const leftOut = arraysLeftOut(kept, task, encoding, verdicts, findings);
  const read = kept.filter((file) => !leftOut.has(file.path));
  const discovery = discover(read, task, encoding, findings);
  if (discovery === null) {
    return result(null, read.length, ignoredFiles, findings, encoding, leftOut);
  }

  if (task === "image_text_entity_linking") {
    const textViews = discovery.views.filter((view) => view.kind === "text").length;
    const imageViews = discovery.views.filter((view) => view.kind === "image").length;
    if (textViews !== 1 || imageViews < 1) {
      findings.push({
        code: "mel_needs_image_and_text",
        severity: "error",
        message:
          "Image–text linking needs one text folder and at least one image folder " +
          "(e.g. image/ + text/), with files matched by name.",
      });
    }
  }

  return result(discovery, read.length, ignoredFiles, findings, encoding, leftOut);
}

/**
 * The `.npy` and TIFF files whose headers the preflight reads: the files of each folder of arrays
 * that the import judges (IO-143, `_arrays_left_out`), each folder in the order of the import. The
 * preflight reads those of a folder in this order, up to the first whose header reads.
 */
export function arraysToJudge(entries: readonly { relPath: string }[], task: RawTask): string[][] {
  const selection = selectMedia(entries, task);
  if (selection === null) return [];
  return arrayFolders(selection.kept).folders.map((group) => group.files.map((file) => file.path));
}

/**
 * Preflight a picked folder: read the headers of the `.npy` and TIFF files of each folder of
 * arrays that the import judges, up to the first that reads, then lay the folder out as
 * `preflightLayout` does.
 *
 * The import judges such folders within the bound of its probes (IO-18). The preflight judges
 * them all, and the wizard uploads none of the arrays it leaves out: the server receives no folder
 * of them whose first file that the browser reads is not an image. It uploads every file of a
 * folder that it keeps, a broken one too, which the import refuses (IO-142).
 */
export async function preflightFolder(
  entries: readonly { relPath: string; file: Blob }[],
  task: RawTask,
): Promise<LayoutPreflight> {
  const files = new Map(entries.map((entry) => [entry.relPath, entry.file]));
  const verdicts = new Map<string, ArrayVerdict>();
  await Promise.all(
    arraysToJudge(entries, task).map(async (paths) => {
      // The folders at once, the files of each one after the other, up to the first that reads.
      for (const path of paths) {
        const file = files.get(path);
        if (file === undefined) return; // never: the paths are those of the entries
        const verdict = await arrayVerdict(file, nameOf(path));
        verdicts.set(path, verdict);
        if (verdict.kind !== "broken") return;
      }
    }),
  );
  return preflightLayout(entries, task, verdicts);
}

/** One view's tally within a split (or aggregated across splits). */
interface SplitView {
  kind: MediaFileKind;
  fileCount: number;
  groupCount?: number;
}

/**
 * One split's views, its record count, and how it reads each file or folder of frames: its record,
 * its view and its path, joined by `READING_SEPARATOR`.
 */
interface SplitDiscovery {
  views: Map<string, SplitView>;
  recordCount: number;
  readings: string[];
}

/** What a discovery found, and how it reads each file: by split, record, view and path. */
interface Discovery {
  views: LayoutView[];
  splits: LayoutSplit[];
  totalRecords: number;
  readings: Set<string>;
}

const READING_SEPARATOR = "\u0000";

function reading(...parts: string[]): string {
  return parts.join(READING_SEPARATOR);
}

/** The files the task lays out, after the video encoding is told; null when it mixes both encodings. */
function selectMedia(
  entries: readonly { relPath: string }[],
  task: RawTask,
): {
  encoding: RawVideoEncoding;
  kept: KeptFile[];
  ignoredFiles: number;
  wrongKindCounts: Map<MediaFileKind, number>;
} | null {
  const encoding = detectVideoEncoding(entries, task);
  if (encoding === null) return null;
  const allowed: MediaFileKind[] =
    task === "video" && encoding === "folders" ? ["image"] : TASK_FILE_KINDS[task];
  const kept: KeptFile[] = [];
  let ignoredFiles = 0;
  const wrongKindCounts = new Map<MediaFileKind, number>();

  for (const entry of entries) {
    const segments = entry.relPath.split("/").filter(Boolean);
    if (!segments.length || segments.some((segment) => segment.startsWith("."))) {
      ignoredFiles += 1; // hidden segments mirror the backend's dot-dir skip
      continue;
    }
    const kind = classifyMediaName(segments[segments.length - 1]);
    if (kind === null) {
      ignoredFiles += 1;
      continue;
    }
    if (!allowed.includes(kind)) {
      ignoredFiles += 1;
      wrongKindCounts.set(kind, (wrongKindCounts.get(kind) ?? 0) + 1);
      continue;
    }
    kept.push({ path: entry.relPath, segments, kind });
  }
  return { encoding, kept, ignoredFiles, wrongKindCounts };
}

/**
 * Discover the layout of the files, as the backend's `_discover` does: the splits, the views of
 * each, and how it reads each file. Null on a blocking error, which lands in `findings`.
 */
function discover(
  files: readonly KeptFile[],
  task: RawTask,
  encoding: RawVideoEncoding,
  findings: LayoutFinding[],
): Discovery | null {
  // Split detection at the root (all-or-none, like the backend).
  const rootDirs = new Map<string, KeptFile[]>();
  const rootFiles: KeptFile[] = [];
  for (const file of files) {
    if (file.segments.length === 1) rootFiles.push(file);
    else group(rootDirs, file.segments[0], file);
  }
  const splitLike = [...rootDirs.keys()].filter((dir) => SPLIT_DIR_NAMES.has(dir.toLowerCase()));
  if (splitLike.length && splitLike.length !== rootDirs.size) {
    findings.push({
      code: "ambiguous_media_layout",
      severity: "error",
      message:
        "Folders mix split names (train/val/test) with other media folders; " +
        "use only split folders, or only view folders.",
    });
    return null;
  }
  const usesSplits = splitLike.length > 0;
  if (usesSplits && rootFiles.length) {
    findings.push({
      code: "files_outside_splits",
      severity: "warning",
      message:
        `${rootFiles.length} file${rootFiles.length === 1 ? "" : "s"} at the folder root ` +
        "are ignored because the folder has split subfolders.",
    });
  }

  const splitInputs: { name: string; files: KeptFile[] }[] = usesSplits
    ? [...rootDirs.entries()]
        .sort(([left], [right]) => left.localeCompare(right))
        .map(([name, splitFiles]) => ({
          name,
          files: splitFiles.map((file) => ({ ...file, segments: file.segments.slice(1) })),
        }))
    : [{ name: "default", files: [...files] }];

  const splits: LayoutSplit[] = [];
  let referenceViews: Map<string, SplitView> | null = null;
  const viewTotals = new Map<string, SplitView>();
  const readings = new Set<string>();

  for (const split of splitInputs) {
    const splitViews =
      encoding === "folders"
        ? framesSplitLayout(split.name, split.files, findings)
        : splitLayout(split.name, split.files, task, findings);
    if (splitViews === null) return null;
    if (referenceViews === null) {
      referenceViews = splitViews.views;
    } else if (!sameViewSets(referenceViews, splitViews.views)) {
      findings.push({
        code: "inconsistent_split_views",
        severity: "error",
        message:
          `Split '${split.name}' implies different views than the other splits; ` +
          "make every split's folders identical.",
      });
      return null;
    }
    for (const [name, view] of splitViews.views) {
      const total = viewTotals.get(name) ?? { kind: view.kind, fileCount: 0, groupCount: 0 };
      total.fileCount += view.fileCount;
      total.groupCount = (total.groupCount ?? 0) + (view.groupCount ?? 0);
      viewTotals.set(name, total);
    }
    for (const splitReading of splitViews.readings) readings.add(reading(split.name, splitReading));
    splits.push({ name: split.name, recordCount: splitViews.recordCount });
  }

  const views: LayoutView[] = [...viewTotals.entries()].map(([name, view]) => ({
    name,
    kind: view.kind,
    fileCount: view.fileCount,
    ...(encoding === "folders" ? { groupCount: view.groupCount ?? 0 } : {}),
  }));
  const totalRecords = splits.reduce((sum, split) => sum + split.recordCount, 0);
  return { views, splits, totalRecords, readings };
}

/**
 * The video task's source encoding: "files" (video files), "folders" (only
 * frame images), or null when the selection mixes both — a blocking error.
 * Always "files" for the other tasks. A `.npy` or a TIFF beside video files
 * is no frame: it changes nothing of how the videos import (IO-143).
 */
function detectVideoEncoding(
  entries: readonly { relPath: string }[],
  task: RawTask,
): RawVideoEncoding | null {
  if (task !== "video") return "files";
  let videos = 0;
  let pictures = 0;
  let arrays = 0;
  for (const entry of entries) {
    const segments = entry.relPath.split("/").filter(Boolean);
    if (!segments.length || segments.some((segment) => segment.startsWith("."))) continue;
    const name = segments[segments.length - 1];
    const kind = classifyMediaName(name);
    if (kind === "video") videos += 1;
    else if (kind === "image" && isArrayName(name)) arrays += 1;
    else if (kind === "image") pictures += 1;
  }
  if (videos > 0 && pictures > 0) return null;
  if (videos > 0) return "files";
  return pictures + arrays > 0 ? "folders" : "files";
}

/** One split's views + record count, or null on a blocking ambiguity. */
function splitLayout(
  splitName: string,
  files: KeptFile[],
  task: RawTask,
  findings: LayoutFinding[],
): SplitDiscovery | null {
  const where = splitName === "default" ? "the folder" : `'${splitName}/'`;
  const direct = files.filter((file) => file.segments.length === 1);
  const inDirs = files.filter((file) => file.segments.length > 1);

  if (direct.length && inDirs.length) {
    findings.push({
      code: "ambiguous_media_layout",
      severity: "error",
      message:
        `Media files sit both directly in ${where} and inside subfolders; ` +
        "move them all into view folders, or all at one level.",
    });
    return null;
  }

  if (!inDirs.length) {
    // Flat folder: one view named after the sole media kind.
    const kind = soleKind(direct, where, task, findings);
    if (kind === null) return null;
    const keys = direct.map((file) => stemOf(file.segments));
    if (!uniqueStems(keys, where, findings)) return null;
    return {
      views: new Map([[kind, { kind, fileCount: direct.length }]]),
      recordCount: direct.length,
      readings: direct.map((file, index) => reading(keys[index], kind, file.segments.join("/"))),
    };
  }

  // Per-view subfolders, stem-matched into records.
  const byDir = new Map<string, KeptFile[]>();
  for (const file of inDirs) group(byDir, file.segments[0], file);
  const views = new Map<string, { kind: MediaFileKind; fileCount: number }>();
  const keysByView = new Map<string, Set<string>>();
  const namedDirs = new Map<string, string>();
  const readings: string[] = [];
  for (const [dir, dirFiles] of [...byDir.entries()].sort(([left], [right]) =>
    left.localeCompare(right),
  )) {
    const kind = soleKind(dirFiles, `'${dir}/'`, task, findings);
    if (kind === null) return null;
    const name = toSnakeCase(dir);
    if (views.has(name)) {
      findings.push({
        code: "view_name_collision",
        severity: "error",
        message: `Folders '${namedDirs.get(name)}' and '${dir}' both map to view '${name}'; rename one.`,
      });
      return null;
    }
    if (SPLIT_DIR_NAMES.has(name)) {
      findings.push({
        code: "view_name_reserved",
        severity: "error",
        message: `View folder '${dir}' collides with the split names (train/val/test…); rename it.`,
      });
      return null;
    }
    const keys = dirFiles.map((file) => stemOf(file.segments.slice(1)));
    if (!uniqueStems(keys, `'${dir}/'`, findings)) return null;
    views.set(name, { kind, fileCount: dirFiles.length });
    keysByView.set(name, new Set(keys));
    namedDirs.set(name, dir);
    dirFiles.forEach((file, index) =>
      readings.push(reading(keys[index], name, file.segments.join("/"))),
    );
  }

  const allKeys = new Set<string>();
  for (const keys of keysByView.values()) for (const key of keys) allKeys.add(key);
  let missing = 0;
  for (const keys of keysByView.values()) missing += allKeys.size - keys.size;
  if (missing > 0) {
    findings.push({
      code: "missing_view_file",
      severity: "warning",
      message:
        `${missing} record${missing === 1 ? " is" : "s are"} missing a file in one of the views ` +
        "(matched by file name); those views are omitted for those records.",
    });
  }
  return { views, recordCount: allKeys.size, readings };
}

/**
 * A frame-folders split: video/frame*.jpg (single view) or view/video/frame*.jpg.
 * Mirrors the backend's `_frames_split_views` exactly.
 */
function framesSplitLayout(
  splitName: string,
  files: KeptFile[],
  findings: LayoutFinding[],
): SplitDiscovery | null {
  const where = splitName === "default" ? "the folder" : `'${splitName}/'`;
  const depths = [...new Set(files.map((file) => file.segments.length))].sort();
  if (depths.includes(1)) {
    findings.push({
      code: "frames_folder_required",
      severity: "error",
      message:
        `Frame images sit directly in ${where}; put each video's frames in its own folder ` +
        "(video_name/frame.jpg, or view_name/video_name/frame.jpg for several views).",
    });
    return null;
  }
  if (!(depths.length === 1 && (depths[0] === 2 || depths[0] === 3))) {
    findings.push({
      code: "frames_depth_mismatch",
      severity: "error",
      message:
        `${where} must use ONE shape: video folders directly (single view) or one extra ` +
        "view-folder level (several views) — not a mixture or deeper nesting.",
    });
    return null;
  }

  if (depths[0] === 2) {
    const frameNames = new Map<string, string[]>();
    for (const file of files) group(frameNames, file.segments[0], file.segments[1]);
    warnLexicographicOrder(frameNames, findings);
    reportDuplicateFrames(frameNames, findings);
    return {
      views: new Map([
        ["video", { kind: "image", fileCount: files.length, groupCount: frameNames.size }],
      ]),
      recordCount: frameNames.size,
      readings: [...frameNames.keys()].map((video) => reading(video, "video", video)),
    };
  }

  // Depth 3: top-level folders are views, second-level folders are videos.
  const byView = new Map<string, KeptFile[]>();
  for (const file of files) group(byView, file.segments[0], file);
  const views = new Map<string, SplitView>();
  const videosByView = new Map<string, Set<string>>();
  const namedDirs = new Map<string, string>();
  const frameNames = new Map<string, string[]>();
  const readings: string[] = [];
  for (const [dir, dirFiles] of [...byView.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    const name = toSnakeCase(dir);
    if (views.has(name)) {
      findings.push({
        code: "view_name_collision",
        severity: "error",
        message: `Folders '${namedDirs.get(name)}' and '${dir}' both map to view '${name}'; rename one.`,
      });
      return null;
    }
    if (SPLIT_DIR_NAMES.has(name)) {
      findings.push({
        code: "view_name_reserved",
        severity: "error",
        message: `View folder '${dir}' collides with the split names (train/val/test…); rename it.`,
      });
      return null;
    }
    const videos = new Set(dirFiles.map((file) => file.segments[1]));
    for (const file of dirFiles) {
      group(frameNames, `${dir}/${file.segments[1]}`, file.segments[2]);
    }
    views.set(name, { kind: "image", fileCount: dirFiles.length, groupCount: videos.size });
    videosByView.set(name, videos);
    namedDirs.set(name, dir);
    for (const video of videos) readings.push(reading(video, name, `${dir}/${video}`));
  }
  warnLexicographicOrder(frameNames, findings);
  reportDuplicateFrames(frameNames, findings);

  const allVideos = new Set<string>();
  for (const videos of videosByView.values()) for (const video of videos) allVideos.add(video);
  let missing = 0;
  for (const videos of videosByView.values()) missing += allVideos.size - videos.size;
  if (missing > 0) {
    findings.push({
      code: "missing_view_file",
      severity: "warning",
      message:
        `${missing} video${missing === 1 ? " is" : "s are"} missing in one of the views ` +
        "(matched by folder name); those views are omitted for those videos.",
    });
  }
  return { views, recordCount: allVideos.size, readings };
}

/** Warn ONCE when unpadded numeric frame names will not sort in numeric order. */
function warnLexicographicOrder(
  frameNames: Map<string, string[]>,
  findings: LayoutFinding[],
): void {
  for (const [folder, names] of frameNames) {
    const plain = [...names].sort();
    const numeric = [...names].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
    const divergence = plain.findIndex((name, index) => name !== numeric[index]);
    if (divergence !== -1) {
      findings.push({
        code: "frame_order_lexicographic",
        severity: "warning",
        message:
          `In '${folder}/', '${plain[divergence]}' sorts before '${numeric[divergence]}' — frames ` +
          "import in plain alphabetical order; zero-pad frame numbers if that is not the intent.",
      });
      return;
    }
  }
}

/**
 * A `.npy` and a TIFF of one name in a folder of frames would make one frame twice: an error
 * (mirrors `_report_duplicate_frames`, IO-143). A folder of frames of other formats keeps its
 * frames as before, and the arrays beside them are no frames.
 */
function reportDuplicateFrames(frameNames: Map<string, string[]>, findings: LayoutFinding[]): void {
  for (const [folder, names] of frameNames) {
    if (names.some(isOrdinaryImageName)) continue;
    const seen = new Set<string>();
    for (const name of [...names].sort(compareText)) {
      const stem = stemOfName(name);
      if (seen.has(stem)) {
        findings.push({
          code: "duplicate_view_stem",
          severity: "error",
          message: `'${stem}' appears with several extensions among the frames of '${folder}/'; frame names must be unique.`,
        });
        return;
      }
      seen.add(stem);
    }
  }
}

function soleKind(
  files: KeptFile[],
  where: string,
  task: RawTask,
  findings: LayoutFinding[],
): MediaFileKind | null {
  const kinds = [...new Set(files.map((file) => file.kind))].sort();
  if (kinds.length === 1) return kinds[0];
  const hint =
    task === "image_text_entity_linking"
      ? " For image–text linking, put images and texts in separate view folders (image/ + text/)."
      : "";
  findings.push({
    code: "mixed_media_kinds",
    severity: "error",
    message: `${where} mixes ${kinds.join(" and ")} files; keep one media kind per folder.${hint}`,
  });
  return null;
}

function uniqueStems(keys: string[], where: string, findings: LayoutFinding[]): boolean {
  const seen = new Set<string>();
  const duplicates = new Set<string>();
  for (const key of keys) {
    if (seen.has(key)) duplicates.add(key);
    seen.add(key);
  }
  if (!duplicates.size) return true;
  const sample = [...duplicates][0];
  findings.push({
    code: "duplicate_view_stem",
    severity: "error",
    message: `'${sample}' appears with several extensions under ${where}; file names must be unique per view.`,
  });
  return false;
}

/** The stem-match key: the path inside the view folder, without the extension. */
function stemOf(segments: string[]): string {
  const path = segments.join("/");
  const dot = path.lastIndexOf(".");
  return dot > path.lastIndexOf("/") ? path.slice(0, dot) : path;
}

function sameViewSets(
  left: Map<string, { kind: MediaFileKind }>,
  right: Map<string, { kind: MediaFileKind }>,
): boolean {
  if (left.size !== right.size) return false;
  for (const [name, view] of left) {
    if (right.get(name)?.kind !== view.kind) return false;
  }
  return true;
}

function result(
  discovery: Discovery | null,
  keptFiles: number,
  ignoredFiles: number,
  findings: LayoutFinding[],
  encoding: RawVideoEncoding,
  leftOut: ReadonlySet<string> = new Set(),
): LayoutPreflight {
  return {
    views: discovery?.views ?? [],
    splits: discovery?.splits ?? [],
    totalRecords: discovery?.totalRecords ?? 0,
    keptFiles,
    ignoredFiles,
    findings,
    ok: !findings.some((finding) => finding.severity === "error"),
    encoding,
    leftOutArrays: [...leftOut].sort((left, right) =>
      comparePaths(left.split("/"), right.split("/")),
    ),
  };
}

// ---------------------------------------------------------------------------
// The arrays of a source of other media (IO-143, mirrors `_arrays_left_out`)
// ---------------------------------------------------------------------------

/** A folder of `.npy` and TIFF files that the import keeps or leaves out whole. */
interface ArrayFolder {
  /** Its path inside the picked folder: "" for the picked folder itself. */
  folder: string;
  /**
   * Its arrays, in the order of the import: the first whose header reads says whether the arrays
   * of the folder are images.
   */
  files: KeptFile[];
}

/** How a trial layout reads the files, and the errors that it finds (`_layout_trial`). */
interface LayoutTrial {
  readings: ReadonlySet<string>;
  errors: LayoutFinding[];
}

/**
 * The arrays of a source that also holds other media, as the import judges them (mirrors
 * `_arrays_left_out` and `_array_folders`): those whose folder holds images of another format,
 * and the others by folder, in the order of the import. A folder is the highest one below the
 * picked folder that holds arrays alone, else the folder that holds them, with its arrays alone.
 * None when the source holds no arrays, or arrays alone.
 */
function arrayFolders(kept: readonly KeptFile[]): {
  arrays: KeptFile[];
  beside: KeptFile[];
  folders: ArrayFolder[];
} {
  const arrays = kept.filter((file) => isArrayName(fileName(file)));
  if (!arrays.length || arrays.length === kept.length) {
    return { arrays: [], beside: [], folders: [] };
  }

  const foldersOfImages = new Set(
    kept.filter((file) => isOrdinaryImageName(fileName(file))).map(folderOf),
  );
  const beside = arrays.filter((file) => foldersOfImages.has(folderOf(file)));
  const holdingOthers = new Set<string>();
  for (const file of kept) {
    if (isArrayName(fileName(file))) continue;
    for (let depth = 0; depth < file.segments.length; depth++) {
      holdingOthers.add(file.segments.slice(0, depth).join("/"));
    }
  }
  const byFolder = new Map<string, KeptFile[]>();
  for (const array of arrays) {
    if (foldersOfImages.has(folderOf(array))) continue;
    let folder = array.segments.slice(0, -1);
    let parent = folder.slice(0, -1);
    // Climb while the parent is not the picked folder, and neither holds other media.
    while (
      parent.length &&
      !holdingOthers.has(folder.join("/")) &&
      !holdingOthers.has(parent.join("/"))
    ) {
      folder = parent;
      parent = folder.slice(0, -1);
    }
    group(byFolder, folder.join("/"), array);
  }
  const folders = [...byFolder.entries()]
    .map(([folder, files]) => ({ folder, files: [...files].sort(compareFiles) }))
    .sort((left, right) => comparePaths(splitPath(left.folder), splitPath(right.folder)));
  return { arrays, beside, folders };
}

/**
 * The `.npy` and TIFF files that a source of other media leaves out, named in warnings (IO-143):
 * those whose folder holds images of another format, the folders whose first array whose header
 * reads is not an image, and the folders that would change how the other media import.
 */
function arraysLeftOut(
  kept: readonly KeptFile[],
  task: RawTask,
  encoding: RawVideoEncoding,
  verdicts: ReadonlyMap<string, ArrayVerdict>,
  findings: LayoutFinding[],
): Set<string> {
  const { arrays, beside, folders } = arrayFolders(kept);
  if (!arrays.length) return new Set();
  if (beside.length) findings.push(besideImagesWarning(beside));
  const images = folders.filter((arrayFolder) => {
    const reason = whyNotImages(arrayFolder, verdicts);
    if (reason !== null) {
      findings.push({
        code: "arrays_not_images",
        severity: "warning",
        message:
          `The .npy and TIFF files of ${describeFolder(arrayFolder)} are left out, and not ` +
          `uploaded: they are not images (${reason}).`,
      });
    }
    return reason === null;
  });

  const trial = (leftOut: ReadonlySet<string>): LayoutTrial => {
    const trialFindings: LayoutFinding[] = [];
    const read = kept.filter((file) => !leftOut.has(file.path));
    const discovery = discover(read, task, encoding, trialFindings);
    const errors = trialFindings.filter((finding) => finding.severity === "error");
    if (discovery !== null && !errors.length && discovery.totalRecords === 0) {
      errors.push({ code: "no_media_found", severity: "error", message: "No media files." });
    }
    return { readings: discovery?.readings ?? new Set(), errors };
  };
  const all = new Set(arrays.map((file) => file.path));
  const taken = foldersKeepingTheLayout(all, images, trial, findings);
  const read = new Set(taken.flatMap((arrayFolder) => arrayFolder.files.map((file) => file.path)));
  return new Set([...all].filter((path) => !read.has(path)));
}

/**
 * Why the arrays of a folder are not images, judged on the first of them whose header reads, in
 * the order of the import (mirrors `_not_images`). Null when that file is an image or has no
 * verdict, or when every file is broken: the folder is then kept, and the import refuses each
 * broken file (IO-142).
 */
function whyNotImages(
  arrayFolder: ArrayFolder,
  verdicts: ReadonlyMap<string, ArrayVerdict>,
): string | null {
  for (const file of arrayFolder.files) {
    const verdict = verdicts.get(file.path);
    if (verdict?.kind === "broken") continue; // it says nothing of the others
    return verdict?.kind === "not_an_image" ? verdict.reason : null;
  }
  return null;
}

/**
 * The folders of arrays that do not change how the other media import, the others named in a
 * warning (mirrors `_arrays_keeping_the_layout`). They are tried together first, then, when the
 * layout changes with them, one at a time.
 */
function foldersKeepingTheLayout(
  arrays: ReadonlySet<string>,
  folders: readonly ArrayFolder[],
  trial: (leftOut: ReadonlySet<string>) => LayoutTrial,
  findings: LayoutFinding[],
): ArrayFolder[] {
  const without = trial(arrays);
  if (without.errors.length) return [...folders]; // the other media do not import without them either

  const changes = (taken: readonly ArrayFolder[]): string | null => {
    // A .npy and a TIFF of one name in one folder are an error of their own (duplicate_view_stem),
    // not a change of the layout: the trials keep one of each name.
    const byName = new Map<string, string>();
    for (const file of taken.flatMap((arrayFolder) => arrayFolder.files).sort(compareFiles)) {
      const key = reading(folderOf(file), stemOfName(fileName(file)));
      if (!byName.has(key)) byName.set(key, file.path);
    }
    const tried = new Set(byName.values());
    const withThem = trial(new Set([...arrays].filter((path) => !tried.has(path))));
    if (withThem.errors.length) return withThem.errors[0].message;
    const readsAlike = [...without.readings].every((each) => withThem.readings.has(each));
    return readsAlike ? null : "some of them would be read otherwise, or not at all";
  };

  if (changes(folders) === null) return [...folders];
  const kept: ArrayFolder[] = [];
  for (const arrayFolder of folders) {
    const why = changes([...kept, arrayFolder]);
    if (why === null) {
      kept.push(arrayFolder);
      continue;
    }
    findings.push({
      code: "arrays_change_layout",
      severity: "warning",
      message:
        `The .npy and TIFF files of ${describeFolder(arrayFolder)} are left out, and not ` +
        `uploaded: they would change how the other media import (${why.replace(/\.$/, "")}). ` +
        "Move them, or import them on their own.",
    });
  }
  return kept;
}

function besideImagesWarning(beside: readonly KeptFile[]): LayoutFinding {
  const advice = "Give the .npy and TIFF files a folder of their own to import them as a view.";
  if (beside.length === 1) {
    return {
      code: "array_beside_images",
      severity: "warning",
      message:
        `'${beside[0].path}' is left out, and not uploaded: its folder holds images of another ` +
        `format. ${advice}`,
    };
  }
  const named = beside
    .slice(0, LEFT_OUT_SAMPLES)
    .map((file) => `'${file.path}'`)
    .join(", ");
  const others =
    beside.length > LEFT_OUT_SAMPLES ? ` and ${beside.length - LEFT_OUT_SAMPLES} more` : "";
  return {
    code: "array_beside_images",
    severity: "warning",
    message:
      `${beside.length} .npy and TIFF files are left out, and not uploaded: their folders hold ` +
      `images of another format (${named}${others}). ${advice}`,
  };
}

function describeFolder(arrayFolder: ArrayFolder): string {
  return arrayFolder.folder ? `'${arrayFolder.folder}/'` : "the folder";
}

// ---------------------------------------------------------------------------
// Paths
// ---------------------------------------------------------------------------

function group<T>(groups: Map<string, T[]>, key: string, item: T): void {
  const items = groups.get(key);
  if (items) items.push(item);
  else groups.set(key, [item]);
}

function nameOf(path: string): string {
  return path.slice(path.lastIndexOf("/") + 1);
}

function fileName(file: KeptFile): string {
  return file.segments[file.segments.length - 1];
}

/** The path of the folder that holds a file, inside the picked folder: "" for the picked folder. */
function folderOf(file: KeptFile): string {
  return file.segments.slice(0, -1).join("/");
}

function splitPath(path: string): string[] {
  return path ? path.split("/") : [];
}

/** A file name without its last extension, as Python's `Path.stem`. */
function stemOfName(name: string): string {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(0, dot) : name;
}

function compareFiles(left: KeptFile, right: KeptFile): number {
  return comparePaths(left.segments, right.segments);
}

/**
 * Order two paths as Python orders them: part by part, so that `a/b.npy` comes before `a.npy`,
 * each part by its code points.
 */
function comparePaths(left: readonly string[], right: readonly string[]): number {
  for (let index = 0; index < Math.min(left.length, right.length); index++) {
    const order = compareText(left[index], right[index]);
    if (order !== 0) return order;
  }
  return left.length - right.length;
}

/** Order two texts by their code points, as Python does: JavaScript's `<` compares UTF-16 units. */
function compareText(left: string, right: string): number {
  const leftPoints = [...left];
  const rightPoints = [...right];
  for (let index = 0; index < Math.min(leftPoints.length, rightPoints.length); index++) {
    const order = leftPoints[index].codePointAt(0) - rightPoints[index].codePointAt(0);
    if (order !== 0) return order;
  }
  return leftPoints.length - rightPoints.length;
}
