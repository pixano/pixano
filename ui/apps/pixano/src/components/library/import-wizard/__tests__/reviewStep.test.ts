/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { render } from "svelte/server";
import { describe, expect, it } from "vitest";

import { formatPixelValueNumber, pixelValueLines } from "../pixelValues";
import ReviewStep from "../ReviewStep.svelte";
import type { ImportPlanResponse, PixelValues, SchemaDescriptor } from "$lib/api/restTypes";

// What Review shows of the views of a plan, rendered as the server renders it: these tests read
// the markup, not a click (UI-109).

/** Pixel values read from the JSON of a plan, as the wizard reads it. */
const fromJson = (json: string): PixelValues => JSON.parse(json) as PixelValues;

// The pixel values as the server writes them in a plan (API-95): every field, the defaults too.
const DEPTH = fromJson(
  '{"modality": "depth", "dtype": "uint16", "unit": "m", "scale": 0.001, "offset": 0.0, ' +
    '"valid_range": [1, 65534], "invalid_values": [0, 65535], "default_display_range": [500, 8000]}',
);
// Whole numbers beyond 2^53 - 1 are strings of digits in JSON (DATA-66).
const LABELS = fromJson(
  '{"modality": "label", "dtype": "uint64", "unit": null, "scale": 1.0, "offset": 0.0, ' +
    '"valid_range": [0, "18446744073709551614"], "invalid_values": ["18446744073709551615"], ' +
    '"default_display_range": null}',
);
const THERMAL = fromJson(
  '{"modality": "thermal", "dtype": "float32", "unit": null, "scale": 1.0, "offset": 0.0, ' +
    '"valid_range": null, "invalid_values": [], "default_display_range": null}',
);

const planWith = (views: Record<string, SchemaDescriptor>): ImportPlanResponse => ({
  format: "pixano_jsonl",
  importer_version: "1",
  splits: { default: 2 },
  totals: { records: 2, media_bytes: null, estimated: false },
  inferred_schema: { views },
  report: { findings: {} },
  previews: [],
});

/** The text a person reads, tags and the spacing between them dropped. */
const text = (markup: string): string =>
  markup
    .replace(/<!--.*?-->/g, "")
    .replace(/<[^>]+>/g, " ")
    .replace(/\s+/g, " ")
    .trim();

/** The text of the Media views of Review, for these views. */
const mediaViews = (views: Record<string, SchemaDescriptor>): string => {
  const { body } = render(ReviewStep, {
    props: { analyzing: false, analyzeError: "", plan: planWith(views), datasetName: "scans" },
  });
  const page = text(body);
  return page.slice(page.indexOf("Media views"), page.indexOf("Annotation setup"));
};

describe("Review — the pixel values of each view (UI-109)", () => {
  it("shows with a view the pixel values it declares", () => {
    expect(mediaViews({ depth: { base: "Image", pixel_values: DEPTH } })).toBe(
      "Media views depth Images Pixel values Modality depth Type uint16 Unit m Scale 0.001 " +
        "Valid range 1 to 65534 Invalid values 0, 65535 Default display range 500 to 8000 " +
        "Ranges and invalid values are numbers as the files hold them, before the conversion. ",
    );
  });

  it("writes every number exactly, a whole number beyond 2^53 - 1 by its digits", () => {
    const shown = mediaViews({ labels: { base: "Image", pixel_values: LABELS } });
    expect(shown).toBe(
      "Media views labels Images Pixel values Modality label Type uint64 " +
        "Valid range 0 to 18446744073709551614 Invalid values 18446744073709551615 ",
    );
  });

  it("leaves out the fields that keep their default", () => {
    expect(mediaViews({ thermal: { base: "Image", pixel_values: THERMAL } })).toBe(
      "Media views thermal Images Pixel values Modality thermal Type float32 ",
    );
  });

  it("shows nothing new with a view that declares nothing", () => {
    const declaresNothing = mediaViews({ rgb: { base: "Image", pixel_values: null } });
    expect(declaresNothing).toBe("Media views rgb Images ");
    expect(mediaViews({ rgb: { base: "Image" } })).toBe(declaresNothing);
  });

  it("shows the pixel values of each view beside the views that declare none", () => {
    expect(
      mediaViews({
        depth: { base: "Image", pixel_values: THERMAL },
        rgb: { base: "Image", pixel_values: null },
      }),
    ).toBe("Media views depth Images Pixel values Modality thermal Type float32 rgb Images ");
  });
});

describe("pixelValueLines", () => {
  it("is empty for a view that declares no pixel values", () => {
    expect(pixelValueLines(null)).toEqual([]);
    expect(pixelValueLines(undefined)).toEqual([]);
  });

  it("shows an offset, and a scale or an offset written as digits", () => {
    const lines = pixelValueLines({
      ...LABELS,
      dtype: "int64",
      scale: 2,
      offset: "-9007199254740993",
    });
    expect(lines).toContainEqual({ label: "Scale", value: "2" });
    expect(lines).toContainEqual({ label: "Offset", value: "-9007199254740993" });
  });

  it("writes a JSON number as the shortest text that reads back as it", () => {
    expect(formatPixelValueNumber(0.001)).toBe("0.001");
    expect(formatPixelValueNumber(1e-7)).toBe("1e-7");
    expect(formatPixelValueNumber(-0.5)).toBe("-0.5");
    expect(formatPixelValueNumber(65535)).toBe("65535");
    expect(formatPixelValueNumber("18446744073709551615")).toBe("18446744073709551615");
  });
});
