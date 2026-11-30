/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { beforeEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "$lib/api/apiClient";
import type { Job, JobKind } from "$lib/api/jobsApi";
import type { StatisticDefinition } from "$lib/api/statisticsApi";
import type { StatisticDraft } from "$lib/statistics/composition";

const api = vi.hoisted(() => ({
  getStatisticChoices: vi.fn(),
  listApplicableStatistics: vi.fn(),
  listComputedStatistics: vi.fn(),
  composeStatistic: vi.fn(),
  submit: vi.fn(),
  kinds: [] as JobKind[],
}));

vi.mock("$lib/api/statisticsApi", async (importOriginal) => ({
  ...(await importOriginal<typeof import("$lib/api/statisticsApi")>()),
  getStatisticChoices: api.getStatisticChoices,
  listApplicableStatistics: api.listApplicableStatistics,
  listComputedStatistics: api.listComputedStatistics,
  composeStatistic: api.composeStatistic,
}));

vi.mock("../jobsStore.svelte", () => ({
  jobsStore: {
    submit: api.submit,
    get kinds() {
      return api.kinds;
    },
  },
}));

const { StatisticsDialogState, statisticsJobsOf } = await import("../statisticsStore.svelte");

function definition(name: string): StatisticDefinition {
  return {
    name,
    level: "record",
    choices: { level: "record", element: "bbox", measure: "count" },
    label: name,
    description: "",
    unit: "",
    value_type: "int",
    version: 1,
    created_at: "2026-11-04T00:00:00Z",
  };
}

function job(changes: Partial<Job>): Job {
  return {
    id: "j1",
    kind: "statistics",
    dataset: "ds",
    state: "running",
    total_tasks: 2,
    done_tasks: 1,
    produced: 0,
    skipped: 0,
    quarantined: 0,
    cancel_requested: false,
    error: null,
    created_at: "2026-11-04T00:00:00Z",
    finalizing: false,
    ...changes,
  };
}

const DRAFT: StatisticDraft = {
  level: "record",
  element: "bbox",
  measure: "count",
  aggregation: "mean",
  attributeField: "",
  attributeValue: "",
  origin: "",
  reviewStatus: "",
  label: "",
  description: "",
};

beforeEach(() => {
  api.getStatisticChoices.mockReset().mockResolvedValue({
    elements: [],
    attributes: [],
    origins: [],
    review_statuses: [],
  });
  api.listApplicableStatistics.mockReset().mockResolvedValue([definition("bbox_count")]);
  api.listComputedStatistics.mockReset().mockResolvedValue([]);
  api.composeStatistic.mockReset();
  api.submit.mockReset().mockResolvedValue(true);
  api.kinds = [];
});

describe("the statistics of a dataset, as its dialog shows them", () => {
  it("submits the statistics chosen to the statistics job, as they were composed", async () => {
    const panel = new StatisticsDialogState("ds");
    await panel.load();
    panel.toggle(panel.definitions[0]);

    expect(await panel.compute()).toBe(true);

    expect(api.submit).toHaveBeenCalledWith("statistics", "ds", {
      statistics: [definition("bbox_count")],
    });
    expect(panel.selected).toEqual([]);
  });

  it("computes nothing when nothing is chosen", async () => {
    const panel = new StatisticsDialogState("ds");
    await panel.load();

    expect(await panel.compute()).toBe(false);
    expect(api.submit).not.toHaveBeenCalled();
  });

  it("chooses the statistic it composed, as the library answered it", async () => {
    api.composeStatistic.mockResolvedValue(definition("bbox_count_by_model"));
    api.listApplicableStatistics
      .mockResolvedValueOnce([definition("bbox_count")])
      .mockResolvedValueOnce([definition("bbox_count"), definition("bbox_count_by_model")]);
    const panel = new StatisticsDialogState("ds");
    await panel.load();

    expect(await panel.compose({ ...DRAFT, origin: "model" })).toBe(true);

    expect(api.composeStatistic.mock.calls[0][0].choices.origin).toBe("model");
    expect(panel.selectedDefinitions.map((chosen) => chosen.name)).toEqual(["bbox_count_by_model"]);
  });

  it("says why a statistic could not be added", async () => {
    api.composeStatistic.mockRejectedValue(new Error("composeStatistic failed with 422"));
    const panel = new StatisticsDialogState("ds");

    expect(await panel.compose(DRAFT)).toBe(false);
    expect(panel.error).toBe("composeStatistic failed with 422");
  });

  it("reads again what the dataset computed once a job it saw running ends", async () => {
    const panel = new StatisticsDialogState("ds");
    expect(await panel.followJobs([job({ id: "old", state: "done" })])).toBe(false);
    expect(api.listComputedStatistics).not.toHaveBeenCalled();

    await panel.followJobs([job({ state: "running" })]);
    expect(await panel.followJobs([job({ state: "error" })])).toBe(true);

    expect(api.listComputedStatistics).toHaveBeenCalledTimes(1);
  });

  it("keeps the latest reading of what the dataset computed, whichever answer lands last", async () => {
    let answerFirst: (value: unknown) => void = () => {};
    api.listComputedStatistics
      .mockReturnValueOnce(new Promise((resolve) => (answerFirst = resolve)))
      .mockResolvedValueOnce([
        { definition: definition("new"), job_id: "j2", computed_at: "2026-11-05" },
      ]);
    const panel = new StatisticsDialogState("ds");
    await panel.followJobs([job({ id: "j1" }), job({ id: "j2" })]);

    const first = panel.followJobs([job({ id: "j1", state: "done" }), job({ id: "j2" })]);
    await panel.followJobs([job({ id: "j1", state: "done" }), job({ id: "j2", state: "done" })]);
    answerFirst([{ definition: definition("old"), job_id: "j1", computed_at: "2026-11-04" }]);
    await first;

    expect(panel.computed.map((computed) => computed.job_id)).toEqual(["j2"]);
  });

  it("says why it could not read the dataset's statistics, in the server's words", async () => {
    api.getStatisticChoices.mockRejectedValue(
      new ApiError("failed with 404", 404, JSON.stringify({ detail: "Dataset not found" })),
    );
    const panel = new StatisticsDialogState("ds");

    await panel.load();

    expect(panel.error).toBe("Dataset not found");
    expect(panel.choices).toBeNull();
  });

  it("names the first refusal of a request refused as invalid", async () => {
    const refusal = { detail: [{ msg: "String should have at most 120 characters" }] };
    api.composeStatistic.mockRejectedValue(
      new ApiError("failed with 422", 422, JSON.stringify(refusal)),
    );
    const panel = new StatisticsDialogState("ds");

    expect(await panel.compose(DRAFT)).toBe(false);
    expect(panel.error).toBe("String should have at most 120 characters");
  });

  it("says when the library held the statistic composed already", async () => {
    api.composeStatistic.mockResolvedValue({ ...definition("bbox_count"), label: "Boxes" });
    const panel = new StatisticsDialogState("ds");
    await panel.load();

    await panel.compose(DRAFT);

    expect(panel.notice).toBe("The library holds this statistic already, as “Boxes”.");
  });

  it("chooses none composed that the dataset's list does not hold", async () => {
    api.composeStatistic.mockResolvedValue(definition("mask_count"));
    const panel = new StatisticsDialogState("ds");
    await panel.load();

    await panel.compose(DRAFT);

    expect(panel.selected).toEqual([]);
  });

  it("keeps chosen what it could not submit, and what was chosen meanwhile", async () => {
    api.listApplicableStatistics.mockResolvedValue([
      definition("bbox_count"),
      definition("entity_count"),
    ]);
    const panel = new StatisticsDialogState("ds");
    await panel.load();
    panel.toggle(panel.definitions[0]);
    let accept: (accepted: boolean) => void = () => {};
    api.submit.mockReturnValueOnce(new Promise((resolve) => (accept = resolve)));

    const submitting = panel.compute();
    panel.toggle(panel.definitions[1]);
    accept(true);
    await submitting;

    expect(panel.selected).toEqual(["record/entity_count"]);

    api.submit.mockResolvedValueOnce(false);
    expect(await panel.compute()).toBe(false);
    expect(panel.selected).toEqual(["record/entity_count"]);
  });

  it("computes at most what the statistics job takes at once", async () => {
    api.kinds = [
      { name: "statistics", params_schema: { properties: { statistics: { maxItems: 1 } } } },
    ];
    api.listApplicableStatistics.mockResolvedValue([
      definition("bbox_count"),
      definition("entity_count"),
    ]);
    const panel = new StatisticsDialogState("ds");
    await panel.load();
    panel.toggle(panel.definitions[0]);
    panel.toggle(panel.definitions[1]);

    expect(panel.tooMany).toBe(
      "At most 1 statistics are computed at once: untick some, and compute them next.",
    );
    expect(await panel.compute()).toBe(false);
    expect(api.submit).not.toHaveBeenCalled();
  });
});

describe("the jobs computing statistics on a dataset", () => {
  it("are the statistics jobs of that dataset", () => {
    const jobs = [
      job({ id: "a" }),
      job({ id: "b", kind: "embeddings" }),
      job({ id: "c", dataset: "other" }),
    ];

    expect(statisticsJobsOf(jobs, "ds").map((found) => found.id)).toEqual(["a"]);
  });
});
