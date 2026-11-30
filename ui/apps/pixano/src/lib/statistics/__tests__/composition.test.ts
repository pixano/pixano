/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  emptyDraft,
  formatStatisticValue,
  lastComputedAt,
  levelsOf,
  missingChoice,
  NO_VALUE,
  normalizeDraft,
  reviewStatusApplies,
  statisticTitle,
  toComposeRequest,
  type StatisticDraft,
} from "../composition";
import type {
  ComputedStatistic,
  DatasetStatisticChoices,
  StatisticDefinition,
} from "$lib/api/statisticsApi";

/** A dataset of objects with a category, boxes a person reviews, and tracks nobody reviews. */
const CHOICES: DatasetStatisticChoices = {
  elements: [
    {
      element: "entity",
      name: "objects",
      levels: ["record"],
      measures: ["count"],
      reviewable: false,
    },
    {
      element: "bbox",
      name: "boxes",
      levels: ["record", "entity"],
      measures: ["count", "area", "image_ratio"],
      reviewable: true,
    },
    {
      element: "tracklet",
      name: "tracks",
      levels: ["record", "entity"],
      measures: ["count"],
      reviewable: false,
    },
  ],
  attributes: [{ field: "category", type: "str", values: ["cat", "dog"], values_complete: true }],
  origins: ["model", "not_model"],
  review_statuses: ["pending", "accepted"],
};

function draft(changes: Partial<StatisticDraft> = {}): StatisticDraft {
  const first = emptyDraft(CHOICES);
  if (first === null) throw new Error("These choices offer something to measure.");
  return { ...first, ...changes };
}

function definition(changes: Partial<StatisticDefinition> = {}): StatisticDefinition {
  return {
    name: "bbox_count",
    level: "record",
    choices: { level: "record", element: "bbox", measure: "count" },
    label: "Number of boxes",
    description: "",
    unit: "",
    value_type: "int",
    version: 1,
    created_at: "2026-11-04T00:00:00Z",
    ...changes,
  };
}

describe("a first draft", () => {
  it("counts the first thing measured per record", () => {
    expect(emptyDraft(CHOICES)).toMatchObject({
      level: "record",
      element: "entity",
      measure: "count",
    });
  });

  it("is none where nothing can be measured", () => {
    expect(emptyDraft({ ...CHOICES, elements: [] })).toBeNull();
  });

  it("is offered at the levels something is measured at, per record first", () => {
    expect(levelsOf(CHOICES)).toEqual(["record", "entity"]);
  });
});

describe("a draft whose choice changed", () => {
  it("measures per object the first thing measured per object", () => {
    expect(normalizeDraft(CHOICES, draft({ level: "entity" })).element).toBe("bbox");
  });

  it("counts what has no area", () => {
    const changed = normalizeDraft(CHOICES, draft({ element: "bbox", measure: "area" }));

    expect(normalizeDraft(CHOICES, { ...changed, element: "tracklet" }).measure).toBe("count");
  });

  it("drops the origin of objects, which have none", () => {
    expect(normalizeDraft(CHOICES, draft({ element: "entity", origin: "model" })).origin).toBe("");
  });

  it("drops a review status where it cannot apply", () => {
    const reviewed = draft({ element: "bbox", reviewStatus: "pending" });

    expect(normalizeDraft(CHOICES, { ...reviewed, origin: "not_model" }).reviewStatus).toBe("");
    expect(normalizeDraft(CHOICES, { ...reviewed, element: "tracklet" }).reviewStatus).toBe("");
    expect(normalizeDraft(CHOICES, reviewed).reviewStatus).toBe("pending");
  });

  it("drops an attribute the objects do not have, and its value", () => {
    expect(
      normalizeDraft(CHOICES, draft({ attributeField: "color", attributeValue: "red" })),
    ).toMatchObject({ attributeField: "", attributeValue: "" });
  });
});

describe("a review status chosen", () => {
  it("makes the annotations a model's, as the backend stores it", () => {
    expect(
      normalizeDraft(CHOICES, draft({ element: "bbox", reviewStatus: "pending" })).origin,
    ).toBe("model");
  });
});

describe("what a review status applies to", () => {
  it("is the kinds an interface reviews, made by a model or by anyone", () => {
    expect(reviewStatusApplies(CHOICES, draft({ element: "bbox" }))).toBe(true);
    expect(reviewStatusApplies(CHOICES, draft({ element: "bbox", origin: "not_model" }))).toBe(
      false,
    );
    expect(reviewStatusApplies(CHOICES, draft({ element: "tracklet" }))).toBe(false);
  });
});

describe("what a draft lacks", () => {
  it("is the value of the attribute it filters on", () => {
    expect(missingChoice(draft({ attributeField: "category" }))).toBe(
      "Choose the value of the attribute.",
    );
    expect(missingChoice(draft({ attributeField: "category", attributeValue: "dog" }))).toBeNull();
  });
});

describe("the request that adds a draft's statistic", () => {
  it("carries the choices made, and none of those not made", () => {
    expect(
      toComposeRequest(
        draft({
          element: "bbox",
          measure: "area",
          aggregation: "max",
          attributeField: "category",
          attributeValue: " dog ",
          origin: "model",
          reviewStatus: "accepted",
          label: "  Biggest dog ",
        }),
      ),
    ).toEqual({
      choices: {
        level: "record",
        element: "bbox",
        measure: "area",
        aggregation: "max",
        attribute: { field: "category", value: "dog" },
        origin: "model",
        review_status: "accepted",
      },
      label: "Biggest dog",
      description: "",
    });
  });

  it("gives a count no aggregation", () => {
    expect(toComposeRequest(draft({ aggregation: "sum" })).choices.aggregation).toBeNull();
  });
});

describe("the statistics a dataset computed", () => {
  it("say when one was computed last, at its level", () => {
    const computed: ComputedStatistic[] = [
      { definition: definition({ level: "entity" }), job_id: "j1", computed_at: "2026-11-03" },
      { definition: definition(), job_id: "j2", computed_at: "2026-11-04" },
    ];

    expect(lastComputedAt(computed, definition())).toBe("2026-11-04");
    expect(lastComputedAt(computed, definition({ name: "mask_count" }))).toBeNull();
  });

  it("are titled by their label and unit", () => {
    expect(statisticTitle(definition())).toBe("Number of boxes");
    expect(statisticTitle(definition({ label: "Mean area", unit: "px²" }))).toBe("Mean area (px²)");
  });
});

describe("a statistic's value as a column shows it", () => {
  it("keeps a count whole, and a decimal readable", () => {
    expect(formatStatisticValue(3)).toBe("3");
    expect(formatStatisticValue(1234.5678)).toBe((1234.57).toLocaleString());
    expect(formatStatisticValue(0.0012345)).toBe(
      (0.00123).toLocaleString(undefined, { maximumSignificantDigits: 3 }),
    );
  });

  it("shows a dash where a record has no value", () => {
    expect(formatStatisticValue("")).toBe(NO_VALUE);
    expect(formatStatisticValue(null)).toBe(NO_VALUE);
  });
});
