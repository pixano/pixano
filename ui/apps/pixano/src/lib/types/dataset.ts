/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { BoundingBox } from "$lib/types/geometry";
import {
  createTypedAnnotation,
  createTypedEntity,
  createTypedView,
} from "$lib/utils/domainFactories";
import type { ShapeRegion } from "$lib/utils/imageCrops";
import type { ViewsPixelValues } from "$lib/valueImages/pixelValues";
import type { ShownValueImage } from "$lib/valueImages/shownValueImage";

// ─── BaseSchema ────────────────────────────────────────────────────────────────

export enum BaseSchema {
  BBox = "BBox",
  Mask = "CompressedRLE",
  MultiPath = "MultiPath",
  Keypoints = "KeyPoints",
  Tracklet = "Tracklet",
  TextSpan = "TextSpan",
  Item = "Item",
  Source = "Source",
  Entity = "Entity",
  Image = "Image",
  SequenceFrame = "SequenceFrame",
  TextView = "Text",
  Feature = "Feature",
  Classification = "Classification",
  Conversation = "Conversation",
  Message = "Message",
}

// ─── WorkspaceType ─────────────────────────────────────────────────────────────

export enum WorkspaceType {
  IMAGE = "image",
  VIDEO = "video",
  IMAGE_VQA = "image_vqa",
  IMAGE_TEXT_ENTITY_LINKING = "image_text_entity_linking",
  PCL_3D = "3d", //forbidden to use "3D" as enum name
  UNDEFINED = "undefined",
}

// ─── Reference, TableInfo ──────────────────────────────────────────────────────

/** Mutable reference used in the existing persistence layer. See also document.ts Reference. */
export interface Reference {
  id: string;
  name: string;
}

/** Mutable table info used in the existing persistence layer. See also document.ts TableInfo. */
export interface TableInfo {
  name: string;
  group: string;
  base_schema: BaseSchema;
}

// ─── RawSchemaData ─────────────────────────────────────────────────────────────

export interface RawSchemaData {
  id: string;
  table_info: TableInfo;
  created_at: string;
  updated_at: string;
  data: Record<string, unknown>;
}

// ─── BaseData ──────────────────────────────────────────────────────────────────

export class BaseData<T extends object> {
  id: string;
  table_info: TableInfo;
  created_at: string;
  updated_at: string;
  data: T;

  constructor(obj: RawSchemaData) {
    this.id = obj.id;
    this.table_info = obj.table_info;
    this.created_at = obj.created_at;
    this.updated_at = obj.updated_at;
    this.data = obj.data as T;
  }

  static nonFeaturesFields(): string[] {
    return ["id", "created_at", "updated_at"];
  }

  getDynamicFields(): string[] {
    const instanceKeys = Object.keys(this.data);
    return instanceKeys.filter(
      (key) => !(this.constructor as typeof BaseData).nonFeaturesFields().includes(key),
    );
  }
}

// ─── DatasetBrowser ────────────────────────────────────────────────────────────

export interface DatasetStat {
  name: string;
  type: string;
  histogram: Record<string, number | string | boolean>[];
  range?: number[];
}

export type TableRow = Record<string, string | number | boolean | DatasetStat>;

export interface TableColumn {
  name: string;
  type: string;
  /** What the column is called, when its name is not what a person reads: a statistic's label. */
  label?: string;
}

export interface TableData {
  columns: TableColumn[];
  rows: TableRow[];
}

export interface PaginationInfo {
  current_page: number;
  page_size: number;
  total_size: number;
}

/** One view preview available to a record card (image thumbnail or text excerpt). */
export interface RecordPreview {
  /** Logical view name (e.g. "image", "front_camera", "text"). */
  name: string;
  kind: "image" | "text";
  /** Backing resource ("images" | "sframes" | "texts") — sframes render a film badge. */
  resource: string;
  url: string;
  excerpt?: string;
}

/** Card-oriented projection of a record for the gallery view. */
export interface RecordCard {
  id: string;
  split?: string;
  status?: string;
  /** Similarity distance in ranked (semantic / find-similar) mode. */
  distance?: number;
  previews: RecordPreview[];
  /** Scalar custom attributes (system fields excluded). */
  attrs: Record<string, string | number | boolean>;
}

