import dayjs from 'dayjs';
import type {
  WickEpisodeFilter,
  WickMode,
  WickOutcome,
  WickRegime,
} from '@/core/api/wickTypes';

export const PAGE_SIZE = 100;
export const EXPORT_MAX = 50_000;
export const DEFAULT_SYMBOLS = ['BTC/USDT', 'ETH/USDT', 'BNB/USDT'] as const;
export const DASH = '-';

export type ModeChoice = WickMode | 'all';

/** Draft values of the filter controls. Mode is separate: undefined means "follow the stream". */
export interface FilterDraft {
  symbol: string[];
  regime: WickRegime[];
  outcome: WickOutcome[];
  /** yyyy-mm-dd from a date input, or ''. */
  from: string;
  to: string;
}

export const EMPTY_DRAFT: FilterDraft = { symbol: [], regime: [], outcome: [], from: '', to: '' };

export function buildFilter(draft: FilterDraft, mode: WickMode | null): WickEpisodeFilter {
  const filter: WickEpisodeFilter = {};
  if (draft.symbol.length > 0) filter.symbol = draft.symbol;
  if (draft.regime.length > 0) filter.regime = draft.regime;
  if (draft.outcome.length > 0) filter.outcome = draft.outcome;
  if (mode) filter.mode = mode;
  if (draft.from) {
    const from = dayjs(draft.from);
    if (from.isValid()) filter.from_ms = from.startOf('day').valueOf();
  }
  if (draft.to) {
    const to = dayjs(draft.to);
    if (to.isValid()) filter.to_ms = to.endOf('day').valueOf();
  }
  return filter;
}

export function exportFilename(mode: WickMode | null, now: Date = new Date()): string {
  return `wick-records-${mode ?? 'all'}-${dayjs(now).format('YYYYMMDD-HHmm')}.jsonl`;
}

const DIMMED_OUTCOMES: ReadonlySet<WickOutcome> = new Set<WickOutcome>([
  'REJECTED',
  'UNFILLED',
  'APPROVAL_REJECTED',
  'APPROVAL_EXPIRED',
]);

/** Semantic text color only: loss red, profit teal, never-traded dimmed. */
export function outcomeColor(outcome: WickOutcome): string | undefined {
  if (outcome === 'EXITED_PROFIT') return 'teal';
  if (outcome === 'EXITED_LOSS') return 'red';
  if (DIMMED_OUTCOMES.has(outcome)) return 'dimmed';
  return undefined;
}

export function resultColor(bps: number | null): string | undefined {
  if (bps === null) return 'dimmed';
  if (bps > 0) return 'teal';
  if (bps < 0) return 'red';
  return undefined;
}

export function formatTs(ms: number): string {
  return dayjs(ms).format('YYYY-MM-DD HH:mm:ss');
}

/** Fixed-decimal display of a server-provided number; null is a dash. */
export function formatFixed(value: number | null | undefined, digits: number): string {
  return value === null || value === undefined || !Number.isFinite(value)
    ? DASH
    : value.toFixed(digits);
}

/**
 * Snapshot value display: integers are shown in full (ts_ms, seq, counts),
 * other numbers keep up to 6 significant digits, null is a dash.
 */
export function formatSnapshotNumber(n: number): string {
  if (!Number.isFinite(n)) return String(n);
  if (Number.isInteger(n)) return String(n);
  return String(Number(n.toPrecision(6)));
}

export interface SnapshotRow {
  path: string;
  value: unknown;
}

export interface SnapshotGroup {
  /** Top-level key, or null for the group of top-level scalar values. */
  key: string | null;
  rows: SnapshotRow[];
}

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function isPrimitive(v: unknown): boolean {
  return v === null || typeof v !== 'object';
}

function flatten(value: unknown, path: string, out: SnapshotRow[]): void {
  if (isPlainObject(value)) {
    const entries = Object.entries(value);
    if (entries.length === 0) {
      out.push({ path, value: null });
      return;
    }
    for (const [k, v] of entries) flatten(v, path ? `${path}.${k}` : k, out);
    return;
  }
  if (Array.isArray(value)) {
    if (value.length === 0 || value.every(isPrimitive)) {
      out.push({ path, value });
      return;
    }
    value.forEach((v, i) => flatten(v, `${path}.${i}`, out));
    return;
  }
  out.push({ path, value });
}

/** Each top-level object key becomes a group; top-level scalars share one group. */
export function groupSnapshot(snapshot: Record<string, unknown>): SnapshotGroup[] {
  const groups: SnapshotGroup[] = [];
  const general: SnapshotRow[] = [];
  for (const [key, value] of Object.entries(snapshot)) {
    if (isPlainObject(value) || (Array.isArray(value) && !value.every(isPrimitive))) {
      const rows: SnapshotRow[] = [];
      if (isPlainObject(value)) {
        for (const [k, v] of Object.entries(value)) flatten(v, k, rows);
        if (rows.length === 0) rows.push({ path: key, value: null });
      } else {
        value.forEach((v, i) => flatten(v, String(i), rows));
      }
      groups.push({ key, rows });
    } else {
      general.push({ path: key, value });
    }
  }
  return general.length > 0 ? [{ key: null, rows: general }, ...groups] : groups;
}

export interface TransitionView {
  seq: number;
  ts_ms: number;
  prev: string | null;
  event: string | null;
  next: string | null;
  reason: string | null;
}

function str(v: unknown): string | null {
  return typeof v === 'string' && v !== '' ? v : null;
}

export function toTransitions(
  events: ReadonlyArray<{
    seq: number;
    ts_ms: number;
    event_kind: string;
    payload: Record<string, unknown>;
  }>,
): TransitionView[] {
  return events
    .filter((e) => e.event_kind === 'TRANSITION')
    .map((e) => ({
      seq: e.seq,
      ts_ms: e.ts_ms,
      prev: str(e.payload.prev),
      event: str(e.payload.event),
      next: str(e.payload.next),
      reason: str(e.payload.reason),
    }));
}

export function recordsPath(episodeId?: string | null): string {
  return episodeId ? `/wick/records/${encodeURIComponent(episodeId)}` : '/wick/records';
}
