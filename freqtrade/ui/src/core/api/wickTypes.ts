/**
 * Wire contract for /api/v1/wick/* (REST) and /api/v1/wick/ws (stream).
 * Single source of truth on the UI side. Enum string values mirror wick_catch/*.py
 * (StrategyState, StrategyEvent, WickRegime, ReasonCode) and the 8-value GateReason.
 * Numbers that are ratios are plain ratios (0.12 = 12%). Timestamps are epoch ms.
 */

export type WickMode = 'test' | 'dry_run' | 'live';
export type WickExecutionPolicy = 'approval_required' | 'observe_only';

export const WICK_ACTIVITY_LEVELS = [
  'CALM',
  'RIPPLE',
  'ISOLATED_PROBE',
  'CROSS_VENUE_SPIKE',
  'MARKET_PANIC_SPIKE',
] as const;
export type WickActivityLevel = (typeof WICK_ACTIVITY_LEVELS)[number];

export interface WickLadderRung {
  tier: number;
  alpha: number;
  depth: number;
  limit_price: number;
  distance_pct: number;
  p_lcb: number | null;
  ev_lcb_bps: number | null;
  posterior_obs: number;
}

export interface WickWarmupInfo {
  z_count: number;
  z_required: number;
  returns_count: number;
  returns_window: number;
  posterior_obs: number;
}

export interface WickRadar {
  own_price: number | null;
  own_candle_open: number | null;
  own_candle_high: number | null;
  own_candle_low: number | null;
  own_wick_dd: number;
  own_rebound_ratio: number;
  own_wick_z: number;
  ref_price: number | null;
  ref_wick_dd: number | null;
  venue_spread_bps: number | null;
  rho_venue_live: number | null;
  basket_total: number;
  basket_dropping: number;
  basket_breadth: number | null;
  activity: WickActivityLevel;
  theoretical_ladder: WickLadderRung[];
  warmup: WickWarmupInfo;
}

export const WICK_FSM_STATES = [
  'IDLE',
  'QUOTING',
  'IN_POSITION',
  'TRAILING',
  'EXITING',
  'COOLDOWN',
  'HALTED',
] as const;
export type WickFsmState = (typeof WICK_FSM_STATES)[number];

export const WICK_GATE_REASONS = [
  'ELIGIBLE',
  'COLD_START',
  'EV_LCB_NONPOSITIVE',
  'BUDGET_EXHAUSTED',
  'INPUT_STALE',
  'DRAINING',
  'HALTED',
  'BELOW_MIN_NOTIONAL',
] as const;
export type WickGateReason = (typeof WICK_GATE_REASONS)[number];

export const WICK_REGIMES = [
  'ISOLATED_WICK',
  'MARKET_PANIC_LIQUIDITY',
  'ADVERSE_TREND_REGIME',
] as const;
export type WickRegime = (typeof WICK_REGIMES)[number];

export type WickAdmission = 'OPEN' | 'DRAINING';
export type WickBootState = 'AWAITING_STARTUP_RECONCILE' | 'READY' | 'SHUTTING_DOWN';
export type WickApprovalChannel = 'web' | 'discord' | 'telegram' | 'system';

export type WickEventKind =
  | 'BAR_CLOSED'
  | 'REF_SNAPSHOT'
  | 'DECISION'
  | 'TRANSITION'
  | 'ORDER'
  | 'FILL'
  | 'LABEL'
  | 'ADMISSION'
  | 'HALT'
  | 'APPROVAL'
  | 'METRIC';

export interface WickGateCheck {
  /** Stable code, e.g. P_LCB, EV_LCB, BUDGET, INPUT_FRESH, MIN_NOTIONAL. */
  code: string;
  value: number | null;
  threshold: number | null;
  pass: boolean;
}

export interface WickQuote {
  tier: number;
  price: number;
  qty: number;
  filled_qty: number;
  /** PENDING_APPROVAL: reserved against budget but not yet on the exchange. */
  phase: 'PENDING_APPROVAL' | 'RESTING' | 'PARTIAL';
  approval_signal_id: string | null;
}

export interface WickPosition {
  qty: number;
  avg_price: number;
  hard_stop_price: number | null;
  trailing_stop_price: number | null;
  target_price: number | null;
}

export interface WickAttribution {
  status: 'NONE' | 'PENDING' | 'LABELED';
  /** Seconds until the t0+H label is computed; only while PENDING. */
  remaining_s: number | null;
  r_local: number | null;
  r_ref: number | null;
  /** Cross-venue drawdown ratio r_ref / r_local, computed by the backend. */
  rho_venue: number | null;
  breadth: number | null;
  major_z: number | null;
  regime: WickRegime | null;
  reason_code: string | null;
}

export interface WickPAdverse {
  value: number;
  exit_threshold: number;
}

