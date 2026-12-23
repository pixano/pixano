/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * The palettes of the value images (UI-100): a gray one and palettes of several hues, each a list
 * of colors from the color of the minimum of a range to the color of its maximum.
 *
 * - Gray holds the 256 grays, from black to white, which DATA-61 paints the small pictures with.
 * - Turbo holds 1024 colors, computed from its formula (d3's `interpolateTurbo`): more than the
 *   256 grays, so that it tells smaller differences apart.
 * - Viridis and Magma hold the 256 colors of their tables (d3's `interpolateViridis` and
 *   `interpolateMagma`), which are perceptually uniform and read in gray too.
 */

import { interpolateMagma, interpolateTurbo, interpolateViridis } from "d3-scale-chromatic";

import { MACHINE_IS_LITTLE_ENDIAN } from "./pixelBytes";
import {
  BITS_PER_BYTE,
  GRAY_LEVELS,
  HEX_RADIX,
  OPAQUE_ALPHA,
  RGB_CHANNELS,
  RGBA_CHANNELS,
  TABLE_PALETTE_COLORS,
  TURBO_COLORS,
} from "./valueImageConstants";

/** The palettes, in the order in which the Display settings offer them. */
export const PALETTE_NAMES = ["gray", "turbo", "viridis", "magma"] as const;

/** The name of a palette, as the browser remembers it (UI-98). */
export type PaletteName = (typeof PALETTE_NAMES)[number];

/** The palette of a view for which the browser remembers none (UI-97). */
export const DEFAULT_PALETTE: PaletteName = "gray";

/** The name of each palette, as the Display settings show it. */
export const PALETTE_LABELS: Readonly<Record<PaletteName, string>> = {
  gray: "Gray",
  turbo: "Turbo",
  viridis: "Viridis",
  magma: "Magma",
};

/** Whether a value is the name of a palette. */
export function isPaletteName(value: unknown): value is PaletteName {
  return typeof value === "string" && (PALETTE_NAMES as readonly string[]).includes(value);
}

/** The colors of a palette, from the color of the minimum of a range to the color of its maximum. */
export interface Palette {
  readonly name: PaletteName;
  /** Its colors as bytes: red, green, blue, then the next color. */
  readonly rgb: Uint8Array;
  /**
   * Its colors, opaque, each one packed in 32 bits as a `Uint32Array` over RGBA bytes reads them
   * on this machine: written there, each one puts its red, green, blue and alpha bytes in order.
   */
  readonly packed: Uint32Array;
}

// Where each byte of an RGBA color lies in the 32 bits that hold it, by the byte order of the machine.
const [RED_SHIFT, GREEN_SHIFT, BLUE_SHIFT, ALPHA_SHIFT] = Array.from(
  { length: RGBA_CHANNELS },
  (_, channel) =>
    (MACHINE_IS_LITTLE_ENDIAN ? channel : RGBA_CHANNELS - 1 - channel) * BITS_PER_BYTE,
);

/** An RGBA color packed in 32 bits, as a `Uint32Array` over RGBA bytes reads it on this machine. */
export function packRgba(red: number, green: number, blue: number, alpha: number): number {
  return (
    ((red << RED_SHIFT) |
      (green << GREEN_SHIFT) |
      (blue << BLUE_SHIFT) |
      (alpha << ALPHA_SHIFT)) >>>
    0
  );
}

/** The packed color of a pixel that holds no value: fully transparent (UI-102). */
export const NO_VALUE_COLOR = 0;

const RGB_TEXT = /^rgb\((\d+),\s*(\d+),\s*(\d+)\)$/;
const HEX_TEXT = /^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i;

/** The red, green and blue bytes of a color that d3-scale-chromatic writes, `rgb(…)` or `#rrggbb`. */
function parseColor(text: string): [number, number, number] {
  const rgb = RGB_TEXT.exec(text);
  if (rgb !== null) return [Number(rgb[1]), Number(rgb[2]), Number(rgb[3])];
  const hex = HEX_TEXT.exec(text);
  if (hex !== null) {
    return [
      Number.parseInt(hex[1], HEX_RADIX),
      Number.parseInt(hex[2], HEX_RADIX),
      Number.parseInt(hex[3], HEX_RADIX),
    ];
  }
  throw new Error(`d3-scale-chromatic gave the color '${text}', which the app does not read`);
}

/**
 * The colors of a palette that a function of [0, 1] gives, taken at `count` evenly spaced places
 * from 0 to 1. Taken at `j / 255`, a table of 256 colors gives each of its colors once.
 */
function sampled(interpolate: (place: number) => string, count: number): Uint8Array {
  const rgb = new Uint8Array(count * RGB_CHANNELS);
  for (let index = 0; index < count; index++)
    rgb.set(parseColor(interpolate(index / (count - 1))), index * RGB_CHANNELS);
  return rgb;
}

function grays(): Uint8Array {
  const rgb = new Uint8Array(GRAY_LEVELS * RGB_CHANNELS);
  for (let level = 0; level < GRAY_LEVELS; level++)
    rgb.fill(level, level * RGB_CHANNELS, (level + 1) * RGB_CHANNELS);
  return rgb;
}

const COLORS: Readonly<Record<PaletteName, () => Uint8Array>> = {
  gray: grays,
  turbo: () => sampled(interpolateTurbo, TURBO_COLORS),
  viridis: () => sampled(interpolateViridis, TABLE_PALETTE_COLORS),
  magma: () => sampled(interpolateMagma, TABLE_PALETTE_COLORS),
};

const palettes = new Map<PaletteName, Palette>();

/** A palette, computed once. */
export function paletteOf(name: PaletteName): Palette {
  let palette = palettes.get(name);
  if (palette === undefined) {
    const rgb = COLORS[name]();
    const packed = new Uint32Array(rgb.length / RGB_CHANNELS);
    for (let index = 0; index < packed.length; index++) {
      packed[index] = packRgba(
        rgb[index * RGB_CHANNELS],
        rgb[index * RGB_CHANNELS + 1],
        rgb[index * RGB_CHANNELS + 2],
        OPAQUE_ALPHA,
      );
    }
    palette = Object.freeze({ name, rgb, packed });
    palettes.set(name, palette);
  }
  return palette;
}

/**
 * `count` colors of a palette, evenly spread from its first color to its last, as CSS writes them:
 * the stops of a gradient that shows its scale (UI-100).
 */
export function paletteCssColors(name: PaletteName, count: number): string[] {
  const { rgb } = paletteOf(name);
  const size = rgb.length / RGB_CHANNELS;
  return Array.from({ length: count }, (_, stop) => {
    const index = count > 1 ? Math.round((stop * (size - 1)) / (count - 1)) : 0;
    return `rgb(${rgb[index * RGB_CHANNELS]}, ${rgb[index * RGB_CHANNELS + 1]}, ${rgb[index * RGB_CHANNELS + 2]})`;
  });
}
