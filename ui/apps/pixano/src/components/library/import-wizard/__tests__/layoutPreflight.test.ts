/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import type { ArrayVerdict } from "../arrayHeaders";
import {
  arraysToJudge,
  classifyMediaName,
  FILE_KIND_EXTENSIONS,
  isArrayName,
  matchesTask,
  matchesUpload,
  preflightFolder,
  preflightLayout,
  toSnakeCase,
  type LayoutPreflight,
} from "../layoutPreflight";
import { dataBytesOf, npyBytes, npyFile, npyHeader } from "./npyFiles";

const entries = (...paths: string[]) => paths.map((relPath) => ({ relPath }));

const codes = (layout: LayoutPreflight) => layout.findings.map((finding) => finding.code);

describe("classifyMediaName / matchesTask", () => {
  it("classifies by extension, case-insensitively", () => {
    expect(classifyMediaName("a.JPG")).toBe("image");
    expect(classifyMediaName("v.mp4")).toBe("video");
    expect(classifyMediaName("t.md")).toBe("text");
    expect(classifyMediaName("metadata.jsonl")).toBeNull();
    expect(classifyMediaName(".DS_Store")).toBeNull();
  });

  it("MEL keeps both images and texts; image keeps only images", () => {
    expect(matchesTask("a.jpg", "image_text_entity_linking")).toBe(true);
    expect(matchesTask("a.txt", "image_text_entity_linking")).toBe(true);
    expect(matchesTask("a.mp4", "image_text_entity_linking")).toBe(false);
    expect(matchesTask("a.txt", "image")).toBe(false);
  });
});

describe("toSnakeCase (mirrors the backend)", () => {
  it("lowercases and collapses non-alphanumerics", () => {
    expect(toSnakeCase("My-Left")).toBe("my_left");
    expect(toSnakeCase("Left Cam")).toBe("left_cam");
    expect(toSnakeCase("  left__cam  ")).toBe("left_cam");
  });
});

