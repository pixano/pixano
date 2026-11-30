<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { untrack } from "svelte";

  import {
    MAX_ATTRIBUTE_VALUE_LENGTH,
    MAX_DESCRIPTION_LENGTH,
    MAX_LABEL_LENGTH,
    type DatasetStatisticChoices,
  } from "$lib/api/statisticsApi";
  import {
    AGGREGATION_LABELS,
    elementsAt,
    emptyDraft,
    LEVEL_LABELS,
    levelsOf,
    MEASURE_LABELS,
    missingChoice,
    needsAggregation,
    normalizeDraft,
    ORIGIN_LABELS,
    originApplies,
    reviewStatusApplies,
    reviewStatusLabel,
    type StatisticDraft,
  } from "$lib/statistics/composition";

  type Props = {
    /** What the dataset offers to compose from. */
    choices: DatasetStatisticChoices;
    /** A statistic being added: the button waits. */
    composing: boolean;
    /** Add the statistic to the library; whether it was. */
    onCompose: (draft: StatisticDraft) => Promise<boolean>;
    onCancel: () => void;
  };

  let { choices, composing, onCompose, onCancel }: Props = $props();

  let draft = $state<StatisticDraft | null>(untrack(() => emptyDraft(choices)));

  const levels = $derived(levelsOf(choices));
  const elements = $derived(draft ? elementsAt(choices, draft.level) : []);
  const measures = $derived(
    elements.find((element) => element.element === draft?.element)?.measures ?? [],
  );
  const attribute = $derived(
    choices.attributes.find((candidate) => candidate.field === draft?.attributeField) ?? null,
  );
  const missing = $derived(draft ? missingChoice(draft) : null);

  /** One choice changed: the others follow what it allows. */
  function change(update: Partial<StatisticDraft>) {
    if (draft) draft = normalizeDraft(choices, { ...draft, ...update });
  }

  async function handleSubmit(event: SubmitEvent) {
    event.preventDefault();
    if (!draft || missing !== null) return;
    if (await onCompose(draft)) draft = emptyDraft(choices);
  }
</script>

