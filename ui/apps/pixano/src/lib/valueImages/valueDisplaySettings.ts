/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The range and the palette that the person set for the value images of each view, kept in this
 * browser's local storage, by dataset and by the view's logical name (UI-98). The range and the
 * palette are kept apart: a palette set alone sets no range. Nothing of them goes to the dataset.
 *
 * The numbers of a range stay exact (DATA-66): a whole number beyond ±(2^53 − 1) is stored as the
 * string of its decimal digits, and reads back as a `bigint`.
 *
 * A range on which a view opened by itself (UI-97) is not stored: it lasts until the Workspace
 * closes, in the Workspace's own state.
 *
 * Every record built here uses `Object.fromEntries`, spreads or computed keys, and every lookup
 * `Object.hasOwn`, so a view named `__proto__` or `constructor` is an ordinary key.
 */

import {
  exactToJson,
  isValueRange,
  readExactNumber,
  sameRange,
  type ValueRange,
} from "./exactNumbers";
import { isPaletteName, type PaletteName } from "./palettes";
import {
  MAX_REMEMBERED_VIEWS,
  MAX_VIEW_NAME_LENGTH,
  VALUE_DISPLAY_SETTINGS_VERSION,
} from "./valueImageConstants";
import type { KeyValueStorage } from "$lib/coloring/colorBySettings";

/** What the browser remembers for one view: what the person set, each part apart. */
export interface ViewDisplaySettings {
  /** The range, in the numbers of the files (UI-107). */
  readonly range?: ValueRange;
  /** The palette. */
  readonly palette?: PaletteName;
}

/** What the browser remembers for the views of one dataset, by the view's logical name. */
export interface ValueDisplaySettings {
  readonly views: Readonly<Record<string, ViewDisplaySettings>>;
}

export const DEFAULT_VALUE_DISPLAY_SETTINGS: ValueDisplaySettings = Object.freeze({
  views: Object.freeze({}),
});

/** The key of the local storage that holds the settings of a dataset. */
export function valueDisplayStorageKey(datasetId: string): string {
  return `pixano.workspace.valueImages.${datasetId}`;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function decodeRange(value: unknown): ValueRange | undefined {
  if (!Array.isArray(value) || value.length !== 2) return undefined;
  try {
    const min = readExactNumber(value[0]);
    const max = readExactNumber(value[1]);
    return isValueRange(min, max) ? { min, max } : undefined;
  } catch {
    return undefined;
  }
}

function compactView(view: ViewDisplaySettings): ViewDisplaySettings | undefined {
  if (view.range && view.palette) return { range: view.range, palette: view.palette };
  if (view.range) return { range: view.range };
  if (view.palette) return { palette: view.palette };
  return undefined;
}

function decodeView(value: unknown): ViewDisplaySettings | undefined {
  if (!isRecord(value)) return undefined;
  return compactView({
    range: decodeRange(value.range),
    palette: isPaletteName(value.palette) ? value.palette : undefined,
  });
}

/** Read stored settings; anything malformed falls back to the defaults, view by view. */
export function decodeValueDisplaySettings(raw: string | null | undefined): ValueDisplaySettings {
  if (typeof raw !== "string") return DEFAULT_VALUE_DISPLAY_SETTINGS;
  let parsed: unknown;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return DEFAULT_VALUE_DISPLAY_SETTINGS;
  }
  if (!isRecord(parsed) || parsed.v !== VALUE_DISPLAY_SETTINGS_VERSION || !isRecord(parsed.views)) {
    return DEFAULT_VALUE_DISPLAY_SETTINGS;
  }
  const entries: Array<[string, ViewDisplaySettings]> = [];
  for (const [name, value] of Object.entries(parsed.views)) {
    if (entries.length >= MAX_REMEMBERED_VIEWS) break;
    if (name === "" || name.length > MAX_VIEW_NAME_LENGTH) continue;
    const view = decodeView(value);
    if (view) entries.push([name, view]);
  }
  return { views: Object.fromEntries(entries) };
}

