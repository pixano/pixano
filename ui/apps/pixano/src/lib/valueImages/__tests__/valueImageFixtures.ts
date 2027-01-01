/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/**
 * Files that numpy, libtiff (`tiffcp`), OpenCV and Pillow wrote, for the tests to read as these
 * tools write them, in base64.
 *
 * Each TIFF holds the pixels of `pixelsOf(dtype, height, width)` (`pixels_of`,
 * `tests/datasets/_value_image_files.py`): the server's tests wrote them without compression
 * (`write_tiff`), then each tool wrote them again as `made` says. libtiff wrote them in strips
 * (`-r`, the rows of each) or in tiles of 16 × 16 pixels cut by the image (`-t`), low byte first
 * or high byte first (`-B`), with LZW, Deflate (`zip`) or PackBits, and the predictor after the
 * colon: 2 for horizontal differencing, 3 for the floating-point predictor. Three of them hold
 * the bits of each byte least significant first (`-f lsb2msb`). The codes of the largest one,
 * `uint16LzwTableCleared`, fill the table of LZW, which libtiff then clears. The server's own
 * decoder (`decode`, `src/pixano/datasets/value_images.py`) read back these pixels from every
 * one of them of the seven types that it decodes compressed, as `server` says. It refuses the
 * other four types compressed: libtiff itself read back their pixels (`tiffcp -c none`, then the
 * server's reader).
 *
 * The TIFFs whose data goes on past their numbers were changed after `tiffcp`. `tiffset -s 257 5`
 * cut to its first 5 rows an image of 7, whose first 5 rows hold `pixelsOf(dtype, 5, 7)`, so that
 * a strip holds rows past the image. A strip or a tile "moved to the end" was copied to the end of
 * the file, with the bytes that `made` says after it, or without the last 4 bytes of its zlib
 * stream, and its offset and its byte count rewritten. The server's decoder read back these pixels
 * from each one. The TIFF where 0 is white went through `tiffset -s 262 0`, then `tiffcp`: OpenCV,
 * which the server runs on it, inverts its numbers, and the server's reader of uncompressed TIFFs
 * read back these pixels from the file that `tiffcp` compressed.
 *
 * Each interlaced PNG (Adam7) holds the pixels of `pixelsOf(dtype, height, width)` too. Pillow
 * writes none, so a small encoder of these tests wrote them, each row with one of the five filters
 * of PNG in turn, and their data in as many IDAT chunks as `made` says. Pillow, the server's
 * decoder, read back these pixels from each one, and from each PNG that is not interlaced, which
 * libpng (through OpenCV) and Pillow wrote as `made` says.
 *
 * The PNGs whose rows are filtered with Paeth hold numbers that are no ramp, drawn from numpy's
 * `default_rng([216, seed])`: `random(seed)` draws them uniformly from the whole range of their
 * type, and `smooth(seed)` lays them on a bowl, as a depth map of a wall seen from close, with a
 * little noise. Their seeds were chosen so that in rows of each, Paeth takes the byte up-left of
 * a byte, and the one above it where the two tie: a decoder that takes another gives other
 * numbers. libpng wrote those that are not interlaced through OpenCV, and Pillow with its own
 * choice of filters, as `made` says; ffmpeg wrote the interlaced ones, as neither OpenCV nor
 * Pillow writes any. Pillow read back the `numbers` of each one, OpenCV those of each one that is
 * not interlaced, and the server's decoder Pillow's.
 *
 * The files whose Adler-32 is wrong end the zlib stream of their image data, or of a strip or a
 * tile, with 4 bytes that are not the Adler-32 of the bytes that it gives, right after the
 * Deflate data that gives the last of them, which `made` changed after their writer. zlib reads
 * them there, inside Pillow and libtiff: Pillow, `tiffcp -c none` and the server refuse each one.
 *
 * The PNGs whose last IDAT chunk runs past the end of the file hold the zlib stream of their rows
 * whole, but the length of that chunk says 1000 bytes more than the file holds, and the file ends
 * with the data of the chunk: zlib wrote the stream, and the chunks were written around it by
 * hand. Pillow, the server and the model server read back their `numbers`.
 *
 * The TIFFs whose last strip or tile runs past the end of the file hold the pixels that Pillow
 * wrote without compression, and `tiffcp` wrote again, in strips or in tiles, as `made` says.
 * That strip or tile was then copied to the end of the file, and its offset and its byte count
 * rewritten: its byte count says 1000 bytes more than the file holds. Pillow read back these
 * pixels from each file that `tiffcp` wrote.
 */

import type { PixelType } from "../valueImage";

/** A TIFF or a PNG of `pixelsOf(dtype, height, width)`, and what the server does with it. */
export interface ImageFixture {
  readonly made: string;
  readonly server: string;
  readonly dtype: PixelType;
  readonly height: number;
  readonly width: number;
  readonly base64: string;
}

/** A file and how it was made. */
export interface FileFixture {
  readonly made: string;
  readonly base64: string;
}

/** A PNG of other numbers than `pixelsOf`, with those that Pillow decodes from it. */
export interface NumbersFixture {
  readonly made: string;
  readonly server: string;
  readonly dtype: "uint8" | "uint16";
  readonly height: number;
  readonly width: number;
  readonly base64: string;
  /** The numbers that Pillow decodes from it, row by row, each low byte first, in base64. */
  readonly numbers: string;
}

/** A file that the server refuses, of numbers of `dtype`, and why. */
export interface RefusedFixture {
  readonly made: string;
  readonly server: string;
  readonly dtype: PixelType;
  readonly base64: string;
}

/** The bytes of a fixture. */
export function fixtureBytes(fixture: { readonly base64: string }): Uint8Array {
  return Uint8Array.from(atob(fixture.base64), (character) => character.charCodeAt(0));
}

/** The numbers that Pillow decodes from the PNG of a fixture. */
export function fixtureNumbers(fixture: NumbersFixture): number[] {
  const bytes = fixtureBytes({ base64: fixture.numbers });
  if (fixture.dtype === "uint8") return Array.from(bytes);
  const view = new DataView(bytes.buffer);
  return Array.from({ length: bytes.length / Uint16Array.BYTES_PER_ELEMENT }, (_, index) =>
    view.getUint16(index * Uint16Array.BYTES_PER_ELEMENT, true),
  );
}

