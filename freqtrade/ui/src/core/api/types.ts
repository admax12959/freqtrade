// Complete typed contracts for Freqtrade REST API (/api/v1/* + root /ui_version),
// WebSocket (/api/v1/message/ws), and Native LLM Console (/api/v1/llm/*).

export type BotAuthMode = 'jwt' | 'basic';
export type BotRunMode = 'live' | 'dry_run' | 'webserver' | 'backtest' | 'unknown';
export type BotWsStatus =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'degraded_rest'
  | 'disabled';

export interface BotProfile {
  id: string;
  name: string;
  /** Origin or base URL without trailing slash, e.g. "" (same-origin) or "http://127.0.0.1:8080" */
  baseUrl: string;
  authMode: BotAuthMode;
  username: string;
  /** Stored only for HTTP Basic fallback or during login; empty for JWT-only sessions. */
  basicPassword?: string;
  accessToken?: string;
  refreshToken?: string;
  /** Optional dedicated Freqtrade ws_token configured in api_server.ws_token */
  wsToken?: string;
  autoConnectWs: boolean;
}

// --- Auth & System ---

export interface PingResponse {
  status: string;
}

export interface UIVersionResponse {
  version: string;
}

export interface AccessTokenResponse {
  access_token: string;
}

export interface AccessAndRefreshTokenResponse extends AccessTokenResponse {
  refresh_token: string;
}

export interface VersionResponse {
  version: string;
}

export interface StatusMsg {
  status: string;
}

export interface ResultMsg {
  result: string;
}

export interface BgJobStarted {
  status: string;
  job_id: string;
}

export interface ProgressTask {
  progress: number;
  total: number;
  description: string;
}

export interface BackgroundTaskStatus {
  job_id: string;
  job_category: string;
  status: string;
  running: boolean;
  progress: number | null;
  progress_tasks: Record<string, ProgressTask> | null;
  error: string | null;
}

export interface UnfilledTimeout {
  entry?: number | null;
  exit?: number | null;
  unit?: string | null;
  exit_timeout_count?: number | null;
}

export interface OrderTypes {
  entry: string;
  exit: string;
  emergency_exit?: string | null;
  force_exit?: string | null;
  force_entry?: string | null;
  stoploss: string;
  stoploss_on_exchange: boolean;
  stoploss_on_exchange_interval?: number | null;
}

export interface ShowConfig {
  version: string;
  strategy_version?: string | null;
  api_version: number;
  dry_run: boolean;
  trading_mode: string;
  margin_mode: string;
  short_allowed: boolean;
  stake_currency: string;
  proxy_coin?: string | null;
  stake_amount: string | number;
  available_capital?: number | null;
  stake_currency_decimals: number;
  max_open_trades: number;
  minimal_roi: Record<string, unknown>;
  stoploss?: number | null;
  stoploss_on_exchange: boolean;
  trailing_stop?: boolean | null;
  trailing_stop_positive?: number | null;
  trailing_stop_positive_offset?: number | null;
  trailing_only_offset_is_reached?: boolean | null;
  unfilledtimeout?: UnfilledTimeout | null;
  order_types?: OrderTypes | null;
  use_custom_stoploss?: boolean | null;
  timeframe?: string | null;
  timeframe_ms: number;
  timeframe_min: number;
  exchange: string;
  demo_trading: boolean;
  strategy?: string | null;
  force_entry_enable: boolean;
  exit_pricing: Record<string, unknown>;
  entry_pricing: Record<string, unknown>;
  bot_name: string;
  state: string;
  runmode: string;
  position_adjustment_enable: boolean;
  max_entry_position_adjustment: number;
}

export interface LogsResponse {
  log_count: number;
  /** Each entry: [datetime_str, timestamp, logger_name, level, message] */
  logs: [string, number, string, string, string][];
}

export interface CpuInfo {
  cpu: number;
  pct: number;
}

export interface SysInfo {
  cpu_pct?: number[];
  cpu_load: CpuInfo[];
  cpu_load_avg: Record<string, number>;
  cpu_count: number;
  cpu_avg: number;
  ram_pct: number;
}

export interface HealthResponse {
  last_process?: string | null;
  last_process_ts?: number | null;
  bot_start?: string | null;
  bot_start_ts?: number | null;
  bot_startup?: string | null;
  bot_startup_ts?: number | null;
}

// --- Portfolio, Profit, Trades ---

export interface BalanceItem {
  currency: string;
  free: number;
  balance: number;
  used: number;
  bot_owned?: number | null;
  est_stake: number;
  est_stake_bot?: number | null;
  stake: string;
  side: string;
  is_position: boolean;
  position: number;
  is_bot_managed: boolean;
}

export interface BalancesResponse {
  currencies: BalanceItem[];
  total: number;
  total_bot: number;
  symbol: string;
  value: number;
  value_bot: number;
  stake: string;
  note: string;
  starting_capital: number;
  starting_capital_ratio: number;
  starting_capital_pct: number;
  starting_capital_fiat: number;
  starting_capital_fiat_ratio: number;
  starting_capital_fiat_pct: number;
}

export interface WalletHistoryResponse {
  columns: string[];
  length: number;
  data: unknown[][];
  capture_start_ts?: number | null;
}

export interface CountResponse {
  current: number;
  max: number;
  total_stake: number;
}

