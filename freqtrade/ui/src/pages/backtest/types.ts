import type { TradeSchema } from '@/core/api/types';

export interface ParsedBacktestTrade {
  pair: string;
  stake_amount: number;
  max_stake_amount?: number | null;
  amount: number;
  open_date: string;
  close_date: string;
  open_rate: number;
  close_rate: number;
  fee_open?: number;
  fee_close?: number;
  trade_duration: number;
  profit_ratio: number;
  profit_abs: number;
  exit_reason: string;
  enter_tag?: string | null;
  is_short?: boolean;
  leverage?: number;
  open_timestamp?: number;
  close_timestamp?: number;
}

export interface ParsedResultMetricRow {
  key: string;
  trades: number;
  profit_mean: number;
  profit_mean_pct: number;
  profit_total_abs: number;
  profit_total: number;
  profit_total_pct: number;
  duration_avg: string;
  wins: number;
  draws: number;
  losses: number;
  winrate: number;
  profit_factor: number;
  sharpe?: number;
  sortino?: number;
  max_drawdown_account?: number;
  max_drawdown_abs?: number;
}

export interface ParsedStrategyResult {
  strategyName: string;
  filename?: string;
  trades: ParsedBacktestTrade[];
  resultsPerPair: ParsedResultMetricRow[];
  exitReasonSummary: ParsedResultMetricRow[];
  dailyProfit: Array<[string, number]>;
  totalTrades: number;
  tradeCountLong: number;
  tradeCountShort: number;
  wins: number;
  draws: number;
  losses: number;
  profitTotalAbs: number;
  profitTotal: number;
  profitMean: number;
  profitFactor: number;
  sharpe: number | null;
  sortino: number | null;
  calmar: number | null;
  cagr: number | null;
  expectancy: number | null;
  expectancyRatio: number | null;
  maxDrawdownAccount: number | null;
  maxDrawdownAbs: number | null;
  marketChange: number | null;
  startingBalance: number | null;
  finalBalance: number | null;
  holdingAvg: string;
  stakeCurrency: string;
  stakeCurrencyDecimals: number;
  timeframe: string;
  timerange: string;
  pairlist: string[];
  raw: Record<string, unknown>;
}

function asNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) {
    return value;
  }
  if (typeof value === 'string' && value.trim() !== '') {
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

function asString(value: unknown, fallback = ''): string {
  if (typeof value === 'string') {
    return value;
  }
  if (typeof value === 'number' && Number.isFinite(value)) {
    return String(value);
  }
  return fallback;
}

function parseMetricRows(raw: unknown): ParsedResultMetricRow[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
    .map((item) => {
      const rawKey = item.key;
      const key = Array.isArray(rawKey) ? rawKey.map(String).join(' / ') : asString(rawKey, '—');
      return {
        key,
        trades: asNumber(item.trades) ?? 0,
        profit_mean: asNumber(item.profit_mean) ?? 0,
        profit_mean_pct: asNumber(item.profit_mean_pct) ?? 0,
        profit_total_abs: asNumber(item.profit_total_abs) ?? 0,
        profit_total: asNumber(item.profit_total) ?? 0,
        profit_total_pct: asNumber(item.profit_total_pct) ?? 0,
        duration_avg: asString(item.duration_avg, '—'),
        wins: asNumber(item.wins) ?? 0,
        draws: asNumber(item.draws) ?? 0,
        losses: asNumber(item.losses) ?? 0,
        winrate: asNumber(item.winrate) ?? 0,
        profit_factor: asNumber(item.profit_factor) ?? 0,
        sharpe: asNumber(item.sharpe) ?? undefined,
        sortino: asNumber(item.sortino) ?? undefined,
        max_drawdown_account: asNumber(item.max_drawdown_account) ?? undefined,
        max_drawdown_abs: asNumber(item.max_drawdown_abs) ?? undefined,
      };
    });
}

function parseTrades(raw: unknown): ParsedBacktestTrade[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  return raw
    .filter((item): item is Record<string, unknown> => Boolean(item && typeof item === 'object'))
    .map((item) => ({
      pair: asString(item.pair),
      stake_amount: asNumber(item.stake_amount) ?? 0,
      max_stake_amount: asNumber(item.max_stake_amount),
      amount: asNumber(item.amount) ?? 0,
      open_date: asString(item.open_date),
      close_date: asString(item.close_date),
      open_rate: asNumber(item.open_rate) ?? 0,
      close_rate: asNumber(item.close_rate) ?? 0,
      fee_open: asNumber(item.fee_open) ?? undefined,
      fee_close: asNumber(item.fee_close) ?? undefined,
      trade_duration: asNumber(item.trade_duration) ?? 0,
      profit_ratio: asNumber(item.profit_ratio) ?? 0,
      profit_abs: asNumber(item.profit_abs) ?? 0,
      exit_reason: asString(item.exit_reason, '—'),
      enter_tag: typeof item.enter_tag === 'string' ? item.enter_tag : null,
      is_short: Boolean(item.is_short),
      leverage: asNumber(item.leverage) ?? undefined,
      open_timestamp: asNumber(item.open_timestamp) ?? undefined,
      close_timestamp: asNumber(item.close_timestamp) ?? undefined,
    }));
}

function parseDailyProfit(raw: unknown): Array<[string, number]> {
  if (!Array.isArray(raw)) {
    return [];
  }
  const out: Array<[string, number]> = [];
  for (const entry of raw) {
    if (Array.isArray(entry) && entry.length >= 2) {
      const dateStr = asString(entry[0]);
      const val = asNumber(entry[1]);
      if (dateStr && val !== null) {
        out.push([dateStr, val]);
      }
    }
  }
  return out;
}

export function formatHoldingDuration(seconds: number | null | undefined, fallbackStr?: unknown): string {
  if (typeof seconds === 'number' && Number.isFinite(seconds) && seconds >= 0) {
    if (seconds > 0 && seconds < 60) {
      return `${Math.round(seconds)}s`;
    }
    return formatDurationMinutes(seconds / 60);
  }
  return asString(fallbackStr, '—');
}

/**
 * Extracts and normalizes a strategy's backtest report from Freqtrade's `backtest_result` blob.
 */
export function parseBacktestStrategyResult(
  backtestResult: Record<string, unknown> | null | undefined,
  preferredStrategy?: string,
): ParsedStrategyResult | null {
  if (!backtestResult || typeof backtestResult !== 'object') {
    return null;
  }

  const strategiesMap = backtestResult.strategy;
  if (!strategiesMap || typeof strategiesMap !== 'object') {
    return null;
  }

  const record = strategiesMap as Record<string, unknown>;
  const strategyKeys = Object.keys(record);
  if (strategyKeys.length === 0) {
    return null;
  }

  const strategyName =
    preferredStrategy && preferredStrategy in record ? preferredStrategy : strategyKeys[0];
  const rawStrat = record[strategyName];
  if (!rawStrat || typeof rawStrat !== 'object') {
    return null;
  }

  const s = rawStrat as Record<string, unknown>;
  const metadataMap =
    backtestResult.metadata && typeof backtestResult.metadata === 'object'
      ? (backtestResult.metadata as Record<string, Record<string, unknown>>)
      : {};
  const meta = metadataMap[strategyName];

  const trades = parseTrades(s.trades);
  const totalTrades = asNumber(s.total_trades) ?? trades.length;
  const dailyProfit = parseDailyProfit(s.daily_profit ?? s.daily_profit_list);

  const pairlist = Array.isArray(s.pairlist)
    ? s.pairlist.map(String)
    : Array.from(new Set(trades.map((tr) => tr.pair).filter(Boolean)));

  return {
    strategyName,
    filename: typeof meta?.filename === 'string' ? meta.filename : undefined,
    trades,
    resultsPerPair: parseMetricRows(s.results_per_pair),
    exitReasonSummary: parseMetricRows(s.exit_reason_summary),
    dailyProfit,
    totalTrades,
    tradeCountLong: asNumber(s.trade_count_long) ?? 0,
    tradeCountShort: asNumber(s.trade_count_short) ?? 0,
    wins: asNumber(s.wins) ?? 0,
    draws: asNumber(s.draws) ?? 0,
    losses: asNumber(s.losses) ?? 0,
    profitTotalAbs: asNumber(s.profit_total_abs) ?? 0,
    profitTotal: asNumber(s.profit_total) ?? 0,
    profitMean: asNumber(s.profit_mean) ?? 0,
    profitFactor: asNumber(s.profit_factor) ?? 0,
    sharpe: asNumber(s.sharpe),
    sortino: asNumber(s.sortino),
    calmar: asNumber(s.calmar),
    cagr: asNumber(s.cagr),
    expectancy: asNumber(s.expectancy),
    expectancyRatio: asNumber(s.expectancy_ratio),
    maxDrawdownAccount: asNumber(s.max_drawdown_account),
    maxDrawdownAbs: asNumber(s.max_drawdown_abs),
    marketChange: asNumber(s.market_change),
    startingBalance: asNumber(s.starting_balance ?? s.dry_run_wallet),
    finalBalance: asNumber(s.final_balance),
    holdingAvg: formatHoldingDuration(asNumber(s.holding_avg_s), s.holding_avg),
    stakeCurrency: asString(s.stake_currency, ''),
    stakeCurrencyDecimals: asNumber(s.stake_currency_decimals) ?? 2,
    timeframe: asString(s.timeframe, ''),
    timerange: asString(s.timerange, ''),
    pairlist,
    raw: s,
  };
}

/**
 * Converts a backtest trade record into a TradeSchema-compatible shape so `CandleChart`
 * can overlay entry/exit markers during `.zip` replay.
 */
export function backtestTradeToTradeSchema(
  trade: ParsedBacktestTrade,
  index: number,
  strategyName: string,
): TradeSchema {
  const openMs =
    trade.open_timestamp ?? (trade.open_date ? Date.parse(trade.open_date) : 0);
  const closeMs =
    trade.close_timestamp ?? (trade.close_date ? Date.parse(trade.close_date) : 0);
  const [base = '', quote = ''] = trade.pair.split('/');
  return {
    trade_id: index + 1,
    pair: trade.pair,
    base_currency: base,
    quote_currency: quote,
    is_open: false,
    is_short: Boolean(trade.is_short),
    exchange: '',
    amount: trade.amount,
    amount_requested: trade.amount,
    stake_amount: trade.stake_amount,
    max_stake_amount: trade.max_stake_amount,
    strategy: strategyName,
    enter_tag: trade.enter_tag,
    timeframe: 0,
    open_date: trade.open_date,
    open_timestamp: Number.isFinite(openMs) ? openMs : 0,
    open_rate: trade.open_rate,
    open_trade_value: trade.stake_amount,
    close_date: trade.close_date,
    close_timestamp: Number.isFinite(closeMs) ? closeMs : null,
    close_rate: trade.close_rate,
    close_profit: trade.profit_ratio,
    close_profit_pct: trade.profit_ratio * 100,
    close_profit_abs: trade.profit_abs,
    profit_ratio: trade.profit_ratio,
    profit_pct: trade.profit_ratio * 100,
    profit_abs: trade.profit_abs,
    realized_profit: trade.profit_abs,
    exit_reason: trade.exit_reason,
    nr_of_successful_entries: 1,
    nr_of_successful_exits: 1,
    has_open_orders: false,
    orders: [],
    leverage: trade.leverage,
  };
}

/**
 * Mantine v8 `@mantine/dates` values are strictly `string | null` (e.g. `'2025-01-15'`).
 * Formats a Freqtrade timerange (`YYYYMMDD-YYYYMMDD`) directly from date strings.
 */
export function buildTimerangeFromDateStrings(
  startDate: string | null,
  endDate: string | null,
): string {
  const cleanStart = startDate ? startDate.replace(/-/g, '').slice(0, 8) : '';
  const cleanEnd = endDate ? endDate.replace(/-/g, '').slice(0, 8) : '';
  if (!cleanStart && !cleanEnd) {
    return '';
  }
  return `${cleanStart}-${cleanEnd}`;
}

export function isDateRangeValid(startDate: string | null, endDate: string | null): boolean {
  if (!startDate || !endDate) {
    return true;
  }
  return startDate <= endDate;
}

export function formatDurationMinutes(minutes: number): string {
  if (!Number.isFinite(minutes) || minutes < 0) {
    return '—';
  }
  const rounded = Math.round(minutes);
  const days = Math.floor(rounded / 1440);
  const hours = Math.floor((rounded % 1440) / 60);
  const mins = rounded % 60;
  if (days > 0) {
    return `${days}d ${hours}h ${mins}m`;
  }
  if (hours > 0) {
    return `${hours}h ${mins}m`;
  }
  return `${mins}m`;
}