/** TIFFs of each of the eleven types, in each compression that the browser decodes. */
export const TIFF_FIXTURES = {
  uint8LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqADgAAACAAAAgIBgQCgYDggEgoFgwGwGAA4HhAIhIJhQKhYLhgMhoNwGABwOh4PiAQv+AgAAMAAABAwABAAAA" +
      "BwAAAAEBAwABAAAABQAAAAIBAwABAAAACAAAAAMBAwABAAAABQAAAAYBAwABAAAAAQAAABEBBAADAAAA1AAAABIB" +
      "AwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAAzgAAABwBAwABAAAAAQAAAFMBAwABAAAA" +
      "AQAAAAAAAAASABIACwAIAAAAGgAAACwAAAA=",
  },
  uint8Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAHyAAAAwOCQWDBGDQmCiKFQ0Zw2FESIQkqxODGaLQU7xmCIiOQMASGRSOSSWTSeUSmVSuWS2TQGABB4g" +
      "GCQWDQYQwODwuCDKFQyDkOHxCClSJxQAmWLxQ7RuIIePQx/oqMQYASeUSmVSuWS2XS+YTGZTOWQEAAAOAQAAAwAA" +
      "AAEAEQAAAQEAAwAAAAEACQAAAQIAAwAAAAEACAAAAQMAAwAAAAEABQAAAQYAAwAAAAEAAQAAARIAAwAAAAEAAQAA" +
      "ARUAAwAAAAEAAQAAARwAAwAAAAEAAQAAAT0AAwAAAAEAAgAAAUIAAwAAAAEAEAAAAUMAAwAAAAEAEAAAAUQABAAA" +
      "AAIAAAEqAUUAAwAAAAIANgA9AVMAAwAAAAEAAQAAAAAAAAAAAAgAAAA+",
  },
  uint8DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAUB4nGNgZGJmYWVj5+Dk4ubh5eMXFBIWERUTl5CUkpaRlZNXUFJWUVVT19DU0tbR1dM3MDQ2MTUzt7C0" +
      "sraxtbN3cHRycXVz9/D08vbx9fMPCAwKDg0Lj4iMio6JjYtPSExKTklLz8jMys7JzcsvKCwqLiktr6isqq6pratv" +
      "aGxqbmlt6+js6u7p7eufMHHS5ClTp01noDMAAJYOKnl4nBNgZGJmYWVj5+Dk4ubh5eNXFBIWERUTl5CUkpaRlZNX" +
      "MFJWUVVT19DU0tbR1dM3MHQ2MTUzt7C0sraxtbN3cHQKcXVz9/D08vbx9fMPCAwKTg0Lj4iMio6JjYtPSExKTilL" +
      "z8jMys7JzcsvKCwqLiltr6isqq6pratvaGxqbmlt+9/Z1d3T29c/YeKkyVOmTpvOQGcAADWdK3AADQEAAAMAAAAB" +
      "ABEAAAEBAAMAAAABAAkAAAECAAMAAAABAAgAAAEDAAMAAAABAAgAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEV" +
      "AAMAAAABAAEAAAEcAAMAAAABAAEAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAAB4gFFAAMAAAAC" +
      "AJwAnAFTAAMAAAABAAEAAAAAAAAAAAAIAAAApA==",
  },
  uint8Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqADAAAAB4nGNgBAN2CAUAAJMAFHic42MEA1EIBQABuQAweJyTYQSBewABvQEADQAAAQMAAQAAAAcAAAABAQMA" +
      "AQAAAAUAAAACAQMAAQAAAAgAAAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAANgAAAASAQMAAQAAAAEA" +
      "AAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAANIAAAAcAQMAAQAAAAEAAAA9AQMAAQAAAAIAAABTAQMA" +
      "AQAAAAEAAAAAAAAADgAOAAwACAAAABYAAAAkAAAA",
  },
  uint8PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAADAGAAECAwQFBgYHCAkKCwwNBg4PEBESExQGFRYXGBkaGwYcHR4fICH/AAwBAAADAAAAAQAHAAABAQAD" +
      "AAAAAQAFAAABAgADAAAAAQAIAAABAwADAAAAAYAFAAABBgADAAAAAQABAAABEQAEAAAAAwAAANIBEgADAAAAAQAB" +
      "AAABFQADAAAAAQABAAABFgADAAAAAQACAAABFwAEAAAAAwAAAMYBHAADAAAAAQABAAABUwADAAAAAQABAAAAAAAA" +
      "AAAAEAAAABAAAAAIAAAACAAAABgAAAAo",
  },
  uint8PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 17,
    base64:
      "SUkqAFYBAAAPAAECAwQFBgcICQoLDA0ODw8REhMUFRYXGBkaGxwdHh8gDyIjJCUmJygpKissLS4vMDEPMzQ1Njc4" +
      "OTo7PD0+P0BBQg9ERUZHSElKS0xNTk9QUVJTD1VWV1hZWltcXV5fYGFiY2QPZmdoaWprbG1ub3BxcnN0dQ93eHl6" +
      "e3x9fn+AgYKDhIWGD4iJiouMjY6PkJGSk5SVlpfxAPEA8QDxAPEA8QDxAA8QAQIDBAUGBwgJCgsMDQ4PDyESExQV" +
      "FhcYGRobHB0eHyAPMiMkJSYnKCkqKywtLi8wMQ9DNDU2Nzg5Ojs8PT4/QEFCD1RFRkdISUpLTE1OT1BRUlMPZVZX" +
      "WFlaW1xdXl9gYWJjZA92Z2hpamtsbW5vcHFyc3R1D4d4eXp7fH1+f4CBgoOEhYYP/4mKi4yNjo+QkZKTlJWWl/EA" +
      "8QDxAPEA8QDxAPEADQAAAQMAAQAAABEAAAABAQMAAQAAAAkAAAACAQMAAQAAAAgAAAADAQMAAQAAAAWAAAAGAQMA" +
      "AQAAAAEAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAcAQMAAQAAAAEAAABCAQMAAQAAABAAAABDAQMAAQAAABAA" +
      "AABEAQQAAgAAAAACAABFAQQAAgAAAPgBAABTAQMAAQAAAAEAAAAAAAAApwAAAKcAAAAIAAAArwAAAA==",
  },
  int8LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "int8",
    height: 5,
    width: 7,
    base64:
      "SUkqADgAAACAIAAgIBgQCgYDggEgoFgwGwGAA4HhAIhIJhQKhYLhgMhoNwGABwOh4PiAQn+AgAAMAAABAwABAAAA" +
      "BwAAAAEBAwABAAAABQAAAAIBAwABAAAACAAAAAMBAwABAAAABQAAAAYBAwABAAAAAQAAABEBBAADAAAA1AAAABIB" +
      "AwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAAzgAAABwBAwABAAAAAQAAAFMBAwABAAAA" +
      "AgAAAAAAAAASABIACwAIAAAAGgAAACwAAAA=",
  },
  int8Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int8",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAH6AIBAgGCQWDQYIweFQYRQuHDOHQsiRGFFWKQczReDHeNQVER2CACRSOSSWTSeUSmVSuWS2XSeAgIAE" +
      "HiAYJBYNBhDA4PC4IMoVDIOQ4fEIKVInFACZYvFDtG4gh49DD+CoxBgBJ5RKZVK5ZLZdL5hMZlM5ZAQAAA4BAAAD" +
      "AAAAAQARAAABAQADAAAAAQAJAAABAgADAAAAAQAIAAABAwADAAAAAQAFAAABBgADAAAAAQABAAABEgADAAAAAQAB" +
      "AAABFQADAAAAAQABAAABHAADAAAAAQABAAABPQADAAAAAQACAAABQgADAAAAAQAQAAABQwADAAAAAQAQAAABRAAE" +
      "AAAAAgAAASwBRQADAAAAAgA4AD0BUwADAAAAAQACAAAAAAAAAAAACAAAAEA=",
  },
  int8DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int8",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAUB4nGtgZGJmYWVj5+Dk4ubh5eMXFBIWERUTl5CUkpaRlZNXUFJWUVVT19DU0tbR1dM3MDQ2MTUzt7C0" +
      "sraxtbN3cHRycXVz9/D08vbx9fMPCAwKDg0Lj4iMio6JjYtPSExKTklLz8jMys7JzcsvKCwqLiktr6isqq6pratv" +
      "aGxqbmlt6+js6u7p7eufMHHS5ClTp01noDMAABYdKvl4nBNgZGJmYWVj5+Dk4ubh5eNXFBIWERUTl5CUkpaRlZNX" +
      "MFJWUVVT19DU0tbR1dM3MHQ2MTUzt7C0sraxtbN3cHQKcXVz9/D08vbx9fMPCAwKTg0Lj4iMio6JjYtPSExKTilL" +
      "z8jMys7JzcsvKCwqLiltr6isqq6pratvaGxqbmltq+/s6u7p7eufMHHS5ClTp01noDMAAPWOKvAADQEAAAMAAAAB" +
      "ABEAAAEBAAMAAAABAAkAAAECAAMAAAABAAgAAAEDAAMAAAABAAgAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEV" +
      "AAMAAAABAAEAAAEcAAMAAAABAAEAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAAB4gFFAAMAAAAC" +
      "AJwAnAFTAAMAAAABAAIAAAAAAAAAAAAIAAAApA==",
  },
  int8Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "int8",
    height: 5,
    width: 7,
    base64:
      "SUkqADIAAAB4nGtoZAQBdjDJCAAOEwEUeJzjYwQDUQgFAAG5ADB4nJNhBIE4AAE9AIANAAABAwABAAAABwAAAAEB" +
      "AwABAAAABQAAAAIBAwABAAAACAAAAAMBAwABAAAACAAAAAYBAwABAAAAAQAAABEBBAADAAAA2gAAABIBAwABAAAA" +
      "AQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAA1AAAABwBAwABAAAAAQAAAD0BAwABAAAAAgAAAFMB" +
      "AwABAAAAAgAAAAAAAAAQAA4ADAAIAAAAGAAAACYAAAA=",
  },
  int8PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "int8",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAADAGgAECAwQFBgYHCAkKCwwNBg4PEBESExQGFRYXGBkaGwYcHR4fICF/AAwBAAADAAAAAQAHAAABAQAD" +
      "AAAAAQAFAAABAgADAAAAAQAIAAABAwADAAAAAYAFAAABBgADAAAAAQABAAABEQAEAAAAAwAAANIBEgADAAAAAQAB" +
      "AAABFQADAAAAAQABAAABFgADAAAAAQACAAABFwAEAAAAAwAAAMYBHAADAAAAAQABAAABUwADAAAAAQACAAAAAAAA" +
      "AAAAEAAAABAAAAAIAAAACAAAABgAAAAo",
  },
  int8PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int8",
    height: 9,
    width: 17,
    base64:
      "SUkqAFYBAAAPgAECAwQFBgcICQoLDA0ODw8REhMUFRYXGBkaGxwdHh8gDyIjJCUmJygpKissLS4vMDEPMzQ1Njc4" +
      "OTo7PD0+P0BBQg9ERUZHSElKS0xNTk9QUVJTD1VWV1hZWltcXV5fYGFiY2QPZmdoaWprbG1ub3BxcnN0dQ93eHl6" +
      "e3x9fn+AgYKDhIWGD4iJiouMjY6PkJGSk5SVlpfxAPEA8QDxAPEA8QDxAA8QAQIDBAUGBwgJCgsMDQ4PDyESExQV" +
      "FhcYGRobHB0eHyAPMiMkJSYnKCkqKywtLi8wMQ9DNDU2Nzg5Ojs8PT4/QEFCD1RFRkdISUpLTE1OT1BRUlMPZVZX" +
      "WFlaW1xdXl9gYWJjZA92Z2hpamtsbW5vcHFyc3R1D4d4eXp7fH1+f4CBgoOEhYYPf4mKi4yNjo+QkZKTlJWWl/EA" +
      "8QDxAPEA8QDxAPEADQAAAQMAAQAAABEAAAABAQMAAQAAAAkAAAACAQMAAQAAAAgAAAADAQMAAQAAAAWAAAAGAQMA" +
      "AQAAAAEAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAcAQMAAQAAAAEAAABCAQMAAQAAABAAAABDAQMAAQAAABAA" +
      "AABEAQQAAgAAAAACAABFAQQAAgAAAPgBAABTAQMAAQAAAAIAAAAAAAAApwAAAKcAAAAIAAAArwAAAA==",
  },
  uint16LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAF4AAACAAAAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AQEgAOAAPAAQAARAASAATAAUAAVAAWAAXAA" +
      "YAAZAAaAAbAEBIAHAAHQAHgAHwAIAAIQA/3/AQwAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAA" +
      "AwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMAAAD6AAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEA" +
      "AAACAAAAFwEDAAMAAAD0AAAAHAEDAAEAAAABAAAAUwEDAAEAAAABAAAAAAAAACIAIgASAAgAAAAqAAAATAAAAA==",
  },
  uint16Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAALCAACBAEAQSDQWEQeFQmGBGGQuIQ+JCKJRGLRIZxWNReDkSNx+LlWQSOFmaSSeCHeUSdESuOQiBTGZT" +
      "OaTWbTecTmdTueT2fT+gUGhTyAiAAAIP94gAAwaEQeFQmGQuFiGCQ2JQ6JwgZRGKRmKxQhxiNx+KFSPRqSRUyyOQ" +
      "Sk7SiSy2EIeWSmSP9/gBFTKcACdTueT2fT+gUGhUOiUWjUekUmlUumUWAgAADgEAAAMAAAABABEAAAEBAAMAAAAB" +
      "AAkAAAECAAMAAAABABAAAAEDAAMAAAABAAUAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEc" +
      "AAMAAAABAAEAAAE9AAMAAAABAAIAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAABXgFFAAMAAAAC" +
      "AE4AWQFTAAMAAAABAAEAAAAAAAAAAAAIAAAAVg==",
  },
  uint16DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAbh4nN3BhzIQAAAA0Cdb4RAi65CsxMnezq4Ih4yMOLRQOFuRHMmI8Lv+o/cQ4J5AQYKFCBUmXIT7HogU" +
      "JVqMWHEeipcg0SNJkj2WIlWadBkyZcn2RI6ncuXJV6DQM0WeK1ai1AtlylWoVKVajVp16jVo1KRZi1Zt2nXo1OWl" +
      "V17r1uONXn36DRg05K1hI0aNeWfchElT3ps2Y9aceR989MlnXyxYtOSrb5atWLVm3YZNW7bt2PXdD3v2/XTgl0NH" +
      "jv124o9TZ85d+OvSlX+u3bj1n7sDAbMqeXic3cGHMhAAAADQl5JEOEnZOVSI4oxk62yScUaZxZFNdJSZdbKzPlf/" +
      "4T0RdwS4655A9wV5INhDIUI9Eiac5EiPRXki2lPPxIgVJ16CREmek5siVZoXXnolXYZMr2XJ9sZbOXzIk69AoXeK" +
      "vFesRKky5SpUqqKjWo1adeo1aNSk2UctPmnVpp2RTl269fjsi159+g0YNOSrb4b5OWrMd+MmTJoybcasOfN+WLDI" +
      "3pJlv/y2YtWadRs2/bFl245dNzf7/jpw6MixE6fO/HPuwqUr1267/2buLG8ADQEAAAMAAAABABEAAAEBAAMAAAAB" +
      "AAkAAAECAAMAAAABABAAAAEDAAMAAAABAAgAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEc" +
      "AAMAAAABAAEAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAACWgFFAAMAAAACANcA2QFTAAMAAAAB" +
      "AAEAAAAAAAAAAAAIAAAA3w==",
  },
  uint16Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqADQAAAB4nGNgYESC7Cg8AAEmABR4nONjYESCoig8AANyADB4nJNhYITDe/8BBHkB/w0AAAEDAAEAAAAHAAAA" +
      "AQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEQEEAAMAAADcAAAAEgEDAAEA" +
      "AAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMAAADWAAAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAA" +
      "UwEDAAEAAAABAAAAAAAAAA8ADwAOAAgAAAAXAAAAJgAAAA==",
  },
  uint16PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAFL+AAoBAAIAAwAEAAUABg0ABwAIAAkACgALAAwADQ0ADgAPABAAEQASABMAFA0AFQAWABcAGAAZABoA" +
      "GwsAHAAdAB4AHwAgACH//wAMAQAAAwAAAAEABwAAAQEAAwAAAAEABQAAAQIAAwAAAAEAEAAAAQMAAwAAAAGABQAA" +
      "AQYAAwAAAAEAAQAAAREABAAAAAMAAAD0ARIAAwAAAAEAAQAAARUAAwAAAAEAAQAAARYAAwAAAAEAAgAAARcABAAA" +
      "AAMAAADoARwAAwAAAAEAAQAAAVMAAwAAAAEAAQAAAAAAAAAAAB0AAAAeAAAADwAAAAgAAAAlAAAAQw==",
  },
  uint16PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 17,
    base64:
      "SUkqAHYCAAD/AB0BAAIAAwAEAAUABgAHAAgACQAKAAsADAANAA4ADwAfEQASABMAFAAVABYAFwAYABkAGgAbABwA" +
      "HQAeAB8AIAAfIgAjACQAJQAmACcAKAApACoAKwAsAC0ALgAvADAAMQAfMwA0ADUANgA3ADgAOQA6ADsAPAA9AD4A" +
      "PwBAAEEAQgAfRABFAEYARwBIAEkASgBLAEwATQBOAE8AUABRAFIAUwAfVQBWAFcAWABZAFoAWwBcAF0AXgBfAGAA" +
      "YQBiAGMAZAAfZgBnAGgAaQBqAGsAbABtAG4AbwBwAHEAcgBzAHQAdQAfdwB4AHkAegB7AHwAfQB+AH8AgACBAIIA" +
      "gwCEAIUAhgAfiACJAIoAiwCMAI0AjgCPAJAAkQCSAJMAlACVAJYAlwDhAOEA4QDhAOEA4QDhAB8QAAEAAgADAAQA" +
      "BQAGAAcACAAJAAoACwAMAA0ADgAPAB8hABIAEwAUABUAFgAXABgAGQAaABsAHAAdAB4AHwAgAB8yACMAJAAlACYA" +
      "JwAoACkAKgArACwALQAuAC8AMAAxAB9DADQANQA2ADcAOAA5ADoAOwA8AD0APgA/AEAAQQBCAB9UAEUARgBHAEgA" +
      "SQBKAEsATABNAE4ATwBQAFEAUgBTAB9lAFYAVwBYAFkAWgBbAFwAXQBeAF8AYABhAGIAYwBkAB92AGcAaABpAGoA" +
      "awBsAG0AbgBvAHAAcQByAHMAdAB1AB+HAHgAeQB6AHsAfAB9AH4AfwCAAIEAggCDAIQAhQCGAP//HYkAigCLAIwA" +
      "jQCOAI8AkACRAJIAkwCUAJUAlgCXAOEA4QDhAOEA4QDhAOEADQAAAQMAAQAAABEAAAABAQMAAQAAAAkAAAACAQMA" +
      "AQAAABAAAAADAQMAAQAAAAWAAAAGAQMAAQAAAAEAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAcAQMAAQAAAAEA" +
      "AABCAQMAAQAAABAAAABDAQMAAQAAABAAAABEAQQAAgAAACADAABFAQQAAgAAABgDAABTAQMAAQAAAAEAAAAAAAAA" +
      "NwEAADcBAAAIAAAAPwEAAA==",
  },
  int16LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqAF4AAACAABAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AQEgAOAAPAAQAARAASAATAAUAAVAAWAAXAA" +
      "YAAZAAaAAbAEBIAHAAHQAHgAHwAIAAIQA/z/AQwAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAA" +
      "AwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMAAAD6AAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEA" +
      "AAACAAAAFwEDAAMAAAD0AAAAHAEDAAEAAAABAAAAUwEDAAEAAAACAAAAAAAAACIAIgASAAgAAAAqAAAATAAAAA==",
  },
  int16Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int16",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAALKAIAAIAAgCCweDQmEQuFQ0Iw2GRGIRMRROJReJjOLRuMQgiRyQRgqyGSQwzSWUQU7ymUIiWR2EgCZT" +
      "OaTWbTecTmdTueT2fT+gUGhUOiT2AoAAAg/3iAADBoRB4VCYZC4WIYJDYlDonCBlEYpGYrFCHGI3H4oVI9GpJFTL" +
      "I5BKTtKJLLYQh5ZKZIf3+gEVMpwAJ1O55PZ9P6BQaFQ6JRaNR6RSaVS6ZRYCAAAOAQAAAwAAAAEAEQAAAQEAAwAA" +
      "AAEACQAAAQIAAwAAAAEAEAAAAQMAAwAAAAEABQAAAQYAAwAAAAEAAQAAARIAAwAAAAEAAQAAARUAAwAAAAEAAQAA" +
      "ARwAAwAAAAEAAQAAAT0AAwAAAAEAAgAAAUIAAwAAAAEAEAAAAUMAAwAAAAEAEAAAAUQABAAAAAIAAAFgAUUAAwAA" +
      "AAIAUABZAVMAAwAAAAEAAgAAAAAAAAAAAAgAAABY",
  },
  int16DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int16",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAbx4nN3BBzMWAAAA0JeRzZWQ7ahQFFeUjHBWyT4rI9FZGYmu7M/ImVnh7/Y/vBfgjiDBQoS6K0y4CJGi" +
      "RIsRK84998V7IEGiJA8lS5EqTboMmbJky/HIY0/kypPvqWcKFHruhSLFXnqlRKnX3ijzVrkKlaq8U61GrTr1GjRq" +
      "8t4HzT5q0apNuw6dunTr0atPv08GDBoy7LMRX4wa89W4CZOmTPtmxqw5875b8MOiJT/98tuyFavWrNuwKWDLth27" +
      "/tiz78ChI8dO/HXqzLkLl/65cu3GLfcfAcIq+Xic3cGHMhAAAADQl5JEOElZyaFCFGckW2eTjDPKLI5soqPsebKy" +
      "P1f/4T0RdwS4655A9wV5INhDIUI9EiacpEiPRXki2lPPxIgVJ16C5xK9ICdZilQvvfJamnQZ3siU5a13svmYK0++" +
      "Au8V+qBIsRKlypSrUEl7lWo1atWp16BRk0+afdaiVRvDHTp16fbFVz169ek3YNA33w3xa8SoH8aMmzBpyrQZs+b8" +
      "NG+BvUVLfvtj2YpVa9Zt2LRl245dazf7/jpw6MixE/+cOnPuwqUr1267/+bfK+8AAA0BAAADAAAAAQARAAABAQAD" +
      "AAAAAQAJAAABAgADAAAAAQAQAAABAwADAAAAAQAIAAABBgADAAAAAQABAAABEgADAAAAAQABAAABFQADAAAAAQAB" +
      "AAABHAADAAAAAQABAAABQgADAAAAAQAQAAABQwADAAAAAQAQAAABRAAEAAAAAgAAAl4BRQADAAAAAgDaANkBUwAD" +
      "AAAAAQACAAAAAAAAAAAACAAAAOI=",
  },
  int16Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqADoAAAB4nGNoYGxgZIBBdgZGJAgAGyYBFHic42NgRIKiKDwAA3IAMHick2FghMN79QAD+QF/AA0AAAEDAAEA" +
      "AAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEQEEAAMAAADiAAAA" +
      "EgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMAAADcAAAAHAEDAAEAAAABAAAAPQEDAAEA" +
      "AAACAAAAUwEDAAEAAAACAAAAAAAAABQADwAOAAgAAAAcAAAAKwAAAA==",
  },
  int16PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAFQNgAAAAQACAAMABAAFAAYNAAcACAAJAAoACwAMAA0NAA4ADwAQABEAEgATABQNABUAFgAXABgAGQAa" +
      "ABsNABwAHQAeAB8AIAAhf/8AAAwBAAADAAAAAQAHAAABAQADAAAAAQAFAAABAgADAAAAAQAQAAABAwADAAAAAYAF" +
      "AAABBgADAAAAAQABAAABEQAEAAAAAwAAAPYBEgADAAAAAQABAAABFQADAAAAAQABAAABFgADAAAAAQACAAABFwAE" +
      "AAAAAwAAAOoBHAADAAAAAQABAAABUwADAAAAAQACAAAAAAAAAAAAHgAAAB4AAAAPAAAACAAAACYAAABE",
  },
  int16PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int16",
    height: 9,
    width: 17,
    base64:
      "SUkqAHYCAAAfAIABAAIAAwAEAAUABgAHAAgACQAKAAsADAANAA4ADwAfEQASABMAFAAVABYAFwAYABkAGgAbABwA" +
      "HQAeAB8AIAAfIgAjACQAJQAmACcAKAApACoAKwAsAC0ALgAvADAAMQAfMwA0ADUANgA3ADgAOQA6ADsAPAA9AD4A" +
      "PwBAAEEAQgAfRABFAEYARwBIAEkASgBLAEwATQBOAE8AUABRAFIAUwAfVQBWAFcAWABZAFoAWwBcAF0AXgBfAGAA" +
      "YQBiAGMAZAAfZgBnAGgAaQBqAGsAbABtAG4AbwBwAHEAcgBzAHQAdQAfdwB4AHkAegB7AHwAfQB+AH8AgACBAIIA" +
      "gwCEAIUAhgAfiACJAIoAiwCMAI0AjgCPAJAAkQCSAJMAlACVAJYAlwDhAOEA4QDhAOEA4QDhAB8QAAEAAgADAAQA" +
      "BQAGAAcACAAJAAoACwAMAA0ADgAPAB8hABIAEwAUABUAFgAXABgAGQAaABsAHAAdAB4AHwAgAB8yACMAJAAlACYA" +
      "JwAoACkAKgArACwALQAuAC8AMAAxAB9DADQANQA2ADcAOAA5ADoAOwA8AD0APgA/AEAAQQBCAB9UAEUARgBHAEgA" +
      "SQBKAEsATABNAE4ATwBQAFEAUgBTAB9lAFYAVwBYAFkAWgBbAFwAXQBeAF8AYABhAGIAYwBkAB92AGcAaABpAGoA" +
      "awBsAG0AbgBvAHAAcQByAHMAdAB1AB+HAHgAeQB6AHsAfAB9AH4AfwCAAIEAggCDAIQAhQCGAB//f4kAigCLAIwA" +
      "jQCOAI8AkACRAJIAkwCUAJUAlgCXAOEA4QDhAOEA4QDhAOEADQAAAQMAAQAAABEAAAABAQMAAQAAAAkAAAACAQMA" +
      "AQAAABAAAAADAQMAAQAAAAWAAAAGAQMAAQAAAAEAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAcAQMAAQAAAAEA" +
      "AABCAQMAAQAAABAAAABDAQMAAQAAABAAAABEAQQAAgAAACADAABFAQQAAgAAABgDAABTAQMAAQAAAAIAAAAAAAAA" +
      "NwEAADcBAAAIAAAAPwEAAA==",
  },
  int32LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "int32",
    height: 5,
    width: 7,
    base64:
      "SUkqAGYAAACAACBIAAwIAAKDAODASDAWDAaDAeDAiDAmDAqDAuDAyDA2DQGAA4AQMHwMABCDBGDBKDBODBSDBWDB" +
      "aDBeDBiDBmDBqDBuDQGABwAQMOwMAB6DB+DCCDCGDP+IH+AgDAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMA" +
      "AQAAACAAAAADAQMAAQAAAAUAAAAGAQMAAQAAAAEAAAARAQQAAwAAAAIBAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEA" +
      "AAAWAQMAAQAAAAIAAAAXAQMAAwAAAPwAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAIAAAAAAAAAJAAkABYACAAAACwA" +
      "AABQAAAA",
  },
  int32Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int32",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAARCAIAAQOBAAAwODQiDwOFwmGQqIQ+JQ6KQ2LQgIxGKxqLxOOxuPRyECKRSGTSCUR+VQgZyWUy6VyeYg" +
      "AiTCbTKby+BlWczOfT2NGagTiiTqUHeh0af0WGoik0ulTmEVOqVWrVesVmtVuuV2vV+wWGxWOyWWzWe0Wm1Wu2Vy" +
      "AoAAIEEH/BXjAgAAYRCoFDITC4hDYjD4lFYpF4cIYK/4PFodH4nII9IZJFhlG47GJLKpHLZZLyHKJXIpfNJtM4QV" +
      "JlLpvPJxPoEZZ3NZ/RKBLztQ57RqZS5oh6VRadUpCf42gIEiqpR6nR4RX7BYbFY7JZbNZ7RabVa7Zbbdb7hcblc7" +
      "pdbtd7xaICAADgEAAAMAAAABABEAAAEBAAMAAAABAAkAAAECAAMAAAABACAAAAEDAAMAAAABAAUAAAEGAAMAAAAB" +
      "AAEAAAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEcAAMAAAABAAEAAAE9AAMAAAABAAIAAAFCAAMAAAABABAAAAFD" +
      "AAMAAAABABAAAAFEAAQAAAACAAABvgFFAAMAAAACAH0AiwFTAAMAAAABAAIAAAAAAAAAAAAIAAAAhQ==",
  },
  int32DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int32",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAgx4nO3DhzIQAAAAUCIzOSGzOCMjFWeUWZxVNqcIDZw9Es6OMs5INOR3vesv3PXu3k7AP4HeMMhgbxpi" +
      "qGGGG2Gkt4zyttHGeMdY44z3rgkmmmSyKaZ6z/ummW6GmWaZ7QNzzDXPfB9a4CMf+8RCiyy2xFLLfOozy62w0iqr" +
      "rfG5L6y1znobbLTJZl/6yhZbbbPdDjvtstsee33tG/vs960DDjrkO9/7wY8OO+KoY4474aRTTjvjrHPO+8kFP7vo" +
      "ksuuuOqa62646ZZf3HbHr35z1z33PfDQI4898bun/vDMc3/6y9/+8cK/Xgb8d61dAdj9Kvl4nO3LaTOWYRyH4Vu2" +
      "LNEUZSk0LZYWMVG2CiMhu2mlsg2VJVFDiRCmIkXp4z4O7k9hpv/McV4vrvkFQXA8KgiCI0QTQyxxxHOUBBJJIplj" +
      "pJAaHNy5E3KSNNI5xWkyyCSLbM5wlhxyyQv3peflAhe5RD4FFFLEZa5wlWsUc52ScF9/Q8oo5ya3qKCSKqqp4TZ3" +
      "uEstdeG+p0Hu0ch9mmimhQe00kY7HXTSRXe4H34oj3jME57yjF76eM4LXtLPAIMMhfsPIzLKK17zhjHGmWCSt0zx" +
      "jmlmeB/u12dljo98Yp7PLLDIF5ZYZoWvrLK2/x+JRL55v/ODDTb5yRa/+M02O/zhL7v8C/7fYb89w7Et7QAADQEA" +
      "AAMAAAABABEAAAEBAAMAAAABAAkAAAECAAMAAAABACAAAAEDAAMAAAABAAgAAAEGAAMAAAABAAEAAAESAAMAAAAB" +
      "AAEAAAEVAAMAAAABAAEAAAEcAAMAAAABAAEAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAACrgFF" +
      "AAMAAAACAPMBEAFTAAMAAAABAAIAAAAAAAAAAAAIAAAA+w==",
  },
  int32Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "int32",
    height: 5,
    width: 7,
    base64:
      "SUkqAEIAAAB4nGNgYGhghGAGdMyORQyGATVMARR4nONjYGBgxIFF8cgBAAbkADB4nJNhYGBgxILv/f9fDwAMbgN9" +
      "DQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAACAAAAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQA" +
      "AwAAAOoAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAOQAAAAcAQMAAQAAAAEA" +
      "AAA9AQMAAQAAAAIAAABTAQMAAQAAAAIAAAAAAAAAFQASABMACAAAAB0AAAAvAAAA",
  },
  int32PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "int32",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAJIAgPsAAAH+AAAC/gAAA/4AAAT+AAAF/gAABv4AAAf+AAAI/gAACf4AAAr+AAAL/gAADP4AAA3+AAAO" +
      "/gAAD/4AABD+AAAR/gAAEv4AABP+AAAU/gAAFf4AABb+AAAX/gAAGP4AABn+AAAa/gAAG/4AABz+AAAd/gAAHv4A" +
      "AB/+AAAg/gABIX/+/wAADAEAAAMAAAABAAcAAAEBAAMAAAABAAUAAAECAAMAAAABACAAAAEDAAMAAAABgAUAAAEG" +
      "AAMAAAABAAEAAAERAAQAAAADAAABNAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEWAAMAAAABAAIAAAEXAAQAAAAD" +
      "AAABKAEcAAMAAAABAAEAAAFTAAMAAAABAAIAAAAAAAAAAAA2AAAAOAAAABsAAAAIAAAAPgAAAHY=",
  },
  int32PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int32",
    height: 9,
    width: 17,
    base64:
      "SUkqAKIEAAD+AAGAAf4AAAL+AAAD/gAABP4AAAX+AAAG/gAAB/4AAAj+AAAJ/gAACv4AAAv+AAAM/gAADf4AAA7+" +
      "AAAP/gAAEf4AABL+AAAT/gAAFP4AABX+AAAW/gAAF/4AABj+AAAZ/gAAGv4AABv+AAAc/gAAHf4AAB7+AAAf/gAA" +
      "IP4AACL+AAAj/gAAJP4AACX+AAAm/gAAJ/4AACj+AAAp/gAAKv4AACv+AAAs/gAALf4AAC7+AAAv/gAAMP4AADH+" +
      "AAAz/gAANP4AADX+AAA2/gAAN/4AADj+AAA5/gAAOv4AADv+AAA8/gAAPf4AAD7+AAA//gAAQP4AAEH+AABC/gAA" +
      "RP4AAEX+AABG/gAAR/4AAEj+AABJ/gAASv4AAEv+AABM/gAATf4AAE7+AABP/gAAUP4AAFH+AABS/gAAU/4AAFX+" +
      "AABW/gAAV/4AAFj+AABZ/gAAWv4AAFv+AABc/gAAXf4AAF7+AABf/gAAYP4AAGH+AABi/gAAY/4AAGT+AABm/gAA" +
      "Z/4AAGj+AABp/gAAav4AAGv+AABs/gAAbf4AAG7+AABv/gAAcP4AAHH+AABy/gAAc/4AAHT+AAB1/gAAd/4AAHj+" +
      "AAB5/gAAev4AAHv+AAB8/gAAff4AAH7+AAB//gAAgP4AAIH+AACC/gAAg/4AAIT+AACF/gAAhv4AAIj+AACJ/gAA" +
      "iv4AAIv+AACM/gAAjf4AAI7+AACP/gAAkP4AAJH+AACS/gAAk/4AAJT+AACV/gAAlv4AAJf+AMEAwQDBAMEAwQDB" +
      "AMEAABD+AAAB/gAAAv4AAAP+AAAE/gAABf4AAAb+AAAH/gAACP4AAAn+AAAK/gAAC/4AAAz+AAAN/gAADv4AAA/+" +
      "AAAh/gAAEv4AABP+AAAU/gAAFf4AABb+AAAX/gAAGP4AABn+AAAa/gAAG/4AABz+AAAd/gAAHv4AAB/+AAAg/gAA" +
      "Mv4AACP+AAAk/gAAJf4AACb+AAAn/gAAKP4AACn+AAAq/gAAK/4AACz+AAAt/gAALv4AAC/+AAAw/gAAMf4AAEP+" +
      "AAA0/gAANf4AADb+AAA3/gAAOP4AADn+AAA6/gAAO/4AADz+AAA9/gAAPv4AAD/+AABA/gAAQf4AAEL+AABU/gAA" +
      "Rf4AAEb+AABH/gAASP4AAEn+AABK/gAAS/4AAEz+AABN/gAATv4AAE/+AABQ/gAAUf4AAFL+AABT/gAAZf4AAFb+" +
      "AABX/gAAWP4AAFn+AABa/gAAW/4AAFz+AABd/gAAXv4AAF/+AABg/gAAYf4AAGL+AABj/gAAZP4AAHb+AABn/gAA" +
      "aP4AAGn+AABq/gAAa/4AAGz+AABt/gAAbv4AAG/+AABw/gAAcf4AAHL+AABz/gAAdP4AAHX+AACH/gAAeP4AAHn+" +
      "AAB6/gAAe/4AAHz+AAB9/gAAfv4AAH/+AACA/gAAgf4AAIL+AACD/gAAhP4AAIX+AACG/gD+/wF/if4AAIr+AACL" +
      "/gAAjP4AAI3+AACO/gAAj/4AAJD+AACR/gAAkv4AAJP+AACU/gAAlf4AAJb+AACX/gDBAMEAwQDBAMEAwQDBAA0A" +
      "AAEDAAEAAAARAAAAAQEDAAEAAAAJAAAAAgEDAAEAAAAgAAAAAwEDAAEAAAAFgAAABgEDAAEAAAABAAAAEgEDAAEA" +
      "AAABAAAAFQEDAAEAAAABAAAAHAEDAAEAAAABAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAABMBQAA" +
      "RQEEAAIAAABEBQAAUwEDAAEAAAACAAAAAAAAAE0CAABNAgAACAAAAFUCAAA=",
  },
  float32LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAHQAAACAP9/n9/gAAIAfwYAECDECGQeHqCHsCHuCHgAgwYIRkACCODCOECOFAgwEgAAABgIMCOEFACAhCIhC" +
      "QhCYhCghCohCwhC4hDAhDIhDQhDYIMBAgAAADgIMCdEFADwhD4hAAIUCAhCf7/P5/gIMAAABAwABAAAABwAAAAEB" +
      "AwABAAAABQAAAAIBAwABAAAAIAAAAAMBAwABAAAABQAAAAYBAwABAAAAAQAAABEBBAADAAAAEAEAABIBAwABAAAA" +
      "AQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAACgEAABwBAwABAAAAAQAAAFMBAwABAAAAAwAAAAAA" +
      "AAArACcAGgAIAAAAMwAAAFoAAAA=",
  },
  float32Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAayAP8/v9/kAAAAAgBAQcAQaDw4ACCGRKDxSIwwIRiNQeMxyNgCOkFEQwESSTQeSyiTgCUyyVy2YS+Tk" +
      "KWgSGTaDzgATqeTefTmfzugz2gAAhEyh0mi0Kl0SmU+nAKGVKjSOD1QAVitVOuVeu1mv1uvWOwUZVWG0WSxWW2Wu" +
      "3V0hMy02252+1XW4O68Xe+XSDwm/wzAQjBYUAEOW4PFYbCYHHY3IYvH5LIQzLZfMZnNZvOZ3PZ/QaHRaPSaXTafU" +
      "anVavWa3Xa/QwECAEFAAAAP6CQSBwQgQeFwQQQeHw6IQcIRSLQSKxiLgCMkICQR/oyDgiRyWCSSTyYASiVyqWS+X" +
      "QQhEiQMSDx+CTgATqeTefTmfzugz2gAAhIaQMqh0ui0Km0SnVGdAKD1SjKiQOKq1uCVYAV6wVyv2Kw12yTKlAB/1" +
      "qzW2x26y2+5XG6VwhOys2e4Xq53y620hgeQOm/YW9wQAwfE4jFY3GAA/n9/v9hokAYnF5fHZrH5zPZnQZvQ52D6X" +
      "TafUanVavWa3Xa/YbHZbPabXbbfcbndbveb3fbCAgAAADgEAAAMAAAABABEAAAEBAAMAAAABAAkAAAECAAMAAAAB" +
      "ACAAAAEDAAMAAAABAAUAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEcAAMAAAABAAEAAAE9" +
      "AAMAAAABAAIAAAFCAAMAAAABABAAAAFDAAMAAAABABAAAAFEAAQAAAACAAACWgFFAAMAAAACAMkA2gFTAAMAAAAB" +
      "AAMAAAAAAAAAAAAIAAAA0Q==",
  },
  float32DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAoJ4nO3Rv0tXURgH4KOllKb2w7TBwcGhwcHBwUHQ+95GB4eGBgcHBweHBgcHwQiHEIkQiRAJERGJiBAJ" +
      "kRAREQcJiZCIkBCRcBAJiQjx6/P9MwQPPJfD5d73vO/nFEYKhY5nKXUmPDqL+xnW+JVS5n12m0Za8E3WTS9PecEr" +
      "3uC/bIGPLKNGtsUO3ynW+80J/1IKteMGt3BG1PKABpwXTTykGWdHK220o494RBf6icc8oQe9RR/9DKDPGGSIYcwY" +
      "zxlF/zHGOC8xS0wwyWvMFVNM8xYzxixzzPOO93zA3LHIEp+QQazwmVXkEetssIlsYpsvyCi+8o1d5BU/+Mkesot9" +
      "DjhEjnHEMfKMP5zyl2K2/znjPKVcznkJpVzjOmWUI//8JhVU4i7yKqqpwb3kd7jLPdxRfp866tPVuuTrAhuRbil4" +
      "nO3Nv0vUcRzH8U91JpXmz8rBwcHBocHBwUHw7nMOjg4ODQ4ODQ4ODg4OgYeIQ4SIiIiIHCLiICISIRJxSIQ0iETI" +
      "ESJHhIg4SIiIiPr4/hlBb76PD6/lyTeTCy7X6Un7yJGnQImQCaGaJlpJ00M/Q5mYSvope448q2ywRYFd9ilS4oRz" +
      "rggxdid9RfQP6mmgkSaaaeE1rbTRTgdpumKcSPoeu5c39NHPWwYYZIhhRnhHjjHGY1xN+vf2ByaZYpoZZpljngUW" +
      "ybPEMisxfk/6NXudDTb5yCe22OYzXyiww1e+sRvjWdLv2fv84CcHFPnFIUeU+M0fjjnhNGbLk/7c/ssFl1xxzQ23" +
      "hGwID3jII1KU8Tg7Onp3F8IT+ynPqKCS51RRTQ211FHPC17yKhv+3z9995qobZAAAA0BAAADAAAAAQARAAABAQAD" +
      "AAAAAQAJAAABAgADAAAAAQAgAAABAwADAAAAAQAIAAABBgADAAAAAQABAAABEgADAAAAAQABAAABFQADAAAAAQAB" +
      "AAABHAADAAAAAQABAAABQgADAAAAAQAQAAABQwADAAAAAQAQAAABRAAEAAAAAgAAAyQBRQADAAAAAgFBATgBUwAD" +
      "AAAAAQADAAAAAAAAAAAACAAAAUk=",
  },
  float32Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAFoAAAB4nPv/v/4/IwODAwNDAwOYAmMFKH7gAKEFMDAAIMEGjnicY2BIcGRgEGCAYA40vMIRUwyCAUYWAft4" +
      "nGNgeODIwMDBgIpZGP7/r7YFACd5A/wADQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAACAAAAADAQMA" +
      "AQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAAAIBAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIA" +
      "AAAXAQMAAwAAAPwAAAAcAQMAAQAAAAEAAAA9AQMAAQAAAAIAAABTAQMAAQAAAAMAAAAAAAAAIAAZABgACAAAACgA" +
      "AABBAAAA",
  },
  float32PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAJoI/3///z+AAABA/gD/QP8ACUCAAABAoAAAQMD/AARA4AAAQf4AEUEQAABBIAAAQTAAAEFAAABBUP8A" +
      "GUFgAABBcAAAQYAAAEGIAABBkAAAQZgAAEGg/wAZQagAAEGwAABBuAAAQcAAAEHIAABB0AAAQdj/ABBB4AAAQegA" +
      "AEHwAABB+AAAQv4AAUIE/wD/f///AAAMAQAAAwAAAAEABwAAAQEAAwAAAAEABQAAAQIAAwAAAAEAIAAAAQMAAwAA" +
      "AAGABQAAAQYAAwAAAAEAAQAAAREABAAAAAMAAAE8ARIAAwAAAAEAAQAAARUAAwAAAAEAAQAAARYAAwAAAAEAAgAA" +
      "ARcABAAAAAMAAAEwARwAAwAAAAEAAQAAAVMAAwAAAAEAAwAAAAAAAAAAADoAAAA6AAAAHQAAAAgAAABCAAAAfA==",
  },
  float32PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqALgEAAD//wV//wAAgD/+AABA/wD/QP8ADYBAAACgQAAAwEAAAOBA/gAcQQAAEEEAACBBAAAwQQAAQEEAAFBB" +
      "AABgQQAAcEH/ADmIQQAAkEEAAJhBAACgQQAAqEEAALBBAAC4QQAAwEEAAMhBAADQQQAA2EEAAOBBAADoQQAA8EEA" +
      "APhB/gAAQv8APQhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBCAAAkQgAAKEIAACxCAAAwQgAANEIAADhCAAA8QgAA" +
      "QEIAAERC/wA9TEIAAFBCAABUQgAAWEIAAFxCAABgQgAAZEIAAGhCAABsQgAAcEIAAHRCAAB4QgAAfEIAAIBCAACC" +
      "QgAAhEL/AD2IQgAAikIAAIxCAACOQgAAkEIAAJJCAACUQgAAlkIAAJhCAACaQgAAnEIAAJ5CAACgQgAAokIAAKRC" +
      "AACmQv8APapCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAAukIAALxCAAC+QgAAwEIAAMJCAADEQgAAxkIA" +
      "AMhC/wA9zEIAAM5CAADQQgAA0kIAANRCAADWQgAA2EIAANpCAADcQgAA3kIAAOBCAADiQgAA5EIAAOZCAADoQgAA" +
      "6kL/ACHuQgAA8EIAAPJCAAD0QgAA9kIAAPhCAAD6QgAA/EIAAP5C/gAYQwAAAUMAAAJDAAADQwAABEMAAAVDAAAG" +
      "Q/8APQhDAAAJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFDAAASQwAAE0MAABRDAAAVQwAAFkMAABdD" +
      "wQDBAMEAwQDBAMEAwQD/AAWAQQAAgD/+AABA/wD/QP8ADYBAAACgQAAAwEAAAOBA/gAcQQAAEEEAACBBAAAwQQAA" +
      "QEEAAFBBAABgQQAAcEH/ADkEQgAAkEEAAJhBAACgQQAAqEEAALBBAAC4QQAAwEEAAMhBAADQQQAA2EEAAOBBAADo" +
      "QQAA8EEAAPhB/gAAQv8APUhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBCAAAkQgAAKEIAACxCAAAwQgAANEIAADhC" +
      "AAA8QgAAQEIAAERC/wA9hkIAAFBCAABUQgAAWEIAAFxCAABgQgAAZEIAAGhCAABsQgAAcEIAAHRCAAB4QgAAfEIA" +
      "AIBCAACCQgAAhEL/AD2oQgAAikIAAIxCAACOQgAAkEIAAJJCAACUQgAAlkIAAJhCAACaQgAAnEIAAJ5CAACgQgAA" +
      "okIAAKRCAACmQv8APcpCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAAukIAALxCAAC+QgAAwEIAAMJCAADE" +
      "QgAAxkIAAMhC/wA97EIAAM5CAADQQgAA0kIAANRCAADWQgAA2EIAANpCAADcQgAA3kIAAOBCAADiQgAA5EIAAOZC" +
      "AADoQgAA6kL/ACEHQwAA8EIAAPJCAAD0QgAA9kIAAPhCAAD6QgAA/EIAAP5C/gAYQwAAAUMAAAJDAAADQwAABEMA" +
      "AAVDAAAGQ////3//ADkJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFDAAASQwAAE0MAABRDAAAVQwAA" +
      "FkMAABdDwQDBAMEAwQDBAMEAwQANAAABAwABAAAAEQAAAAEBAwABAAAACQAAAAIBAwABAAAAIAAAAAMBAwABAAAA" +
      "BYAAAAYBAwABAAAAAQAAABIBAwABAAAAAQAAABUBAwABAAAAAQAAABwBAwABAAAAAQAAAEIBAwABAAAAEAAAAEMB" +
      "AwABAAAAEAAAAEQBBAACAAAAYgUAAEUBBAACAAAAWgUAAFMBAwABAAAAAwAAAAAAAABYAgAAWAIAAAgAAABgAgAA",
  },
  float32Lzw3StripsBe: {
    made: "tiffcp -B -c lzw:3 -r 2",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAGSAP8gAEAQUAD8AoAgEAQCCEQaCv+CRCBxAAJ8QBCNRpYRaPQWAgIAQQBA4IHwgEARCQQYIJDYcAIFD" +
      "jPCoUKIfF4CAgBBAEDAIAHphBEJBAEPaBgcPf8Fh4Af8BAANAQAAAwAAAAEABwAAAQEAAwAAAAEABQAAAQIAAwAA" +
      "AAEAIAAAAQMAAwAAAAEABQAAAQYAAwAAAAEAAQAAAREABAAAAAMAAAEMARIAAwAAAAEAAQAAARUAAwAAAAEAAQAA" +
      "ARYAAwAAAAEAAgAAARcAAwAAAAMAAAEGARwAAwAAAAEAAQAAAT0AAwAAAAEAAwAAAVMAAwAAAAEAAwAAAAAAAAAm" +
      "AB0AGQAAAAgAAAAuAAAASw==",
  },
  float32Deflate3Tiles: {
    made: "tiffcp -c zip:3 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqAO4AAAB4nPvvwMgAAhCSgcGOscHBQQEIBCCgHyYBBf/R+I6oXEY3DlTAQAA4ofGPsaCCPSTq50LRzcRUQ6J+" +
      "NyZUEEWi/gw0/RYk6u9C0y9GrH5ovKyG62QEg18E9Duj8Y8yooKXBPSPgqENAIAHEAF4nHP8x8gAAhCSgcGeocHB" +
      "QQEIBCBgAgN+4PQfhct4qIcDBRDQzuCExmc7woIC9pCo3+UUsm4mphoS9ac9YkIBUSTq70DTb0Gi/lVo+sUI6HeG" +
      "hT80Ao+8hOlkBINfBPTXH0Hl23QxooAXjKjy/9H4o2BoAwCXxxkBAA4AAAEDAAEAAAARAAAAAQEDAAEAAAAJAAAA" +
      "AgEDAAEAAAAgAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAHAEDAAEA" +
      "AAABAAAAPQEDAAEAAAADAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAACcAQAARQEDAAIAAABsAHkA" +
      "UwEDAAEAAAADAAAAAAAAAAgAAAB0AAAA",
  },
  float64LzwStrips: {
    made: "tiffcp -c lzw -r 2",
    server: "decodes it",
    dtype: "float64",
    height: 5,
    width: 7,
    base64:
      "SUkqAIoAAACAP+BQN3v8AQeEPAfwiGECGQcEQ6HhCJQwKRWEBiMQcORsACCPCKPCSPCaPCiPCogQEIAAIFAxYQIH" +
      "AxdBoOABhCoOMYdAxlEYEM4oABpFxrFxtFxvFxxFxzFx1Fx2QICAgAAgUDHhAgcDHsGg4AH0Kg4/h0DIERACAib/" +
      "jEZd5/gIDAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAAEAAAAADAQMAAQAAAAUAAAAGAQMAAQAAAAEA" +
      "AAARAQQAAwAAACYBAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAACABAAAcAQMA" +
      "AQAAAAEAAABTAQMAAQAAAAMAAAAAAAAAMgAvACEACAAAADoAAABpAAAA",
  },
  float64Lzw2TilesBe: {
    made: "tiffcp -B -c lzw:2 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float64",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAjSAP93v+CQUgACEQkAgAIQmHAiHQmIREAASKRWLxaKRqIgKLx6KSCOx+SSGKEAYxeFxSVxGWw6XwqVT" +
      "OWTSXTaYTiZTWIkAgxcAICL0KKUSI0aHUiE0qEUyg0OoUWo0ep0mekmnVmq0ut02u0+pWGqWKrSeLweHEAo0C0T2" +
      "z2+zXG3XK03C53e63SE22EEAq3y93a83jA3q+4LC4TD4YAYDF4QgFmnY7G4jH4PMYnM5fNZ3OZ/K3ogF1gZbQ4rT" +
      "5vU57V6AQRfXxTYxHZw7awnbkAw0DbwjegDf8HYcPZcTacbbcjccqgc3nc/odHpdPqdXrdfsdntdvud3vd/weHxe" +
      "PyeXzef0en1ev2e33dmAgIAQBgAIJBX+wILCQhCYKCIZBIdDwJDwBE4lFItDAFFI3D47Go5IY9DyAQEBDH+8ZPDA" +
      "DFJbD5fLJdM5hNJlNZxN51CZjBSASYe/3xK4ZRITRoLSIJSgBTKdFKfD6jRahVYSQChCIS/3yQKtVKlX6PYqTZKX" +
      "ZqbaK9JIYQCrQX5a7bFLlV7pd7ZebnertfJ9eL3PizdQA/7jgL7gcTi7/foJhMfiMbisnjCAXaRhsgAM3nclkcdn" +
      "M/otDntLbTA4JQ/RBo9NlNBsNJstbD9rDNvCdzBd3BN2f3e/+Fw2AcdzL96AOTy4pzNtzehz+luOj1Ip1+x2e12+" +
      "53e93/B4fF4/J5fN5/R6fV6/Z7fd7/h8fl8/p9ft9/x+fDAQAA4BAAADAAAAAQARAAABAQADAAAAAQAJAAABAgAD" +
      "AAAAAQBAAAABAwADAAAAAQAFAAABBgADAAAAAQABAAABEgADAAAAAQABAAABFQADAAAAAQABAAABHAADAAAAAQAB" +
      "AAABPQADAAAAAQACAAABQgADAAAAAQAQAAABQwADAAAAAQAQAAABRAAEAAAAAgAAAuIBRQADAAAAAgEQARwBUwAD" +
      "AAAAAQADAAAAAAAAAAAACAAAARg=",
  },
  float64DeflateTilesBe: {
    made: "tiffcp -B -c zip -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float64",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAmZ4nO3PN04DYRgGYZeUFBQUFBZCCCGERM7YOOOcw67D7p6Eo3AUjsIN4AZGsh+fgcZ/M5pv9i12+bNc" +
      "vcxvavWyKdzBXdzDfTzANB7iER7jCZ7iGZ7jBV7iFV7jDd7iHd7jAz7iEz7jC75iBv1o9m3DjzVzPMfzPM8LvMCL" +
      "vMhLvMTLvMwrvMLfsepe5TVe43Ve5w3e4E3e5C3e4m3ezqJ7x73j3tncv9bs6l29q3f1nt7Te3pP7+t9va/39YH7" +
      "wH3gPrQb6kN9qI/0kT7SR/pYH+tjfaxP9In7xD1wD+wCPdBDPdRDPdSn+lSf6lN9ps/0mfvcfe4+t5vrC32hL/SF" +
      "HulRGn0XRej76BPtYrvYLraL7WK72C7e7L7XTOwT+8Q+sU/sE/vEPlnvt2/7tu//3h/k1X68eJztzjtuVFEMBmCX" +
      "lBQUFBRRhBBCCCHe75hXCAmPARIgwJAbNoKXMkvxUmYHsANA3A/N3QHNuPnOb8vyycsxqZ9bHjlygid5iqd5hhvc" +
      "5Fme43le4EVeysya3L+if5XXeJ03eJO3eJt3eJf3eJ8PuMU/559PztdD/UejxXgsM57IjKcyY1tmPJMZO/JO5qwn" +
      "H9jVZ+zJjBcy46XMeCUzXsuM2WiyZpkHk/P5Rp/NeGuPxWa8M2exGfvmLPZ+5mGu7teBPuO9PRab8cGcxWZ8NGex" +
      "GYeZ81rd73+f+WSPxWZ8NmexGV/MWWzG3HyeOSxX9+OrPovNODJnsRnD6AaTA4sL9pDff/z6W+PesT0OLC7YXDK+" +
      "ucvkwOKCzSXXta51/Zf6DSj/fxgADQEAAAMAAAABABEAAAEBAAMAAAABAAkAAAECAAMAAAABAEAAAAEDAAMAAAAB" +
      "AAgAAAEGAAMAAAABAAEAAAESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEcAAMAAAABAAEAAAFCAAMAAAABABAAAAFD" +
      "AAMAAAABABAAAAFEAAQAAAACAAADCAFFAAMAAAACATYBKAFTAAMAAAABAAMAAAAAAAAAAAAIAAABPg==",
  },
  float64Deflate2Strips: {
    made: "tiffcp -c zip:2 -r 2",
    server: "decodes it",
    dtype: "float64",
    height: 5,
    width: 7,
    base64:
      "SUkqAGQAAAB4nPv/HwTe/2dkAAMHCCUAoRg40GgWNFrGAZXPRJAGAJLFCLx4nGNgAAEdBzDFwMSASjMSoE0diFOH" +
      "oAFGlgDweJxjYAABGwcwxcDIgJduYGD4DwL16+0BPyQHaQ0AAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEA" +
      "AABAAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEQEEAAMAAAAMAQAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAA" +
      "FgEDAAEAAAACAAAAFwEDAAMAAAAGAQAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAAUwEDAAEAAAADAAAAAAAAACQA" +
      "HAAcAAgAAAAsAAAASAAAAA==",
  },
  float64PackbitsStripsBe: {
    made: "tiffcp -B -c packbits -r 2",
    server: "decodes it",
    dtype: "float64",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAALYB/+/7/wE/8PsAAED6AAFACPsAAUAQ+wABQBT7AAFAGPsAAUAc+wABQCD7AAFAIvsAAUAk+wABQCb7" +
      "AAFAKPsAAUAq+wABQCz7AAFALvsAAUAw+wABQDH7AAFAMvsAAUAz+wABQDT7AAFANfsAAUA2+wABQDf7AAFAOPsA" +
      "AUA5+wABQDr7AAFAO/sAAUA8+wABQD37AAFAPvsAAUA/+wD/QPsA/0AAgPwAAX/v+/8ADAEAAAMAAAABAAcAAAEB" +
      "AAMAAAABAAUAAAECAAMAAAABAEAAAAEDAAMAAAABgAUAAAEGAAMAAAABAAEAAAERAAQAAAADAAABWAESAAMAAAAB" +
      "AAEAAAEVAAMAAAABAAEAAAEWAAMAAAABAAIAAAEXAAQAAAADAAABTAEcAAMAAAABAAEAAAFTAAMAAAABAAMAAAAA" +
      "AAAAAABFAAAARgAAACMAAAAIAAAATQAAAJM=",
  },
  float64PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float64",
    height: 9,
    width: 17,
    base64:
      "SUkqAGIGAAD7/wHv//sAAfA/+gAAQPsAAQhA+wABEED7AAEUQPsAARhA+wABHED7AAEgQPsAASJA+wABJED7AAEm" +
      "QPsAAShA+wABKkD7AAEsQPsAAS5A+wABMUD7AAEyQPsAATNA+wABNED7AAE1QPsAATZA+wABN0D7AAE4QPsAATlA" +
      "+wABOkD7AAE7QPsAATxA+wABPUD7AAE+QPsAAT9A+wD/QPsAAUFA/AACgEFA+wABQkD8AAKAQkD7AAFDQPwAAoBD" +
      "QPsAAURA/AACgERA+wABRUD8AAKARUD7AAFGQPwAAoBGQPsAAUdA/AACgEdA+wABSED8AAKASED8AAKASUD7AAFK" +
      "QPwAAoBKQPsAAUtA/AACgEtA+wABTED8AAKATED7AAFNQPwAAoBNQPsAAU5A/AACgE5A+wABT0D8AAKAT0D7AAFQ" +
      "QPwAAkBQQPwAAoBQQPsAAVFA/AACQFFA/AACgFFA/AACwFFA+wABUkD8AAJAUkD8AAKAUkD8AALAUkD7AAFTQPwA" +
      "AkBTQPwAAoBTQPwAAsBTQPsAAVRA/AACQFRA/AACgFRA/AACwFRA/AACQFVA/AACgFVA/AACwFVA+wABVkD8AAJA" +
      "VkD8AAKAVkD8AALAVkD7AAFXQPwAAkBXQPwAAoBXQPwAAsBXQPsAAVhA/AACQFhA/AACgFhA/AACwFhA+wABWUD8" +
      "AAKAWUD8AALAWUD7AAFaQPwAAkBaQPwAAoBaQPwAAsBaQPsAAVtA/AACQFtA/AACgFtA/AACwFtA+wABXED8AAJA" +
      "XED8AAKAXED8AALAXED7AAFdQPwAAkBdQPwAAsBdQPsAAV5A/AACQF5A/AACgF5A/AACwF5A+wABX0D8AAJAX0D8" +
      "AAKAX0D8AALAX0D7AAFgQPwAAiBgQPwAAkBgQPwA/2AAQPwAAoBgQPwAAqBgQPwAAsBgQPsAAWFA/AACIGFA/AAC" +
      "QGFA/AACYGFA/AACgGFA/AACoGFA/AACwGFA/AAC4GFA+wABYkD8AAIgYkD8AAJAYkD8AAJgYkD8AAKAYkD8AAKg" +
      "YkD8AALAYkD8AALgYkCBAIEAgQCBAIEAgQCBAPsAATBA+wAB8D/6AABA+wABCED7AAEQQPsAARRA+wABGED7AAEc" +
      "QPsAASBA+wABIkD7AAEkQPsAASZA+wABKED7AAEqQPsAASxA+wABLkD8AACA/0D7AAEyQPsAATNA+wABNED7AAE1" +
      "QPsAATZA+wABN0D7AAE4QPsAATlA+wABOkD7AAE7QPsAATxA+wABPUD7AAE+QPsAAT9A+wD/QPsAAUlA/AACgEFA" +
      "+wABQkD8AAKAQkD7AAFDQPwAAoBDQPsAAURA/AACgERA+wABRUD8AAKARUD7AAFGQPwAAoBGQPsAAUdA/AACgEdA" +
      "+wABSED8AAKASED8AALAUED7AAFKQPwAAoBKQPsAAUtA/AACgEtA+wABTED8AAKATED7AAFNQPwAAoBNQPsAAU5A" +
      "/AACgE5A+wABT0D8AAKAT0D7AAFQQPwAAkBQQPwAAoBQQPsAAVVA/AACQFFA/AACgFFA/AACwFFA+wABUkD8AAJA" +
      "UkD8AAKAUkD8AALAUkD7AAFTQPwAAkBTQPwAAoBTQPwAAsBTQPsAAVRA/AACQFRA/AACgFRA/AACwFRA/AACQFlA" +
      "/AACgFVA/AACwFVA+wABVkD8AAJAVkD8AAKAVkD8AALAVkD7AAFXQPwAAkBXQPwAAoBXQPwAAsBXQPsAAVhA/AAC" +
      "QFhA/AACgFhA/AACwFhA+wABWUD8AAKAXUD8AALAWUD7AAFaQPwAAkBaQPwAAoBaQPwAAsBaQPsAAVtA/AACQFtA" +
      "/AACgFtA/AACwFtA+wABXED8AAJAXED8AAKAXED8AALAXED7AAFdQPwAAkBdQPwAAuBgQPsAAV5A/AACQF5A/AAC" +
      "gF5A/AACwF5A+wABX0D8AAJAX0D8AAKAX0D8AALAX0D7AAFgQPwAAiBgQPwAAkBgQPwA/2AAQPwAAoBgQPwAAqBg" +
      "QPwAAsBgQPv/Ae9//AACIGFA/AACQGFA/AACYGFA/AACgGFA/AACoGFA/AACwGFA/AAC4GFA+wABYkD8AAIgYkD8" +
      "AAJAYkD8AAJgYkD8AAKAYkD8AAKgYkD8AALAYkD8AALgYkCBAIEAgQCBAIEAgQCBAAANAAABAwABAAAAEQAAAAEB" +
      "AwABAAAACQAAAAIBAwABAAAAQAAAAAMBAwABAAAABYAAAAYBAwABAAAAAQAAABIBAwABAAAAAQAAABUBAwABAAAA" +
      "AQAAABwBAwABAAAAAQAAAEIBAwABAAAAEAAAAEMBAwABAAAAEAAAAEQBBAACAAAADAcAAEUBBAACAAAABAcAAFMB" +
      "AwABAAAAAwAAAAAAAAAsAwAALQMAAAgAAAA0AwAA",
  },
  float64Lzw3StripsBe: {
    made: "tiffcp -B -c lzw:3 -r 2",
    server: "decodes it",
    dtype: "float64",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAIKAP8gAEAQUAK8AhAEAgCARzwSDAB/xCDROIxKKQWLRGNwYgRcANwCAKSSRrSCUSmVSsAQEgBAAEDgj" +
      "sAQCAMJALMgkNh0PiERiMChz1hUKYsSjUbjcBIAQABA4GP16AYQAQArwjBAAgD/Coc/4lBIpDgBF4nFYG/4CAAAN" +
      "AQAAAwAAAAEABwAAAQEAAwAAAAEABQAAAQIAAwAAAAEAQAAAAQMAAwAAAAEABQAAAQYAAwAAAAEAAQAAAREABAAA" +
      "AAMAAAEqARIAAwAAAAEAAQAAARUAAwAAAAEAAQAAARYAAwAAAAEAAgAAARcAAwAAAAMAAAEkARwAAwAAAAEAAQAA" +
      "AT0AAwAAAAEAAwAAAVMAAwAAAAEAAwAAAAAAAAA0ACIAIwAAAAgAAAA8AAAAXg==",
  },
  float64Deflate3Tiles: {
    made: "tiffcp -c zip:3 -t -w 16 -l 16",
    server: "decodes it",
    dtype: "float64",
    height: 9,
    width: 17,
    base64:
      "SUkqACYBAAB4nPvvwMiADNYzCnBwsAABEwRcRJVm+E9lvgMql+EjIyo4wEBbgG4/Ixrc0YAGaGw/J6r1DAYoljs4" +
      "0Np+QQZQGCDwGgc0QGP7RVGtZ3xOW+sx7JdEtZ5BGc3+AzS2XxbZeiBIgNusAAbo6qltvyKUhmXTeQpogMr2j4JR" +
      "MAoGDgAAA0AxAXicc/jPyIAMPhwQ4OBgAQImCLjEQFvggC7wiREFODTQ137OH4wMyHBHAxqgsf0Cv1CsZyhwQLbc" +
      "gerBgW6/6B8GkLVwvMYBDdDYfsk/KNYzPqet9Rj2y/5BsZ5BGc3+AzS2X+EfkvVA0KAAs1kBDNDVUwrqD6Ly1xdB" +
      "aFipMFdRAQXIoxYXDP8p5I+CUTAKBg4AACsiOQEADgAAAQMAAQAAABEAAAABAQMAAQAAAAkAAAACAQMAAQAAAEAA" +
      "AAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAcAQMAAQAAAAEAAAA9AQMA" +
      "AQAAAAMAAABCAQMAAQAAABAAAABDAQMAAQAAABAAAABEAQQAAgAAANQBAABFAQMAAgAAAIYAlwBTAQMAAQAAAAMA" +
      "AAAAAAAACAAAAI4AAAA=",
  },
  float16Lzw3Strips: {
    made: "tiffcp -c lzw:3 -r 2",
    server: "refuses it, and libtiff decodes it",
    dtype: "float16",
    height: 5,
    width: 7,
    base64:
      "SUkqAEoAAACAPsggQBAIAgFcgEAQuFkeFQ8ALYAICKRSAoASwAAQBBQCs0AgCBCyATYNBQA8oZDICIATwBAwCABW" +
      "hSBCSAIG/AQNAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIBAwABAAAAEAAAAAMBAwABAAAABQAAAAYBAwABAAAA" +
      "AQAAABEBBAADAAAA8gAAABIBAwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAA7AAAABwB" +
      "AwABAAAAAQAAAD0BAwABAAAAAwAAAFMBAwABAAAAAwAAAAAAAAAaABgAEAAIAAAAIgAAADoAAAA=",
  },
  float16Deflate2TilesBe: {
    made: "tiffcp -B -c zip:2 -t -w 16 -l 16",
    server: "refuses it, and libtiff decodes it",
    dtype: "float16",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAAAJx4nPv934GRhYEJCBmhkKEBGfo4MOCFAQ4MCvhgUAIeWQEGgRAHEIkbhgbglw9LwC8fXoBFlAMBIxyQ" +
      "eVjgMAcADaIWTHic82H4wMDCwASEjFDI0IAMAxT+JDA44IZBDv8UGPDAEIN/AThlBRgEQh3+CzDggWEB+OXDE/DL" +
      "R1j898AQ5UDA6v93PJH5GHCYAwB8qB5MAA4BAAADAAAAAQARAAABAQADAAAAAQAJAAABAgADAAAAAQAQAAABAwAD" +
      "AAAAAQAIAAABBgADAAAAAQABAAABEgADAAAAAQABAAABFQADAAAAAQABAAABHAADAAAAAQABAAABPQADAAAAAQAC" +
      "AAABQgADAAAAAQAQAAABQwADAAAAAQAQAAABRAAEAAAAAgAAAUoBRQADAAAAAgBEAFABUwADAAAAAQADAAAAAAAA" +
      "AAAACAAAAEw=",
  },
  float16PackbitsStrips: {
    made: "tiffcp -c packbits -r 2",
    server: "refuses it, and libtiff decodes it",
    dtype: "float16",
    height: 5,
    width: 7,
    base64:
      "SUkqAFQAAAAN//sAPABAAEIARABFAEYNAEcASIBIAEmASQBKgEoNAEuASwBMQEyATMBMAE0NQE2ATcBNAE5AToBO" +
      "wE4NAE9AT4BPwE8AUCBQ/3sADAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAWA" +
      "AAAGAQMAAQAAAAEAAAARAQQAAwAAAPYAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQQA" +
      "AwAAAOoAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAMAAAAAAAAAHgAAAB4AAAAPAAAACAAAACYAAABEAAAA",
  },
  uint32Lzw2StripsBe: {
    made: "tiffcp -B -c lzw:2 -r 2",
    server: "refuses it, and libtiff decodes it",
    dtype: "uint32",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAFCAACBQMAAGBwaBQiCweGQIDw2FwmIQoAwEgAAgQOgQAAMFg8ChMGhENgQVh0MhURhYBgKAACBByBAA" +
      "AwWDwKEwaEP+HN6AgAAADQEAAAMAAAABAAcAAAEBAAMAAAABAAUAAAECAAMAAAABACAAAAEDAAMAAAABAAUAAAEG" +
      "AAMAAAABAAEAAAERAAQAAAADAAAA+AESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEWAAMAAAABAAIAAAEXAAMAAAAD" +
      "AAAA8gEcAAMAAAABAAEAAAE9AAMAAAABAAIAAAFTAAMAAAABAAEAAAAAAAAAGQAaABQAAAAIAAAAIQAAADs=",
  },
  uint32PackbitsTiles: {
    made: "tiffcp -c packbits -t -w 16 -l 16",
    server: "refuses it, and libtiff decodes it",
    dtype: "uint32",
    height: 9,
    width: 17,
    base64:
      "SUkqAKAEAAD9AAAB/gAAAv4AAAP+AAAE/gAABf4AAAb+AAAH/gAACP4AAAn+AAAK/gAAC/4AAAz+AAAN/gAADv4A" +
      "AA/+AAAR/gAAEv4AABP+AAAU/gAAFf4AABb+AAAX/gAAGP4AABn+AAAa/gAAG/4AABz+AAAd/gAAHv4AAB/+AAAg" +
      "/gAAIv4AACP+AAAk/gAAJf4AACb+AAAn/gAAKP4AACn+AAAq/gAAK/4AACz+AAAt/gAALv4AAC/+AAAw/gAAMf4A" +
      "ADP+AAA0/gAANf4AADb+AAA3/gAAOP4AADn+AAA6/gAAO/4AADz+AAA9/gAAPv4AAD/+AABA/gAAQf4AAEL+AABE" +
      "/gAARf4AAEb+AABH/gAASP4AAEn+AABK/gAAS/4AAEz+AABN/gAATv4AAE/+AABQ/gAAUf4AAFL+AABT/gAAVf4A" +
      "AFb+AABX/gAAWP4AAFn+AABa/gAAW/4AAFz+AABd/gAAXv4AAF/+AABg/gAAYf4AAGL+AABj/gAAZP4AAGb+AABn" +
      "/gAAaP4AAGn+AABq/gAAa/4AAGz+AABt/gAAbv4AAG/+AABw/gAAcf4AAHL+AABz/gAAdP4AAHX+AAB3/gAAeP4A" +
      "AHn+AAB6/gAAe/4AAHz+AAB9/gAAfv4AAH/+AACA/gAAgf4AAIL+AACD/gAAhP4AAIX+AACG/gAAiP4AAIn+AACK" +
      "/gAAi/4AAIz+AACN/gAAjv4AAI/+AACQ/gAAkf4AAJL+AACT/gAAlP4AAJX+AACW/gAAl/4AwQDBAMEAwQDBAMEA" +
      "wQAAEP4AAAH+AAAC/gAAA/4AAAT+AAAF/gAABv4AAAf+AAAI/gAACf4AAAr+AAAL/gAADP4AAA3+AAAO/gAAD/4A" +
      "ACH+AAAS/gAAE/4AABT+AAAV/gAAFv4AABf+AAAY/gAAGf4AABr+AAAb/gAAHP4AAB3+AAAe/gAAH/4AACD+AAAy" +
      "/gAAI/4AACT+AAAl/gAAJv4AACf+AAAo/gAAKf4AACr+AAAr/gAALP4AAC3+AAAu/gAAL/4AADD+AAAx/gAAQ/4A" +
      "ADT+AAA1/gAANv4AADf+AAA4/gAAOf4AADr+AAA7/gAAPP4AAD3+AAA+/gAAP/4AAED+AABB/gAAQv4AAFT+AABF" +
      "/gAARv4AAEf+AABI/gAASf4AAEr+AABL/gAATP4AAE3+AABO/gAAT/4AAFD+AABR/gAAUv4AAFP+AABl/gAAVv4A" +
      "AFf+AABY/gAAWf4AAFr+AABb/gAAXP4AAF3+AABe/gAAX/4AAGD+AABh/gAAYv4AAGP+AABk/gAAdv4AAGf+AABo" +
      "/gAAaf4AAGr+AABr/gAAbP4AAG3+AABu/gAAb/4AAHD+AABx/gAAcv4AAHP+AAB0/gAAdf4AAIf+AAB4/gAAef4A" +
      "AHr+AAB7/gAAfP4AAH3+AAB+/gAAf/4AAID+AACB/gAAgv4AAIP+AACE/gAAhf4AAIb+AP3/AIn+AACK/gAAi/4A" +
      "AIz+AACN/gAAjv4AAI/+AACQ/gAAkf4AAJL+AACT/gAAlP4AAJX+AACW/gAAl/4AwQDBAMEAwQDBAMEAwQANAAAB" +
      "AwABAAAAEQAAAAEBAwABAAAACQAAAAIBAwABAAAAIAAAAAMBAwABAAAABYAAAAYBAwABAAAAAQAAABIBAwABAAAA" +
      "AQAAABUBAwABAAAAAQAAABwBAwABAAAAAQAAAEIBAwABAAAAEAAAAEMBAwABAAAAEAAAAEQBBAACAAAASgUAAEUB" +
      "BAACAAAAQgUAAFMBAwABAAAAAQAAAAAAAABMAgAATAIAAAgAAABUAgAA",
  },
  int64Deflate2Tiles: {
    made: "tiffcp -c zip:2 -t -w 16 -l 16",
    server: "refuses it, and libtiff decodes it",
    dtype: "int64",
    height: 9,
    width: 17,
    base64:
      "SUkqAIAAAAB4nGNgAIMGRlSagV60IJ3tQ6eVBth+4wG232WA7Q8dYPvTBtj+8gG2v2OA7R8Fo2AUDBwAAGCZA+x4" +
      "nBNggICP/yGAEcqnF604wPYbDbD9zgNsf8gA2586wPaXDbD97QNsP9Ta+i4It4He9o+CUTAKBg4AAAypSq0OAAAB" +
      "AwABAAAAEQAAAAEBAwABAAAACQAAAAIBAwABAAAAQAAAAAMBAwABAAAACAAAAAYBAwABAAAAAQAAABIBAwABAAAA" +
      "AQAAABUBAwABAAAAAQAAABwBAwABAAAAAQAAAD0BAwABAAAAAgAAAEIBAwABAAAAEAAAAEMBAwABAAAAEAAAAEQB" +
      "BAACAAAALgEAAEUBAwACAAAAOQA/AFMBAwABAAAAAgAAAAAAAAAIAAAAQQAAAA==",
  },
  int64LzwStripsBe: {
    made: "tiffcp -B -c lzw -r 2",
    server: "refuses it, and libtiff decodes it",
    dtype: "int64",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAAHaAIAAQOCQWCgGDQMBQkAAOGASGAWGAaGAeGAiGAmGAqGAuGAyGA2AggAAgUDAAOgkDB8HgQQhQACMN" +
      "CUNCcNCkNCsNC0NC8NDENDMNDUNDcBCAACBQMAByCQMOweBB6FAAPw0QQ0Qn9/xWLP+AgAAMAQAAAwAAAAEABwAA" +
      "AQEAAwAAAAEABQAAAQIAAwAAAAEAQAAAAQMAAwAAAAEABQAAAQYAAwAAAAEAAQAAAREABAAAAAMAAAESARIAAwAA" +
      "AAEAAQAAARUAAwAAAAEAAQAAARYAAwAAAAEAAgAAARcAAwAAAAMAAAEMARwAAwAAAAEAAQAAAVMAAwAAAAEAAgAA" +
      "AAAAAAAoACkAHQAAAAgAAAAwAAAAWQ==",
  },
  uint64Lzw2Strips: {
    made: "tiffcp -c lzw:2 -r 2",
    server: "refuses it, and libtiff decodes it",
    dtype: "uint64",
    height: 5,
    width: 7,
    base64:
      "SUkqAGYAAACAACBQOBAGCQODQcAQmDwyCQ6EQoAAeJRCCxWMQqLQuJQEgAOAEDggAAMFgkHhEGhcMhcKhEQgoVhs" +
      "ShMVjEPjMIgIgAcAEDggAAMFgkHhEGhcMhcKhDef8Tij/gIADQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMA" +
      "AQAAAEAAAAADAQMAAQAAAAUAAAAGAQMAAQAAAAEAAAARAQQAAwAAAA4BAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEA" +
      "AAAWAQMAAQAAAAIAAAAXAQMAAwAAAAgBAAAcAQMAAQAAAAEAAAA9AQMAAQAAAAIAAABTAQMAAQAAAAEAAAAAAAAA" +
      "IgAhABoACAAAACoAAABLAAAA",
  },
  uint64PackbitsTilesBe: {
    made: "tiffcp -B -c packbits -t -w 16 -l 16",
    server: "refuses it, and libtiff decodes it",
    dtype: "uint64",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAABJbyAAAB+gAAAvoAAAP6AAAE+gAABfoAAAb6AAAH+gAACPoAAAn6AAAK+gAAC/oAAAz6AAAN+gAADvoA" +
      "AA/6AAAR+gAAEvoAABP6AAAU+gAAFfoAABb6AAAX+gAAGPoAABn6AAAa+gAAG/oAABz6AAAd+gAAHvoAAB/6AAAg" +
      "+gAAIvoAACP6AAAk+gAAJfoAACb6AAAn+gAAKPoAACn6AAAq+gAAK/oAACz6AAAt+gAALvoAAC/6AAAw+gAAMfoA" +
      "ADP6AAA0+gAANfoAADb6AAA3+gAAOPoAADn6AAA6+gAAO/oAADz6AAA9+gAAPvoAAD/6AABA+gAAQfoAAEL6AABE" +
      "+gAARfoAAEb6AABH+gAASPoAAEn6AABK+gAAS/oAAEz6AABN+gAATvoAAE/6AABQ+gAAUfoAAFL6AABT+gAAVfoA" +
      "AFb6AABX+gAAWPoAAFn6AABa+gAAW/oAAFz6AABd+gAAXvoAAF/6AABg+gAAYfoAAGL6AABj+gAAZPoAAGb6AABn" +
      "+gAAaPoAAGn6AABq+gAAa/oAAGz6AABt+gAAbvoAAG/6AABw+gAAcfoAAHL6AABz+gAAdPoAAHX6AAB3+gAAePoA" +
      "AHn6AAB6+gAAe/oAAHz6AAB9+gAAfvoAAH/6AACA+gAAgfoAAIL6AACD+gAAhPoAAIX6AACG+gAAiPoAAIn6AACK" +
      "+gAAi/oAAIz6AACN+gAAjvoAAI/6AACQ+gAAkfoAAJL6AACT+gAAlPoAAJX6AACW+gAAl4EAgQCBAIEAgQCBAIEA" +
      "+gABEAH6AAAC+gAAA/oAAAT6AAAF+gAABvoAAAf6AAAI+gAACfoAAAr6AAAL+gAADPoAAA36AAAO+gAAD/oA+gAB" +
      "IRL6AAAT+gAAFPoAABX6AAAW+gAAF/oAABj6AAAZ+gAAGvoAABv6AAAc+gAAHfoAAB76AAAf+gAAIPoA+gABMiP6" +
      "AAAk+gAAJfoAACb6AAAn+gAAKPoAACn6AAAq+gAAK/oAACz6AAAt+gAALvoAAC/6AAAw+gAAMfoA+gABQzT6AAA1" +
      "+gAANvoAADf6AAA4+gAAOfoAADr6AAA7+gAAPPoAAD36AAA++gAAP/oAAED6AABB+gAAQvoA+gABVEX6AABG+gAA" +
      "R/oAAEj6AABJ+gAASvoAAEv6AABM+gAATfoAAE76AABP+gAAUPoAAFH6AABS+gAAU/oA+gABZVb6AABX+gAAWPoA" +
      "AFn6AABa+gAAW/oAAFz6AABd+gAAXvoAAF/6AABg+gAAYfoAAGL6AABj+gAAZPoA+gABdmf6AABo+gAAafoAAGr6" +
      "AABr+gAAbPoAAG36AABu+gAAb/oAAHD6AABx+gAAcvoAAHP6AAB0+gAAdfoA+gABh3j6AAB5+gAAevoAAHv6AAB8" +
      "+gAAffoAAH76AAB/+gAAgPoAAIH6AACC+gAAg/oAAIT6AACF+gAAhvoA+f8AifoAAIr6AACL+gAAjPoAAI36AACO" +
      "+gAAj/oAAJD6AACR+gAAkvoAAJP6AACU+gAAlfoAAJb6AACX+gCBAIEAgQCBAIEAgQCBAAANAQAAAwAAAAEAEQAA" +
      "AQEAAwAAAAEACQAAAQIAAwAAAAEAQAAAAQMAAwAAAAGABQAAAQYAAwAAAAEAAQAAARIAAwAAAAEAAQAAARUAAwAA" +
      "AAEAAQAAARwAAwAAAAEAAQAAAUIAAwAAAAEAEAAAAUMAAwAAAAEAEAAAAUQABAAAAAIAAAVAAUUABAAAAAIAAAU4" +
      "AVMAAwAAAAEAAQAAAAAAAAAAAkoAAAJEAAAACAAAAlI=",
  },
  int32NoneTilesBe: {
    made: "tiffcp -B -c none -t -w 16 -l 16",
    server: "decodes it",
    dtype: "int32",
    height: 9,
    width: 17,
    base64:
      "TU0AKgAACAiAAAAAAAAAAQAAAAIAAAADAAAABAAAAAUAAAAGAAAABwAAAAgAAAAJAAAACgAAAAsAAAAMAAAADQAA" +
      "AA4AAAAPAAAAEQAAABIAAAATAAAAFAAAABUAAAAWAAAAFwAAABgAAAAZAAAAGgAAABsAAAAcAAAAHQAAAB4AAAAf" +
      "AAAAIAAAACIAAAAjAAAAJAAAACUAAAAmAAAAJwAAACgAAAApAAAAKgAAACsAAAAsAAAALQAAAC4AAAAvAAAAMAAA" +
      "ADEAAAAzAAAANAAAADUAAAA2AAAANwAAADgAAAA5AAAAOgAAADsAAAA8AAAAPQAAAD4AAAA/AAAAQAAAAEEAAABC" +
      "AAAARAAAAEUAAABGAAAARwAAAEgAAABJAAAASgAAAEsAAABMAAAATQAAAE4AAABPAAAAUAAAAFEAAABSAAAAUwAA" +
      "AFUAAABWAAAAVwAAAFgAAABZAAAAWgAAAFsAAABcAAAAXQAAAF4AAABfAAAAYAAAAGEAAABiAAAAYwAAAGQAAABm" +
      "AAAAZwAAAGgAAABpAAAAagAAAGsAAABsAAAAbQAAAG4AAABvAAAAcAAAAHEAAAByAAAAcwAAAHQAAAB1AAAAdwAA" +
      "AHgAAAB5AAAAegAAAHsAAAB8AAAAfQAAAH4AAAB/AAAAgAAAAIEAAACCAAAAgwAAAIQAAACFAAAAhgAAAIgAAACJ" +
      "AAAAigAAAIsAAACMAAAAjQAAAI4AAACPAAAAkAAAAJEAAACSAAAAkwAAAJQAAACVAAAAlgAAAJcAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAEAEAAAACAAAAAwAAAAQAAAAFAAAA" +
      "BgAAAAcAAAAIAAAACQAAAAoAAAALAAAADAAAAA0AAAAOAAAADwAAAAAAACESAAAAEwAAABQAAAAVAAAAFgAAABcA" +
      "AAAYAAAAGQAAABoAAAAbAAAAHAAAAB0AAAAeAAAAHwAAACAAAAAAAAAyIwAAACQAAAAlAAAAJgAAACcAAAAoAAAA" +
      "KQAAACoAAAArAAAALAAAAC0AAAAuAAAALwAAADAAAAAxAAAAAAAAQzQAAAA1AAAANgAAADcAAAA4AAAAOQAAADoA" +
      "AAA7AAAAPAAAAD0AAAA+AAAAPwAAAEAAAABBAAAAQgAAAAAAAFRFAAAARgAAAEcAAABIAAAASQAAAEoAAABLAAAA" +
      "TAAAAE0AAABOAAAATwAAAFAAAABRAAAAUgAAAFMAAAAAAABlVgAAAFcAAABYAAAAWQAAAFoAAABbAAAAXAAAAF0A" +
      "AABeAAAAXwAAAGAAAABhAAAAYgAAAGMAAABkAAAAAAAAdmcAAABoAAAAaQAAAGoAAABrAAAAbAAAAG0AAABuAAAA" +
      "bwAAAHAAAABxAAAAcgAAAHMAAAB0AAAAdQAAAAAAAId4AAAAeQAAAHoAAAB7AAAAfAAAAH0AAAB+AAAAfwAAAIAA" +
      "AACBAAAAggAAAIMAAACEAAAAhQAAAIYAAAB/////iQAAAIoAAACLAAAAjAAAAI0AAACOAAAAjwAAAJAAAACRAAAA" +
      "kgAAAJMAAACUAAAAlQAAAJYAAACXAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAANAQAAAwAAAAEAEQAAAQEAAwAAAAEACQAAAQIAAwAAAAEAIAAAAQMAAwAAAAEAAQAAAQYAAwAA" +
      "AAEAAQAAARIAAwAAAAEAAQAAARUAAwAAAAEAAQAAARwAAwAAAAEAAQAAAUIAAwAAAAEAEAAAAUMAAwAAAAEAEAAA" +
      "AUQABAAAAAIAAAiqAUUAAwAAAAIEAAQAAVMAAwAAAAEAAgAAAAAAAAAAAAgAAAQI",
  },
  pillowUint8Lzw2: {
    made: "PIL.Image.fromarray(pixels_of('uint8', 5, 7)).save(path, compression='tiff_lzw', tiffinfo={278: 2, 317: 2})",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqACYAAACAAAAwOCAeCQSAgIADgDA4IFYJBICAgAcAMDgbegIKAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIB" +
      "AwABAAAACAAAAAMBAwABAAAABQAAAAYBAwABAAAAAQAAABEBBAADAAAAqgAAABYBAwABAAAAAgAAABcBAwADAAAA" +
      "pAAAABwBAwABAAAAAQAAAD0BAwABAAAAAgAAAAAAAAALAAsACAAIAAAAEwAAAB4AAAA=",
  },
  pillowUint16Deflate2: {
    made: "PIL.Image.fromarray(pixels_of('uint16', 5, 7)).save(path, compression='tiff_adobe_deflate', tiffinfo={278: 2, 317: 2})",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqADQAAAB4nGNgYESC7Cg8AAEmABR4nONjYESCoig8AANyADB4nJNhYITDe/8BBHkB/woAAAEDAAEAAAAHAAAA" +
      "AQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEQEEAAMAAAC4AAAAFgEDAAEA" +
      "AAACAAAAFwEDAAMAAACyAAAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAAAAAAAA8ADwAOAAgAAAAXAAAAJgAAAA==",
  },
  pillowInt32Packbits: {
    made: "PIL.Image.fromarray(pixels_of('int32', 5, 7)).save(path, compression='packbits', tiffinfo={278: 2})",
    server: "decodes it",
    dtype: "int32",
    height: 5,
    width: 7,
    base64:
      "SUkqAJQAAAD+AAGAAf4AAAL+AAAD/gAABP4AAAX+AAAG/gAAB/4AAAj+AAAJ/gAACv4AAAv+AAAM/gAADf4AAA7+" +
      "AAAP/gAAEP4AABH+AAAS/gAAE/4AABT+AAAV/gAAFv4AABf+AAAY/gAAGf4AABr+AAAb/gAAHP4AAB3+AAAe/gAA" +
      "H/4AACD+AAAh/gD+/wB/AAoAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAgAAAAAwEDAAEAAAAFgAAA" +
      "BgEDAAEAAAABAAAAEQEEAAMAAAAeAQAAFgEDAAEAAAACAAAAFwEEAAMAAAASAQAAHAEDAAEAAAABAAAAUwEDAAEA" +
      "AAACAAAAAAAAADcAAAA4AAAAHAAAAAgAAAA/AAAAdwAAAA==",
  },
  pillowFloat32Deflate: {
    made: "PIL.Image.fromarray(pixels_of('float32', 5, 7)).save(path, compression='tiff_adobe_deflate', tiffinfo={278: 2})",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAJIAAAB4nAXBAQFAUBQEsEUQQQQN3DXQyI8iiiiaPNvMPawTIWGFJ7zhC8pW9nKUlKs/j54LMnicBcGhAUBQ" +
      "AEDBW+1tYgQjiKL4oyiKoiiKxnHHFHMsscYWI/Y44owr7njija8fOgEMb3icY2B44MjA8MKRgeGDIwPDD0cGBgYn" +
      "BgYWp///6+sBaLIIOQAKAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIBAwABAAAAIAAAAAMBAwABAAAACAAAAAYB" +
      "AwABAAAAAQAAABEBBAADAAAAFgEAABYBAwABAAAAAgAAABcBAwADAAAAEAEAABwBAwABAAAAAQAAAFMBAwABAAAA" +
      "AwAAAAAAAAAyADMAJAAIAAAAOgAAAG0AAAA=",
  },
  pillowFloat32Lzw2: {
    made: "PIL.Image.fromarray(pixels_of('float32', 5, 7)).save(path, compression='tiff_lzw', tiffinfo={278: 2, 317: 2})",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAGYAAACAP9/n9/gEAAAgQdAQeEQyEwcQQyIwdwQ+JgAIQyMweNxiNACAgIAAAAYCDAghAgBB4ECIRDIXDYQq" +
      "IKAIdFIhD4xFoCCAAAAOAgwIEQIAQeDQiFAACAB/v89j2AgACwAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMA" +
      "AQAAACAAAAADAQMAAQAAAAUAAAAGAQMAAQAAAAEAAAARAQQAAwAAAPYAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAPAA" +
      "AAAcAQMAAQAAAAEAAAA9AQMAAQAAAAIAAABTAQMAAQAAAAMAAAAAAAAAJgAfABgACAAAAC4AAABNAAAA",
  },
  pillowFloat32Deflate3: {
    made: "PIL.Image.fromarray(pixels_of('float32', 5, 7)).save(path, compression='tiff_adobe_deflate', tiffinfo={278: 2, 317: 3})",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAG4AAAB4nPvvwMjAwMBgz9jg4KCgYA/mMPyHUBAphvkKAiCwAcyBAQDeaQYBeJxzZAADeQEBDg4OjgQIDwoc" +
      "IVQ6SIaDQwNFDgBEpgIBeJxzZGBgYGSwTeTg4OBgqW5kAIH/jBAKAC5UBAALAAABAwABAAAABwAAAAEBAwABAAAA" +
      "BQAAAAIBAwABAAAAIAAAAAMBAwABAAAACAAAAAYBAwABAAAAAQAAABEBBAADAAAA/gAAABYBAwABAAAAAgAAABcB" +
      "AwADAAAA+AAAABwBAwABAAAAAQAAAD0BAwABAAAAAwAAAFMBAwABAAAAAwAAAAAAAAAoACEAHQAIAAAAMAAAAFEA" +
      "AAA=",
  },
  opencvUint8Deflate32946: {
    made: "cv2.imwrite(path, pixels_of('uint8', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 32946, cv2.IMWRITE_TIFF_PREDICTOR, 1, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqAEQAAAB4nGNgZGJmYWVj5+Dk4ubhBQAB1QBceJzj4xcQFBIWERUTl5CUkgYAB5MBIHick5GVk1dQ/A8ABCwB" +
      "twAMAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIBAwABAAAACAAAAAMBAwABAAAAsoAAAAYBAwABAAAAAQAAABEB" +
      "BAADAAAA4AAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAA2gAAABwBAwABAAAAAQAAAD0BAwABAAAA" +
      "AQAAAFMBAwABAAAAAQAAAAAAAAAWABYADwAIAAAAHgAAADQAAAA=",
  },
  opencvInt8Lzw2: {
    made: "cv2.imwrite(path, pixels_of('int8', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 5, cv2.IMWRITE_TIFF_PREDICTOR, 2, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "int8",
    height: 5,
    width: 7,
    base64:
      "SUkqACgAAACAIBAgGCQQDwWCwECAA4AwOCBWCQSAgIAHADA4GXoCAAwAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAA" +
      "AgEDAAEAAAAIAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMAAADEAAAAFQEDAAEAAAABAAAAFgEDAAEA" +
      "AAACAAAAFwEDAAMAAAC+AAAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAAUwEDAAEAAAACAAAAAAAAAAwACwAIAAgA" +
      "AAAUAAAAHwAAAA==",
  },
  opencvUint16Packbits: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 32773, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAFQAAAD/AAsBAAIAAwAEAAUABgANBwAIAAkACgALAAwADQANDgAPABAAEQASABMAFAANFQAWABcAGAAZABoA" +
      "GwALHAAdAB4AHwAgACEA//8ACwAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAWA" +
      "AAAGAQMAAQAAAAEAAAARAQQAAwAAAOoAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQQAAwAAAN4AAAAcAQMA" +
      "AQAAAAEAAABTAQMAAQAAAAEAAAAAAAAAHgAAAB4AAAAPAAAACAAAACYAAABEAAAA",
  },
  opencvInt16Lzw: {
    made: "cv2.imwrite(path, pixels_of('int16', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 5, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqADgAAACAABAAGBgAAwaEQcDwmGQeDwGAA4AAGBwWCQcABWDQuEQEgAcAABgcFgkEbx/gIAAMAAABAwABAAAA" +
      "BwAAAAEBAwABAAAABQAAAAIBAwABAAAAEAAAAAMBAwABAAAABQAAAAYBAwABAAAAAQAAABEBBAADAAAA1AAAABUB" +
      "AwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAAzgAAABwBAwABAAAAAQAAAD0BAwABAAAAAgAAAFMBAwABAAAA" +
      "AgAAAAAAAAASABAADQAIAAAAGgAAACoAAAA=",
  },
  opencvInt16Deflate32946P2: {
    made: "cv2.imwrite(path, pixels_of('int16', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 32946, cv2.IMWRITE_TIFF_PREDICTOR, 2, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqADoAAAB4nGNoYGxgZIBBdgZGJAgAGyYBFHic42NgRIKiKDwAA3IAMHick2FghMN79QAD+QF/AAwAAAEDAAEA" +
      "AAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAACygAAABgEDAAEAAAABAAAAEQEEAAMAAADWAAAA" +
      "FQEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMAAADQAAAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAAUwEDAAEA" +
      "AAACAAAAAAAAABQADwAOAAgAAAAcAAAAKwAAAA==",
  },
  opencvInt32Deflate2: {
    made: "cv2.imwrite(path, pixels_of('int32', 5, 7), [cv2.IMWRITE_TIFF_COMPRESSION, 8, cv2.IMWRITE_TIFF_PREDICTOR, 2, cv2.IMWRITE_TIFF_ROWSPERSTRIP, 2])",
    server: "decodes it",
    dtype: "int32",
    height: 5,
    width: 7,
    base64:
      "SUkqAEIAAAB4nGNgYGhghGAGdMyORQyGATVMARR4nONjYGBgxIFF8cgBAAbkADB4nJNhYGBgxILv/f9fDwAMbgN9" +
      "DAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAACAAAAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQA" +
      "AwAAAN4AAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAANgAAAAcAQMAAQAAAAEAAAA9AQMAAQAAAAIA" +
      "AABTAQMAAQAAAAIAAAAAAAAAFQASABMACAAAAB0AAAAvAAAA",
  },
  opencvFloat64: {
    made: "cv2.imwrite(path, pixels_of('float64', 5, 7))",
    server: "decodes it",
    dtype: "float64",
    height: 5,
    width: 7,
    base64:
      "SUkqACABAAD////////v/wAAAAAAAPA/AAAAAAAAAEAAAAAAAAAIQAAAAAAAABBAAAAAAAAAFEAAAAAAAAAYQAAA" +
      "AAAAABxAAAAAAAAAIEAAAAAAAAAiQAAAAAAAACRAAAAAAAAAJkAAAAAAAAAoQAAAAAAAACpAAAAAAAAALEAAAAAA" +
      "AAAuQAAAAAAAADBAAAAAAAAAMUAAAAAAAAAyQAAAAAAAADNAAAAAAAAANEAAAAAAAAA1QAAAAAAAADZAAAAAAAAA" +
      "N0AAAAAAAAA4QAAAAAAAADlAAAAAAAAAOkAAAAAAAAA7QAAAAAAAADxAAAAAAAAAPUAAAAAAAAA+QAAAAAAAAD9A" +
      "AAAAAAAAQEAAAAAAAIBAQP///////+9/CwAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAAEAAAAADAQMA" +
      "AQAAAAEAAAAGAQMAAQAAAAEAAAARAQQAAQAAAAgAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAUAAAAXAQQAAQAAABgB" +
      "AAAcAQMAAQAAAAEAAABTAQMAAQAAAAMAAAAAAAAA",
  },
  uint16LzwTableCleared: {
    made: "tiffcp -c lzw -r 32",
    server: "decodes it",
    dtype: "uint16",
    height: 32,
    width: 64,
    base64:
      "SUkqACQWAACAAAAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AA4AA8ABAABEABIABMABQABUABYABcABgAB" +
      "kABoABsABwAB0AB4AB8ACAACEACIACMACQACUACYACcACgACkACoACsACwAC0AC4AC8ADAADEADIADMADQADUADY" +
      "ADcADgADkADoADsADwAD0AD4AD8AEAAEEAEIAEMAEQAEUAEYAEcAEgAEkAEoAEsAEwAE0AE4AE8AFAAFEAFIAFMA" +
      "FQAFUAFYAFcAFgAFkAFoAFsAFwAF0AF4AF8AGAAGEAGIAGMAGQAGUAGYAGcAGgAGkAGoAGsAGwAG0AG4AG8AHAAH" +
      "EAHIAHMAHQAHUAHYAHcAHgAHkAHoAHsAHwAH0AH4AD+ABAAAQIAEEABBgAQgAEKABDAAQ4AEQABEgARQAEWABGAA" +
      "RoAEcABHgASAAEiABJAASYAEoABKgASwAEuABMAATIAE0ABNgATgAE6ABPAAT4AFAABQgAUQAFGABSAAUoAFMABT" +
      "gAVAAFSABVAAVYAFYABWgAVwAFeABYAAWIAFkABZgAWgAFqABbAAW4AFwABcgAXQAF2ABeAAXoAF8ABfgAYAAGCA" +
      "BhAAYYAGIABigAYwAGOABkAAZIAGUABlgAZgAGaABnAAZ4AGgABogAaQAGmABqAAaoAGsABrgAbAAGyABtAAbYAG" +
      "4ABugAbwAG+ABwAAcIAHEABxgAcgAHKABzAAc4AHQAB0gAdQAHWAB2AAdoAHcAB3gAeAAHiAB5AAeYAHoAB6gAew" +
      "AHuAB8AAfIAH0AB9gAfgAH6AB/AAf6BADgQBACAYAgIAICgCAwAgOAIEACBIAgUAIFgCBgAgaAIHACB4AggAIIgC" +
      "CQAgmAIKACCoAgsAILgCDAAgyAINACDYAg4AIOgCDwAg+AIQACEIAhEAIRgCEgAhKAITACE4AhQAIUgCFQAhWAIW" +
      "ACFoAhcAIXgCGAAhiAIZACGYAhoAIagCGwAhuAIcACHIAh0AIdgCHgAh6AIfACH4AiAAIggCIQAiGAIiACIoAiMA" +
      "IjgCJAAiSAIlACJYAiYAImgCJwAieAIoACKIAikAIpgCKgAiqAIrACK4AiwAIsgCLQAi2AIuACLoAi8AIvgCMAAj" +
      "CAIxACMYAjIAIygCMwAjOAI0ACNIAjUAI1gCNgAjaAI3ACN4AjgAI4gCOQAjmAI6ACOoAjsAI7gCPAAjyAI9ACPY" +
      "Aj4AI+gCPwAj+AIgAAiBACIIAIgwAiEACIUAIhgAiHACIgAIiQAiKACIsAIjAAiNACI4AIjwAiQACJEAIkgAiTAC" +
      "JQAIlQAiWACJcAImAAiZACJoAImwAicACJ0AIngAifACKAAIoQAiiACKMAIpAAilACKYAIpwAioACKkAIqgAirAC" +
      "KwAIrQAiuACK8AIsAAixACLIAIswAi0ACLUAItgAi3ACLgAIuQAi6ACLsAIvAAi9ACL4AIvwAjAACMEAIwgAjDAC" +
      "MQAIxQAjGACMcAIyAAjJACMoAIywAjMACM0AIzgAjPACNAAI0QAjSACNMAI1AAjVACNYAI1wAjYACNkAI2gAjbAC" +
      "NwAI3QAjeACN8AI4AAjhACOIAI4wAjkACOUAI5gAjnACOgAI6QAjqACOsAI7AAjtACO4AI7wAjwACPEAI8gAjzAC" +
      "PQAI9QAj2ACPcAI+AAj5ACPoAI+wAj8ACP0AI/gAj/IIwQAVAQBgCAIAIAoAgDACAOAIBAAgEgCAUAIBYAgGACAa" +
      "AIBwAgHgCAgAICIAgJACAmAICgAgKgCAsAIC4AgMACAyAIDQAgNgCA4AIDoAgPACA+AIEAAgQgCBEAIEYAgSACBK" +
      "AIEwAgTgCBQAIFIAgVACBWAIFgAgWgCBcAIF4AgYACBiAIGQAgZgCBoAIGoAgbACBuAIHAAgcgCB0AIHYAgeACB6" +
      "AIHwAgfgCCAAIIIAghACCGAIIgAgigCCMAII4AgkACCSAIJQAglgCCYAIJoAgnACCeAIKAAgogCCkAIKYAgqACCq" +
      "AIKwAgrgCCwAILIAgtACC2AILgAgugCC8AIL4AgwACDCAIMQAgxgCDIAIMoAgzACDOAINAAg0gCDUAINYAg2ACDa" +
      "AINwAg3gCDgAIOIAg5ACDmAIOgAg6gCDsAIO4Ag8ACDyAIPQAg9gCD4AIPoAg/ACD+AIQAAhAgCEEAIQYAhCACEK" +
      "AIQwAhDgCEQAIRIAhFACEWAIRgAhGgCEcAIR4AhIACEiAISQAhJgCEoAISoAhLACEuAITAAhMgCE0AITYAhOACE6" +
      "AITwAhPgCFAAIUIAhRACFGAIUgAhSgCFMAIU4AhUACFSAIVQAhVgCFYAIVoAhXACFeAIWAAhYgCFkAIWYAhaACFq" +
      "AIWwAhbgCFwAIXIAhdACF2AIXgAhegCF8AIX4AhgACGCAIYQAhhgCGIAIYoAhjACGOAIZAAhkgCGUAIZYAhmACGa" +
      "AIZwAhngCGgAIaIAhpACGmAIagAhqgCGsAIa4AhsACGyAIbQAhtgCG4AIboAhvACG+AIcAAhwgCHEAIcYAhyACHK" +
      "AIcwAhzgCHQAIdIAh1ACHWAIdgAh2gCHcAId4Ah4ACHiAIeQAh5gCHoAIeoAh7ACHuAIfAAh8gCH0AIfYAh+ACH6" +
      "AIfwAh/kGYNQMAe/wCADAKAMAwAwDgDAQAMBIAwFADAWAMBgAwGgDAcAMB4AwIADAiAMCQAwJgDAoAMCoAwLADAu" +
      "AMDAAwMgDA0AMDYAwOADA6AMDwAwPgDBAAMEIAwRADBGAMEgAwSgDBMAME4AwUADBSAMFQAwVgDBYAMFoAwXADBe" +
      "AMGAAwYgDBkAMGYAwaADBqAMGwAwbgDBwAMHIAwdADB2AMHgAwegDB8AMH4AwgADCCAMIQAwhgDCIAMIoAwjADCO" +
      "AMJAAwkgDCUAMJYAwmADCaAMJwAwngDCgAMKIAwpADCmAMKgAwqgDCsAMK4AwsADCyAMLQAwtgDC4AMLoAwvADC+" +
      "AMMAAwwgDDEAMMYAwyADDKAMMwAwzgDDQAMNIAw1ADDWAMNgAw2gDDcAMN4Aw4ADDiAMOQAw5gDDoAMOoAw7ADDu" +
      "AMPAAw8gDD0AMPYAw+ADD6AMPwAw/gDEAAMQIAxBADEGAGEIAGEKAGEMAGEOAGEQAGESAGEUAGEWAGEYAGEaAGEc" +
      "AGEeAGEgAGEiAGEkAGEmAGEoAGEqAGEsAGEuAGEwAGEyAGE0AGE2AGE4AGE6AGE8AGE+AGFAAGFCAGFEAGFGAGFI" +
      "AGFKAGFMAGFOAGFQAGFSAGFUAGFWAGFYAGFaAGFcAGFeAGFgAGFiAGFkAGFmAGFoAGFqAGFsAGFuAGFwAGFyAGF0" +
      "AGF2AGF4AGF6AGF8AGF+AGGAAGGCAGGEAGGGAGGIAGGKAGGMAGGOAGGQAGGSAGGUAGGWAGGYAGGaAGGcAGGeAGGg" +
      "AGGiAGGkAGGmAGGoAGGqAGGsAGGuAGGwAGGyAGG0AGG2AGG4AGG6AGG8AGG+AGHAAGHCAGHEAGHGAGHIAGHKAGHM" +
      "AGHOAGHQAGHSAGHUAGHWAGHYAGHaAGHcAGHeAGHgAGHiAGHkAGHmAGHoAGHqAGHsAGHuAGHwAGHyAGH0AGH2AGH4" +
      "AGH6AGH8AGH+IQYQoK4CAJH4AKAIAMAIAOAIAQAIASAIAUAIAWAIAYAIAaAIAcAIAeAIAgAIAiAIAkAIAmAIAoAI" +
      "AqAIAsAIAuAIAwAIAyAIA0AIA2AIA4AIA6AIA8AIA+AIBAAIBCAIBEAIBGAIBIAIBKAIBMAIBOAIBQAIBSAIBUAI" +
      "BWAIBYAIBaAIBcAIBeAIBgAIBiAIBkAIBmAIBoAIBqAIBsAIBuAIBwAIByAIB0AIB2AIB4AIB6AIB8AIB+AICAAI" +
      "CCAICEAICGAICIAICKAICMAICOAICQAICSAICUAICWAICYAICaAICcAICeAICgAICiAICkAICmAICoAICqAICsAI" +
      "CuAICwAICyAIC0AIC2AIC4AIC6AIC8AIC+AIDAAIDCAIDEAIDGAIDIAIDKAIDMAIDOAIDQAIDSAIDUAIDWAIDYAI" +
      "DaAIDcAIDeAIDgAIDiAIDkAIDmAIDoAIDqAIDsAIDuAIDwAIDyAID0AID2AID4AID6AID8AID+AIEAAIECAIEEAI" +
      "EGAIEIAIEKAIEMAIEOAIEQAIESAIEUAIEWAIEYAIEaAIEcAIEeAIEgAIEiAIEkAIEmAIEoAIEqAIEsAIEuAIEwAI" +
      "EyAIE0AIE2AIE4AIE6AIE8AIE+AIFAAIFCAIFEAIFGAIFIAIFKAIFMAIFOAIFQAIFSAIFUAIFWAIFYAIFaAIFcAI" +
      "FeAIFgAIFiAIFkAIFmAIFoAIFqAIFsAIFuAIFwAIFyAIF0AIF2AIF4AIF6AIF8AIF+AIGAAIGCAIGEAIGGAIGIAI" +
      "GKAIGMAIGOAIGQAIGSAIGUAIGWAIGYAIGaAIGcAIGeAIGgAIGiAIGkAIGmAIGoAIGqAIGsAIGuAIGwAIGyAIG0AI" +
      "G2AIG4AIG6AIG8AIG+AIHAAIHCAIHEAIHGAIHIAIHKAIHMAIHOAIHQAIHSAIHUAIHWAIHYAIHaAIHcAIHeAIHgAI" +
      "HiAIHkAIHmAIHoAIHqAIHsAIHuAIHwAIHyAIH0AIH2AIH4AIH6AIH8AIH+IUYUoO4HH8ALXwAMAKAOAKAQAKASAK" +
      "AUAKAWAKAYAKAaAKAcAKAeAKAgAKAiAKAkAKAmAKAoAKAqAKAsAKAuAKAwAKAyAKA0AKA2AKA4AKA6AKA8AKA+AK" +
      "BAAKBCAKBEAKBGAKBIAKBKAKBMAKBOAKBQAKBSAKBUAKBWAKBYAKBaAKBcAKBeAKBgAKBiAKBkAKBmAKBoAKBqAK" +
      "BsAKBuAKBwAKByAKB0AKB2AKB4AKB6AKB8AKB+AKCAAKCCAKCEAKCGAKCIAKCKAKCMAKCOAKCQAKCSAKCUAKCWAK" +
      "CYAKCaAKCcAKCeAKCgAKCiAKCkAKCmAKCoAKCqAKCsAKCuAKCwAKCyAKC0AKC2AKC4AKC6AKC8AKC+AKDAAKDCAK" +
      "DEAKDGAKDIAKDKAKDMAKDOAKDQAKDSAKDUAKDWAKDYAKDaAKDcAKDeAKDgAKDiAKDkAKDmAKDoAKDqAKDsAKDuAK" +
      "DwAKDyAKD0AKD2AKD4AKD6AKD8AKD+AKEAAKECAKEEAKEGAKEIAKEKAKEMAKEOAKEQAKESAKEUAKEWAKEYAKEaAK" +
      "EcAKEeAKEgAKEiAKEkAKEmAKEoAKEqAKEsAKEuAKEwAKEyAKE0AKE2AKE4AKE6AKE8AKE+AKFAAKFCAKFEAKFGAK" +
      "FIAKFKAKFMAKFOAKFQAKFSAKFUAKFWAKFYAKFaAKFcAKFeAKFgAKFiAKFkAKFmAKFoAKFqAKFsAKFuAKFwAKFyAK" +
      "F0AKF2AKF4AKF6AKF8AKF+AKGAAKGCAKGEAKGGAKGIAKGKAKGMAKGOAKGQAKGSAKGUAKGWAKGYAKGaAKGcAKGeAK" +
      "GgAKGiAKGkAKGmAKGoAKGqAKGsAKGuAKGwAKGyAKG0AKG2AKG4AKG6AKG8AKG+AKHAAKHCAKHEAKHGAKHIAKHKAK" +
      "HMAKHOAKHQAKHSAKHUAKHWAKHYAKHaAKHcAKHeAKHgAKHiAKHkAKHmAKHoAKHqAKHsAKHuAKHwAKHyAKH0AKH2AK" +
      "H4AKH6AKH8AKH+IYYYoS4LIBX0ANnmAOAMAQAMASAMAUAMAWAMAYAMAaAMAcAMAeAMAgAMAiAMAkAMAmAMAoAMAq" +
      "AMAsAMAuAMAwAMAyAMA0AMA2AMA4AMA6AMA8AMA+AMBAAMBCAMBEAMBGAMBIAMBKAMBMAMBOAMBQAMBSAMBUAMBW" +
      "AMBYAMBaAMBcAMBeAMBgAMBiAMBkAMBmAMBoAMBqAMBsAMBuAMBwAMByAMB0AMB2AMB4AMB6AMB8AMB+AMCAAMCC" +
      "AMCEAMCGAMCIAMCKAMCMAMCOAMCQAMCSAMCUAMCWAMCYAMCaAMCcAMCeAMCgAMCiAMCkAMCmAMCoAMCqAMCsAMCu" +
      "AMCwAMCyAMC0AMC2AMC4AMC6AMC8AMC+AMDAAMDCAMDEAMDGAMDIAMDKAMDMAMDOAMDQAMDSAMDUAMDWAMDYAMDa" +
      "AMDcAMDeAMDgAMDiAMDkAMDmAMDoAMDqAMDsAMDuAMDwAMDyAMD0AMD2AMD4AMD6AMD8AMD+AMEAAMECAMEEAMEG" +
      "AMEIAMEKAMEMAMEOAMEQAMESAMEUAMEWAMEYAMEaAMEcAMEeAMEgAMEiAMEkAMEmAMEoAMEqAMEsAMEuAMEwAMEy" +
      "AME0AME2AME4AME6AME8AME+AMFAAMFCAMFEAMFGAMFIAMFKAMFMAMFOAMFQAMFSAMFUAMFWAMFYAMFaAMFcAMFe" +
      "AMFgAMFiAMFkAMFmAMFoAMFqAMFsAMFuAMFwAMFyAMF0AMF2AMF4AMF6AMF8AMF+AMGAAMGCAMGEAMGGAMGIAMGK" +
      "AMGMAMGOAMGQAMGSAMGUAMGWAMGYAMGaAMGcAMGeAMGgAMGiAMGkAMGmAMGoAMGqAMGsAMGuAMGwAMGyAMG0AMG2" +
      "AMG4AMG6AMG8AMG+AMHAAMHCAMHEAMHGAMHIAMHKAMHMAMHOAMHQAMHSAMHUAMHWAMHYAMHaAMHcAMHeAMHgAMHi" +
      "AMHkAMHmAMHoAMHqAMHsAMHuAMHwAMHyAMH0AMH2AMH4AMH6AMH8AMH+IcYcoW4PIFX5nqAP3aAQAOASAOAUAOAW" +
      "AOAYAOAaAOAcAOAeAOAgAOAiAOAkAOAmAOAoAOAqAOAsAOAuAOAwAOAyAOA0AOA2AOA4AOA6AOA8AOA+AOBAAOBC" +
      "AOBEAOBGAOBIAOBKAOBMAOBOAOBQAOBSAOBUAOBWAOBYAOBaAOBcAOBeAOBgAOBiAOBkAOBmAOBoAOBqAOBsAOBu" +
      "AOBwAOByAOB0AOB2AOB4AOB6AOB8AOB+AOCAAOCCAOCEAOCGAOCIAOCKAOCMAOCOAOCQAOCSAOCUAOCWAOCYAOCa" +
      "AOCcAOCeAOCgAOCiAOCkAOCmAOCoAOCqAOCsAOCuAOCwAOCyAOC0AOC2AOC4AOC6AOC8AOC+AODAAODCAODEAODG" +
      "AODIAODKAODMAODOAODQAODSAODUAODWAODYAODaAODcAODeAODgAODiAODkAODmAODoAODqAODsAODuAODwAODy" +
      "AOD0AOD2AOD4AOD6AOD8AOD+AOEAAOECAOEEAOEGAOEIAOEKAOEMAOEOAOEQAOESAOEUAOEWAOEYAOEaAOEcAOEe" +
      "IAB0gB0iB0kB0mB0oB0qB0sB0uB0wB0yB00B02B04B06B08B0+B1AB1CB1EB1GB1IB1KB1MB1OB1QB1SB1UB1WB1" +
      "YB1aB1cB1eB1gB1iB1kB1mB1oB1qB1sB1uB1wB1yB10B12B14B16B18B1+B2AB2CB2EB2GB2IB2KB2MB2OB2QB2S" +
      "B2UB2WB2YB2aB2cB2eB2gB2iB2kB2mB2oB2qB2sB2uB2wB2yB20B22B24B26B28B2+B3AB3CB3EB3GB3IB3KB3MB" +
      "3OB3QB3SB3UB3WB3YB3aB3cB3eB3gB3iB3kB3mB3oB3qB3sB3uB3wB3yB30B32B34B36B38B3+/4CAwAAAEDAAEA" +
      "AABAAAAAAQEDAAEAAAAgAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAEAAAAIAAAA" +
      "EgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAAgAAAAFwEEAAEAAAAcFgAAHAEDAAEAAAABAAAAUwEDAAEA" +
      "AAABAAAAAAAAAA==",
  },
  uint16PackbitsStripsLsbFirst: {
    made: "tiffcp -f lsb2msb -r 2 -c packbits",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAFQAAAD/ANCAAEAAwAAgAKAAYACw4AAQAJAAUADQADAAsACwcADwAAgAiABIAMgAKACwqABoAOgAGACYAFgA" +
      "2ADQOAC4AHgA+AAEAIQA//8ADQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAWA" +
      "AAAGAQMAAQAAAAEAAAAKAQMAAQAAAAIAAAARAQQAAwAAAAIBAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMA" +
      "AQAAAAIAAAAXAQQAAwAAAPYAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAEAAAAAAAAAHgAAAB4AAAAPAAAACAAAACYA" +
      "AABEAAAA",
  },
  int16Lzw2StripsLsbFirstBe: {
    made: "tiffcp -f lsb2msb -B -r 2 -c lzw:2",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "TU0AKgAAADgBBAAQABBA0ODBQgIPGSJsQAEAgAMAMEiwoCEAQA0eJkRAAQDAAQAwSLCgAPnbCwgADgEAAAMAAAAB" +
      "AAcAAAEBAAMAAAABAAUAAAECAAMAAAABABAAAAEDAAMAAAABAAUAAAEGAAMAAAABAAEAAAEKAAMAAAABAAIAAAER" +
      "AAQAAAADAAAA7AESAAMAAAABAAEAAAEVAAMAAAABAAEAAAEWAAMAAAABAAIAAAEXAAMAAAADAAAA5gEcAAMAAAAB" +
      "AAEAAAE9AAMAAAABAAIAAAFTAAMAAAABAAIAAAAAAAAAEQARAA4AAAAIAAAAGQAAACo=",
  },
  float32Deflate3TilesLsbFirst: {
    made: "tiffcp -f lsb2msb -t -w 16 -l 16 -c zip:3",
    server: "decodes it",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqAO4AAAAeOd/3AxMAQAhJgYNxjYODgoAQIAQF+GSAoP+LH3EVOmLscCoDAgAchY/xjQVBvCRX50KLsyMqwkV+" +
      "7GQqCKJFfzAsv2gkV/dCy/RiNX4WPTVh1yYgwfogL9zFj/FMRUHpIC/xQYWwAAHgCIAeOc4/4xMAQAhJgYN5hYOD" +
      "goAQIAQGQMB+By/4odMeFeHAoAgLcwchY+bcQ0FAbwkV+6coTXZkZVhIr+W8RkKAiiRX9wLL9oJFf6oWX6MQF+5h" +
      "ofwsQPE9IZcmIMH6IC/r+IKn2y6MRQHoMRVP/4sfxQYWwADp45iAAA8AAAEDAAEAAAARAAAAAQEDAAEAAAAJAAAA" +
      "AgEDAAEAAAAgAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAACgEDAAEAAAACAAAAEgEDAAEAAAABAAAAFQEDAAEA" +
      "AAABAAAAHAEDAAEAAAABAAAAPQEDAAEAAAADAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAACoAQAA" +
      "RQEDAAIAAABsAHkAUwEDAAEAAAADAAAAAAAAAAgAAAB0AAAA",
  },
} satisfies Record<string, ImageFixture>;

