<!-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------->

<script lang="ts">
  import StatisticsDashboard from "../../../../components/dashboard/StatisticsDashboard.svelte";
  import type { PageProps } from "./$types";
  import { goto } from "$app/navigation";
  import { getExplorerRoute } from "$lib/utils/routes";

  let { data }: PageProps = $props();

  /** The explorer on the records these filters keep, in a table sorted on a column when given. */
  function openRecords(filters: string[], sort: string | null) {
    const params = new URLSearchParams();
    for (const filter of filters) params.append("filter", filter);
    params.set("view", "table");
    if (sort !== null) {
      params.set("sort", sort);
      params.set("order", "desc");
    }
    void goto(getExplorerRoute(data.dataset.id, params.toString()));
  }
</script>

{#key data.dataset.id}
  <StatisticsDashboard
    datasetId={data.dataset.id}
    datasetName={data.dataset.name}
    numRecords={data.dataset.num_items}
    splitCounts={data.splitCounts ?? []}
    onBack={() => void goto(getExplorerRoute(data.dataset.id))}
    onOpenRecords={openRecords}
  />
{/key}
