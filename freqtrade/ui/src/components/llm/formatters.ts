import dayjs from 'dayjs';
import utc from 'dayjs/plugin/utc';
import type { TFunction } from 'i18next';
import { ApiError } from '@/core/api/client';
import type { ProviderOut, ResponseFormatMode, RoleSlot } from '@/core/api/types';

dayjs.extend(utc);

export const LLM_ERROR_CLASSES = [
  'NONE',
  'TIMEOUT',
  'CONNECTION_ERROR',
  'HTTP_5XX',
  'HTTP_4XX',
  'INVALID_JSON',
  'SCHEMA_VALIDATION_ERROR',
  'THINKING_TRUNCATED',
  'STALE_TTL',
  'CIRCUIT_OPEN',
  'LOW_CONFIDENCE',
  'RATE_LIMITED',
  'SSRF_BLOCKED',
  'UNAVAILABLE',
] as const;

export const LLM_ACTIONS = ['long', 'short', 'hold', 'exit'] as const;

export const LLM_GATE_OUTCOMES = ['none', 'approved', 'blocked', 'degraded'] as const;

export const LLM_ROLE_SLOTS: readonly RoleSlot[] = ['fast', 'reasoning', 'eval'];

export const LLM_RESPONSE_FORMATS: readonly ResponseFormatMode[] = [
  'json_schema',
  'json_object',
  'none',
];

export function circuitBadgeColor(state?: string | null): string {
  switch (state) {
    case 'CLOSED':
      return 'green';
    case 'OPEN':
      return 'red';
    case 'HALF_OPEN':
      return 'yellow';
    default:
      return 'gray';
  }
}

export function isProviderUnhealthy(
  provider?: Pick<ProviderOut, 'circuit_state'> | null,
): boolean {
  const state = provider?.circuit_state;
  return state === 'OPEN' || state === 'HALF_OPEN';
}

export function isAuditError(errorClass?: string | null): boolean {
  return Boolean(errorClass && errorClass !== 'NONE');
}

export function formatCircuitLabel(state: string | null | undefined, t: TFunction): string {
  const key = state || 'CLOSED';
  return t(`circuitStates.${key}`, { defaultValue: key });
}

export function formatErrorClassLabel(errorClass: string | null | undefined, t: TFunction): string {
  const key = errorClass || 'NONE';
  return t(`errorStates.${key}`, { defaultValue: key });
}

export function formatGateOutcomeLabel(outcome: string | null | undefined, t: TFunction): string {
  const key = (outcome || 'none').toLowerCase();
  return t(`gateOutcomes.${key}`, { defaultValue: outcome || 'none' });
}

export function actionBadgeColor(action?: string | null): string {
  switch (action?.toLowerCase()) {
    case 'long':
      return 'teal';
    case 'short':
      return 'red';
    case 'exit':
      return 'orange';
    case 'hold':
    default:
      return 'gray';
  }
}

export function errorBadgeColor(errorClass?: string | null): string {
  if (!errorClass || errorClass === 'NONE') {
    return 'green';
  }
  if (
    errorClass === 'TIMEOUT' ||
    errorClass === 'RATE_LIMITED' ||
    errorClass === 'STALE_TTL' ||
    errorClass === 'LOW_CONFIDENCE'
  ) {
    return 'yellow';
  }
  if (errorClass === 'THINKING_TRUNCATED' || errorClass === 'INVALID_JSON') {
    return 'orange';
  }
  return 'red';
}

export function gateOutcomeBadgeColor(outcome?: string | null): string {
  switch (outcome?.toLowerCase()) {
    case 'approved':
      return 'green';
    case 'blocked':
      return 'red';
    case 'degraded':
      return 'orange';
    case 'none':
    default:
      return 'gray';
  }
}

export function evalStatusBadgeColor(status?: string | null): string {
  switch (status?.toLowerCase()) {
    case 'completed':
      return 'green';
    case 'running':
      return 'blue';
    case 'pending':
      return 'yellow';
    case 'failed':
      return 'red';
    case 'canceled':
    default:
      return 'gray';
  }
}