export interface DatasetBrowserType {
  id: string;
  name: string;
  table_data: TableData;
  card_data?: RecordCard[];
  pagination: PaginationInfo;
  isErrored?: boolean;
}

export class DatasetBrowser implements DatasetBrowserType {
  id: string;
  name: string;
  table_data: TableData;
  card_data?: RecordCard[];
  pagination: PaginationInfo;
  isErrored?: boolean;

  constructor(obj: DatasetBrowserType) {
    this.id = obj.id;
    this.name = obj.name;
    this.table_data = obj.table_data;
    this.card_data = obj.card_data;
    this.pagination = obj.pagination;
    this.isErrored = obj.isErrored;
  }
}

// ─── Dataset Schema Types ──────────────────────────────────────────────────────

export interface FieldInfo {
  type: string;
  collection: boolean;
  required?: boolean;
  default?: unknown;
}
export interface DS_Schema {
  base_schema: BaseSchema;
  fields: Record<string, FieldInfo>;
  schema: string;
}

export type DS_NamedSchema = DS_Schema & {
  name: string;
};
export interface DatasetSchema {
  relations: Record<string, string[]>;
  schemas: Record<string, DS_Schema>;
  groups: {
    annotations: string[];
    entities: string[];
    item: string[];
    views: string[];
    embeddings: string[];
  };
}

// ─── DisplayControl, AnnotationThumbnail ─────────────────────────────────────────────────────

export interface DisplayControl {
  hidden: boolean;
  editing: boolean;
  highlighted: "all" | "self" | "none";
  open?: boolean;
}

/**
 * How a shape shows by default. Frozen, and copied into each annotation: the Fusion tool, the
 * pre-annotation review and the highlight of a track's shapes write an annotation's display state in
 * place, and every annotation of a record read used to hold this one object — a pick of the Fusion
 * tool dimmed every shape of the record, and of each record opened after it, until the page was
 * reloaded.
 */
export const initDisplayControl: Readonly<DisplayControl> = Object.freeze({
  hidden: false,
  editing: false,
  highlighted: "all",
});

/**
 * A crop of the image of a view around a shape, as the inspector's preview, the entity cards and
 * the relink menu show it.
 */
export type AnnotationThumbnail = FileThumbnail | StillThumbnail | FrameThumbnail;

/**
 * The crop of an image that the browser decodes from its file: a frame of a video that it shows
 * itself, as a JPEG, or an image in the 3D workspace, whose viewers do not show their images
 * through the Workspace's store.
 */
export interface FileThumbnail {
  kind: "file";
  uri: string;
  view: string;
  baseImageDimensions: {
    width: number;
    height: number;
  };
  /** The rectangle of the shape, in fractions of the size that the dataset records. */
  coords: Array<number>;
}

/**
 * The crop of a still image, drawn from the image that the Workspace shows for its view (UI-93):
 * an ordinary image as the Workspace decoded it, a TIFF's included, or a value image as it paints
 * it, on the range and the palette of its view.
 */
export interface StillThumbnail {
  kind: "still";
  view: string;
  image: ShownViewImage;
  /**
   * The rectangle of the shape, in the pixels of the file, whatever size the dataset records for
   * it (DATA-64). It may reach past the image, where the crop shows nothing.
   */
  rect: BoundingBox;
}

/**
 * The crop of a frame of a video that the app decodes itself (UI-93): a `.npy` or a TIFF, which no
 * `<img>` shows in every browser, or a frame of a view that holds value images. It is drawn from
 * the frame decoded, whichever frame the video shows, a value frame painted on the range and the
 * palette of its view, and placed in the pixels of its file, whatever size the dataset records
 * (DATA-64), which the app knows once it has decoded the frame.
 */
export interface FrameThumbnail {
  kind: "frame";
  view: string;
  /** The index of the frame in the video. */
  frameIndex: number;
  /** The id of the frame's row: a frame of another record at that index is not this one. */
  frameId: string;
  /** The rectangle of the shape, as its annotation holds it. */
  region: ShapeRegion;
}

// ─── Item Data Types ───────────────────────────────────────────────────────────

