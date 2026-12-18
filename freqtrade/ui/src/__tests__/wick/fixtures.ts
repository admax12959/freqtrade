import type {
  WickEventFrame,
  WickHeartbeat,
  WickSnapshotFrame,
  WickStateFrame,
} from '@/core/api/wickTypes';

export function makeState(symbol: string, overrides: Partial<WickStateFrame> = {}): WickStateFrame {
  return {
    kind: 'state',
    symbol,
    as_of_seq: 0,
    ts_ms: 1_000,
    decided_at_ms: 1_000,
    fsm_state: 'IDLE',
    fsm_since_ms: 0,
    fsm_reason: null,
    admission: 'OPEN',
    effective_admission: 'OPEN',
    price: 100,
    sigma_mad: 0.002,
    p_lcb: 0.31,
    ev_lcb_bps: -0.8,
    gate_reason: 'EV_LCB_NONPOSITIVE',
    gate_checks: [
      { code: 'P_LCB', value: 0.31, threshold: 0.4, pass: false },
      { code: 'EV_LCB', value: -0.8, threshold: 0, pass: false },
    ],
    quote: null,
    position: null,
    attribution: {
      status: 'NONE',
      remaining_s: null,
      r_local: null,
      r_ref: null,
      rho_venue: null,
      breadth: null,
      major_z: null,
      regime: null,
      reason_code: null,
    },
    p_adverse: null,
    budget_used: 0,
    ...overrides,
  };
}

export function makeEvent(seq: number, overrides: Partial<WickEventFrame> = {}): WickEventFrame {
  return {
    kind: 'event',
    seq,
    run_id: 'run-1',
    ts_ms: 1_000 + seq,
    symbol: 'BTC/USDT',
    event_kind: 'TRANSITION',
    payload: {},
    ...overrides,
  };
}

export function makeSnapshot(
  headSeq: number,
  overrides: Partial<WickSnapshotFrame> = {},
): WickSnapshotFrame {
  return {
    kind: 'snapshot',
    reset: true,
    run_id: 'run-1',
    mode: 'dry_run',
    head_seq: headSeq,
    symbols: [makeState('BTC/USDT'), makeState('ETH/USDT'), makeState('BNB/USDT')],
    events: [],
    ...overrides,
  };
}

export function makeHb(headSeq: number, overrides: Partial<WickHeartbeat> = {}): WickHeartbeat {
  return {
    kind: 'hb',
    ts_ms: 5_000,
    head_seq: headSeq,
    mode: 'dry_run',
    boot_state: 'READY',
    halted_reason: null,
    feed: { own_age_ms: 120, ref_age_ms: 300, loop_lag_ms: 40, own_stale: false, ref_stale: false },
    portfolio_budget: { limit: 1000, pending_approval: 0, resting: 0, position: 0 },
    ...overrides,
  };
}
