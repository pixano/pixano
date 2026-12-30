/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { NULL_TRACKING_BY_DETECTION_STATE } from "../trackingByDetectionSession";
import {
  setTrackingByDetectionApi,
  startTrackingByDetectionRun,
  trackingByDetectionSession,
  type TrackingByDetectionApi,
} from "../trackingByDetectionStore.svelte";
import { resetValueImages, startVideoFrames } from "../valueImageStores.svelte";
import { views } from "../workspaceBaseStores.svelte";
import type { View } from "$lib/types/dataset";
import type { VideoTrackingJobStatus, VideoTrackingTaskInput } from "$lib/types/inference";
import { readPixelValues, type PixelValuesJson } from "$lib/valueImages/pixelValues";

// A run of tracking by detection reads the value frames of its view on the range of the view
// (UI-105), which the store of value images gives (`viewCallRangeOf`), every digit exact (DATA-66).

const MODEL = { name: "yolo26n-track", provider_name: "pixano-inference" };
const CONTEXT = { datasetId: "dataset-1", recordId: "record-1", viewName: "depth", model: MODEL };
const DEEP: PixelValuesJson = {
  modality: "counts",
  dtype: "uint64",
  default_display_range: ["9007199254740991", "18446744073709551615"],
};

/** The frames of a view as the video workspace holds them, each of a known size. */
function framesOf(view: string, count: number): View[] {
  return Array.from(
    { length: count },
    (_, frameIndex) =>
      ({
        id: `${view}-${frameIndex}`,
        data: { frame_index: frameIndex, width: 8, height: 4 },
      }) as unknown as View,
  );
}

let submitted: VideoTrackingTaskInput[];

beforeEach(() => {
  submitted = [];
  const completed: VideoTrackingJobStatus = {
    job_id: "job-1",
    status: "completed",
    detail: null,
    data: { frames: [] },
  };
  const api: TrackingByDetectionApi = {
    submit: vi.fn((input: VideoTrackingTaskInput) => {
      submitted.push(input);
      return Promise.resolve(completed);
    }),
    getStatus: vi.fn(() => Promise.reject(new Error("no polling"))),
    cancel: vi.fn(() => Promise.resolve(null)),
  };
  setTrackingByDetectionApi(api);
  views.value = { depth: framesOf("depth", 3), rgb: framesOf("rgb", 3) };
});

afterEach(() => {
  setTrackingByDetectionApi(null);
  resetValueImages();
  views.value = {};
  trackingByDetectionSession.value = { ...NULL_TRACKING_BY_DETECTION_STATE };
});

describe("a run of tracking by detection (UI-105)", () => {
  it("sends the range of its view, whole numbers beyond 2^53 as their digits", async () => {
    startVideoFrames("dataset-1", [
      { view: "depth", largestRecorded: null, declared: readPixelValues(DEEP) },
    ]);

    await startTrackingByDetectionRun(CONTEXT);

    expect(submitted).toHaveLength(1);
    expect(submitted[0]).toMatchObject({
      view_name: "depth",
      start_frame_index: 0,
      frame_count: 3,
      range: [9007199254740991, "18446744073709551615"],
    });
    expect(JSON.stringify(submitted[0])).toContain(
      '"range":[9007199254740991,"18446744073709551615"]',
    );
    expect(trackingByDetectionSession.value.phase).toBe("review");
  });

  it("sends no range when its view has none", async () => {
    startVideoFrames("dataset-1", [
      { view: "depth", largestRecorded: null, declared: readPixelValues(DEEP) },
      { view: "rgb", largestRecorded: null },
    ]);

    await startTrackingByDetectionRun({ ...CONTEXT, viewName: "rgb" });

    expect(submitted).toHaveLength(1);
    expect(submitted[0].view_name).toBe("rgb");
    expect(submitted[0]).not.toHaveProperty("range");
  });
});