/** What Canvas2D draws for the image of a view: a decoded image, or the canvas of a value image. */
export type LoadedImageElement = HTMLImageElement | ImageBitmap | HTMLCanvasElement;

/**
 * The image that the Workspace shows for a view of a still record, of the size of its file
 * (DATA-64), from which the crops of the view's shapes are drawn (UI-93).
 */
export type ShownViewImage = OrdinaryViewImage | PaintedViewImage;

/** An ordinary image, as the Workspace decoded it (UI-103). */
export interface OrdinaryViewImage {
  readonly kind: "ordinary";
  readonly view: string;
  readonly element: LoadedImageElement;
  readonly width: number;
  readonly height: number;
}

/**
 * A value image, painted on the range and the palette of its view (UI-93): its colors, row by row,
 * four bytes per pixel, a pixel that holds no value fully transparent (UI-102). They are painted
 * again in place at each change of the range or of the palette, after which `valuePaintRevision`
 * changes (UI-99).
 */
export interface PaintedViewImage {
  readonly kind: "value";
  readonly view: string;
  readonly width: number;
  readonly height: number;
  readonly rgba: Uint8ClampedArray;
}

export type LoadedImage = {
  id: string;
  element: LoadedImageElement;
  /**
   * The numbers of a value image (UI-93), which `element` shows painted on its range and its
   * palette: Canvas2D draws it never cached, filtered nor smoothed, and reads the number of the
   * pixel under the pointer from them (UI-101). Absent for an ordinary image.
   */
  value?: ShownValueImage;
};
export type LoadedImagesPerView = Record<string, LoadedImage[]>;

export interface ItemFeature {
  name: string;
  dtype: string;
  value: number | string | boolean | Array<string | number | boolean> | DatasetStat;
  required?: boolean;
}

export interface FeatureList {
  restricted: boolean;
  values: Array<string>;
}

export interface FeaturesValues {
  main: Record<string, FeatureList>;
  objects: Record<string, FeatureList>;
}

// ─── DatasetInfo ───────────────────────────────────────────────────────────────

export interface DatasetInfoType {
  id: string;
  name: string;
  description: string;
  size: string;
  preview: string;
  creation_date: string;
  bookmarks: string[];
  workspace: string;
  num_items: number;
  isFiltered?: boolean;
}

export class DatasetInfo implements DatasetInfoType {
  id: string;
  name: string;
  description: string;
  num_items: number;
  size: string;
  preview: string;
  creation_date: string;
  bookmarks: string[];
  workspace: WorkspaceType;
  isFiltered?: boolean;

  constructor(obj: DatasetInfoType) {
    this.id = obj.id;
    this.name = obj.name;
    this.description = obj.description;
    this.num_items = obj.num_items;
    this.size = obj.size;
    this.preview = obj.preview;
    this.creation_date = obj.creation_date;
    this.bookmarks = obj.bookmarks;
    this.workspace = obj.workspace as WorkspaceType;
    this.isFiltered = obj.isFiltered;
  }
}

// ─── Source ────────────────────────────────────────────────────────────────────

export interface SourceData {
  name: string;
  kind: string;
  metadata: Record<string, unknown>;
}

export class Source extends BaseData<SourceData> {
  constructor(obj: RawSchemaData) {
    super(obj);
  }
}

// ─── Item ──────────────────────────────────────────────────────────────────────

export class Item extends BaseData<Record<string, unknown>> {
  constructor(obj: RawSchemaData) {
    super(obj);
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields();
  }
}

// ─── Annotation ────────────────────────────────────────────────────────────────

export interface AnnotationData {
  item_id: string;
  entity_id: string;
  source_id?: string;
  source_type?: string;
  source_name?: string;
  source_metadata?: string;
  view_name: string;
  inference_metadata: Record<string, unknown>;
  [key: string]: unknown;
}

export interface PerFrameAnnotationData extends AnnotationData {
  tracklet_id: string;
  entity_dynamic_state_id: string;
  frame_id: string;
  frame_index: number;
}

export type AnnotationUIFields = {
  datasetItemType: WorkspaceType;
  displayControl: DisplayControl;
  frame_index?: number;
  review_state?: "accepted" | "rejected"; //for pre-annotation
  // A model's row accepted here and not saved yet: shown accepted, and its next update carries
  // the Accept (`toResourceMutation`). Leaving the record without saving drops it.
  unsavedAccept?: boolean;
  top_entities?: Entity[];
};

