/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type { SplitStatusCount } from "$lib/types/dataset";

/** A count of the dataset, as the dashboard's summary shows it. */
export type SummaryItem = { label: string; value: number };

/** What a person calls the rows of a table. */
const TABLE_LABELS: Record<string, string> = {
  images: "Images",
  videos: "Videos",
  point_clouds: "Point clouds",
  texts: "Texts",
  entities: "Objects",
  bboxes: "Boxes",
  masks: "Masks",
  keypoints: "Keypoint sets",
  multi_paths: "Lines",
  classifications: "Classifications",
  bbox3ds: "3D boxes",
  text_spans: "Text spans",
  tracklets: "Tracklets",
};

/** The groups of tables whose rows the summary counts: what a dataset is made of. */
const COUNTED_GROUPS = ["views", "entities", "annotations"];

/** The dataset's counts: its records, then the rows of its media, objects and annotations it holds. */
export function countsOf(
  numRecords: number,
  tableCounts: Record<string, Record<string, number>> | null,
): SummaryItem[] {
  const counts: SummaryItem[] = [{ label: "Records", value: numRecords }];
  for (const group of COUNTED_GROUPS) {
    for (const [table, value] of Object.entries(tableCounts?.[group] ?? {})) {
      if (value > 0) counts.push({ label: TABLE_LABELS[table] ?? table, value });
    }
  }
  return counts;
}

/** How many records each split holds, whatever their status. */
export function splitsOf(splitCounts: SplitStatusCount[]): SummaryItem[] {
  const bySplit = new Map<string, number>();
  for (const { split, count } of splitCounts) bySplit.set(split, (bySplit.get(split) ?? 0) + count);
  return [...bySplit.entries()].map(([label, value]) => ({ label: label || "No split", value }));
}
