/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The value images of the record shown in the Workspace (UI-93 to UI-102, UI-107, UI-108): their
 * numbers, decoded once when the record opens, the range and the palette of each of their views,
 * and their painting. The logic lives in `$lib/valueImages`; this module keeps the state.
 *
 * Each value view of the record is painted into a canvas of its image's size, which Canvas2D draws
 * as it is: never cached, never filtered, never smoothed. A change of the range or of the palette
 * paints the numbers that the browser holds again, at the next frame, and asks nothing of the
 * server (UI-99); `valuePaintRevision` then changes, so that Canvas2D draws the canvas again.
 *
 * Its readers compute from its state when they are read, and no `$derived` holds them: the
 * painting reads them outside any effect, and a `$derived` that is not read in an effect is
 * computed once on the server, where the tests run the store.
 */

import { reactiveRawStore, type ReactiveReadonly } from "./reactiveStore.svelte";
import type {
  LoadedImage,
  LoadedImageElement,
  LoadedImagesPerView,
  ShownViewImage,
} from "$lib/types/dataset";
import { isValueRange, sameRange, type ValueRange } from "$lib/valueImages/exactNumbers";
import { isPaletteName, type PaletteName } from "$lib/valueImages/palettes";
import { sliderSpanOf, type ShownValueImage } from "$lib/valueImages/shownValueImage";
import {
  createValueDisplaySession,
  paletteOfView,
  shownRangeOf,
  type OpenedRanges,
  type RangeSource,
} from "$lib/valueImages/valueDisplaySession";
import {
  DEFAULT_VALUE_DISPLAY_SETTINGS,
  withoutViewRange,
  withViewPalette,
  withViewRange,
  type ValueDisplaySettings,
} from "$lib/valueImages/valueDisplaySettings";
import { RGBA_CHANNELS } from "$lib/valueImages/valueImageConstants";
import { paintValueImage } from "$lib/valueImages/valuePainting";
import type { RangeEnd, TypedEnds } from "$lib/valueImages/valueRangeControls";
import { wholeExtent } from "$lib/valueImages/valueRanges";

// ─── What the Workspace loads ───────────────────────────────────────────────────

/** What the app says of the image of a view of the record (UI-103, UI-108). */
export interface ValueImageNotice {
  /** The logical name of the view. */
  readonly view: string;
  readonly text: string;
}

/** The image of a view of a record, as `loadImagesFromViews` loads it. */
export type RecordViewImage =
  /** An ordinary image, decoded as the Workspace always decodes them. */
  | { readonly kind: "ordinary"; readonly view: string; readonly image: LoadedImage }
  /** A value image, with its numbers, not painted yet. */
  | {
      readonly kind: "value";
      readonly view: string;
      readonly id: string;
      readonly shown: ShownValueImage;
    };

/** The images of the views of a record, in the order in which the Workspace lays them out. */
export interface RecordImages {
  readonly views: readonly RecordViewImage[];
  /** What the app says of the images of its views: those that it cannot show, among others. */
  readonly notices: readonly ValueImageNotice[];
}

// ─── What the Display settings show ─────────────────────────────────────────────

/** A view of the record shown that shows a value image, as the Display settings show it (UI-94). */
export interface ValueViewDisplay {
  /** The logical name of the view. */
  readonly view: string;
  readonly shown: ShownValueImage;
  /** The range on which its image shows (DATA-63, UI-97), and where it comes from. */
  readonly range: ValueRange;
  readonly source: RangeSource;
  /** Its palette (UI-97). */
  readonly palette: PaletteName;
  /** The span of the slider of its range (UI-95). */
  readonly span: ValueRange;
  /** What the person typed for the ends of its range, as they typed it (UI-95). */
  readonly typed: TypedEnds;
}

interface ShownRecord {
  readonly values: readonly ShownValueImage[];
  readonly ordinaryViews: readonly string[];
  readonly notices: readonly ValueImageNotice[];
  /** The image that each view shows, by the view's logical name, which its crops are drawn from. */
  readonly images: ReadonlyMap<string, ShownViewImage>;
}