export function shortHash(value?: string | null, length = 8): string {
  if (!value) {
    return '—';
  }
  return value.length > length ? value.slice(0, length) : value;
}

export function formatUtcTimestamp(ts?: string | number | null): string {
  if (ts === null || ts === undefined || ts === '') {
    return '—';
  }
  if (typeof ts === 'number') {
    const ms = ts > 1e12 ? ts : ts * 1000;
    const d = dayjs.utc(ms);
    return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : '—';
  }
  const d = dayjs.utc(ts);
  return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : String(ts);
}

export function formatLocalTimestamp(ts?: string | number | null): string {
  if (ts === null || ts === undefined || ts === '') {
    return '—';
  }
  if (typeof ts === 'number') {
    const ms = ts > 1e12 ? ts : ts * 1000;
    const d = dayjs(ms);
    return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : '—';
  }
  const trimmed = ts.trim();
  if (!trimmed) {
    return '—';
  }
  const hasExplicitTz = /(?:Z|[+-]\d{2}:?\d{2})$/i.test(trimmed);
  const d = hasExplicitTz ? dayjs(trimmed) : dayjs.utc(trimmed).local();
  return d.isValid() ? d.format('YYYY-MM-DD HH:mm:ss') : trimmed;
}

export function isAbortError(err: unknown): boolean {
  if (err instanceof ApiError && err.isAbort) {
    return true;
  }
  return err instanceof DOMException && err.name === 'AbortError';
}

export function extractApiError(err: unknown, fallback: string): string {
  if (err instanceof ApiError) {
    return err.detail || fallback;
  }
  if (err instanceof Error) {
    return err.message || fallback;
  }
  return fallback;
}

export interface EvalArmSummary {
  samples: number;
  json_valid_rate: number | null;
  json_error_rate: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  hit_rate_1: number | null;
  hit_rate_4: number | null;
  hit_rate_12: number | null;
  avg_sim_pnl_bps: number | null;
  total_sim_pnl_bps: number | null;
}

export interface ParsedEvalSummary {
  armA: EvalArmSummary | null;
  armB: EvalArmSummary | null;
  feeStressMultiplier: number | null;
  counterfactualNote: string | null;
  simPnlDeltaBps: number | null;
}

function asFiniteNumber(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) ? value : null;
}

function parseArmSummary(raw: unknown): EvalArmSummary | null {
  if (!raw || typeof raw !== 'object') {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  const samples = asFiniteNumber(obj.samples) ?? 0;
  return {
    samples,
    json_valid_rate: samples > 0 ? asFiniteNumber(obj.json_valid_rate) : null,
    json_error_rate: samples > 0 ? asFiniteNumber(obj.json_error_rate) : null,
    latency_p50_ms: samples > 0 ? asFiniteNumber(obj.latency_p50_ms) : null,
    latency_p95_ms: samples > 0 ? asFiniteNumber(obj.latency_p95_ms) : null,
    hit_rate_1: asFiniteNumber(obj.hit_rate_1),
    hit_rate_4: asFiniteNumber(obj.hit_rate_4),
    hit_rate_12: asFiniteNumber(obj.hit_rate_12),
    avg_sim_pnl_bps: asFiniteNumber(obj.avg_sim_pnl_bps),
    total_sim_pnl_bps: samples > 0 ? asFiniteNumber(obj.total_sim_pnl_bps) : null,
  };
}

export function parseEvalSummary(raw: Record<string, unknown> | null | undefined): ParsedEvalSummary {
  if (!raw || typeof raw !== 'object') {
    return {
      armA: null,
      armB: null,
      feeStressMultiplier: null,
      counterfactualNote: null,
      simPnlDeltaBps: null,
    };
  }
  return {
    armA: parseArmSummary(raw.arm_a),
    armB: parseArmSummary(raw.arm_b),
    feeStressMultiplier: asFiniteNumber(raw.fee_stress_multiplier),
    counterfactualNote:
      typeof raw.counterfactual_note === 'string' ? raw.counterfactual_note : null,
    simPnlDeltaBps: asFiniteNumber(raw.sim_pnl_delta_bps),
  };
}