/** Write settings for the storage: the ends of a range as DATA-66 writes them in JSON. */
export function encodeValueDisplaySettings(settings: ValueDisplaySettings): string {
  const views = Object.entries(settings.views).map(([name, view]) => {
    const parts: Array<[string, unknown]> = [];
    if (view.range)
      parts.push(["range", [exactToJson(view.range.min), exactToJson(view.range.max)]]);
    if (view.palette) parts.push(["palette", view.palette]);
    return [name, Object.fromEntries(parts)] as const;
  });
  return JSON.stringify({ v: VALUE_DISPLAY_SETTINGS_VERSION, views: Object.fromEntries(views) });
}

export function isDefaultValueDisplaySettings(settings: ValueDisplaySettings): boolean {
  return Object.keys(settings.views).length === 0;
}

/** What the browser remembers for a view, or undefined when it remembers nothing for it. */
export function viewDisplayOf(
  settings: ValueDisplaySettings,
  view: string,
): ViewDisplaySettings | undefined {
  return Object.hasOwn(settings.views, view) ? settings.views[view] : undefined;
}

// ─── Updaters: each returns `settings` itself when nothing changes ──────────────

function withView(
  settings: ValueDisplaySettings,
  name: string,
  view: ViewDisplaySettings,
): ValueDisplaySettings {
  const entries = Object.entries(settings.views).filter(([other]) => other !== name);
  const compacted = compactView(view);
  // The view set last comes last, and the views set longest ago are forgotten first.
  if (compacted) entries.push([name, compacted]);
  while (entries.length > MAX_REMEMBERED_VIEWS) entries.shift();
  return { views: Object.fromEntries(entries) };
}

/**
 * Remember the range that the person set for a view (UI-98). A range whose minimum is not below
 * its maximum is not taken (UI-95).
 */
export function withViewRange(
  settings: ValueDisplaySettings,
  view: string,
  range: ValueRange,
): ValueDisplaySettings {
  if (view === "" || view.length > MAX_VIEW_NAME_LENGTH || !isValueRange(range.min, range.max))
    return settings;
  const current = viewDisplayOf(settings, view);
  if (current?.range && sameRange(current.range, range)) return settings;
  return withView(settings, view, { ...current, range: { min: range.min, max: range.max } });
}

/** Forget the range of a view: its images open again on the range that UI-97 gives. */
export function withoutViewRange(
  settings: ValueDisplaySettings,
  view: string,
): ValueDisplaySettings {
  const current = viewDisplayOf(settings, view);
  if (!current?.range) return settings;
  return withView(settings, view, { palette: current.palette });
}

/** Remember the palette that the person chose for a view (UI-98); it sets no range. */
export function withViewPalette(
  settings: ValueDisplaySettings,
  view: string,
  palette: PaletteName,
): ValueDisplaySettings {
  if (view === "" || view.length > MAX_VIEW_NAME_LENGTH || !isPaletteName(palette)) return settings;
  const current = viewDisplayOf(settings, view);
  if (current?.palette === palette) return settings;
  return withView(settings, view, { ...current, palette });
}

/** Forget the palette of a view: its images open in gray again (UI-97). */
export function withoutViewPalette(
  settings: ValueDisplaySettings,
  view: string,
): ValueDisplaySettings {
  const current = viewDisplayOf(settings, view);
  if (!current?.palette) return settings;
  return withView(settings, view, { range: current.range });
}

// ─── Storage ────────────────────────────────────────────────────────────────────

/** The stored settings of a dataset; null when storage is unavailable, fails, or holds nothing. */
export function readStoredValueDisplaySettings(
  storage: KeyValueStorage | null,
  datasetId: string,
): ValueDisplaySettings | null {
  if (!storage) return null;
  try {
    const raw = storage.getItem(valueDisplayStorageKey(datasetId));
    return raw === null ? null : decodeValueDisplaySettings(raw);
  } catch {
    return null;
  }
}

/**
 * Store a dataset's settings, or remove them when nothing is left to remember.
 *
 * @returns Whether the storage kept them.
 */
export function writeStoredValueDisplaySettings(
  storage: KeyValueStorage | null,
  datasetId: string,
  settings: ValueDisplaySettings,
): boolean {
  if (!storage) return false;
  const key = valueDisplayStorageKey(datasetId);
  try {
    if (isDefaultValueDisplaySettings(settings)) storage.removeItem(key);
    else storage.setItem(key, encodeValueDisplaySettings(settings));
    return true;
  } catch {
    return false;
  }
}
