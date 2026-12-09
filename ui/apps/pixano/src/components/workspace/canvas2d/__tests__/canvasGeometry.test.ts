/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import {
  boundBoxToImage,
  clampNormalizedCoords,
  clampPointToImage,
  cutRectToImage,
  imageBoundBoxFunc,
} from "../canvasGeometry";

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

describe("clampPointToImage", () => {
  it("leaves a point on the image as it is", () => {
    expect(clampPointToImage({ x: 30, y: 20 }, W, H)).toEqual({ x: 30, y: 20 });
  });

  it("puts a point past an edge on it", () => {
    expect(clampPointToImage({ x: -5, y: 20 }, W, H)).toEqual({ x: 0, y: 20 });
    expect(clampPointToImage({ x: 30, y: -5 }, W, H)).toEqual({ x: 30, y: 0 });
    expect(clampPointToImage({ x: 130, y: 20 }, W, H)).toEqual({ x: W, y: 20 });
    expect(clampPointToImage({ x: 30, y: 80 }, W, H)).toEqual({ x: 30, y: H });
  });

  it("puts a point past a corner on the corner", () => {
    expect(clampPointToImage({ x: 150, y: -40 }, W, H)).toEqual({ x: W, y: 0 });
  });
});

describe("boundBoxToImage", () => {
  // The image as a Transformer sees it: placed at (50, 20) on the page, two page pixels a pixel.
  const image = { x: 50, y: 20, width: 2 * W, height: 2 * H };
  const pixel = 2;

  it("leaves a box on the image as it is, with what else it carries", () => {
    const box = { x: 60, y: 30, width: 40, height: 20, rotation: 0 };
    expect(boundBoxToImage(box, image, pixel)).toEqual(box);
  });

  it("stops a box at the image's right edge, in the Transformer's coordinates", () => {
    const box = { x: 200, y: 30, width: 100, height: 20, rotation: 0 };
    expect(boundBoxToImage(box, image, pixel)).toEqual({
      x: 200,
      y: 30,
      width: 50,
      height: 20,
      rotation: 0,
    });
  });

  it("stops a box at the image's top left corner", () => {
    expect(boundBoxToImage({ x: 0, y: 0, width: 100, height: 60 }, image, pixel)).toEqual({
      x: 50,
      y: 20,
      width: 50,
      height: 40,
    });
  });

  it("turns a box a handle crossed the right way, then stops it at the edge", () => {
    expect(boundBoxToImage({ x: 80, y: 30, width: -60, height: 20 }, image, pixel)).toEqual({
      x: 50,
      y: 30,
      width: 30,
      height: 20,
    });
  });

  it("keeps a pixel of a box taken wholly past an edge, against it", () => {
    expect(boundBoxToImage({ x: 300, y: 30, width: 40, height: 20 }, image, pixel)).toEqual({
      x: 248,
      y: 30,
      width: 2,
      height: 20,
    });
  });

  it("leaves a box whose numbers are not finite to Konva", () => {
    const box = { x: Number.NaN, y: 30, width: 40, height: 20 };
    expect(boundBoxToImage(box, image, pixel)).toBe(box);
  });
});

describe("imageBoundBoxFunc", () => {
  // A parent placed at (50, 20), two page pixels an image pixel.
  const parent = {
    getAbsoluteTransform: () => ({
      point: ({ x, y }: { x: number; y: number }) => ({ x: 50 + 2 * x, y: 20 + 2 * y }),
    }),
  };

  it("stops the box at the image's edges, found through the parent's transform", () => {
    const bound = imageBoundBoxFunc(
      () => parent,
      () => ({ width: W, height: H }),
    );
    const old = { x: 60, y: 30, width: 40, height: 20 };
    expect(bound(old, { x: 60, y: 30, width: 400, height: 20 })).toEqual({
      x: 60,
      y: 30,
      width: 190,
      height: 20,
    });
  });

  it("does not bound the box while the parent or the image's size is unknown", () => {
    const box = { x: 60, y: 30, width: 400, height: 20 };
    expect(
      imageBoundBoxFunc(
        () => undefined,
        () => ({ width: W, height: H }),
      )(box, box),
    ).toBe(box);
    expect(
      imageBoundBoxFunc(
        () => parent,
        () => ({ width: 0, height: 0 }),
      )(box, box),
    ).toBe(box);
  });
});

describe("boundBoxToImage, for a proportional resize", () => {
  const image = { x: 0, y: 0, width: 100, height: 100 };

  it("keeps a square square when its corner reaches the right edge", () => {
    // The review's case: a 20 × 20 square at (70, 10), pulled by its bottom-right corner to 60 × 60.
    const old = { x: 70, y: 10, width: 20, height: 20 };
    expect(boundBoxToImage({ x: 70, y: 10, width: 60, height: 60 }, image, 1, old)).toEqual({
      x: 70,
      y: 10,
      width: 30,
      height: 30,
    });
  });

  it("turns about the bottom-right corner when the top-left one is pulled out", () => {
    const old = { x: 20, y: 20, width: 40, height: 40 };
    expect(boundBoxToImage({ x: -20, y: -20, width: 80, height: 80 }, image, 1, old)).toEqual({
      x: 0,
      y: 0,
      width: 60,
      height: 60,
    });
  });

  it("keeps the centre of a centred resize, and its ratio", () => {
    const old = { x: 40, y: 45, width: 20, height: 10 };
    const fitted = boundBoxToImage({ x: -10, y: 20, width: 120, height: 60 }, image, 1, old);
    expect(fitted.x).toBeCloseTo(0);
    expect(fitted.y).toBeCloseTo(25);
    expect(fitted.width).toBeCloseTo(100);
    expect(fitted.height).toBeCloseTo(50);
  });

  it("cuts each side apart when the resize does not keep the ratio", () => {
    const old = { x: 70, y: 10, width: 20, height: 20 };
    // A middle handle: one side only.
    expect(boundBoxToImage({ x: 70, y: 10, width: 60, height: 20 }, image, 1, old)).toEqual({
      x: 70,
      y: 10,
      width: 30,
      height: 20,
    });
    // A corner without Shift: both sides, another ratio.
    expect(boundBoxToImage({ x: 70, y: 10, width: 60, height: 40 }, image, 1, old)).toEqual({
      x: 70,
      y: 10,
      width: 30,
      height: 40,
    });
  });

  it("leaves a proportional resize that stays on the image as it is", () => {
    const old = { x: 10, y: 10, width: 20, height: 20 };
    const box = { x: 10, y: 10, width: 40, height: 40 };
    expect(boundBoxToImage(box, image, 1, old)).toEqual(box);
  });
});
