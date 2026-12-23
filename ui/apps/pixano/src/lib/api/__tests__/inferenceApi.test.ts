/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "../apiClient";
import {
  cancelTrackingJob,
  getTrackingJob,
  listInferenceModels,
  registerInferenceServer,
  segmentImage,
  submitTrackingJob,
  trackVideo,
} from "../inferenceApi";
import { rangeToWire } from "$lib/valueImages/exactNumbers";

const requestPayload = {
  model: "sam2-image",
  provider_name: "pixano-inference@127.0.0.1:7463",
  dataset_id: "dataset-1",
  view_id: "view-1",
} as const;

describe("segmentImage", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("returns the parsed segmentation result on success", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          data: {
            masks: [[{ size: [8, 8], counts: "abc" }]],
            scores: { values: [0.9], shape: [1, 1] },
          },
          timestamp: "2026-03-20T10:00:00",
          processing_time: 0.12,
          metadata: {},
          id: "seg-1",
          status: "SUCCESS",
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await expect(segmentImage(requestPayload)).resolves.toMatchObject({
      id: "seg-1",
      status: "SUCCESS",
    });
  });

  it("posts the range of a value image with every digit, a whole number beyond 2^53 as a string", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ data: { masks: [], scores: { values: [], shape: [0] } } }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await segmentImage({
      ...requestPayload,
      range: rangeToWire({ min: 9007199254740991, max: 2n ** 64n - 1n }),
    });

    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/inference/image_mask_generation");
    expect(init.body).toBe(
      '{"model":"sam2-image","provider_name":"pixano-inference@127.0.0.1:7463",' +
        '"dataset_id":"dataset-1","view_id":"view-1",' +
        '"range":[9007199254740991,"18446744073709551615"]}',
    );
  });

  it("throws ApiError and preserves backend detail on failure", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Inference server unavailable" }), {
        status: 503,
        statusText: "Service Unavailable",
        headers: { "Content-Type": "application/json" },
      }),
    );

    try {
      await segmentImage(requestPayload);
      throw new Error("Expected segmentImage to throw");
    } catch (error) {
      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({
        name: "ApiError",
        status: 503,
        body: JSON.stringify({ detail: "Inference server unavailable" }),
      });
    }
  });
});

describe("trackVideo", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("throws ApiError and preserves backend detail on failure", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          detail:
            "Model 'sam2-video' is a video_mask_generation model; use /inference/video_mask_generation",
        }),
        {
          status: 400,
          statusText: "Bad Request",
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await expect(
      trackVideo({
        model: "sam2-video",
        provider_name: "pixano-inference@127.0.0.1:7463",
        dataset_id: "dataset-1",
        record_id: "record-1",
        view_name: "camera",
        start_frame_index: 0,
        frame_count: 1,
        objects_ids: [1],
        prompt_frame_indexes: [0],
      }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 400,
      body: JSON.stringify({
        detail:
          "Model 'sam2-video' is a video_mask_generation model; use /inference/video_mask_generation",
      }),
    });
  });
});

