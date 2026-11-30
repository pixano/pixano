/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { JSON_HEADERS, requestJson } from "./apiClient";

/** What a statistic gives one value for. */
export type StatisticLevel = "record" | "entity";
/** How a statistic measures what it measures. */
export type StatisticMeasure = "count" | "area" | "image_ratio";
/** How several areas become one value. */
export type StatisticAggregation = "mean" | "min" | "max" | "sum";
/** Whose annotations a statistic counts. */
export type AnnotationOrigin = "model" | "not_model";

/** Counts only the annotations whose object has an attribute at a value, or only such objects. */
export type AttributeFilter = { field: string; value: string };

/** The choices a statistic is composed of, as the backend validates them. */
export type StatisticChoices = {
  level: StatisticLevel;
  element: string;
  measure: StatisticMeasure;
  aggregation?: StatisticAggregation | null;
  attribute?: AttributeFilter | null;
  origin?: AnnotationOrigin | null;
  review_status?: string | null;
};

/** A statistic of the library, as people composed it. */
export type StatisticDefinition = {
  /** Its column, unique per level. */
  name: string;
  level: StatisticLevel;
  choices: StatisticChoices;
  label: string;
  description: string;
  unit: string;
  value_type: "int" | "float";
  version: number;
  created_at: string;
};

/** A statistic whose values a dataset holds, with the job that computed them last and when. */
export type ComputedStatistic = {
  definition: StatisticDefinition;
  job_id: string;
  computed_at: string;
};

/** Something of a dataset a statistic can measure. */
export type ElementChoice = {
  element: string;
  name: string;
  levels: StatisticLevel[];
  measures: StatisticMeasure[];
  /** Whether a model's annotations of it can be counted at a review status. */
  reviewable: boolean;
};

/** An attribute of a dataset's objects a statistic can filter on. */
export type AttributeChoice = {
  field: string;
  type: "str" | "bool";
  values: string[];
  /** False when the attribute takes more values than are listed. */
  values_complete: boolean;
};

/** Everything a dataset offers to compose a statistic from. */
export type DatasetStatisticChoices = {
  elements: ElementChoice[];
  attributes: AttributeChoice[];
  origins: AnnotationOrigin[];
  review_statuses: string[];
};

/** A statistic a person composes for the library. */
export type ComposeStatisticRequest = {
  choices: StatisticChoices;
  label: string;
  description: string;
};

/**
 * The longest label, description and attribute value a statistic takes, as the backend bounds them
 * (`pixano.statistics.definitions`): a longer one is refused.
 */
export const MAX_LABEL_LENGTH = 120;
export const MAX_DESCRIPTION_LENGTH = 1000;
export const MAX_ATTRIBUTE_VALUE_LENGTH = 512;

/** The job kind that computes statistics (pixano-worker's `StatisticsKind.name`). */
export const STATISTICS_KIND = "statistics";

/**
 * What names a statistic among a record's columns: its table, then its column — as the explorer's
 * filters and sorts name it, apart from a record's own column of the same name.
 */
export const STATISTICS_COLUMN_PREFIX = "record_statistics.";

/** What the dataset offers to compose a statistic from. */
export function getStatisticChoices(datasetId: string): Promise<DatasetStatisticChoices> {
  return requestJson<DatasetStatisticChoices>(
    `/datasets/${datasetId}/statistics/choices`,
    {},
    "getStatisticChoices",
  );
}

/** The statistics of the library that apply to the dataset, still computed as composed. */
export function listApplicableStatistics(datasetId: string): Promise<StatisticDefinition[]> {
  return requestJson<StatisticDefinition[]>(
    `/datasets/${datasetId}/statistics/definitions`,
    {},
    "listApplicableStatistics",
  );
}

/** The statistics whose values the dataset holds. */
export function listComputedStatistics(datasetId: string): Promise<ComputedStatistic[]> {
  return requestJson<ComputedStatistic[]>(
    `/datasets/${datasetId}/statistics`,
    {},
    "listComputedStatistics",
  );
}

/**
 * Add a statistic to the library. Composing one the library holds already answers it, as it was
 * stored, its name and label included.
 */
export function composeStatistic(request: ComposeStatisticRequest): Promise<StatisticDefinition> {
  return requestJson<StatisticDefinition>(
    "/statistics/definitions",
    { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(request) },
    "composeStatistic",
  );
}