const EMPTY_RECORD: ShownRecord = Object.freeze({
  values: Object.freeze([]),
  ordinaryViews: Object.freeze([]),
  notices: Object.freeze([]),
  images: new Map<string, ShownViewImage>(),
});

/** An ordinary image that a view shows, of the size of its file (DATA-64). */
function ordinaryViewImage(view: string, element: LoadedImageElement): ShownViewImage {
  const decoded = typeof HTMLImageElement !== "undefined" && element instanceof HTMLImageElement;
  return decoded
    ? {
        kind: "ordinary",
        view,
        element,
        width: element.naturalWidth,
        height: element.naturalHeight,
      }
    : { kind: "ordinary", view, element, width: element.width, height: element.height };
}

// ─── Painting ───────────────────────────────────────────────────────────────────

/** Where a value image is painted: a canvas of its size, which Canvas2D draws. */
interface PaintSurface {
  readonly element: HTMLCanvasElement;
  put(rgba: Uint8ClampedArray<ArrayBuffer>): void;
}

interface ViewPainter {
  readonly shown: ShownValueImage;
  readonly surface: PaintSurface;
  readonly rgba: Uint8ClampedArray<ArrayBuffer>;
  painted: { readonly range: ValueRange; readonly palette: PaletteName } | null;
}

function canvasSurface(width: number, height: number): PaintSurface {
  const element = document.createElement("canvas");
  element.width = width;
  element.height = height;
  const context = element.getContext("2d");
  if (!context) throw new Error("The browser gave no 2D canvas to paint a value image on.");
  return {
    element,
    put(rgba) {
      context.putImageData(new ImageData(rgba, width, height), 0, 0);
    },
  };
}

// ─── State ──────────────────────────────────────────────────────────────────────

const session = createValueDisplaySession();
const settings = reactiveRawStore<ValueDisplaySettings>(DEFAULT_VALUE_DISPLAY_SETTINGS);
const opened = reactiveRawStore<OpenedRanges>(session.opened);
const record = reactiveRawStore<ShownRecord>(EMPTY_RECORD);
const typedEnds = reactiveRawStore<Readonly<Record<string, TypedEnds>>>({});
const revision = reactiveRawStore(0);
let painters = new Map<string, ViewPainter>();
// The frame at which the value images are painted again, or null when none is asked for.
let repaintFrame: number | null = null;

const NO_TYPED_ENDS: TypedEnds = Object.freeze({});

function typedOf(view: string): TypedEnds {
  return Object.hasOwn(typedEnds.value, view) ? typedEnds.value[view] : NO_TYPED_ENDS;
}

function displayOf(shown: ShownValueImage): ValueViewDisplay {
  const { range, source } = shownRangeOf(shown, settings.value, opened.value);
  return {
    view: shown.view,
    shown,
    range,
    source,
    palette: paletteOfView(settings.value, shown.view),
    span: sliderSpanOf(shown),
    typed: typedOf(shown.view),
  };
}

// The displays computed last, kept while the state that they come from is the same, so that
// each view keeps the same display from one reading to the next.
let lastDisplays: {
  readonly from: readonly unknown[];
  readonly displays: readonly ValueViewDisplay[];
} | null = null;

/** The views of the record shown that show a value image, each with its range and its palette. */
function currentDisplays(): readonly ValueViewDisplay[] {
  const from = [record.value, settings.value, opened.value, typedEnds.value];
  if (lastDisplays && lastDisplays.from.every((part, index) => part === from[index])) {
    return lastDisplays.displays;
  }
  const displays = record.value.values.map(displayOf);
  lastDisplays = { from, displays };
  return displays;
}

function mirrorSession(): void {
  settings.value = session.settings;
  opened.value = session.opened;
}