/** Per-symbol coalesced, lossy, latest-wins. */
export interface WickStateFrame {
  kind: 'state';
  symbol: string;
  as_of_seq: number;
  ts_ms: number;
  /** When the engine last evaluated this symbol (not when the frame was sent). */
  decided_at_ms: number;
  fsm_state: WickFsmState;
  fsm_since_ms: number;
  fsm_reason: string | null;
  admission: WickAdmission;
  /** DRAINING if admission is DRAINING OR the pair left the config whitelist. */
  effective_admission: WickAdmission;
  price: number | null;
  sigma_mad: number | null;
  p_lcb: number | null;
  ev_lcb_bps: number | null;
  gate_reason: WickGateReason;
  gate_checks: WickGateCheck[];
  quote: WickQuote | null;
  position: WickPosition | null;
  attribution: WickAttribution;
  p_adverse: WickPAdverse | null;
  /** Tail-loss budget currently consumed by this symbol, quote currency. */
  budget_used: number;
  /** Real-time wick radar & beginner telemetry computed by the backend. */
  wick_radar?: WickRadar | null;
}

export interface WickPortfolioBudget {
  limit: number;
  pending_approval: number;
  resting: number;
  position: number;
}

export interface WickBasketCoin {
  symbol: string;
  pair: string;
  price: number;
  dd: number;
  change_1m: number;
  dropping: boolean;
}

export interface WickHeartbeat {
  kind: 'hb';
  ts_ms: number;
  head_seq: number;
  mode: WickMode;
  execution_policy?: WickExecutionPolicy;
  boot_state: WickBootState;
  halted_reason: string | null;
  feed: {
    own_age_ms: number | null;
    ref_age_ms: number | null;
    loop_lag_ms: number | null;
    /** Backend-decided staleness (single control point); the UI never applies its own threshold. */
    own_stale: boolean;
    ref_stale: boolean;
  };
  portfolio_budget: WickPortfolioBudget;
  basket_coins?: WickBasketCoin[];
}

/** Lossless, ledger-ordered. `seq` is the global ledger seq. */
export interface WickEventFrame {
  kind: 'event';
  seq: number;
  run_id: string;
  ts_ms: number;
  symbol: string | null;
  event_kind: WickEventKind;
  payload: Record<string, unknown>;
}

export interface WickSnapshotFrame {
  kind: 'snapshot';
  reset: boolean;
  run_id: string;
  mode: WickMode;
  execution_policy?: WickExecutionPolicy;
  head_seq: number;
  symbols: WickStateFrame[];
  events: WickEventFrame[];
}

export type WickServerFrame =
  | WickStateFrame
  | WickHeartbeat
  | WickEventFrame
  | WickSnapshotFrame;

export interface WickHello {
  type: 'hello';
  after_seq: number;
  run_id: string | null;
}

export interface WickVisibility {
  type: 'visibility';
  visible: boolean;
}

export type WickClientFrame = WickHello | WickVisibility;

/** Server close code instructing the client to reconnect and resync via snapshot. */
export const WICK_WS_CLOSE_RESYNC = 4001;

// --- REST ---

export interface WickSymbolRow {
  symbol: string;
  admission: WickAdmission;
  effective_admission: WickAdmission;
  fsm_state: WickFsmState;
  position_qty: number;
  open_order_count: number;
  budget_used: number;
  last_episode_ts_ms: number | null;
}

export interface WickShadowSettlerSummary {
  enabled: boolean;
  horizon_bars: number;
  graduation_stage: 'WARMING_Z' | 'COLLECTING_SHADOW_LABELS' | 'GRADUATED';
  graduated_tiers: number[];
  fills_total: number;
  active_count: number;
  settled_total: number;
  settled_rebound: number;
  settled_adverse: number;
}

export interface WickStatus {
  mode: WickMode;
  execution_policy?: WickExecutionPolicy;
  run_id: string;
  boot_state: WickBootState;
  head_seq: number;
  halted_reason: string | null;
  manual_approval_required: boolean;
  shadow_settler?: WickShadowSettlerSummary;
  symbols: WickSymbolRow[];
}

export interface WickAdmissionRequest {
  symbol: string;
  state: WickAdmission;
  /** Required in live mode: must equal `symbol`. */
  confirm_symbol?: string;
}

export interface WickAdmissionResponse {
  symbol: string;
  admission: WickAdmission;
  changed_seq: number;
  /** Open exchange orders that remain after the change; never cancelled silently. */
  open_orders: WickOpenOrderRef[];
}

export interface WickOpenOrderRef {
  order_id: string;
  symbol: string;
  side: 'buy' | 'sell';
  price: number;
  qty: number;
  tier: number | null;
}

export interface WickHaltRequest {
  /** halt = stop new quotes; resume = leave HALTED after reconciliation. */
  action: 'halt' | 'resume';
  confirm_symbol?: string;
  note?: string;
}

export interface WickHaltResponse {
  halted_reason: string | null;
  boot_state: WickBootState;
  changed_seq: number;
}

export interface WickCancelRequest {
  order_ids: string[];
  confirm_symbol?: string;
}

export interface WickCancelResponse {
  cancelled: string[];
  failed: Array<{ order_id: string; detail: string }>;
}

