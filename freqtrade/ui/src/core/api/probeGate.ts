import { useSyncExternalStore } from 'react';

type Listener = () => void;

/**
 * Principle #10 (Deadlock Freedom):
 * Client-side per-bot serialization gate matching Freqtrade's backend `_probe_lock`
 * on `/api/v1/llm/providers/{id}/test` and `/api/v1/llm/prompts/preview (run_real_ai=true)`.
 * Prevents self-inflicted 429 collisions and stuck buttons across components.
 */
class ProbeGate {
  private readonly busyBots = new Set<string>();
  private readonly listeners = new Set<Listener>();
  private version = 0;

  isBusy(botId: string): boolean {
    return this.busyBots.has(botId);
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): number => this.version;

  private notify(): void {
    this.version += 1;
    for (const listener of this.listeners) {
      listener();
    }
  }

  async run<T>(botId: string, task: () => Promise<T>): Promise<T> {
    if (this.busyBots.has(botId)) {
      throw new Error('PROBE_BUSY');
    }
    this.busyBots.add(botId);
    this.notify();
    try {
      return await task();
    } finally {
      this.busyBots.delete(botId);
      this.notify();
    }
  }

  resetForTest(): void {
    this.busyBots.clear();
    this.notify();
  }
}

export const probeGate = new ProbeGate();

export function useProbeBusy(botId: string | null): boolean {
  useSyncExternalStore(probeGate.subscribe, probeGate.getSnapshot, probeGate.getSnapshot);
  return botId ? probeGate.isBusy(botId) : false;
}
