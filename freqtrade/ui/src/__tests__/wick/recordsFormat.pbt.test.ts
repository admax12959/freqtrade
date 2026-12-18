import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import {
  buildFilter,
  EMPTY_DRAFT,
  formatSnapshotNumber,
  groupSnapshot,
  toTransitions,
} from '@/components/wick/records/recordsFormat';

const leaf = fc.oneof(
  fc.constant(null),
  fc.boolean(),
  fc.string({ maxLength: 6 }),
  fc.double({ noNaN: true, noDefaultInfinity: true }),
);
const key = fc.stringMatching(/^[a-z]{1,4}$/);
const tree: fc.Arbitrary<unknown> = fc.letrec((tie) => ({
  node: fc.oneof(
    { depthSize: 'small' },
    leaf,
    fc.array(leaf, { maxLength: 4 }),
    fc.dictionary(key, tie('node'), { maxKeys: 3 }),
  ),
})).node;

function countLeaves(v: unknown): number {
  if (v !== null && typeof v === 'object' && !Array.isArray(v)) {
    const vals = Object.values(v as object);
    return vals.length === 0 ? 1 : vals.reduce<number>((n, x) => n + countLeaves(x), 0);
  }
  if (Array.isArray(v) && v.length > 0 && !v.every((x) => x === null || typeof x !== 'object')) {
    return v.reduce<number>((n, x) => n + countLeaves(x), 0);
  }
  return 1;
}

describe('formatSnapshotNumber', () => {
  it('keeps integers exact and non-integers within 6 significant digits', () => {
    fc.assert(
      fc.property(fc.double({ noNaN: true, noDefaultInfinity: true }), (n) => {
        const out = formatSnapshotNumber(n);
        if (Number.isInteger(n)) {
          expect(out).toBe(String(n));
        } else {
          const back = Number(out);
          expect(Math.abs(back - n)).toBeLessThanOrEqual(Math.abs(n) * 5e-6 + Number.EPSILON);
          const digits = out.replace(/e[+-]?\d+$/i, '').replace(/^-/, '').replace('.', '').replace(/^0+/, '');
          expect(digits.replace(/0+$/, '').length).toBeLessThanOrEqual(6);
        }
      }),
    );
  });
});

describe('groupSnapshot', () => {
  it('never drops or duplicates a leaf and paths are unique within a group', () => {
    fc.assert(
      fc.property(fc.dictionary(key, tree, { maxKeys: 5 }), (snapshot) => {
        const groups = groupSnapshot(snapshot);
        const rows = groups.reduce((n, g) => n + g.rows.length, 0);
        const expected = Object.values(snapshot).reduce<number>((n, v) => n + countLeaves(v), 0);
        expect(rows).toBe(expected);
        for (const g of groups) {
          expect(new Set(g.rows.map((r) => r.path)).size).toBe(g.rows.length);
        }
      }),
    );
  });

  it('flattens nested keys with dot paths', () => {
    const g = groupSnapshot({ a: { b: { c: 1 }, d: null }, s: 2 });
    expect(g).toEqual([
      { key: null, rows: [{ path: 's', value: 2 }] },
      {
        key: 'a',
        rows: [
          { path: 'b.c', value: 1 },
          { path: 'd', value: null },
        ],
      },
    ]);
  });
});

describe('buildFilter and toTransitions', () => {
  it('omits empty fields and maps dates to local day bounds', () => {
    expect(buildFilter(EMPTY_DRAFT, null)).toEqual({});
    const f = buildFilter({ ...EMPTY_DRAFT, from: '2026-12-17', to: '2026-12-17' }, 'live');
    expect(f.mode).toBe('live');
    expect(f.from_ms).toBe(new Date(2026, 11, 17, 0, 0, 0, 0).getTime());
    expect(f.to_ms).toBe(new Date(2026, 11, 17, 23, 59, 59, 999).getTime());
  });

  it('keeps only TRANSITION events', () => {
    const out = toTransitions([
      { seq: 1, ts_ms: 1, event_kind: 'ORDER', payload: {} },
      { seq: 2, ts_ms: 2, event_kind: 'TRANSITION', payload: { prev: 'IDLE', next: 'QUOTING' } },
    ]);
    expect(out).toEqual([
      { seq: 2, ts_ms: 2, prev: 'IDLE', event: null, next: 'QUOTING', reason: null },
    ]);
  });
});
