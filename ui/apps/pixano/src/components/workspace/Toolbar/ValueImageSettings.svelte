<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { Slider as SliderPrimitive } from "bits-ui";

  import { RangeEndFields } from "./RangeEndFields.svelte";
  import {
    setValuePalette,
    setValueRange,
    useAutomaticRange,
    useDefaultDisplayRange,
    useWholeExtent,
    type ValueViewDisplay,
  } from "$lib/stores/valueImageStores.svelte";
  import { sameRange } from "$lib/valueImages/exactNumbers";
  import { PALETTE_LABELS, PALETTE_NAMES, paletteCssColors } from "$lib/valueImages/palettes";
  import {
    endSuffixOf,
    RANGE_SOURCE_LABELS,
    scaleEndsOf,
    viewCaptionOf,
  } from "$lib/valueImages/valueDisplayLabels";
  import { PALETTE_SWATCH_STOPS, SCALE_GRADIENT_STOPS } from "$lib/valueImages/valueImageConstants";
  import {
    rangeFromSlider,
    sliderPositionsOf,
    sliderScaleOf,
    type RangeEnd,
  } from "$lib/valueImages/valueRangeControls";
  import { wholeExtent } from "$lib/valueImages/valueRanges";

  // The range and the palette of one view of value images (UI-94 to UI-100): the logic lives in
  // $lib/valueImages, the state in the value image store.

  interface Props {
    display: ValueViewDisplay;
  }

  let { display }: Props = $props();

  const ENDS: readonly RangeEnd[] = ["min", "max"];
  const END_LABELS: Readonly<Record<RangeEnd, string>> = { min: "Minimum", max: "Maximum" };

  const shown = $derived(display.shown);
  // The image of a file of another type shows on its own automatic range (UI-108).
  const editable = $derived(!shown.otherType);
  const scale = $derived(sliderScaleOf(display.span, shown.image.dtype));
  // Assigned back when the slider offers a range that is not taken, or the same range, so that its
  // thumbs return.
  let positions = $derived(sliderPositionsOf(scale, display.range));
  const ends = new RangeEndFields(() => display);

  const automatic = $derived(shown.statistics.automaticRange);
  const extent = $derived(wholeExtent(shown.statistics));
  const declaredDefault = $derived(shown.applicable?.defaultDisplayRange ?? null);
  const scaleEnds = $derived(scaleEndsOf(shown, display.range));
  const gradient = $derived(
    `linear-gradient(90deg, ${paletteCssColors(display.palette, SCALE_GRADIENT_STOPS).join(", ")})`,
  );

  function slide(next: number[]): void {
    const range = rangeFromSlider(scale, display.range, next);
    if (range === null || range === display.range) {
      // A minimum that would not be below the maximum is not taken (UI-95), and a thumb that
      // changes no end returns to its place.
      positions = sliderPositionsOf(scale, display.range);
      return;
    }
    ends.clear();
    setValueRange(display.view, range);
  }

  const inputClass =
    "h-8 w-full rounded-lg border border-input bg-background px-2 text-xs tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:opacity-60 aria-[invalid=true]:border-destructive";
  const thumbClass =
    "block h-3.5 w-3.5 rounded-full border-2 border-primary bg-background transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring data-[disabled]:opacity-60";
  const sliderRootClass = "relative flex w-full touch-none select-none items-center";
  const trackClass = "relative h-1.5 w-full grow overflow-hidden rounded-full bg-secondary";
  const rangeClass = "absolute h-full bg-primary";
  const chipClass =
    "rounded-md border border-border/50 px-2 py-1 text-[11px] transition-colors hover:bg-muted/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring aria-pressed:border-primary aria-pressed:bg-primary/10";
</script>

<section
  class="space-y-2.5 border-t border-border/50 pt-3"
  aria-label={`Range and palette of ${display.view}`}
