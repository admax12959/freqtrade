import { useCallback, useEffect, useRef, useState } from 'react';

export interface CoyoteGraceControls<T> {
  value: T | null;
  isActive: boolean;
  enter: (nextValue: T) => void;
  leave: () => void;
  reset: () => void;
}

/**
 * Principle #1 (Coyote Time):
 * Preserves transient hover/readout or connection state for `graceMs` after a leave/drop event,
 * canceling teardown cleanly if re-entered within the grace window.
 */
export function useCoyoteGrace<T = boolean>(graceMs = 150): CoyoteGraceControls<T> {
  const [value, setValue] = useState<T | null>(null);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const enter = useCallback(
    (nextValue: T) => {
      clearTimer();
      setValue(nextValue);
    },
    [clearTimer],
  );

  const leave = useCallback(() => {
    clearTimer();
    timerRef.current = setTimeout(() => {
      timerRef.current = null;
      setValue(null);
    }, graceMs);
  }, [clearTimer, graceMs]);

  const reset = useCallback(() => {
    clearTimer();
    setValue(null);
  }, [clearTimer]);

  useEffect(() => clearTimer, [clearTimer]);

  return {
    value,
    isActive: value !== null,
    enter,
    leave,
    reset,
  };
}

/**
 * Boolean convenience wrapper for status-banner coyote grace (e.g. 1500ms WS disconnect grace).
 * Returns `true` only after `rawSignal` has remained `true` continuously for `graceMs`.
 */
export function useCoyoteBoolean(rawSignal: boolean, graceMs = 1500): boolean {
  const [latched, setLatched] = useState(false);

  useEffect(() => {
    if (!rawSignal) {
      setLatched(false);
      return;
    }
    const timer = setTimeout(() => {
      setLatched(true);
    }, graceMs);
    return () => clearTimeout(timer);
  }, [rawSignal, graceMs]);

  return latched;
}
