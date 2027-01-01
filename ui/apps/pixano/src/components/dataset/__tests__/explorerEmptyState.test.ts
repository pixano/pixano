/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import ExplorerEmptyState from "../ExplorerEmptyState.svelte";

const noop = () => {};
const EMPTY = "This dataset is empty";
const FILL = "With existing images";

const shown = (props: {
  hasActiveQuery?: boolean;
  total?: number;
  filling?: boolean;
  onAddImages?: () => void;
}) =>
  render(ExplorerEmptyState, {
    props: { hasActiveQuery: false, total: 0, onClear: noop, onFirstPage: noop, ...props },
  }).body;

describe("ExplorerEmptyState", () => {
  it("says that a dataset of images is empty, and offers to fill it with existing images", () => {
    const body = shown({ onAddImages: noop });
    expect(body).toContain(EMPTY);
    expect(body).toContain(FILL);
  });

  it("offers nothing for a dataset that takes no images this way", () => {
    const body = shown({});
    expect(body).toContain(EMPTY);
    expect(body).not.toContain(FILL);
  });

  it("offers nothing while an import is filling the dataset, and says so", () => {
    const body = shown({ filling: true, onAddImages: noop });
    expect(body).toContain("An import is filling it");
    expect(body).not.toContain(FILL);
  });

  it("does not take a query that keeps no record for an empty dataset", () => {
    const body = shown({ hasActiveQuery: true, onAddImages: noop });
    expect(body).toContain("No matching records");
    expect(body).toContain("Clear filters");
    expect(body).not.toContain(EMPTY);
    expect(body).not.toContain(FILL);
  });

  it.each([false, true])(
    "does not take a page past the last record for an empty dataset (query: %s)",
    (hasActiveQuery) => {
      const body = shown({ hasActiveQuery, total: 3, onAddImages: noop });
      expect(body).toContain("No records on this page");
      expect(body).toContain("Go to the first page");
      expect(body).not.toContain(EMPTY);
      expect(body).not.toContain(FILL);
    },
  );
});
