<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import DatasetExplorer from "../../../components/dataset/DatasetExplorer.svelte";
  import type { PageProps } from "./$types";
  import { goto } from "$app/navigation";
  import { page } from "$app/state";
  import { isReviewedWorkspace } from "$lib/utils/reviewStatus";
  import {
    getDashboardRoute,
    getExplorerRoute,
    getReviewRoute,
    getRouteSearchParams,
    getWorkspaceRoute,
    pickExplorerQuery,
  } from "$lib/utils/routes";

  let { data }: PageProps = $props();

  function updateSearchParams(updates: Record<string, string | string[] | undefined>) {
    const params = getRouteSearchParams(page.url);
    for (const [key, value] of Object.entries(updates)) {
      params.delete(key);
      if (value === undefined || value === "") continue;
      if (Array.isArray(value)) {
        for (const item of value) if (item !== "") params.append(key, item);
      } else {
        params.set(key, value);
      }
    }
    return params.toString();
  }

  function navigateTable(updates: Record<string, string | string[] | undefined>) {
    const qs = updateSearchParams(updates);
    void goto(getExplorerRoute(data.dataset.id, qs), { replaceState: false, noScroll: true });
  }

  const handleSelectItem = async (itemId: string) => {
    // Carry the active filter/sort into the workspace so item-to-item navigation
    // stays within the current result set. In ranked (semantic) mode `q` is a
    // similarity query the lexical neighbors endpoint cannot honor — drop it.
    const params = pickExplorerQuery(getRouteSearchParams(page.url));
    if (data.semantic?.active) params.delete("q");
    await goto(getWorkspaceRoute(data.dataset.id, itemId, params.toString()));
  };

  const handleOpenReview = async (recordId: string) => {
    await goto(getReviewRoute(data.dataset.id, recordId));
  };
</script>

{#if data.browserData?.table_data}
  <DatasetExplorer
    selectedDataset={data.browserData}
    datasetName={data.dataset.name}
    filterSchema={data.filterSchema}
    splitCounts={data.splitCounts ?? []}
    semanticActive={data.semantic?.active ?? false}
    similarTo={data.semantic?.similarTo ?? ""}
    model={data.semantic?.model ?? ""}
    searchNotice={data.searchNotice ?? ""}
    overview={data.overview ?? null}
    overviewError={data.overviewError ?? ""}
    bySplit={data.bySplit ?? false}
    searchError={data.searchError ?? ""}
    view={data.view ?? "table"}
    onSelectItem={handleSelectItem}
    onOpenReview={isReviewedWorkspace(data.dataset.workspace) ? handleOpenReview : undefined}
    onNavigate={navigateTable}
    onOpenDashboard={() => void goto(getDashboardRoute(data.dataset.id))}
    pagination={data.pagination}
  />
{/if}
