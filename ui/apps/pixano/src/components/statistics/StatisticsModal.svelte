<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { Dialog } from "bits-ui";
  import { X } from "phosphor-svelte";

  import StatisticsPanel from "./StatisticsPanel.svelte";

  type Props = {
    /** The dataset the explorer shows: the statistics composed and computed are its. */
    datasetId: string;
    /** A statistics job ended: the explorer's columns are to be read again. */
    onComputed: () => void;
    onClose: () => void;
  };
  let { datasetId, onComputed, onClose }: Props = $props();

  // Closed by the dialog first, which gives the focus back to what opened it, then by the explorer.
  let open = $state(true);
  // A statistic being composed takes Escape for itself: the form closes, then the dialog.
  let composing = $state(false);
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
      class="fixed left-1/2 top-1/2 z-50 flex h-[90vh] w-[34rem] max-w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 flex-col overflow-hidden rounded-2xl border border-border/50 bg-card text-foreground shadow-2xl"
      onEscapeKeydown={(event) => {
        if (composing) {
          event.preventDefault();
          composing = false;
        }
      }}
    >
      <div class="flex items-center justify-between border-b border-border px-4 py-3">
        <Dialog.Title class="text-base font-semibold">Statistics</Dialog.Title>
        <Dialog.Close
          aria-label="Close"
          class="flex h-7 w-7 items-center justify-center rounded-lg text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          <X weight="regular" size={16} />
        </Dialog.Close>
      </div>
      <Dialog.Description class="border-b border-border px-4 py-2 text-xs text-muted-foreground">
        Choose the statistics to compute on this dataset, or compose a new one. Once a job has
        computed it, each statistic per record is a column of the explorer's table, to sort and
        filter the records on.
      </Dialog.Description>
      <div class="min-h-0 flex-1">
        <StatisticsPanel {datasetId} bind:composing {onComputed} />
      </div>
    </Dialog.Content>
  </Dialog.Portal>
</Dialog.Root>
