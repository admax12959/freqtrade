import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import type { WickServerFrame } from '@/core/api/wickTypes';
import {
  applyWickFrame,
  initialWickStreamState,
  isModeConfirmed,
  parseApprovalEvent,
  WICK_BEHIND_HB_LIMIT,
  WICK_EVENT_CAP,
  type WickStreamState,
} from '@/core/wick/reducer';
import { makeEvent, makeHb, makeSnapshot, makeState } from './fixtures';

function run(frames: WickServerFrame[], from?: WickStreamState) {
  let state = from ?? initialWickStreamState();
  const outcomes: string[] = [];
  for (const f of frames) {
    const r = applyWickFrame(state, f);
    state = r.state;
    outcomes.push(r.outcome);
  }
  return { state, outcomes };
}

const frameArb = (maxSeq: number) =>
  fc.oneof(
    fc.integer({ min: 1, max: maxSeq }).map((s) => makeEvent(s) as WickServerFrame),
    fc.integer({ min: 0, max: maxSeq }).map((s) => makeHb(s) as WickServerFrame),
    fc
      .tuple(fc.constantFrom('BTC/USDT', 'ETH/USDT', 'BNB/USDT'), fc.integer({ min: 0, max: 5000 }))
      .map(([sym, ts]) => makeState(sym, { ts_ms: ts }) as WickServerFrame),
  );

describe('wick reducer properties', () => {
  it('events are only applied in strict seq order, whatever the delivery', () => {
    fc.assert(
      fc.property(fc.array(frameArb(40), { maxLength: 200 }), (frames) => {
        const { state } = run([makeSnapshot(0), ...frames]);
        const seqs = state.events.map((e) => e.seq);
        for (let i = 1; i < seqs.length; i += 1) {
          expect(seqs[i]).toBe(seqs[i - 1] + 1);
        }
        if (seqs.length > 0) {
          expect(state.lastSeq).toBe(seqs[seqs.length - 1]);
        }
        expect(state.events.length).toBeLessThanOrEqual(WICK_EVENT_CAP);
      }),
    );
  });

  it('lastSeq never decreases except through a snapshot', () => {
    fc.assert(
      fc.property(fc.array(frameArb(40), { maxLength: 200 }), (frames) => {
        let state = applyWickFrame(initialWickStreamState(), makeSnapshot(0)).state;
        let last = state.lastSeq;
        for (const f of frames) {
          state = applyWickFrame(state, f).state;
          expect(state.lastSeq).toBeGreaterThanOrEqual(last);
          last = state.lastSeq;
        }
      }),
    );
  });

  it('re-applying any applied frame is idempotent', () => {
    fc.assert(
      fc.property(fc.array(frameArb(30), { maxLength: 100 }), (frames) => {
        const { state } = run([makeSnapshot(0), ...frames]);
        for (const f of frames) {
          const again = applyWickFrame(state, f);
          if (f.kind === 'event' && f.seq <= state.lastSeq) {
            expect(again.outcome).toBe('ignored');
            expect(again.state).toBe(state);
          }
        }
      }),
    );
  });

  it('in-order delivery plus duplicates equals clean in-order delivery', () => {
    fc.assert(
      fc.property(
        fc.integer({ min: 1, max: 60 }),
        fc.array(fc.nat(), { maxLength: 40 }),
        (n, dupPicks) => {
          const clean: WickServerFrame[] = [makeSnapshot(0)];
          for (let s = 1; s <= n; s += 1) {
            clean.push(makeEvent(s));
          }
          const noisy: WickServerFrame[] = [makeSnapshot(0)];
          for (let s = 1; s <= n; s += 1) {
            noisy.push(makeEvent(s));
            for (const d of dupPicks) {
              if (d % n === s - 1) {
                noisy.push(makeEvent(Math.max(1, s - (d % 3))));
              }
            }
          }
          expect(run(noisy).state.events).toEqual(run(clean).state.events);
        },
      ),
    );
  });

  it('any gap or foreign run demands resync and leaves state untouched', () => {
    fc.assert(
      fc.property(fc.integer({ min: 0, max: 50 }), fc.integer({ min: 2, max: 20 }), (head, jump) => {
        const base = applyWickFrame(initialWickStreamState(), makeSnapshot(head)).state;
        const gap = applyWickFrame(base, makeEvent(head + jump));
        expect(gap.outcome).toBe('resync');
        expect(gap.state).toBe(base);
        const foreign = applyWickFrame(base, makeEvent(head + 1, { run_id: 'run-2' }));
        expect(foreign.outcome).toBe('resync');
      }),
    );
  });

  it('a snapshot after any disturbed stream converges to the clean state', () => {
    fc.assert(
      fc.property(fc.array(frameArb(40), { maxLength: 150 }), fc.integer({ min: 0, max: 60 }), (frames, head) => {
        const snap = makeSnapshot(head);
        const disturbed = run([makeSnapshot(0), ...frames, snap]).state;
        const clean = run([snap]).state;
        expect(disturbed.lastSeq).toBe(clean.lastSeq);
        expect(disturbed.events).toEqual(clean.events);
        expect(disturbed.symbols).toEqual(clean.symbols);
        expect(disturbed.runId).toBe(clean.runId);
      }),
    );
  });
});

