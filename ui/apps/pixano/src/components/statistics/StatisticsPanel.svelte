<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import { onDestroy, onMount, untrack } from "svelte";

  import JobOutcome from "../jobs/JobOutcome.svelte";
  import JobProgress from "../jobs/JobProgress.svelte";
  import JobsUnavailable from "../jobs/JobsUnavailable.svelte";
  import ComposeStatisticForm from "./ComposeStatisticForm.svelte";
  import { STATISTICS_KIND } from "$lib/api/statisticsApi";
  import {
    lastComputedAt,
    LEVEL_LABELS,
    levelsOf,
    statisticKey,
    statisticTitle,
  } from "$lib/statistics/composition";
  import {
    canCancel,
    failureOf,
    isTerminal,
    jobsStore,
    outcomeOf,
    stateLabelOf,
  } from "$lib/stores/jobsStore.svelte";
  import { StatisticsDialogState, statisticsJobsOf } from "$lib/stores/statisticsStore.svelte";

  type Props = {
    /** The dataset the explorer shows. */
    datasetId: string;
    /** Whether a statistic is being composed: the form is open. */
    composing?: boolean;
    /** A statistics job seen running ended: what the explorer shows may have changed. */
    onComputed: () => void;
  };
  let { datasetId, composing = $bindable(false), onComputed }: Props = $props();

  // One state per dialog: the explorer gives the dialog a new one for another dataset.
  const statistics = untrack(() => new StatisticsDialogState(datasetId));

  onMount(() => {
    void statistics.load();
    // The jobs computing statistics are followed as the Jobs panel follows them.
    void jobsStore.start();
  });
  onDestroy(() => jobsStore.stop());

  const jobs = $derived(statisticsJobsOf(jobsStore.jobs, datasetId));
  const running = $derived(jobs.filter((job) => !isTerminal(job.state)));
  const lastEnded = $derived(jobs.find((job) => isTerminal(job.state)) ?? null);
  $effect(() => {
    const followed = jobs;
    void statistics.followJobs(followed).then((ended) => {
      if (ended) onComputed();
    });
  });

  const choices = $derived(statistics.choices);
  const canCompose = $derived(choices !== null && levelsOf(choices).length > 0);
  const chosen = $derived(statistics.selectedDefinitions.length);
  const computeBlocker = $derived(
    !jobsStore.kinds.some((kind) => kind.name === STATISTICS_KIND)
      ? "No worker computes statistics here: start pixano-worker to compute the ones chosen."
      : statistics.tooMany,
  );

  /** When the dataset last computed a statistic, as a person reads a date. */
  function computedOn(iso: string | null): string {
    return iso ? `Computed ${new Date(iso).toLocaleString()}` : "Never computed";
  }
</script>

