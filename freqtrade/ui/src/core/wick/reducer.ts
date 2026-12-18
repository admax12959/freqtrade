import type {
  WickApprovalChannel,
  WickEventFrame,
  WickExecutionPolicy,
  WickHeartbeat,
  WickMode,
  WickServerFrame,
  WickSnapshotFrame,
  WickStateFrame,
} from '@/core/api/wickTypes';

export const WICK_EVENT_CAP = 500;
/** Live spike events kept apart from the shared ledger so routine events never evict them. */
export const WICK_SPIKE_CAP = 200;
/** Consecutive heartbeats announcing a head_seq beyond what we applied before we resync. */
export const WICK_BEHIND_HB_LIMIT = 3;

export interface WickStreamState {
  /** Null until the first snapshot has been applied. */
  runId: string | null;
  mode: WickMode | null;
  executionPolicy: WickExecutionPolicy | null;
  lastSeq: number;
  events: WickEventFrame[];
  /** Live wick spikes in seq order, bounded by WICK_SPIKE_CAP; identity changes only when a spike lands. */
  spikes: WickEventFrame[];
  symbols: Record<string, WickStateFrame>;
  hb: WickHeartbeat | null;
  behindHbCount: number;
}

export type WickApplyOutcome = 'applied' | 'ignored' | 'resync';

export interface WickApplyResult {
  state: WickStreamState;
  outcome: WickApplyOutcome;
}

export function initialWickStreamState(): WickStreamState {
  return {
    runId: null,
    mode: null,
    executionPolicy: null,
    lastSeq: 0,
    events: [],
    spikes: [],
    symbols: {},
    hb: null,
    behindHbCount: 0,
  };
}

function capEvents(events: WickEventFrame[]): WickEventFrame[] {
  return events.length > WICK_EVENT_CAP ? events.slice(events.length - WICK_EVENT_CAP) : events;
}

export function isSpikeEvent(e: WickEventFrame): boolean {
  return e.event_kind === 'REF_SNAPSHOT' && e.payload.kind === 'live_wick_spike';
}

function capSpikes(spikes: WickEventFrame[]): WickEventFrame[] {
  return spikes.length > WICK_SPIKE_CAP ? spikes.slice(spikes.length - WICK_SPIKE_CAP) : spikes;
}

function applySnapshot(state: WickStreamState, snap: WickSnapshotFrame): WickApplyResult {
  const symbols: Record<string, WickStateFrame> = {};
  for (const s of snap.symbols) {
    symbols[s.symbol] = s;
  }
  const sorted = [...snap.events].sort((a, b) => a.seq - b.seq);
  const events = capEvents(sorted);
  const spikes = capSpikes(sorted.filter(isSpikeEvent));
  return {
    outcome: 'applied',
    state: {
      runId: snap.run_id,
      mode: snap.mode,
      executionPolicy: snap.execution_policy ?? state.executionPolicy,
      lastSeq: snap.head_seq,
      events,
      spikes,
      symbols,
      hb: state.hb,
      behindHbCount: 0,
    },
  };
}

/**
 * Pure, idempotent frame reducer.
 * - event: seq <= lastSeq is a duplicate and ignored; seq == lastSeq+1 applies;
 *   any larger seq is a gap and demands a resync without applying.
 * - state: latest-wins per symbol by ts_ms.
 * - snapshot: replaces everything.
 * Before the first snapshot, event and state frames are ignored.
 */
export function applyWickFrame(state: WickStreamState, frame: WickServerFrame): WickApplyResult {
  switch (frame.kind) {
    case 'snapshot':
      return applySnapshot(state, frame);

    case 'event': {
      if (state.runId === null) {
        return { state, outcome: 'ignored' };
      }
      if (frame.run_id !== state.runId) {
        return { state, outcome: 'resync' };
      }
      if (frame.seq <= state.lastSeq) {
        return { state, outcome: 'ignored' };
      }
      if (frame.seq !== state.lastSeq + 1) {
        return { state, outcome: 'resync' };
      }
      return {
        outcome: 'applied',
        state: {
          ...state,
          lastSeq: frame.seq,
          events: capEvents([...state.events, frame]),
          spikes: isSpikeEvent(frame) ? capSpikes([...state.spikes, frame]) : state.spikes,
        },
      };
    }

    case 'state': {
      if (state.runId === null) {
        return { state, outcome: 'ignored' };
      }
      const prev = state.symbols[frame.symbol];
      if (prev && frame.ts_ms < prev.ts_ms) {
        return { state, outcome: 'ignored' };
      }
      return {
        outcome: 'applied',
        state: { ...state, symbols: { ...state.symbols, [frame.symbol]: frame } },
      };
    }

    case 'hb': {
      if (state.runId === null) {
        return { state, outcome: 'ignored' };
      }
      const behind = frame.head_seq > state.lastSeq ? state.behindHbCount + 1 : 0;
      const policy = frame.execution_policy ?? state.executionPolicy;
      if (behind >= WICK_BEHIND_HB_LIMIT) {
        return { state: { ...state, executionPolicy: policy, hb: frame, behindHbCount: behind }, outcome: 'resync' };
      }
      return { state: { ...state, executionPolicy: policy, hb: frame, behindHbCount: behind }, outcome: 'applied' };
    }

    default: {
      const _exhaustive: never = frame;
      void _exhaustive;
      return { state, outcome: 'ignored' };
    }
  }
}

/** Mode is trustworthy only when the last snapshot and the latest heartbeat agree. */
export function isModeConfirmed(state: WickStreamState): boolean {
  return state.mode !== null && state.hb !== null && state.hb.mode === state.mode;
}

export interface WickApprovalUpdate {
  signalId: string;
  status: string;
  channel: WickApprovalChannel | null;
  expiresAtMs: number | null;
  seq: number;
}

/** Extract the approval update carried by an APPROVAL ledger event, or null if malformed. */
export function parseApprovalEvent(frame: WickEventFrame): WickApprovalUpdate | null {
  if (frame.event_kind !== 'APPROVAL') {
    return null;
  }
  const p = frame.payload;
  if (typeof p.signal_id !== 'string' || typeof p.status !== 'string') {
    return null;
  }
  const ch = p.channel;
  const channel =
    ch === 'web' || ch === 'discord' || ch === 'telegram' || ch === 'system' ? ch : null;
  const exp = p.expires_at_ms;
  return {
    signalId: p.signal_id,
    status: p.status,
    channel,
    expiresAtMs: typeof exp === 'number' && Number.isFinite(exp) ? exp : null,
    seq: frame.seq,
  };
}
