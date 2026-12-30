/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import * as ort from "onnxruntime-web";

import {
  Annotation,
  Entity,
  Item,
  View,
  WorkspaceType,
  type FeaturesValues,
  type Image,
  type SequenceFrame,
} from "$lib/types/dataset";
import type { NDArrayPayload } from "$lib/types/inference";
import type { FeatureValues } from "$lib/types/shapeTypes";
import type {
  CollectionInput,
  InputFeatures,
  ListInput as ListInputDef,
  OtherInput as OtherInputDef,
} from "$lib/utils/featureValidationSchemas";
import type { ViewsPixelValues } from "$lib/valueImages/pixelValues";

export type MView = Record<string, Image | SequenceFrame[]>;
export type WorkspaceViewerItem = {
  item: Item;
  views: Record<string, View | View[]>;
  ui: {
    datasetId: string;
    type: WorkspaceType;
    /** The pixel values that the dataset's views declare (DATA-62), by the view's logical name. */
    pixelValues?: ViewsPixelValues;
  };
};
export type WorkspaceData = WorkspaceViewerItem & {
  entities: Record<string, Entity[]>;
  annotations: Record<string, Annotation[]>;
};

export type ListInput = ListInputDef;

export type OtherInput = OtherInputDef;

export type CreateEntityInputs = InputFeatures;

export type EntityProperties = { [tableName: string]: { [featName: string]: FeatureValues } };

export type CheckboxFeature = OtherInput & {
  type: "bool";
  value: boolean;
  obj: Item | Entity | Annotation;
};

export type TextFeature = OtherInput & {
  type: "str";
  value: string;
  obj: Item | Entity | Annotation;
};

export type NumberFeature = IntFeature | FloatFeature;

export type IntFeature = OtherInput & {
  type: "int";
  value: number;
  obj: Item | Entity | Annotation;
};

export type FloatFeature = OtherInput & {
  type: "float";
  value: number;
  obj: Item | Entity | Annotation;
};

export type ListFeature = ListInput & {
  value: string;
  obj: Item | Entity | Annotation;
};

export type CollectionFeature = CollectionInput & {
  value: Array<string | number | boolean>;
  obj: Item | Entity | Annotation;
};

export type Feature =
  CheckboxFeature | TextFeature | NumberFeature | ListFeature | CollectionFeature;

export interface InteractiveSegmentationEmbeddingCache {
  image_embedding: NDArrayPayload;
  high_resolution_features?: NDArrayPayload[];
  /**
   * The range on which the model read the value image of the view, as the JSON of its wire range
   * (UI-105). An entry without one was computed with no range, as on an ordinary image.
   */
  range_key?: string;
}

export interface SmartSegmentationUiState {
  phase: "idle" | "pending" | "error";
  requestId: string | null;
  viewName: string | null;
  message: string;
}

export type EmbeddingValue = ort.Tensor | NDArrayPayload | InteractiveSegmentationEmbeddingCache;

export type Embeddings = Record<string, EmbeddingValue>;

export type ModelSelection = {
  currentModalOpen:
    "selectModel" | "selectEmbeddingsTable" | "noModel" | "noEmbeddings" | "loading" | "none";
  selectedModelName: string;
  selectedTableName: string;
  yetToLoadEmbedding: boolean;
};

export type ItemsMeta = {
  //objectFeatures: Record<string, ItemFeature>; // itemFeatures
  featuresList: FeaturesValues;
  item: Item;
  type: WorkspaceType;
  color?: "grayscale" | "rgb" | "rgba";
};

export type Filters = {
  brightness: number;
  contrast: number;
  equalizeHistogram: boolean;
  redRange: number[];
  greenRange: number[];
  blueRange: number[];
};

export type Merges = {
  //reference: Entity,
  to_fuse: Entity[];
  forbids: Entity[];
};

// Filters types
export type LogicOperator = "FIRST" | "AND" | "OR";
type StrOperator = "=" | "startsWith" | "endsWith";
type BoolOperator = "=";
type NumberOperator = "=" | "<" | ">" | "<=" | ">=";
export type FieldOperator = StrOperator | BoolOperator | NumberOperator;
const strOperators: StrOperator[] = ["=", "startsWith", "endsWith"];
const boolOperators: BoolOperator[] = ["="];
const numberOperators: NumberOperator[] = ["=", "<", ">", "<=", ">="];

export function getOperatorsForType(typeVal: string): FieldOperator[] {
  switch (typeVal) {
    case "int":
    case "float":
      return numberOperators;
    case "bool":
      return boolOperators;
    default:
      return strOperators;
  }
}

export type FieldCol = { name: string; type: string };
export type EntityFilter = {
  logicOperator: LogicOperator;
  table: string;
  name: string;
  fieldOperator: FieldOperator;
  value: string | boolean;
};
