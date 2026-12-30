/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

import { describe, expect, it } from "vitest";

import { LRUCache } from "$lib/services/LRUCache";
import { WeightedLRUCache } from "$lib/services/WeightedLRUCache";

// The decoded frames of a view, bounded by their number and by their weight (UI-104), the frames
// that a view shows pinned so that no bound evicts them.

interface Frame {
  readonly name: string;
  readonly bytes: number;
}

const frame = (name: string, bytes = 0): Frame => ({ name, bytes });

function cacheOf(maxEntries: number, maxWeight: number) {
  const evicted: string[] = [];
  const cache = new WeightedLRUCache<string, Frame>({
    maxEntries,
    maxWeight,
    weightOf: (value) => value.bytes,
    onEvict: (key, value) => evicted.push(`${key}=${value.name}`),
  });
  return { cache, evicted };
}

const keysOf = (cache: WeightedLRUCache<string, Frame>, candidates: readonly string[]) =>
  candidates.filter((key) => cache.has(key));

/** A generator of the same numbers at each run, from a seed. */
function seeded(seed: number): () => number {
  let state = seed >>> 0;
  return () => {
    state = (Math.imul(state, 1664525) + 1013904223) >>> 0;
    return state / 2 ** 32;
  };
}

describe("WeightedLRUCache", () => {
  it("evicts by count as LRUCache does", () => {
    const random = seeded(96);
    const keys = Array.from({ length: 12 }, (_, at) => `k${at}`);
    // Each key holds one value, so that setting a key again replaces nothing.
    const values: Record<string, Frame> = Object.fromEntries(keys.map((key) => [key, frame(key)]));
    const lruEvicted: string[] = [];
    const lru = new LRUCache<string, Frame>(5, (key) => lruEvicted.push(key));
    const weightedEvicted: string[] = [];
    const weighted = new WeightedLRUCache<string, Frame>({
      maxEntries: 5,
      maxWeight: Number.POSITIVE_INFINITY,
      weightOf: () => 1,
      onEvict: (key) => weightedEvicted.push(key),
    });
    for (let step = 0; step < 2000; step++) {
      const key = keys[Math.floor(random() * keys.length)];
      const action = random();
      if (action < 0.5) {
        lru.set(key, values[key]);
        weighted.set(key, values[key]);
      } else if (action < 0.9) {
        expect(weighted.get(key)).toBe(lru.get(key));
      } else {
        expect(weighted.delete(key)).toBe(lru.delete(key));
      }
      expect(weighted.size).toBe(lru.size);
    }
    expect(weightedEvicted).toEqual(lruEvicted);
    expect(keysOf(weighted, keys)).toEqual(keys.filter((key) => lru.has(key)));
    expect(lruEvicted.length).toBeGreaterThan(100);
  });

  it("evicts by weight the entries used least recently, get refreshing an entry and peek not", () => {
    const { cache, evicted } = cacheOf(100, 10);
    cache.set("a", frame("a", 4));
    cache.set("b", frame("b", 4));
    cache.set("c", frame("c", 4));
    expect(evicted).toEqual(["a=a"]);
    expect(cache.weight).toBe(8);

    expect(cache.get("b")?.name).toBe("b");
    cache.set("d", frame("d", 4));
    expect(evicted).toEqual(["a=a", "c=c"]);

    expect(cache.peek("b")?.name).toBe("b");
    cache.set("e", frame("e", 4));
    expect(evicted).toEqual(["a=a", "c=c", "b=b"]);
    expect(keysOf(cache, ["a", "b", "c", "d", "e"])).toEqual(["d", "e"]);
    expect(cache.size).toBe(2);
    expect(cache.weight).toBe(8);
  });

  it("evicts as many entries as it takes to come back within the weight", () => {
    const { cache, evicted } = cacheOf(100, 10);
    for (const name of ["a", "b", "c", "d", "e"]) cache.set(name, frame(name, 2));
    cache.set("f", frame("f", 9));
    expect(evicted).toEqual(["a=a", "b=b", "c=c", "d=d", "e=e"]);
    expect(cache.weight).toBe(9);
  });

  it("keeps the entry that it just stored, even when it alone outweighs the bound, until the next set", () => {
    const { cache, evicted } = cacheOf(100, 10);
    cache.set("a", frame("a", 3));
    cache.set("heavy", frame("heavy", 25));
    expect(evicted).toEqual(["a=a"]);
    expect(cache.has("heavy")).toBe(true);
    expect(cache.weight).toBe(25);
    cache.set("b", frame("b", 3));
    expect(evicted).toEqual(["a=a", "heavy=heavy"]);
    expect(cache.weight).toBe(3);
  });

  it("never evicts a pinned entry, even over the bound, and lets it go at the next set once unpinned", () => {
    const { cache, evicted } = cacheOf(100, 10);
    cache.set("shown", frame("shown", 8));
    cache.pin("shown");
    cache.set("ahead", frame("ahead", 8));
    // Over the bound, with nothing that it may evict: the pinned entry and the one just stored.
    expect(evicted).toEqual([]);
    expect(cache.weight).toBe(16);

    cache.set("next", frame("next", 1));
    expect(evicted).toEqual(["ahead=ahead"]);
    expect(keysOf(cache, ["shown", "ahead", "next"])).toEqual(["shown", "next"]);

    cache.unpin("shown");
    expect(cache.isPinned("shown")).toBe(false);
    expect(evicted).toEqual(["ahead=ahead"]);
    cache.set("later", frame("later", 2));
    expect(evicted).toEqual(["ahead=ahead", "shown=shown"]);
    expect(keysOf(cache, ["shown", "next", "later"])).toEqual(["next", "later"]);
  });

  it("holds a pin until it is undone as many times as it was made", () => {
    const { cache, evicted } = cacheOf(1, Number.POSITIVE_INFINITY);
    cache.set("shown", frame("shown"));
    cache.pin("shown");
    cache.pin("shown");
    cache.unpin("shown");
    cache.set("other", frame("other"));
    expect(evicted).toEqual([]);
    cache.unpin("shown");
    cache.unpin("shown");
    cache.set("third", frame("third"));
    expect(evicted).toEqual(["shown=shown", "other=other"]);
  });

  it("pins a key before it is stored, so that it holds once it is", () => {
    const { cache, evicted } = cacheOf(1, Number.POSITIVE_INFINITY);
    cache.pin("soon");
    expect(cache.isPinned("soon")).toBe(true);
    expect(cache.has("soon")).toBe(false);
    cache.set("soon", frame("soon"));
    cache.set("other", frame("other"));
    cache.set("third", frame("third"));
    expect(evicted).toEqual(["other=other"]);
    expect(cache.has("soon")).toBe(true);
  });

  it("bounds entries that weigh nothing by their count alone", () => {
    const { cache, evicted } = cacheOf(3, 10);
    cache.set("heavy", frame("heavy", 10));
    for (const name of ["a", "b"]) cache.set(name, frame(name, 0));
    expect(evicted).toEqual([]);
    expect(cache.weight).toBe(10);
    cache.set("c", frame("c", 0));
    expect(evicted).toEqual(["heavy=heavy"]);

    const { cache: weightless, evicted: weightlessEvicted } = cacheOf(3, 0);
    for (const name of ["a", "b", "c", "d"]) weightless.set(name, frame(name, 0));
    expect(weightlessEvicted).toEqual(["a=a"]);
    expect(weightless.size).toBe(3);
    expect(weightless.weight).toBe(0);
  });

  it("calls onEvict for an entry evicted, deleted, cleared or replaced by another value", () => {
    const { cache, evicted } = cacheOf(2, Number.POSITIVE_INFINITY);
    const a = frame("a");
    cache.set("a", a);
    cache.set("a", a);
    expect(evicted).toEqual([]);
    cache.set("a", frame("a2"));
    expect(evicted).toEqual(["a=a"]);

    cache.set("b", frame("b"));
    cache.set("c", frame("c"));
    expect(evicted).toEqual(["a=a", "a=a2"]);

    expect(cache.delete("b")).toBe(true);
    expect(cache.delete("b")).toBe(false);
    expect(evicted).toEqual(["a=a", "a=a2", "b=b"]);

    cache.set("d", frame("d", 5));
    cache.pin("d");
    cache.clear();
    expect(evicted).toEqual(["a=a", "a=a2", "b=b", "c=c", "d=d"]);
    expect(cache.size).toBe(0);
    expect(cache.weight).toBe(0);
    expect(cache.isPinned("d")).toBe(false);
  });

  it("deletes a pinned entry when asked, its pin staying with its key", () => {
    const { cache, evicted } = cacheOf(1, Number.POSITIVE_INFINITY);
    cache.set("shown", frame("shown", 3));
    cache.pin("shown");
    expect(cache.delete("shown")).toBe(true);
    expect(evicted).toEqual(["shown=shown"]);
    expect(cache.weight).toBe(0);
    expect(cache.isPinned("shown")).toBe(true);
  });

  it("weighs each value once, when it is stored, and keeps its weight exact", () => {
    let calls = 0;
    const cache = new WeightedLRUCache<string, Frame>({
      maxEntries: 10,
      maxWeight: Number.POSITIVE_INFINITY,
      weightOf: (value) => {
        calls += 1;
        return value.bytes;
      },
    });
    cache.set("a", frame("a", 0.1));
    cache.set("b", frame("b", 0.2));
    cache.get("a");
    cache.peek("b");
    expect(calls).toBe(2);
    cache.delete("a");
    cache.delete("b");
    expect(cache.weight).toBe(0);
  });

  it("refuses a weight that is not a finite number, 0 or more, and bounds below 0", () => {
    const { cache } = cacheOf(10, 10);
    for (const bytes of [-1, Number.NaN, Number.POSITIVE_INFINITY]) {
      expect(() => cache.set("bad", frame("bad", bytes))).toThrow(RangeError);
    }
    expect(cache.size).toBe(0);
    expect(() => cacheOf(-1, 10)).toThrow(RangeError);
    expect(() => cacheOf(10, Number.NaN)).toThrow(RangeError);
  });
});