/**
 * TIFFs whose strips or tiles hold more data than the bytes that they must give, which libtiff
 * leaves unread: bytes after a zlib stream, a zlib stream without its Adler-32, a last strip of
 * more rows than the image has left, the codes of rows past the image, or a byte after PackBits.
 */
export const TIFF_DATA_AFTER_FIXTURES = {
  uint16DeflateStripBytesAfter: {
    made: "tiffcp -c zip -r 2, its last strip then moved to the end, 2 zero bytes after it",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAGAAAAB4nAXBhQEAIAwAIHTWjP/fFSiq0HTDtKTtuJ4PA6oAXHicBcEHAQAgDAAgEnjn799TSLKiarowTMt2" +
      "XM8HDyYBIHick2GQZZBjkGdQYFBk+P8fAAlXArYADAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAA" +
      "AAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAAPwAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMA" +
      "AQAAAAIAAAAXAQMAAwAAAPYAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAEAAAAAAAAAIAAhABgACAAAACgAAAAIAQAA" +
      "eJyTYZBlkGOQZ1BgUGT4/x8ACVcCtgAA",
  },
  float64DeflateTileBytesAfter: {
    made: "tiffcp -c zip -t -w 16 -l 16, its second tile then moved to the end, 2 zero bytes after it",
    server: "decodes it",
    dtype: "float64",
    height: 9,
    width: 17,
    base64:
      "SUkqABgCAAB4nO3LOU5cARAE0A4JCQgICBBCCCFkiR0MmM++bzb7Yo99kj7KHKWPwg3gBoPwf5yBZDp5qip1r/dx" +
      "r734f28brdG0DHCQQxzmCEc5xnFOcJJTnOY3znCWc5znAhe5xGWu8DtXucZ1/uAGG262JmNLZmzLjB2ZsSsz9mTG" +
      "vsw4kD891B/JjGOZcSIzTmXGmcw4lxkXrQ2Tcalnshg/7UwW45edyWJc2Zmsz/5az2Lc2Jksxq2dyWLc2Zksxr2e" +
      "xXjwx2QxHu1MFuPJzmQxnu0sxm89k8X4Y2eyGJ3WUTbsMNllMf76Y8MOk10WXxj//LNhh8kuiy/sX//69yX3Dpqq" +
      "frx4nO3Ot01EURAF0AkJCQgICBBCCCGEEN7vx3vv/YdGeKVsKVPKdgAdgGDP1kCykxzdO3p/fsTvTFZ/xFejbcg9" +
      "7GUf+znAQQ5xmCMc5RjHOdG2VPIUpznDWc5xngtc5BKXucJVrrHBzt19/7Eub8iMTZmxJTO2ZcaOzNiVGXsy80x/" +
      "oGccyowjmXEsM05kxqnMcKdi6dy91p/rmYwLexYm49Kehcm4smdhdvp7vf9Ixo09C5Nxa8/CZNzZszAZnbvPejke" +
      "vGNhMh7tWZiMJ3sWJsO9iq1a/6JnYTJe7VmYDN8ZZMWahU1mXX3/zedH+92bd6xZ2GSyxXh3lxVrFjaZbLE73enO" +
      "v8wPCet/GAANAAABAwABAAAAEQAAAAEBAwABAAAACQAAAAIBAwABAAAAQAAAAAMBAwABAAAACAAAAAYBAwABAAAA" +
      "AQAAABIBAwABAAAAAQAAABUBAwABAAAAAQAAABwBAwABAAAAAQAAAEIBAwABAAAAEAAAAEMBAwABAAAAEAAAAEQB" +
      "BAACAAAAugIAAEUBAwACAAAAAgEPAVMBAwABAAAAAwAAAAAAAAAIAAAAwgIAAHic7c63TURREAXQCQkJCAgIEEII" +
      "IYQQ3u/He+/9h0Z4pWwpU8p2AB2AYM/WQLKTHN07en9+xO9MVn/EV6NtyD3sZR/7OcBBDnGYIxzlGMc50bZU8hSn" +
      "OcNZznGeC1zkEpe5wlWuscHO3X3/sS5vyIxNmbElM7Zlxo7M2JUZezLzTH+gZxzKjCOZcSwzTmTGqcxwp2Lp3L3W" +
      "n+uZjAt7Fibj0p6FybiyZ2F2+nu9/0jGjT0Lk3Frz8Jk3NmzMBmdu896OR68Y2EyHu1ZmIwnexYmw72KrVr/omdh" +
      "Ml7tWZgM3xlkxZqFTWZdff/N50f73Zt3rFnYZLLFeHeXFWsWNplssTvd6c6/zA8J638YAAA=",
  },
  float32Deflate3StripNoAdler: {
    made: "tiffcp -c zip:3 -r 2, its first strip then moved to the end without its Adler-32",
    server: "decodes it",
    dtype: "float32",
    height: 5,
    width: 7,
    base64:
      "SUkqAGYAAAB4nPvvwMgABPaMDQ4OCgr2YA7DfwgFkWKYryAAAhsYkAEA3mkGAXicc2QAA3kBAQ4gSGBABo4QKp0D" +
      "DDRQ5ABEpgIBeJxzZGBgYGSwTeQAApbqRgYQ+M8IoQAuVAQADQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMA" +
      "AQAAACAAAAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAAA4BAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEA" +
      "AAAWAQMAAQAAAAIAAAAXAQMAAwAAAAgBAAAcAQMAAQAAAAEAAAA9AQMAAQAAAAMAAABTAQMAAQAAAAMAAAAAAAAA" +
      "IgAdABsAGgEAAC4AAABLAAAAeJz778DIAAT2jA0ODgoK9mAOw38IBZFimK8gAAIbGJABAA==",
  },
  int16DeflateLastStripLonger: {
    made: "tiffcp -c zip -r 3 of 7 rows, then tiffset -s 257 5",
    server: "decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqABwBAAB4nAXBgQFAIAAAsCkihcLBnd5mLIJotUl2h+xUVJfbo+len98EILIBU3icBcG3AYAgAACwbGJhFAQL" +
      "cqmnS7JLskNRnS63R/Pq/m8SzBarTTQAQTkDJHic42PgZxBgEGQQYhBmEGEAAAOOAHgMAAABAwABAAAABwAAAAEB" +
      "AwABAAAABwAAAAIBAwABAAAAEAAAAAMBAwABAAAACAAAAAYBAwABAAAAAQAAABEBBAADAAAAEAEAABIBAwABAAAA" +
      "AQAAABUBAwABAAAAAQAAABYBAwABAAAAAwAAABcBAwADAAAACgEAABwBAwABAAAAAQAAAFMBAwABAAAAAgAAAAAA" +
      "AAApAC0AFgAIAAAAMQAAAF4AAAAMAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIBAwABAAAAEAAAAAMBAwABAAAA" +
      "CAAAAAYBAwABAAAAAQAAABEBBAADAAAAuAEAABIBAwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAAAwAAABcB" +
      "AwADAAAAsgEAABwBAwABAAAAAQAAAFMBAwABAAAAAgAAAAAAAAApAC0AFgAIAAAAMQAAAF4AAAA=",
  },
  uint16LzwStripCodesAfter: {
    made: "tiffcp -c lzw -r 7 of 7 rows, then tiffset -s 257 5",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAAABAACAAAAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AA4AA8ABAABEABIABMABQABUABYABcABgAB" +
      "kABoABsABwAB0AB4AB8ACAACEAP9/xCJRSLRiNRyPSCRSSTSiVQEAAwAAAEDAAEAAAAHAAAAAQEDAAEAAAAHAAAA" +
      "AgEDAAEAAAAQAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAEAAAAIAAAAEgEDAAEAAAABAAAAFQEDAAEA" +
      "AAABAAAAFgEDAAEAAAAHAAAAFwEEAAEAAABhAAAAHAEDAAEAAAABAAAAUwEDAAEAAAABAAAAAAAAAAwAAAEDAAEA" +
      "AAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAEAAAAIAAAA" +
      "EgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAAHAAAAFwEEAAEAAABhAAAAHAEDAAEAAAABAAAAUwEDAAEA" +
      "AAABAAAAAAAAAA==",
  },
  uint8PackbitsStripByteAfter: {
    made: "tiffcp -c packbits -r 2, its last strip then moved to the end, a zero byte after it",
    server: "decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqADAAAAAGAAECAwQFBgYHCAkKCwwNBg4PEBESExQGFRYXGBkaGwYcHR4fICH/DAAAAQMAAQAAAAcAAAABAQMA" +
      "AQAAAAUAAAACAQMAAQAAAAgAAAADAQMAAQAAAAWAAAAGAQMAAQAAAAEAAAARAQQAAwAAANIAAAASAQMAAQAAAAEA" +
      "AAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQQAAwAAAMYAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAEAAAAAAAAA" +
      "EAAAABAAAAAJAAAACAAAABgAAADeAAAABhwdHh8gIf8A",
  },
  int8PackbitsLastStripLonger: {
    made: "tiffcp -c packbits -r 3 of 7 rows, then tiffset -s 257 5",
    server: "decodes it",
    dtype: "int8",
    height: 5,
    width: 7,
    base64:
      "SUkqAO4AAAAGgAECAwQFBgYHCAkKCwwNBg4PEBESExQGFRYXGBkaGwYcHR4fICF/BgcICQoLDA0GDg8QERITFAwA" +
      "AAEDAAEAAAAHAAAAAQEDAAEAAAAHAAAAAgEDAAEAAAAIAAAAAwEDAAEAAAAFgAAABgEDAAEAAAABAAAAEQEEAAMA" +
      "AADiAAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAADAAAAFwEEAAMAAADWAAAAHAEDAAEAAAABAAAA" +
      "UwEDAAEAAAACAAAAAAAAABgAAAAYAAAACAAAAAgAAAAgAAAAOAAAAAwAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAA" +
      "AgEDAAEAAAAIAAAAAwEDAAEAAAAFgAAABgEDAAEAAAABAAAAEQEEAAMAAACQAQAAEgEDAAEAAAABAAAAFQEDAAEA" +
      "AAABAAAAFgEDAAEAAAADAAAAFwEEAAMAAACEAQAAHAEDAAEAAAABAAAAUwEDAAEAAAACAAAAAAAAABgAAAAYAAAA" +
      "CAAAAAgAAAAgAAAAOAAAAA==",
  },
} satisfies Record<string, ImageFixture>;

