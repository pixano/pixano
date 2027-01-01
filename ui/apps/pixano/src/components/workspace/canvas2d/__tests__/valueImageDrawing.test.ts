/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import type Konva from "konva";
import { afterEach, describe, expect, it, vi } from "vitest";

import { NO_VALUE_DARK_COLOR, NO_VALUE_LIGHT_COLOR } from "../konvaConstants";
import {
  checkerSquareOf,
  deviceRectOf,
  drawValueImage,
  wholePixelRectOf,
} from "../valueImageDrawing";
import { PALETTE_NAMES, paletteOf } from "$lib/valueImages/palettes";

// A value image is drawn as it is painted, never smoothed, over a checkerboard that shows through
// each pixel that holds no value (UI-93, UI-102).

/**
 * The least distance, in units of red, green and blue, between a color of the checkerboard and
 * any color of a palette: far enough that a pixel that holds no value, shown smaller than a square
 * of the checkerboard in one of its colors, never passes for a measured value. The two grays it
 * was first painted in were colors of the gray palette, and lay 72 to 101 units from the others.
 */
const MIN_PALETTE_DISTANCE = 120;

const HEX_COLOR = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i;

/** The red, green and blue of a color as CSS writes it in hexadecimal. */
function rgbOf(color: string): number[] {
  const match = HEX_COLOR.exec(color);
  if (match === null) throw new Error(`not a color: ${color}`);
  return match.slice(1).map((hex) => Number.parseInt(hex, 16));
}

/** The distance from a color to the nearest color of a palette. */
function distanceToPalette(color: readonly number[], palette: (typeof PALETTE_NAMES)[number]) {
  const { rgb } = paletteOf(palette);
  let nearest = Infinity;
  for (let index = 0; index < rgb.length; index += 3) {
    const distance = Math.hypot(
      rgb[index] - color[0],
      rgb[index + 1] - color[1],
      rgb[index + 2] - color[2],
    );
    nearest = Math.min(nearest, distance);
  }
  return nearest;
}

/** The colors that the tile of the checkerboard is filled with, and its rectangles. */
function stubTileDocument(): string[] {
  const tileCalls: string[] = [];
  vi.stubGlobal("document", {
    createElement: (tag: string) => {
      expect(tag).toBe("canvas");
      const tile = {
        width: 0,
        height: 0,
        getContext: () => ({
          set fillStyle(color: string) {
            tileCalls.push(color);
          },
          fillRect: (...args: number[]) => tileCalls.push(`fillRect ${args.join(" ")}`),
        }),
      };
      return tile;
    },
  });
  return tileCalls;
}

afterEach(() => {
  vi.unstubAllGlobals();
});

/** A Konva context of this transform and pixel ratio, and a shape of a 4 × 3 image, that log what is drawn. */
function fakeDrawing(transform: Readonly<Record<"a" | "b" | "c" | "d" | "e" | "f", number>>) {
  const calls: string[] = [];
  const pattern = { repeat: true };
  const image = { width: 4, height: 3 };
  const native = {
    getTransform: () => transform,
    save: () => calls.push("save"),
    restore: () => calls.push("restore"),
    setTransform: (...args: number[]) => calls.push(`setTransform ${args.join(" ")}`),
    set imageSmoothingEnabled(smoothing: boolean) {
      calls.push(`smoothing ${smoothing}`);
    },
    set fillStyle(style: unknown) {
      calls.push(style === pattern ? "pattern" : "other style");
    },
    fillRect: (...args: number[]) => calls.push(`fillRect ${args.join(" ")}`),
    drawImage: (drawn: unknown, ...args: number[]) =>
      calls.push(`device ${drawn === image ? "image" : "other"} ${args.join(" ")}`),
    createPattern: (tile: { width: number; height: number }, repetition: string) => {
      calls.push(`pattern ${tile.width}×${tile.height} ${repetition}`);
      return pattern;
    },
  };
  const context = {
    _context: native,
    canvas: { getPixelRatio: () => 2 },
    setAttr: (name: string, value: boolean) => calls.push(`${name} ${value}`),
    drawImage: (drawn: unknown, ...args: number[]) =>
      calls.push(`${drawn === image ? "image" : "other"} ${args.join(" ")}`),
  } as unknown as Konva.Context;
  const shape = {
    getAttr: (name: string) => (name === "image" ? image : undefined),
    width: () => 4,
    height: () => 3,
  } as unknown as Konva.Shape;
  return { calls, context, shape };
}

