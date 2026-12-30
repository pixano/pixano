/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { endSuffixOf, scaleEndsOf, viewCaptionOf } from "../valueDisplayLabels";
import { shownOf } from "./shownImages";

// What the Display settings write of a view of value images (UI-94, UI-100, UI-107).

describe("the Display settings of a view of value images", () => {
  const depth = shownOf("depth", "uint16", [1500, 4000], {
    modality: "depth",
    dtype: "uint16",
    unit: "m",
    scale: 0.001,
  });

  it("say what the numbers of the view measure, and their type", () => {
    expect(viewCaptionOf(depth)).toBe("depth · uint16");
    expect(viewCaptionOf(shownOf("raw", "float32", [1, 2]))).toBe("float32");
  });

  it("write the values at the ends of the scale, converted, with their unit (UI-100, UI-107)", () => {
    expect(scaleEndsOf(depth, { min: 1500, max: 18446744073709551615n })).toEqual({
      min: "1500 (1.5 m)",
      max: "18446744073709551615 (18446700000000000 m)",
    });
    expect(scaleEndsOf(shownOf("raw", "float32", [1, 2]), { min: -0.25, max: 2 })).toEqual({
      min: "-0.25",
      max: "2",
    });
  });

  it("write beside a typed end its converted value", () => {
    expect(endSuffixOf(depth, 1500)).toBe("(1.5 m)");
    // A file of another type than the declared one is not converted (UI-108).
    const other = shownOf("depth", "float32", [1500, 4000], {
      modality: "depth",
      dtype: "uint16",
      unit: "m",
      scale: 0.001,
    });
    expect(endSuffixOf(other, 1500)).toBe("");
    expect(scaleEndsOf(other, { min: 1500, max: 4000 })).toEqual({ min: "1500", max: "4000" });
  });
});
