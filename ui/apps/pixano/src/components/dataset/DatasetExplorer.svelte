<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  // Imports
  import { onMount } from "svelte";

  import ConnectToServerModal from "../inference/ConnectToServerModal.svelte";
  import JobsModal from "../jobs/JobsModal.svelte";
  import ImportWizard from "../library/import-wizard/ImportWizard.svelte";
  import { isFilling, type FillTarget } from "../library/import-wizard/wizardUtils";
  import DatasetOverview from "../overview/DatasetOverview.svelte";
  import DatasetPagination from "./DatasetPagination.svelte";
  import ExplorerEmptyState from "./ExplorerEmptyState.svelte";
  import GridSkeleton from "./GridSkeleton.svelte";
  import RecordFilterBar from "./RecordFilterBar.svelte";
  import RecordGrid from "./RecordGrid.svelte";
  import { Table } from "./table";
  import TableSkeleton from "./TableSkeleton.svelte";
  import { invalidate, invalidateAll } from "$app/navigation";
  import { navigating } from "$app/state";
  import {
    computeEmbeddings,
    getImportStatisticsOffer,
    getIoJob,
    getNextRecordToReview,
    listInferenceModels,
    setDefaultEmbeddingSpace,
  } from "$lib/api";
  import { ApiError, serverDetail } from "$lib/api/apiClient";
  import type { DatasetOverview as Overview, OverviewCard } from "$lib/api/overviewApi";
  import type { FilterSchemaResponse, IoJobResponse, NextRecordToReview } from "$lib/api/restTypes";
  import { DEFAULT_DATASET_GRID_SIZE, DEFAULT_DATASET_TABLE_SIZE } from "$lib/constants";
  import { importJobsStore } from "$lib/stores/importJobsStore.svelte";
  import { jobsStore } from "$lib/stores/jobsStore.svelte";
  import type { SplitStatusCount } from "$lib/types/dataset";
  import { MultimodalImageNLPTask } from "$lib/types/inference";
  import type { DatasetBrowser } from "$lib/ui";
  import { describeTableColumns, undescribedStatisticColumns } from "$lib/utils/columns";
  import {
    embeddingsView,
    modelToCompute,
    orderedSpaces,
    selectedSpace,
  } from "$lib/utils/embeddingSpaces";
  import { EXPLORER_COLUMNS_DEPENDENCY } from "$lib/utils/explorerData";
  import type { ExplorerView } from "$lib/utils/explorerSearch";
  import {
    filtersAfterClick,
    filtersWithoutCard,
    keptBars,
    MAX_FILTERS,
    withinFilterLimit,
  } from "$lib/utils/overview";
  import { EXPLORER_ROUTE_ID } from "$lib/utils/routes";

  /** The status of an answer about a model the dataset holds no more. */
  const HTTP_NOT_FOUND = 404;

  interface Props {
    selectedDataset: DatasetBrowser;
    /** The dataset's display name: `selectedDataset.name` holds its id. */
    datasetName: string;
    /** Whether the dataset holds still images and no other media: a person can add images to it. */
    holdsImagesOnly?: boolean;
    filterSchema: FilterSchemaResponse;
    splitCounts?: SplitStatusCount[];
    semanticActive?: boolean;
    /** Record id the current ranked view is "similar to" (find-similar mode). */
    similarTo?: string;
    /** The model a search reads, as the URL names it — its id —; empty for the default one. */
    model?: string;
    searchError?: string;
    /** What the explorer did of a URL it could not follow as it is: a model the dataset does not hold. */
    searchNotice?: string;
    view?: ExplorerView;
    /** The overview of the records the filters keep, when it is the view; none when it could not be read. */
    overview?: Overview | null;
    /** Why it could not be read. */
    overviewError?: string;
    /** Whether the overview compares the splits. */
    bySplit?: boolean;
    onSelectItem?: (itemId: string) => void;
    /**
     * Open a record to review what a model proposed, in review; none where this interface does not
     * review the dataset's annotations.
     */
    onOpenReview?: (recordId: string) => void;
    onNavigate: (updates: Record<string, string | string[] | undefined>) => void;
    pagination: {
      currentPage: number;
      size: number;
      sort: string;
      order: string;
      filters: string[];
      q: string;
      where: string;
    };
  }

  let {
    selectedDataset,
    datasetName,
    holdsImagesOnly = false,
    filterSchema,
    splitCounts = [],
    semanticActive = false,
    similarTo = "",
    model = "",
    searchError = "",
    searchNotice = "",
    view = "table",
    overview = null,
    overviewError = "",
    bySplit = false,
    onSelectItem,
    onOpenReview,
    onNavigate,
    pagination,
  }: Props = $props();
  const isLoadingTableItems = $derived(navigating.to?.route?.id === EXPLORER_ROUTE_ID);
  // The dataset's embeddings models, and the one a search reads — "more like this" too: the
  // URL's, else the default one.
  const spaces = $derived(orderedSpaces(filterSchema.search));
  const searchedSpace = $derived(selectedSpace(spaces, model));
  const embeddings = $derived(embeddingsView(filterSchema.search, spaces, searchedSpace));
  const semanticAvailable = $derived(embeddings.searchReady);
  const ranked = $derived(semanticActive || similarTo !== "");
  const showsNoRecord = $derived(selectedDataset.table_data.rows.length === 0);
  const hasActiveQuery = $derived(
    pagination.filters.length > 0 ||
      pagination.q !== "" ||
      pagination.where !== "" ||
      similarTo !== "",
  );

  // The records holding a model's annotation still to review, for the Review entry, where this
  // interface reviews the dataset's annotations. A queue that cannot be read offers no review.
  const datasetId = $derived(selectedDataset.id);
  let reviewQueue = $state<{ datasetId: string; data: NextRecordToReview } | null>(null);
  $effect(() => {
    const askedFor = datasetId;
    if (!onOpenReview) return;
    let cancelled = false;
    void getNextRecordToReview(askedFor)
      .then((data) => {
        if (!cancelled) reviewQueue = { datasetId: askedFor, data };
      })
      .catch(() => {
        if (!cancelled) reviewQueue = null;
      });
    return () => {
      cancelled = true;
    };
  });
  const firstRecordToReview = $derived(
    reviewQueue?.datasetId === datasetId ? reviewQueue.data.record_id : null,
  );
  const recordsToReview = $derived(
    reviewQueue?.datasetId === datasetId ? reviewQueue.data.remaining : 0,
  );

  function openReview() {
    if (firstRecordToReview) onOpenReview?.(firstRecordToReview);
  }

  let computing = $state(false);
  let showConnectModal = $state(false);
  let showJobsModal = $state(false);
  // The dataset that the person adds images to, as it was when they asked. Another dataset shown in
  // place reuses this component: it closes the wizard, whose folder was not chosen for it (UI-110).
  let addImagesTo = $state<FillTarget | null>(null);
  $effect(() => {
    if (addImagesTo && addImagesTo.id !== datasetId) addImagesTo = null;
  });
  const filling = $derived(isFilling(importJobsStore.value, datasetName));
  const openAddImages = $derived(
    holdsImagesOnly ? () => (addImagesTo = { id: datasetId, name: datasetName }) : undefined,
  );
  let computeJob = $state<IoJobResponse | null>(null);
  let settingDefault = $state(false);
  // The force a computation was asked with while no inference was connected: kept for after.
  let pendingForce = false;

  // What went wrong computing the embeddings, and changing the default model, said for the dataset
  // it went wrong on: another dataset shown in place reuses this component.
  let computeFailure = $state<{ datasetId: string; message: string } | null>(null);
  let spaceFailure = $state<{ datasetId: string; message: string } | null>(null);
  const computeError = $derived(
    computeFailure?.datasetId === datasetId ? computeFailure.message : "",
  );
  const spaceError = $derived(spaceFailure?.datasetId === datasetId ? spaceFailure.message : "");

  // Where a worker runs the embeddings job, it computes the embeddings, one vector per image; the
  // search bar's own computation, one per record, then gives way to it.
  onMount(() => {
    void jobsStore.probe();
  });

  // A job run from the panel may have changed what the explorer shows — the embeddings job, the
  // count of embedded images the search bar reads from the page's data — so closing it reads
  // that data again, as the search bar's own computation does once it ends.
  function closeJobs() {
    showJobsModal = false;
    void invalidateAll();
  }

  async function runCompute(force = false): Promise<boolean> {
    // Returns false when no embedding model is reachable (caller prompts to connect).
    const models = await listInferenceModels();
    const embeddingModels = models.filter((m) => m.task === MultimodalImageNLPTask.EMBEDDING);
    if (embeddingModels.length === 0) return false;
    const computedFor = datasetId;
    computeFailure = null;
    const computed = modelToCompute(searchedSpace, spaces, embeddingModels);
    if ("refusal" in computed) {
      computeFailure = { datasetId: computedFor, message: computed.refusal };
      return true;
    }
    let jobId: string;
    try {
      jobId = await computeEmbeddings(computedFor, computed.model, force, computed.provider);
    } catch (error) {
      computeFailure = {
        datasetId: computedFor,
        message: serverDetail(error) ?? "The embedding computation could not start.",
      };
      return true;
    }
    try {
      for (;;) {
        const job = await getIoJob(jobId);
        computeJob = job;
        if (["done", "error", "cancelled"].includes(job.status)) {
          if (job.status === "error") {
            computeFailure = {
              datasetId: computedFor,
              message: `Embedding computation failed: ${job.error?.message ?? "no reason given."}`,
            };
          }
          break;
        }
        await new Promise((resolve) => setTimeout(resolve, 1500));
      }
    } finally {
      computeJob = null;
    }
    await invalidateAll();
    return true;
  }

  // The page's columns named as the explorer names them: a statistic by its label and unit.
  const tableItems = $derived(
    describeTableColumns(selectedDataset.table_data, filterSchema.columns),
  );

  // A page can carry a statistic the explorer's columns, read before it was computed, do not
  // describe — a statistics job that ended after they were read: they are read again, once per such
  // column.
  let columnsAskedFor = "";
  $effect(() => {
    const undescribed = undescribedStatisticColumns(
      selectedDataset.table_data,
      filterSchema.columns,
    ).join(",");
    if (undescribed === "" || undescribed === columnsAskedFor) return;
    columnsAskedFor = undescribed;
    void invalidate(EXPLORER_COLUMNS_DEPENDENCY);
  });

  // Remount the table only when the dataset or its column set changes — the
  // table builds its column defs once at mount. Sorting is prop-driven and
  // re-renders in place (no remount, no scroll reset).
  // A column's label is part of it: the headers are built at mount, and a statistic gets its label
  // once the explorer's columns describe it.
  const tableKey = $derived(
    [
      selectedDataset.id,
      tableItems.columns.map((c) => `${c.name}\u0000${c.label ?? ""}`).join(","),
    ].join("|"),
  );

  function handleSelectItem(itemId: string) {
    onSelectItem?.(itemId);
  }

  function handleApply(updates: { filter?: string[]; q?: string; semantic?: boolean }) {
    // Any filter/search change resets to the first page. Semantic search is ranked, so it
    // clears any column sort and the similar-to target.
    const semantic = updates.semantic;
    onNavigate({
      page: "1",
      filter: updates.filter,
      q: updates.q,
      semantic: semantic ? "1" : undefined,
      similar_to: undefined, // a text search or filter change exits find-similar mode
      ...(semantic ? { sort: undefined, order: undefined } : {}),
    });
  }

  function handleFindSimilar(recordId: string) {
    // Ranked by similarity to the record: keep filter chips (they prefilter), clear the
    // text query, semantic-text mode, and any column sort.
    onNavigate({
      page: "1",
      similar_to: recordId,
      q: undefined,
      semantic: undefined,
      sort: undefined,
      order: undefined,
    });
  }

  function handleClearSimilar() {
    onNavigate({ page: "1", similar_to: undefined });
  }

  function handleSelectSpace(spaceId: string) {
    computeFailure = null;
    spaceFailure = null;
    // The default one is the URL naming none, so that the URL follows the dataset's default. Another
    // model ranks the records otherwise: a search running runs again, from its first page.
    const isDefault = spaces.some((space) => space.id === spaceId && space.default);
    onNavigate({ ...(ranked ? { page: "1" } : {}), model: isDefault ? undefined : spaceId });
  }

  async function handleSetDefaultSpace(spaceId: string) {
    if (settingDefault) return;
    const changedFor = datasetId;
    settingDefault = true;
    spaceFailure = null;
    try {
      await setDefaultEmbeddingSpace(changedFor, spaceId);
    } catch (error) {
      spaceFailure = {
        datasetId: changedFor,
        message: serverDetail(error) ?? "The default model could not be changed.",
      };
      // A model gone meanwhile: the list is read again.
      if (error instanceof ApiError && error.status === HTTP_NOT_FOUND) await invalidateAll();
      return;
    } finally {
      settingDefault = false;
    }
    // The search bar, and a search naming no model, read the default one.
    await invalidateAll();
  }

  async function handleCompute(force = false) {
    if (computing) return;
    computing = true;
    try {
      // If no embedding model is reachable, the server isn't connected — prompt for it, and
      // compute as asked once it is.
      const ok = await runCompute(force);
      if (!ok) {
        pendingForce = force;
        showConnectModal = true;
      }
    } finally {
      computing = false;
    }
  }

  async function handleConnected() {
    showConnectModal = false;
    computing = true;
    try {
      await runCompute(pendingForce);
    } finally {
      computing = false;
      pendingForce = false;
    }
  }

  function handleColSort(colsorts: { id: string; order: string }[]) {
    if (colsorts.length === 0) {
      onNavigate({ page: "1", sort: undefined, order: undefined });
    } else {
      const { id, order } = colsorts[0];
      onNavigate({ page: "1", sort: id, order });
    }
  }

  function handleSortSelect(sort: string | undefined, order: string | undefined) {
    onNavigate({ page: "1", sort, order });
  }

  function handlePageChange(newPage: number) {
    onNavigate({ page: String(newPage) });
  }

  function handlePageSizeChange(size: number) {
    onNavigate({ page: "1", size: String(size) });
  }

  function handleViewChange(nextView: ExplorerView) {
    if (nextView === view) return;
    // Remember the choice per dataset; switching views resets to page 1 with the
    // view's default page size.
    localStorage.setItem(`pixano.explorer.view.${selectedDataset.id}`, nextView);
    onNavigate({
      page: "1",
      view: nextView,
      size: String(nextView === "table" ? DEFAULT_DATASET_TABLE_SIZE : DEFAULT_DATASET_GRID_SIZE),
    });
  }

  // ---- Overview ----

  // A bar of the overview keeps the records it counts, in place of the filters of its column, and
  // every card, the records' list too, shows the records left; clicked again, or its card cleared,
  // every record comes back. Nothing is filtered while the overview of other filters is read, by
  // pointer or by keyboard: the filters it would start from are about to change. The server takes
  // a bounded number of filters: one past them is said, not sent, for the filters it was said of.
  const overviewKept = $derived(keptBars(overview?.cards ?? [], pagination.filters));
  let overviewNotice = $state<{ datasetId: string; filters: string; text: string } | null>(null);
  const overviewNoticeShown = $derived(
    overviewNotice?.datasetId === datasetId &&
      overviewNotice.filters === pagination.filters.join("\n")
      ? overviewNotice.text
      : "",
  );

  function applyOverviewFilters(filters: string[]) {
    if (!withinFilterLimit(filters)) {
      overviewNotice = {
        datasetId,
        filters: pagination.filters.join("\n"),
        text: `At most ${MAX_FILTERS} filters apply at once: remove one to add another.`,
      };
      return;
    }
    overviewNotice = null;
    onNavigate({ page: "1", filter: filters.length > 0 ? filters : undefined });
  }

  function handleOverviewBarClick(card: OverviewCard, index: number) {
    if (isLoadingTableItems) return;
    const filters = filtersAfterClick(pagination.filters, card, index);
    if (filters !== null) applyOverviewFilters(filters);
  }

  function handleOverviewClear(card: OverviewCard) {
    if (isLoadingTableItems) return;
    applyOverviewFilters(filtersWithoutCard(pagination.filters, card));
  }

  function handleToggleSplit() {
    onNavigate({ by_split: bySplit ? undefined : "1" });
  }

  // Whether the statistics job can run here, for what the overview says of the statistics not
  // computed yet: asked of each reading that lists some, until it can — a worker declared since, a
  // server that did not answer, is heard at the next reading. Unanswered, it is left unsaid.
  let statisticsJobRuns = $state<boolean | null>(null);
  let statisticsJobAskedFor: Overview | null = null;
  $effect(() => {
    if (view !== "overview" || !overview || overview.statistics_to_compute.length === 0) return;
    if (statisticsJobRuns === true || statisticsJobAskedFor === overview) return;
    statisticsJobAskedFor = overview;
    void getImportStatisticsOffer()
      .then((offer) => (statisticsJobRuns = offer.available))
      .catch(() => (statisticsJobRuns = null));
  });

  // The overview read again as a person asks, never over a reading under way: it would take that
  // reading's place, and drop the filter just clicked.
  let readingAgain = $state(false);
  function readOverviewAgain() {
    if (readingAgain || isLoadingTableItems) return;
    readingAgain = true;
    void invalidateAll().finally(() => (readingAgain = false));
  }

  function handleClearAllForEmptyState() {
    onNavigate({
      page: "1",
      filter: undefined,
      q: undefined,
      where: undefined,
      semantic: undefined,
      similar_to: undefined,
    });
  }
