<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { ArrowLeft, PencilSimple, Plus, Trash } from "phosphor-svelte";
  import { onMount, untrack } from "svelte";

  import DashboardCard from "./DashboardCard.svelte";
  import DashboardSummary from "./DashboardSummary.svelte";
  import ViewEditor from "./ViewEditor.svelte";
  import type { ViewCard } from "$lib/api/dashboardApi";
  import { getDatasetStats } from "$lib/api/datasets";
  import { recordsOfBar } from "$lib/dashboard/cards";
  import { countsOf, splitsOf } from "$lib/dashboard/summary";
  import { DashboardState, EVERY_CARD } from "$lib/stores/dashboardStore.svelte";
  import type { SplitStatusCount } from "$lib/types/dataset";
  import { groupedCards } from "$lib/utils/overview";

  type Props = {
    datasetId: string;
    datasetName: string;
    numRecords: number;
    splitCounts: SplitStatusCount[];
    onBack: () => void;
    /** Open the explorer on the records these filters keep, sorted on a column when one is given. */
    onOpenRecords: (filters: string[], sort: string | null) => void;
  };
  let { datasetId, datasetName, numRecords, splitCounts, onBack, onOpenRecords }: Props = $props();

  // One state per dashboard: the page gives a new one for another dataset.
  const dashboard = untrack(() => new DashboardState(datasetId));
  let tableCounts = $state<Record<string, Record<string, number>> | null>(null);
  let editing = $state<"new" | "edit" | null>(null);
  let confirmingDelete = $state(false);

  onMount(() => {
    void dashboard.load();
    getDatasetStats(datasetId)
      .then((counts) => (tableCounts = counts))
      .catch(() => (tableCounts = null));
  });

  const cards = $derived(dashboard.cards);
  const overviewSplits = $derived(dashboard.overview?.splits ?? []);
  // The view of every card shows the overview's parts; a view shows its cards in its own order.
  const sections = $derived(
    dashboard.selectedView
      ? [{ group: "view", title: "", cards }]
      : groupedCards(dashboard.overviewCards).map((part) => ({
          group: part.group,
          title: part.title,
          cards: cards.filter((card) =>
            part.cards.some((overviewCard) => overviewCard.id === card.card_id),
          ),
        })),
  );

  const counts = $derived(countsOf(numRecords, tableCounts));
  const splits = $derived(splitsOf(splitCounts));
  const view = $derived(dashboard.selectedView);

  function select(id: string) {
    dashboard.selected = id;
    confirmingDelete = false;
  }

  /** The explorer on the records of a card's bar; none for a card whose bars filter nothing. */
  function barOpener(card: ViewCard): ((index: number) => void) | undefined {
    const shown = dashboard.overviewCardOf(card);
    if (!shown || shown.filter_column === null) return undefined;
    return (index) => {
      const opening = recordsOfBar(shown, index);
      if (opening) onOpenRecords(opening.filters, opening.sort);
    };
  }

  async function deleteView() {
    if (view && (await dashboard.remove(view))) confirmingDelete = false;
  }
</script>