{#if draft === null}
  <div class="flex flex-col items-start gap-2 p-3">
    <p class="text-xs text-muted-foreground">
      This dataset holds nothing a statistic can measure: no objects and no annotations.
    </p>
    <button
      type="button"
      class="rounded border border-input px-3 py-1.5 text-sm hover:bg-muted"
      onclick={onCancel}
    >
      Close
    </button>
  </div>
{:else}
  <form class="flex flex-col gap-3 p-3" onsubmit={handleSubmit}>
    <div class="grid grid-cols-2 gap-3">
      <label class="flex flex-col gap-1 text-sm">
        <span class="font-medium">Level</span>
        <select
          class="rounded border border-input bg-background px-2 py-1"
          value={draft.level}
          onchange={(event) =>
            change({ level: event.currentTarget.value as StatisticDraft["level"] })}
        >
          {#each levels as level (level)}
            <option value={level}>{LEVEL_LABELS[level]}</option>
          {/each}
        </select>
      </label>

      <label class="flex flex-col gap-1 text-sm">
        <span class="font-medium">What</span>
        <select
          class="rounded border border-input bg-background px-2 py-1"
          value={draft.element}
          onchange={(event) => change({ element: event.currentTarget.value })}
        >
          {#each elements as element (element.element)}
            <option value={element.element}>{element.name}</option>
          {/each}
        </select>
      </label>

      <label class="flex flex-col gap-1 text-sm">
        <span class="font-medium">Measure</span>
        <select
          class="rounded border border-input bg-background px-2 py-1"
          value={draft.measure}
          onchange={(event) =>
            change({ measure: event.currentTarget.value as StatisticDraft["measure"] })}
        >
          {#each measures as measure (measure)}
            <option value={measure}>{MEASURE_LABELS[measure]}</option>
          {/each}
        </select>
      </label>

      {#if needsAggregation(draft)}
        <label class="flex flex-col gap-1 text-sm">
          <span class="font-medium">Aggregation</span>
          <select
            class="rounded border border-input bg-background px-2 py-1"
            value={draft.aggregation}
            onchange={(event) =>
              change({ aggregation: event.currentTarget.value as StatisticDraft["aggregation"] })}
          >
            {#each Object.entries(AGGREGATION_LABELS) as [aggregation, label] (aggregation)}
              <option value={aggregation}>{label}</option>
            {/each}
          </select>
        </label>
      {/if}
    </div>

    <fieldset class="flex flex-col gap-2 rounded border border-border p-2 text-sm">
      <legend class="px-1 text-xs font-medium text-muted-foreground">Keep only (optional)</legend>

      {#if choices.attributes.length > 0}
        <div class="grid grid-cols-2 gap-3">
          <label class="flex flex-col gap-1">
            <span class="font-medium">Objects whose</span>
            <select
              class="rounded border border-input bg-background px-2 py-1"
              value={draft.attributeField}
              onchange={(event) =>
                change({ attributeField: event.currentTarget.value, attributeValue: "" })}
            >
              <option value="">Any attribute</option>
              {#each choices.attributes as candidate (candidate.field)}
                <option value={candidate.field}>{candidate.field}</option>
              {/each}
            </select>
          </label>

          {#if attribute}
            <label class="flex flex-col gap-1">
              <span class="font-medium">Is</span>
              {#if attribute.values_complete && attribute.values.length > 0}
                <select
                  class="rounded border border-input bg-background px-2 py-1"
                  value={draft.attributeValue}
                  onchange={(event) => change({ attributeValue: event.currentTarget.value })}
                >
                  <option value="" disabled>Choose a value</option>
                  {#each attribute.values as value (value)}
                    <option {value}>{value}</option>
                  {/each}
                </select>
              {:else}
                <!--
                  Typed, offered from the values listed: a field of more values than are listed
                  can still be filtered on one left out.
                -->
                <input
                  type="text"
                  list="statistic-attribute-values"
                  maxlength={MAX_ATTRIBUTE_VALUE_LENGTH}
                  class="rounded border border-input bg-background px-2 py-1"
                  value={draft.attributeValue}
                  oninput={(event) => change({ attributeValue: event.currentTarget.value })}
                />
                <datalist id="statistic-attribute-values">
                  {#each attribute.values as value (value)}
                    <option {value}></option>
                  {/each}
                </datalist>
              {/if}
            </label>
          {/if}
        </div>
      {/if}

      {#if originApplies(draft)}
        <div class="grid grid-cols-2 gap-3">
          <label class="flex flex-col gap-1">
            <span class="font-medium">Annotations</span>
            <select
              class="rounded border border-input bg-background px-2 py-1"
              value={draft.origin}
              onchange={(event) =>
                change({ origin: event.currentTarget.value as StatisticDraft["origin"] })}
            >
              <option value="">Whoever made them</option>
              {#each choices.origins as origin (origin)}
                <option value={origin}>{ORIGIN_LABELS[origin]}</option>
              {/each}
            </select>
          </label>

          {#if reviewStatusApplies(choices, draft)}
            <label class="flex flex-col gap-1">
              <span class="font-medium">Review</span>
              <select
                class="rounded border border-input bg-background px-2 py-1"
                value={draft.reviewStatus}
                onchange={(event) => change({ reviewStatus: event.currentTarget.value })}
              >
                <option value="">Any</option>
                {#each choices.review_statuses as status (status)}
                  <option value={status}>{reviewStatusLabel(status)}</option>
                {/each}
              </select>
            </label>
          {/if}
        </div>
      {/if}
    </fieldset>

    <label class="flex flex-col gap-1 text-sm">
      <span class="font-medium">Name (optional)</span>
      <input
        type="text"
        maxlength={MAX_LABEL_LENGTH}
        class="rounded border border-input bg-background px-2 py-1"
        placeholder="Made from the choices"
        value={draft.label}
        oninput={(event) => change({ label: event.currentTarget.value })}
      />
    </label>

    <label class="flex flex-col gap-1 text-sm">
      <span class="font-medium">Description (optional)</span>
      <textarea
        maxlength={MAX_DESCRIPTION_LENGTH}
        class="rounded border border-input bg-background px-2 py-1"
        rows="2"
        value={draft.description}
        oninput={(event) => change({ description: event.currentTarget.value })}
      ></textarea>
    </label>

    {#if missing}
      <p id="statistic-missing-choice" class="text-xs text-muted-foreground">{missing}</p>
    {/if}
    <div class="flex justify-end gap-2">
      <button
        type="button"
        class="rounded border border-input px-3 py-1.5 text-sm hover:bg-muted"
        onclick={onCancel}
      >
        Cancel
      </button>
      <button
        type="submit"
        class="rounded bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50"
        disabled={missing !== null || composing}
        aria-describedby={missing ? "statistic-missing-choice" : undefined}
      >
        {composing ? "Adding…" : "Add to the library"}
      </button>
    </div>
  </form>
{/if}