export interface ProfitSummary {
  profit_closed_coin: number;
  profit_closed_percent_mean: number;
  profit_closed_ratio_mean: number;
  profit_closed_percent_sum: number;
  profit_closed_ratio_sum: number;
  profit_closed_percent: number;
  profit_closed_ratio: number;
  profit_closed_fiat: number;
  profit_all_coin: number;
  profit_all_percent_mean: number;
  profit_all_ratio_mean: number;
  profit_all_percent_sum: number;
  profit_all_ratio_sum: number;
  profit_all_percent: number;
  profit_all_ratio: number;
  profit_all_fiat: number;
  trade_count: number;
  closed_trade_count: number;
  first_trade_date: string;
  first_trade_humanized: string;
  first_trade_timestamp: number;
  latest_trade_date: string;
  latest_trade_humanized: string;
  latest_trade_timestamp: number;
  avg_duration: string;
  best_pair: string;
  best_rate: number;
  best_pair_profit_ratio: number;
  best_pair_profit_abs: number;
  winning_trades: number;
  losing_trades: number;
  profit_factor: number;
  winrate: number;
  expectancy: number;
  expectancy_ratio: number;
  sharpe: number;
  sortino: number;
  sqn: number;
  calmar: number;
  cagr: number;
  max_drawdown: number;
  max_drawdown_abs: number;
  max_drawdown_start: string;
  max_drawdown_start_timestamp: number;
  max_drawdown_end: string;
  max_drawdown_end_timestamp: number;
  current_drawdown: number;
  current_drawdown_abs: number;
  current_drawdown_high: number;
  current_drawdown_start: string;
  current_drawdown_start_timestamp: number;
  trading_volume?: number | null;
  bot_start_timestamp: number;
  bot_start_date: string;
}

export interface ProfitAllResponse {
  all: ProfitSummary;
  long?: ProfitSummary | null;
  short?: ProfitSummary | null;
}

export interface PeriodProfitRecord {
  date: string;
  abs_profit: number;
  rel_profit: number;
  starting_balance: number;
  fiat_value: number;
  trade_count: number;
}

export interface DailyWeeklyMonthlyResponse {
  data: PeriodProfitRecord[];
  fiat_display_currency: string;
  stake_currency: string;
}

export interface PerformanceEntry {
  pair: string;
  profit: number;
  profit_ratio: number;
  profit_pct: number;
  profit_abs: number;
  count: number;
}

export interface TagStatEntry {
  profit_ratio: number;
  profit_pct: number;
  profit_abs: number;
  count: number;
}

export interface EntryTagStat extends TagStatEntry {
  enter_tag: string;
}

export interface ExitReasonStat extends TagStatEntry {
  exit_reason: string;
}

export interface MixTagStat extends TagStatEntry {
  mix_tag: string;
}

export interface StatsResponse {
  exit_reasons: Record<string, { wins: number; losses: number; draws: number }>;
  durations: Record<string, number | null>;
}

export interface OrderSchema {
  pair: string;
  order_id: string;
  status: string;
  remaining?: number | null;
  amount: number;
  safe_price: number;
  cost: number;
  filled?: number | null;
  ft_order_side: string;
  order_type: string;
  is_open: boolean;
  order_timestamp?: number | null;
  order_filled_timestamp?: number | null;
  ft_fee_base?: number | null;
  ft_order_tag?: string | null;
}

export interface TradeSchema {
  trade_id: number;
  pair: string;
  base_currency: string;
  quote_currency: string;
  is_open: boolean;
  is_short: boolean;
  exchange: string;
  amount: number;
  amount_requested: number;
  stake_amount: number;
  max_stake_amount?: number | null;
  strategy: string;
  enter_tag?: string | null;
  timeframe: number;
  fee_open?: number | null;
  fee_open_cost?: number | null;
  fee_open_currency?: string | null;
  fee_close?: number | null;
  fee_close_cost?: number | null;
  fee_close_currency?: string | null;
  open_date: string;
  open_timestamp: number;
  open_fill_date?: string | null;
  open_fill_timestamp?: number | null;
  open_rate: number;
  open_rate_requested?: number | null;
  open_trade_value: number;
  close_date?: string | null;
  close_timestamp?: number | null;
  close_rate?: number | null;
  close_rate_requested?: number | null;
  close_profit?: number | null;
  close_profit_pct?: number | null;
  close_profit_abs?: number | null;
  profit_ratio?: number | null;
  profit_pct?: number | null;
  profit_abs?: number | null;
  profit_fiat?: number | null;
  realized_profit: number;
  realized_profit_ratio?: number | null;
  exit_reason?: string | null;
  exit_order_status?: string | null;
  stop_loss_abs?: number | null;
  stop_loss_ratio?: number | null;
  stop_loss_pct?: number | null;
  stoploss_last_update?: string | null;
  stoploss_last_update_timestamp?: number | null;
  initial_stop_loss_abs?: number | null;
  initial_stop_loss_ratio?: number | null;
  initial_stop_loss_pct?: number | null;
  min_rate?: number | null;
  max_rate?: number | null;
  nr_of_successful_entries: number;
  nr_of_successful_exits: number;
  has_open_orders: boolean;
  orders: OrderSchema[];
  leverage?: number | null;
  interest_rate?: number | null;
  liquidation_price?: number | null;
  funding_fees?: number | null;
  trading_mode?: string | null;
  amount_precision?: number | null;
  price_precision?: number | null;
  precision_mode?: number | null;
  // Present on OpenTradeSchema
  stoploss_current_dist?: number | null;
  stoploss_current_dist_pct?: number | null;
  stoploss_current_dist_ratio?: number | null;
  stoploss_entry_dist?: number | null;
  stoploss_entry_dist_ratio?: number | null;
  current_rate?: number;
  total_profit_abs?: number;
  total_profit_fiat?: number | null;
  total_profit_ratio?: number | null;
}

export interface TradeListResponse {
  trades: TradeSchema[];
  trades_count: number;
  offset: number;
  total_trades: number;
}

export interface DeleteTradeResponse {
  cancel_order_count: number;
  result: string;
  result_msg: string;
  trade_id: number;
}

export interface CustomDataEntry {
  key: string;
  type: string;
  value: unknown;
  created_at: string;
  updated_at?: string | null;
}

export interface TradeCustomData {
  trade_id: number;
  custom_data: CustomDataEntry[];
}

