/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Composing a statistic from what a dataset offers, and reading the statistics it computed.
 *
 * A statistic is composed from fixed choices — never a formula, never code: its level, what it
 * measures, how, and optional filters on what counts (backend-processing §22). The choices come
 * from the dataset: a dataset of masks offers no box. What one choice allows depends on another —
 * an area needs an aggregation, objects have no origin, only the kinds an interface reviews have
 * a review status — and the rules below keep a draft within what the backend accepts.
 */

import type {
  AnnotationOrigin,
  ComposeStatisticRequest,
  ComputedStatistic,
  DatasetStatisticChoices,
  ElementChoice,
  StatisticAggregation,
  StatisticDefinition,
  StatisticLevel,
  StatisticMeasure,
} from "$lib/api/statisticsApi";
import { labelWithUnit } from "$lib/utils/columns";

/** A statistic being composed, as its form holds it: an empty text is a choice not made. */
export type StatisticDraft = {
  level: StatisticLevel;
  element: string;
  measure: StatisticMeasure;
  /** Kept while the measure is a count, which takes none, so that switching back restores it. */
  aggregation: StatisticAggregation;
  attributeField: string;
  attributeValue: string;
  origin: AnnotationOrigin | "";
  reviewStatus: string;
  label: string;
  description: string;
};

/** The element that stands for the dataset's objects themselves. */
const ENTITY_ELEMENT = "entity";
const COUNT: StatisticMeasure = "count";
const MODEL: AnnotationOrigin = "model";
const NOT_MODEL: AnnotationOrigin = "not_model";
const DEFAULT_AGGREGATION: StatisticAggregation = "mean";
/** The levels in the order they are offered: per record first. */
const LEVEL_ORDER: StatisticLevel[] = ["record", "entity"];

export const LEVEL_LABELS: Record<StatisticLevel, string> = {
  record: "Per record",
  entity: "Per object",
};

export const MEASURE_LABELS: Record<StatisticMeasure, string> = {
  count: "Count",
  area: "Area in pixels",
  image_ratio: "Share of the image",
};

export const AGGREGATION_LABELS: Record<StatisticAggregation, string> = {
  mean: "Mean",
  min: "Minimum",
  max: "Maximum",
  sum: "Sum",
};

export const ORIGIN_LABELS: Record<AnnotationOrigin, string> = {
  model: "Made by a model",
  not_model: "Not made by a model",
};

/** The review statuses a model's annotations are counted at, as a person reads them. */
const REVIEW_STATUS_LABELS: Record<string, string> = {
  pending: "Waiting for review",
  accepted: "Accepted",
};

export function reviewStatusLabel(status: string): string {
  return REVIEW_STATUS_LABELS[status] ?? status;
}

/** The levels the dataset offers a statistic at, per record first. */
export function levelsOf(choices: DatasetStatisticChoices): StatisticLevel[] {
  return LEVEL_ORDER.filter((level) =>
    choices.elements.some((element) => element.levels.includes(level)),
  );
}

/** What can be measured at a level. */
export function elementsAt(
  choices: DatasetStatisticChoices,
  level: StatisticLevel,
): ElementChoice[] {
  return choices.elements.filter((element) => element.levels.includes(level));
}

/** A first draft: the first thing measured per record, counted. Null when nothing can be. */
export function emptyDraft(choices: DatasetStatisticChoices): StatisticDraft | null {
  const level = levelsOf(choices)[0];
  if (level === undefined) return null;
  return normalizeDraft(choices, {
    level,
    element: "",
    measure: COUNT,
    aggregation: DEFAULT_AGGREGATION,
    attributeField: "",
    attributeValue: "",
    origin: "",
    reviewStatus: "",
    label: "",
    description: "",
  });
}

/**
 * The draft brought within what the dataset offers, after one of its choices changed: an element
 * not measured at the level gives way to the first one that is, a measure it does not take to a
 * count, and a filter that no longer applies is dropped.
 */
