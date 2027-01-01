/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import ExplorerEmptyState from "../ExplorerEmptyState.svelte";

const noop = () => {};
const FILL = "With existing images";

describe("ExplorerEmptyState", () => {
  it("says that a dataset of images is empty, and offers to fill it with existing images", () => {
    const { body } = render(ExplorerEmptyState, {
      props: { hasActiveQuery: false, onAddImages: noop },
    });
    expect(body).toContain("This dataset is empty");
    expect(body).toContain(FILL);
  });

  it("offers nothing for a dataset that takes no images this way", () => {
    const { body } = render(ExplorerEmptyState, { props: { hasActiveQuery: false } });
    expect(body).toContain("This dataset is empty");
    expect(body).not.toContain(FILL);
  });

  it("offers nothing while an import is filling the dataset, and says so", () => {
    const { body } = render(ExplorerEmptyState, {
      props: { hasActiveQuery: false, filling: true, onAddImages: noop },
    });
    expect(body).toContain("An import is filling it");
    expect(body).not.toContain(FILL);
  });

  it("does not take filters that keep no record for an empty dataset", () => {
    const { body } = render(ExplorerEmptyState, {
      props: { hasActiveQuery: true, onClear: noop, onAddImages: noop },
    });
    expect(body).toContain("No matching records");
    expect(body).toContain("Clear filters");
    expect(body).not.toContain(FILL);
  });
});