describe("the checkerboard behind a value image (UI-102)", () => {
  it("keeps the size of its squares on the screen at every zoom", () => {
    expect(checkerSquareOf(1)).toBe(6);
    expect(checkerSquareOf(2)).toBe(12);
    expect(checkerSquareOf(1.25)).toBe(8);
    expect(checkerSquareOf(0)).toBe(6);
    expect(checkerSquareOf(0.05)).toBe(1);
  });

  it("covers the bounds of the image on the device, and nothing else", () => {
    expect(deviceRectOf({ a: 3, b: 0, c: 0, d: 3, e: 10, f: -4 }, 4, 2)).toEqual({
      left: 10,
      top: -4,
      width: 12,
      height: 6,
    });
    // Turned a quarter: its width runs down the screen.
    expect(deviceRectOf({ a: 0, b: 2, c: -2, d: 0, e: 100, f: 0 }, 4, 2)).toEqual({
      left: 96,
      top: 0,
      width: 4,
      height: 8,
    });
  });

  it("fills, with the image, one rectangle of whole device pixels from the corner of the image", () => {
    const tileCalls = stubTileDocument();
    // An image 4 × 3 at twice its size, whose corner lies inside a device pixel, at (10.5, 20.25).
    const { calls, context, shape } = fakeDrawing({ a: 2, b: 0, c: 0, d: 2, e: 10.5, f: 20.25 });

    drawValueImage(context, shape);

    expect(tileCalls).toEqual([
      NO_VALUE_LIGHT_COLOR,
      "fillRect 0 0 24 24",
      NO_VALUE_DARK_COLOR,
      "fillRect 0 0 12 12",
      "fillRect 12 12 12 12",
    ]);
    // The checkerboard and the image, unsmoothed, fill the same pixels: none is partly covered,
    // so no magenta shows beside the image nor tints its edge (UI-102).
    expect(calls).toEqual([
      "pattern 24×24 repeat",
      "save",
      "setTransform 1 0 0 1 11 20",
      "smoothing false",
      "pattern",
      "fillRect 0 0 8 6",
      "device image 0 0 8 6",
      "restore",
    ]);

    // The pattern is made once for the context.
    calls.length = 0;
    drawValueImage(context, shape);
    expect(calls[0]).toBe("save");
  });

  it("rounds each edge of the image to the nearest edge of a device pixel", () => {
    expect(wholePixelRectOf({ left: 10.5, top: 20.25, width: 8, height: 6 })).toEqual({
      left: 11,
      top: 20,
      width: 8,
      height: 6,
    });
    // At a zoom of 2.2125, the edges of a 4 × 3 image fall inside pixels, and its width grows by one.
    expect(wholePixelRectOf({ left: 10.4, top: 0.6, width: 8.85, height: 6.6375 })).toEqual({
      left: 10,
      top: 1,
      width: 9,
      height: 6,
    });
  });

  it("is drawn by the shape's own transform when the image is turned, over the checkerboard of its bounds", () => {
    stubTileDocument();
    // Turned a quarter: its width runs down the screen, from (100.5, 0).
    const { calls, context, shape } = fakeDrawing({ a: 0, b: 2, c: -2, d: 0, e: 100.5, f: 0 });

    drawValueImage(context, shape);

    expect(calls).toEqual([
      "pattern 24×24 repeat",
      "save",
      "setTransform 1 0 0 1 95 0",
      "smoothing false",
      "pattern",
      "fillRect -0.5 0 6 8",
      "restore",
      "imageSmoothingEnabled false",
      "image 0 0 4 3",
    ]);
  });

  it("is painted in two colors that no palette gives nor comes near, gray included", () => {
    const tileCalls = stubTileDocument();
    const native = {
      getTransform: () => ({ a: 1, b: 0, c: 0, d: 1, e: 0, f: 0 }),
      save: () => undefined,
      restore: () => undefined,
      setTransform: () => undefined,
      fillRect: () => undefined,
      drawImage: () => undefined,
      createPattern: () => ({}),
    };
    const context = {
      _context: native,
      canvas: { getPixelRatio: () => 1 },
      setAttr: () => undefined,
      drawImage: () => undefined,
    } as unknown as Konva.Context;
    const shape = {
      getAttr: () => ({ width: 1, height: 1 }),
      width: () => 1,
      height: () => 1,
    } as unknown as Konva.Shape;

    drawValueImage(context, shape);

    const colors = tileCalls.filter((call) => !call.startsWith("fillRect"));
    expect(colors).toHaveLength(2);
    for (const color of colors) {
      const rgb = rgbOf(color);
      // Not a gray: the gray palette holds every one of them.
      expect(new Set(rgb).size).toBeGreaterThan(1);
      for (const palette of PALETTE_NAMES) {
        expect(distanceToPalette(rgb, palette), `${color} from ${palette}`).toBeGreaterThanOrEqual(
          MIN_PALETTE_DISTANCE,
        );
      }
    }
  });
});