export interface ForceEnterPayload {
  pair: string;
  side?: 'long' | 'short';
  price?: number | null;
  ordertype?: 'limit' | 'market' | null;
  stakeamount?: number | null;
  entry_tag?: string | null;
  leverage?: number | null;
}

export interface ForceExitPayload {
  tradeid: string | number;
  ordertype?: 'limit' | 'market' | null;
  amount?: number | null;
  price?: number | null;
}

export interface LockModel {
  id: number;
  active: boolean;
  lock_end_time: string;
  lock_end_timestamp: number;
  lock_time: string;
  lock_timestamp: number;
  pair: string;
  side: string;
  reason?: string | null;
}

export interface LocksResponse {
  lock_count: number;
  locks: LockModel[];
}

export interface CreateLockPayload {
  pair: string;
  side?: string;
  until: string;
  reason?: string | null;
}

export interface WhitelistResponse {
  whitelist: string[];
  length: number;
  method: string[];
}

export interface BlacklistResponse {
  blacklist: string[];
  blacklist_expanded: string[];
  errors: Record<string, unknown>;
  length: number;
  method: string[];
}

// --- OHLCV, Plot Config, Annotations ---

export interface IndicatorPlotConfig {
  color?: string;
  type?: 'line' | 'bar' | 'scatter';
  fill_to?: string;
  fill_label?: string;
  fill_color?: string;
  plotly?: Record<string, unknown>;
}

export interface PlotConfig {
  main_plot: Record<string, IndicatorPlotConfig>;
  subplots: Record<string, Record<string, IndicatorPlotConfig>>;
}

export interface ChartAnnotation {
  type: 'area' | 'line' | 'point';
  start?: string | number;
  end?: string | number;
  x?: string | number;
  y?: number;
  y_start?: number;
  y_end?: number;
  width?: number;
  line_style?: 'solid' | 'dashed' | 'dotted';
  size?: number;
  shape?: 'circle' | 'rect' | 'roundRect' | 'triangle' | 'pin' | 'arrow' | 'none';
  rotate?: number;
  label?: string;
  color?: string;
  z_level?: number;
}

export interface PairHistory {
  strategy: string;
  pair: string;
  timeframe: string;
  timeframe_ms: number;
  columns: string[];
  all_columns?: string[];
  data: unknown[][];
  annotations?: ChartAnnotation[] | null;
  length: number;
  buy_signals?: number;
  sell_signals?: number;
  enter_long_signals?: number;
  exit_long_signals?: number;
  enter_short_signals?: number;
  exit_short_signals?: number;
  last_analyzed?: string;
  last_analyzed_ts?: number;
  data_start_ts?: number;
  data_start?: string;
  data_stop?: string;
  data_stop_ts?: number;
}

export interface PairCandlesRequest {
  pair: string;
  timeframe: string;
  limit?: number;
  columns?: string[];
}

export interface PairHistoryRequest extends PairCandlesRequest {
  timerange: string;
  strategy?: string;
  freqaimodel?: string;
  live_mode?: boolean;
  strategy_params?: StrategyParameterInput[];
  trading_mode?: string;
  margin_mode?: string;
  exchange?: string;
}

// --- Webserver / Backtest / Analysis / Pairlist / Download ---

export type StrategyParameterInput =
  | { name: string; space: string; param_type: 'IntParameter'; value: number }
  | { name: string; space: string; param_type: 'RealParameter'; value: number }
  | { name: string; space: string; param_type: 'DecimalParameter'; value: number }
  | { name: string; space: string; param_type: 'BooleanParameter'; value: boolean }
  | { name: string; space: string; param_type: 'CategoricalParameter'; value: unknown };

export type StrategyParameter =
  | {
      name: string;
      space: string;
      param_type: 'IntParameter';
      value: number;
      low: number;
      high: number;
      load: boolean;
      optimize: boolean;
    }
  | {
      name: string;
      space: string;
      param_type: 'RealParameter';
      value: number;
      low: number;
      high: number;
      load: boolean;
      optimize: boolean;
    }
  | {
      name: string;
      space: string;
      param_type: 'DecimalParameter';
      value: number;
      low: number;
      high: number;
      decimals: number;
      load: boolean;
      optimize: boolean;
    }
  | {
      name: string;
      space: string;
      param_type: 'BooleanParameter';
      value: boolean | null;
      opt_range: boolean[];
      load: boolean;
      optimize: boolean;
    }
  | {
      name: string;
      space: string;
      param_type: 'CategoricalParameter';
      value: unknown;
      opt_range: unknown[];
      load: boolean;
      optimize: boolean;
    };

export interface StrategyDetailResponse {
  strategy: string;
  timeframe: string | null;
  params: StrategyParameter[];
  code: string;
}

export interface AvailablePairsResponse {
  length: number;
  pairs: string[];
  pair_interval: [string, string, string?][];
}

export interface MarketModel {
  symbol: string;
  base: string;
  quote: string;
  spot: boolean;
  swap: boolean;
  active: boolean;
}

export interface MarketResponse {
  markets: Record<string, MarketModel>;
  exchange_id: string;
}

export interface ExchangeInfo {
  name: string;
  classname?: string;
  valid?: boolean;
  supported?: boolean;
  comment?: string;
  trade_modes?: Array<{ trading_mode: string; margin_mode: string }>;
}

export interface BacktestRequest {
  strategy: string;
  timeframe?: string | null;
  timeframe_detail?: string | null;
  timerange?: string | null;
  max_open_trades?: number | null;
  stake_amount?: string | number | null;
  enable_protections: boolean;
  dry_run_wallet?: number | null;
  backtest_cache?: string | null;
  freqaimodel?: string | null;
  freqai?: { identifier: string } | null;
  strategy_params?: StrategyParameterInput[] | null;
}

