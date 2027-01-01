/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { toDataset, toDatasetBrowser, toDatasetSchema } from "../adapters";
import type { DatasetResponse, PaginatedResponse, RecordResponse } from "../restTypes";
import { BaseSchema, WorkspaceType } from "$lib/types/dataset";
import { getEntityProperties, getValidationSchemaAndFormInputs } from "$lib/utils/featureMapping";
import { validateEntityForm } from "$lib/utils/featureValidationSchemas";
import { pixelValuesErrorOfView, pixelValuesOfView } from "$lib/valueImages/pixelValues";
import { buildWorkspaceManifest } from "$lib/workspace/manifest";

const paginated = (items: RecordResponse[]): PaginatedResponse<RecordResponse> => ({
  items,
  total: items.length,
  limit: 20,
  offset: 0,
});

const columnType = (browser: ReturnType<typeof toDatasetBrowser>, name: string) =>
  browser.table_data.columns.find((col) => col.name === name)?.type;

it("preserves required attributes and typed defaults from the API through annotation forms", () => {
  const dto: DatasetResponse = {
    id: "dataset1",
    tables: { entities: "CustomEntity", bboxes: "BBox" },
    feature_values: {},
    info: {
      id: "dataset1",
      name: "Robot",
      description: "",
      size: "",
      preview: "",
      creation_date: "",
      bookmarks: [],
      workspace: "video",
      storage_mode: "embedded",
      num_records: 1,
      entity: {
        base: "Entity",
        name: "CustomEntity",
        fields: {
          category: { type: "str", collection: false, required: true },
          grasped: { type: "bool", collection: false, required: false, default: true },
          tags: { type: "str", collection: true, required: false, default: ["wood", "red"] },
          offsets: { type: "float", collection: true, required: false, default: [1.5, 2.5] },
        },
      },
      bbox: { base: "BBox", fields: {} },
    },
  };
  const manifest = buildWorkspaceManifest(toDatasetSchema(dto), WorkspaceType.VIDEO);
  const { inputs } = getValidationSchemaAndFormInputs(manifest, BaseSchema.BBox);
  expect(inputs.find((input) => input.name === "category")?.required).toBe(true);
  const values = getEntityProperties(inputs, {}, {});
  expect(values.entities).toEqual({
    category: "",
    grasped: true,
    tags: ["wood", "red"],
    offsets: [1.5, 2.5],
  });
  expect(validateEntityForm(inputs, values).success).toBe(false);
  values.entities.category = "block";
  expect(validateEntityForm(inputs, values).success).toBe(true);
});

describe("toDatasetBrowser list attributes", () => {
  it("renders a string[] attribute as a joined 'list' column", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([{ id: "0", split: "train", episode_index: 3, tasks: ["pick up the block"] }]),
    );
    expect(columnType(browser, "tasks")).toBe("list");
    expect(browser.table_data.rows[0].tasks).toBe("pick up the block");
    // scalars keep their inferred types
    expect(columnType(browser, "episode_index")).toBe("int");
    expect(columnType(browser, "split")).toBe("str");
    expect(browser.table_data.rows[0].episode_index).toBe(3);
  });

  it("joins multiple list items with '; '", () => {
    const browser = toDatasetBrowser("ds", paginated([{ id: "0", tasks: ["a", "b"] }]));
    expect(browser.table_data.rows[0].tasks).toBe("a; b");
  });

  it("keeps an empty list as an empty-string column", () => {
    const browser = toDatasetBrowser("ds", paginated([{ id: "0", tasks: [] }]));
    expect(columnType(browser, "tasks")).toBe("list");
    expect(browser.table_data.rows[0].tasks).toBe("");
  });

  it("preserves the backend row order (no client-side re-sort) and drops semantic_search", () => {
    const browser = toDatasetBrowser("ds", paginated([{ id: "b" }, { id: "a" }, { id: "c" }]));
    // Rows must keep the server-sent order, not be re-sorted client-side.
    expect(browser.table_data.rows.map((r) => r.id)).toEqual(["b", "a", "c"]);
    expect("semantic_search" in browser).toBe(false);
  });

  it("infers bool columns and never turns view_previews into a record column", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([
        {
          id: "0",
          reviewed: true,
          view_previews: {
            image: { resource: "views", id: "v0", kind: "image", preview_url: "/blob/v0" },
          },
        },
      ]),
    );
    expect(columnType(browser, "reviewed")).toBe("bool");
    expect(columnType(browser, "view_previews")).toBeUndefined();
    // the preview surfaces as its own column, typed by the preview kind
    expect(columnType(browser, "image")).toBe("image");
    expect(browser.table_data.rows[0].image).toBe("/blob/v0");
  });
});