export abstract class Annotation extends BaseData<AnnotationData> {
  //UI only fields
  ui: AnnotationUIFields = {
    datasetItemType: WorkspaceType.UNDEFINED,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
  }

  static nonFeaturesFields(): string[] {
    return super
      .nonFeaturesFields()
      .concat([
        "item_id",
        "entity_id",
        "source_id",
        "source_type",
        "source_name",
        "source_metadata",
        "view_name",
        "inference_metadata",
      ]);
  }

  static perFrameNonFeaturesFields(): string[] {
    return Annotation.nonFeaturesFields().concat([
      "frame_id",
      "frame_index",
      "tracklet_id",
      "entity_dynamic_state_id",
    ]);
  }

  static deepCreateInstanceArray(
    objs: Record<string, RawSchemaData[]>,
  ): Record<string, Annotation[]> {
    const newObj: Record<string, Annotation[]> = {};
    for (const [k, vs] of Object.entries(objs)) {
      newObj[k] = [];
      for (const v of vs) {
        const typedAnnotation = createTypedAnnotation(v);
        if (typedAnnotation) {
          newObj[k].push(typedAnnotation);
        }
      }
    }
    return newObj;
  }

  is_type(type: BaseSchema): boolean {
    if (!this) {
      console.error("ERROR: do not use 'is_*' on uninitialized object");
      return false;
    }
    return this.table_info.base_schema === type;
  }
}

// ─── Entity ────────────────────────────────────────────────────────────────────

export interface EntityData {
  item_id: string;
  parent_id: string;
  [key: string]: unknown;
}

export type EntityUIFields = {
  childs?: Annotation[];
  displayControl: DisplayControl;
};

export class Entity extends BaseData<EntityData> {
  //UI fields
  ui: EntityUIFields = { childs: [], displayControl: { ...initDisplayControl, open: false } };

  constructor(obj: RawSchemaData) {
    super(obj);
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["item_id", "parent_id"]);
  }

  static deepCreateInstanceArrayOrPlain(
    objs: Record<string, RawSchemaData | RawSchemaData[]>,
  ): Record<string, Entity[]> {
    const newObj: Record<string, Entity[]> = {};
    for (const [k, vs] of Object.entries(objs)) {
      newObj[k] = [];

      if (Array.isArray(vs)) {
        for (const v of vs) {
          newObj[k].push(createTypedEntity(v));
        }
      } else {
        newObj[k].push(createTypedEntity(vs));
      }
    }
    return newObj;
  }

  is_type(type: BaseSchema): boolean {
    if (!this) {
      console.error("ERROR: do not use 'is_*' on uninitialized object");
      return false;
    }
    return this.table_info.base_schema === type;
  }

  get is_conversation(): boolean {
    return this.is_type(BaseSchema.Conversation);
  }
}

export function entityHasTracklets(entity: Entity): boolean {
  return entity.ui.childs?.some((ann) => ann.is_type(BaseSchema.Tracklet)) ?? false;
}

// ─── BBox ──────────────────────────────────────────────────────────────────────

export interface BBoxData {
  confidence: number;
  coords: number[];
  format: string;
  is_normalized: boolean;
  [key: string]: unknown;
}

