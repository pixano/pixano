/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import type { OverviewCard } from "$lib/api/overviewApi";
import { everyCard, overviewCardOf, recordsOfBar, subjectLabel } from "$lib/dashboard/cards";

function card(overrides: Partial<OverviewCard>): OverviewCard {
  return {
    id: "statistic:bbox_count",
    group: "annotations",
    label: "Number of boxes",
    unit: "",
    subject: "record",
    kind: "histogram",
    population: 10,
    missing: 0,
    counted_by_split: {},
    filter_column: "record_statistics.bbox_count",
    whole_values: true,
    minimum: 1,
    maximum: 3,
    mean: 2,
    median: 2,
    bars: [
      { start: 1, end: 2, count: 4, by_split: {} },
      { start: 2, end: 4, count: 6, by_split: {} },
    ],
    values: [],
    distinct: 0,
    others: 0,
    others_by_split: {},
    ...overrides,
  };
}

const split = card({
  id: "field:split",
  group: "records",
  label: "Split",
  kind: "values",
  filter_column: "split",
  bars: [],
  values: [{ value: "train", count: 5, by_split: {} }],
});
const width = card({
  id: "image:images:width",
  group: "media",
  subject: "image",
  filter_column: null,
});
const boxes = card({});

describe("everyCard", () => {
  it("lists the overview's cards in its order of parts, splits off unless asked", () => {
    expect(everyCard([boxes, width, split], { "image:images:width": true })).toEqual([
      { card_id: "field:split", by_split: false },
      { card_id: "image:images:width", by_split: true },
      { card_id: "statistic:bbox_count", by_split: false },
    ]);
  });
});

describe("overviewCardOf", () => {
  it("finds a view's card in the overview, or none once it is gone", () => {
    expect(overviewCardOf([split, boxes], { card_id: "field:split", by_split: false })).toBe(split);
    expect(overviewCardOf([split], { card_id: "statistic:gone", by_split: false })).toBeNull();
  });
});

describe("subjectLabel", () => {
  it("names what holds a card's values", () => {
    expect(subjectLabel(width)).toBe("Per image");
    expect(subjectLabel(boxes)).toBe("Per record");
  });
});

describe("recordsOfBar", () => {
  it("opens a histogram's records sorted on its column", () => {
    const opening = recordsOfBar(boxes, 1);
    expect(opening?.sort).toBe("record_statistics.bbox_count");
    expect(opening?.filters).toHaveLength(2);
  });

  it("opens a value's records unsorted", () => {
    const opening = recordsOfBar(split, 0);
    expect(opening?.sort).toBeNull();
    expect(opening?.filters).toHaveLength(1);
  });

  it("opens nothing for a card whose values are not the records' own", () => {
    expect(recordsOfBar(width, 0)).toBeNull();
  });
});
