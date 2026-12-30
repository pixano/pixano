/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** How many annotation kinds the library card of a dataset has room for. */
const KINDS_ON_A_CARD = 2;

/**
 * The annotation kinds the library card of a dataset shows: those that hold the most annotations.
 *
 * Kinds that hold as many go by name: the server lists its tables in no fixed order.
 */
export function largestAnnotationKinds(counts: Record<string, number>): [string, number][] {
  return Object.entries(counts)
    .sort(([nameA, countA], [nameB, countB]) => countB - countA || nameA.localeCompare(nameB))
    .slice(0, KINDS_ON_A_CARD);
}
