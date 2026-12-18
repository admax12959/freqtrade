/**
 * Fixed-capacity time series. Memory is bounded at construction; pushing never allocates.
 * Oldest points are overwritten first. Timestamps must be non-decreasing; a point older
 * than the newest stored point is dropped (late/duplicate frame). NaN values mark gaps.
 */
export class RingSeries {
  readonly capacity: number;
  private readonly ts: Float64Array;
  private readonly values: Float64Array;
  private head = 0;
  private count = 0;
  private lastTs = Number.NEGATIVE_INFINITY;

  constructor(capacity: number) {
    if (!Number.isInteger(capacity) || capacity <= 0) {
      throw new RangeError(`RingSeries capacity must be a positive integer, got ${capacity}`);
    }
    this.capacity = capacity;
    this.ts = new Float64Array(capacity);
    this.values = new Float64Array(capacity);
  }

  get length(): number {
    return this.count;
  }

  /** Timestamp of the newest stored point, or null when empty. */
  get latestTs(): number | null {
    return this.count > 0 ? this.lastTs : null;
  }

  push(tsMs: number, value: number): boolean {
    // NaN is a legal value (gap marker); infinities and bad timestamps are not.
    if (!Number.isFinite(tsMs) || value === Infinity || value === -Infinity || tsMs < this.lastTs) {
      return false;
    }
    this.ts[this.head] = tsMs;
    this.values[this.head] = value;
    this.head = (this.head + 1) % this.capacity;
    if (this.count < this.capacity) {
      this.count += 1;
    }
    this.lastTs = tsMs;
    return true;
  }

  clear(): void {
    this.head = 0;
    this.count = 0;
    this.lastTs = Number.NEGATIVE_INFINITY;
  }

  /** Oldest to newest as [tsMs, value] pairs, optionally restricted to ts >= sinceMs. */
  toPairs(sinceMs = Number.NEGATIVE_INFINITY): Array<[number, number]> {
    const out: Array<[number, number]> = [];
    const start = (this.head - this.count + this.capacity) % this.capacity;
    for (let i = 0; i < this.count; i += 1) {
      const idx = (start + i) % this.capacity;
      const t = this.ts[idx];
      if (t >= sinceMs) {
        out.push([t, this.values[idx]]);
      }
    }
    return out;
  }
}
