import * as fc from 'fast-check';
import { describe, expect, it } from 'vitest';
import {
  IllegalWickTransition,
  WICK_CONN_EVENTS,
  WICK_CONN_STATES,
  canTransitionWickConn,
  transitionWickConn,
  type WickConnState,
} from '@/core/wick/connection';

describe('wick connection machine', () => {
  it('every table target is a known state', () => {
    for (const s of WICK_CONN_STATES) {
      for (const e of WICK_CONN_EVENTS) {
        if (canTransitionWickConn(s, e)) {
          expect(WICK_CONN_STATES).toContain(transitionWickConn(s, e));
        }
      }
    }
  });

  it('RESET is legal from every state and always lands in connecting', () => {
    for (const s of WICK_CONN_STATES) {
      expect(transitionWickConn(s, 'RESET')).toBe('connecting');
    }
  });

  it('STOP is legal from every state except closed and always lands in closed', () => {
    for (const s of WICK_CONN_STATES) {
      if (s === 'closed') {
        expect(() => transitionWickConn(s, 'STOP')).toThrow(IllegalWickTransition);
      } else {
        expect(transitionWickConn(s, 'STOP')).toBe('closed');
      }
    }
  });

  it('only a snapshot leaves resyncing for live', () => {
    expect(transitionWickConn('resyncing', 'FRAME')).toBe('resyncing');
    expect(transitionWickConn('resyncing', 'SNAPSHOT')).toBe('live');
  });

  it('any event sequence either transitions legally or throws IllegalWickTransition', () => {
    fc.assert(
      fc.property(fc.array(fc.constantFrom(...WICK_CONN_EVENTS), { maxLength: 200 }), (events) => {
        let state: WickConnState = 'closed';
        for (const e of events) {
          try {
            state = transitionWickConn(state, e);
          } catch (err) {
            expect(err).toBeInstanceOf(IllegalWickTransition);
            state = transitionWickConn(state, 'RESET');
          }
          expect(WICK_CONN_STATES).toContain(state);
        }
      }),
    );
  });
});