export class BBox extends Annotation {
  declare data: BBoxData & PerFrameAnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    opacity?: number;
    strokeFactor?: number;
    tooltip?: string;
    startRef?: BBox; //for interpolated box
  } = { datasetItemType: WorkspaceType.UNDEFINED, displayControl: { ...initDisplayControl } };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as BBoxData & PerFrameAnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super
      .perFrameNonFeaturesFields()
      .concat(["coords", "format", "is_normalized", "confidence"]);
  }

  static cloneForFrame(
    source: BBox,
    overrides: {
      id?: string;
      coords?: number[];
      view_name?: string;
      frame_id?: string;
      frame_index?: number;
      source_id?: string;
      source_type?: string;
      source_name?: string;
      source_metadata?: string;
    },
  ): BBox {
    const cloned = structuredClone(source);
    const { ui, ...dataFields } = cloned;
    const instance = new BBox(dataFields);
    const { startRef, ...cleanUi } = ui;
    void startRef;
    instance.ui = cleanUi;
    instance.ui.top_entities = source.ui.top_entities; // preserve class refs
    if (overrides.id !== undefined) instance.id = overrides.id;
    if (overrides.coords !== undefined) instance.data.coords = overrides.coords;
    if (overrides.view_name !== undefined) instance.data.view_name = overrides.view_name;
    if (overrides.frame_id !== undefined) instance.data.frame_id = overrides.frame_id;
    if (overrides.frame_index !== undefined) {
      instance.ui.frame_index = overrides.frame_index;
      instance.data.frame_index = overrides.frame_index;
    }
    if (overrides.source_id !== undefined) instance.data.source_id = overrides.source_id;
    if (overrides.source_type !== undefined) instance.data.source_type = overrides.source_type;
    if (overrides.source_name !== undefined) instance.data.source_name = overrides.source_name;
    if (overrides.source_metadata !== undefined)
      instance.data.source_metadata = overrides.source_metadata;
    instance.updated_at = new Date(Date.now()).toISOString().replace(/Z$/, "+00:00");
    return instance;
  }
}

// ─── Classification ────────────────────────────────────────────────────────────

export interface ClassificationData {
  labels: string[];
  confidences: number[];
  [key: string]: unknown;
}

export class Classification extends Annotation {
  declare data: ClassificationData & AnnotationData;

  //UI only fields
  ui: AnnotationUIFields = {
    datasetItemType: WorkspaceType.UNDEFINED,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as ClassificationData & AnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["labels", "confidences"]);
  }
}

// ─── Keypoints ─────────────────────────────────────────────────────────────────

export interface KeypointsData {
  template_id: string;
  coords: number[];
  states: string[];
  [key: string]: unknown;
}

export class Keypoints extends Annotation {
  declare data: KeypointsData & PerFrameAnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    opacity?: number;
    strokeFactor?: number;
    tooltip?: string;
  } = {
    datasetItemType: WorkspaceType.UNDEFINED,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as KeypointsData & PerFrameAnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super.perFrameNonFeaturesFields().concat(["template_id", "coords", "states"]);
  }

  static cloneForFrame(
    source: Keypoints,
    overrides: {
      id?: string;
      coords?: number[];
      states?: string[];
      view_name?: string;
      frame_id?: string;
      frame_index?: number;
      source_id?: string;
      source_type?: string;
      source_name?: string;
      source_metadata?: string;
      displayControl?: DisplayControl;
    },
  ): Keypoints {
    const cloned = structuredClone(source);
    const { ui, ...dataFields } = cloned;
    const instance = new Keypoints(dataFields);
    instance.ui = ui;
    instance.ui.top_entities = source.ui.top_entities; // preserve class refs
    if (overrides.id !== undefined) instance.id = overrides.id;
    if (overrides.coords !== undefined) instance.data.coords = overrides.coords;
    if (overrides.states !== undefined) instance.data.states = overrides.states;
    if (overrides.view_name !== undefined) instance.data.view_name = overrides.view_name;
    if (overrides.frame_id !== undefined) instance.data.frame_id = overrides.frame_id;
    if (overrides.frame_index !== undefined) {
      instance.ui.frame_index = overrides.frame_index;
      instance.data.frame_index = overrides.frame_index;
    }
    if (overrides.source_id !== undefined) instance.data.source_id = overrides.source_id;
    if (overrides.source_type !== undefined) instance.data.source_type = overrides.source_type;
    if (overrides.source_name !== undefined) instance.data.source_name = overrides.source_name;
    if (overrides.source_metadata !== undefined)
      instance.data.source_metadata = overrides.source_metadata;
    if (overrides.displayControl !== undefined)
      instance.ui.displayControl = overrides.displayControl;
    instance.updated_at = new Date(Date.now()).toISOString().replace(/Z$/, "+00:00");
    return instance;
  }
}

// ─── Mask ──────────────────────────────────────────────────────────────────────

export interface MaskData {
  size: number[];
  counts: number[] | string;
  [key: string]: unknown;
}

