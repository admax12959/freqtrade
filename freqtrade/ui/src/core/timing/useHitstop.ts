import { useCallback, useEffect, useRef, useState } from 'react';

export type HitstopPhase = 'idle' | 'armed' | 'executing';

export interface HitstopOptions {
  /** Pre-commit armed pause duration in ms (default 400ms). */
  durationMs?: number;
}

export interface HitstopState {
  phase: HitstopPhase;
  isArmed: boolean;
  isExecuting: boolean;
  trigger: (action: () => Promise<void> | void) => void;
  cancel: () => void;
}

/**
 * Principle #2 (Hitstop):
 * Deliberate 400ms pre-commit tactile pause on destructive / capital-impacting actions
 * (ForceExit, POST /stop, DELETE /trades/{id}, DELETE /trades/{id}/open-order).
 * - Pressing Cancel, clicking again while armed, or pressing Escape aborts before dispatch.
 * - Prevents accidental double-clicks and guarantees an explicit abort window.
 */
export function useHitstop(options: HitstopOptions = {}): HitstopState {
  const durationMs = options.durationMs ?? 400;
  const [phase, setPhase] = useState<HitstopPhase>('idle');
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const mountedRef = useRef(true);

  const cancel = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (mountedRef.current) {
      setPhase('idle');
    }
  }, []);

  const trigger = useCallback(
    (action: () => Promise<void> | void) => {
      if (phase === 'executing') {
        return;
      }
      // Second click while armed aborts immediately
      if (phase === 'armed') {
        cancel();
        return;
      }
      setPhase('armed');
      timerRef.current = setTimeout(async () => {
        timerRef.current = null;
        if (!mountedRef.current) {
          return;
        }
        setPhase('executing');
        try {
          await action();
        } finally {
          if (mountedRef.current) {
            setPhase('idle');
          }
        }
      }, durationMs);
    },
    [cancel, durationMs, phase],
  );

  useEffect(() => {
    if (phase !== 'armed') {
      return;
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        cancel();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [cancel, phase]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      if (timerRef.current !== null) {
        clearTimeout(timerRef.current);
        timerRef.current = null;
      }
    };
  }, []);

  return {
    phase,
    isArmed: phase === 'armed',
    isExecuting: phase === 'executing',
    trigger,
    cancel,
  };
}

export const useHitstopConfirm = useHitstop;
