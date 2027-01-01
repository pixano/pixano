<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { Images, MagnifyingGlass } from "phosphor-svelte";

  interface Props {
    /** Whether a filter / search / find-similar query is narrowing the result set. */
    hasActiveQuery: boolean;
    /** How many records the query keeps, or the dataset holds without one, whatever the page. */
    total: number;
    onClear: () => void;
    onFirstPage: () => void;
    /** Whether an import is filling the dataset. */
    filling?: boolean;
    /** Fill the dataset with existing images; none for a dataset that takes none this way. */
    onAddImages?: () => void;
  }

  let {
    hasActiveQuery,
    total,
    onClear,
    onFirstPage,
    filling = false,
    onAddImages,
  }: Props = $props();

  // No record on the page is not yet a dataset that holds none.
  const shown = $derived.by(() => {
    if (total > 0)
      return {
        title: "No records on this page",
        explanation: "The records end before this page.",
        action: { label: "Go to the first page", run: onFirstPage },
      };
    if (hasActiveQuery)
      return {
        title: "No matching records",
        explanation:
          "Nothing matches the current filters and search. Loosen or clear them to see records again.",
        action: { label: "Clear filters", run: onClear },
      };
    const title = "This dataset is empty";
    if (filling)
      return {
        title,
        explanation: "An import is filling it. Its records show here once the import ends.",
      };
    if (!onAddImages) return { title, explanation: "It has no records to display." };
    return {
      title,
      explanation: "Fill it to start annotating.",
      action: { label: "With existing images", run: onAddImages },
    };
  });
  const isEmpty = $derived(total === 0 && !hasActiveQuery);
</script>

<div class="flex-1 flex flex-col items-center justify-center gap-4 py-20 px-6 text-center">
  <div class="w-20 h-20 rounded-2xl bg-primary/5 flex items-center justify-center">
    {#if isEmpty}
      <Images weight="thin" size={44} class="text-primary/40" />
    {:else}
      <MagnifyingGlass weight="thin" size={44} class="text-primary/40" />
    {/if}
  </div>
  <div class="space-y-1.5">
    <h2 class="text-2xl font-bold text-foreground">{shown.title}</h2>
    <p class="text-sm text-muted-foreground max-w-md">{shown.explanation}</p>
  </div>
  {#if shown.action}
    <button
      type="button"
      onclick={shown.action.run}
      class="h-11 px-6 rounded-xl bg-primary text-primary-foreground text-sm font-bold uppercase tracking-widest shadow-sm hover:bg-primary/90 active:scale-95 transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
    >
      {shown.action.label}
    </button>
  {/if}
</div>
