/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The numbers of the reader of the frame batches of a view (`streamViewFrameBatch`), which reads
 * the parts of a multipart answer as they arrive.
 */

/** The line break that ends the body of a part, before the next boundary. */
export const PART_END_BYTES = 2;

/** The fewest bytes kept while no boundary shows, so that one split across two reads is found. */
export const MIN_KEPT_TAIL_BYTES = 128;