/**
 * A TIFF of uint8 numbers where 0 is white (Photometric 0), compressed with LZW, that stores the
 * pixels of `pixelsOf("uint8", 5, 7)`.
 */
export const UINT8_MIN_IS_WHITE_FIXTURE = {
  made: "tiffset -s 262 0, then tiffcp -c lzw -r 2",
  server: "inverts its numbers (OpenCV), and reads these pixels from the file before tiffcp",
  dtype: "uint8",
  height: 5,
  width: 7,
  base64:
    "SUkqADgAAACAAAAgIBgQCgYDggEgoFgwGwGAA4HhAIhIJhQKhYLhgMhoNwGABwOh4PiAQv+AgAAMAAABAwABAAAA" +
    "BwAAAAEBAwABAAAABQAAAAIBAwABAAAACAAAAAMBAwABAAAABQAAAAYBAwABAAAAAAAAABEBBAADAAAA1AAAABIB" +
    "AwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAAzgAAABwBAwABAAAAAQAAAFMBAwABAAAA" +
    "AQAAAAAAAAASABIACwAIAAAAGgAAACwAAAA=",
} satisfies ImageFixture;

/**
 * TIFFs of `pixelsOf(dtype, 5, 7)` whose first image names a tag twice. tiffcp wrote each in strips
 * of 2 rows, then a new first IFD at the end of the file gave a second entry of the tag right
 * after the first, of another value. libtiff reads the first entry, whatever it holds, and
 * ignores the other: it read back these pixels from each of them (`tiffcp -c none`), but from the
 * last, whose first SampleFormat holds no value, which it refuses. The server reads the first
 * entry too, and these pixels from each of them.
 */