export class Mask extends Annotation {
  declare data: MaskData & PerFrameAnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    opacity?: number;
    strokeFactor?: number;
    bitmapUrl?: string;
    bitmapCanvas?: OffscreenCanvas;
    bounds?: import("$lib/utils/maskUtils").MaskBounds;
    tooltip?: string;
  } = { datasetItemType: WorkspaceType.UNDEFINED, displayControl: { ...initDisplayControl } };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as MaskData & PerFrameAnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super.perFrameNonFeaturesFields().concat(["size", "counts"]);
  }
}

// ─── MultiPath ─────────────────────────────────────────────────────────────────

export interface MultiPathData {
  coords: number[];
  num_points: number[];
  is_closed: boolean;
  [key: string]: unknown;
}

export class MultiPath extends Annotation {
  declare data: MultiPathData & PerFrameAnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    opacity?: number;
    strokeFactor?: number;
    tooltip?: string;
  } = {
    datasetItemType: WorkspaceType.UNDEFINED,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as MultiPathData & PerFrameAnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super.perFrameNonFeaturesFields().concat(["coords", "num_points", "is_closed"]);
  }
}

// ─── TextSpan ──────────────────────────────────────────────────────────────────

export interface TextSpanData {
  spans_start: number[];
  spans_end: number[];
  mention: string;
  [key: string]: unknown;
}

export type TextSpanTypeWithViewName = TextSpanData & {
  view_name: string;
};

export class TextSpan extends Annotation {
  declare data: TextSpanData & AnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    bgColor?: string;
  } = {
    datasetItemType: WorkspaceType.IMAGE_TEXT_ENTITY_LINKING,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as TextSpanData & AnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["mention", "spans_start", "spans_end"]);
  }
}

// ─── Tracklet (annotation — temporal container) ────────────────────────────────

export interface TrackletData {
  start_frame: number;
  end_frame: number;
  start_timestamp: number;
  end_timestamp: number;
  [key: string]: unknown;
}

export class Tracklet extends Annotation {
  declare data: TrackletData & AnnotationData;

  //UI only fields
  ui: AnnotationUIFields & {
    childs: Annotation[];
  } = {
    datasetItemType: WorkspaceType.VIDEO,
    childs: [],
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as TrackletData & AnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super
      .nonFeaturesFields()
      .concat(["start_frame", "end_frame", "start_timestamp", "end_timestamp"]);
  }
}

// ─── Message ───────────────────────────────────────────────────────────────────

export enum MessageTypeEnum {
  SYSTEM = "SYSTEM",
  QUESTION = "QUESTION",
  ANSWER = "ANSWER",
}

export enum QuestionTypeEnum {
  OPEN = "OPEN",
  SINGLE_CHOICE = "SINGLE_CHOICE",
  SINGLE_CHOICE_EXPLANATION = "SINGLE_CHOICE_EXPLANATION",
  MULTI_CHOICE = "MULTI_CHOICE",
  MULTI_CHOICE_EXPLANATION = "MULTI_CHOICE_EXPLANATION",
}

interface BaseMessageData {
  number: number;
  user: string;
  timestamp: string;
  content: string;
  [key: string]: unknown;
}

export type QuestionType = BaseMessageData & {
  type: MessageTypeEnum.QUESTION;
  choices: string[];
  question_type: QuestionTypeEnum;
};

export type AnswerType = BaseMessageData & {
  type: MessageTypeEnum.ANSWER;
};

export type SystemMessageType = BaseMessageData & {
  type: MessageTypeEnum.SYSTEM;
};

export type MessageType = QuestionType | AnswerType | SystemMessageType;

export class Message extends Annotation {
  declare data: MessageType & AnnotationData;

  //UI only fields
  ui: AnnotationUIFields = {
    datasetItemType: WorkspaceType.IMAGE_VQA,
    displayControl: { ...initDisplayControl },
  };

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as MessageType & AnnotationData;
  }

  static nonFeaturesFields(): string[] {
    return super
      .nonFeaturesFields()
      .concat([
        "number",
        "user",
        "type",
        "content",
        "timestamp",
        "choices",
        "question_type",
        "explanation",
      ]);
  }
}

export const isQuestionData = (messageType: MessageType): messageType is QuestionType => {
  return messageType.type === MessageTypeEnum.QUESTION;
};

// ─── View ──────────────────────────────────────────────────────────────────────

