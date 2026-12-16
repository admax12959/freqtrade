import type { PairHistory, ParsedDataFrame, WireDataFrame } from '@/core/api/types';

export interface CandleBufferEntry {
  botId: string;
  pair: string;
  timeframe: string;
  columns: string[];
  data: unknown[][];
  maxDateMs: number;
  lastUpdatedAt: number;
}

export function makeDfBufferKey(botId: string, pair: string, timeframe: string): string {
  return `${botId}::${pair}::${timeframe}`;
}

export function toEpochMs(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    // Freqtrade sends ms timestamps (e.g. 1700000000000); handle seconds defensively
    return value > 1e11 ? value : value * 1000;
  }
  if (typeof value === 'string') {
    const num = Number(value);
    if (Number.isFinite(num) && value.trim() !== '') {
      return num > 1e11 ? num : num * 1000;
    }
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

/**
 * Unwraps Freqtrade's wire-serialized dataframe:
 * `{"__type__": "dataframe", "__value__": "<JSON string of orient='split' {columns, index, data}>"}`
 * Also accepts already-parsed `{ columns, data }` objects cleanly.
 */
export function parseWireDataFrame(
  raw: WireDataFrame | ParsedDataFrame | unknown,
): ParsedDataFrame | null {
  if (!raw || typeof raw !== 'object') {
    return null;
  }
  const obj = raw as Record<string, unknown>;
  if (obj.__type__ === 'dataframe' && typeof obj.__value__ === 'string') {
    try {
      const inner = JSON.parse(obj.__value__) as Record<string, unknown>;
      if (Array.isArray(inner.columns) && Array.isArray(inner.data)) {
        return {
          columns: inner.columns.map(String),
          index: Array.isArray(inner.index) ? inner.index : undefined,
          data: inner.data as unknown[][],
        };
      }
      return null;
    } catch {
      return null;
    }
  }
  if (Array.isArray(obj.columns) && Array.isArray(obj.data)) {
    return {
      columns: obj.columns.map(String),
      index: Array.isArray(obj.index) ? obj.index : undefined,
      data: obj.data as unknown[][],
    };
  }
  return null;
}

function findDateColIndex(columns: string[]): number {
  const idx = columns.indexOf('date');
  return idx >= 0 ? idx : 0;
}

function computeMaxDateMs(columns: string[], rows: unknown[][]): number {
  const dateIdx = findDateColIndex(columns);
  let maxMs = -Infinity;
  for (const row of rows) {
    const ms = toEpochMs(row[dateIdx]);
    if (ms !== null && ms > maxMs) {
      maxMs = ms;
    }
  }
  return maxMs;
}

/**
 * Principle #11 (Linearizability) for OHLCV WebSocket streams:
 * - Freqtrade emits BOTH full snapshots (<=1500 rows) and incremental updates (1–2 rows)
 *   under `type: "analyzed_df"` (never `"full_analyzed_df"`).
 * - Replaces buffer on multi-row snapshots (`rows.length > 2` or `forceReplace`) only when
 *   `incomingMaxDate >= cachedMaxDate` (or `forceReplace` on pair/timeframe switch).
 * - Upserts 1–2 row incremental frames by `date` timestamp, rejecting stale frames strictly
 *   older than `cachedMaxDate` so delayed WS messages never regress the chart.
 */
export function mergeAnalyzedDataFrame(
  existing: CandleBufferEntry | undefined,
  incoming: {
    botId: string;
    pair: string;
    timeframe: string;
    df: WireDataFrame | ParsedDataFrame;
    forceReplace?: boolean;
    maxRows?: number;
  },
): CandleBufferEntry | null {
  const parsed = parseWireDataFrame(incoming.df);
  if (!parsed || parsed.columns.length === 0 || parsed.data.length === 0) {
    return existing ?? null;
  }

  const maxRows = incoming.maxRows ?? 1500;
  const incomingMaxDate = computeMaxDateMs(parsed.columns, parsed.data);
  if (!Number.isFinite(incomingMaxDate)) {
    return existing ?? null;
  }

  const now = Date.now();
  const isSnapshot = incoming.forceReplace === true || parsed.data.length > 2 || !existing;

  if (isSnapshot) {
    if (!incoming.forceReplace && existing && incomingMaxDate < existing.maxDateMs) {
      return existing;
    }
    const dateIdx = findDateColIndex(parsed.columns);
    const sorted = [...parsed.data]
      .sort((a, b) => (toEpochMs(a[dateIdx]) ?? 0) - (toEpochMs(b[dateIdx]) ?? 0))
      .slice(-maxRows);
    return {
      botId: incoming.botId,
      pair: incoming.pair,
      timeframe: incoming.timeframe,
      columns: parsed.columns,
      data: sorted,
      maxDateMs: computeMaxDateMs(parsed.columns, sorted),
      lastUpdatedAt: now,
    };
  }

  // Incremental upsert (1–2 rows)
  if (incomingMaxDate < existing.maxDateMs) {
    // Stale incremental frame behind current head -> drop
    return existing;
  }

  // If column layout changed, remap rows onto incoming columns safely
  const targetCols = parsed.columns;
  const existingColIndex = new Map(existing.columns.map((c, i) => [c, i]));
  const dateIdx = findDateColIndex(targetCols);

  const rowByTs = new Map<number, unknown[]>();
  for (const row of existing.data) {
    const aligned = targetCols.map((c) => {
      const idx = existingColIndex.get(c);
      return idx !== undefined ? row[idx] : null;
    });
    const ts = toEpochMs(aligned[dateIdx]);
    if (ts !== null) {
      rowByTs.set(ts, aligned);
    }
  }

  for (const row of parsed.data) {
    const ts = toEpochMs(row[dateIdx]);
    if (ts !== null) {
      rowByTs.set(ts, row);
    }
  }

  const merged = Array.from(rowByTs.entries())
    .sort((a, b) => a[0] - b[0])
    .map(([, row]) => row)
    .slice(-maxRows);

  return {
    botId: incoming.botId,
    pair: incoming.pair,
    timeframe: incoming.timeframe,
    columns: targetCols,
    data: merged,
    maxDateMs: computeMaxDateMs(targetCols, merged),
    lastUpdatedAt: now,
  };
}

export function pairHistoryToBufferEntry(botId: string, history: PairHistory): CandleBufferEntry {
  return {
    botId,
    pair: history.pair,
    timeframe: history.timeframe,
    columns: history.columns,
    data: history.data,
    maxDateMs: computeMaxDateMs(history.columns, history.data),
    lastUpdatedAt: Date.now(),
  };
}
