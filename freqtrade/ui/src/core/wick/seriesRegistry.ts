import type { WickStateFrame } from '@/core/api/wickTypes';
import { RingSeries } from './ringSeries';

/** 2Hz per symbol: 2400 points is 20 minutes. Fixed memory regardless of tick storms. */
export const WICK_SERIES_CAPACITY = 2400;

export const WICK_SERIES_KEYS = [
  'price',
  'refPrice',
  'candleLow',
  'tier1Price',
  'quote',
  'hardStop',
  'trailing',
  'target',
  'pAdverse',
  'pAdverseThreshold',
] as const;
export type WickSeriesKey = (typeof WICK_SERIES_KEYS)[number];
export type WickSeriesSet = Record<WickSeriesKey, RingSeries>;

const registry = new Map<string, WickSeriesSet>();

function create(): WickSeriesSet {
  const out = {} as WickSeriesSet;
  for (const key of WICK_SERIES_KEYS) {
    out[key] = new RingSeries(WICK_SERIES_CAPACITY);
  }
  return out;
}

export function getSeriesSet(symbol: string): WickSeriesSet {
  let set = registry.get(symbol);
  if (!set) {
    set = create();
    registry.set(symbol, set);
  }
  return set;
}

export function clearAllSeries(): void {
  registry.clear();
}

/** Newest price timestamp for a symbol without allocating a series set; null when none. */
export function latestSeriesTs(symbol: string): number | null {
  return registry.get(symbol)?.price.latestTs ?? null;
}

function orGap(v: number | null | undefined): number {
  return v === null || v === undefined || !Number.isFinite(v) ? Number.NaN : v;
}

/** Append one coalesced state frame to the bounded series of its symbol. */
export function recordStateFrame(frame: WickStateFrame): void {
  const set = getSeriesSet(frame.symbol);
  const t = frame.ts_ms;
  const radar = frame.wick_radar;
  set.price.push(t, orGap(frame.price));
  set.refPrice.push(t, orGap(radar?.ref_price));
  set.candleLow.push(t, orGap(radar?.own_candle_low));
  set.tier1Price.push(t, orGap(radar?.theoretical_ladder?.[0]?.limit_price));
  set.quote.push(t, orGap(frame.quote?.price));
  set.hardStop.push(t, orGap(frame.position?.hard_stop_price));
  set.trailing.push(t, orGap(frame.position?.trailing_stop_price));
  set.target.push(t, orGap(frame.position?.target_price));
  set.pAdverse.push(t, orGap(frame.p_adverse?.value));
  set.pAdverseThreshold.push(t, orGap(frame.p_adverse?.exit_threshold));
}