function paint(painter: ViewPainter, range: ValueRange, palette: PaletteName): void {
  paintValueImage(painter.shown.image, range, palette, painter.shown.applicable, painter.rgba);
  painter.surface.put(painter.rgba);
  painter.painted = { range, palette };
}

/** Paint again each value image whose range or palette changed since it was painted. */
function repaint(): void {
  let painted = false;
  for (const display of currentDisplays()) {
    const painter = painters.get(display.view);
    if (!painter || painter.shown !== display.shown) continue;
    const last = painter.painted;
    if (last && last.palette === display.palette && sameRange(last.range, display.range)) continue;
    paint(painter, display.range, display.palette);
    painted = true;
  }
  if (painted) revision.value += 1;
}

/** Paint again at the next frame: a slider moves faster than a large image paints. */
function scheduleRepaint(): void {
  if (repaintFrame !== null) return;
  repaintFrame = requestAnimationFrame(() => {
    repaintFrame = null;
    repaint();
  });
}

function cancelRepaint(): void {
  if (repaintFrame === null) return;
  cancelAnimationFrame(repaintFrame);
  repaintFrame = null;
}

// ─── Reading ────────────────────────────────────────────────────────────────────

/** The views of the record shown that show a value image, in the order of the record (UI-94). */
export const valueViewDisplays: ReactiveReadonly<readonly ValueViewDisplay[]> = {
  get value() {
    return currentDisplays();
  },
};

/** What the app says of the images of the record shown (UI-103, UI-108). */
export const valueImageNotices: ReactiveReadonly<readonly ValueImageNotice[]> = {
  get value() {
    return record.value.notices;
  },
};

/**
 * Whether the record shown shows an ordinary image, to which the smoothing, the brightness, the
 * contrast, the channels and the equalization apply; true too where no value image shows, as in a
 * video or while a record loads.
 */
export const recordShowsOrdinaryImages: ReactiveReadonly<boolean> = {
  get value() {
    const shown = record.value;
    return shown.values.length === 0 || shown.ordinaryViews.length > 0;
  },
};

/** Changes each time value images are painted again, so that the canvas draws them again. */
export const valuePaintRevision: ReactiveReadonly<number> = {
  get value() {
    return revision.value;
  },
};

/**
 * The image that the Workspace shows for a view of the record shown, from which the crops of the
 * view's shapes are drawn (UI-93): an ordinary image as it decoded it, a TIFF's included, or the
 * colors of a value image on the range and the palette of the view, painted again in place before
 * `valuePaintRevision` changes. None for a view that shows no image: while a record loads, for a
 * file that the app cannot show, or in the video workspace, which shows no record here.
 *
 * @param view - The logical name of the view.
 */
export function shownViewImageOf(view: string): ShownViewImage | undefined {
  return record.value.images.get(view);
}

// ─── The images of a record ─────────────────────────────────────────────────────

/**
 * Show the images of a record: open each value view on its range (UI-97), paint its image, and
 * give the images to Canvas2D, each value image as its canvas, with its numbers.
 *
 * @param datasetId - The dataset of the record, whose remembered settings apply (UI-98).
 * @param images - The images of its views (`loadImagesFromViews`).
 * @returns The images of its views, in the same order, for Canvas2D.
 */