export const TIFF_REPEATED_TAG_FIXTURES = {
  int16LzwSampleFormatRepeated: {
    made: "tiffcp -c lzw -r 2, its SampleFormat 2, then a second SampleFormat 1",
    server: "reads its first SampleFormat, and decodes it",
    dtype: "int16",
    height: 5,
    width: 7,
    base64:
      "SUkqAAYBAACAABAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AQEgAOAAPAAQAARAASAATAAUAAVAAWAAXAA" +
      "YAAZAAaAAbAEBIAHAAHQAHgAHwAIAAIQA/z/AQwAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAA" +
      "AwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMAAAD6AAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEA" +
      "AAACAAAAFwEDAAMAAAD0AAAAHAEDAAEAAAABAAAAUwEDAAEAAAACAAAAAAAAACIAIgASAAgAAAAqAAAATAAAAA0A" +
      "AAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMA" +
      "AAD6AAAAEgEDAAEAAAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMAAAD0AAAAHAEDAAEAAAABAAAA" +
      "UwEDAAEAAAACAAAAUwEDAAEAAAABAAAAAAAAAA==",
  },
  uint16DeflateCompressionRepeated: {
    made: "tiffcp -c zip -r 2, its Compression 8, then a second Compression 1",
    server: "reads its first Compression, and decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAAgBAAB4nAXBhQEAIAwAIHTWjP/fFSiq0HTDtKTtuJ4PA6oAXHicBcEHAQAgDAAgEnjn799TSLKiarowTMt2" +
      "XM8HDyYBIHick2GQZZBjkGdQYFBk+P8fAAlXArYADAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAA" +
      "AAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAAPwAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMA" +
      "AQAAAAIAAAAXAQMAAwAAAPYAAAAcAQMAAQAAAAEAAABTAQMAAQAAAAEAAAAAAAAAIAAhABYACAAAACgAAABJAAAA" +
      "DQAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAgAAAADAQMAAQAAAAEAAAAGAQMA" +
      "AQAAAAEAAAARAQQAAwAAAPwAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAPYA" +
      "AAAcAQMAAQAAAAEAAABTAQMAAQAAAAEAAAAAAAAA",
  },
  uint8BitsPerSampleRepeated: {
    made: "tiffcp -c none -r 2, its BitsPerSample 8, then a second BitsPerSample 16",
    server: "reads its first BitsPerSample, and decodes it",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "SUkqANQAAAAAAQIDBAUGBwgJCgsMDQ4PEBESExQVFhcYGRobHB0eHyAh/wAMAAABAwABAAAABwAAAAEBAwABAAAA" +
      "BQAAAAIBAwABAAAACAAAAAMBAwABAAAAAQAAAAYBAwABAAAAAQAAABEBBAADAAAAyAAAABIBAwABAAAAAQAAABUB" +
      "AwABAAAAAQAAABYBAwABAAAAAgAAABcBAwADAAAAwgAAABwBAwABAAAAAQAAAFMBAwABAAAAAQAAAAAAAAAOAA4A" +
      "BwAIAAAAFgAAACQAAAANAAABAwABAAAABwAAAAEBAwABAAAABQAAAAIBAwABAAAACAAAAAIBAwABAAAAEAAAAAMB" +
      "AwABAAAAAQAAAAYBAwABAAAAAQAAABEBBAADAAAAyAAAABIBAwABAAAAAQAAABUBAwABAAAAAQAAABYBAwABAAAA" +
      "AgAAABcBAwADAAAAwgAAABwBAwABAAAAAQAAAFMBAwABAAAAAQAAAAAAAAA=",
  },
  uint16SampleFormatOfNoValueFirst: {
    made: "tiffcp -c none -r 2, its SampleFormat of no value, then a second SampleFormat 2",
    server: "reads its first SampleFormat, of no value, as a missing tag: unsigned numbers",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAPYAAAAAAAEAAgADAAQABQAGAAcACAAJAAoACwAMAA0ADgAPABAAEQASABMAFAAVABYAFwAYABkAGgAbABwA" +
      "HQAeAB8AIAAhAP//DAAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAEAAAAGAQMA" +
      "AQAAAAEAAAARAQQAAwAAAOoAAAASAQMAAQAAAAEAAAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAOQA" +
      "AAAcAQMAAQAAAAEAAABTAQMAAAAAAAEAAAAAAAAAHAAcAA4ACAAAACQAAABAAAAADQAAAQMAAQAAAAcAAAABAQMA" +
      "AQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAEAAAAGAQMAAQAAAAEAAAARAQQAAwAAAOoAAAASAQMAAQAAAAEA" +
      "AAAVAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAOQAAAAcAQMAAQAAAAEAAABTAQMAAAAAAAEAAABTAQMA" +
      "AQAAAAIAAAAAAAAA",
  },
} satisfies Record<string, ImageFixture>;

