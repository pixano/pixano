/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { toDataset, toDatasetInfo } from "./adapters";
import { apiFetch, JSON_HEADERS, requestJson } from "./apiClient";
import type { DatasetInfoResponse, DatasetResponse, EntityAttributeRequest } from "./restTypes";
import type { Dataset, DatasetInfo, SplitStatusCount } from "$lib/types/dataset";

export async function listDatasets(): Promise<DatasetInfo[]> {
  const datasets = await apiFetch<DatasetInfoResponse[]>("/datasets", {}, [], "listDatasets");
  return datasets.map(toDatasetInfo);
}

export async function getDataset(datasetId: string): Promise<Dataset> {
  const dataset = await requestJson<DatasetResponse>(`/datasets/${datasetId}`, {}, "getDataset");
  return toDataset(dataset);
}

/** What the library says of a dataset. Fails with a 404 once the library no longer holds it. */
export async function getDatasetInfo(datasetId: string): Promise<DatasetInfo> {
  const dto = await requestJson<DatasetInfoResponse>(
    `/datasets/${datasetId}/info`,
    {},
    "getDatasetInfo",
  );
  return toDatasetInfo(dto);
}

/** Make an empty dataset of images. An import that adds to it then fills it. */
export async function createDatasetOfImages(request: {
  name: string;
  description: string;
  attributes: EntityAttributeRequest[];
}): Promise<DatasetInfo> {
  const dto = await requestJson<DatasetInfoResponse>(
    "/datasets",
    {
      method: "POST",
      headers: JSON_HEADERS,
      body: JSON.stringify({ ...request, holds: "images" }),
    },
    "createDatasetOfImages",
  );
  return toDatasetInfo(dto);
}

export async function getDatasetStats(
  datasetId: string,
  options?: { signal?: AbortSignal },
): Promise<Record<string, Record<string, number>>> {
  return await requestJson<Record<string, Record<string, number>>>(
    `/datasets/${datasetId}/stats`,
    { method: "GET", signal: options?.signal },
    "getDatasetStats",
  );
}

export async function getDatasetSplits(
  datasetId: string,
  options?: { signal?: AbortSignal },
): Promise<SplitStatusCount[]> {
  return requestJson<SplitStatusCount[]>(
    `/datasets/info/${datasetId}/splits`,
    { method: "GET", signal: options?.signal },
    "getDatasetSplits",
  );
}

export async function updateDatasetBookmark(
  datasetId: string,
  bookmark: string,
): Promise<DatasetInfo> {
  const dto = await requestJson<DatasetInfoResponse>(
    `/datasets/info/${datasetId}/bookmark?bookmark=${encodeURIComponent(bookmark)}`,
    { method: "PATCH" },
    "updateDatasetBookmark",
  );
  return toDatasetInfo(dto);
}
