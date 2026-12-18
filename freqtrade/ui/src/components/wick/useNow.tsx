import { useSyncExternalStore, type ReactNode } from 'react';

/**
 * One shared wall clock per interval. The interval starts with the first subscriber and
 * stops with the last, so N ticking leaves cost one timer, and nothing ticks when unused.
 */
interface Ticker {
  now: number;
  listeners: Set<() => void>;
  id: ReturnType<typeof setInterval> | null;
}

const tickers = new Map<number, Ticker>();

function tickerFor(intervalMs: number): Ticker {
  let tk = tickers.get(intervalMs);
  if (!tk) {
    tk = { now: Date.now(), listeners: new Set(), id: null };
    tickers.set(intervalMs, tk);
  }
  return tk;
}

function subscribe(intervalMs: number, listener: () => void): () => void {
  const tk = tickerFor(intervalMs);
  tk.listeners.add(listener);
  if (tk.id === null) {
    tk.now = Date.now();
    tk.id = setInterval(() => {
      tk.now = Date.now();
      for (const l of tk.listeners) l();
    }, intervalMs);
  }
  return () => {
    tk.listeners.delete(listener);
    if (tk.listeners.size === 0 && tk.id !== null) {
      clearInterval(tk.id);
      tk.id = null;
    }
  };
}

/**
 * Re-renders the caller every `intervalMs` and returns the current wall-clock ms.
 * Call it only from small leaf components; never from a page root.
 */
export function useNow(intervalMs = 1000): number {
  return useSyncExternalStore(
    (l) => subscribe(intervalMs, l),
    () => {
      const tk = tickerFor(intervalMs);
      // While idle, refresh lazily; two back-to-back reads still return the same value.
      if (tk.id === null && Date.now() - tk.now >= intervalMs) tk.now = Date.now();
      return tk.now;
    },
  );
}

/** Leaf that renders whole seconds elapsed since `fromMs`; only this node ticks. */
export function SecondsSince({
  fromMs,
  children,
}: {
  fromMs: number;
  children: (seconds: number) => ReactNode;
}) {
  const now = useNow(1000);
  return <>{children(Math.max(0, Math.round((now - fromMs) / 1000)))}</>;
}
