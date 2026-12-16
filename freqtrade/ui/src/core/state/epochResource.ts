export interface EpochToken {
  readonly resourceKey: string;
  readonly botId: string;
  readonly epoch: number;
  readonly signal: AbortSignal;
}

interface ResourceSlot {
  botId: string;
  epoch: number;
  controller: AbortController;
}

/**
 * Principle #11 (Linearizability):
 * Enforces monotonic `(botId, epoch)` ordering per resourceKey.
 * - Starting a new fetch for `resourceKey` aborts any prior in-flight request for that key.
 * - Late/out-of-order or cross-bot responses fail `isCurrent(token)` and are dropped before commit.
 */
export class EpochResourceCoordinator {
  private readonly slots = new Map<string, ResourceSlot>();
  private globalCounter = 0;

  begin(resourceKey: string, botId: string): EpochToken {
    const prev = this.slots.get(resourceKey);
    if (prev) {
      prev.controller.abort();
    }
    const epoch = ++this.globalCounter;
    const controller = new AbortController();
    this.slots.set(resourceKey, { botId, epoch, controller });
    return { resourceKey, botId, epoch, signal: controller.signal };
  }

  isCurrent(token: EpochToken, activeBotId?: string): boolean {
    if (activeBotId !== undefined && token.botId !== activeBotId) {
      return false;
    }
    const slot = this.slots.get(token.resourceKey);
    return slot !== undefined && slot.epoch === token.epoch && slot.botId === token.botId;
  }

  async run<T>(
    resourceKey: string,
    botId: string,
    fetcher: (signal: AbortSignal) => Promise<T>,
    commit: (data: T) => void,
    getActiveBotId?: () => string | null,
  ): Promise<{ committed: boolean; data?: T }> {
    const token = this.begin(resourceKey, botId);
    const data = await fetcher(token.signal);
    const currentBot = getActiveBotId ? (getActiveBotId() ?? undefined) : undefined;
    if (!this.isCurrent(token, currentBot)) {
      return { committed: false };
    }
    commit(data);
    return { committed: true, data };
  }

  abort(resourceKey: string): void {
    const slot = this.slots.get(resourceKey);
    if (slot) {
      slot.controller.abort();
      this.slots.delete(resourceKey);
    }
  }

  abortAll(): void {
    for (const slot of this.slots.values()) {
      slot.controller.abort();
    }
    this.slots.clear();
  }
}

export const resourceCoordinator = new EpochResourceCoordinator();
