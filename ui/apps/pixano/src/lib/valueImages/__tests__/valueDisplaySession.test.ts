/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import type { PixelValuesJson } from "../pixelValues";
import type { ShownValueImage } from "../shownValueImage";
import {
  createValueDisplaySession,
  paletteOfView,
  rememberedRangeOf,
  shownRangeOf,
  type ValueDisplaySession,
} from "../valueDisplaySession";
import {
  valueDisplayStorageKey,
  withoutViewRange,
  withViewPalette,
  withViewRange,
} from "../valueDisplaySettings";
import { memoryStorage, shownOf } from "./shownImages";

// The range and the palette on which the images of a view open, and what the browser remembers
// of them (UI-97, UI-98, DATA-63).

const DEPTH: PixelValuesJson = { modality: "depth", dtype: "uint16", invalid_values: [0] };
const DEPTH_WITH_DEFAULT: PixelValuesJson = { ...DEPTH, default_display_range: [500, 4000] };

/** The range on which an image shows in a session, and where it comes from. */
function shownIn(session: ValueDisplaySession, shown: ShownValueImage) {
  session.open(shown);
  return shownRangeOf(shown, session.settings, session.opened);
}

/** An image of a view, of whole numbers from `low` to `high`. */
const ramp = (view: string, low: number, high: number, declared: PixelValuesJson | null = null) =>
  shownOf(
    view,
    "uint16",
    Array.from({ length: high - low + 1 }, (_, index) => low + index),
    declared,
  );

describe("the range on which the images of a view open (UI-97, DATA-63)", () => {
  it("is the default display range that the view declares, when nobody set one", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    expect(shownIn(session, ramp("depth", 1, 6, DEPTH_WITH_DEFAULT))).toEqual({
      range: { min: 500, max: 4000 },
      source: "default",
    });
    expect(session.opened).toEqual({});
  });

  it("is, without one, the automatic range of the first image that holds two different values", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    // An empty image, then a constant one, show on their own automatic range (DATA-60)…
    expect(shownIn(session, shownOf("depth", "uint16", [0, 0, 0], DEPTH))).toEqual({
      range: { min: 0, max: 1 },
      source: "own",
    });
    expect(shownIn(session, shownOf("depth", "uint16", [7, 7, 0], DEPTH))).toEqual({
      range: { min: 7, max: 8 },
      source: "own",
    });
    // … and the first one with values opens the view on its own: 1 to 6, as the 6 pixels of
    // tests/assets/depth_images/000934.png.
    expect(shownIn(session, ramp("depth", 1, 6, DEPTH))).toEqual({
      range: { min: 1, max: 6 },
      source: "opened",
    });
    // The range then stays from image to image, and from record to record.
    expect(shownIn(session, ramp("depth", 4000, 5000, DEPTH))).toEqual({
      range: { min: 1, max: 6 },
      source: "opened",
    });
    expect(shownIn(session, shownOf("depth", "uint16", [9, 9], DEPTH)).range).toEqual({
      min: 1,
      max: 6,
    });
  });

  it("is not opened by a file of another type, which shows on its own automatic range (UI-108)", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    const otherType = shownOf("depth", "float32", [0.5, 1.5, 2.5], DEPTH_WITH_DEFAULT);
    expect(otherType.otherType).toBe(true);
    expect(shownIn(session, otherType)).toEqual({ range: { min: 0.5, max: 2.5 }, source: "own" });
    expect(session.opened).toEqual({});
    // Nor does it take the range of the view, however it opened.
    const plain = createValueDisplaySession(() => null);
    plain.configure("ds");
    shownIn(plain, ramp("depth", 1, 6, DEPTH));
    expect(shownIn(plain, shownOf("depth", "float32", [0.5, 2.5], DEPTH)).range).toEqual({
      min: 0.5,
      max: 2.5,
    });
    plain.apply((settings) => withViewRange(settings, "depth", { min: 100, max: 200 }));
    expect(shownIn(plain, shownOf("depth", "float32", [0.5, 2.5], DEPTH)).source).toBe("own");
  });

  it("is the range that the person set, before any other", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    shownIn(session, ramp("depth", 1, 6, DEPTH_WITH_DEFAULT));
    session.apply((settings) => withViewRange(settings, "depth", { min: -0.25, max: 0.75 }));
    expect(shownIn(session, ramp("depth", 1, 6, DEPTH_WITH_DEFAULT))).toEqual({
      range: { min: -0.25, max: 0.75 },
      source: "set",
    });
    // Forgotten, it gives way to the default display range again.
    session.apply((settings) => withoutViewRange(settings, "depth"));
    expect(shownIn(session, ramp("depth", 1, 6, DEPTH_WITH_DEFAULT)).source).toBe("default");
  });

  it("is the view's own: each view of a record opens on its images", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    expect(shownIn(session, ramp("depth", 1, 6)).range).toEqual({ min: 1, max: 6 });
    expect(shownIn(session, ramp("thermal", 300, 400)).range).toEqual({ min: 301, max: 399 });
    expect(shownIn(session, ramp("depth", 300, 400)).range).toEqual({ min: 1, max: 6 });
  });

  it("ends when the Workspace closes, and with its dataset", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    shownIn(session, ramp("depth", 1, 6));
    session.reset();
    session.configure("ds");
    expect(shownIn(session, ramp("depth", 300, 400)).range).toEqual({ min: 301, max: 399 });
    session.configure("other");
    expect(shownIn(session, ramp("depth", 1, 6)).range).toEqual({ min: 1, max: 6 });
  });
});

