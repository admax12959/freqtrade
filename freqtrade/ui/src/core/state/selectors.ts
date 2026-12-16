export type GateEvaluationStatus = 'passed' | 'failed' | 'insufficient';

export interface GateEvaluationResult {
  status: GateEvaluationStatus;
  passed: boolean;
  reasons: string[];
}

export interface GateSampleLike {
  error_class?: string;
}

/**
 * Principle #12 (Vacuously True Prevention):
 * Never allows empty or under-sampled datasets to vacuously pass quality gates.
 */
export function evaluateGates(
  samples: readonly GateSampleLike[],
  minSamples = 20,
  maxJsonErrorRate = 0.05,
): GateEvaluationResult {
  const effectiveMin = Math.max(1, minSamples);
  if (samples.length === 0 || samples.length < effectiveMin) {
    return {
      status: 'insufficient',
      passed: false,
      reasons: [`insufficient_samples:${samples.length}<${effectiveMin}`],
    };
  }

  const reasons: string[] = [];
  const jsonErrors = samples.filter(
    (s) =>
      s.error_class === 'INVALID_JSON' ||
      s.error_class === 'SCHEMA_VALIDATION_ERROR' ||
      s.error_class === 'THINKING_TRUNCATED',
  ).length;
  const errRate = jsonErrors / samples.length;
  if (errRate > maxJsonErrorRate) {
    reasons.push(`json_error_rate:${errRate.toFixed(4)}>${maxJsonErrorRate}`);
  }

  return {
    status: reasons.length === 0 ? 'passed' : 'failed',
    passed: reasons.length === 0,
    reasons,
  };
}

/**
 * Principle #12 (Vacuously True Prevention):
 * Returns `null` on zero/negative/non-finite denominator rather than NaN, Infinity, or 100%.
 */
export function safeRatio(numerator: number, denominator: number): number | null {
  if (!Number.isFinite(numerator) || !Number.isFinite(denominator) || denominator <= 0) {
    return null;
  }
  const value = numerator / denominator;
  return Number.isFinite(value) ? value : null;
}

/**
 * Principle #12 (Vacuously True Prevention):
 * Guarded universal quantifier: returns `false` on an empty array instead of JS's vacuous `true`.
 */
export function safeEvery<T>(items: readonly T[], predicate: (item: T, index: number) => boolean): boolean {
  if (items.length === 0) {
    return false;
  }
  return items.every(predicate);
}

export function formatNullableNumber(
  value: number | null | undefined,
  decimals = 2,
  suffix = '',
): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  return `${value.toFixed(decimals)}${suffix}`;
}

export function formatNullablePercent(
  ratioOrPct: number | null | undefined,
  opts: { isRatio?: boolean; decimals?: number } = {},
): string {
  if (ratioOrPct === null || ratioOrPct === undefined || !Number.isFinite(ratioOrPct)) {
    return '—';
  }
  const pct = opts.isRatio ? ratioOrPct * 100 : ratioOrPct;
  return `${pct.toFixed(opts.decimals ?? 2)}%`;
}

export function formatNullableMs(ms: number | null | undefined): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms)) {
    return '—';
  }
  return `${Math.round(ms)} ms`;
}
