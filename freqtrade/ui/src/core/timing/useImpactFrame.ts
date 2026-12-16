import { useCallback, useEffect, useRef, useState } from 'react';

export type ImpactPolarity = 'gain' | 'loss' | 'neutral';

export function resolveImpactMantineBg(
  polarity: ImpactPolarity | null | undefined,
  colorScheme: 'light' | 'dark',
): string | undefined {
  if (!polarity) {
    return undefined;
  }
  if (polarity === 'gain') {
    return colorScheme === 'dark' ? 'green.9' : 'green.1';
  }
  if (polarity === 'loss') {
    return colorScheme === 'dark' ? 'red.9' : 'red.1';
  }
  return colorScheme === 'dark' ? 'blue.9' : 'blue.1';
}

export interface ImpactFrameController {
  activeImpacts: Record<string, ImpactPolarity>;
  triggerImpact: (entityId: string | number, polarity: ImpactPolarity) => void;
  getImpact: (entityId: string | number) => ImpactPolarity | null;
  getImpactBg: (entityId: string | number, colorScheme: 'light' | 'dark') => string | undefined;
  clearAll: () => void;
}

/**
 * Principle #3 (Impact Frame):
 * Single-pulse 180ms high-contrast Mantine built-in color emphasis (`green.9`/`green.1`
 * or `red.9`/`red.1` depending on dark/light scheme) for live trade fills / PnL ticks.
 * Zero custom CSS tokens; auto-clears deterministically at `durationMs`.
 */
export function useImpactFrame(durationMs = 180): ImpactFrameController {
  const [activeImpacts, setActiveImpacts] = useState<Record<string, ImpactPolarity>>({});
  const timersRef = useRef<Map<string, ReturnType<typeof setTimeout>>>(new Map());

  const triggerImpact = useCallback(
    (entityId: string | number, polarity: ImpactPolarity) => {
      const key = String(entityId);
      const existing = timersRef.current.get(key);
      if (existing) {
        clearTimeout(existing);
      }
      setActiveImpacts((prev) => ({ ...prev, [key]: polarity }));
      const timer = setTimeout(() => {
        timersRef.current.delete(key);
        setActiveImpacts((prev) => {
          if (!(key in prev)) {
            return prev;
          }
          const next = { ...prev };
          delete next[key];
          return next;
        });
      }, durationMs);
      timersRef.current.set(key, timer);
    },
    [durationMs],
  );

  const clearAll = useCallback(() => {
    for (const timer of timersRef.current.values()) {
      clearTimeout(timer);
    }
    timersRef.current.clear();
    setActiveImpacts({});
  }, []);

  useEffect(() => clearAll, [clearAll]);

  const getImpact = useCallback(
    (entityId: string | number): ImpactPolarity | null => activeImpacts[String(entityId)] ?? null,
    [activeImpacts],
  );

  const getImpactBg = useCallback(
    (entityId: string | number, colorScheme: 'light' | 'dark'): string | undefined =>
      resolveImpactMantineBg(activeImpacts[String(entityId)], colorScheme),
    [activeImpacts],
  );

  return {
    activeImpacts,
    triggerImpact,
    getImpact,
    getImpactBg,
    clearAll,
  };
}

export const useImpactFlash = useImpactFrame;
