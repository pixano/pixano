/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { ViewCard } from "$lib/api/dashboardApi";
import type { OverviewCard, OverviewSubject } from "$lib/api/overviewApi";
import { filtersForIndex, groupedCards } from "$lib/utils/overview";

/** What holds a card's values, as the dashboard names it next to the card. */
const SUBJECT_LABELS: Record<OverviewSubject, string> = {
  record: "Per record",
  image: "Per image",
  object: "Per object",
};

/** The dashboard's way to the explorer from a bar: the filters keeping its records, and a sort. */
export type RecordsOpening = { filters: string[]; sort: string | null };

/** Every card of the overview as a card of a view, in the overview's order, bars per split or not. */
export function everyCard(cards: OverviewCard[], bySplit: Record<string, boolean>): ViewCard[] {
  return groupedCards(cards).flatMap((part) =>
    part.cards.map((card) => ({ card_id: card.id, by_split: bySplit[card.id] ?? false })),
  );
}

/** The overview's card a view's card shows; none when the dataset no longer has it. */
export function overviewCardOf(cards: OverviewCard[], card: ViewCard): OverviewCard | null {
  return cards.find((overviewCard) => overviewCard.id === card.card_id) ?? null;
}

/** "Per record", "Per image" or "Per object": what holds a card's values. */
export function subjectLabel(card: OverviewCard): string {
  return SUBJECT_LABELS[card.subject];
}

/**
 * How the explorer opens on the records of a card's bar, or of its value: none for a card whose
 * values are not the records' own. A histogram's records come sorted on its column.
 */
export function recordsOfBar(card: OverviewCard, index: number): RecordsOpening | null {
  const filters = filtersForIndex(card, index);
  if (filters === null) return null;
  return { filters, sort: card.kind === "histogram" ? card.filter_column : null };
}