export interface ViewData {
  item_id: string;
  parent_id: string;
  view_name: string;
  [key: string]: unknown;
}

export abstract class View extends BaseData<ViewData> {
  constructor(obj: RawSchemaData) {
    super(obj);
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["item_id", "parent_id", "view_name"]);
  }

  static deepCreateInstanceArrayOrPlain(
    objs: Record<string, RawSchemaData | RawSchemaData[]>,
  ): Record<string, View | View[]> {
    const newObj: Record<string, View | View[]> = {};
    for (const [k, vs] of Object.entries(objs)) {
      const view = createTypedView(vs);
      newObj[k] = view;
    }
    return newObj;
  }
}

// ─── Image ─────────────────────────────────────────────────────────────────────

export interface ImageData {
  url: string;
  width: number;
  height: number;
  format: string;
  [key: string]: unknown;
}

export class Image extends View {
  declare data: ImageData & ViewData;

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as ImageData & ViewData;
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["url"]);
  }
}

export const isImage = (view: View | View[]): view is Image =>
  Array.isArray(view) === false && view.table_info.base_schema === BaseSchema.Image;

// ─── SequenceFrame ─────────────────────────────────────────────────────────────

export interface SequenceFrameData {
  timestamp: number;
  frame_index: number;
  [key: string]: unknown;
}

export class SequenceFrame extends Image {
  declare data: SequenceFrameData & ImageData & ViewData;

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as SequenceFrameData & ImageData & ViewData;
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["timestamp", "frame_index"]);
  }
}

export const isSequenceFrameArray = (view: View | View[]): view is SequenceFrame[] =>
  Array.isArray(view) && view.every((v) => v.table_info.base_schema === BaseSchema.SequenceFrame);

// Defined here to avoid circular dependency
export const isMediaView = (view: View | View[]): view is Image | SequenceFrame[] => {
  if (Array.isArray(view)) {
    return view.every((v) => v.table_info.base_schema === BaseSchema.SequenceFrame);
  }
  return view.table_info.base_schema === BaseSchema.Image;
};

// ─── TextView ──────────────────────────────────────────────────────────────────

export interface TextViewData {
  content: string;
  [key: string]: unknown;
}

export class TextView extends View {
  declare data: TextViewData & ViewData;

  constructor(obj: RawSchemaData) {
    super(obj);
    this.data = obj.data as TextViewData & ViewData;
  }

  static nonFeaturesFields(): string[] {
    return super.nonFeaturesFields().concat(["content"]);
  }
}

export const isTextView = (view: View | View[]): view is TextView =>
  Array.isArray(view) === false && view.table_info.base_schema === BaseSchema.TextView;

// ─── ViewEmbedding ─────────────────────────────────────────────────────────────

export interface ViewEmbedding {
  id: string;
  table_info: TableInfo;
  created_at: string;
  updated_at: string;
  data: {
    item_id: string;
    view_name: string;
    frame_id: string;
    vector: number[];
    shape: number[];
    [key: string]: unknown;
  };
}

// ─── DatasetMoreInfo ───────────────────────────────────────────────────────────

export interface DatasetMoreInfo {
  id: string;
  data: {
    source: string;
    split: string;
  };
  info: {
    annotations: Record<string, { count: number }>;
    entities: Record<string, { count: number }>;
    views: Record<string, { count: number }>;
    embeddings: Record<string, { count: number }>;
  };
  table_info: TableInfo;
}

// ─── Schema, SaveItem, Dataset ───────────────────────────────────

export type Schema = Annotation | Entity | Item | Source;

/** Concrete save item for persistence — data is typed to Schema. See also services.ts SaveItem. */
export type SaveItem = {
  change_type: "add" | "update" | "delete";
  data: Schema;
};

export interface Dataset {
  id: string;
  schema: DatasetSchema;
  featureValues: object; //not used right now, maybe we will make a real type if needed
  info: DatasetInfo;
  /** The pixel values that its views declare (DATA-62, API-95), by the view's logical name. */
  pixelValues: ViewsPixelValues;
}

// ─── SplitStatusCount ────────────────────────────────────────────────────────

export interface SplitStatusCount {
  split: string;
  status: string;
  count: number;
}
