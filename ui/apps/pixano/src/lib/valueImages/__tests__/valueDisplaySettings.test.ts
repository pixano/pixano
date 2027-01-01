/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  decodeValueDisplaySettings,
  DEFAULT_VALUE_DISPLAY_SETTINGS,
  encodeValueDisplaySettings,
  readStoredValueDisplaySettings,
  valueDisplayStorageKey,
  viewDisplayOf,
  withoutViewPalette,
  withoutViewRange,
  withViewPalette,
  withViewRange,
  writeStoredValueDisplaySettings,
} from "../valueDisplaySettings";
import type { KeyValueStorage } from "$lib/coloring/colorBySettings";

function memoryStorage(): KeyValueStorage & { items: Map<string, string> } {
  const items = new Map<string, string>();
  return {
    items,
    getItem: (key) => items.get(key) ?? null,
    setItem: (key, value) => void items.set(key, value),
    removeItem: (key) => void items.delete(key),
  };
}

const failing: KeyValueStorage = {
  getItem: () => {
    throw new Error("denied");
  },
  setItem: () => {
    throw new Error("full");
  },
  removeItem: () => {
    throw new Error("denied");
  },
};

const roundTrip = (settings: ReturnType<typeof withViewRange>) =>
  decodeValueDisplaySettings(encodeValueDisplaySettings(settings));