describe("toDatasetBrowser card_data", () => {
  it("builds one card per record with previews, badges and custom attrs", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([
        {
          id: "r0",
          split: "train",
          status: "new",
          created_at: "2026-01-01",
          scene: "urban",
          view_previews: {
            rgb: { resource: "images", id: "i0", kind: "image", preview_url: "/i0?size=256" },
            thermal: { resource: "images", id: "i1", kind: "image", preview_url: "/i1?size=256" },
          },
        },
      ]),
    );
    const card = browser.card_data?.[0];
    if (!card) throw new Error("card_data missing");
    expect(card.id).toBe("r0");
    expect(card.split).toBe("train");
    expect(card.status).toBe("new");
    expect(card.previews.map((p) => p.name)).toEqual(["rgb", "thermal"]);
    expect(card.previews[0].url).toBe("/i0?size=256");
    // system fields are excluded from the attr line; customs are kept
    expect(card.attrs).toEqual({ scene: "urban" });
  });

  it("maps a text preview to an excerpt (card) and a str column (table)", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([
        {
          id: "r0",
          view_previews: {
            text: { resource: "texts", id: "t0", kind: "text", preview_url: "", excerpt: "lorem" },
          },
        },
      ]),
    );
    const card = browser.card_data?.[0];
    if (!card) throw new Error("card_data missing");
    expect(card.previews[0]).toMatchObject({ kind: "text", resource: "texts", excerpt: "lorem" });
    // the table shows the excerpt string, not an empty preview URL
    expect(columnType(browser, "text")).toBe("str");
    expect(browser.table_data.rows[0].text).toBe("lorem");
  });

  it("carries _distance into the card in ranked mode", () => {
    const browser = toDatasetBrowser("ds", paginated([{ id: "r0", _distance: 0.42 }]));
    expect(browser.card_data?.[0].distance).toBe(0.42);
    expect(browser.card_data?.[0].attrs).toEqual({});
  });
});

describe("toDatasetBrowser statistics", () => {
  it("gives each statistic the dataset computed a column, named as the explorer names it", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([
        {
          id: "a",
          computed_values: {
            "record_statistics.bbox_count": 3,
            "record_statistics.bbox_area_mean_px": 10.5,
          },
        },
        {
          id: "b",
          computed_values: {
            "record_statistics.bbox_count": 0,
            "record_statistics.bbox_area_mean_px": null,
          },
        },
      ]),
    );

    expect(
      browser.table_data.rows.map((row) => row["record_statistics.bbox_area_mean_px"]),
    ).toEqual([10.5, ""]);
    expect(columnType(browser, "record_statistics.bbox_count")).toBe("statistic");
    expect(columnType(browser, "computed_values")).toBeUndefined();
    expect(browser.card_data?.[0].attrs).not.toHaveProperty("computed_values");
  });
});

describe("toDatasetBrowser without statistics", () => {
  it("shows no statistic column for a page whose records carry none", () => {
    const browser = toDatasetBrowser(
      "ds",
      paginated([{ id: "a", computed_values: null }, { id: "b" }]),
    );

    expect(browser.table_data.columns.map((column) => column.name)).not.toContain(
      "computed_values",
    );
    expect(browser.table_data.columns.some((column) => column.type === "statistic")).toBe(false);
  });
});