</script>

<div class="flex-1 min-w-0 px-6 py-2 bg-background flex flex-col text-foreground overflow-hidden">
  {#if selectedDataset.pagination}
    <!-- Filter / search / sort toolbar -->
    <div class="shrink-0">
      <RecordFilterBar
        {filterSchema}
        filters={pagination.filters}
        q={pagination.q}
        total={selectedDataset.pagination.total_size}
        {splitCounts}
        sort={pagination.sort}
        order={pagination.order}
        {semanticActive}
        {similarTo}
        {embeddings}
        {spaceError}
        {settingDefault}
        {searchNotice}
        {computing}
        embeddingsByJob={jobsStore.offersEmbeddingsJob}
        computeProgress={computeJob?.progress ?? null}
        {computeError}
        {searchError}
        {view}
        onApply={handleApply}
        onSortChange={handleSortSelect}
        onCompute={handleCompute}
        onClearSimilar={handleClearSimilar}
        onSelectSpace={handleSelectSpace}
        onSetDefaultSpace={handleSetDefaultSpace}
        onViewChange={handleViewChange}
        {recordsToReview}
        onReview={onOpenReview && firstRecordToReview ? openReview : undefined}
        onOpenJobs={() => (showJobsModal = true)}
        onAddImages={openAddImages}
        {filling}
      />
    </div>

    <!-- Main content area — the single card that owns border/rounding -->
    <div
      class="flex-1 min-h-0 overflow-hidden flex flex-col border border-border/50 rounded-xl bg-card shadow-elevation-1"
    >
      {#if view === "overview"}
        <DatasetOverview
          {overview}
          error={overviewError}
          kept={overviewKept}
          {bySplit}
          loading={isLoadingTableItems}
          semanticActive={ranked}
          notice={overviewNoticeShown}
          {statisticsJobRuns}
          {readingAgain}
          onToggleSplit={handleToggleSplit}
          onBarClick={handleOverviewBarClick}
          onClear={handleOverviewClear}
          onReadAgain={readOverviewAgain}
        />
      {:else if isLoadingTableItems}
        {#if view === "grid"}
          <GridSkeleton count={pagination.size} />
        {:else}
          <TableSkeleton
            rows={pagination.size}
            columns={Math.min(selectedDataset.table_data.columns.length, 6)}
          />
        {/if}
      {:else if showsNoRecord}
        <ExplorerEmptyState
          {hasActiveQuery}
          total={selectedDataset.pagination.total_size}
          onClear={handleClearAllForEmptyState}
          onFirstPage={() => handlePageChange(1)}
          {filling}
          onAddImages={openAddImages}
        />
      {:else if view === "grid"}
        <RecordGrid
          cards={selectedDataset.card_data ?? []}
          {ranked}
          onOpen={handleSelectItem}
          onFindSimilar={semanticAvailable ? handleFindSimilar : undefined}
        />
      {:else}
        <div class="flex-1 min-h-0">
          {#key tableKey}
            <Table
              items={tableItems}
              activeSort={{ col: pagination.sort, order: pagination.order }}
              onSelectItem={handleSelectItem}
              onColsort={handleColSort}
              onFindSimilar={semanticAvailable ? handleFindSimilar : undefined}
            />
          {/key}
        </div>
      {/if}
    </div>

    <!-- Pagination — always visible at the bottom, but over the overview, which pages nothing -->
    {#if view !== "overview"}
      <div class="shrink-0">
        <DatasetPagination
          {selectedDataset}
          currentPage={pagination.currentPage}
          pageSize={pagination.size}
          pageSizeOptions={ranked ? [] : view === "grid" ? [24, 48, 96] : [20, 50, 100]}
          onPageChange={handlePageChange}
          onPageSizeChange={handlePageSizeChange}
        />
      </div>
    {/if}
  {/if}
</div>

{#if showConnectModal}
  <ConnectToServerModal onClose={() => (showConnectModal = false)} onConnected={handleConnected} />
{/if}

{#if addImagesTo}
  <ImportWizard target={addImagesTo} onClose={() => (addImagesTo = null)} />
{/if}

{#if showJobsModal}
  <JobsModal dataset={{ id: selectedDataset.id, name: datasetName }} onClose={closeJobs} />
{/if}