export function normalizeDraft(
  choices: DatasetStatisticChoices,
  draft: StatisticDraft,
): StatisticDraft {
  const levels = levelsOf(choices);
  const level = levels.includes(draft.level) ? draft.level : (levels[0] ?? draft.level);
  const elements = elementsAt(choices, level);
  const element =
    elements.find((candidate) => candidate.element === draft.element) ?? elements[0] ?? null;
  const measure = element?.measures.includes(draft.measure) ? draft.measure : COUNT;
  const attribute = choices.attributes.find(
    (candidate) => candidate.field === draft.attributeField,
  );
  const reviewable = Boolean(element?.reviewable) && draft.origin !== NOT_MODEL;
  const reviewStatus = reviewable ? draft.reviewStatus : "";
  // A review status is a model's annotations': the origin says so, as the backend stores it.
  const origin =
    element?.element === ENTITY_ELEMENT ? "" : reviewStatus !== "" ? MODEL : draft.origin;
  return {
    ...draft,
    level,
    element: element?.element ?? "",
    measure,
    attributeField: attribute ? attribute.field : "",
    attributeValue: attribute ? draft.attributeValue : "",
    origin,
    reviewStatus,
  };
}

/** Whether the measure needs an aggregation: several areas make one value only once aggregated. */
export function needsAggregation(draft: StatisticDraft): boolean {
  return draft.measure !== COUNT;
}

/** Whether annotations can be counted by origin: objects have none. */
export function originApplies(draft: StatisticDraft): boolean {
  return draft.element !== ENTITY_ELEMENT;
}

/** Whether a review status can be chosen: for a kind an interface reviews, made by a model. */
export function reviewStatusApplies(
  choices: DatasetStatisticChoices,
  draft: StatisticDraft,
): boolean {
  const element = choices.elements.find((candidate) => candidate.element === draft.element);
  return Boolean(element?.reviewable) && draft.origin !== NOT_MODEL;
}

/** What the draft still lacks before it can be added, in a person's words; null when nothing. */
export function missingChoice(draft: StatisticDraft): string | null {
  if (draft.element === "") return "Choose what to measure.";
  if (draft.attributeField !== "" && draft.attributeValue.trim() === "")
    return "Choose the value of the attribute.";
  return null;
}

/** The request that adds the draft's statistic to the library. */
export function toComposeRequest(draft: StatisticDraft): ComposeStatisticRequest {
  return {
    choices: {
      level: draft.level,
      element: draft.element,
      measure: draft.measure,
      aggregation: needsAggregation(draft) ? draft.aggregation : null,
      attribute:
        draft.attributeField !== ""
          ? { field: draft.attributeField, value: draft.attributeValue.trim() }
          : null,
      origin: draft.origin === "" ? null : draft.origin,
      review_status: draft.reviewStatus === "" ? null : draft.reviewStatus,
    },
    label: draft.label.trim(),
    description: draft.description.trim(),
  };
}

/** What tells a statistic apart: its level and its name. */
export function statisticKey(statistic: Pick<StatisticDefinition, "level" | "name">): string {
  return `${statistic.level}/${statistic.name}`;
}

/** When the dataset last computed a statistic, from what it computed; null when it never did. */
export function lastComputedAt(
  computed: ComputedStatistic[],
  definition: StatisticDefinition,
): string | null {
  const key = statisticKey(definition);
  return computed.find((entry) => statisticKey(entry.definition) === key)?.computed_at ?? null;
}

/** A statistic's title: its label, with its unit when it has one, as its column is named. */
export function statisticTitle(definition: Pick<StatisticDefinition, "label" | "unit">): string {
  return labelWithUnit(definition.label, definition.unit);
}

/** Digits a decimal value keeps past one, and the significant digits of one below: enough to
 * compare records, few enough to read a column at a glance. */
const DECIMALS_FROM_ONE = 2;
const SIGNIFICANT_DIGITS_BELOW_ONE = 3;
/** What stands for a value a record does not have: no box, no mean box area. */
export const NO_VALUE = "—";

/** A statistic's value as a column shows it. */
export function formatStatisticValue(value: unknown): string {
  if (typeof value !== "number" || Number.isNaN(value)) return NO_VALUE;
  if (Number.isInteger(value)) return value.toLocaleString();
  if (Math.abs(value) >= 1)
    return value.toLocaleString(undefined, { maximumFractionDigits: DECIMALS_FROM_ONE });
  return value.toLocaleString(undefined, {
    maximumSignificantDigits: SIGNIFICANT_DIGITS_BELOW_ONE,
  });
}
