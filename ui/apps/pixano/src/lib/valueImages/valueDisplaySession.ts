/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The range and the palette of each view of value images, in the dataset open in the Workspace
 * (UI-97, UI-98, DATA-63).
 *
 * - The palette of a view is the one that the person chose, remembered in this browser, else gray.
 * - The range of an image is, in this order: the range that the person set for its view,
 *   remembered in this browser; the default display range that its view declares; the range on
 *   which its view opened by itself, which is the automatic range of the first of its images shown
 *   that held two different valid, finite values; else its own automatic range. A file of another
 *   type than the declared one takes only the last (UI-108), and opens nothing.
 * - What the person sets is remembered by dataset and by the view's logical name, the range and
 *   the palette apart (`valueDisplaySettings.ts`). A range on which a view opened by itself is not:
 *   it lasts until the Workspace closes (`reset`), and ends with its dataset.
 *
 * The Workspace is not remounted between the records of a dataset, nor when the URL switches to
 * another dataset, so `configure` runs on every record and reads storage only when the dataset
 * changes. What the person sets is also kept in memory, by dataset: it wins over the stored copy
 * when storage is missing, or when the last write failed.
 */

import type { ValueRange } from "./exactNumbers";
import { DEFAULT_PALETTE, type PaletteName } from "./palettes";
import { holdsTwoValues, type ShownValueImage } from "./shownValueImage";
import {
  DEFAULT_VALUE_DISPLAY_SETTINGS,
  readStoredValueDisplaySettings,
  viewDisplayOf,
  writeStoredValueDisplaySettings,
  type ValueDisplaySettings,
} from "./valueDisplaySettings";
import { browserStorage, type KeyValueStorage } from "$lib/coloring/colorBySettings";

/** Where the range on which an image shows comes from (DATA-63, UI-97, UI-108). */
export type RangeSource =
  /** The range that the person set for its view, remembered in this browser (UI-98). */
  | "set"
  /** The default display range that its view declares (DATA-62). */
  | "default"
  /** The range on which its view opened by itself, until the Workspace closes (UI-97). */
  | "opened"
  /** Its own automatic range (DATA-60): a file of another type, or an image shown before its view opened. */
  | "own";

/** The range on which an image shows, and where it comes from. */
export interface ShownRange {
  readonly range: ValueRange;
  readonly source: RangeSource;
}

/** The ranges on which views opened by themselves, by the view's logical name. */
export type OpenedRanges = Readonly<Record<string, ValueRange>>;

const NO_OPENED_RANGES: OpenedRanges = Object.freeze({});

function openedRangeOf(opened: OpenedRanges, view: string): ValueRange | undefined {
  return Object.hasOwn(opened, view) ? opened[view] : undefined;
}

/** The range that the person set for a view, remembered in this browser, if any (UI-98). */
export function rememberedRangeOf(
  settings: ValueDisplaySettings,
  view: string,
): ValueRange | undefined {
  return viewDisplayOf(settings, view)?.range;
}

/** The palette of a view: the one that the person chose, else gray (UI-97). */
export function paletteOfView(settings: ValueDisplaySettings, view: string): PaletteName {
  return viewDisplayOf(settings, view)?.palette ?? DEFAULT_PALETTE;
}

/** The range on which an image shows (DATA-63, UI-97, UI-108). */
export function shownRangeOf(
  shown: ShownValueImage,
  settings: ValueDisplaySettings,
  opened: OpenedRanges,
): ShownRange {
  if (shown.otherType) return { range: shown.statistics.automaticRange, source: "own" };
  const set = rememberedRangeOf(settings, shown.view);
  if (set) return { range: set, source: "set" };
  const declared = shown.applicable?.defaultDisplayRange;
  if (declared) return { range: declared, source: "default" };
  const opening = openedRangeOf(opened, shown.view);
  if (opening) return { range: opening, source: "opened" };
  return { range: shown.statistics.automaticRange, source: "own" };
}