/** Interlaced PNGs (Adam7), of 8 and 16 bits. */
export const PNG_FIXTURES = {
  png16Adam7: {
    made: "adam7_png(pixels_of('uint16', 7, 9), 16, idat_pieces=2): rows filtered 0, 1, 2, 3, 4, 0, \u2026",
    server: "decodes it",
    dtype: "uint16",
    height: 7,
    width: 9,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAkAAAAHEAAAAAHYZ9RpAAAALElEQVR42l3MvQ5AUAxA4dPb3vgZERGTwWAwExFP" +
      "78EoBiHf0rQnBUgFC/QMjEogmn9T0/oAAAArSURBVM8GBRU1Da0w+dode0BQIolSkl/Mu/sIMwsrm5B59RE8+lG6" +
      "58HrBLqSBZ7vf0oLAAAAAElFTkSuQmCC",
  },
  png8Adam7: {
    made: "adam7_png(pixels_of('uint8', 11, 13), 8, idat_pieces=3): rows filtered 0, 1, 2, 3, 4, 0, \u2026",
    server: "decodes it",
    dtype: "uint8",
    height: 11,
    width: 13,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAA0AAAALCAAAAAH23mgrAAAAKElEQVR42mNg4GDM4GBi4WHOsmAxYWFhYWBi42I0" +
      "Y2FhMjExYZbiFxAUEhZh1jeluQAAAChJREFUMWECA4amlraOrp7/jIwQvhQYMGvwgQCLFERNZnZufmExYzNECS8f" +
      "xHOH6RIAAAAmSURBVAhRMXEJSWZFPiTAIsWIBBiiY2Lj4hMSk5JTUtPSGUuR5QD7VhMaDob4rgAAAABJRU5ErkJg" +
      "gg==",
  },
  png16Adam7Narrow: {
    made: "adam7_png(pixels_of('uint16', 10, 3), 16, idat_pieces=1): rows filtered 0, 1, 2, 3, 4, 0, \u2026",
    server: "decodes it",
    dtype: "uint16",
    height: 10,
    width: 3,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAMAAAAKEAAAAAFz21d+AAAAPUlEQVR42h2JUQrAIAzF8qr0y6EyBuL9D7dbbK3k" +
      "KwkgltEKVmmwhWMRMqmGcInb8MIhkwI6gymetNj49/4xOAMGODfHRgAAAABJRU5ErkJggg==",
  },
  png16Adam7OnePixel: {
    made: "adam7_png(pixels_of('uint16', 1, 1), 16, idat_pieces=1): rows filtered 0, 1, 2, 3, 4, 0, \u2026",
    server: "decodes it",
    dtype: "uint16",
    height: 1,
    width: 1,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABEAAAAAEd6XeAAAAAC0lEQVR42mP4/x8AAwAB/2+Bq7YAAAAASUVORK5C" +
      "YII=",
  },
} satisfies Record<string, ImageFixture>;

/**
 * PNGs that are not interlaced, of 8 and 16 bits, that libpng wrote through OpenCV with one of the
 * five filters of PNG for all their rows, and that Pillow wrote with its own choice of them.
 */
export const PLAIN_PNG_FIXTURES = {
  uint16PlainNone: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_NONE])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAO0lEQVQIHQ3BBwJCAAAAwCNUiIzskf8/EndugdBD" +
      "JJbw9PKWyuQ+FEpflVqj5afTG4wmM4vVZvd3nOcFO1cEMKZn6X4AAAAASUVORK5CYII=",
  },
  uint16PlainSub: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_SUB])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAKklEQVQIHQXBIQEAIBAAsZ3CvcPRPxZVYAtJkrIk" +
      "ScpIkpQtSVKOJOndDw/nAkaJLhXvAAAAAElFTkSuQmCC",
  },
  uint16PlainUp: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_UP])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAKklEQVQIHQXBBwGAAAAEIXzH9e9oD4XhMKfL7Zkk" +
      "SZokSZokSZokSd/7AyDFAsA20K9YAAAAAElFTkSuQmCC",
  },
  uint16PlainAverage: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_AVG])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAL0lEQVQIHQXBsQ2DAAAEMcOfRIGUIvsvxyRgD4fT" +
      "aaa5JEmaW5Kk+UmSNH9J0vt8GiUCja0zAdMAAAAASUVORK5CYII=",
  },
  uint16PlainPaeth: {
    made: "cv2.imwrite(path, pixels_of('uint16', 5, 7), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAKUlEQVQIHQXBAQnAQBAEsQwsnH+Db6VNhiRJc5Ik" +
      "zUmSNCdJ0pwk6Xs/DsQCK0Ezj0AAAAAASUVORK5CYII=",
  },
  uint16PlainPillow: {
    made: "PIL.Image.fromarray(pixels_of('uint16', 5, 7)).save(path): rows filtered 1, 1, 4, 4, 4",
    server: "decodes it",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFEAAAAAD8YXVHAAAAGElEQVR4nGNkYGBgREBGBnZkLgvx3P/3AA0vAiUw" +
      "iVKIAAAAAElFTkSuQmCC",
  },
  uint8PlainNone: {
    made: "cv2.imwrite(path, pixels_of('uint8', 9, 11), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_NONE])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAdElEQVQIHWNgYGRiZmFlY+fg5GLg5uHl4xcQFBIW" +
      "EWUQE5eQlJKWkZWTV2BQVFJWUVVT19DU0mbQ0dXTNzA0MjYxNWMwt7C0sraxtbN3cGRwcnZxdXP38PTy9mHw9fMP" +
      "CAwKDgkNC2eIiIyKjomNi09I/A8AqDsTkY1rpuIAAAAASUVORK5CYII=",
  },
  uint8PlainSub: {
    made: "cv2.imwrite(path, pixels_of('uint8', 9, 11), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_SUB])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAKUlEQVQIHWNkYEQAbkYEEGNEAEVGBNBhRABzRgRw" +
      "YkQAX0YEiGCEgXkAUkgCjW5PCuwAAAAASUVORK5CYII=",
  },
  uint8PlainUp: {
    made: "cv2.imwrite(path, pixels_of('uint8', 9, 11), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_UP])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAKklEQVQIHUXByQEAEQAEwdVYR+efgzD9TBVfobb+" +
      "j7k2BgYGBgYGBj7nAtA9BK/udmSXAAAAAElFTkSuQmCC",
  },
  uint8PlainAverage: {
    made: "cv2.imwrite(path, pixels_of('uint8', 9, 11), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_AVG])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAANElEQVQIHT3BIQKAIAAEQWFhC4lispgsJr/MR03c" +
      "DEepFVrrXYbBNDgNLoPb4DF4DT639QOVxwOwKX4legAAAABJRU5ErkJggg==",
  },
  uint8PlainPaeth: {
    made: "cv2.imwrite(path, pixels_of('uint8', 9, 11), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAJUlEQVQIHT3BsQ0AIADDMCJly/8rtzJR28MYY4wx" +
      "xhhjjDHGdx8ugAF04b1nPAAAAABJRU5ErkJggg==",
  },
  uint8PlainPillow: {
    made: "PIL.Image.fromarray(pixels_of('uint8', 9, 11)).save(path): rows filtered 1, 1, 4, 4, 4, 4, 4, 4, 4",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAE0lEQVR4nGNkYEQAbgSThfrseQAsHAFuDXaQ/QAA" +
      "AABJRU5ErkJggg==",
  },
} satisfies Record<string, ImageFixture>;

/**
 * PNGs of 8 and 16 bits whose rows are filtered with Paeth, of random numbers and of smooth ones,
 * that libpng wrote through OpenCV with Paeth for all their rows, that Pillow wrote with its own
 * choice of filters, and that ffmpeg wrote interlaced (Adam7), with Paeth for every row but the
 * first of each pass.
 */