export interface BacktestResponse {
  status: string;
  running: boolean;
  status_msg: string;
  step: string;
  progress: number;
  trade_count?: number | null;
  backtest_result?: Record<string, unknown> | null;
}

export interface BacktestHistoryEntry {
  filename: string;
  strategy: string;
  run_id: string;
  backtest_start_time: number;
  notes?: string | null;
  backtest_start_ts?: number | null;
  backtest_end_ts?: number | null;
  timeframe?: string | null;
  timeframe_detail?: string | null;
}

export interface BacktestMarketChange {
  columns: string[];
  length: number;
  data: unknown[][];
}

export interface LookaheadAnalysisRequest {
  strategy: string;
  timeframe?: string | null;
  timerange?: string | null;
  minimum_trade_amount?: number;
  targeted_trade_amount?: number;
  lookahead_allow_limit_orders?: boolean;
}

export interface LookaheadAnalysisResultEntry {
  strategy: string;
  has_bias: boolean;
  total_signals: number;
  biased_entry_signals: number;
  biased_exit_signals: number;
  biased_indicators: string[];
}

export interface LookaheadAnalysisResponse {
  status: string;
  running: boolean;
  status_msg: string;
  result?: LookaheadAnalysisResultEntry | null;
}

export interface RecursiveAnalysisRequest {
  strategy: string;
  timeframe?: string | null;
  timerange?: string | null;
  startup_candle?: number[] | null;
}

export interface RecursiveAnalysisResultEntry {
  strategy: string;
  startup_candles: number[];
  strategy_scc?: number | null;
  results: Record<string, Record<string, number>>;
}

export interface RecursiveAnalysisResponse {
  status: string;
  running: boolean;
  status_msg: string;
  result?: RecursiveAnalysisResultEntry | null;
}

export interface PairlistSpec {
  name: string;
  description: string;
  is_pairlist_generator: boolean;
  params: Record<string, unknown>;
}

export interface PairlistsEvaluatePayload {
  pairlists: Record<string, unknown>[];
  blacklist: string[];
  stake_currency: string;
  exchange?: string;
  trading_mode?: string;
  margin_mode?: string;
}

export interface WhitelistEvaluateResponse {
  error?: string | null;
  status: string;
  result?: WhitelistResponse | null;
}

export interface DownloadDataPayload {
  pairs: string[];
  timeframes?: string[];
  days?: number;
  timerange?: string;
  erase?: boolean;
  download_trades?: boolean;
  candle_types?: string[];
  prepend_data?: boolean;
  exchange?: string;
  trading_mode?: string;
  margin_mode?: string;
}

// --- Native LLM Platform (/api/v1/llm/*) ---

export type ResponseFormatMode = 'json_schema' | 'json_object' | 'none';
export type RoleSlot = 'fast' | 'reasoning' | 'eval';
export type CircuitState = 'CLOSED' | 'OPEN' | 'HALF_OPEN';

export type LLMRole = 'reviewer' | 'critic';
export type AgentMode = 'single' | 'multi';
export type HeterogeneityStatus =
  | 'heterogeneous'
  | 'same_model_diff_prompt'
  | 'single'
  | 'blocked';
export type TriggerSource =
  | 'llm_council'
  | 'llm_single'
  | 'strategy_ta'
  | 'exchange_stoploss'
  | 'human_force'
  | 'human_approval';
export type AttributionEventType =
  | 'entry'
  | 'pos_adjust'
  | 'partial_exit'
  | 'exit'
  | 'stoploss'
  | 'force_exit';
export type HumanDecision =
  | 'none'
  | 'pending'
  | 'approved'
  | 'rejected'
  | 'expired'
  | 'voided_by_halt';
export type ExecutionStatus = 'completed' | 'cancelled_early';
export type ForwardStatus = 'pending' | 'materialized' | 'unavailable';
export type CertificateSourceEnv = 'live' | 'dry_run' | 'cold_start_override' | 'legacy_migrated';
export type CertificateStatus =
  | 'passed'
  | 'failed'
  | 'missing'
  | 'legacy_migrated'
  | 'cold_start_override';
export type SnapshotSource = 'live' | 'dry_run';
export type ColdStartAction = 'import_dryrun' | 'override';
export type PreflightInvariantKey = 'reviewer' | 'critic' | 'distinct' | 'risk';
export type PreflightInvariantStatus = 'ok' | 'warn' | 'error' | 'na';

export interface CriticDecisionPayload {
  veto: boolean;
  confidence: number;
  risk_multiplier: number;
  reason_code: string;
  thesis_falsifiers: string[];
}

export interface CouncilDecision {
  run_id: string;
  agent_mode: AgentMode;
  binding_epoch: number;
  machine_verdict: 'hold' | 'long' | 'short' | 'exit' | string;
  final_confidence: number;
  final_risk_scale: number;
  reason_code: string;
  reviewer_trace_id: string | null;
  critic_trace_id: string | null;
  ref_price: number | null;
}

export interface GateCheckOut {
  code: string;
  actual: unknown;
  threshold: unknown;
  verdict: 'PASS' | 'FAIL';
}

export interface StructuredApiErrorPayload {
  code?: string;
  message?: string;
  gates?: GateCheckOut[];
  [key: string]: unknown;
}

export interface PreflightInvariantOut {
  key: PreflightInvariantKey;
  status: PreflightInvariantStatus;
  code: string;
  detail: string;
  link_path: string;
}

export interface PromptTemplateOut {
  template_id: string;
  role: LLMRole;
  profile: string;
  version: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
  output_schema_version: string;
  prompt_hash: string;
}

export interface RuntimeConfigUpdate {
  agent_mode: AgentMode;
}

export interface ColdStartStatusOut {
  live_scored_samples: number;
  path_a_dryrun_available: boolean;
  path_a_dryrun_samples: number;
  path_a_has_matching_cert: boolean;
  path_b_eligible: boolean;
  path_b_used: boolean;
}

