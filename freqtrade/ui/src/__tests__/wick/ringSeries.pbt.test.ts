import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import { RingSeries } from '@/core/wick/ringSeries';

describe('RingSeries', () => {
  it('rejects non-positive capacity', () => {
    expect(() => new RingSeries(0)).toThrow(RangeError);
    expect(() => new RingSeries(1.5)).toThrow(RangeError);
  });

  it('never exceeds capacity and keeps the newest points in order', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 1, max: 32 }),
        fc.array(fc.tuple(fc.integer({ min: 0, max: 1000 }), fc.double({ noNaN: true, noDefaultInfinity: true })), {
          maxLength: 300,
        }),
        (cap, points) => {
          const ring = new RingSeries(cap);
          const accepted: Array<[number, number]> = [];
          let lastTs = -Infinity;
          for (const [t, v] of points) {
            const ok = ring.push(t, v);
            expect(ok).toBe(t >= lastTs);
            if (ok) {
              accepted.push([t, v]);
              lastTs = t;
            }
            expect(ring.length).toBeLessThanOrEqual(cap);
          }
          expect(ring.toPairs()).toEqual(accepted.slice(-cap));
        },
      ),
    );
  });

  it('accepts NaN as a gap marker and rejects infinities', () => {
    const ring = new RingSeries(4);
    expect(ring.push(1, Number.NaN)).toBe(true);
    expect(ring.push(2, Infinity)).toBe(false);
    expect(ring.push(Number.NaN, 1)).toBe(false);
    expect(ring.length).toBe(1);
  });

  it('filters by sinceMs and clears', () => {
    const ring = new RingSeries(8);
    for (let t = 0; t < 6; t += 1) {
      ring.push(t, t * 2);
    }
    expect(ring.toPairs(4)).toEqual([[4, 8], [5, 10]]);
    ring.clear();
    expect(ring.length).toBe(0);
    expect(ring.push(0, 1)).toBe(true);
  });
});