describe("the palette of a view (UI-97)", () => {
  it("is gray until the person chooses another", () => {
    const session = createValueDisplaySession(() => null);
    session.configure("ds");
    expect(paletteOfView(session.settings, "depth")).toBe("gray");
    session.apply((settings) => withViewPalette(settings, "depth", "turbo"));
    expect(paletteOfView(session.settings, "depth")).toBe("turbo");
    expect(paletteOfView(session.settings, "thermal")).toBe("gray");
  });
});

describe("what the browser remembers (UI-98)", () => {
  it("is what the person set, by dataset and by view, the range and the palette apart", () => {
    const storage = memoryStorage();
    const session = createValueDisplaySession(() => storage);
    session.configure("ds");
    session.apply((settings) => withViewPalette(settings, "depth", "viridis"));
    // A palette set alone sets no range.
    expect(JSON.parse(storage.items.get(valueDisplayStorageKey("ds")) ?? "null")).toEqual({
      v: 1,
      views: { depth: { palette: "viridis" } },
    });
    session.apply((settings) => withViewRange(settings, "depth", { min: 500, max: 1500 }));
    session.reset();

    const next = createValueDisplaySession(() => storage);
    next.configure("ds");
    expect(rememberedRangeOf(next.settings, "depth")).toEqual({ min: 500, max: 1500 });
    expect(paletteOfView(next.settings, "depth")).toBe("viridis");
    next.configure("other");
    expect(rememberedRangeOf(next.settings, "depth")).toBeUndefined();
    expect(paletteOfView(next.settings, "depth")).toBe("gray");
  });

  it("is never the range on which a view opened by itself", () => {
    const storage = memoryStorage();
    const session = createValueDisplaySession(() => storage);
    session.configure("ds");
    shownIn(session, ramp("depth", 1, 6));
    expect(session.opened).toEqual({ depth: { min: 1, max: 6 } });
    expect(storage.items.size).toBe(0);
    expect(rememberedRangeOf(session.settings, "depth")).toBeUndefined();
  });

  it("reads back a typed range unchanged, a whole number beyond 2^53 included (DATA-66)", () => {
    const storage = memoryStorage();
    const session = createValueDisplaySession(() => storage);
    session.configure("ds");
    const range = { min: -0.25, max: 18446744073709551615n };
    session.apply((settings) => withViewRange(settings, "deep", range));
    session.reset();
    const next = createValueDisplaySession(() => storage);
    next.configure("ds");
    const remembered = rememberedRangeOf(next.settings, "deep");
    expect(remembered?.min).toBe(-0.25);
    expect(remembered?.max).toBe(18446744073709551615n);
  });

  it("keeps in memory what the storage could not keep, while the app stays open", () => {
    const storage = memoryStorage();
    const session = createValueDisplaySession(() => storage);
    session.configure("ds");
    storage.failing = true;
    session.apply((settings) => withViewRange(settings, "depth", { min: 10, max: 20 }));
    session.reset();
    session.configure("ds");
    expect(rememberedRangeOf(session.settings, "depth")).toEqual({ min: 10, max: 20 });
  });
});