export interface EvalCertificateOut {
  cert_id: number;
  activation_key: string;
  quant_strategy: string;
  timeframe: string;
  role: LLMRole;
  prompt_version_id: string;
  prompt_hash: string;
  resolved_model_id: string;
  provider_endpoint_scope: string;
  source_env: CertificateSourceEnv | string;
  eval_run_id: string | null;
  passed: boolean;
  audit_reason: string;
  metrics: Record<string, unknown>;
  created_at: string;
}

export interface StrategyBindingOut {
  quant_strategy: string;
  role: LLMRole;
  prompt_version_id: string;
  provider_id: string;
  enabled: boolean;
  updated_at: string;
  activation_key: string;
  certificate_status: CertificateStatus | string;
  latest_certificate: EvalCertificateOut | null;
  cold_start_status: ColdStartStatusOut | null;
}

export interface StrategyBindingListOut {
  quant_strategy: string | null;
  agent_mode: AgentMode;
  binding_epoch: number;
  heterogeneity_status: HeterogeneityStatus;
  bindings: StrategyBindingOut[];
  cold_start_status?: ColdStartStatusOut | null;
}

export interface StrategyBindingUpdate {
  prompt_version_id: string;
  provider_id: string;
  enabled?: boolean;
  cold_start_action?: ColdStartAction | null;
  audit_reason?: string;
}

export interface HaltStateOut {
  is_halted: boolean;
  halt_code: string;
  actual_value: number | null;
  threshold_value: number | null;
  trigger_detail: Record<string, unknown>;
  halted_at: string | null;
  active_epoch_id: number | null;
  current_baseline_capital: number | null;
  snapshot_is_degraded: boolean;
}

export interface RiskEpochOut {
  epoch_id: number;
  baseline_total_pnl_abs: number;
  peak_pnl_abs: number;
  baseline_capital: number;
  created_at: string;
  boundary_closed_trade_ids?: number[];
  audit_reason: string;
}

export interface HaltResumeRequest {
  audit_reason: string;
  confirmed_capital: number;
}

export interface HaltResumeResponse {
  risk_epoch?: RiskEpochOut;
  epoch_id?: number;
  halt_state?: HaltStateOut;
  status?: LLMStatusOut;
}

export interface OrderAttributionOut {
  id: number;
  trade_id: number;
  order_id: string;
  event_type: AttributionEventType | string;
  trigger_source: TriggerSource | string;
  run_id: string | null;
  trace_id: string | null;
  quant_enter_tag: string;
  exit_reason: string;
  ts_utc: string;
}

export interface DecisionRunVoteSummary {
  run_id: string;
  ts_utc: string;
  quant_strategy: string;
  pair: string;
  timeframe: string;
  agent_mode: AgentMode | string;
  binding_epoch: number;
  candidate_side: string;
  ref_price: number | null;
  machine_verdict: string;
  final_confidence: number;
  final_risk_scale: number;
  reason_code: string;
  reviewer_trace_id: string | null;
  critic_trace_id: string | null;
  human_decision: HumanDecision | string;
}

export interface TradeAttributionOut {
  trade_id: number;
  events: OrderAttributionOut[];
  runs: DecisionRunVoteSummary[];
}

export interface MachineLedgerRow {
  group_key: string;
  quant_strategy: string;
  role: LLMRole | string;
  prompt_version_id: string;
  provider_model_snapshot: string;
  n_signals: number;
  action_rate: number | null;
  veto_rate: number | null;
  avg_fwd_ret_4_bps: number | null;
  filter_alpha_bps: number | null;
  missing_fwd_n: number;
  degraded_n?: number;
  coverage_pct: number | null;
}

export interface LiveLedgerRow {
  group_key: string;
  quant_strategy: string;
  prompt_version_id: string;
  n_trades: number;
  win_rate: number | null;
  profit_factor: number | null;
  realized_pnl_abs: number;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
  human_approved_n: number;
  human_rejected_n: number;
  human_expired_n: number;
}

export interface ProviderOut {
  id: string;
  name: string;
  base_url: string;
  model: string;
  role_slot: RoleSlot;
  has_api_key: boolean;
  api_key_masked: string;
  response_format_mode: ResponseFormatMode;
  send_chat_template_kwargs: boolean;
  timeout_connect_s: number;
  timeout_read_s: number;
  max_tokens: number;
  rpm_limit: number;
  daily_token_limit: number;
  is_active: boolean;
  bound_roles: string[];
  circuit_state: CircuitState | string;
  consecutive_failures?: number;
  last_error_class?: string | null;
  last_error_detail?: string;
  today_requests: number;
  today_tokens: number;
  daily_token_ratio: number;
  created_at: string;
  updated_at: string;
}

export interface ProviderCreatePayload {
  name: string;
  base_url: string;
  model: string;
  api_key?: string | null;
  role_slot?: RoleSlot;
  response_format_mode?: ResponseFormatMode;
  send_chat_template_kwargs?: boolean;
  timeout_connect_s?: number;
  timeout_read_s?: number;
  max_tokens?: number;
  rpm_limit?: number;
  daily_token_limit?: number;
}

export type ProviderUpdatePayload = Partial<ProviderCreatePayload>;

export interface ProviderTestOut {
  ok: boolean;
  http_status: number | null;
  latency_ms: number;
  model: string;
  error_class: string;
  message: string;
  json_supported: boolean;
}

export interface PromptVersionOut {
  id: string;
  profile: string;
  version: string;
  role: LLMRole;
  hash_version: number;
  source_template_id: string;
  prompt_hash: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
  output_schema_version: string;
  is_active: boolean;
  is_archived?: boolean;
  bound_roles?: string[];
  audit_log_count?: number;
  eval_run_count?: number;
  created_at: string;
}

