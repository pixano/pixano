<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import type { SummaryItem } from "$lib/dashboard/summary";

  type Props = {
    /** The dataset's records, media, objects and annotations. */
    counts: SummaryItem[];
    /** Its records per split. */
    splits: SummaryItem[];
  };
  let { counts, splits }: Props = $props();
</script>

<section
  aria-label="The whole dataset"
  class="flex flex-wrap items-end gap-x-8 gap-y-3 rounded-xl border border-border bg-card px-5 py-4 shadow-sm"
>
  {#each counts as item (item.label)}
    <div class="flex flex-col">
      <span class="text-2xl font-semibold tabular-nums">{item.value.toLocaleString()}</span>
      <span class="text-xs text-muted-foreground">{item.label}</span>
    </div>
  {/each}
  {#if splits.length > 0}
    <div class="ml-auto flex flex-col items-end">
      <span class="text-sm tabular-nums">
        {splits.map((split) => `${split.label} ${split.value.toLocaleString()}`).join(" · ")}
      </span>
      <span class="text-xs text-muted-foreground">Records per split</span>
    </div>
  {/if}
</section>
