export type EntityId = string | number;

export interface ProviderOut {
  id: EntityId;
  name: string;
  base_url: string;
  model: string;
  role_slot: string;
  has_api_key: boolean;
  api_key_masked: string | null;
  response_format_mode: string;
  send_chat_template_kwargs: boolean;
  timeout_connect_s: number;
  timeout_read_s: number;
  max_tokens: number;
  rpm_limit: number;
  daily_token_limit: number;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface ProviderUpsertPayload {
  name: string;
  base_url: string;
  model: string;
  role_slot: string;
  api_key?: string | null;
  response_format_mode: string;
  send_chat_template_kwargs: boolean;
  timeout_connect_s: number;
  timeout_read_s: number;
  max_tokens: number;
  rpm_limit: number;
  daily_token_limit: number;
}

export interface ProviderTestResult {
  ok: boolean;
  http_status: number | null;
  latency_ms: number;
  model: string;
  error_class: string;
  message: string;
  json_supported: boolean;
}

export interface PromptVersionOut {
  id: EntityId;
  profile: string;
  version: string;
  prompt_hash: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
  output_schema_version: string;
  is_active: boolean;
  created_at: string;
}

export interface PromptCreatePayload {
  profile: string;
  system_template: string;
  user_template: string;
  required_vars: string[];
  temperature: number;
  max_tokens: number;
  allow_thinking: boolean;
  output_schema_version?: string;
}

export interface PromptDiffResult {
  from_id: EntityId;
  to_id: EntityId;
  system_diff: string;
  user_diff: string;
}

export interface PromptPreviewPayload {
  system_template: string;
  user_template: string;
  required_vars?: string[];
  source_trace_id?: string | null;
  sample_vars?: Record<string, unknown> | null;
  run_real_ai?: boolean;
  provider_id?: EntityId | null;
}

export interface PromptPreviewResult {
  rendered_system: string;
  rendered_user: string;
  estimated_tokens: number;
  missing_vars: string[];
  ai_result: Record<string, unknown> | null;
}

export interface ActivePromptSummary {
  id: EntityId;
  profile: string;
  version: string;
  prompt_hash: string;
}

export interface PairFreshnessItem {
  pair: string;
  last_candle_ts: string | number | null;
  age_secs: number | null;
  action: string | null;
  confidence: number | null;
  is_actionable: boolean;
  error_class: string | null;
}

export interface LlmStatusResponse {
  enabled: boolean;
  runtime_attached: boolean;
  circuit_state: string;
  consecutive_failures: number;
  active_provider: ProviderOut | null;
  active_prompt: ActivePromptSummary | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  total_requests_1h: number;
  error_rate_1h: number;
  error_counts_1h: Record<string, number>;
  pair_freshness: PairFreshnessItem[];
}

export interface LlmLogSummary {
  trace_id: string;
  ts_utc: string;
  pair: string;
  timeframe: string;
  candle_ts: number | null;
  provider_id: EntityId | null;
  prompt_version_id: EntityId | null;
  prompt_hash: string | null;
  action: string | null;
  confidence: number | null;
  risk_scale: number | null;
  error_class: string | null;
  http_status: number | null;
  total_ms: number | null;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  was_entry_candidate: boolean | number | null;
  gate_outcome: string | null;
  candidate_side?: string | null;
  linked_trade_id: number | null;
}

export interface LlmLogDetail extends LlmLogSummary {
  input_snapshot: unknown;
  rendered_system: string | null;
  rendered_user: string | null;
  thinking_text: string | null;
  raw_output: string | null;
  parsed_decision: unknown;
  error_detail: string | null;
  queue_wait_ms: number | null;
  http_ms: number | null;
  parse_ms: number | null;
  ref_price: number | null;
}

export interface LlmLogsQuery {
  pair?: string;
  provider_id?: EntityId;
  prompt_hash?: string;
  error_class?: string;
  action?: string;
  gate_outcome?: string;
  trade_id?: number;
  since?: string;
  until?: string;
  limit?: number;
  offset?: number;
}

export interface LiveAttributionSummary {
  total_decisions: number;
  linked_trades: number;
  realized_pnl_abs: number;
  win_rate: number | null;
  profit_factor: number | null;
  avg_profit_pct: number | null;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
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
  provider_id: EntityId;
  trades: number;
  realized_pnl_abs: number;
  win_rate: number | null;
  avg_mfe_pct: number | null;
  avg_mae_pct: number | null;
  filter_alpha_4: number | null;
  dodged_loss_rate_4: number | null;
}

export interface LiveAttributionResponse {
  summary: LiveAttributionSummary;
  by_group: LiveAttributionGroup[];
}

export interface EvalRunCreatePayload {
  name: string;
  arm_a_provider_id: EntityId;
  arm_a_prompt_id: EntityId;
  arm_b_provider_id?: EntityId | null;
  arm_b_prompt_id?: EntityId | null;
  pair?: string | null;
  since?: string | null;
  until?: string | null;
  limit?: number | null;
  fee_stress_multiplier?: number;
  min_samples?: number;
  max_json_error_rate?: number;
}

export interface EvalRunOut {
  id: EntityId;
  name: string;
  status: string;
  arm_a_provider_id: EntityId;
  arm_a_prompt_id: EntityId;
  arm_b_provider_id: EntityId | null;
  arm_b_prompt_id: EntityId | null;
  total_samples: number;
  completed_samples: number;
  summary_metrics: Record<string, unknown> | null;
  passed_gates: boolean | null;
  gate_reasons: string[];
  error_msg: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface EvalSampleOut {
  id: EntityId;
  eval_run_id?: EntityId;
  arm: string;
  source_trace_id: string;
  pair: string;
  candle_ts: number | null;
  ref_price: number | null;
  forward_ret_1: number | null;
  forward_ret_4: number | null;
  forward_ret_12: number | null;
  action: string | null;
  confidence: number | null;
  error_class: string | null;
  total_ms: number | null;
  hit_1: boolean | number | null;
  hit_4: boolean | number | null;
  hit_12: boolean | number | null;
  sim_pnl_bps: number | null;
}