export type PromptDeleteDisposition = 'deleted' | 'archived';

export interface PromptDeleteOut {
  id: string;
  disposition: PromptDeleteDisposition;
  audit_log_count: number;
  eval_run_count: number;
  detail: string;
}

export interface PromptCreatePayload {
  profile: string;
  version?: string | null;
  role?: LLMRole;
  source_template_id?: string;
  system_template: string;
  user_template: string;
  required_vars?: string[];
  temperature?: number;
  max_tokens?: number;
  allow_thinking?: boolean;
  output_schema_version?: string;
}

export interface PromptDiffOut {
  from_id: string;
  to_id: string;
  system_diff: string;
  user_diff: string;
}

export interface PromptPreviewRequest {
  system_template: string;
  user_template: string;
  role?: LLMRole;
  required_vars?: string[] | null;
  source_trace_id?: string | null;
  sample_vars?: Record<string, unknown> | null;
  run_real_ai?: boolean;
  provider_id?: string | null;
}

export interface PromptPreviewAIResult {
  ok: boolean;
  error_class: string;
  error_detail: string;
  http_status: number | null;
  latency_ms: number;
  thinking_text: string;
  raw_output: string;
  parsed_decision: Record<string, unknown> | null;
  prompt_tokens: number;
  completion_tokens: number;
}

export interface PromptPreviewResponse {
  rendered_system: string;
  rendered_user: string;
  estimated_tokens: number;
  missing_vars: string[];
  ai_result: PromptPreviewAIResult | null;
}

export interface ActivePromptRef {
  id: string;
  profile: string;
  version: string;
  prompt_hash: string;
}

export interface PairFreshnessOut {
  pair: string;
  last_candle_ts: number | null;
  age_secs: number;
  action: string;
  confidence: number;
  is_actionable: boolean;
  error_class: string;
}

export interface LLMStatusOut {
  enabled: boolean;
  runtime_attached: boolean;
  circuit_state: CircuitState | string;
  consecutive_failures: number;
  active_provider: ProviderOut | null;
  active_prompt: ActivePromptRef | null;
  active_strategy: string | null;
  epoch_initialized: boolean;
  agent_mode: AgentMode;
  binding_epoch: number;
  heterogeneity_status: HeterogeneityStatus;
  preflight_invariants: PreflightInvariantOut[];
  halt_state: HaltStateOut;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  total_requests_1h: number;
  error_rate_1h: number;
  error_counts_1h: Record<string, number>;
  pair_freshness: PairFreshnessOut[];
}

export interface AuditLogItemOut {
  trace_id: string;
  ts_utc: string;
  pair: string;
  timeframe: string;
  candle_ts: number | null;
  provider_id: string;
  prompt_version_id: string;
  prompt_hash: string;
  action: string;
  confidence: number;
  risk_scale: number;
  error_class: string;
  http_status: number | null;
  total_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  was_entry_candidate: boolean;
  gate_outcome: string;
  linked_trade_id: number | null;
  run_id: string | null;
  role: LLMRole | string;
  execution_status: ExecutionStatus | string;
  veto: boolean | null;
  risk_multiplier: number | null;
  is_truncated: boolean;
  quant_strategy: string | null;
  human_decision: HumanDecision | string | null;
}

export interface AuditLogListOut {
  total: number;
  items: AuditLogItemOut[];
}

export interface AuditLogDetailOut extends AuditLogItemOut {
  input_snapshot: Record<string, unknown>;
  rendered_system: string;
  rendered_user: string;
  thinking_text: string;
  raw_output: string;
  parsed_decision: Record<string, unknown> | null;
  error_detail: string;
  queue_wait_ms: number;
  http_ms: number;
  parse_ms: number;
  candidate_side: string;
  ref_price: number | null;
}