<div class="h-full overflow-y-auto bg-background text-foreground">
  <div class="mx-auto flex max-w-7xl flex-col gap-5 px-6 py-6">
    <header class="flex flex-wrap items-center justify-between gap-3">
      <div class="flex min-w-0 items-center gap-3">
        <button
          type="button"
          onclick={onBack}
          class="inline-flex h-9 items-center gap-1.5 rounded-xl border border-border bg-background px-3 text-xs font-semibold text-muted-foreground shadow-sm hover:bg-accent hover:text-foreground"
        >
          <ArrowLeft size={14} />
          Explorer
        </button>
        <div class="min-w-0">
          <h1 class="truncate text-xl font-semibold">{datasetName}</h1>
          <p class="text-xs text-muted-foreground">Dashboard: the whole dataset</p>
        </div>
      </div>
    </header>

    <DashboardSummary {counts} {splits} />

    {#if dashboard.error && editing === null}
      <p role="alert" class="rounded-lg bg-destructive/10 px-3 py-2 text-xs text-destructive">
        {dashboard.error}
      </p>
    {/if}

    <div class="flex flex-wrap items-center gap-2 border-b border-border pb-2" role="tablist">
      <button
        type="button"
        role="tab"
        aria-selected={dashboard.selected === EVERY_CARD}
        class="rounded-lg px-3 py-1.5 text-sm {dashboard.selected === EVERY_CARD
          ? 'bg-muted font-semibold text-foreground'
          : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground'}"
        onclick={() => select(EVERY_CARD)}
      >
        All statistics
      </button>
      {#each dashboard.views as each (each.id)}
        <button
          type="button"
          role="tab"
          aria-selected={dashboard.selected === each.id}
          class="inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-sm {dashboard.selected ===
          each.id
            ? 'bg-muted font-semibold text-foreground'
            : 'text-muted-foreground hover:bg-muted/60 hover:text-foreground'}"
          onclick={() => select(each.id)}
        >
          {each.name}
          <span class="rounded-full bg-background px-1.5 text-[10px] tabular-nums">
            {each.cards.length}
          </span>
        </button>
      {/each}
      <button
        type="button"
        class="ml-1 inline-flex items-center gap-1 rounded-lg border border-dashed border-border px-2.5 py-1.5 text-xs text-muted-foreground hover:text-foreground"
        onclick={() => (editing = "new")}
      >
        <Plus size={13} />
        New view
      </button>

      {#if view}
        <div class="ml-auto flex items-center gap-2">
          {#if confirmingDelete}
            <span class="text-xs">Delete “{view.name}” for everyone?</span>
            <button
              type="button"
              class="rounded bg-destructive px-2.5 py-1 text-xs font-medium text-destructive-foreground"
              onclick={() => void deleteView()}
            >
              Delete
            </button>
            <button
              type="button"
              class="rounded border border-input px-2.5 py-1 text-xs hover:bg-muted"
              onclick={() => (confirmingDelete = false)}
            >
              Keep
            </button>
          {:else}
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded border border-input px-2.5 py-1 text-xs hover:bg-muted"
              onclick={() => (editing = "edit")}
            >
              <PencilSimple size={13} />
              Edit view
            </button>
            <button
              type="button"
              class="inline-flex items-center gap-1 rounded border border-input px-2.5 py-1 text-xs hover:bg-muted"
              onclick={() => (confirmingDelete = true)}
            >
              <Trash size={13} />
              Delete view
            </button>
          {/if}
        </div>
      {/if}
    </div>

    {#if dashboard.loading && dashboard.overview === null}
      <p class="text-sm text-muted-foreground">Loading…</p>
    {:else if cards.length === 0}
      <p
        class="rounded-xl border border-dashed border-border p-8 text-center text-sm text-muted-foreground"
      >
        Nothing to show: the dataset's overview could not be read, or this view has no card.
      </p>
    {:else}
      {#each sections as section (section.group)}
        <section class="flex flex-col gap-2">
          {#if section.title}
            <h2 class="text-label">{section.title}</h2>
          {/if}
          <div class="grid grid-cols-1 items-start gap-4 lg:grid-cols-2 2xl:grid-cols-3">
            {#each section.cards as card (card.card_id)}
              <DashboardCard
                {card}
                shown={dashboard.overviewCardOf(card)}
                splits={overviewSplits}
                onToggleSplit={() => void dashboard.toggleSplit(card)}
                onOpenBar={barOpener(card)}
              />
            {/each}
          </div>
        </section>
      {/each}
    {/if}
  </div>
</div>

{#if editing}
  <ViewEditor
    available={dashboard.overviewCards}
    view={editing === "edit" ? view : null}
    error={dashboard.error}
    onSave={(content) => dashboard.save(content, editing === "edit" ? view : null)}
    onClose={() => {
      editing = null;
      dashboard.error = null;
    }}
  />
{/if}
