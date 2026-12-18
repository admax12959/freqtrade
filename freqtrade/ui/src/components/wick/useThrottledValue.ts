import { useEffect, useRef, useState } from 'react';

/** Returns `value`, but updates at most once per `intervalMs` (trailing edge kept). */
export function useThrottledValue<T>(value: T, intervalMs: number): T {
  const [shown, setShown] = useState(value);
  const lastAt = useRef(0);
  useEffect(() => {
    const now = Date.now();
    const wait = lastAt.current + intervalMs - now;
    if (wait <= 0) {
      lastAt.current = now;
      setShown(value);
      return undefined;
    }
    const id = setTimeout(() => {
      lastAt.current = Date.now();
      setShown(value);
    }, wait);
    return () => clearTimeout(id);
  }, [value, intervalMs]);
  return shown;
}