export interface AuditLogQuery {
  pair?: string;
  provider_id?: string;
  prompt_hash?: string;
  error_class?: string;
  action?: string;
  gate_outcome?: string;
  trade_id?: number;
  run_id?: string;
  role?: LLMRole | string;
  quant_strategy?: string;
  human_decision?: HumanDecision | string;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface LiveAttributionSummary {
  total_decisions: number;
  linked_trades: number;
  realized_pnl_abs: number;
  win_rate: number;
  profit_factor: number | null;
  avg_profit_pct: number;
  avg_mfe_pct: number;
  avg_mae_pct: number;
  approved_count: number;
  blocked_count: number;
  degraded_count: number;
  filter_alpha_1: number | null;
  filter_alpha_4: number | null;
  filter_alpha_12: number | null;
  dodged_loss_rate_4: number | null;
  counterfactual_note: string;
}

export interface LiveAttributionGroup {
  prompt_hash: string;
  provider_id: string;
  trades: number;
  realized_pnl_abs: number;
  win_rate: number;
  avg_mfe_pct: number;
  avg_mae_pct: number;
  filter_alpha_4: number | null;
  dodged_loss_rate_4: number | null;
}

export interface LiveAttributionOut {
  summary: LiveAttributionSummary;
  by_group: LiveAttributionGroup[];
  machine_ledger: MachineLedgerRow[];
  live_ledger: LiveLedgerRow[];
}

export interface EvalRunCreatePayload {
  name: string;
  arm_a_provider_id: string;
  arm_a_prompt_id: string;
  arm_b_provider_id?: string | null;
  arm_b_prompt_id?: string | null;
  quant_strategy?: string | null;
  timeframe?: string | null;
  role?: LLMRole | null;
  snapshot_source?: SnapshotSource;
  pair?: string | null;
  since?: string | null;
  until?: string | null;
  limit?: number;
  fee_stress_multiplier?: number;
  min_samples?: number;
  max_json_error_rate?: number;
}

export interface EvalRunOut {
  id: string;
  name: string;
  status: string;
  arm_a_provider_id: string;
  arm_a_prompt_id: string;
  arm_b_provider_id: string | null;
  arm_b_prompt_id: string | null;
  quant_strategy: string;
  timeframe: string;
  role: LLMRole | string;
  snapshot_source: SnapshotSource | string;
  activation_key: string;
  total_samples: number;
  completed_samples: number;
  summary_metrics: Record<string, unknown>;
  passed_gates: boolean | null;
  gate_reasons: string[];
  gate_details: GateCheckOut[];
  error_msg: string;
  started_at: string;
  finished_at: string | null;
}

export interface EvalSampleOut {
  id: number;
  eval_run_id: string;
  arm: string;
  source_trace_id: string;
  pair: string;
  candle_ts: number | null;
  ref_price: number | null;
  forward_ret_1: number | null;
  forward_ret_4: number | null;
  forward_ret_12: number | null;
  action: string;
  confidence: number;
  error_class: string;
  total_ms: number;
  hit_1: boolean | null;
  hit_4: boolean | null;
  hit_12: boolean | null;
  sim_pnl_bps: number | null;
  role?: LLMRole | string;
  candidate_side?: string;
  veto?: boolean | null;
  risk_multiplier?: number | null;
  net_ret_4_bps?: number | null;
}

export interface EvalSampleListOut {
  total: number;
  items: EvalSampleOut[];
}

// --- Shared LLM Constants (Synced with freqtrade/llm/prompts.py) ---

export const ALLOWED_PROMPT_VARS = [
  'pair',
  'timeframe',
  'candle_ts',
  'close',
  'open',
  'high',
  'low',
  'volume',
  'price_change_pct_1',
  'price_change_pct_4',
  'price_change_pct_12',
  'rsi',
  'ema_fast',
  'ema_slow',
  'ema_trend',
  'atr',
  'atr_pct',
  'bb_width',
  'adx',
  'funding_rate',
  'mark_price',
  'open_interest_change_pct',
  'candidate_side',
  'position_side',
  'position_leverage',
  'unrealized_pnl_pct',
  'recent_candles_summary',
  'market_note',
] as const;

export const COLAB_LLAMA_CPP_PRESET: Readonly<ProviderCreatePayload> = {
  name: 'Colab llama.cpp (8001)',
  base_url: 'http://127.0.0.1:8001/v1',
  model: 'himalaya-qwen4-35b-a3b-uncensored',
  role_slot: 'fast',
  response_format_mode: 'json_object',
  send_chat_template_kwargs: false,
  timeout_connect_s: 5,
  timeout_read_s: 45,
  max_tokens: 1024,
  rpm_limit: 60,
  daily_token_limit: 2_000_000,
};

// --- WebSocket Wire Types ---

export const WS_SUBSCRIPTION_TOPICS = [
  'status',
  'warning',
  'exception',
  'startup',
  'entry',
  'entry_fill',
  'entry_cancel',
  'exit',
  'exit_fill',
  'exit_cancel',
  'protection_trigger',
  'protection_trigger_global',
  'liquidation_warning',
  'strategy_msg',
  'whitelist',
  'analyzed_df',
  'new_candle',
] as const;

export type WsTopic = (typeof WS_SUBSCRIPTION_TOPICS)[number];

export interface WireDataFrame {
  __type__: 'dataframe';
  __value__: string;
}

export interface ParsedDataFrame {
  columns: string[];
  index?: unknown[];
  data: unknown[][];
}

export interface WsAnalyzedDfPayload {
  key: [string, string, string?];
  df: WireDataFrame | ParsedDataFrame;
  la?: string;
}

export interface WsServerMessage {
  type: WsTopic | string;
  data?: unknown;
  [key: string]: unknown;
}

// --- Notification Configuration API Types ---

export type NotificationChannelName = 'discord' | 'telegram' | 'webhook';
export type DiscordNotificationMode = 'bot_app' | 'webhook';
export type TelegramNotificationSetting = 'on' | 'silent' | 'off';
export type NotificationBriefStyle = 'default' | 'decision';
export type WebhookFormat = 'json' | 'form' | 'raw';
export type NotificationTestTarget = 'primary' | 'alert';
export type NotificationTestSampleType = 'connectivity' | 'wick_opportunity';
export type WickOpportunityLevel = 'market_panic_only' | 'all_spikes' | 'eligible_only';

export interface WickOpportunityPolicyConfig {
  level: WickOpportunityLevel;
  cooldown_sec: number;
  notify_in_observe_only: boolean;
}

export interface WickOpportunityPolicyUpdatePayload {
  level?: WickOpportunityLevel;
  cooldown_sec?: number;
  notify_in_observe_only?: boolean;
}

export type UnifiedNotificationEventKey =
  | 'entry'
  | 'entry_fill'
  | 'entry_cancel'
  | 'exit'
  | 'exit_fill'
  | 'exit_cancel'
  | 'protection_trigger'
  | 'protection_trigger_global'
  | 'liquidation_warning'
  | 'warning'
  | 'exception'
  | 'startup'
  | 'status'
  | 'strategy_msg'
  | 'wick_opportunity';

export type DiscordNotificationEvents = Record<UnifiedNotificationEventKey, boolean>;

export interface DiscordNotificationConfig {
  enabled: boolean;
  mode: DiscordNotificationMode;
  application_id: string;
  has_bot_token: boolean;
  bot_token_masked: string;
  guild_id: string;
  channel_id: string;
  alert_channel_id: string;
  owner_id: string;
  authorized_user_ids: string[];
  enable_interactions: boolean;
  has_webhook_url: boolean;
  webhook_url_masked: string;
  has_alert_webhook_url: boolean;
  alert_webhook_url_masked: string;
  timeout: number;
  events: DiscordNotificationEvents;
}

export interface DiscordNotificationUpdatePayload {
  enabled: boolean;
  mode: DiscordNotificationMode;
  application_id: string;
  bot_token?: string;
  clear_bot_token?: boolean;
  guild_id: string;
  channel_id: string;
  alert_channel_id: string;
  owner_id: string;
  authorized_user_ids: string[];
  enable_interactions: boolean;
  webhook_url?: string;
  clear_webhook_url?: boolean;
  alert_webhook_url?: string;
  clear_alert_webhook_url?: boolean;
  timeout: number;
  events: DiscordNotificationEvents;
}

export type TelegramNotificationSettingKey = UnifiedNotificationEventKey;

export type TelegramNotificationSettings = Record<
  TelegramNotificationSettingKey,
  TelegramNotificationSetting
>;

export interface TelegramNotificationConfig {
  enabled: boolean;
  has_token: boolean;
  token_masked: string;
  chat_id: string;
  topic_id: string;
  authorized_users: string[];
  balance_dust_level: number;
  reload: boolean;
  notification_settings: TelegramNotificationSettings;
}

export interface TelegramNotificationUpdatePayload {
  enabled: boolean;
  token?: string;
  clear_token?: boolean;
  chat_id: string;
  topic_id: string;
  authorized_users: string[];
  balance_dust_level: number;
  reload: boolean;
  notification_settings: TelegramNotificationSettings;
}

export interface WebhookNotificationEvents {
  entry_fill: boolean;
  exit_fill: boolean;
  warning: boolean;
  exception: boolean;
  startup: boolean;
  wick_opportunity: boolean;
}

export interface WebhookNotificationConfig {
  enabled: boolean;
  has_url: boolean;
  url_masked: string;
  format: WebhookFormat;
  retries: number;
  retry_delay: number;
  timeout: number;
  events: WebhookNotificationEvents;
}

export interface WebhookNotificationUpdatePayload {
  enabled: boolean;
  url?: string;
  clear_url?: boolean;
  format: WebhookFormat;
  retries: number;
  retry_delay: number;
  timeout: number;
  events: WebhookNotificationEvents;
}

export interface NotificationsGlobalUpdatePayload {
  disable_emoji?: boolean;
  brief_style?: NotificationBriefStyle;
  wick_opportunity?: WickOpportunityPolicyUpdatePayload;
}

export interface NotificationsConfigResponse {
  can_hot_reload: boolean;
  active_channels: string[];
  disable_emoji: boolean;
  brief_style: NotificationBriefStyle;
  wick_opportunity?: WickOpportunityPolicyConfig;
  discord: DiscordNotificationConfig;
  telegram: TelegramNotificationConfig;
  webhook: WebhookNotificationConfig;
}

export interface NotificationsUpdateResponse extends NotificationsConfigResponse {
  reloaded: boolean;
}

export interface NotificationTestPayload {
  target?: NotificationTestTarget;
  message?: string;
  sample_type?: NotificationTestSampleType;
}

export interface NotificationTestResponse {
  ok: boolean;
  channel: string;
  mode: string;
  target: string;
  http_status: number | null;
  latency_ms: number;
  detail: string;
}

// --- Human-in-the-Loop Signal Approvals ---

export type ApprovalSignalKind = 'entry' | 'exit' | 'cancel';
export type ApprovalSignalSide = 'long' | 'short';
export type ApprovalSignalStatus =
  | 'pending'
  | 'executing'
  | 'approved'
  | 'rejected'
  | 'expired'
  | 'executed'
  | 'failed';

export interface ApprovalSizingOption {
  label: string;
  fraction: number;
  stake_amount: number;
  notional: number;
  meets_min_notional: boolean;
  max_loss_usdt?: number;
  min_notional?: number;
}

export interface ApprovalRetreatPlan {
  hard_stop: string;
  invalidation_exit: string;
  profit_protection: string;
  time_and_fallback: string;
  stop_distance_pct?: number | null;
  tp_distance_pct?: number | null;
  max_margin_loss_pct?: number | null;
  breakeven_price?: number | null;
  risk_reward_ratio?: number | null;
}

export interface PendingApprovalSignal {
  id: string;
  kind: ApprovalSignalKind;
  pair: string;
  side: ApprovalSignalSide;
  trade_id: number | null;
  ref_price: number;
  stake_amount: number;
  leverage: number;
  notional: number;
  available_margin?: number;
  min_notional?: number;
  sizing_options?: ApprovalSizingOption[];
  bluf?: string;
  strategy_name?: string;
  stoploss_price: number | null;
  take_profit_price: number | null;
  retreat_plan?: ApprovalRetreatPlan | null;
  timeframe: string;
  entry_tag: string;
  confidence: number | null;
  risk_scale: number | null;
  reasoning: string;
  trace_id: string;
  ta_summary: string;
  account_summary: string;
  risk_note: string;
  brief_text: string;
  created_at: string;
  expires_at: string;
  ttl_remaining_secs: number;
  status: ApprovalSignalStatus;
  decision_note: string;
  executed_trade_id: number | null;
  /** Which channel made the final decision; set by the backend, null while pending. */
  decision_channel?: 'web' | 'discord' | 'telegram' | 'system' | null;
  decided_at?: string | null;
  /** Optional explicit limit price for resting wick-catch entry bids. */
  limit_price?: number | null;
}

export interface ApprovalsResponse {
  manual_approval_required: boolean;
  pending: PendingApprovalSignal[];
  recent: PendingApprovalSignal[];
}

export type ApprovalPositionFraction = 1.0 | 0.75 | 0.5 | 0.25;

export interface ApproveSignalPayload {
  position_fraction?: ApprovalPositionFraction | null;
  stake_amount?: number | null;
  leverage?: number | null;
  use_min_stake?: boolean;
  note?: string;
}

export interface RejectSignalPayload {
  note?: string;
}

export interface ApprovalActionResponse {
  ok: boolean;
  signal: PendingApprovalSignal | null;
  detail: string;
}
