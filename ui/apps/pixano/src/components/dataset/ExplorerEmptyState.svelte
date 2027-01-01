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
    onClear?: () => void;
    /** Whether an import is filling the dataset. */
    filling?: boolean;
    /** Fill the dataset with existing images; none for a dataset that takes none this way. */
    onAddImages?: () => void;
  }

  let { hasActiveQuery, onClear, filling = false, onAddImages }: Props = $props();

  const title = $derived(hasActiveQuery ? "No matching records" : "This dataset is empty");
  const explanation = $derived.by(() => {
    if (hasActiveQuery)
      return "Nothing matches the current filters and search. Loosen or clear them to see records again.";
    if (filling) return "An import is filling it. Its records show here once the import ends.";
    return onAddImages ? "Fill it to start annotating." : "It has no records to display.";
  });
</script>

<div class="flex-1 flex flex-col items-center justify-center gap-4 py-20 px-6 text-center">
  <div class="w-20 h-20 rounded-2xl bg-primary/5 flex items-center justify-center">
    {#if hasActiveQuery}
      <MagnifyingGlass weight="thin" size={44} class="text-primary/40" />
    {:else}
      <Images weight="thin" size={44} class="text-primary/40" />
    {/if}
  </div>
  <div class="space-y-1.5">
    <h2 class="text-2xl font-bold text-foreground">{title}</h2>
    <p class="text-sm text-muted-foreground max-w-md">{explanation}</p>
  </div>
  {#if hasActiveQuery && onClear}
    <button
      type="button"
      onclick={onClear}
      class="h-11 px-6 rounded-xl bg-primary text-primary-foreground text-sm font-bold uppercase tracking-widest shadow-sm hover:bg-primary/90 active:scale-95 transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
    >
      Clear filters
    </button>
  {:else if !hasActiveQuery && !filling && onAddImages}
    <button
      type="button"
      onclick={onAddImages}
      class="h-11 px-6 rounded-xl bg-primary text-primary-foreground text-sm font-bold uppercase tracking-widest shadow-sm hover:bg-primary/90 active:scale-95 transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-2"
    >
      With existing images
    </button>
  {/if}
</div>
