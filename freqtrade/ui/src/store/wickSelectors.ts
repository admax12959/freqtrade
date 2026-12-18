import { useShallow } from 'zustand/react/shallow';
import type {
  WickBasketCoin,
  WickEventFrame,
  WickFsmState,
  WickPortfolioBudget,
  WickStateFrame,
} from '@/core/api/wickTypes';
import { isModeConfirmed } from '@/core/wick/reducer';
import { selectWriteGuard, type WickWriteGuard } from '@/core/wick/selectors';
import { useWickStore } from './wickStore';

/**
 * Granular read hooks for the wick stream. Every hook returns either a primitive, a
 * reference that only changes when its own slice changes, or a shallow-compared tuple.
 * Components must never subscribe to `s.stream` as a whole: its identity changes on
 * every frame and would re-render the full page at frame rate.
 */

const EMPTY_COINS: WickBasketCoin[] = [];
const EMPTY_BUDGET: WickPortfolioBudget = { limit: 0, pending_approval: 0, resting: 0, position: 0 };

/** Sorted symbol keys; stable until a symbol is added or removed. */
export function useWickSymbolKeys(): string[] {
  return useWickStore(useShallow((s) => Object.keys(s.stream.symbols).sort()));
}

/** One symbol's latest frame; changes only when that symbol receives a frame. */
export function useWickFrame(symbol: string | null): WickStateFrame | null {
  return useWickStore((s) => (symbol ? (s.stream.symbols[symbol] ?? null) : null));
}

/** First non-IDLE symbol in sorted order, or null. A string, so it is referentially stable. */
export function useFirstActiveSymbol(): string | null {
  return useWickStore((s) => {
    let best: string | null = null;
    for (const f of Object.values(s.stream.symbols)) {
      if (f.fsm_state !== 'IDLE' && (best === null || f.symbol.localeCompare(best) < 0)) {
        best = f.symbol;
      }
    }
    return best;
  });
}

export function useWickEvents(): WickEventFrame[] {
  return useWickStore((s) => s.stream.events);
}

export function useWickSpikes(): WickEventFrame[] {
  return useWickStore((s) => s.stream.spikes);
}

export function useWickBasket(): WickBasketCoin[] {
  return useWickStore((s) => s.stream.hb?.basket_coins ?? EMPTY_COINS);
}

export function useWickBudget(): WickPortfolioBudget {
  return useWickStore(useShallow((s) => s.stream.hb?.portfolio_budget ?? EMPTY_BUDGET));
}

export function useWickBudgetLimit(): number {
  return useWickStore((s) => s.stream.hb?.portfolio_budget.limit ?? 0);
}

export function useWickExecutionPolicy() {
  return useWickStore((s) => s.stream.executionPolicy);
}

export function useWickMode() {
  return useWickStore((s) => s.stream.mode);
}

export function useWickModeConfirmed(): boolean {
  return useWickStore((s) => isModeConfirmed(s.stream));
}

export function useWickWriteGuard(): WickWriteGuard {
  return useWickStore(useShallow((s) => selectWriteGuard(s.stream, s.conn)));
}

/** symbol -> live FSM state, shallow-compared so only real changes re-render. */
export function useWickFsmMap(): Record<string, WickFsmState> {
  return useWickStore(
    useShallow((s) => {
      const out: Record<string, WickFsmState> = {};
      for (const [k, f] of Object.entries(s.stream.symbols)) out[k] = f.fsm_state;
      return out;
    }),
  );
}

/** symbol -> live budget_used, shallow-compared so only real changes re-render. */
export function useWickBudgetUsedMap(): Record<string, number> {
  return useWickStore(
    useShallow((s) => {
      const out: Record<string, number> = {};
      for (const [k, f] of Object.entries(s.stream.symbols)) out[k] = f.budget_used;
      return out;
    }),
  );
}
