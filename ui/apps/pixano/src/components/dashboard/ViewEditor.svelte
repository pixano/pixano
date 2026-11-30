<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { Dialog } from "bits-ui";
  import { ArrowDown, ArrowUp, X } from "phosphor-svelte";
  import { untrack } from "svelte";

  import type { DashboardView, ViewCard, ViewContent } from "$lib/api/dashboardApi";
  import type { OverviewCard } from "$lib/api/overviewApi";
  import { overviewCardOf, subjectLabel } from "$lib/dashboard/cards";
  import { groupedCards } from "$lib/utils/overview";

  /** As the server bounds a view's name and its cards. */
  const MAX_NAME_LENGTH = 80;
  const MAX_CARDS = 24;

  type Props = {
    /** The cards of the dataset's overview: what a view can show. */
    available: OverviewCard[];
    /** The view changed; null for a new one. */
    view: DashboardView | null;
    /** What went wrong saving, for the dialog to show. */
    error: string | null;
    onSave: (content: ViewContent) => Promise<boolean>;
    onClose: () => void;
  };
  let { available, view, error, onSave, onClose }: Props = $props();

  let open = $state(true);
  let name = $state(untrack(() => view?.name ?? ""));
  let cards = $state<ViewCard[]>(
    untrack(() => (view ? view.cards.map((card) => ({ ...card })) : [])),
  );
  let saving = $state(false);

  const parts = $derived(groupedCards(available));
  const canSave = $derived(
    name.trim().length > 0 && cards.length > 0 && cards.length <= MAX_CARDS && !saving,
  );

  function titleOf(card: OverviewCard): string {
    return `${card.label}${card.unit ? ` (${card.unit})` : ""}`;
  }

  function isChosen(cardId: string): boolean {
    return cards.some((chosen) => chosen.card_id === cardId);
  }

  function toggle(cardId: string) {
    cards = isChosen(cardId)
      ? cards.filter((chosen) => chosen.card_id !== cardId)
      : [...cards, { card_id: cardId, by_split: false }];
  }

  function move(index: number, by: number) {
    const next = [...cards];
    const [moved] = next.splice(index, 1);
    next.splice(index + by, 0, moved);
    cards = next;
  }

  async function save() {
    if (!canSave) return;
    saving = true;
    try {
      if (await onSave({ name: name.trim(), cards })) open = false;
    } finally {
      saving = false;
    }
  }
</script>

<Dialog.Root
  bind:open
  onOpenChangeComplete={(next) => {
    if (!next) onClose();
  }}
>
  <Dialog.Portal>
    <Dialog.Overlay class="fixed inset-0 z-50 bg-black/40 backdrop-blur-sm" />
    <Dialog.Content
      class="fixed left-1/2 top-1/2 z-50 flex max-h-[90vh] w-[38rem] max-w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-border/50 bg-card text-foreground shadow-2xl"
    >
      <div class="flex items-center justify-between border-b border-border px-4 py-3">
        <Dialog.Title class="text-base font-semibold">
          {view ? "Edit view" : "New view"}
        </Dialog.Title>
        <Dialog.Close
          aria-label="Close"
          class="flex h-7 w-7 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X weight="regular" size={16} />
        </Dialog.Close>
      </div>
      <Dialog.Description class="border-b border-border px-4 py-2 text-xs text-muted-foreground">
        A view shows the cards of the overview you choose, in the order you set, for everyone who
        opens this dataset's dashboard.
      </Dialog.Description>

      <div class="flex min-h-0 flex-1 flex-col gap-4 overflow-y-auto p-4">
        <label class="flex flex-col gap-1 text-sm" for="dashboard-view-name">
          <span class="font-medium">Name</span>
          <input
            id="dashboard-view-name"
            class="rounded border border-input bg-background px-2 py-1.5 text-sm"
            maxlength={MAX_NAME_LENGTH}
            placeholder="Sizes, Review progress…"
            bind:value={name}
          />
        </label>

        <section class="flex flex-col gap-2">
          <h4 class="text-sm font-medium">Cards, in their order</h4>
          {#if cards.length === 0}
            <p class="text-xs text-muted-foreground">Tick the cards to show, below.</p>
          {:else}
            <ol class="flex flex-col gap-1">
              {#each cards as card, index (card.card_id)}
                {@const shown = overviewCardOf(available, card)}
                <li
                  class="flex items-center gap-2 rounded-lg border border-border px-2 py-1.5 text-sm"
                >
                  <span class="w-5 text-xs tabular-nums text-muted-foreground">{index + 1}.</span>
                  <span class="min-w-0 flex-1 truncate">
                    {shown ? titleOf(shown) : `${card.card_id} (not in the overview)`}
                  </span>
                  <span class="shrink-0 text-xs text-muted-foreground">
                    {shown ? subjectLabel(shown) : ""}
                  </span>
                  <button
                    type="button"
                    aria-label="Move up"
                    disabled={index === 0}
                    class="rounded p-1 hover:bg-muted disabled:opacity-30"
                    onclick={() => move(index, -1)}
                  >
                    <ArrowUp size={14} />
                  </button>
                  <button
                    type="button"
                    aria-label="Move down"
                    disabled={index === cards.length - 1}
                    class="rounded p-1 hover:bg-muted disabled:opacity-30"
                    onclick={() => move(index, 1)}
                  >
                    <ArrowDown size={14} />
                  </button>
                  <button
                    type="button"
                    aria-label="Remove from the view"
                    class="rounded p-1 hover:bg-muted"
                    onclick={() => toggle(card.card_id)}
                  >
                    <X size={14} />
                  </button>
                </li>
              {/each}
            </ol>
          {/if}
        </section>

        {#each parts as part (part.group)}
          <section class="flex flex-col gap-1">
            <h4 class="text-sm font-medium">{part.title}</h4>
            <ul class="flex flex-col">
              {#each part.cards as card (card.id)}
                <li>
                  <label
                    class="flex cursor-pointer items-center gap-2 rounded px-1 py-1 text-sm hover:bg-muted/50"
                  >
                    <input
                      type="checkbox"
                      class="h-4 w-4"
                      checked={isChosen(card.id)}
                      onchange={() => toggle(card.id)}
                    />
                    <span class="min-w-0 flex-1 truncate">{titleOf(card)}</span>
                    <span class="shrink-0 text-xs text-muted-foreground">{subjectLabel(card)}</span>
                  </label>
                </li>
              {/each}
            </ul>
          </section>
        {:else}
          <p class="text-xs text-muted-foreground">The dataset's overview could not be read.</p>
        {/each}
      </div>

      <div class="flex flex-col gap-2 border-t border-border bg-card p-3">
        {#if error}
          <p role="alert" class="text-xs text-destructive">{error}</p>
        {/if}
        {#if cards.length > MAX_CARDS}
          <p class="text-xs text-muted-foreground">A view shows at most {MAX_CARDS} cards.</p>
        {/if}
        <div class="flex justify-end gap-2">
          <Dialog.Close class="rounded border border-input px-3 py-1.5 text-sm hover:bg-muted">
            Cancel
          </Dialog.Close>
          <button
            type="button"
            class="rounded bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50"
            disabled={!canSave}
            onclick={() => void save()}
          >
            {saving ? "Saving…" : "Save view"}
          </button>
        </div>
      </div>
    </Dialog.Content>
  </Dialog.Portal>
</Dialog.Root>
