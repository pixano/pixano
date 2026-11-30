/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { jobsStore } from "./jobsStore.svelte";
import { ApiError } from "$lib/api/apiClient";
import { isTerminal, type Job } from "$lib/api/jobsApi";
import {
  composeStatistic,
  getStatisticChoices,
  listApplicableStatistics,
  listComputedStatistics,
  STATISTICS_KIND,
  type ComputedStatistic,
  type DatasetStatisticChoices,
  type StatisticDefinition,
} from "$lib/api/statisticsApi";
import {
  statisticKey,
  statisticTitle,
  toComposeRequest,
  type StatisticDraft,
} from "$lib/statistics/composition";

/** The jobs computing statistics on a dataset, the latest first, as the jobs store lists them. */
export function statisticsJobsOf(jobs: Job[], datasetId: string): Job[] {
  return jobs.filter((job) => job.kind === STATISTICS_KIND && job.dataset === datasetId);
}

/**
 * The statistics of one dataset, as its Statistics dialog shows them: what it offers to compose
 * from, the library's statistics that apply to it, those it computed and when, and the ones a
 * person chose to compute.
 *
 * Composing adds a statistic to the library, for every dataset it applies to; computing submits
 * the statistics chosen to the `statistics` job, which the jobs store follows.
 */
export class StatisticsDialogState {
  readonly datasetId: string;
  /** What the dataset offers to compose from; null until read, or when it could not be. */
  choices = $state<DatasetStatisticChoices | null>(null);
  definitions = $state<StatisticDefinition[]>([]);
  computed = $state<ComputedStatistic[]>([]);
  /** The statistics chosen to compute, by `statisticKey`. */
  selected = $state<string[]>([]);
  loading = $state(false);
  composing = $state(false);
  submitting = $state(false);
  /** What went wrong last, for the dialog to show. Null when all is well. */
  error = $state<string | null>(null);
  /** What the last composition came to, when it is worth saying: null otherwise. */
  notice = $state<string | null>(null);

  /** The jobs seen running: the ending of one of them reads the computed statistics again. */
  #running = new Set<string>();
  /** The latest reading of the computed statistics asked: an earlier answer landing later is old. */
  #computedReading = 0;

  constructor(datasetId: string) {
    this.datasetId = datasetId;
  }

  /** Read what the dataset offers, the statistics that apply to it, and those it computed. */
  async load(): Promise<void> {
    this.loading = true;
    try {
      const [choices, definitions, computed] = await Promise.all([
        getStatisticChoices(this.datasetId),
        listApplicableStatistics(this.datasetId),
        listComputedStatistics(this.datasetId),
      ]);
      this.choices = choices;
      this.definitions = definitions;
      this.computed = computed;
      this.selected = this.selected.filter((key) =>
        definitions.some((definition) => statisticKey(definition) === key),
      );
      this.error = null;
    } catch (cause) {
      this.error = describe(cause);
    } finally {
      this.loading = false;
    }
  }

  /** The statistics chosen to compute, in the order the dialog lists them. */
  get selectedDefinitions(): StatisticDefinition[] {
    return this.definitions.filter((definition) =>
      this.selected.includes(statisticKey(definition)),
    );
  }

  /** The most statistics one job computes, as the statistics job declares it; null when unknown. */
  get maxPerJob(): number | null {
    const kind = jobsStore.kinds.find((candidate) => candidate.name === STATISTICS_KIND);
    return kind?.params_schema.properties?.statistics?.maxItems ?? null;
  }

  /** Why the statistics chosen cannot be computed at once; null when they can. */
  get tooMany(): string | null {
    const max = this.maxPerJob;
    return max !== null && this.selectedDefinitions.length > max
      ? `At most ${max} statistics are computed at once: untick some, and compute them next.`
      : null;
  }

  isSelected(definition: StatisticDefinition): boolean {
    return this.selected.includes(statisticKey(definition));
  }

  toggle(definition: StatisticDefinition): void {
    const key = statisticKey(definition);
    this.selected = this.selected.includes(key)
      ? this.selected.filter((selected) => selected !== key)
      : [...this.selected, key];
  }

  /**
   * Add the draft's statistic to the library, and choose it to compute. The library answers the
   * one it holds already when the same choices composed it: that one is chosen, and said so.
   *
   * @returns Whether it was added, or found.
   */
  async compose(draft: StatisticDraft): Promise<boolean> {
    if (this.composing) return false;
    this.composing = true;
    try {
      const known = new Set(this.definitions.map(statisticKey));
      const definition = await composeStatistic(toComposeRequest(draft));
      this.definitions = await listApplicableStatistics(this.datasetId);
      const key = statisticKey(definition);
      const listed = this.definitions.some((candidate) => statisticKey(candidate) === key);
      if (listed && !this.selected.includes(key)) this.selected = [...this.selected, key];
      this.notice = known.has(key)
        ? `The library holds this statistic already, as “${statisticTitle(definition)}”.`
        : null;
      this.error = null;
      return true;
    } catch (cause) {
      this.error = describe(cause);
      return false;
    } finally {
      this.composing = false;
    }
  }

  /**
   * Submit the statistics chosen to the job that computes them, as they were composed. Those
   * submitted are no longer chosen; one chosen meanwhile stays.
   *
   * @returns Whether the job was accepted. The jobs store says why when it was not.
   */
  async compute(): Promise<boolean> {
    const statistics = this.selectedDefinitions;
    if (statistics.length === 0 || this.submitting || this.tooMany !== null) return false;
    this.submitting = true;
    try {
      const accepted = await jobsStore.submit(STATISTICS_KIND, this.datasetId, { statistics });
      if (accepted) {
        const submitted = new Set(statistics.map(statisticKey));
        this.selected = this.selected.filter((key) => !submitted.has(key));
      }
      return accepted;
    } finally {
      this.submitting = false;
    }
  }

  /**
   * Follow the jobs computing statistics on the dataset: once one seen running ends, read again
   * what the dataset computed, so that the dates shown are the last ones. A job ended before the
   * dialog saw it running is no news.
   *
   * @returns Whether a job seen running has ended: what the explorer shows may have changed.
   */
  async followJobs(jobs: Job[]): Promise<boolean> {
    let ended = false;
    for (const job of jobs) {
      if (!isTerminal(job.state)) this.#running.add(job.id);
      else if (this.#running.delete(job.id)) ended = true;
    }
    if (!ended) return false;
    const reading = ++this.#computedReading;
    try {
      const computed = await listComputedStatistics(this.datasetId);
      if (reading === this.#computedReading) this.computed = computed;
    } catch (cause) {
      if (reading === this.#computedReading) this.error = describe(cause);
    }
    return true;
  }
}

/**
 * Turn a thrown value into something worth showing a user: the server's own words when it sent
 * some — the first, for a request it refused as invalid.
 */
function describe(cause: unknown): string {
  if (cause instanceof ApiError) {
    const detail = detailOf(cause.body);
    if (detail) return detail;
  }
  if (cause instanceof Error) return cause.message;
  return typeof cause === "string" ? cause : "Something went wrong.";
}

/** The `detail` a FastAPI error body carries: a sentence, or the first of a list of refusals. */
function detailOf(body: string): string | null {
  let parsed: unknown;
  try {
    parsed = JSON.parse(body);
  } catch {
    return null;
  }
  const detail = (parsed as { detail?: unknown } | null)?.detail;
  if (typeof detail === "string" && detail) return detail;
  if (Array.isArray(detail) && detail.length > 0) {
    const first = detail[0] as { msg?: unknown } | null;
    if (typeof first?.msg === "string") return first.msg;
  }
  return null;
}
