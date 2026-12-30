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
 * A video shows its frames here in the same way, one frame per view at a time (`showVideoFrames`):
 * the frame that a view shows on the canvas is its record's image, and only a frame shown opens
 * its view on a range (UI-97). The range and the palette of a view stay from frame to frame and
 * from video to video of a dataset (UI-98).
 *
 * The range that a model call sends for a view comes from here too (UI-105): the range on which a
 * still image shows (`modelCallRangeOf`), and the range of a view of frames (`viewCallRangeOf`).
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
  PaintedViewImage,
  ShownViewImage,
} from "$lib/types/dataset";
import { blankFrameSizeOf, type FrameSize } from "$lib/utils/videoFrameBudget";
import { isValueRange, sameRange, type ValueRange } from "$lib/valueImages/exactNumbers";
import { isPaletteName, type PaletteName } from "$lib/valueImages/palettes";
import type { ViewPixelValues } from "$lib/valueImages/pixelValues";
import { sliderSpanOf, type ShownValueImage } from "$lib/valueImages/shownValueImage";
import {
  createValueDisplaySession,
  paletteOfView,
  rememberedRangeOf,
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
import type { DecodedFrame } from "$lib/workers/videoFrameProtocol";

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

/** A view of a video that the video workspace opens (`startVideoFrames`). */
export interface VideoFramesView {
  /** The logical name of the view. */
  readonly view: string;
  /**
   * The largest size that the rows of its frames record, or null when they record none
   * (`largestRecordedSizeOf`): the size of a frame that cannot show, when nothing else gives one.
   */
  readonly largestRecorded: FrameSize | null;
  /**
   * The pixel values that it declares, or null when it declares none, or none that can be read
   * (`pixelValuesOfView`): its default display range gives it a range before any frame shows.
   */
  readonly declared?: ViewPixelValues | null;
}

/** A frame that a view of a video shows on the canvas, as the frame worker decoded it. */
export interface VideoViewFrame {
  /** The logical name of its view. */
  readonly view: string;
  /** Its index in the video. */
  readonly frameIndex: number;
  /** The size that its row records, or null when it records none, as 0 × 0 says (DATA-64). */
  readonly recorded: FrameSize | null;
  /** What its file holds: an ordinary image, a value image, or a file that the app cannot show. */
  readonly decoded: DecodedFrame;
}

// ─── What the Display settings show ─────────────────────────────────────────────

/** The range and the palette on which a value image shows (DATA-63, UI-97, UI-108). */
export interface FrameDisplay {
  /** The range on which it shows, and where it comes from. */
  readonly range: ValueRange;
  readonly source: RangeSource;
  /** The palette of its view. */
  readonly palette: PaletteName;
}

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

/** A canvas that nothing paints, which shows nothing: the frame of a view that cannot show. */
function blankCanvas({ width, height }: FrameSize): HTMLCanvasElement {
  const element = document.createElement("canvas");
  element.width = width;
  element.height = height;
  return element;
}

// ─── The frames of a video ──────────────────────────────────────────────────────

/** Where a view of a video paints its value frames: a canvas of their size, and its colors. */
interface FrameCanvas {
  readonly surface: PaintSurface;
  readonly rgba: Uint8ClampedArray<ArrayBuffer>;
  /** What `shownViewImageOf` gives for the view while it shows a value frame in it. */
  readonly image: PaintedViewImage;
}

/** What a view of a video shows. */
type ShownFrame =
  /** A value frame, painted into the canvas of its view. */
  | { readonly kind: "value"; readonly shown: ShownValueImage; readonly image: PaintedViewImage }
  /** An ordinary frame, which the store does not hold: the frame cache of the video does. */
  | { readonly kind: "ordinary" }
  /** A frame that the app cannot show, and why, in words that name its file (UI-103). */
  | { readonly kind: "unshowable"; readonly reason: string };

/** A view of the video shown. */
interface VideoViewState {
  /** The largest size that the rows of its frames record, or null when they record none. */
  readonly largestRecorded: FrameSize | null;
  /** The pixel values that it declares, or null when it declares none, or none that can be read. */
  readonly declared: ViewPixelValues | null;
  /** The frame that it shows, or null before its first. */
  shown: ShownFrame | null;
  /** The size of the last frame that it showed, or null before its first. */
  lastSize: FrameSize | null;
  /** Where it paints its value frames, kept while their size stays, from one frame to the next. */
  canvas: FrameCanvas | null;
  /** What it shows for a frame that cannot show, kept while its size stays. */
  blank: HTMLCanvasElement | null;
}

/** The video shown, from `startVideoFrames` until its frames are cleared. */
interface VideoFrames {
  /** Its views, in the order in which the Workspace lays them out. */
  readonly views: Map<string, VideoViewState>;
  /** What the app says of its views whatever their frames: pixel values that cannot be read. */
  readonly notices: readonly ValueImageNotice[];
  /** The record that its frames make, as the store holds it. */
  record: ShownRecord;
}

function videoViewState(
  largestRecorded: FrameSize | null,
  declared: ViewPixelValues | null = null,
): VideoViewState {
  return { largestRecorded, declared, shown: null, lastSize: null, canvas: null, blank: null };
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
// The video whose frames show, or null when the record shown is no video.
let video: VideoFrames | null = null;

const NO_TYPED_ENDS: TypedEnds = Object.freeze({});

function typedOf(view: string): TypedEnds {
  return Object.hasOwn(typedEnds.value, view) ? typedEnds.value[view] : NO_TYPED_ENDS;
}

function displayOf(shown: ShownValueImage): ValueViewDisplay {
  return {
    view: shown.view,
    shown,
    ...frameDisplayOf(shown),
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
 * contrast, the channels and the equalization apply; true too where no value image shows, as while
 * a record loads, or in a video whose views show no value frame. In a video, it is whether a view
 * shows an ordinary frame.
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
 * file that the app cannot show. In a video, the value frame that a view shows, and none for a
 * view that shows an ordinary frame, or one that cannot show: their shapes are placed by the
 * size that their rows record, and their crops are drawn from their files, as before.
 *
 * @param view - The logical name of the view.
 */
export function shownViewImageOf(view: string): ShownViewImage | undefined {
  return record.value.images.get(view);
}

/**
 * The range and the palette on which a value image of a view shows on the canvas now (DATA-63,
 * UI-97, UI-108): those of its view, else its own automatic range, and a file of another type its
 * own range only. For the crops of a frame that is not the one shown, painted again when this
 * changes. Reading it opens no view: only a frame shown on the canvas does (`showVideoFrames`).
 *
 * @param shown - A value image of a view, such as a frame of a video, shown or not.
 */
export function frameDisplayOf(shown: ShownValueImage): FrameDisplay {
  const { range, source } = shownRangeOf(shown, settings.value, opened.value);
  return { range, source, palette: paletteOfView(settings.value, shown.view) };
}

// ─── The range of a model call (UI-105) ─────────────────────────────────────────

/**
 * The range that a model call on the image of a view of the record shown sends (UI-105): the range
 * on which its value image shows now, whether the person set it or not, the image's own automatic
 * range included, as for a file of another type (DATA-63, UI-97, UI-108). None for a view that
 * shows an ordinary image, or no image: the call on it stays as it was.
 *
 * @param view - The logical name of the view.
 */
export function modelCallRangeOf(view: string): ValueRange | null {
  return displayOfView(view)?.range ?? null;
}

/**
 * The range of a view that a model call on its frames sends (UI-105): the range that the person set,
 * remembered in this browser, else the default display range that the view declares, else the range
 * on which it opened by itself (UI-97); none while it has none yet, as while the frames that it
 * showed were constant. It is the view's, whatever frame shows now: a call covers frames that are not
 * shown, and a frame of another type, which shows on its own range (UI-108), leaves its view the
 * view's range.
 *
 * @param view - The logical name of the view.
 */
export function viewCallRangeOf(view: string): ValueRange | null {
  const set = rememberedRangeOf(settings.value, view);
  if (set) return set;
  const declared = declaredOfView(view)?.defaultDisplayRange;
  if (declared) return declared;
  return Object.hasOwn(opened.value, view) ? opened.value[view] : null;
}

/**
 * The pixel values that a view declares, as the video shown gives them, else as the value image
 * that the view shows read them, a file of another type's included; null when it declares none.
 */
function declaredOfView(view: string): ViewPixelValues | null {
  const declared = video?.views.get(view)?.declared;
  if (declared) return declared;
  return record.value.values.find((shown) => shown.view === view)?.declared ?? null;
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
  // A record of still images takes the place of a video.
  video = null;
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

/**
 * The record shown goes, or another one starts to load: no value image shows. The frames of a
 * video go with it, and a frame shown after this shows nothing until the next video starts.
 */
export function clearRecordImages(): void {
  cancelRepaint();
  painters = new Map();
  video = null;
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

// ─── The frames of a video ──────────────────────────────────────────────────────

/**
 * A video opens in the video workspace, or another record of it does: no frame shows yet. The
 * ranges on which its views opened by themselves stay from video to video of a dataset, until the
 * Workspace closes (UI-97, UI-98).
 *
 * @param datasetId - The dataset of the video, whose remembered settings apply (UI-98).
 * @param views - Its views, in the order in which the Workspace lays them out.
 * @param notices - What the app says of its views whatever their frames: pixel values that cannot
 *   be read (`pixelValuesErrorOfView`). They show at once, and stay while the video shows.
 */
export function startVideoFrames(
  datasetId: string,
  views: readonly VideoFramesView[],
  notices: readonly ValueImageNotice[] = [],
): void {
  clearRecordImages();
  if (session.configure(datasetId)) typedEnds.value = {};
  mirrorSession();
  const started: ShownRecord =
    notices.length === 0 ? EMPTY_RECORD : { ...EMPTY_RECORD, notices: Object.freeze([...notices]) };
  video = {
    views: new Map(
      views.map(({ view, largestRecorded, declared }) => [
        view,
        videoViewState(largestRecorded, declared ?? null),
      ]),
    ),
    notices: started.notices,
    record: started,
  };
  record.value = started;
}

/**
 * Show the frames that the views of the video show on the canvas now, one for each view given: a
 * view that is not given keeps the frame that it shows. A value frame opens its view on its range
 * when UI-97 says so, and is painted on the range and the palette of its view into the canvas of
 * the view, which it keeps while its frames keep their size (UI-93, DATA-63).
 *
 * Only a frame shown on the canvas comes here, never one decoded ahead, downloaded or cropped: a
 * view opens on the first frame that it shows holding two different valid, finite values, and the
 * frames that it shows before take their own automatic range (UI-97). Call it outside any effect,
 * as after the decoding of the frames.
 *
 * @returns The image of each frame given, by its view, for Canvas2D: a value frame as the canvas of
 *   its view, with its numbers, which no frame shown before stays under (UI-102); a frame that
 *   cannot show as a blank canvas of `blankFrameSizeOf`, with no numbers, which nothing stays under
 *   either (UI-103); an ordinary frame as its bitmap, as before. Nothing before `startVideoFrames`,
 *   or once the frames are cleared.
 */
export function showVideoFrames(
  frames: readonly VideoViewFrame[],
): Readonly<Record<string, LoadedImage>> {
  const shownVideo = video;
  if (shownVideo === null) return {};
  let opening = false;
  const loaded: Array<[string, LoadedImage]> = [];
  for (const frame of frames) {
    let state = shownVideo.views.get(frame.view);
    if (!state) {
      state = videoViewState(null);
      shownVideo.views.set(frame.view, state);
    }
    if (frame.decoded.kind === "value" && session.open(frame.decoded.shown)) opening = true;
    loaded.push([frame.view, showFrame(state, frame)]);
  }
  if (opening) mirrorSession();
  const next = videoRecordOf(shownVideo);
  if (next !== shownVideo.record) {
    shownVideo.record = next;
    record.value = next;
  }
  // Painted now, so that Canvas2D draws each value frame as it shows.
  repaint();
  return Object.fromEntries(loaded);
}

const ORDINARY_FRAME: ShownFrame = Object.freeze({ kind: "ordinary" });

/** Show a frame in its view, and give the image that Canvas2D draws for it. */
function showFrame(state: VideoViewState, frame: VideoViewFrame): LoadedImage {
  const { view, decoded } = frame;
  const id = `${view}_${frame.frameIndex}`;
  if (decoded.kind === "value") {
    const { shown } = decoded;
    const canvas = frameCanvasOf(state, view, shown.image);
    const painter = painters.get(view);
    // The same frame shown again keeps its painting.
    const kept = painter?.shown === shown && painter.surface === canvas.surface;
    if (!kept) {
      painters.set(view, { shown, surface: canvas.surface, rgba: canvas.rgba, painted: null });
    }
    state.shown = { kind: "value", shown, image: canvas.image };
    state.lastSize = { width: shown.image.width, height: shown.image.height };
    return { id, element: canvas.surface.element, value: shown };
  }
  // The view shows no value image: nothing paints it again.
  painters.delete(view);
  if (decoded.kind === "ordinary") {
    state.shown = ORDINARY_FRAME;
    state.lastSize = { width: decoded.bitmap.width, height: decoded.bitmap.height };
    return { id, element: decoded.bitmap };
  }
  const size = blankFrameSizeOf(frame.recorded, state.lastSize, state.largestRecorded);
  state.shown = { kind: "unshowable", reason: decoded.reason };
  state.lastSize = size;
  return { id, element: blankCanvasOf(state, size) };
}

/** The canvas into which a view paints a value frame of this size: its own, while the size stays. */
function frameCanvasOf(state: VideoViewState, view: string, size: FrameSize): FrameCanvas {
  const { width, height } = size;
  const kept = state.canvas;
  if (kept && kept.image.width === width && kept.image.height === height) return kept;
  const surface = canvasSurface(width, height);
  const rgba = new Uint8ClampedArray(width * height * RGBA_CHANNELS);
  const canvas: FrameCanvas = {
    surface,
    rgba,
    image: { kind: "value", view, width, height, rgba },
  };
  state.canvas = canvas;
  return canvas;
}

/** The blank canvas of a frame that cannot show: the view's own, while its size stays. */
function blankCanvasOf(state: VideoViewState, size: FrameSize): HTMLCanvasElement {
  const kept = state.blank;
  if (kept && kept.width === size.width && kept.height === size.height) return kept;
  const blank = blankCanvas(size);
  state.blank = blank;
  return blank;
}

function sameItems<T>(a: readonly T[], b: readonly T[]): boolean {
  return a.length === b.length && a.every((item, index) => item === b[index]);
}

function sameNotices(a: readonly ValueImageNotice[], b: readonly ValueImageNotice[]): boolean {
  return (
    a.length === b.length &&
    a.every((notice, index) => notice.view === b[index].view && notice.text === b[index].text)
  );
}

function sameImages(
  a: ReadonlyMap<string, ShownViewImage>,
  b: ReadonlyMap<string, ShownViewImage>,
): boolean {
  if (a.size !== b.size) return false;
  for (const [view, image] of a) if (b.get(view) !== image) return false;
  return true;
}

/**
 * The record that the frames of a video make, in the order of its views: the record that the store
 * holds while they make the same one, so that a video of ordinary frames changes nothing that reads
 * it from one frame to the next.
 */
function videoRecordOf(frames: VideoFrames): ShownRecord {
  const values: ShownValueImage[] = [];
  const ordinaryViews: string[] = [];
  const notices: ValueImageNotice[] = [...frames.notices];
  const images = new Map<string, ShownViewImage>();
  for (const [view, { shown }] of frames.views) {
    if (shown === null) continue;
    if (shown.kind === "ordinary") {
      ordinaryViews.push(view);
    } else if (shown.kind === "unshowable") {
      notices.push({ view, text: shown.reason });
    } else {
      values.push(shown.shown);
      images.set(view, shown.image);
      for (const text of shown.shown.notices) notices.push({ view, text });
    }
  }
  const last = frames.record;
  const next: ShownRecord = {
    values: sameItems(values, last.values) ? last.values : values,
    ordinaryViews: sameItems(ordinaryViews, last.ordinaryViews)
      ? last.ordinaryViews
      : ordinaryViews,
    notices: sameNotices(notices, last.notices) ? last.notices : notices,
    images: sameImages(images, last.images) ? last.images : images,
  };
  const same =
    next.values === last.values &&
    next.ordinaryViews === last.ordinaryViews &&
    next.notices === last.notices &&
    next.images === last.images;
  return same ? last : next;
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
