/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { render } from "svelte/server";
import { describe, expect, it, vi } from "vitest";

import RecordFilterBar from "../RecordFilterBar.svelte";
import { embeddingsView } from "$lib/utils/embeddingSpaces";

// The shared components load those of the canvas, which need a browser.
vi.mock("$lib/ui", () => ({ Select: {} }));

const noop = () => {};

const NO_SEARCH = { modes: [], models: [] };

/** The opening tag of the button that adds images, or none. */
const addImages = (props: { filling?: boolean; onAddImages?: () => void }) => {
  const { body } = render(RecordFilterBar, {
    props: {
      filterSchema: { table: "records", columns: [], search: NO_SEARCH },
      filters: [],
      q: "",
      total: 3,
      embeddings: embeddingsView(NO_SEARCH, [], undefined),
      onApply: noop,
      ...props,
    },
  });
  return body.split("<button").find((button) => button.includes("Add images"));
};

describe("Add images, in the toolbar", () => {
  it("is offered for a dataset that takes images this way, and for no other", () => {
    expect(addImages({ onAddImages: noop })).not.toMatch(/ disabled[ =>]/);
    expect(addImages({})).toBeUndefined();
  });

  it("waits for the end of the import that is filling the dataset, and says so", () => {
    const button = addImages({ onAddImages: noop, filling: true });
    expect(button).toMatch(/ disabled[ =>]/);
    expect(button).toContain("An import is filling this dataset");
  });
});
