/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { JSON_HEADERS, requestJson, requestVoid } from "./apiClient";

/** A card of a view: a card of the dataset's overview, by its id, and how its bars are drawn. */
export type ViewCard = { card_id: string; by_split: boolean };

/** What a person sets of a view: its name and its cards, in their order. */
export type ViewContent = { name: string; cards: ViewCard[] };

/** A view of a dataset's dashboard, as the library keeps it for everyone. */
export type DashboardView = ViewContent & { id: string; version: number; updated_at: string };

/** The views of a dataset's dashboard, in the order they were made. */
export function listDashboardViews(datasetId: string): Promise<DashboardView[]> {
  return requestJson<DashboardView[]>(
    `/datasets/${datasetId}/dashboard/views`,
    {},
    "listDashboardViews",
  );
}

/** Add a view to a dataset's dashboard. */
export function createDashboardView(
  datasetId: string,
  content: ViewContent,
): Promise<DashboardView> {
  return requestJson<DashboardView>(
    `/datasets/${datasetId}/dashboard/views`,
    { method: "POST", headers: JSON_HEADERS, body: JSON.stringify(content) },
    "createDashboardView",
  );
}

/** Replace a view's name and cards, from the version the change was made from. */
export function replaceDashboardView(
  datasetId: string,
  view: DashboardView,
  content: ViewContent,
): Promise<DashboardView> {
  return requestJson<DashboardView>(
    `/datasets/${datasetId}/dashboard/views/${view.id}`,
    {
      method: "PUT",
      headers: JSON_HEADERS,
      body: JSON.stringify({ ...content, version: view.version }),
    },
    "replaceDashboardView",
  );
}

/** Delete a view of a dataset's dashboard. */
export function deleteDashboardView(datasetId: string, viewId: string): Promise<void> {
  return requestVoid(
    `/datasets/${datasetId}/dashboard/views/${viewId}`,
    { method: "DELETE" },
    "deleteDashboardView",
  );
}
