<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import OverviewCard from "../overview/OverviewCard.svelte";
  import type { ViewCard } from "$lib/api/dashboardApi";
  import type { OverviewCard as Card } from "$lib/api/overviewApi";
  import { subjectLabel } from "$lib/dashboard/cards";

  type Props = {
    /** The card of the view. */
    card: ViewCard;
    /** The overview's card it shows; null when the dataset no longer has it. */
    shown: Card | null;
    /** The dataset's splits: the bars show them when the card asks for it. */
    splits: string[];
    onToggleSplit: () => void;
    /** A bar was clicked: its index. None where the bars filter nothing. */
    onOpenBar?: (index: number) => void;
  };
  let { card, shown, splits, onToggleSplit, onOpenBar }: Props = $props();

  const comparable = $derived(splits.length > 1);
</script>

<div class="flex min-w-0 flex-col gap-1">
  <div class="flex items-center justify-between gap-2 px-1 text-[11px] text-muted-foreground">
    <span>{shown ? subjectLabel(shown) : ""}</span>
    {#if shown && comparable}
      <label class="inline-flex cursor-pointer items-center gap-1.5">
        <input
          type="checkbox"
          class="accent-primary"
          checked={card.by_split}
          onchange={onToggleSplit}
        />
        By split
      </label>
    {/if}
  </div>
  {#if shown}
    <OverviewCard
      card={shown}
      splits={card.by_split && comparable ? splits : []}
      kept={[]}
      onBarClick={onOpenBar}
    />
  {:else}
    <article
      class="rounded-xl border border-dashed border-border p-6 text-center text-xs text-muted-foreground"
    >
      The dataset's overview no longer has this card; edit the view to remove it:
      <code>{card.card_id}</code>
    </article>
  {/if}
</div>
