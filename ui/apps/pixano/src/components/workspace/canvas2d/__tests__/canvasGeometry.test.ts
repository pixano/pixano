/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { clampNormalizedCoords, cutRectToImage } from "../canvasGeometry";

const W = 100;
const H = 50;

describe("cutRectToImage", () => {
  it("leaves a box inside the image as it is", () => {
    expect(cutRectToImage({ x: 10, y: 5, width: 30, height: 20 }, W, H)).toEqual({
      x: 10,
      y: 5,
      width: 30,
      height: 20,
    });
  });

  it("cuts a box past the left and top edges at them", () => {
    expect(cutRectToImage({ x: -20, y: -10, width: 50, height: 30 }, W, H)).toEqual({
      x: 0,
      y: 0,
      width: 30,
      height: 20,
    });
  });

  it("cuts a box past the right and bottom edges at them", () => {
    expect(cutRectToImage({ x: 80, y: 40, width: 50, height: 30 }, W, H)).toEqual({
      x: 80,
      y: 40,
      width: 20,
      height: 10,
    });
  });

  it("turns a box drawn up and to the left the right way", () => {
    expect(cutRectToImage({ x: 40, y: 30, width: -30, height: -20 }, W, H)).toEqual({
      x: 10,
      y: 10,
      width: 30,
      height: 20,
    });
  });

  it("turns a box drawn to the left the right way, then cuts it", () => {
    expect(cutRectToImage({ x: 20, y: 10, width: -50, height: 10 }, W, H)).toEqual({
      x: 0,
      y: 10,
      width: 20,
      height: 10,
    });
  });

  it("drops a box drawn wholly off the image", () => {
    expect(cutRectToImage({ x: -40, y: 10, width: 30, height: 10 }, W, H)).toBeNull();
    expect(cutRectToImage({ x: 10, y: 60, width: 30, height: 10 }, W, H)).toBeNull();
    expect(cutRectToImage({ x: 100, y: 10, width: 30, height: 10 }, W, H)).toBeNull();
  });

  it("keeps a resized box wholly past an edge at the least size against it", () => {
    expect(
      cutRectToImage({ x: -30, y: 10, width: 30, height: 10 }, W, H, { keepOutside: true }),
    ).toEqual({ x: 0, y: 10, width: 1, height: 10 });
    expect(
      cutRectToImage({ x: 110, y: 10, width: 30, height: 10 }, W, H, { keepOutside: true }),
    ).toEqual({ x: 99, y: 10, width: 1, height: 10 });
  });

  it("never leaves less than the least size", () => {
    expect(cutRectToImage({ x: 99.5, y: 10, width: 10, height: 10 }, W, H)).toEqual({
      x: 99,
      y: 10,
      width: 1,
      height: 10,
    });
  });

  it("refuses numbers that are not finite, and an image with no size", () => {
    expect(cutRectToImage({ x: Number.NaN, y: 0, width: 10, height: 10 }, W, H)).toBeNull();
    expect(cutRectToImage({ x: 0, y: 0, width: Infinity, height: 10 }, W, H)).toBeNull();
    expect(cutRectToImage({ x: 0, y: 0, width: 10, height: 10 }, 0, H)).toBeNull();
  });
});

describe("clampNormalizedCoords", () => {
  it("leaves coordinates inside the image as they are", () => {
    expect(clampNormalizedCoords([0.1, 0.2, 0.3, 0.4])).toEqual([0.1, 0.2, 0.3, 0.4]);
  });

  it("puts float noise at an edge on it", () => {
    const [x, y] = clampNormalizedCoords([-8.9e-18, 1e-12, 0.5, 0.5]);
    expect(x).toBe(0);
    expect(y).toBe(0);
  });

  it("ends a box reaching past the right or bottom edge on it", () => {
    const [x, y, w, h] = clampNormalizedCoords([0.8, 0.9, 0.5, 0.3]);
    expect(x + w).toBe(1);
    expect(y + h).toBe(1);
  });

  it("starts a box reaching past the left or top edge on it", () => {
    const coords = clampNormalizedCoords([-0.2, -0.1, 0.5, 0.3]);
    expect(coords[0]).toBe(0);
    expect(coords[1]).toBe(0);
    expect(coords[2]).toBeCloseTo(0.3);
    expect(coords[3]).toBeCloseTo(0.2);
  });

  it("refuses coordinates that are not finite", () => {
    expect(clampNormalizedCoords([Number.NaN, 0, 0.5, 0.5])).toBeNull();
  });
});