describe("preflightLayout — happy paths", () => {
  it("flat images: one view named after the kind", () => {
    const layout = preflightLayout(entries("a.jpg", "b.png", "notes.csv"), "image");
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([{ name: "image", kind: "image", fileCount: 2 }]);
    expect(layout.splits).toEqual([{ name: "default", recordCount: 2 }]);
    expect(layout.totalRecords).toBe(2);
    expect(layout.ignoredFiles).toBe(1);
  });

  it("per-view folders stem-match into records, missing stems warn", () => {
    const layout = preflightLayout(
      entries("left/a.jpg", "left/b.jpg", "right/a.jpg", "right/b.jpg", "right/c.jpg"),
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([
      { name: "left", kind: "image", fileCount: 2 },
      { name: "right", kind: "image", fileCount: 3 },
    ]);
    expect(layout.totalRecords).toBe(3);
    const warning = layout.findings.find((finding) => finding.code === "missing_view_file");
    expect(warning?.severity).toBe("warning");
  });

  it("split folders wrap either shape", () => {
    const layout = preflightLayout(
      entries("train/left/a.jpg", "train/right/a.jpg", "val/left/b.jpg", "val/right/b.jpg"),
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.splits).toEqual([
      { name: "train", recordCount: 1 },
      { name: "val", recordCount: 1 },
    ]);
    expect(layout.views.map((view) => view.name).sort()).toEqual(["left", "right"]);
  });

  it("MEL image/ + text/ folders pair up", () => {
    const layout = preflightLayout(
      entries("image/a.jpg", "image/b.jpg", "text/a.txt", "text/b.txt"),
      "image_text_entity_linking",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([
      { name: "image", kind: "image", fileCount: 2 },
      { name: "text", kind: "text", fileCount: 2 },
    ]);
    expect(layout.totalRecords).toBe(2);
  });

  it("nested paths inside a view participate in the stem key", () => {
    const layout = preflightLayout(entries("left/sub/a.jpg", "right/sub/a.jpg"), "image");
    expect(layout.ok).toBe(true);
    expect(layout.totalRecords).toBe(1);
  });
});

describe("preflightLayout — blocking errors (mirror media_only.py)", () => {
  it("mixed media kinds in one folder", () => {
    const layout = preflightLayout(
      entries("pair1/a.jpg", "pair1/a.txt"),
      "image_text_entity_linking",
    );
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("mixed_media_kinds");
    // the MEL restructure hint rides on the message
    const finding = layout.findings.find((item) => item.code === "mixed_media_kinds");
    expect(finding?.message).toContain("separate view folders");
  });

  it("per-record MEL folders are detected and blocked", () => {
    const layout = preflightLayout(
      entries("rec1/a.jpg", "rec1/a.txt", "rec2/b.jpg", "rec2/b.txt"),
      "image_text_entity_linking",
    );
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("mixed_media_kinds");
  });

  it("split names mixed with view folders", () => {
    const layout = preflightLayout(entries("train/a.jpg", "extra/b.jpg"), "image");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("ambiguous_media_layout");
  });

  it("media directly in the folder AND inside subfolders", () => {
    const layout = preflightLayout(entries("root.jpg", "left/a.jpg"), "image");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("ambiguous_media_layout");
  });

  it("snake_case view-folder collision", () => {
    const layout = preflightLayout(entries("Left Cam/a.jpg", "left_cam/a.jpg"), "image");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("view_name_collision");
  });

  it("view folder named like a split", () => {
    const layout = preflightLayout(
      entries("train/test/a.jpg", "train/left/a.jpg", "val/test/a.jpg", "val/left/a.jpg"),
      "image",
    );
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("view_name_reserved");
  });

  it("inconsistent views across splits", () => {
    const layout = preflightLayout(
      entries("train/left/a.jpg", "train/right/a.jpg", "val/left/b.jpg"),
      "image",
    );
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("inconsistent_split_views");
  });

  it("duplicate stems inside one view", () => {
    const flat = preflightLayout(entries("a.jpg", "a.png"), "image");
    expect(flat.ok).toBe(false);
    expect(codes(flat)).toContain("duplicate_view_stem");
    const inView = preflightLayout(entries("left/a.jpg", "left/a.png", "right/a.jpg"), "image");
    expect(inView.ok).toBe(false);
    expect(codes(inView)).toContain("duplicate_view_stem");
  });

  it("MEL without a text folder", () => {
    const layout = preflightLayout(
      entries("image/a.jpg", "image/b.jpg"),
      "image_text_entity_linking",
    );
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("mel_needs_image_and_text");
  });

  it("nothing importable for the task", () => {
    const layout = preflightLayout(entries("a.mp4", "notes.csv"), "image");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("no_media_found");
  });
});

describe("preflightLayout — video frame folders", () => {
  it("video files keep the files encoding", () => {
    const layout = preflightLayout(entries("v1.mp4", "v2.mp4"), "video");
    expect(layout.encoding).toBe("files");
    expect(layout.ok).toBe(true);
    expect(layout.totalRecords).toBe(2);
  });

  it("frame folders detect the folders encoding with video and frame counts", () => {
    const layout = preflightLayout(
      entries("clip_a/f0.jpg", "clip_a/f1.jpg", "clip_b/f0.jpg"),
      "video",
    );
    expect(layout.encoding).toBe("folders");
    expect(layout.ok).toBe(true);
    expect(layout.totalRecords).toBe(2);
    expect(layout.views).toEqual([{ name: "video", kind: "image", fileCount: 3, groupCount: 2 }]);
  });

  it("multi-view frame folders pair videos across views and warn on missing ones", () => {
    const layout = preflightLayout(
      entries("front/v1/f0.jpg", "front/v2/f0.jpg", "side/v1/f0.jpg"),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("folders");
    expect(layout.totalRecords).toBe(2);
    expect(layout.views.map((view) => view.name).sort()).toEqual(["front", "side"]);
    expect(codes(layout)).toContain("missing_view_file");
  });

  it("split folders wrap frame folders", () => {
    const layout = preflightLayout(
      entries("train/v1/f0.jpg", "train/v1/f1.jpg", "val/v2/f0.jpg"),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.splits).toEqual([
      { name: "train", recordCount: 1 },
      { name: "val", recordCount: 1 },
    ]);
  });

  it("split folders wrap multi-view frame folders", () => {
    const layout = preflightLayout(
      entries(
        "train/front/v1/f0.jpg",
        "train/side/v1/f0.jpg",
        "val/front/v2/f0.jpg",
        "val/side/v2/f0.jpg",
      ),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("folders");
    expect(layout.totalRecords).toBe(2);
    expect(layout.views.map((view) => view.name).sort()).toEqual(["front", "side"]);
  });

  it("split folders wrap view folders of video files", () => {
    const layout = preflightLayout(
      entries("train/front/a.mp4", "train/side/a.mp4", "val/front/b.mp4", "val/side/b.mp4"),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("files");
    expect(layout.splits).toEqual([
      { name: "train", recordCount: 1 },
      { name: "val", recordCount: 1 },
    ]);
    expect(layout.views.map((view) => view.name).sort()).toEqual(["front", "side"]);
  });

  it("split folders with video files directly form a single default view", () => {
    const layout = preflightLayout(entries("train/a.mp4", "val/b.mp4"), "video");
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("files");
    expect(layout.views).toEqual([{ name: "video", kind: "video", fileCount: 2 }]);
    expect(layout.totalRecords).toBe(2);
  });

  it("mixing video files and frame images blocks the upload", () => {
    const layout = preflightLayout(entries("v1.mp4", "clip/f0.jpg"), "video");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("mixed_video_encodings");
  });

  it("frame images at the root are an error", () => {
    const layout = preflightLayout(entries("f0.jpg", "f1.jpg"), "video");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("frames_folder_required");
  });

  it("mixed folder depths are an error", () => {
    const layout = preflightLayout(entries("clip_a/f0.jpg", "front/clip_b/f0.jpg"), "video");
    expect(layout.ok).toBe(false);
    expect(codes(layout)).toContain("frames_depth_mismatch");
  });

  it("unpadded numeric frame names warn about lexicographic order", () => {
    const layout = preflightLayout(entries("clip/frame2.jpg", "clip/frame10.jpg"), "video");
    expect(layout.ok).toBe(true);
    const warning = layout.findings.find((f) => f.code === "frame_order_lexicographic");
    expect(warning?.severity).toBe("warning");
    expect(warning?.message).toContain("frame10.jpg");
  });

  it("matchesUpload keeps videos for files and images for folders", () => {
    expect(matchesUpload("v.mp4", "video", "files")).toBe(true);
    expect(matchesUpload("f.jpg", "video", "files")).toBe(false);
    expect(matchesUpload("f.jpg", "video", "folders")).toBe(true);
    expect(matchesUpload("v.mp4", "video", "folders")).toBe(false);
    expect(matchesUpload("a.jpg", "image", "files")).toBe(true); // non-video defers to matchesTask
  });
});

describe("preflightLayout — warnings", () => {
  it("wrong-kind media becomes an ignored_files warning", () => {
    const layout = preflightLayout(entries("a.jpg", "b.jpg", "clip.mp4"), "image_vqa");
    expect(layout.ok).toBe(true);
    const warning = layout.findings.find((finding) => finding.code === "ignored_files");
    expect(warning?.severity).toBe("warning");
    expect(warning?.message).toContain("1 video file");
    expect(layout.ignoredFiles).toBe(1);
  });

  it("root files beside split folders warn", () => {
    const layout = preflightLayout(entries("stray.jpg", "train/a.jpg"), "image");
    expect(layout.ok).toBe(true);
    expect(codes(layout)).toContain("files_outside_splits");
    expect(layout.totalRecords).toBe(1);
  });

  it("hidden segments are skipped like the backend's dot-dir rule", () => {
    const layout = preflightLayout(entries("a.jpg", ".cache/b.jpg", ".DS_Store"), "image");
    expect(layout.ok).toBe(true);
    expect(layout.totalRecords).toBe(1);
    expect(layout.ignoredFiles).toBe(2);
  });
});

describe("preflightLayout — .npy and TIFF files (IO-141)", () => {
  it("takes the image suffixes of the server, .npy, .tif and .tiff among them", () => {
    expect(FILE_KIND_EXTENSIONS.image).toEqual([
      ".jpg",
      ".jpeg",
      ".png",
      ".bmp",
      ".gif",
      ".webp",
      ".npy",
      ".tif",
      ".tiff",
    ]);
    for (const name of ["d.npy", "d.tif", "d.TIFF"]) {
      expect(classifyMediaName(name)).toBe("image");
      expect(isArrayName(name)).toBe(true);
    }
    expect(isArrayName("a.jpg")).toBe(false);
  });

  it("uploads them for an image task and as frames, not beside video files", () => {
    expect(matchesTask("d.npy", "image")).toBe(true);
    expect(matchesTask("d.tif", "image_vqa")).toBe(true);
    expect(matchesUpload("d.tiff", "video", "folders")).toBe(true);
    expect(matchesUpload("d.npy", "video", "files")).toBe(false);
  });

  it("imports a source of arrays alone, judging none of them", () => {
    const source = entries("a.npy", "b.tif", "c.tiff");
    const layout = preflightLayout(source, "image");
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([{ name: "image", kind: "image", fileCount: 3 }]);
    expect(layout.findings).toEqual([]);
    expect(layout.leftOutArrays).toEqual([]);
    expect(arraysToJudge(source, "image")).toEqual([]);
  });

  it("makes a view of a folder of arrays beside photos, whatever their suffix", () => {
    for (const suffix of [".npy", ".tif", ".tiff"]) {
      const layout = preflightLayout(
        entries("rgb/a.jpg", "rgb/b.jpg", `depth/a${suffix}`, `depth/b${suffix}`),
        "image",
      );
      expect(layout.ok).toBe(true);
      expect(layout.views).toEqual([
        { name: "depth", kind: "image", fileCount: 2 },
        { name: "rgb", kind: "image", fileCount: 2 },
      ]);
      expect(layout.totalRecords).toBe(2);
      expect(layout.findings).toEqual([]);
      expect(layout.leftOutArrays).toEqual([]);
    }
  });

  it("refuses a .npy and a TIFF of one name, as two files of one name", () => {
    const alone = preflightLayout(entries("a.npy", "a.tif"), "image");
    expect(alone.ok).toBe(false);
    expect(codes(alone)).toContain("duplicate_view_stem");
    const inView = preflightLayout(entries("rgb/a.jpg", "depth/a.npy", "depth/a.tif"), "image");
    expect(inView.ok).toBe(false);
    expect(codes(inView)).toEqual(["duplicate_view_stem"]);
    expect(inView.leftOutArrays).toEqual([]);
  });
});

describe("preflightLayout — the arrays of a source of other media (IO-143)", () => {
  it("leaves out an array beside photos, which is no duplicate of the photo of its name", () => {
    const layout = preflightLayout(entries("a.jpg", "a.npy", "b.jpg"), "image");
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([{ name: "image", kind: "image", fileCount: 2 }]);
    expect(layout.totalRecords).toBe(2);
    expect(layout.keptFiles).toBe(2);
    expect(codes(layout)).toEqual(["array_beside_images"]);
    expect(layout.findings[0].severity).toBe("warning");
    expect(layout.findings[0].message).toContain("'a.npy' is left out, and not uploaded");
    expect(layout.leftOutArrays).toEqual(["a.npy"]);
  });

  it("leaves out a .tiff beside JPEGs like a .tif, and names at most three of them", () => {
    const layout = preflightLayout(
      entries(
        "photos/a.jpg",
        "photos/b.tiff",
        "photos/c.tif",
        "photos/d.npy",
        "photos/e.tif",
        "photos/f.tif",
      ),
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([{ name: "photos", kind: "image", fileCount: 1 }]);
    expect(layout.leftOutArrays).toEqual([
      "photos/b.tiff",
      "photos/c.tif",
      "photos/d.npy",
      "photos/e.tif",
      "photos/f.tif",
    ]);
    expect(layout.findings).toHaveLength(1);
    expect(layout.findings[0].message).toContain(
      "5 .npy and TIFF files are left out, and not uploaded",
    );
    expect(layout.findings[0].message).toContain(
      "('photos/b.tiff', 'photos/c.tif', 'photos/d.npy' and 2 more)",
    );
  });

  it("leaves out the arrays that would change how the other media import", () => {
    const besideFiles = preflightLayout(
      entries("a.jpg", "b.jpg", "depth/a.npy", "depth/b.npy"),
      "image",
    );
    expect(besideFiles.ok).toBe(true);
    expect(besideFiles.views).toEqual([{ name: "image", kind: "image", fileCount: 2 }]);
    expect(besideFiles.leftOutArrays).toEqual(["depth/a.npy", "depth/b.npy"]);
    expect(codes(besideFiles)).toEqual(["arrays_change_layout"]);
    expect(besideFiles.findings[0].message).toContain(
      "The .npy and TIFF files of 'depth/' are left out, and not uploaded: they would change how " +
        "the other media import (Media files sit both directly in the folder and inside subfolders",
    );
    expect(besideFiles.findings[0].message).toContain("Move them, or import them on their own.");

    const besideSplits = preflightLayout(
      entries("train/a.jpg", "val/b.jpg", "depth/a.npy"),
      "image",
    );
    expect(besideSplits.ok).toBe(true);
    expect(besideSplits.splits.map((split) => split.name)).toEqual(["train", "val"]);
    expect(besideSplits.leftOutArrays).toEqual(["depth/a.npy"]);
    expect(codes(besideSplits)).toEqual(["arrays_change_layout"]);

    const atTheRoot = preflightLayout(entries("rgb/a.jpg", "a.npy"), "image");
    expect(atTheRoot.ok).toBe(true);
    expect(atTheRoot.leftOutArrays).toEqual(["a.npy"]);
    expect(atTheRoot.findings[0].message).toContain(
      "The .npy and TIFF files of the folder are left out",
    );

    const inOneSplit = preflightLayout(
      entries("train/rgb/a.jpg", "train/depth/a.npy", "val/rgb/b.jpg"),
      "image",
    );
    expect(inOneSplit.ok).toBe(true);
    expect(inOneSplit.views).toEqual([{ name: "rgb", kind: "image", fileCount: 2 }]);
    expect(inOneSplit.leftOutArrays).toEqual(["train/depth/a.npy"]);
    expect(inOneSplit.findings[0].message).toContain("of 'train/depth/' are left out");
  });

  it("tries the folders of arrays together, then one at a time in the order of the import", () => {
    // Together, 'my depth/' and 'my_depth/' would both be the view 'my_depth': the first is kept.
    const layout = preflightLayout(
      entries("rgb/a.jpg", "my_depth/a.npy", "my depth/a.npy"),
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views.map((view) => view.name)).toEqual(["my_depth", "rgb"]);
    expect(layout.leftOutArrays).toEqual(["my_depth/a.npy"]);
    expect(codes(layout)).toEqual(["arrays_change_layout"]);
    expect(layout.findings[0].message).toContain("of 'my_depth/' are left out");
  });

  it("leaves out a folder of arrays whose first file is not an image", () => {
    const reason =
      "'a.npy' holds an array of shape (512,), and an image holds one number per pixel";
    const layout = preflightLayout(
      entries("rgb/a.jpg", "features/a.npy", "features/b.npy"),
      "image",
      new Map([["features/a.npy", { kind: "not_an_image", reason }]]),
    );
    expect(layout.ok).toBe(true);
    expect(layout.views).toEqual([{ name: "rgb", kind: "image", fileCount: 1 }]);
    expect(layout.leftOutArrays).toEqual(["features/a.npy", "features/b.npy"]);
    expect(layout.findings).toEqual([
      {
        code: "arrays_not_images",
        severity: "warning",
        message:
          "The .npy and TIFF files of 'features/' are left out, and not uploaded: they are not " +
          `images (${reason}).`,
      },
    ]);
  });

  it("judges each folder of arrays on its files, in the order of the server", () => {
    const source = entries(
      "rgb/a.jpg",
      "rgb/a.npy",
      "depth/a.npy",
      "depth/a/x.npy",
      "ir/a.tif",
      "ir/B.tif",
    );
    // Python orders paths part by part, and texts by their code points.
    expect(arraysToJudge(source, "image")).toEqual([
      ["depth/a/x.npy", "depth/a.npy"],
      ["ir/B.tif", "ir/a.tif"],
    ]);
    expect(arraysToJudge(entries("a.mp4", "a.npy"), "video")).toEqual([]);
  });

  it("judges a folder of arrays on the first file whose header reads", () => {
    const source = entries("rgb/a.jpg", "rgb/b.jpg", "features/a.npy", "features/b.npy");
    const cut = "'a.npy' is a .npy cut short";
    const vector = "'b.npy' holds an array of shape (512,)";
    const judged = (verdicts: [string, ArrayVerdict][]) =>
      preflightLayout(source, "image", new Map(verdicts));

    // A broken file says nothing of the others: the next one says that they are no images.
    const leftOut = judged([
      ["features/a.npy", { kind: "broken", reason: cut }],
      ["features/b.npy", { kind: "not_an_image", reason: vector }],
    ]);
    expect(leftOut.leftOutArrays).toEqual(["features/a.npy", "features/b.npy"]);
    expect(leftOut.findings[0].message).toContain(`they are not images (${vector}).`);

    // The next one is an image, or has no verdict, or every file is broken: the folder is kept.
    for (const second of [
      { kind: "image" } as const,
      undefined,
      { kind: "broken", reason: cut } as const,
    ]) {
      const kept = judged([
        ["features/a.npy", { kind: "broken", reason: cut }],
        ...(second === undefined ? [] : [["features/b.npy", second] as [string, ArrayVerdict]]),
      ]);
      expect(kept.leftOutArrays).toEqual([]);
      expect(kept.views.map((view) => view.name)).toEqual(["features", "rgb"]);
    }
  });

  it("lets arrays among video files change nothing of how the videos import", () => {
    const layout = preflightLayout(entries("a.mp4", "b.mp4", "a.npy", "b.tiff"), "video");
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("files");
    expect(layout.views).toEqual([{ name: "video", kind: "video", fileCount: 2 }]);
    expect(codes(layout)).toEqual(["ignored_files"]);
  });

  it("keeps the pictures of a folder of frames, and leaves out the arrays beside them", () => {
    const layout = preflightLayout(
      entries("clip_a/f0.jpg", "clip_a/f0.npy", "clip_a/f1.jpg", "clip_a/f1.npy"),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("folders");
    expect(layout.views).toEqual([{ name: "video", kind: "image", fileCount: 2, groupCount: 1 }]);
    expect(layout.keptFiles).toBe(2);
    expect(layout.leftOutArrays).toEqual(["clip_a/f0.npy", "clip_a/f1.npy"]);
    expect(codes(layout)).toEqual(["array_beside_images"]);
  });

  it("makes a view of folders of frames of arrays", () => {
    const layout = preflightLayout(
      entries(
        "rgb/clip_a/f0.jpg",
        "rgb/clip_a/f1.jpg",
        "depth/clip_a/f0.tif",
        "depth/clip_a/f1.tif",
      ),
      "video",
    );
    expect(layout.ok).toBe(true);
    expect(layout.encoding).toBe("folders");
    expect(layout.views).toEqual([
      { name: "depth", kind: "image", fileCount: 2, groupCount: 1 },
      { name: "rgb", kind: "image", fileCount: 2, groupCount: 1 },
    ]);
    expect(layout.leftOutArrays).toEqual([]);
    expect(layout.findings).toEqual([]);
  });

  it("refuses a .npy and a TIFF of one name among frames, in a folder of frames too", () => {
    const single = preflightLayout(
      entries("clip_a/f1.npy", "clip_a/f1.tif", "clip_a/f2.npy"),
      "video",
    );
    expect(single.ok).toBe(false);
    expect(single.encoding).toBe("folders");
    expect(single.findings.find((finding) => finding.severity === "error")?.message).toBe(
      "'f1' appears with several extensions among the frames of 'clip_a/'; frame names must be unique.",
    );
    const views = preflightLayout(
      entries("rgb/clip_a/f1.jpg", "depth/clip_a/f1.npy", "depth/clip_a/f1.tiff"),
      "video",
    );
    expect(views.ok).toBe(false);
    expect(codes(views)).toEqual(["duplicate_view_stem"]);
    expect(views.findings[0].message).toContain("among the frames of 'depth/clip_a/'");
  });

  it("changes nothing for a source of ordinary images", () => {
    for (const source of [
      entries("a.jpg", "b.png"),
      entries("left/a.jpg", "right/a.png"),
      entries("train/a.jpg", "val/b.jpg"),
    ]) {
      const layout = preflightLayout(source, "image");
      expect(layout.ok).toBe(true);
      expect(layout.findings).toEqual([]);
      expect(layout.leftOutArrays).toEqual([]);
      expect(arraysToJudge(source, "image")).toEqual([]);
    }
  });
});

describe("preflightFolder — the headers of the arrays", () => {
  // The numbers of a depth map of 480 rows and 640 columns of uint16.
  const DEPTH_BYTES = dataBytesOf([480, 640], 2);

  it("reads the first array of each folder of them, and leaves out those that are no images", async () => {
    const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
    const layout = await preflightFolder(
      [
        { relPath: "rgb/a.jpg", file: picture },
        {
          relPath: "depth/a.npy",
          file: npyFile(npyHeader("<u2", "(480, 640)"), "1.0", DEPTH_BYTES),
        },
        { relPath: "features/a.npy", file: npyFile(npyHeader("<f4", "(512,)")) },
        { relPath: "features/b.npy", file: new Blob(["never read"]) },
      ],
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views.map((view) => view.name)).toEqual(["depth", "rgb"]);
    expect(layout.leftOutArrays).toEqual(["features/a.npy", "features/b.npy"]);
    expect(codes(layout)).toEqual(["arrays_not_images"]);
    expect(layout.findings[0].message).toContain(
      "they are not images ('a.npy' holds an array of shape (512,), and an image holds one " +
        "number per pixel, in rows and columns)",
    );
  });

  // How a copy, a program or a disk breaks the first depth map of a folder, as the import tests do.
  const DEPTH = npyHeader("<u2", "(480, 640)");
  const BROKEN: Record<string, Blob> = {
    "cut short": npyFile(DEPTH, "1.0", DEPTH_BYTES - 2),
    "cut in its header": new Blob([npyBytes(DEPTH).slice(0, 40)]),
    "of a negative axis": npyFile(npyHeader("<u2", "(-480, 640)"), "1.0", DEPTH_BYTES),
    "of a header that does not parse": npyFile(
      "{'descr': '<u2', 'fortran_order': False, }",
      "1.0",
      DEPTH_BYTES,
    ),
    "that the browser cannot read": {
      slice: () => ({ arrayBuffer: () => Promise.reject(new Error("The file is gone.")) }),
    } as unknown as Blob,
  };

  for (const [how, file] of Object.entries(BROKEN)) {
    it(`keeps and uploads a folder of depth maps whose first file is broken: ${how}`, async () => {
      const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
      const layout = await preflightFolder(
        [
          { relPath: "rgb/a.jpg", file: picture },
          { relPath: "rgb/b.jpg", file: picture },
          { relPath: "depth/a.npy", file },
          { relPath: "depth/b.npy", file: npyFile(DEPTH, "1.0", DEPTH_BYTES) },
        ],
        "image",
      );
      // The import refuses the broken file, which says nothing of the others (IO-142, IO-143).
      expect(layout.ok).toBe(true);
      expect(layout.views.map((view) => view.name)).toEqual(["depth", "rgb"]);
      expect(layout.leftOutArrays).toEqual([]);
      expect(layout.findings).toEqual([]);
    });
  }

  for (const [how, kept] of [
    ["in its header", 40],
    ["in its numbers", 1000],
  ] as const) {
    it(`leaves out a folder of features whose first file is cut short ${how}`, async () => {
      const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
      const vector = npyBytes(npyHeader("<f4", "(512,)"), "1.0", dataBytesOf([512], 4));
      const layout = await preflightFolder(
        [
          { relPath: "rgb/a.jpg", file: picture },
          { relPath: "rgb/b.jpg", file: picture },
          { relPath: "features/a.npy", file: new Blob([vector.slice(0, kept)]) },
          { relPath: "features/b.npy", file: new Blob([vector]) },
        ],
        "image",
      );
      expect(layout.ok).toBe(true);
      expect(layout.views.map((view) => view.name)).toEqual(["rgb"]);
      expect(layout.leftOutArrays).toEqual(["features/a.npy", "features/b.npy"]);
      expect(codes(layout)).toEqual(["arrays_not_images"]);
      // Cut in its header, the first file says nothing: the second one says it.
      const judged = how === "in its header" ? "b.npy" : "a.npy";
      expect(layout.findings[0].message).toContain(
        `they are not images ('${judged}' holds an array of shape (512,), and an image holds one ` +
          "number per pixel, in rows and columns)",
      );
    });
  }

  it("keeps and uploads a folder of arrays that are all broken: the import refuses them", async () => {
    const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
    const layout = await preflightFolder(
      [
        { relPath: "rgb/a.jpg", file: picture },
        { relPath: "rgb/b.jpg", file: picture },
        { relPath: "depth/a.npy", file: BROKEN["cut short"] },
        { relPath: "depth/b.npy", file: BROKEN["of a negative axis"] },
      ],
      "image",
    );
    expect(layout.ok).toBe(true);
    expect(layout.views.map((view) => view.name)).toEqual(["depth", "rgb"]);
    expect(layout.leftOutArrays).toEqual([]);
  });

  it("reads the files of a folder up to the first whose header reads", async () => {
    const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
    const read: string[] = [];
    const watched = (name: string, file: Blob): Blob =>
      ({
        size: file.size,
        slice: (start?: number, end?: number) => {
          read.push(name);
          return file.slice(start, end);
        },
      }) as unknown as Blob;
    const image = npyFile(DEPTH, "1.0", DEPTH_BYTES);
    await preflightFolder(
      [
        { relPath: "rgb/a.jpg", file: picture },
        { relPath: "depth/a.npy", file: watched("a.npy", BROKEN["cut in its header"]) },
        { relPath: "depth/b.npy", file: watched("b.npy", image) },
        { relPath: "depth/c.npy", file: watched("c.npy", image) },
      ],
      "image",
    );
    expect(new Set(read)).toEqual(new Set(["a.npy", "b.npy"]));
  });

  it("lays out a source of ordinary images as the preflight does", async () => {
    const picture = new Blob([new Uint8Array([0xff, 0xd8, 0xff, 0xe0])]);
    const source = [
      { relPath: "left/a.jpg", file: picture },
      { relPath: "right/a.png", file: picture },
    ];
    expect(await preflightFolder(source, "image")).toEqual(preflightLayout(source, "image"));
  });
});
