<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { WarningCircle } from "phosphor-svelte";

  import { valueImageNotices } from "$lib/stores/valueImageStores.svelte";

  // What the app says of the images of the record shown: a file that it cannot show (UI-103),
  // one of another type or another size than the dataset says (UI-108), pixel values that cannot
  // be read. Laid over the canvas, it lets the pointer through to the images.
  const notices = $derived(valueImageNotices.value);
</script>

{#if notices.length > 0}
  <ul
    class="pointer-events-none absolute right-3 top-3 z-20 flex max-w-[min(26rem,calc(100%-1.5rem))] flex-col gap-1.5"
    aria-label="About the images of this record"
  >
    {#each notices as notice, index (`${notice.view}:${index}`)}
      <li
        class="flex items-start gap-2 rounded-xl border border-border/40 bg-card/90 px-3 py-2 text-xs text-foreground shadow-[0_4px_24px_rgba(0,0,0,0.08)] backdrop-blur-sm"
        role="status"
      >
        <WarningCircle weight="regular" class="mt-px h-4 w-4 shrink-0 text-destructive" />
        <span class="min-w-0 break-words">
          <span class="font-semibold">{notice.view}</span>
          <span class="text-muted-foreground">·</span>
          {notice.text}
        </span>
      </li>
    {/each}
  </ul>
{/if}