describe("tracking job APIs", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it("submits tracking jobs", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          job_id: "tracking-job-1",
          status: "running",
          detail: null,
          data: null,
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await expect(
      submitTrackingJob({
        model: "sam2-video",
        provider_name: "pixano-inference@127.0.0.1:7463",
        dataset_id: "dataset-1",
        record_id: "record-1",
        view_name: "camera",
        start_frame_index: 0,
        frame_count: 1,
        objects_ids: [1],
        prompt_frame_indexes: [0],
      }),
    ).resolves.toMatchObject({
      job_id: "tracking-job-1",
      status: "running",
    });
  });

  it("submits prompt-free tracking jobs with classes and a detection floor", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({ job_id: "tracking-job-2", status: "running", detail: null, data: null }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );

    await submitTrackingJob({
      model: "yolo-bytetrack",
      provider_name: "pixano-inference@127.0.0.1:7463",
      dataset_id: "dataset-1",
      record_id: "record-1",
      view_name: "camera",
      start_frame_index: 0,
      frame_count: 120,
      objects_ids: [],
      prompt_frame_indexes: [],
      classes: ["person"],
      box_threshold: 0.4,
    });

    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/inference/video_mask_generation/jobs");
    const body = JSON.parse(init.body as string) as Record<string, unknown>;
    expect(body).toMatchObject({ objects_ids: [], classes: ["person"], box_threshold: 0.4 });
    expect(body).not.toHaveProperty("keyframes");
  });

  it("polls tracking jobs", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          job_id: "tracking-job-1",
          status: "completed",
          data: {
            frames: [
              { frame_index: 0, objects: [{ track_id: 1, mask: { size: [8, 8], counts: "abc" } }] },
            ],
          },
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await expect(getTrackingJob("tracking-job-1")).resolves.toMatchObject({
      job_id: "tracking-job-1",
      status: "completed",
      data: { frames: [{ frame_index: 0, objects: [{ track_id: 1 }] }] },
    });
  });

  it("cancels tracking jobs", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(
        JSON.stringify({
          job_id: "tracking-job-1",
          status: "canceled",
          detail: "Tracking job canceled.",
        }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      ),
    );

    await expect(cancelTrackingJob("tracking-job-1")).resolves.toMatchObject({
      job_id: "tracking-job-1",
      status: "canceled",
    });
  });
});

describe("registerInferenceServer", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
    vi.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function connected(provider: string, url: string): Response {
    return new Response(JSON.stringify({ status: "connected", provider, url }), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }

  it("sends the key in the body, and nothing in the URL", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(connected("pixano-inference", "http://127.0.0.1:7463"));

    await expect(
      registerInferenceServer(" http://127.0.0.1:7463 ", "pixano-inference", " secret-key "),
    ).resolves.toEqual({ provider: { name: "pixano-inference", url: "http://127.0.0.1:7463" } });

    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/inference/connect");
    expect(init.method).toBe("POST");
    expect(init.headers).toMatchObject({ "Content-Type": "application/json" });
    expect(JSON.parse(init.body as string)).toEqual({
      provider_type: "pixano-inference",
      url: "http://127.0.0.1:7463",
      api_key: "secret-key",
    });
  });

  it("sends null for an address or a key that is not given", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      connected("ollama@localhost:11434", "http://localhost:11434"),
    );

    await registerInferenceServer(null, "ollama", "  ");

    const [url, init] = vi.mocked(fetch).mock.calls[0] as [string, RequestInit];
    expect(url).toBe("/inference/connect");
    expect(JSON.parse(init.body as string)).toEqual({
      provider_type: "ollama",
      url: null,
      api_key: null,
    });
  });

  it("returns the reason the server gives when the connection fails", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(
      new Response(JSON.stringify({ detail: "Invalid inference server URL" }), {
        status: 400,
        statusText: "Bad Request",
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(registerInferenceServer("not-a-url")).resolves.toEqual({
      error: "Invalid inference server URL",
    });
  });
});

describe("listInferenceModels", () => {
  beforeEach(() => {
    vi.stubGlobal("fetch", vi.fn());
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function answer(models: unknown[]): Response {
    return new Response(JSON.stringify(models), {
      status: 200,
      headers: { "Content-Type": "application/json" },
    });
  }

  it("asks for every model when no task is given", async () => {
    vi.mocked(fetch).mockResolvedValueOnce(answer([]));

    await listInferenceModels();

    expect(vi.mocked(fetch).mock.calls[0][0]).toBe("/inference/models/list");
  });

  it("asks only for the models of the task it is given", async () => {
    const detector = { name: "yolo", task: "image_object_detection", provider_name: "p" };
    vi.mocked(fetch).mockResolvedValueOnce(answer([detector]));

    await expect(listInferenceModels("image_object_detection")).resolves.toEqual([detector]);
    expect(vi.mocked(fetch).mock.calls[0][0]).toBe(
      "/inference/models/list?task=image_object_detection",
    );
  });
});
