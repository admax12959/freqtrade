/**
 * Explicit connection state machine for the wick stream (single transition table).
 * Illegal (state, event) pairs throw IllegalWickTransition; the stream treats that as a
 * protocol fault and applies RESET, which is legal from every state.
 */
export type WickConnState =
  | 'closed'
  | 'connecting'
  | 'live'
  | 'stale'
  | 'resyncing'
  | 'degraded_rest';

export type WickConnEvent =
  | 'START'
  | 'STOP'
  | 'FRAME'
  | 'SNAPSHOT'
  | 'SILENT'
  | 'SILENT_LONG'
  | 'GAP'
  | 'CLOSE'
  | 'GIVE_UP_WS'
  | 'RESET';

export const WICK_CONN_STATES: readonly WickConnState[] = [
  'closed',
  'connecting',
  'live',
  'stale',
  'resyncing',
  'degraded_rest',
];

export const WICK_CONN_EVENTS: readonly WickConnEvent[] = [
  'START',
  'STOP',
  'FRAME',
  'SNAPSHOT',
  'SILENT',
  'SILENT_LONG',
  'GAP',
  'CLOSE',
  'GIVE_UP_WS',
  'RESET',
];

type Table = Readonly<Record<WickConnState, Readonly<Partial<Record<WickConnEvent, WickConnState>>>>>;

export const WICK_CONN_TABLE: Table = {
  closed: { START: 'connecting', RESET: 'connecting' },
  connecting: {
    FRAME: 'live',
    SNAPSHOT: 'live',
    CLOSE: 'connecting',
    GIVE_UP_WS: 'degraded_rest',
    STOP: 'closed',
    RESET: 'connecting',
  },
  live: {
    FRAME: 'live',
    SNAPSHOT: 'live',
    SILENT: 'stale',
    GAP: 'resyncing',
    CLOSE: 'connecting',
    STOP: 'closed',
    RESET: 'connecting',
  },
  stale: {
    FRAME: 'live',
    SNAPSHOT: 'live',
    SILENT_LONG: 'degraded_rest',
    GAP: 'resyncing',
    CLOSE: 'connecting',
    STOP: 'closed',
    RESET: 'connecting',
  },
  resyncing: {
    SNAPSHOT: 'live',
    FRAME: 'resyncing',
    SILENT: 'stale',
    CLOSE: 'connecting',
    STOP: 'closed',
    RESET: 'connecting',
  },
  degraded_rest: {
    FRAME: 'live',
    SNAPSHOT: 'live',
    CLOSE: 'degraded_rest',
    GIVE_UP_WS: 'degraded_rest',
    STOP: 'closed',
    RESET: 'connecting',
  },
};

export class IllegalWickTransition extends Error {
  readonly from: WickConnState;
  readonly event: WickConnEvent;

  constructor(from: WickConnState, event: WickConnEvent) {
    super(`Illegal wick connection transition: ${from} --${event}-->`);
    this.name = 'IllegalWickTransition';
    this.from = from;
    this.event = event;
  }
}

export function transitionWickConn(from: WickConnState, event: WickConnEvent): WickConnState {
  const next = WICK_CONN_TABLE[from][event];
  if (next === undefined) {
    throw new IllegalWickTransition(from, event);
  }
  return next;
}

export function canTransitionWickConn(from: WickConnState, event: WickConnEvent): boolean {
  return WICK_CONN_TABLE[from][event] !== undefined;
}