export function showRecordImages(datasetId: string, images: RecordImages): LoadedImagesPerView {
  if (session.configure(datasetId)) typedEnds.value = {};
  const values: ShownValueImage[] = [];
  const ordinaryViews: string[] = [];
  const nextPainters = new Map<string, ViewPainter>();
  const shownImages = new Map<string, ShownViewImage>();
  const loaded: Array<[string, LoadedImage[]]> = [];
  for (const entry of images.views) {
    if (entry.kind === "ordinary") {
      ordinaryViews.push(entry.view);
      loaded.push([entry.view, [entry.image]]);
      shownImages.set(entry.view, ordinaryViewImage(entry.view, entry.image.element));
      continue;
    }
    const { shown } = entry;
    const { width, height } = shown.image;
    session.open(shown);
    const surface = canvasSurface(width, height);
    const rgba = new Uint8ClampedArray(width * height * RGBA_CHANNELS);
    nextPainters.set(entry.view, { shown, surface, rgba, painted: null });
    shownImages.set(entry.view, { kind: "value", view: entry.view, width, height, rgba });
    values.push(shown);
    loaded.push([entry.view, [{ id: entry.id, element: surface.element, value: shown }]]);
  }
  painters = nextPainters;
  mirrorSession();
  const notices = [
    ...images.notices,
    ...values.flatMap((shown) => shown.notices.map((text) => ({ view: shown.view, text }))),
  ];
  record.value = { values, ordinaryViews, notices, images: shownImages };
  // Painted now, so that the first frame that Canvas2D draws shows them.
  repaint();
  return Object.fromEntries(loaded);
}

/** The record shown goes, or another one starts to load: no value image shows. */
export function clearRecordImages(): void {
  cancelRepaint();
  painters = new Map();
  // The displays computed last hold the numbers of each image of the record, as large as its
  // file: kept until a view next reads them, which may be never once the Workspace closes.
  lastDisplays = null;
  // Written without being read, so that an effect that clears the record does not follow it.
  record.value = EMPTY_RECORD;
}

/**
 * The Workspace closes: the ranges on which views opened by themselves end with it (UI-98); what
 * the person set stays remembered.
 */
export function resetValueImages(): void {
  clearRecordImages();
  session.reset();
  mirrorSession();
  typedEnds.value = {};
}

// ─── What the person sets ───────────────────────────────────────────────────────

function displayOfView(view: string): ValueViewDisplay | undefined {
  return currentDisplays().find((display) => display.view === view);
}

function applySettings(update: (current: ValueDisplaySettings) => ValueDisplaySettings): void {
  if (!session.apply(update)) return;
  mirrorSession();
  scheduleRepaint();
}

/**
 * Set the range of a view (UI-95), remembered in this browser (UI-98). A range whose minimum is
 * not below its maximum is not taken, nor a range for the image of a file of another type, which
 * shows on its own automatic range (UI-108).
 *
 * @param typed - The ends that the person typed, as they typed them, to show them so (UI-95).
 * @returns Whether the range was taken.
 */
export function setValueRange(
  view: string,
  range: ValueRange,
  typed?: Partial<Record<RangeEnd, string>>,
): boolean {
  const display = displayOfView(view);
  if (!display || display.shown.otherType || !isValueRange(range.min, range.max)) return false;
  if (typed) typedEnds.value = { ...typedEnds.value, [view]: { ...typedOf(view), ...typed } };
  applySettings((current) => withViewRange(current, view, range));
  return true;
}

/** Set the palette of a view (UI-100), remembered in this browser apart from its range (UI-98). */
export function setValuePalette(view: string, palette: PaletteName): void {
  if (!isPaletteName(palette) || !displayOfView(view)) return;
  applySettings((current) => withViewPalette(current, view, palette));
}

/**
 * Show a view on the default display range that it declares (UI-96): the range that the person
 * set is forgotten, and the view takes it again, as when nobody set one (UI-97).
 */
export function useDefaultDisplayRange(view: string): void {
  const display = displayOfView(view);
  if (!display || display.shown.otherType || !display.shown.applicable?.defaultDisplayRange) return;
  applySettings((current) => withoutViewRange(current, view));
}

/** Set the range of a view to the automatic range of the image shown (UI-96, DATA-60). */
export function useAutomaticRange(view: string): void {
  const display = displayOfView(view);
  if (display) setValueRange(view, display.shown.statistics.automaticRange);
}

/** Set the range of a view to the whole extent of the valid, finite values of the image shown (UI-96). */
export function useWholeExtent(view: string): void {
  const display = displayOfView(view);
  if (display) setValueRange(view, wholeExtent(display.shown.statistics));
}