<div class="flex h-full min-h-0 flex-col overflow-hidden">
  {#if statistics.error || jobsStore.error}
    <p role="alert" class="border-b border-border bg-destructive/10 p-3 text-xs text-destructive">
      {statistics.error ?? jobsStore.error}
    </p>
  {/if}
  {#if statistics.notice}
    <p role="status" class="border-b border-border bg-muted p-3 text-xs text-muted-foreground">
      {statistics.notice}
    </p>
  {/if}

  <div class="min-h-0 flex-1 overflow-y-auto">
    {#each running as job (job.id)}
      <!-- First, where Compute's answer shows. -->
      <div class="flex flex-col gap-2 border-b border-border p-3">
        <div class="flex items-baseline justify-between gap-2">
          <span class="truncate text-sm font-medium">Computing statistics</span>
          <span class="shrink-0 text-xs text-muted-foreground">{stateLabelOf(job)}</span>
        </div>
        <JobProgress {job} />
        {#if canCancel(job)}
          <button
            type="button"
            class="self-start rounded border border-input px-2 py-1 text-xs hover:bg-muted"
            onclick={() => jobsStore.cancel(job.id)}
          >
            Cancel
          </button>
        {/if}
      </div>
    {/each}
    {#if running.length === 0 && lastEnded}
      <div class="flex flex-col gap-1 border-b border-border p-3">
        <div class="flex items-baseline justify-between gap-2">
          <span class="truncate text-sm font-medium">Last computation</span>
          <span class="shrink-0 text-xs text-muted-foreground">{stateLabelOf(lastEnded)}</span>
        </div>
        <JobOutcome
          summary={outcomeOf(lastEnded)}
          failure={failureOf(lastEnded)}
          quarantined={lastEnded.quarantined}
          items={jobsStore.quarantines[lastEnded.id]}
          onShowQuarantine={() => jobsStore.loadQuarantine(lastEnded.id)}
        />
      </div>
    {/if}

    {#if choices === null}
      {#if statistics.loading}
        <p class="p-3 text-xs text-muted-foreground">Loading…</p>
      {:else}
        <div class="flex flex-col items-start gap-2 p-3">
          <p class="text-xs text-muted-foreground">The dataset's statistics could not be read.</p>
          <button
            type="button"
            class="rounded border border-input px-3 py-1.5 text-sm hover:bg-muted"
            onclick={() => void statistics.load()}
          >
            Try again
          </button>
        </div>
      {/if}
    {:else}
      {#if statistics.definitions.length === 0}
        <p class="p-3 text-xs text-muted-foreground">
          No statistic of the library applies to this dataset yet. Add one: it is kept for every
          dataset of the library it applies to.
        </p>
      {:else}
        <ul class="flex flex-col">
          {#each statistics.definitions as definition (statisticKey(definition))}
            <li class="border-b border-border">
              <label class="flex cursor-pointer items-start gap-2 p-3 hover:bg-muted/50">
                <input
                  type="checkbox"
                  class="mt-0.5 h-4 w-4"
                  checked={statistics.isSelected(definition)}
                  onchange={() => statistics.toggle(definition)}
                />
                <span class="flex min-w-0 flex-col gap-0.5">
                  <span class="text-sm font-medium">{statisticTitle(definition)}</span>
                  <span class="text-xs text-muted-foreground">
                    {LEVEL_LABELS[definition.level]} · {computedOn(
                      lastComputedAt(statistics.computed, definition),
                    )}
                  </span>
                  {#if definition.description}
                    <span class="text-xs text-muted-foreground">{definition.description}</span>
                  {/if}
                </span>
              </label>
            </li>
          {/each}
        </ul>
      {/if}

      {#if !canCompose}
        <p class="p-3 text-xs text-muted-foreground">
          This dataset holds nothing a statistic can measure: no objects and no annotations.
        </p>
      {:else if composing}
        <div class="border-b border-border">
          <ComposeStatisticForm
            {choices}
            composing={statistics.composing}
            onCompose={async (draft) => {
              const added = await statistics.compose(draft);
              if (added) composing = false;
              return added;
            }}
            onCancel={() => (composing = false)}
          />
        </div>
      {:else}
        <div class="p-3">
          <button
            type="button"
            class="rounded border border-input px-3 py-1.5 text-sm hover:bg-muted"
            onclick={() => (composing = true)}
          >
            New statistic
          </button>
        </div>
      {/if}
    {/if}
  </div>

  <!-- Pinned to the bottom: what Compute runs, and whether it can, stay in sight. -->
  <div class="flex flex-col gap-2 border-t border-border bg-card p-3">
    {#if jobsStore.unavailable !== null}
      <JobsUnavailable
        reason={jobsStore.unavailable}
        checking={jobsStore.loading}
        onCheckAgain={() => void jobsStore.start()}
      />
    {:else if !jobsStore.loading && computeBlocker}
      <p id="statistics-compute-blocker" class="text-xs text-muted-foreground">{computeBlocker}</p>
    {/if}
    {#if !jobsStore.live && !jobsStore.loading && jobsStore.unavailable === null}
      <p class="text-xs text-muted-foreground">Reconnecting to the event stream…</p>
    {/if}
    <button
      type="button"
      class="rounded bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-50"
      disabled={chosen === 0 || statistics.submitting || computeBlocker !== null}
      aria-describedby={computeBlocker ? "statistics-compute-blocker" : undefined}
      onclick={() => void statistics.compute()}
    >
      {#if statistics.submitting}
        Starting…
      {:else if chosen === 0}
        Choose the statistics to compute
      {:else}
        Compute {chosen === 1 ? "1 statistic" : `${chosen} statistics`}
      {/if}
    </button>
  </div>
</div>