export type WickOutcome =
  | 'REJECTED'
  | 'UNFILLED'
  | 'EXITED_PROFIT'
  | 'EXITED_LOSS'
  | 'HALTED'
  | 'APPROVAL_REJECTED'
  | 'APPROVAL_EXPIRED'
  | 'OPEN';

export const WICK_OUTCOMES: readonly WickOutcome[] = [
  'REJECTED',
  'UNFILLED',
  'EXITED_PROFIT',
  'EXITED_LOSS',
  'HALTED',
  'APPROVAL_REJECTED',
  'APPROVAL_EXPIRED',
  'OPEN',
];

export interface WickEpisodeFilter {
  symbol?: string[];
  regime?: WickRegime[];
  outcome?: WickOutcome[];
  mode?: WickMode;
  from_ms?: number;
  to_ms?: number;
}

export interface WickEpisodeRow {
  episode_id: string;
  origin_seq: number;
  ts_ms: number;
  symbol: string;
  mode: WickMode;
  regime: WickRegime | null;
  outcome: WickOutcome;
  gate_reason: WickGateReason | null;
  p_lcb: number | null;
  ev_lcb_bps: number | null;
  rho_venue: number | null;
  result_bps: number | null;
  approval_channel: WickApprovalChannel | null;
}

export interface WickEpisodeList {
  items: WickEpisodeRow[];
  next_cursor: string | null;
  total: number;
}

export interface WickEpisodeDetail {
  row: WickEpisodeRow;
  events: WickEventFrame[];
  /** Full decision snapshot: engine inputs and outputs at the decision moment. */
  snapshot: Record<string, unknown>;
}

export interface WickEventsPage {
  events: WickEventFrame[];
  head_seq: number;
}

export interface WickReplayRequest {
  filter: WickEpisodeFilter;
}

export interface WickReplayResult {
  total: number;
  identical: number;
  diverged: number;
  first_diverged_episode_id: string | null;
}

export interface WickHistoryItem {
  id: string;
  symbol: string;
  ts_ms: number;
  open: number;
  high: number;
  low: number;
  close: number;
  drawdown: number;
  sigma_mad: number;
  z_score: number;
  rebound_in_bar: number;
  ref_drawdown: number | null;
  ref_source: string;
  rho_venue: number | null;
  basket_breadth: number;
  regime: WickRegime;
  reason_code: string;
  touched_tier1: boolean;
  tier1_price: number;
  shadow_entry_price: number;
  shadow_hard_stop_price: number;
  shadow_target_price: number;
  recovery_half_life_s: number | null;
  end_recovery_ratio: number;
  shadow_exit_reason: string;
  shadow_exit_price: number;
  shadow_exit_offset_s: number;
  shadow_exit_bar_ts_ms: number;
  shadow_pnl_bps: number;
  max_rebound_pct: number;
  max_adverse_pct: number;
  /** [ts_ms, open, high, low, close, volume] */
  candles: Array<[number, number, number, number, number, number]>;
}

export interface WickHistoryHourBucket {
  hour: number;
  ISOLATED_WICK: number;
  MARKET_PANIC_LIQUIDITY: number;
  ADVERSE_TREND_REGIME: number;
}

export interface WickHistorySummary {
  total_wicks: number;
  regime_counts: Record<WickRegime, number>;
  touched_tier1_count: number;
  shadow_win_rate: number | null;
  avg_shadow_pnl_bps: number | null;
  median_recovery_half_life_s: number | null;
  by_hour_utc: WickHistoryHourBucket[];
  by_symbol: Record<string, number>;
}

export interface WickHistoryCoverage {
  db_path: string;
  generation: number;
  total_binance_bars: number;
  total_okx_bars: number;
  min_coverage_hours: number;
  symbols: Record<
    string,
    {
      binance_bars: number;
      okx_bars: number;
      binance_hours: number;
      okx_hours: number;
      aligned_ratio: number;
    }
  >;
}

export interface WickHistoryBackfillStatus {
  state: 'idle' | 'running' | 'completed' | 'failed';
  days: number;
  symbols: string[];
  fetched_binance: number;
  fetched_okx: number;
  started_ms: number | null;
  finished_ms: number | null;
  error: string | null;
}

export interface WickHistoryResponse {
  summary: WickHistorySummary;
  items: WickHistoryItem[];
  hours?: number;
  symbols_scanned: string[];
  bars_per_symbol: Record<string, number>;
  okx_aligned: boolean;
  coverage?: WickHistoryCoverage;
  backfill?: WickHistoryBackfillStatus;
  generated_at_ms: number;
}

export interface WickLlmAnalysis {
  analysis_id: string;
  ts_ms: number;
  provider_name: string;
  base_url?: string;
  model: string;
  latency_ms?: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  scope?: 'batch' | 'single';
  wick_count?: number;
  question?: string | null;
  headline: string;
  regime_audit: string;
  risk_warnings: string[];
  parameter_suggestions: string[];
  beginner_takeaway: string;
  raw_text?: string;
}

export interface WickLlmBundleResponse {
  json_bundle: Record<string, unknown>;
  markdown_dossier: string;
}
