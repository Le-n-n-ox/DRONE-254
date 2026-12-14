import { describe, expect, test } from "vitest";
import { boundsOf, makeProjector, missionToGame } from "./mapProjection";

describe("boundsOf", () => {
  test("finds the bounding box", () => {
    expect(
      boundsOf([
        [-30, -30],
        [30, 30],
        [0, 10],
      ]),
    ).toEqual({ minX: -30, minY: -30, maxX: 30, maxY: 30 });
  });

  test("skips non-finite points and guards empty input", () => {
    expect(boundsOf([[NaN, 0]])).toEqual({ minX: -1, minY: -1, maxX: 1, maxY: 1 });
    expect(boundsOf([])).toEqual({ minX: -1, minY: -1, maxX: 1, maxY: 1 });
  });

  test("widens zero-area bounds so projection cannot divide by zero", () => {
    const box = boundsOf([[5, 5]]);
    expect(box.maxX - box.minX).toBeGreaterThan(0);
    expect(box.maxY - box.minY).toBeGreaterThan(0);
  });
});

describe("makeProjector", () => {
  const box = { minX: -30, minY: -30, maxX: 30, maxY: 30 };

  test("maps the centre to the canvas middle", () => {
    const project = makeProjector(box, 200, 200, 0);
    expect(project.x(0)).toBeCloseTo(100, 9);
    expect(project.y(0)).toBeCloseTo(100, 9);
  });

  test("keeps north up and fits inside the padding", () => {
    const project = makeProjector(box, 200, 200, 10);
    expect(project.scale).toBeCloseTo(3, 9);
    expect(project.y(30)).toBeLessThan(project.y(-30));
    expect(project.x(-30)).toBeCloseTo(10, 9);
    expect(project.x(30)).toBeCloseTo(190, 9);
    expect(project.y(30)).toBeCloseTo(10, 9);
    expect(project.y(-30)).toBeCloseTo(190, 9);
  });
});

describe("missionToGame", () => {
  test("maps east/north/up to the scene axes", () => {
    expect(missionToGame(10, 20, 2)).toEqual([10, 2, -20]);
    // Backend home (south-west) lands south-west in the scene.
    expect(missionToGame(-24, -24, 0)).toEqual([-24, 0, 24]);
  });
});
