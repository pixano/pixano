/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { ApiError } from "$lib/api/apiClient";
import {
  createDashboardView,
  deleteDashboardView,
  listDashboardViews,
  replaceDashboardView,
  type DashboardView,
  type ViewCard,
  type ViewContent,
} from "$lib/api/dashboardApi";
import { getOverview, type DatasetOverview, type OverviewCard } from "$lib/api/overviewApi";
import { everyCard, overviewCardOf } from "$lib/dashboard/cards";

/** The tab of the view every dataset has: every card of its overview. */
export const EVERY_CARD = "every-card";

/**
 * A dataset's dashboard: its overview over the whole dataset, the views the library keeps for it,
 * and the one shown.
 *
 * The overview is read once, unfiltered and counted per split, so that each card can show its
 * splits or not without reading it again.
 *
 * The views are everyone's: a change is made from the version read, and one made meanwhile by
 * someone else is said rather than overwritten.
 */
export class DashboardState {
  readonly datasetId: string;
  overview = $state<DatasetOverview | null>(null);
  views = $state<DashboardView[]>([]);
  selected = $state<string>(EVERY_CARD);
  /** How the cards of the view of every card draw their bars: kept for this visit only. */
  everySplit = $state<Record<string, boolean>>({});
  loading = $state(false);
  /** What went wrong last, for the page to show; null when all is well. */
  error = $state<string | null>(null);

  constructor(datasetId: string) {
    this.datasetId = datasetId;
  }

  /** Read the dataset's whole overview and the views of its dashboard. */
  async load(): Promise<void> {
    this.loading = true;
    try {
      const [overview, views] = await Promise.all([
        getOverview(this.datasetId, { bySplit: true }),
        listDashboardViews(this.datasetId),
      ]);
      this.overview = overview;
      this.views = views;
      if (this.selected !== EVERY_CARD && !views.some((view) => view.id === this.selected)) {
        this.selected = EVERY_CARD;
      }
      this.error = null;
    } catch (cause) {
      this.error = describe(cause);
    } finally {
      this.loading = false;
    }
  }

  /** The overview's cards; none until it is read. */
  get overviewCards(): OverviewCard[] {
    return this.overview?.cards ?? [];
  }

  /** The view shown, unless it is the view of every card. */
  get selectedView(): DashboardView | null {
    return this.views.find((view) => view.id === this.selected) ?? null;
  }

  /** The cards of the view shown, in their order. */
  get cards(): ViewCard[] {
    return this.selectedView?.cards ?? everyCard(this.overviewCards, this.everySplit);
  }

  /** The overview's card a view's card shows; null when the dataset no longer has it. */
  overviewCardOf(card: ViewCard): OverviewCard | null {
    return overviewCardOf(this.overviewCards, card);
  }

  /** Draw a card's bars per split, or not: kept in its view, or for this visit in every card's. */
  async toggleSplit(card: ViewCard): Promise<void> {
    const view = this.selectedView;
    if (!view) {
      this.everySplit[card.card_id] = !card.by_split;
      return;
    }
    const cards = view.cards.map((other) =>
      other.card_id === card.card_id ? { ...other, by_split: !other.by_split } : other,
    );
    await this.save({ name: view.name, cards }, view);
  }

  /**
   * Add a view, or change one from the version read. A change someone made meanwhile is said, and
   * the views read again.
   *
   * @returns Whether the view was saved.
   */
  async save(content: ViewContent, editing: DashboardView | null): Promise<boolean> {
    try {
      const saved = editing
        ? await replaceDashboardView(this.datasetId, editing, content)
        : await createDashboardView(this.datasetId, content);
      this.views = editing
        ? this.views.map((view) => (view.id === saved.id ? saved : view))
        : [...this.views, saved];
      this.selected = saved.id;
      this.error = null;
      return true;
    } catch (cause) {
      const message = describe(cause);
      if (cause instanceof ApiError && cause.status === 409) await this.load();
      this.error = message;
      return false;
    }
  }

  /** Delete a view; the view of every card is shown when it was. */
  async remove(view: DashboardView): Promise<boolean> {
    try {
      await deleteDashboardView(this.datasetId, view.id);
      this.views = this.views.filter((other) => other.id !== view.id);
      if (this.selected === view.id) this.selected = EVERY_CARD;
      this.error = null;
      return true;
    } catch (cause) {
      this.error = describe(cause);
      return false;
    }
  }
}

/** A thrown value as a person reads it: the server's own words when it sent some. */
function describe(cause: unknown): string {
  if (cause instanceof ApiError) {
    try {
      const detail = (JSON.parse(cause.body) as { detail?: unknown }).detail;
      if (typeof detail === "string" && detail) return detail;
      if (Array.isArray(detail) && detail.length > 0) {
        const first = detail[0] as { msg?: unknown } | null;
        if (typeof first?.msg === "string") return first.msg;
      }
    } catch {
      // Not JSON: the error's own message follows.
    }
  }
  if (cause instanceof Error) return cause.message;
  return "Something went wrong.";
}