/**
 * The range on which the view of an image opens by itself when this image shows, or null when it
 * does not (UI-97): its automatic range, when nothing gives its view a range yet, neither the
 * person, nor the view's declaration, nor an image shown before, and it holds two different valid,
 * finite values. A file of another type than the declared one opens nothing (UI-108).
 */
export function openingRangeOf(
  shown: ShownValueImage,
  settings: ValueDisplaySettings,
  opened: OpenedRanges,
): ValueRange | null {
  if (shown.otherType || !holdsTwoValues(shown)) return null;
  if (rememberedRangeOf(settings, shown.view)) return null;
  if (shown.applicable?.defaultDisplayRange) return null;
  if (openedRangeOf(opened, shown.view)) return null;
  return shown.statistics.automaticRange;
}

/** What the Workspace knows of the ranges and the palettes of the dataset open in it. */
export interface ValueDisplaySession {
  /** The dataset open, or null before the first record and after the Workspace closes. */
  readonly datasetId: string | null;
  /** What the person set for its views, remembered in this browser (UI-98). */
  readonly settings: ValueDisplaySettings;
  /** The ranges on which its views opened by themselves (UI-97). */
  readonly opened: OpenedRanges;
  /**
   * Bind to the dataset of the record being opened, reading what the browser remembers of it when
   * the dataset changes; the views of another dataset open again. Returns true when it changed.
   */
  configure(datasetId: string): boolean;
  /** The Workspace closes: the ranges on which views opened by themselves end with it. */
  reset(): void;
  /** Change what the person set, and remember it; returns true when it changed. */
  apply(update: (settings: ValueDisplaySettings) => ValueDisplaySettings): boolean;
  /**
   * An image is shown: open its view on its automatic range when UI-97 says so
   * (`openingRangeOf`). Returns true when the view opened.
   */
  open(shown: ShownValueImage): boolean;
}

/**
 * The session of the ranges and the palettes of the Workspace.
 *
 * @param storage - The local storage of the browser, or null where there is none.
 */
export function createValueDisplaySession(
  storage: () => KeyValueStorage | null = browserStorage,
): ValueDisplaySession {
  let datasetId: string | null = null;
  let settings: ValueDisplaySettings = DEFAULT_VALUE_DISPLAY_SETTINGS;
  let opened: OpenedRanges = NO_OPENED_RANGES;
  const inMemory = new Map<string, ValueDisplaySettings>();
  // Datasets whose stored copy is older than the one in memory.
  const unsaved = new Set<string>();

  return {
    get datasetId() {
      return datasetId;
    },
    get settings() {
      return settings;
    },
    get opened() {
      return opened;
    },

    configure(nextDatasetId) {
      if (nextDatasetId === datasetId) return false;
      datasetId = nextDatasetId;
      const stored = readStoredValueDisplaySettings(storage(), nextDatasetId);
      const remembered = inMemory.get(nextDatasetId);
      settings =
        (unsaved.has(nextDatasetId) ? (remembered ?? stored) : (stored ?? remembered)) ??
        DEFAULT_VALUE_DISPLAY_SETTINGS;
      opened = NO_OPENED_RANGES;
      return true;
    },

    reset() {
      datasetId = null;
      settings = DEFAULT_VALUE_DISPLAY_SETTINGS;
      opened = NO_OPENED_RANGES;
    },

    apply(update) {
      const next = update(settings);
      if (next === settings) return false;
      settings = next;
      if (datasetId !== null) {
        inMemory.set(datasetId, next);
        if (writeStoredValueDisplaySettings(storage(), datasetId, next)) unsaved.delete(datasetId);
        else unsaved.add(datasetId);
      }
      return true;
    },

    open(shown) {
      const range = openingRangeOf(shown, settings, opened);
      if (range === null) return false;
      opened = { ...opened, [shown.view]: range };
      return true;
    },
  };
}
