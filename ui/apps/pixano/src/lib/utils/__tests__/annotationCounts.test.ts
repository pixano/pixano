/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { largestAnnotationKinds } from "$lib/utils/annotationCounts";

describe("largestAnnotationKinds", () => {
  it("shows the two kinds that hold the most annotations", () => {
    const counts = { keypoints: 3, masks: 39, bboxes: 120 };

    expect(largestAnnotationKinds(counts)).toEqual([
      ["bboxes", 120],
      ["masks", 39],
    ]);
  });

  it("leaves room on the card of a dataset that holds one kind, or none", () => {
    expect(largestAnnotationKinds({ masks: 39 })).toEqual([["masks", 39]]);
    expect(largestAnnotationKinds({})).toEqual([]);
  });

  it("shows the same kinds whatever the order the server lists them in", () => {
    const shown = [
      ["bboxes", 39],
      ["keypoints", 39],
    ];

    expect(largestAnnotationKinds({ masks: 39, keypoints: 39, bboxes: 39 })).toEqual(shown);
    expect(largestAnnotationKinds({ bboxes: 39, masks: 39, keypoints: 39 })).toEqual(shown);
  });
});