describe("toDataset pixel values (DATA-62, DATA-66, API-95)", () => {
  /** `GET /datasets/{id}` as the browser reads it, with `response.json()`, its views given. */
  const datasetAnswer = (views: string): DatasetResponse =>
    JSON.parse(`{
      "id": "ds", "path": "/data/library/ds", "previews_path": "", "thumbnail": "",
      "tables": {"records": "Record", "images": "Image"}, "feature_values": {},
      "info": {
        "id": "ds", "name": "Depths", "description": "", "size": "", "preview": "",
        "creation_date": "", "bookmarks": [], "workspace": "image", "storage_mode": "embedded",
        "num_records": 1, "views": ${views}
      }
    }`) as DatasetResponse;

  it("gives the workspace the pixel values of each view, by its logical name", () => {
    const dataset = toDataset(
      datasetAnswer(`{
        "rgb": {"type": "image", "pixel_values": null},
        "depth": {"type": "image", "pixel_values": {
          "modality": "depth", "dtype": "uint16", "unit": "m", "scale": 0.001, "offset": 0,
          "valid_range": [200, 10000], "invalid_values": [0, 65535],
          "default_display_range": [500, 4000]
        }}
      }`),
    );
    expect(pixelValuesOfView(dataset.pixelValues, "rgb")).toBeNull();
    expect(pixelValuesOfView(dataset.pixelValues, "depth")).toEqual({
      modality: "depth",
      dtype: "uint16",
      unit: "m",
      scale: 0.001,
      offset: 0,
      validRange: { min: 200, max: 10000 },
      invalidValues: [0, 65535],
      defaultDisplayRange: { min: 500, max: 4000 },
    });
    expect(dataset.pixelValues.errors).toEqual({});
  });

  it("keeps exact a whole number that JSON writes as the string of its digits", () => {
    const dataset = toDataset(
      datasetAnswer(`{
        "deep": {"type": "image", "pixel_values": {
          "modality": "depth", "dtype": "uint64", "unit": null, "scale": 1, "offset": 0,
          "valid_range": [1, "18446744073709551614"],
          "invalid_values": [0, "18446744073709551615"],
          "default_display_range": ["9007199254740993", "18446744073709551614"]
        }}
      }`),
    );
    const deep = pixelValuesOfView(dataset.pixelValues, "deep");
    // Two numbers that a 64-bit float would make one, 2^64, stay two (DATA-66).
    expect(deep?.invalidValues).toEqual([0, 18446744073709551615n]);
    expect(deep?.validRange).toEqual({ min: 1, max: 18446744073709551614n });
    expect(deep?.defaultDisplayRange).toEqual({
      min: 9007199254740993n,
      max: 18446744073709551614n,
    });
  });

  it("opens a dataset whose view declares pixel values that cannot be read, and says why", () => {
    const dataset = toDataset(
      datasetAnswer(`{
        "thermal": {"type": "image", "pixel_values": {
          "modality": "thermal", "dtype": "uint16", "unit": "°C", "scale": 0, "offset": 0,
          "valid_range": null, "invalid_values": [], "default_display_range": null
        }}
      }`),
    );
    expect(pixelValuesOfView(dataset.pixelValues, "thermal")).toBeNull();
    expect(pixelValuesErrorOfView(dataset.pixelValues, "thermal")).toBe(
      "The pixel values of the view 'thermal' cannot be read: the scale of a conversion must not be 0",
    );
  });

  it("gives none for a dataset whose description lists no view", () => {
    const dto = datasetAnswer("{}");
    delete dto.info.views;
    expect(toDataset(dto).pixelValues).toEqual({ views: {}, errors: {} });
  });
});
