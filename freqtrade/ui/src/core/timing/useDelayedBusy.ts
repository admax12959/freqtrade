import { useEffect, useRef, useState } from 'react';

export interface DelayedBusyOptions {
  /** Wait before showing skeleton/loader (default 120ms). */
  delayMs?: number;
  /** Minimum visible duration once shown to prevent flicker (default 250ms). */
  minHoldMs?: number;
}

/**
 * Principle #4 (Perceived Latency):
 * Suppresses spinner/skeleton flash for sub-120ms responses and guarantees a 250ms
 * minimum hold once revealed so layouts never jitter.
 */
export function useDelayedBusy(isBusy: boolean, options: DelayedBusyOptions = {}): boolean {
  const delayMs = options.delayMs ?? 120;
  const minHoldMs = options.minHoldMs ?? 250;
  const [visible, setVisible] = useState(false);
  const shownAtRef = useRef<number | null>(null);

  useEffect(() => {
    if (isBusy) {
      if (visible) {
        return;
      }
      const delayTimer = setTimeout(() => {
        shownAtRef.current = Date.now();
        setVisible(true);
      }, delayMs);
      return () => clearTimeout(delayTimer);
    }

    if (!visible) {
      shownAtRef.current = null;
      return;
    }

    const elapsed = shownAtRef.current !== null ? Date.now() - shownAtRef.current : minHoldMs;
    const remaining = Math.max(0, minHoldMs - elapsed);
    if (remaining === 0) {
      shownAtRef.current = null;
      setVisible(false);
      return;
    }

    const holdTimer = setTimeout(() => {
      shownAtRef.current = null;
      setVisible(false);
    }, remaining);
    return () => clearTimeout(holdTimer);
  }, [isBusy, visible, delayMs, minHoldMs]);

  return visible;
}