describe("what the browser remembers of the value images of a dataset (UI-98)", () => {
  it("lives under a key of its own for each dataset", () => {
    expect(valueDisplayStorageKey("ds-1")).toBe("pixano.workspace.valueImages.ds-1");
  });

  it("keeps the numbers of a range exactly, whole numbers beyond 2^53 as their digits (DATA-66)", () => {
    const range = { min: 18446744073709551614n, max: 18446744073709551615n };
    const settings = withViewRange(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", range);
    const encoded = encodeValueDisplaySettings(settings);
    expect(encoded).toBe(
      '{"v":1,"views":{"depth":{"range":["18446744073709551614","18446744073709551615"]}}}',
    );
    expect(viewDisplayOf(decodeValueDisplaySettings(encoded), "depth")).toEqual({ range });

    const decimals = { min: -0.1, max: 0.30000000000000004 };
    expect(
      viewDisplayOf(roundTrip(withViewRange(settings, "thermal", decimals)), "thermal"),
    ).toEqual({ range: decimals });
    const tiny = { min: 5e-324, max: 1.7976931348623157e308 };
    expect(viewDisplayOf(roundTrip(withViewRange(settings, "x", tiny)), "x")).toEqual({
      range: tiny,
    });
  });

  it("keeps the range and the palette of a view apart: a palette set alone sets no range", () => {
    const palette = withViewPalette(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", "turbo");
    expect(viewDisplayOf(roundTrip(palette), "depth")).toEqual({ palette: "turbo" });
    const both = withViewRange(palette, "depth", { min: 1000, max: 1200 });
    expect(viewDisplayOf(roundTrip(both), "depth")).toEqual({
      palette: "turbo",
      range: { min: 1000, max: 1200 },
    });
    expect(viewDisplayOf(withoutViewRange(both, "depth"), "depth")).toEqual({ palette: "turbo" });
    expect(viewDisplayOf(withoutViewPalette(both, "depth"), "depth")).toEqual({
      range: { min: 1000, max: 1200 },
    });
    expect(viewDisplayOf(withoutViewPalette(palette, "depth"), "depth")).toBeUndefined();
  });

  it("keeps each view apart, by its logical name", () => {
    const settings = withViewPalette(
      withViewRange(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", { min: 0, max: 1 }),
      "thermal",
      "magma",
    );
    expect(viewDisplayOf(settings, "depth")).toEqual({ range: { min: 0, max: 1 } });
    expect(viewDisplayOf(settings, "thermal")).toEqual({ palette: "magma" });
    expect(viewDisplayOf(settings, "rgb")).toBeUndefined();
  });

  it("takes no range whose minimum is not below its maximum (UI-95), and changes nothing for the same one", () => {
    const settings = withViewRange(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", { min: 1, max: 2 });
    expect(withViewRange(settings, "depth", { min: 2, max: 2 })).toBe(settings);
    expect(withViewRange(settings, "depth", { min: 3n, max: 2 })).toBe(settings);
    expect(withViewRange(settings, "depth", { min: 1, max: 2n })).toBe(settings);
    expect(withViewPalette(settings, "depth", "jet" as never)).toBe(settings);
    expect(withViewRange(settings, "", { min: 1, max: 3 })).toBe(settings);
    expect(withoutViewRange(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth")).toBe(
      DEFAULT_VALUE_DISPLAY_SETTINGS,
    );
  });

  it("forgets the views set longest ago beyond 64", () => {
    let settings = DEFAULT_VALUE_DISPLAY_SETTINGS;
    for (let view = 0; view < 65; view++)
      settings = withViewPalette(settings, `view ${view}`, "turbo");
    expect(Object.keys(settings.views)).toHaveLength(64);
    expect(viewDisplayOf(settings, "view 0")).toBeUndefined();
    expect(viewDisplayOf(settings, "view 64")).toEqual({ palette: "turbo" });
  });

  it("reads a view named __proto__ as any other", () => {
    const settings = withViewPalette(DEFAULT_VALUE_DISPLAY_SETTINGS, "__proto__", "viridis");
    expect(viewDisplayOf(roundTrip(settings), "__proto__")).toEqual({ palette: "viridis" });
    expect(viewDisplayOf(DEFAULT_VALUE_DISPLAY_SETTINGS, "constructor")).toBeUndefined();
  });

  it("falls back to nothing remembered for what it cannot read, view by view", () => {
    for (const raw of [null, undefined, "", "{", "[]", '{"v":2,"views":{}}', '{"v":1}']) {
      expect(decodeValueDisplaySettings(raw)).toEqual(DEFAULT_VALUE_DISPLAY_SETTINGS);
    }
    const raw = JSON.stringify({
      v: 1,
      views: {
        a: { range: [2, 1], palette: "jet" },
        b: { range: ["1.5", 2], palette: "magma" },
        c: { range: [0, "18446744073709551615"] },
        d: "turbo",
        [`${"x".repeat(600)}`]: { palette: "gray" },
      },
    });
    expect(decodeValueDisplaySettings(raw)).toEqual({
      views: { b: { palette: "magma" }, c: { range: { min: 0, max: 18446744073709551615n } } },
    });
  });

  it("is stored in the browser, and removed when nothing is left", () => {
    const storage = memoryStorage();
    const settings = withViewRange(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", {
      min: 0.25,
      max: 0.75,
    });
    expect(writeStoredValueDisplaySettings(storage, "ds", settings)).toBe(true);
    expect(storage.items.get("pixano.workspace.valueImages.ds")).toBe(
      '{"v":1,"views":{"depth":{"range":[0.25,0.75]}}}',
    );
    expect(readStoredValueDisplaySettings(storage, "ds")).toEqual(settings);
    expect(readStoredValueDisplaySettings(storage, "other")).toBeNull();
    expect(
      writeStoredValueDisplaySettings(storage, "ds", withoutViewRange(settings, "depth")),
    ).toBe(true);
    expect(storage.items.size).toBe(0);
  });

  it("does without a storage that is missing or fails", () => {
    expect(readStoredValueDisplaySettings(null, "ds")).toBeNull();
    expect(writeStoredValueDisplaySettings(null, "ds", DEFAULT_VALUE_DISPLAY_SETTINGS)).toBe(false);
    expect(readStoredValueDisplaySettings(failing, "ds")).toBeNull();
    const settings = withViewPalette(DEFAULT_VALUE_DISPLAY_SETTINGS, "depth", "turbo");
    expect(writeStoredValueDisplaySettings(failing, "ds", settings)).toBe(false);
  });
});