describe('wick reducer examples', () => {
  it('ignores events and state before the first snapshot', () => {
    const r = run([makeEvent(1), makeState('BTC/USDT'), makeHb(1)]);
    expect(r.outcomes).toEqual(['ignored', 'ignored', 'ignored']);
    expect(r.state.runId).toBeNull();
  });

  it('keeps the newest state frame per symbol and drops late ones', () => {
    const { state } = run([
      makeSnapshot(0),
      makeState('BTC/USDT', { ts_ms: 3000, price: 103 }),
      makeState('BTC/USDT', { ts_ms: 2000, price: 102 }),
    ]);
    expect(state.symbols['BTC/USDT'].price).toBe(103);
  });

  it('asks for resync after repeated heartbeats ahead of applied events', () => {
    const frames: WickServerFrame[] = [makeSnapshot(0)];
    for (let i = 0; i < WICK_BEHIND_HB_LIMIT; i += 1) {
      frames.push(makeHb(5));
    }
    expect(run(frames).outcomes.at(-1)).toBe('resync');
  });

  it('an in-sync heartbeat resets the behind counter', () => {
    const { state, outcomes } = run([makeSnapshot(0), makeHb(2), makeHb(2), makeEvent(1), makeEvent(2), makeHb(2)]);
    expect(outcomes.at(-1)).toBe('applied');
    expect(state.behindHbCount).toBe(0);
  });

  it('mode is confirmed only when snapshot and heartbeat agree', () => {
    const s1 = run([makeSnapshot(0, { mode: 'live' }), makeHb(0, { mode: 'live' })]).state;
    expect(isModeConfirmed(s1)).toBe(true);
    const s2 = run([makeSnapshot(0, { mode: 'live' }), makeHb(0, { mode: 'dry_run' })]).state;
    expect(isModeConfirmed(s2)).toBe(false);
    expect(isModeConfirmed(initialWickStreamState())).toBe(false);
  });

  it('parses approval events and rejects malformed ones', () => {
    const ok = parseApprovalEvent(
      makeEvent(9, {
        event_kind: 'APPROVAL',
        payload: { signal_id: 'S1', status: 'approved', channel: 'discord', expires_at_ms: 123 },
      }),
    );
    expect(ok).toMatchObject({ signalId: 'S1', status: 'approved', channel: 'discord', expiresAtMs: 123 });
    expect(parseApprovalEvent(makeEvent(10, { event_kind: 'APPROVAL', payload: { status: 'x' } }))).toBeNull();
    expect(parseApprovalEvent(makeEvent(11))).toBeNull();
  });
});
