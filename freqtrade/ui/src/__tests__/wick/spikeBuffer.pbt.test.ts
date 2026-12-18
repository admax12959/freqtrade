import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import type { WickEventFrame, WickServerFrame } from '@/core/api/wickTypes';
import {
  applyWickFrame,
  initialWickStreamState,
  isSpikeEvent,
  WICK_EVENT_CAP,
  WICK_SPIKE_CAP,
} from '@/core/wick/reducer';
import { makeEvent, makeSnapshot } from './fixtures';

/**
 * Regression family: live spikes used to share the 500-event ledger, so a burst of
 * routine events (transitions, approvals, non-spike ref snapshots) evicted them and
 * the spike tape went blank. Spikes now live in their own bounded buffer.
 */

type Kind = 'spike' | 'transition' | 'ref_other' | 'approval';

function eventOf(seq: number, kind: Kind): WickEventFrame {
  switch (kind) {
    case 'spike':
      return makeEvent(seq, {
        event_kind: 'REF_SNAPSHOT',
        payload: { kind: 'live_wick_spike', own_wick_dd: 0.01 },
      });
    case 'ref_other':
      return makeEvent(seq, { event_kind: 'REF_SNAPSHOT', payload: { kind: 'periodic' } });
    case 'approval':
      return makeEvent(seq, { event_kind: 'APPROVAL', payload: {} });
    default:
      return makeEvent(seq, { event_kind: 'TRANSITION', payload: { event: 'QUOTE' } });
  }
}

const kindArb = fc.constantFrom<Kind>('spike', 'transition', 'ref_other', 'approval');

describe('wick spike buffer properties', () => {
  it('keeps exactly the newest min(N, cap) spikes in seq order, whatever the noise', () => {
    fc.assert(
      fc.property(
        fc.array(fc.constantFrom<Kind>('spike'), { minLength: 1, maxLength: 260 }),
        fc.array(kindArb, { maxLength: 2000 }),
        fc.integer({ min: 0, max: 2 ** 31 - 1 }),
        (spikeKinds, noise, seed) => {
          // Deterministic interleave of spikes into the noise stream.
          const kinds: Kind[] = [...noise];
          let r = seed;
          for (const k of spikeKinds) {
            r = (r * 1103515245 + 12345) % 2 ** 31;
            kinds.splice(r % (kinds.length + 1), 0, k);
          }
          let state = applyWickFrame(initialWickStreamState(), makeSnapshot(0)).state;
          kinds.forEach((k, i) => {
            state = applyWickFrame(state, eventOf(i + 1, k) as WickServerFrame).state;
          });

          const expected = kinds
            .map((k, i) => ({ k, seq: i + 1 }))
            .filter((x) => x.k === 'spike')
            .map((x) => x.seq)
            .slice(-WICK_SPIKE_CAP);
          expect(state.spikes.map((e) => e.seq)).toEqual(expected);
          expect(state.spikes.every(isSpikeEvent)).toBe(true);
          expect(state.events.length).toBeLessThanOrEqual(WICK_EVENT_CAP);
        },
      ),
      { numRuns: 60 },
    );
  });

  it('a non-spike event never changes the spike buffer identity', () => {
    fc.assert(
      fc.property(fc.array(kindArb, { minLength: 1, maxLength: 300 }), (kinds) => {
        let state = applyWickFrame(initialWickStreamState(), makeSnapshot(0)).state;
        kinds.forEach((k, i) => {
          const before = state.spikes;
          state = applyWickFrame(state, eventOf(i + 1, k) as WickServerFrame).state;
          if (k !== 'spike') {
            expect(state.spikes).toBe(before);
          }
        });
      }),
    );
  });

  it('a snapshot seeds spikes from its own events only, sorted by seq', () => {
    fc.assert(
      fc.property(fc.array(kindArb, { maxLength: 400 }), (kinds) => {
        const events = kinds.map((k, i) => eventOf(i + 1, k)).reverse();
        const state = applyWickFrame(
          initialWickStreamState(),
          makeSnapshot(kinds.length, { events }),
        ).state;
        const expected = kinds
          .map((k, i) => ({ k, seq: i + 1 }))
          .filter((x) => x.k === 'spike')
          .map((x) => x.seq)
          .slice(-WICK_SPIKE_CAP);
        expect(state.spikes.map((e) => e.seq)).toEqual(expected);
      }),
    );
  });
});