export const PAETH_PNG_FIXTURES = {
  uint8RandomOpencv: {
    made: "cv2.imwrite(path, random(6), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAd0lEQVQIHQFsAJP/BIzr1uGs4WBYUUyFBM3RB+OQ" +
      "AzM9jHljBK5fhMeR7b4QtwmRBCYwmIriSoOHzjigBHX+KT5HNGH6GVG+BBAYhHs1c9jJcoRWBLURzT1vatguzE8g" +
      "BEVLMviRFdkc+8JIBOouQqGVuLkqs9nxftcxdmgrj44AAAAASUVORK5CYII=",
    numbers:
      "jHdNLtq7G3PEEJVZKjERam1OsFCJ+Adm6rFCL+39Z5KJLZaCDO44cPc1nzKioKtKNWnR8U7wXbLKTsX6bamawHSz" +
      "Z3gbAnHXr8iUw+Os96qiM4Zfe3ZWnpYlZwidVQ4468S1",
  },
  uint16RandomOpencv: {
    made: "cv2.imwrite(path, random(1), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAACRn1WyAAAA2klEQVQIHQHPADD/BNZmXLYrdoAd/Mdo9yLnnvid" +
      "AszPKsUE27gZJ0A4QAE4r+iK7DCmjtkhxrdLjAQP3Ny/ojKH0NJ5oeHWy+zQ8Hq3zJKwBDlWO2rTZSZCefAIWWrH" +
      "r+Nzp1UJzIgEWqWgq61hqtRJTiU66c8WG20iDzxSqQS9IQoO3z+TEI7qvEuy9yEHUv8ptJ7BBGaDaCeXr8I2fkps" +
      "uckzBWjIVoN3j9UEswBkbLpzN4w+KNDlCPiwzQooSWmS6ASJTWzLHTiQz1BB68hTrZ/AnqO8miCLyPdlCnIEM1EA" +
      "AAAASUVORK5CYII=",
    numbers:
      "ZtYcMpJdr9122W1BVGNMAU6eHWrilB6xQ0vKncsdJVWvKd8tbaeOgAUwbrX6wLkn/D/MpJ52kPZ6zD2453Ba5x55" +
      "UPm6YmE1o8qOHed+ruhde47jYzymCPVToPPCoJZ03GYho/DRyZHrUCdLDFoWECT9Y39zB8aVbF/nVdB26qLby5xp" +
      "mXbAZW/8qUEQE8l/GkiCe9hqTyUktJkpLI2ftjV4OH+uTxJQTyuqNbhuoEbmsmQe1ztuy68bdwa/WX/KTWjnKkNK",
  },
  uint8SmoothOpencv: {
    made: "cv2.imwrite(path, smooth(0), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint8",
    height: 7,
    width: 33,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAACEAAAAHCAAAAACjenuYAAAAVklEQVQIHU3BwRECMRDAMDuzzdF/PcQkBw+keb33" +
      "3u3dg4AElaWuNXHEUVAGCWFyDI8gLuPIFpDQ8BMQZFwmVw5/DONPyvAwgbhMvhQYOcy4TBBEEcQPwFMvYKrefYUA" +
      "AAAASUVORK5CYII=",
    numbers:
      "SUZEQkA/PTs6OTg3NjU1NDQ0NDM0NDQ1Njc3OTo7PD5ASEZEQkA+PTs6OTc2NjU0MzQzMzMzNDQ1NTY3ODo7PD5A" +
      "SEZEQkA+PDs6ODc2NjU0NDMzMzMzMzQ0NjY3ODk7PD4/SEZEQkA+PDs5ODc2NTU0MzQzMzMzMzQ1NTY3ODk7PD0/" +
      "SEZEQkA+PDs5ODc2NjU0NDMzMzMzMzQ1NTY3ODk6PD4/SEZEQkA+PTs6OTg3NjU0NDMzNDM0NDQ1NTY3ODo7PD4/" +
      "SUZEQkA/PTw6OTg3NjU1NDQ0NDQ0NDU1Njc3OTo7PT5A",
  },
  uint16SmoothOpencv: {
    made: "cv2.imwrite(path, smooth(9), [cv2.IMWRITE_PNG_FILTER, cv2.IMWRITE_PNG_FILTER_PAETH])",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAACRn1WyAAAAxUlEQVQIHQXBsUpCARSA4f/AmW3wgooIQm0iCJGD" +
      "ROrgIpGLL2AO2hLU4lzBhYKrDTo5OQpOvcBtETRbA7mBi7g6iKI0ePo+zVYtx5s1CfjkyIEzWlJXa/Nu93zzAVbj" +
      "lrU8W0UJrIBvHRoMGDPjkS3nyowrxlwwYkecEF/WlwdlicMJSS755YcJPTZslCIxUmRYsOKUEn84HFXuuLG4ZAjM" +
      "JcuchHjUlAhRebEOvrg2pSxh8uIpU8nZk3RtyF5e2TMhzfU/5YNB2nx3gJYAAAAASUVORK5CYII=",
    numbers:
      "VDaONRg1gDRaNBo0GDQQNDQ0qzQONeI1cjWGNFI0BDQENGUzxzO1Mzc0XTS8NbI0cTThM7kzWjMqMzAzojMrNJA0" +
      "hzXFNDY0pjNSM0czRTNTM2wzxjM3NGo12TRFNMYzjjNpMz4zGzOwM7gzKTSrNfI0cDT2M6QzczNhM4MzqjPEMyc0" +
      "FDZiNX00JjQANIYzqTOBM8czVDSINCs2ejUANY80TjQMNNUz8zMGNEU0FTX0Ni42gTUjNcw0RTReNFU0zjT7NEc1",
  },
  uint8RandomPillow: {
    made: "PIL.Image.fromarray(random(53)).save(path): rows filtered 0, 4, 2, 1, 2, 4, 0, 4, 1",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAADBD4nxAAAAd0lEQVR4nAFsAJP/AFqqEDwIEkx90h3ABAJJ2QrY" +
      "qZ8SKVK8AinqiyjZpO74yGLzATaxGZvkf/qfAtFdAizfbaylGOCRI+DDBM6ex5HKZA9X5yU7AOIGn0Mj3vFxgdqK" +
      "BD85QgW854U3GJdDAb86VmDciAYd6Qr1K1kwkNSrwBMAAAAASUVORK5CYII=",
    numbers:
      "WqoQPAgSTH3SHcBc8+nzy3QTXvtvfIXddBukGAFWw9FvNucAm3/++JeZasdixm1HJBbYKLxKijBkK7yG6vl/o2/F" +
      "4gafQyPe8XGB2oohP+GkYMVjmrJxtL/5T6+LExk2Hyke",
  },
  uint16RandomPillow: {
    made: "PIL.Image.fromarray(random(1)).save(path): rows filtered 1, 2, 2, 2, 1, 4, 0, 1, 0",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAACRn1WyAAAA2klEQVR4nAHPADD/AdZmXLYrdoAd/Mdo9yLnnvid" +
      "AszPKsUC27gZJ0A4QBx8r+hCyoumIeJAxughjAIP3Nx2ojKHASF5zeGfmxHQ8Fm3VcSwAjlWOwH2ZSbXp/CIVxw0" +
      "wyBzp1UJj4gBU/Wgq60i1NTyRj1FLs/A2b8i+zwP5QS9IQoO3z+TEI7qvEuy9yEHUv8ptJ7BAHaZZcD8b0GpExB/" +
      "yUgae4Jq2CVPtCQBKZlkkylzwpYHA9B2AWTbPQpbOQ7Y6ACy5h5kO9fLbhuvBndZv8p/aE0q50pDVc1gWuXpEcMA" +
      "AAAASUVORK5CYII=",
    numbers:
      "ZtYcMpJdr9122W1BVGNMAU6eHWrilB6xQ0vKncsdJVWvKd8tbaeOgAUwbrX6wLkn/D/MpJ52kPZ6zD2453Ba5x55" +
      "UPm6YmE1o8qOHed+ruhde47jYzymCPVToPPCoJZ03GYho/DRyZHrUCdLDFoWECT9Y39zB8aVbF/nVdB26qLby5xp" +
      "mXbAZW/8qUEQE8l/GkiCe9hqTyUktJkpLI2ftjV4OH+uTxJQTyuqNbhuoEbmsmQe1ztuy68bdwa/WX/KTWjnKkNK",
  },
  uint8SmoothPillow: {
    made: "PIL.Image.fromarray(smooth(8)).save(path): rows filtered 1, 2, 2, 2, 2, 2, 4",
    server: "decodes it",
    dtype: "uint8",
    height: 7,
    width: 33,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAACEAAAAHCAAAAACjenuYAAAAVUlEQVR4nEVPQQ7AMAgCs8ft/w/SBZiRHqCC2vLt" +
      "7h4dAxgOAZJgkVUFYSBL/l7gsDgJ69CpP/wnUiNPGwQ3ISu2lZzFzfADb8T28EmPa9qD5Pyb8AeR/ihRHBhpvgAA" +
      "AABJRU5ErkJggg==",
    numbers:
      "SEZEQkA/PTw6OTg3NjU0NDQzNDM0NDQ1Njc3ODo7PD5ASEZEQkA+PTs6OTc2NTU0NDQzMzMzNDQ1NTY3ODk7PD4/" +
      "SEZEQkA+PDs6OTc2NTQ0NDMzMzMzNDQ0NTY3ODk6PD0/SEZEQkA+PDs6ODc2NjU0NDMzMzMzMzQ0NTY3ODk7PD4/" +
      "SEZEQkA+PTs6ODg2NjU0NDQzMzM0NDQ1NTY3ODk7PD4/SEZEQkA+PTs6OTc3NjU0NDQzMzMzNDQ1NjY3ODo7PD5A" +
      "SUZEQkE/PTs6OTg3NjU1NTQ0NDQ0NDU1Njc4ODo7PT5A",
  },
  uint16SmoothPillow: {
    made: "PIL.Image.fromarray(smooth(31)).save(path): rows filtered 1, 4, 2, 2, 4, 4, 4, 4, 1",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAACRn1WyAAAAvElEQVR4nAXBPyvEcRwA4Od7/a4MGNStKCaDzZGQ" +
      "iVJXNlEnC5ntXsWdgclw49l4CSf5kxR2y/kpdU7SyeXjeVJ5M6oqseXDnRm/uso2Mk39uLYex3Ilo1LaN1+Ie+du" +
      "dLT9aDoyHKduC7rxph4tXZfOcOLLY+bVt7aOkty0orJPD5khRYuWPGkpyvUMGMtMptWopYU4tGZEz3Iad5ClakxZ" +
      "8ZJ29OPZYJpTS9tpNv29242GC1cmNFRS3d4/k3xCtApqiK8AAAAASUVORK5CYII=",
    numbers:
      "WTa2NQM1XTRNNBo0TzRKNDs0cTTINAU2VTXNNB00tjOeM7Mz0TPSMzo0qzTUNQk1mDQMNJwzlzNfM2Yz4DPaM3c0" +
      "xTXyNCw00TONM10zDDNmM3ozzjNLNKw1uzQSNMAzojNFMzozazOwM8AzHDS5NcA0TzT+M9MzZzNsM1QzqDPIMzs0" +
      "3TUkNbc0OjS3M7EzwzO7M/szGzSNNDo2TjX9NJg0FzQTNOkz9TMzNK40DDUBN+01UjX2NKs0czSWNDo0hzQbNYE1",
  },
  uint8RandomFfmpegAdam7: {
    made: "ffmpeg -f rawvideo -pix_fmt gray -s 11x9 -i random(3) -flags +ildct -pred paeth: the first row of each pass filtered 1, the others 4",
    server: "decodes it",
    dtype: "uint8",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJCAAAAAG2CLlnAAAACXBIWXMAAAAAAAAAAQCEeRdzAAAAgUlEQVR4nAF2" +
      "AIn/ARNqBFcMAVUEugG1HnkBF3NQBPkLSQTUhqkBb0LSLlejBN+ic8T30QFrouIgWgQsngKmqwRd1rwGgASy92S2" +
      "3gSbS5elEAHg3ubcJ90hXd+F7ARliQiVEDnUSKsPfATKKhlgxwJOk1Mj+wQpvifvVBzKHOI54KErMOTT19pDAAAA" +
      "AElFTkSuQmCC",
    numbers:
      "E2sXDVXvig99adrgvqSAp4SlAuFmUm+XsauD8bG1CGCrRc7GOZC9kUqMdeK19BDK062Vs0zgIw/4EXFXkt8kna/d" +
      "TqZTncYBirf/vtA4tjhgq8epQH/WvWpB5IwPmGpciWzM",
  },
  uint16RandomFfmpegAdam7: {
    made: "ffmpeg -f rawvideo -pix_fmt gray16be -s 11x9 -i random(3) -flags +ildct -pred paeth: the first row of each pass filtered 1, the others 4",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAAHmmGUkAAAACXBIWXMAAAAAAAAAAQCEeRdzAAAA5ElEQVR4nAHZ" +
      "ACb/ARMUarQEV3gM/gFVGAS61wG1tB6xebkBFyJzVlABBPmuC0JJJQTUeoaPqT8Bb69CS9LKLlNXbKNCBN+Eog1z" +
      "8MSl96LR0gFrsaIH4uAg71rtBCyNnhkCB6ZAq1IEXe7WjbzMBpWAWwSyV/f+ZHG2id4sBJuzS9KXX6UyEA0B4H3e" +
      "DeZf3IYnEt2KIZtdFd+khVLsvwRl3om4CF2VahAXOSLUWEh5q3UP/3wVBMreKigZImA+x+ICxU6HkwpTKSMz+9sE" +
      "KS++sicX7ydU6RzKyr0ckOI0OYTg8Je+X+hbDGiZAAAAAElFTkSuQmCC",
    numbers:
      "FBOxayIXuA0YVZjveIqHD8h9dGl52n3gir7ppG+AgacLhKaluwJf4bFmcFKvbz6X+rFXq8SDXvEXsZ61gwjZYMWr" +
      "W0UTzufG2TnwkKO9/pF3StSM03XG4rS1LPTQEMvKZdOXrRKVM7MeTPngNyM5Dzv4CRFHcSlX7pKF34Ek/Z0wrwvd" +
      "M06DprxTyZ2sxggBvIqRt17/Jb5V0Gg4GrYgOG5gMKu4x0Kp0kAxf7TWpL2MajZBSuRVjO8PZ5ihasNcxokybODM",
  },
  uint8SmoothFfmpegAdam7: {
    made: "ffmpeg -f rawvideo -pix_fmt gray -s 33x7 -i smooth(0) -flags +ildct -pred paeth: the first row of each pass filtered 1, the others 4",
    server: "decodes it",
    dtype: "uint8",
    height: 7,
    width: 33,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAACEAAAAHCAAAAAHUfUsOAAAACXBIWXMAAAAAAAAAAQCEeRdzAAAAhElEQVR4nD1O" +
      "QRICMQhLaN2Dr9rDjlP//xIvjqstCLSaQ8mENIT3x1uu3J+6sb3OMSB143F+hqFcKsxBgK33rsPUnAullBoqGEsE" +
      "ddz66KpuMVJESgWcW745XfiDIdf50ZAp9LymAb8Tp+K2pZexlYhdGb/ghayRw2w5ZjW3RPzaz6r4ArmwRtecqGcK" +
      "AAAAAElFTkSuQmCC",
    numbers:
      "SUZEQkA/PTs6OTg3NjU1NDQ0NDM0NDQ1Njc3OTo7PD5ASEZEQkA+PTs6OTc2NjU0MzQzMzMzNDQ1NTY3ODo7PD5A" +
      "SEZEQkA+PDs6ODc2NjU0NDMzMzMzMzQ0NjY3ODk7PD4/SEZEQkA+PDs5ODc2NTU0MzQzMzMzMzQ1NTY3ODk7PD0/" +
      "SEZEQkA+PDs5ODc2NjU0NDMzMzMzMzQ1NTY3ODk6PD4/SEZEQkA+PTs6OTg3NjU0NDMzNDM0NDQ1NTY3ODo7PD4/" +
      "SUZEQkA/PTw6OTg3NjU1NDQ0NDQ0NDU1Njc3OTo7PT5A",
  },
  uint16SmoothFfmpegAdam7: {
    made: "ffmpeg -f rawvideo -pix_fmt gray16be -s 11x9 -i smooth(3) -flags +ildct -pred paeth: the first row of each pass filtered 1, the others 4",
    server: "decodes it",
    dtype: "uint16",
    height: 9,
    width: 11,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAAHmmGUkAAAACXBIWXMAAAAAAAAAAQCEeRdzAAAA1UlEQVR4nA3K" +
      "LUtDcRjG4d99eIpl6LDIigxnMIhh/yVBUBDMDhSG4BcQ5tKxWCyC2TB8qyJi0LIkFt2ComCQwTG4hRVBy0AXzrPl" +
      "61JpM/0yFqmpWDFihTg1/hVmfEqv5pY2orxpLdrVhsKlP3qOe4rqGXNMsEqJDhmFOz/yBwa6NZ/mhTrfXjbe/Ipz" +
      "+myZtv2XHi1Vjb4+uGZWiUKb2Bdo+R6fjJFlWessGYd+xrw32ScawQ87PPFnTJJQYJwVumSAyC90YnoGP9UxB+T8" +
      "nUTVUbwZAqvPRssohmPRAAAAAElFTkSuQmCC",
    numbers:
      "WDazNSQ1PjRbNP4zPTT4Mzk0qjQMNdk1UTWBNEk0wjOfM6gzujP8M080jjSoNdM0bTQLNIgzlzNGM4MzejPXM2E0" +
      "YTXuNBw04zNhM2MzQDMvM5wzFTRHNHg1ozQoNLUzfDNTM/UySDN1M+AzFzR1Nco0QTTzM6QzhzNxM3EznjO0M080" +
      "0jUDNbk08zP/M5wzvjNkM6AzUDSINEE2dTXdNIg0CzQmNPkz1TNFNFk0/TSUNvg1cTXPNNM0SDRmNG40yjQsNW41",
  },
} satisfies Record<string, NumbersFixture>;

/**
 * PNGs, interlaced or not, and TIFFs of Deflate strips or tiles, whose zlib stream ends with an
 * Adler-32 that is wrong right after the Deflate data that gives the last of their bytes.
 */
export const WRONG_ADLER_FIXTURES = {
  uint16WrongAdler: {
    made: "zlib.compress of 9 rows of 11 random numbers, each row filtered 0, in one IDAT chunk, the last byte of its Adler-32 flipped",
    server: "refuses it: Pillow says that its data stream is broken",
    dtype: "uint16",
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAACRn1WyAAAA2klEQVR4nAHPADD/AL4yFBIqDjeAKoG7zMu5iHEJ" +
      "OxYPTdwAZYORmXBHPg8lcKINrCoHqRqkafdbsQDQFXkcYnZk7ZwsiYcogazusVzgILhEAEKcSv+YAJhtoyzLu0Sb" +
      "3AUAWRIH5CcA3TlF8CCjSZcKGtD+m0+JJTlYbnYsnAC1PG80Bxw7oKWxec5XtjtyFUuOpJrOAHns2k/ZfDCPjomT" +
      "rTobReFyNq3ZRI4AqUGZOjNCWubCgcWAmiMBG6AHNMLANADWIWRy4Eqx0kxQzeRaIhf7ixXHKpnXtLBZNbfpwZsA" +
      "AAAASUVORK5CYII=",
  },
  uint16Adam7WrongAdler: {
    made: "PAETH_PNG_FIXTURES.uint16RandomFfmpegAdam7, the last byte of the Adler-32 of its one IDAT chunk flipped, and the CRC of the chunk written again",
    server: "refuses it: Pillow says that its data stream is broken",
    dtype: "uint16",
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAsAAAAJEAAAAAHmmGUkAAAACXBIWXMAAAAAAAAAAQCEeRdzAAAA5ElEQVR4nAHZ" +
      "ACb/ARMUarQEV3gM/gFVGAS61wG1tB6xebkBFyJzVlABBPmuC0JJJQTUeoaPqT8Bb69CS9LKLlNXbKNCBN+Eog1z" +
      "8MSl96LR0gFrsaIH4uAg71rtBCyNnhkCB6ZAq1IEXe7WjbzMBpWAWwSyV/f+ZHG2id4sBJuzS9KXX6UyEA0B4H3e" +
      "DeZf3IYnEt2KIZtdFd+khVLsvwRl3om4CF2VahAXOSLUWEh5q3UP/3wVBMreKigZImA+x+ICxU6HkwpTKSMz+9sE" +
      "KS++sicX7ydU6RzKyr0ckOI0OYTg8Je+X+ksC1gPAAAAAElFTkSuQmCC",
  },
  uint16Deflate2StripsWrongAdler: {
    made: "TIFF_FIXTURES.uint16Deflate2Strips, the last byte of its second strip, that of the Adler-32 of its zlib stream, flipped",
    server: "refuses it: libtiff, under OpenCV, says that its data check is incorrect",
    dtype: "uint16",
    base64:
      "SUkqADQAAAB4nGNgYESC7Cg8AAEmABR4nONjYESCoig8AANyADF4nJNhYITDe/8BBHkB/w0AAAEDAAEAAAAHAAAA" +
      "AQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEQEEAAMAAADcAAAAEgEDAAEA" +
      "AAABAAAAFQEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMAAADWAAAAHAEDAAEAAAABAAAAPQEDAAEAAAACAAAA" +
      "UwEDAAEAAAABAAAAAAAAAA8ADwAOAAgAAAAXAAAAJgAAAA==",
  },
  float32Deflate3TilesLsbFirstWrongAdler: {
    made: "TIFF_FIXTURES.float32Deflate3TilesLsbFirst, a bit of the last byte of its last tile, the last byte of the Adler-32 of its zlib stream once its bits are reversed, flipped",
    server: "refuses it: libtiff, under OpenCV, says that its data check is incorrect",
    dtype: "float32",
    base64:
      "SUkqAO4AAAAeOd/3AxMAQAhJgYNxjYODgoAQIAQF+GSAoP+LH3EVOmLscCoDAgAchY/xjQVBvCRX50KLsyMqwkV+" +
      "7GQqCKJFfzAsv2gkV/dCy/RiNX4WPTVh1yYgwfogL9zFj/FMRUHpIC/xQYWwAAHgCIAeOc4/4xMAQAhJgYN5hYOD" +
      "goAQIAQGQMB+By/4odMeFeHAoAgLcwchY+bcQ0FAbwkV+6coTXZkZVhIr+W8RkKAiiRX9wLL9oJFf6oWX6MQF+5h" +
      "ofwsQPE9IZcmIMH6IC/r+IKn2y6MRQHoMRVP/4sfxQYWwADp45iBAA8AAAEDAAEAAAARAAAAAQEDAAEAAAAJAAAA" +
      "AgEDAAEAAAAgAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAACgEDAAEAAAACAAAAEgEDAAEAAAABAAAAFQEDAAEA" +
      "AAABAAAAHAEDAAEAAAABAAAAPQEDAAEAAAADAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAACoAQAA" +
      "RQEDAAIAAABsAHkAUwEDAAEAAAADAAAAAAAAAAgAAAB0AAAA",
  },
} satisfies Record<string, RefusedFixture>;

/**
 * PNGs whose last IDAT chunk says that it holds more bytes than the file holds of it: the file
 * ends inside the chunk, after the whole zlib stream of the rows.
 */
export const PAST_END_PNG_FIXTURES = {
  uint16PastEnd: {
    made: "zlib.compress of 3 rows of 5 numbers, each row filtered 0, in one IDAT chunk whose length says 1000 bytes more than the file holds: the file ends with the data of the chunk, without its CRC and the IEND chunk",
    server: "decodes it: Pillow reads the bytes that the file holds of the chunk",
    dtype: "uint16",
    height: 3,
    width: 5,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAUAAAADEAAAAAAuzUZnAAAED0lEQVR42gXBgQUAIAAAsEVERERERET0/39tBFGS" +
      "FaqmGybLdlzvAw2bAUs=",
    numbers: "AQAEAAcACgANABAAEwAWABkAHAAfACIAJQAoACsA",
  },
  uint8Adam7PastEnd: {
    made: "zlib.compress of the 7 passes of Adam7 over 5 rows of 7 numbers, each row filtered 0, in one IDAT chunk whose length says 1000 bytes more than the file holds: the file ends with the data of the chunk, without its CRC and the IEND chunk",
    server: "decodes it: Pillow reads the bytes that the file holds of the chunk",
    dtype: "uint8",
    height: 5,
    width: 7,
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAcAAAAFCAAAAAHb9pmSAAAEHklEQVR42mNgZOBlCE1kYBdmiE5n0DY0t2Vg4RJg" +
      "0DOxYoiIS2EQk5SRV1LVYHBwdvP08Q8CAIuFBx0=",
    numbers: "AQQHCg0QExYZHB8iJSgrLjE0Nzo9QENGSUxPUlVYW15hZGc=",
  },
} satisfies Record<string, NumbersFixture>;

/**
 * TIFFs whose last strip or tile says that it holds 1000 bytes more than the file holds of it: the
 * file ends with its data, whole. The browser reads each one from the bytes that the file holds, as
 * every reader of value images must, compressed or not. libtiff (`tiffcp -c none`) refuses each one
 * as it is, and Pillow and OpenCV read only those stored without compression.
 */
