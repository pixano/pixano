/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { toDatasetInfo } from "../adapters";
import { createDatasetOfImages, getDatasetInfo } from "../datasets";
import type { DatasetInfoResponse } from "../restTypes";

const fetchMock = vi.fn();

beforeEach(() => {
  vi.stubGlobal("fetch", fetchMock);
  vi.spyOn(console, "error").mockImplementation(() => undefined);
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  fetchMock.mockReset();
});

const described = (views: DatasetInfoResponse["views"]): DatasetInfoResponse => ({
  id: "d1",
  name: "pets",
  description: "",
  size: "0 B",
  preview: "",
  creation_date: "",
  bookmarks: [],
  workspace: "image",
  storage_mode: "",
  num_records: 0,
  views,
});

describe("createDatasetOfImages", () => {
  it("asks for a dataset of images, and for no kind of annotation", async () => {
    const answer = described({ image: { base: "Image", fields: {} } });
    fetchMock.mockResolvedValueOnce(new Response(JSON.stringify(answer), { status: 201 }));

    const dataset = await createDatasetOfImages({
      name: "pets",
      description: "",
      attributes: [{ name: "category", type: "str", collection: false }],
    });

    const [url, init] = fetchMock.mock.calls[0] as [string, RequestInit];
    expect([url, init.method]).toEqual(["/datasets", "POST"]);
    expect(JSON.parse(init.body as string)).toEqual({
      name: "pets",
      holds: "images",
      description: "",
      attributes: [{ name: "category", type: "str", collection: false }],
    });
    expect(dataset).toMatchObject({ id: "d1", num_items: 0, holdsImagesOnly: true });
  });
});

describe("getDatasetInfo", () => {
  it("fails with a 404 once the dataset has left the library", async () => {
    fetchMock.mockResolvedValueOnce(new Response("{}", { status: 404 }));
    await expect(getDatasetInfo("d1")).rejects.toMatchObject({ status: 404 });
    expect(fetchMock).toHaveBeenCalledWith("/datasets/d1/info", {});
  });
});

describe("holdsImagesOnly", () => {
  it.each([
    [{ image: { base: "Image" } }, true],
    [{ left: { base: "Image" }, right: { base: "Image" } }, true],
    [{ image: { base: "Image" }, text: { base: "Text" } }, false],
    [{ camera: { base: "SequenceFrame" } }, false],
    [{}, false],
    [undefined, false],
  ])("of the views %j is %s", (views, expected) => {
    expect(toDatasetInfo(described(views)).holdsImagesOnly).toBe(expected);
  });
});