>
  <div class="flex items-baseline justify-between gap-2">
    <h4 class="text-label truncate text-left" title={display.view}>{display.view}</h4>
    <span class="shrink-0 text-[11px] text-muted-foreground">{viewCaptionOf(shown)}</span>
  </div>

  {#each shown.notices as notice (notice)}
    <p class="text-[11px] leading-snug text-destructive">{notice}</p>
  {/each}

  <div class="space-y-1.5">
    <div class="flex items-start gap-2">
      {#each ENDS as end (end)}
        {@const suffix = endSuffixOf(shown, display.range[end])}
        <label class="flex min-w-0 flex-1 flex-col gap-0.5">
          <span class="text-[11px] text-muted-foreground">{END_LABELS[end]}</span>
          <input
            type="text"
            inputmode="decimal"
            autocomplete="off"
            spellcheck="false"
            class={inputClass}
            value={ends.textOf(end)}
            disabled={!editable}
            aria-invalid={ends.errors[end] !== undefined}
            oninput={(event) => ends.type(end, event.currentTarget.value)}
            onkeydown={(event) => {
              if (event.key === "Enter") ends.commit(end);
            }}
            onblur={() => ends.commit(end)}
          />
          {#if suffix}
            <span class="truncate text-[11px] tabular-nums text-muted-foreground" title={suffix}>
              {suffix}
            </span>
          {/if}
        </label>
      {/each}
    </div>
    {#each ENDS as end (end)}
      {#if ends.errors[end]}
        <p role="alert" class="text-[11px] text-destructive">
          {END_LABELS[end]}: {ends.errors[end]}
        </p>
      {/if}
    {/each}
    <SliderPrimitive.Root
      type="multiple"
      min={0}
      max={scale.steps}
      step={1}
      autoSort={false}
      value={positions}
      onValueChange={slide}
      disabled={!editable}
      class={sliderRootClass}
    >
      <span class={trackClass}>
        <SliderPrimitive.Range class={rangeClass} />
      </span>
      <SliderPrimitive.Thumb index={0} class={thumbClass} aria-label={END_LABELS.min} />
      <SliderPrimitive.Thumb index={1} class={thumbClass} aria-label={END_LABELS.max} />
    </SliderPrimitive.Root>
    <p class="text-[11px] text-muted-foreground">{RANGE_SOURCE_LABELS[display.source]}</p>
  </div>

  {#if editable}
    <div class="flex flex-wrap gap-1" role="group" aria-label={`Ranges of ${display.view}`}>
      {#if declaredDefault}
        <button
          type="button"
          class={chipClass}
          aria-pressed={display.source === "default"}
          onclick={() => ends.useRange(useDefaultDisplayRange)}
        >
          Default display range
        </button>
      {/if}
      <button
        type="button"
        class={chipClass}
        aria-pressed={sameRange(display.range, automatic)}
        onclick={() => ends.useRange(useAutomaticRange)}
      >
        Automatic range
      </button>
      <button
        type="button"
        class={chipClass}
        aria-pressed={sameRange(display.range, extent)}
        onclick={() => ends.useRange(useWholeExtent)}
      >
        Whole extent
      </button>
    </div>
  {/if}

  <div class="grid grid-cols-4 gap-1" role="group" aria-label={`Palette of ${display.view}`}>
    {#each PALETTE_NAMES as name (name)}
      <button
        type="button"
        class={`${chipClass} flex flex-col items-stretch gap-1`}
        aria-pressed={display.palette === name}
        onclick={() => setValuePalette(display.view, name)}
      >
        <span
          class="h-1.5 rounded-full"
          style={`background: linear-gradient(90deg, ${paletteCssColors(name, PALETTE_SWATCH_STOPS).join(", ")})`}
          aria-hidden="true"
        ></span>
        {PALETTE_LABELS[name]}
      </button>
    {/each}
  </div>

  <div class="space-y-1">
    <div
      class="h-2.5 rounded-full ring-1 ring-foreground/30"
      style={`background: ${gradient}`}
      role="img"
      aria-label={`${PALETTE_LABELS[display.palette]}, from ${scaleEnds.min} to ${scaleEnds.max}`}
    ></div>
    <div class="flex justify-between gap-2 text-[11px] tabular-nums">
      <span class="truncate" title={scaleEnds.min}>{scaleEnds.min}</span>
      <span class="truncate text-right" title={scaleEnds.max}>{scaleEnds.max}</span>
    </div>
  </div>
</section>