export const TIFF_PAST_END_FIXTURES = {
  uint16NoneStripsPastEnd: {
    made: "tiffcp -c none -r 2, its last strip then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAE4AAAAAAAEAAgADAAQABQAGAAcACAAJAAoACwAMAA0ADgAPABAAEQASABMAFAAVABYAFwAYABkAGgAbABwA" +
      "HQAeAB8AIAAhAP//CgAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAEAAAAGAQMA" +
      "AQAAAAEAAAARAQQAAwAAANIAAAASAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMAAwAAAMwAAAAcAQMAAQAAAAEA" +
      "AAAAAAAAHAAcAPYDCAAAACQAAADeAAAAHAAdAB4AHwAgACEA//8=",
  },
  uint16DeflateStripsPastEnd: {
    made: "tiffcp -c zip -r 2, its last strip then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAGAAAAB4nAXBhQEAIAwAIHTWjP/fFSiq0HTDtKTtuJ4PA6oAXHicBcEHAQAgDAAgEnjn799TSLKiarowTMt2" +
      "XM8HDyYBIHick2GQZZBjkGdQYFBk+P8fAAlXArYACgAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAA" +
      "AAADAQMAAQAAAAgAAAAGAQMAAQAAAAEAAAARAQQAAwAAAOQAAAASAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQMA" +
      "AwAAAN4AAAAcAQMAAQAAAAEAAAAAAAAAIAAhAP4DCAAAACgAAADwAAAAeJyTYZBlkGOQZ1BgUGT4/x8ACVcCtg==",
  },
  uint16LzwStripsPastEnd: {
    made: "tiffcp -c lzw -r 2, its last strip then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAF4AAACAAAAAEAAIAAMAAQAAUAAYAAcAAgAAkAAoAAsAAwAA0AQEgAOAAPAAQAARAASAATAAUAAVAAWAAXAA" +
      "YAAZAAaAAbAEBIAHAAHQAHgAHwAIAAIQA/3/AQoAAAEDAAEAAAAHAAAAAQEDAAEAAAAFAAAAAgEDAAEAAAAQAAAA" +
      "AwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEQEEAAMAAADiAAAAEgEDAAEAAAABAAAAFgEDAAEAAAACAAAAFwEDAAMA" +
      "AADcAAAAHAEDAAEAAAABAAAAAAAAACIAIgD6AwgAAAAqAAAA7gAAAIAHAAHQAHgAHwAIAAIQA/3/AQ==",
  },
  uint16PackBitsStripsPastEnd: {
    made: "tiffcp -c packbits -r 2, its last strip then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "uint16",
    height: 5,
    width: 7,
    base64:
      "SUkqAFQAAAD/AAsBAAIAAwAEAAUABgANBwAIAAkACgALAAwADQANDgAPABAAEQASABMAFAANFQAWABcAGAAZABoA" +
      "GwALHAAdAB4AHwAgACEA//8ACgAAAQMAAQAAAAcAAAABAQMAAQAAAAUAAAACAQMAAQAAABAAAAADAQMAAQAAAAWA" +
      "AAAGAQMAAQAAAAEAAAARAQQAAwAAAN4AAAASAQMAAQAAAAEAAAAWAQMAAQAAAAIAAAAXAQQAAwAAANIAAAAcAQMA" +
      "AQAAAAEAAAAAAAAAHgAAAB4AAAD3AwAACAAAACYAAADqAAAACxwAHQAeAB8AIAAhAP//",
  },
  float32NoneTilesPastEnd: {
    made: "tiffcp -c none -t -w 16 -l 16, its last tile then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqAAgIAAD//3//AACAPwAAAEAAAEBAAACAQAAAoEAAAMBAAADgQAAAAEEAABBBAAAgQQAAMEEAAEBBAABQQQAA" +
      "YEEAAHBBAACIQQAAkEEAAJhBAACgQQAAqEEAALBBAAC4QQAAwEEAAMhBAADQQQAA2EEAAOBBAADoQQAA8EEAAPhB" +
      "AAAAQgAACEIAAAxCAAAQQgAAFEIAABhCAAAcQgAAIEIAACRCAAAoQgAALEIAADBCAAA0QgAAOEIAADxCAABAQgAA" +
      "REIAAExCAABQQgAAVEIAAFhCAABcQgAAYEIAAGRCAABoQgAAbEIAAHBCAAB0QgAAeEIAAHxCAACAQgAAgkIAAIRC" +
      "AACIQgAAikIAAIxCAACOQgAAkEIAAJJCAACUQgAAlkIAAJhCAACaQgAAnEIAAJ5CAACgQgAAokIAAKRCAACmQgAA" +
      "qkIAAKxCAACuQgAAsEIAALJCAAC0QgAAtkIAALhCAAC6QgAAvEIAAL5CAADAQgAAwkIAAMRCAADGQgAAyEIAAMxC" +
      "AADOQgAA0EIAANJCAADUQgAA1kIAANhCAADaQgAA3EIAAN5CAADgQgAA4kIAAORCAADmQgAA6EIAAOpCAADuQgAA" +
      "8EIAAPJCAAD0QgAA9kIAAPhCAAD6QgAA/EIAAP5CAAAAQwAAAUMAAAJDAAADQwAABEMAAAVDAAAGQwAACEMAAAlD" +
      "AAAKQwAAC0MAAAxDAAANQwAADkMAAA9DAAAQQwAAEUMAABJDAAATQwAAFEMAABVDAAAWQwAAF0MAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAACAQQAAgD8AAABAAABAQAAAgEAAAKBA" +
      "AADAQAAA4EAAAABBAAAQQQAAIEEAADBBAABAQQAAUEEAAGBBAABwQQAABEIAAJBBAACYQQAAoEEAAKhBAACwQQAA" +
      "uEEAAMBBAADIQQAA0EEAANhBAADgQQAA6EEAAPBBAAD4QQAAAEIAAEhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBC" +
      "AAAkQgAAKEIAACxCAAAwQgAANEIAADhCAAA8QgAAQEIAAERCAACGQgAAUEIAAFRCAABYQgAAXEIAAGBCAABkQgAA" +
      "aEIAAGxCAABwQgAAdEIAAHhCAAB8QgAAgEIAAIJCAACEQgAAqEIAAIpCAACMQgAAjkIAAJBCAACSQgAAlEIAAJZC" +
      "AACYQgAAmkIAAJxCAACeQgAAoEIAAKJCAACkQgAApkIAAMpCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAA" +
      "ukIAALxCAAC+QgAAwEIAAMJCAADEQgAAxkIAAMhCAADsQgAAzkIAANBCAADSQgAA1EIAANZCAADYQgAA2kIAANxC" +
      "AADeQgAA4EIAAOJCAADkQgAA5kIAAOhCAADqQgAAB0MAAPBCAADyQgAA9EIAAPZCAAD4QgAA+kIAAPxCAAD+QgAA" +
      "AEMAAAFDAAACQwAAA0MAAARDAAAFQwAABkP//39/AAAJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFD" +
      "AAASQwAAE0MAABRDAAAVQwAAFkMAABdDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAwAAAEDAAEAAAARAAAAAQEDAAEAAAAJAAAAAgEDAAEAAAAgAAAAAwEDAAEAAAABAAAABgEDAAEA" +
      "AAABAAAAEgEDAAEAAAABAAAAHAEDAAEAAAABAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAACeCAAA" +
      "RQEDAAIAAAAABOgHUwEDAAEAAAADAAAAAAAAAAgAAACmCAAAAACAQQAAgD8AAABAAABAQAAAgEAAAKBAAADAQAAA" +
      "4EAAAABBAAAQQQAAIEEAADBBAABAQQAAUEEAAGBBAABwQQAABEIAAJBBAACYQQAAoEEAAKhBAACwQQAAuEEAAMBB" +
      "AADIQQAA0EEAANhBAADgQQAA6EEAAPBBAAD4QQAAAEIAAEhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBCAAAkQgAA" +
      "KEIAACxCAAAwQgAANEIAADhCAAA8QgAAQEIAAERCAACGQgAAUEIAAFRCAABYQgAAXEIAAGBCAABkQgAAaEIAAGxC" +
      "AABwQgAAdEIAAHhCAAB8QgAAgEIAAIJCAACEQgAAqEIAAIpCAACMQgAAjkIAAJBCAACSQgAAlEIAAJZCAACYQgAA" +
      "mkIAAJxCAACeQgAAoEIAAKJCAACkQgAApkIAAMpCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAAukIAALxC" +
      "AAC+QgAAwEIAAMJCAADEQgAAxkIAAMhCAADsQgAAzkIAANBCAADSQgAA1EIAANZCAADYQgAA2kIAANxCAADeQgAA" +
      "4EIAAOJCAADkQgAA5kIAAOhCAADqQgAAB0MAAPBCAADyQgAA9EIAAPZCAAD4QgAA+kIAAPxCAAD+QgAAAEMAAAFD" +
      "AAACQwAAA0MAAARDAAAFQwAABkP//39/AAAJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFDAAASQwAA" +
      "E0MAABRDAAAVQwAAFkMAABdDAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" +
      "AAAAAA==",
  },
  float32DeflateTilesPastEnd: {
    made: "tiffcp -c zip -t -w 16 -l 16, its last tile then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqAEQCAAB4nO3DvSsmcADA8Z/XOG+PO2+DwWAwGAwGw5XHudFgMBhueIYbDAaDwaA8ySDp0nVJuvQkSZIkSZKe" +
      "pOsZLj1d0pOkJ0kySJIkee7zbyjfvp9cbiwXQrwzhBA1cRIkyRK6QojQRBtReokxxCQzzJFghQ12SJIiTYYs19zx" +
      "RPgSQgnlRKihgUaaaKaFVtpop4PPRPlKD7300c83YnxngEGGGGaEUeKMM8EkU0zzgxl+8otZ5pjnNwskWGSJZVZZ" +
      "Y50NNtlimx122WOfJAcc8ocUfzkizT+OOSHDKWeck+WCS6645oZb7rjngUeeeOaFV0J3CHnkU0AhRRRTQikfKKOc" +
      "CiqpIkI1H/lEDbXUUc97b7n/Z7huKXic7dDPKyRwFADwLwb5tcbvPTg4ODjswcHBQRk/Do4ODg4Oc3Bw2IODg4My" +
      "aduDJEmaJE2SHLZNkiRpkjQ5aNo2SdqmTZIcpG2TtuXjz1Be79N79b7v8L4hJLpCSHSGEGKSBCnS5AjmUZpoJUY/" +
      "cUaJdIcwpyZJscEmu6TJkOWcHDfc80iw20c5UWr5SCNNNNPCJ1ppo50OYvTylX4GGGSIOMOM8JlRxhhnggRTfGGD" +
      "aWaYfb2FeRZYJMkSy6yQYpU11jnhG9/ZZIttdthlj30OSHPIEcdkuOOULD/4yRnnXHDJL3L85oprbriluMd/qg/8" +
      "4S+PPPGP/wRv8singAiFFPU8P09OhlCiL6WMcir4QCVRqqimhlrqqKeB93jL8QKSwW2QAAwAAAEDAAEAAAARAAAA" +
      "AQEDAAEAAAAJAAAAAgEDAAEAAAAgAAAAAwEDAAEAAAAIAAAABgEDAAEAAAABAAAAEgEDAAEAAAABAAAAHAEDAAEA" +
      "AAABAAAAQgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAADaAgAARQEDAAIAAAAWAQ0FUwEDAAEAAAADAAAA" +
      "AAAAAAgAAADiAgAAeJzt0M8rJHAUAPAvBvm1xu89ODg4OOzBwcFBGT8Ojg4ODg5zcHDYg4ODgzJp24MkSZokTZIc" +
      "tk2SJGmSNDlo2jZJ2qZNkhykbZO25ePPUF7v03v1vu/wviEkukJIdIYQYpIEKdLkCOZRmmglRj9xRol0hzCnJkmx" +
      "wSa7pMmQ5ZwcN9zzSLDbRzlRavlII00008InWmmjnQ5i9PKVfgYYZIg4w4zwmVHGGGeCBFN8YYNpZph9vYV5Flgk" +
      "yRLLrJBilTXWOeEb39lki2122GWPfQ5Ic8gRx2S445QsP/jJGedccMkvcvzmimtuuKW4x3+qD/zhL4888Y//BG/y" +
      "yKeACIUU9Tw/T06GUKIvpYxyKvhAJVGqqKaGWuqop4H3eMvxApLBbZA=",
  },
  float32LzwTilesPastEnd: {
    made: "tiffcp -c lzw -t -w 16 -l 16, its last tile then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqAAQDAACAP9/n9/gAAIAfwYAECDECGQeHqCHsCHuCHgAgwYIRkACCODCOECOFCOGCOHCOIiOJCOJiOKCOKiOL" +
      "COLiOMCOMiONCONiOOCOOiOPCOPiOAAhQYEUkAAymBCmBSmBimBymCCmCSmCimCymDCmDSmDimDymECmESmEymFC" +
      "mFSmFimFymGCmGSmGimGymHCmHSmHimHymICmIKmISmIimIqmIymI6mJCmJKmJSmJamJimJqmJymJ6mKCmKKmKSm" +
      "KamKqmKymK6mLCmLKmLSmLamLimLqmLymL6mMCmMKmMSmMamMimMymM6mNCmNKmNSmNamNimNqmNymN6mOCmOKmO" +
      "SmOamOimOqmO6mPCmPKmPSmPamPimPqmPymP6mAAhoMAL/gAAUBAHAQCQEAsBANAQEQEBMBAVAQFwEBkBAbAQHQE" +
      "B8BAhAQIwECUBAnAQKQECsBAtAQLwEhUXRfGEYxlGcaRrG0bxxHMdR3Hkex9H8gSDIUhyJIsjSPHCAiAAAAIAgwJ" +
      "AD+BAAgQIgQuBw5QQ5gQ5wQ4AQUABCMCCMDCMECMFCMGCMHCMAQhQJIRhMRhQRhURhYRhcRhgRhkRhoRhsRhwRh0" +
      "Rh4Rh8RgASkAEikAykBCkBSkBikBykCCkCSkCikCykDCkDSkDikDykECkESkIakFCkFSkFikFykGCkGSkGikGykH" +
      "CkHSkHikHykICkIKkISkKikIqkIykI6kJCkJKkJSkJakJikJqkJykJ6kKCkKKkKSkKakMqkKykK6kLCkLKkLSkLa" +
      "kLikLqkLykL6kMCkMKkMSkMakMikOykM6kNCkNKkNSkNakNikNqkNykN6kOCkOKkOSkOakOikOqkAchwJ4Uh5Uh6" +
      "Uh7Uh8Uh9Uh+Uh/UgAesAAC/wBP8Ab/AI/wCv8Awhn+f4/j+gQEv8BT/AW/wGP8Br/Ac/wHv8CD/Ai/wJP8Cb/Ao" +
      "/wKv8Cz/Au/yExfGEYxlGcaRrG0bxxHMdR3Hkex9H8gSDIUhyJIsjSPJEcoCAAwAAAEDAAEAAAARAAAAAQEDAAEA" +
      "AAAJAAAAAgEDAAEAAAAgAAAAAwEDAAEAAAAFAAAABgEDAAEAAAABAAAAEgEDAAEAAAABAAAAHAEDAAEAAAABAAAA" +
      "QgEDAAEAAAAQAAAAQwEDAAEAAAAQAAAARAEEAAIAAACaAwAARQEDAAIAAAB9AWYFUwEDAAEAAAADAAAAAAAAAAgA" +
      "AACiAwAAgAAACAIMCQA/gQAIECIELgcOUEOYEOcEOAEFAAQjAgjAwjBAjBQjBgjBwjAEIUCSEYTEYUEYVEYWEYXE" +
      "YYEYZEYaEYbEYcEYdEYeEYfEYAEpABIpAMpAQpAUpAYpAcpAgpAkpAopAspAwpA0pA4pA8pBApBEpCGpBQpBUpBY" +
      "pBcpBgpBkpBopBspBwpB0pB4pB8pCApCCpCEpCopCKpCMpCOpCQpCSpCUpCWpCYpCapCcpCepCgpCipCkpCmpDKp" +
      "CspCupCwpCypC0pC2pC4pC6pC8pC+pDApDCpDEpDGpDIpDspDOpDQpDSpDUpDWpDYpDapDcpDepDgpDipDkpDmpD" +
      "opDqpAHIcCeFIeVIelIe1IfFIfVIflIf1IAHrAAAv8AT/AG/wCP8Ar/AMIZ/n+P4/oEBL/AU/wFv8Bj/Aa/wHP8B" +
      "7/Ag/wIv8CT/Am/wKP8Cr/As/wLv8hMXxhGMZRnGkaxtG8cRzHUdx5HsfR/IEgyFIciSLI0jyRHKAg==",
  },
  float32PackBitsTilesPastEnd: {
    made: "tiffcp -c packbits -t -w 16 -l 16, its last tile then moved to the end, its byte count 1000 bytes more than the file holds",
    dtype: "float32",
    height: 9,
    width: 17,
    base64:
      "SUkqALgEAAD//wV//wAAgD/+AABA/wD/QP8ADYBAAACgQAAAwEAAAOBA/gAcQQAAEEEAACBBAAAwQQAAQEEAAFBB" +
      "AABgQQAAcEH/ADmIQQAAkEEAAJhBAACgQQAAqEEAALBBAAC4QQAAwEEAAMhBAADQQQAA2EEAAOBBAADoQQAA8EEA" +
      "APhB/gAAQv8APQhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBCAAAkQgAAKEIAACxCAAAwQgAANEIAADhCAAA8QgAA" +
      "QEIAAERC/wA9TEIAAFBCAABUQgAAWEIAAFxCAABgQgAAZEIAAGhCAABsQgAAcEIAAHRCAAB4QgAAfEIAAIBCAACC" +
      "QgAAhEL/AD2IQgAAikIAAIxCAACOQgAAkEIAAJJCAACUQgAAlkIAAJhCAACaQgAAnEIAAJ5CAACgQgAAokIAAKRC" +
      "AACmQv8APapCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAAukIAALxCAAC+QgAAwEIAAMJCAADEQgAAxkIA" +
      "AMhC/wA9zEIAAM5CAADQQgAA0kIAANRCAADWQgAA2EIAANpCAADcQgAA3kIAAOBCAADiQgAA5EIAAOZCAADoQgAA" +
      "6kL/ACHuQgAA8EIAAPJCAAD0QgAA9kIAAPhCAAD6QgAA/EIAAP5C/gAYQwAAAUMAAAJDAAADQwAABEMAAAVDAAAG" +
      "Q/8APQhDAAAJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFDAAASQwAAE0MAABRDAAAVQwAAFkMAABdD" +
      "wQDBAMEAwQDBAMEAwQD/AAWAQQAAgD/+AABA/wD/QP8ADYBAAACgQAAAwEAAAOBA/gAcQQAAEEEAACBBAAAwQQAA" +
      "QEEAAFBBAABgQQAAcEH/ADkEQgAAkEEAAJhBAACgQQAAqEEAALBBAAC4QQAAwEEAAMhBAADQQQAA2EEAAOBBAADo" +
      "QQAA8EEAAPhB/gAAQv8APUhCAAAMQgAAEEIAABRCAAAYQgAAHEIAACBCAAAkQgAAKEIAACxCAAAwQgAANEIAADhC" +
      "AAA8QgAAQEIAAERC/wA9hkIAAFBCAABUQgAAWEIAAFxCAABgQgAAZEIAAGhCAABsQgAAcEIAAHRCAAB4QgAAfEIA" +
      "AIBCAACCQgAAhEL/AD2oQgAAikIAAIxCAACOQgAAkEIAAJJCAACUQgAAlkIAAJhCAACaQgAAnEIAAJ5CAACgQgAA" +
      "okIAAKRCAACmQv8APcpCAACsQgAArkIAALBCAACyQgAAtEIAALZCAAC4QgAAukIAALxCAAC+QgAAwEIAAMJCAADE" +
      "QgAAxkIAAMhC/wA97EIAAM5CAADQQgAA0kIAANRCAADWQgAA2EIAANpCAADcQgAA3kIAAOBCAADiQgAA5EIAAOZC" +
      "AADoQgAA6kL/ACEHQwAA8EIAAPJCAAD0QgAA9kIAAPhCAAD6QgAA/EIAAP5C/gAYQwAAAUMAAAJDAAADQwAABEMA" +
      "AAVDAAAGQ////3//ADkJQwAACkMAAAtDAAAMQwAADUMAAA5DAAAPQwAAEEMAABFDAAASQwAAE0MAABRDAAAVQwAA" +
      "FkMAABdDwQDBAMEAwQDBAMEAwQAMAAABAwABAAAAEQAAAAEBAwABAAAACQAAAAIBAwABAAAAIAAAAAMBAwABAAAA" +
      "BYAAAAYBAwABAAAAAQAAABIBAwABAAAAAQAAABwBAwABAAAAAQAAAEIBAwABAAAAEAAAAEMBAwABAAAAEAAAAEQB" +
      "BAACAAAAVgUAAEUBBAACAAAATgUAAFMBAwABAAAAAwAAAAAAAABYAgAAQAYAAAgAAABeBQAA/wAFgEEAAIA//gAA" +
      "QP8A/0D/AA2AQAAAoEAAAMBAAADgQP4AHEEAABBBAAAgQQAAMEEAAEBBAABQQQAAYEEAAHBB/wA5BEIAAJBBAACY" +
      "QQAAoEEAAKhBAACwQQAAuEEAAMBBAADIQQAA0EEAANhBAADgQQAA6EEAAPBBAAD4Qf4AAEL/AD1IQgAADEIAABBC" +
      "AAAUQgAAGEIAABxCAAAgQgAAJEIAAChCAAAsQgAAMEIAADRCAAA4QgAAPEIAAEBCAABEQv8APYZCAABQQgAAVEIA" +
      "AFhCAABcQgAAYEIAAGRCAABoQgAAbEIAAHBCAAB0QgAAeEIAAHxCAACAQgAAgkIAAIRC/wA9qEIAAIpCAACMQgAA" +
      "jkIAAJBCAACSQgAAlEIAAJZCAACYQgAAmkIAAJxCAACeQgAAoEIAAKJCAACkQgAApkL/AD3KQgAArEIAAK5CAACw" +
      "QgAAskIAALRCAAC2QgAAuEIAALpCAAC8QgAAvkIAAMBCAADCQgAAxEIAAMZCAADIQv8APexCAADOQgAA0EIAANJC" +
      "AADUQgAA1kIAANhCAADaQgAA3EIAAN5CAADgQgAA4kIAAORCAADmQgAA6EIAAOpC/wAhB0MAAPBCAADyQgAA9EIA" +
      "APZCAAD4QgAA+kIAAPxCAAD+Qv4AGEMAAAFDAAACQwAAA0MAAARDAAAFQwAABkP///9//wA5CUMAAApDAAALQwAA" +
      "DEMAAA1DAAAOQwAAD0MAABBDAAARQwAAEkMAABNDAAAUQwAAFUMAABZDAAAXQ8EAwQDBAMEAwQDBAMEA",
  },
} satisfies Record<string, Omit<ImageFixture, "server">>;

/** `.npy` files that numpy wrote (`numpy.lib.format.write_array`), a JPEG and a PNG that OpenCV wrote. */
export const FILE_FIXTURES = {
  float32NanInfV1: {
    made: "np.array([[0.1, nan, inf], [-inf, -0.0, 3.5]], '<f4'), version 1.0",
    base64:
      "k05VTVBZAQB2AHsnZGVzY3InOiAnPGY0JywgJ2ZvcnRyYW5fb3JkZXInOiBGYWxzZSwgJ3NoYXBlJzogKDIsIDMp" +
      "LCB9ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIArNzMw9" +
      "AADAfwAAgH8AAID/AAAAgAAAYEA=",
  },
  float64BigEndianFortranV1: {
    made: "np.asfortranarray([[1.5, -2.25, 3.0], [4.0, 5e-324, -1.7976931348623157e308]], '>f8'), version 1.0",
    base64:
      "k05VTVBZAQB2AHsnZGVzY3InOiAnPmY4JywgJ2ZvcnRyYW5fb3JkZXInOiBUcnVlLCAnc2hhcGUnOiAoMiwgMyks" +
      "IH0gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAo/+AAA" +
      "AAAAAEAQAAAAAAAAwAIAAAAAAAAAAAAAAAAAAUAIAAAAAAAA/+////////8=",
  },
  uint64V2: {
    made: "np.array([[0, 2**64 - 1], [2**64 - 2, 2**53 + 1]], '<u8'), version 2.0",
    base64:
      "k05VTVBZAgB0AAAAeydkZXNjcic6ICc8dTgnLCAnZm9ydHJhbl9vcmRlcic6IEZhbHNlLCAnc2hhcGUnOiAoMiwg" +
      "MiksIH0gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAoAAAAA" +
      "AAAAAP///////////v////////8BAAAAAAAgAA==",
  },
  float16BigEndianV3: {
    made: "np.array([[0.1, 65504.0], [-65504.0, 6e-8]], '>f2'), version 3.0",
    base64:
      "k05VTVBZAwB0AAAAeydkZXNjcic6ICc+ZjInLCAnZm9ydHJhbl9vcmRlcic6IEZhbHNlLCAnc2hhcGUnOiAoMiwg" +
      "MiksIH0gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAouZnv/" +
      "+/8AAQ==",
  },
  int16RowsColumnsOne: {
    made: "np.array([[-32768, 0, 32767], [1, -1, 2]], '<i2').reshape(2, 3, 1), version 1.0",
    base64:
      "k05VTVBZAQB2AHsnZGVzY3InOiAnPGkyJywgJ2ZvcnRyYW5fb3JkZXInOiBGYWxzZSwgJ3NoYXBlJzogKDIsIDMs" +
      "IDEpLCB9ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAoAgAAA" +
      "/38BAP//AgA=",
  },
  int8OneRowsColumnsFortran: {
    made: "np.asfortranarray(np.arange(6, dtype='i1').reshape(1, 2, 3)), version 1.0",
    base64:
      "k05VTVBZAQB2AHsnZGVzY3InOiAnfGkxJywgJ2ZvcnRyYW5fb3JkZXInOiBUcnVlLCAnc2hhcGUnOiAoMSwgMiwg" +
      "MyksIH0gICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAoAAwEE" +
      "AgU=",
  },
  uint16ThreePerPixel: {
    made: "np.zeros((2, 3, 3), '<u2'), version 1.0",
    base64:
      "k05VTVBZAQB2AHsnZGVzY3InOiAnPHUyJywgJ2ZvcnRyYW5fb3JkZXInOiBGYWxzZSwgJ3NoYXBlJzogKDIsIDMs" +
      "IDMpLCB9ICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgICAgIAoAAAAA" +
      "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
  },
  jpeg: {
    made: "cv2.imencode('.jpg', np.full((2, 2, 3), 128, np.uint8))",
    base64:
      "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAIBAQEBAQIBAQECAgICAgQDAgICAgUEBAMEBgUGBgYFBgYGBwkIBgcJ" +
      "BwYGCAsICQoKCgoKBggLDAsKDAkKCgr/2wBDAQICAgICAgUDAwUKBwYHCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoK" +
      "CgoKCgoKCgoKCgoKCgoKCgoKCgoKCgoKCgr/wAARCAACAAIDASIAAhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAA" +
      "AAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQAAAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAk" +
      "M2JyggkKFhcYGRolJicoKSo0NTY3ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKT" +
      "lJWWl5iZmqKjpKWmp6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QA" +
      "HwEAAwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSExBhJBUQdh" +
      "cRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElKU1RVVldYWVpjZGVmZ2hp" +
      "anN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk" +
      "5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwAooooA/9k=",
  },
  png16bitColor: {
    made: "cv2.imencode('.png', np.array([[[0, 32768, 65535]] * 2] * 2, np.uint16))",
    base64:
      "iVBORw0KGgoAAAANSUhEUgAAAAIAAAACEAIAAACtREYwAAAAFUlEQVQIHWP8/7+BAQYY//9vYIABAFh5BP/5m/JK" +
      "AAAAAElFTkSuQmCC",
  },
} satisfies Record<string, FileFixture>;
