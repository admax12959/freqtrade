import type { WickStateFrame } from '@/core/api/wickTypes';
import type { WickConnState } from './connection';
import { isModeConfirmed, type WickStreamState } from './reducer';

export type WickBannerKind = 'engine_halt' | 'engine_boot' | 'ref_stale' | 'link_stale';

export interface WickBanner {
  kind: WickBannerKind;
  /** Wall-clock ms of the last frame, for link_stale; the view renders the live age. */
  lastFrameAtMs?: number;
  /** Symbols whose quote inputs are stale, for engine_halt. */
  symbols?: string[];
  reason?: string;
}

/**
 * Exactly one banner, highest priority first:
 * engine fail-closed > reference venue stale > UI link stale.
 * The link banner never claims the engine stopped; the engine banner only reports
 * what the backend itself said. Time-independent, so it can run inside a store selector.
 */
export function selectWickBanner(
  stream: WickStreamState,
  conn: WickConnState,
  lastFrameAtMs: number | null,
): WickBanner | null {
  const hb = stream.hb;
  if (hb) {
    if (hb.boot_state === 'AWAITING_STARTUP_RECONCILE') {
      return { kind: 'engine_boot' };
    }
    const staleSymbols = Object.values(stream.symbols)
      .filter((s) => s.gate_reason === 'INPUT_STALE')
      .map((s) => s.symbol)
      .sort();
    if (hb.halted_reason !== null || hb.feed.own_stale || staleSymbols.length > 0) {
      return {
        kind: 'engine_halt',
        symbols: staleSymbols,
        reason: hb.halted_reason ?? undefined,
      };
    }
    if (hb.feed.ref_stale) {
      return { kind: 'ref_stale' };
    }
  }
  if ((conn === 'stale' || conn === 'degraded_rest') && lastFrameAtMs !== null) {
    return { kind: 'link_stale', lastFrameAtMs };
  }
  return null;
}

export interface WickWriteGuard {
  canWrite: boolean;
  reason: 'ok' | 'mode_unconfirmed' | 'link_not_live';
}

/** Mutating symbol actions need a confirmed mode and a live link; halting is exempt. */
export function selectWriteGuard(stream: WickStreamState, conn: WickConnState): WickWriteGuard {
  if (!isModeConfirmed(stream)) {
    return { canWrite: false, reason: 'mode_unconfirmed' };
  }
  if (conn !== 'live') {
    return { canWrite: false, reason: 'link_not_live' };
  }
  return { canWrite: true, reason: 'ok' };
}

export function selectSymbolList(stream: WickStreamState): WickStateFrame[] {
  return Object.values(stream.symbols).sort((a, b) => a.symbol.localeCompare(b.symbol));
}

/** Ratio in [0, +inf) of used tail-loss budget to the portfolio limit. */
export function budgetRatio(used: number, limit: number): number {
  return limit > 0 ? used / limit : 0;
}

export const BUDGET_WARN_RATIO = 0.9;
