/*-------------------------------------
Copyright: CEA-LIST/DIASI/SIALV/LVA
Author : pixano@cea.fr
License: CECILL-C
-------------------------------------*/

/** The bounds of a `WeightedLRUCache`, and what it does with the entries that leave it. */
export interface WeightedLRUCacheOptions<K, V> {
  /** The most entries that it keeps. */
  readonly maxEntries: number;
  /** The most weight that it keeps, the sum of the weights of its entries. */
  readonly maxWeight: number;
  /** The weight of a value: a finite number, 0 or more, taken once, when the value is set. */
  readonly weightOf: (value: V) => number;
  /**
   * Called with each entry that leaves the cache: evicted, deleted, cleared, or replaced by another
   * value of its key. Not called when a key is set again to the value that it holds.
   */
  readonly onEvict?: (key: K, value: V) => void;
}

interface Entry<V> {
  readonly value: V;
  readonly weight: number;
}

/**
 * A cache of the entries used most recently, bounded by their number and by their weight, such as
 * the bytes of the numbers of decoded value images (UI-104). When a `set` takes it over a bound,
 * it evicts the entries used least recently first, until it is within both.
 *
 * An entry may be pinned, such as a frame that a view shows: no bound evicts it, so the cache can
 * hold more than its bounds while pinned entries outweigh them. The entry that a `set` stores stays
 * too, even when it alone outweighs the bound, so that it can be pinned; it is the first to go at
 * the next `set`, unless it was pinned or used since. An entry unpinned stays until a `set` finds
 * the cache over a bound. A pin belongs to its key, present or not: a key pinned before it is set
 * is pinned once it is.
 */
export class WeightedLRUCache<K, V> {
  readonly maxEntries: number;
  readonly maxWeight: number;
  private readonly weightOf: (value: V) => number;
  private readonly onEvict?: (key: K, value: V) => void;
  /** The entries, the least recently used first. */
  private readonly entries = new Map<K, Entry<V>>();
  /** How many times each key is pinned, and not unpinned since. */
  private readonly pins = new Map<K, number>();
  private totalWeight = 0;

  constructor(options: WeightedLRUCacheOptions<K, V>) {
    if (!(options.maxEntries >= 0)) {
      throw new RangeError(`maxEntries must be 0 or more, got ${options.maxEntries}`);
    }
    if (!(options.maxWeight >= 0)) {
      throw new RangeError(`maxWeight must be 0 or more, got ${options.maxWeight}`);
    }
    this.maxEntries = options.maxEntries;
    this.maxWeight = options.maxWeight;
    this.weightOf = options.weightOf;
    this.onEvict = options.onEvict;
  }

  /** The value of a key, which becomes the most recently used. */
  get(key: K): V | undefined {
    const entry = this.entries.get(key);
    if (entry === undefined) return undefined;
    this.entries.delete(key);
    this.entries.set(key, entry);
    return entry.value;
  }

  /** The value of a key, which keeps its place among the entries used least recently. */
  peek(key: K): V | undefined {
    return this.entries.get(key)?.value;
  }

  has(key: K): boolean {
    return this.entries.has(key);
  }

  /**
   * Store the value of a key, as the most recently used, then evict the entries used least
   * recently, neither pinned nor this one, while the cache is over a bound.
   *
   * @throws RangeError when the weight of the value is not a finite number, 0 or more.
   */
  set(key: K, value: V): void {
    const weight = this.weightOf(value);
    if (!(Number.isFinite(weight) && weight >= 0)) {
      throw new RangeError(`a weight must be a finite number, 0 or more, got ${weight}`);
    }
    const previous = this.entries.get(key);
    if (previous !== undefined) this.remove(key, previous);
    const entry: Entry<V> = { value, weight };
    this.entries.set(key, entry);
    this.totalWeight += weight;

    const left: Array<readonly [K, V]> = [];
    if (previous !== undefined && previous.value !== value) left.push([key, previous.value]);
    for (const [otherKey, other] of this.entries) {
      if (!this.isOverBounds()) break;
      if (other === entry || this.isPinned(otherKey)) continue;
      this.remove(otherKey, other);
      left.push([otherKey, other.value]);
    }
    for (const [leftKey, leftValue] of left) this.onEvict?.(leftKey, leftValue);
  }

  /** Remove the entry of a key, pinned or not; its pin stays with the key. */
  delete(key: K): boolean {
    const entry = this.entries.get(key);
    if (entry === undefined) return false;
    this.remove(key, entry);
    this.onEvict?.(key, entry.value);
    return true;
  }

  /** Remove every entry, pinned or not, and every pin. */
  clear(): void {
    const entries = [...this.entries];
    this.entries.clear();
    this.pins.clear();
    this.totalWeight = 0;
    for (const [key, entry] of entries) this.onEvict?.(key, entry.value);
  }

  /** Keep the entry of a key from being evicted until it is unpinned as many times. */
  pin(key: K): void {
    this.pins.set(key, (this.pins.get(key) ?? 0) + 1);
  }

  /** Undo one pin of a key. A key that no pin holds any more may be evicted at the next `set`. */
  unpin(key: K): void {
    const count = this.pins.get(key);
    if (count === undefined) return;
    if (count > 1) this.pins.set(key, count - 1);
    else this.pins.delete(key);
  }

  isPinned(key: K): boolean {
    return this.pins.has(key);
  }

  /** The number of its entries. */
  get size(): number {
    return this.entries.size;
  }

  /** The sum of the weights of its entries. */
  get weight(): number {
    return this.totalWeight;
  }

  private isOverBounds(): boolean {
    return this.entries.size > this.maxEntries || this.totalWeight > this.maxWeight;
  }

  private remove(key: K, entry: Entry<V>): void {
    this.entries.delete(key);
    // An empty cache weighs exactly nothing, whatever the sums of weights that are not whole.
    this.totalWeight = this.entries.size === 0 ? 0 : this.totalWeight - entry.weight;
  }
}
