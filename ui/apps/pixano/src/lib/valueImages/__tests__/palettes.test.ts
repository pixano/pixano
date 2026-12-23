/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { rgb } from "d3";
import { interpolateMagma, interpolateTurbo, interpolateViridis } from "d3-scale-chromatic";
import { describe, expect, it } from "vitest";

import {
  DEFAULT_PALETTE,
  isPaletteName,
  NO_VALUE_COLOR,
  packRgba,
  PALETTE_LABELS,
  PALETTE_NAMES,
  paletteCssColors,
  paletteOf,
  type PaletteName,
} from "../palettes";

/** The colors of a palette, as `[red, green, blue]`. */
function colorsOf(name: PaletteName): number[][] {
  const { rgb: bytes } = paletteOf(name);
  return Array.from({ length: bytes.length / 3 }, (_, index) =>
    Array.from(bytes.subarray(index * 3, index * 3 + 3)),
  );
}

/** A color of d3, as `[red, green, blue]`. */
function d3Color(text: string): number[] {
  const color = rgb(text);
  return [color.r, color.g, color.b];
}

describe("the palettes (UI-100)", () => {
  it("offer gray first, which a view opens in (UI-97), and palettes of several hues", () => {
    expect(PALETTE_NAMES).toEqual(["gray", "turbo", "viridis", "magma"]);
    expect(DEFAULT_PALETTE).toBe("gray");
    expect(PALETTE_LABELS).toEqual({
      gray: "Gray",
      turbo: "Turbo",
      viridis: "Viridis",
      magma: "Magma",
    });
    expect(isPaletteName("turbo")).toBe(true);
    expect(isPaletteName("jet")).toBe(false);
    expect(isPaletteName(undefined)).toBe(false);
  });

  it("hold the 256 grays from black to white in the gray palette (DATA-61)", () => {
    const grays = colorsOf("gray");
    expect(grays).toHaveLength(256);
    grays.forEach((color, level) => expect(color).toEqual([level, level, level]));
  });

  it("hold 1024 colors of Turbo, from its formula: more than the 256 grays", () => {
    const turbo = colorsOf("turbo");
    expect(turbo).toHaveLength(1024);
    turbo.forEach((color, index) => expect(color).toEqual(d3Color(interpolateTurbo(index / 1023))));
    expect(new Set(turbo.map((color) => color.join())).size).toBeGreaterThan(256);
  });

  it.each([
    ["viridis", interpolateViridis, [68, 1, 84], [253, 231, 37]],
    ["magma", interpolateMagma, [0, 0, 4], [252, 253, 191]],
  ] as const)(
    "hold the 256 colors of the table of %s, each one in its place",
    (name, interpolate, first, last) => {
      const colors = colorsOf(name);
      expect(colors).toHaveLength(256);
      colors.forEach((color, index) => expect(color).toEqual(d3Color(interpolate(index / 255))));
      expect(colors[0]).toEqual(first);
      expect(colors[255]).toEqual(last);
    },
  );

  it("pack each color, opaque, as a Uint32Array over RGBA bytes reads it", () => {
    const bytes = new Uint8Array(8);
    const words = new Uint32Array(bytes.buffer);
    words[0] = packRgba(1, 2, 3, 255);
    words[1] = NO_VALUE_COLOR;
    expect(Array.from(bytes)).toEqual([1, 2, 3, 255, 0, 0, 0, 0]);
    for (const name of PALETTE_NAMES) {
      const { packed, rgb: colors } = paletteOf(name);
      const unpacked = new Uint8Array(packed.slice().buffer);
      for (let index = 0; index < packed.length; index++) {
        expect(Array.from(unpacked.subarray(index * 4, index * 4 + 4))).toEqual([
          ...colors.subarray(index * 3, index * 3 + 3),
          255,
        ]);
      }
    }
  });

  it("are computed once", () => {
    expect(paletteOf("turbo")).toBe(paletteOf("turbo"));
  });

  it("give the colors of their scale as CSS writes them", () => {
    expect(paletteCssColors("gray", 3)).toEqual([
      "rgb(0, 0, 0)",
      "rgb(128, 128, 128)",
      "rgb(255, 255, 255)",
    ]);
    expect(paletteCssColors("viridis", 2)).toEqual(["rgb(68, 1, 84)", "rgb(253, 231, 37)"]);
    expect(paletteCssColors("magma", 1)).toEqual(["rgb(0, 0, 4)"]);
  });
});
