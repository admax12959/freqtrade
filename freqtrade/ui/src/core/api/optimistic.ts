import { notifications } from '@mantine/notifications';

const entityEpochs = new Map<string, number>();

export function resetOptimisticEpochsForTest(): void {
  entityEpochs.clear();
}

export interface OptimisticEntityMutationOptions<TResult> {
  /** Unique entity key (e.g. `provider:${botId}:${id}` or `lock:${botId}:${lockId}`). */
  entityKey: string;
  /** Immediate t=0 optimistic patch applied strictly to the targeted entity. */
  applyOptimistic: () => void;
  /** Entity-scoped inverse patch applied ONLY if this mutation is still the latest epoch for entityKey. */
  rollbackEntity: () => void;
  /** Remote mutation request. */
  execute: () => Promise<TResult>;
  /** Reconcile server payload ONLY if still latest epoch for entityKey. */
  onSuccess?: (result: TResult) => void;
  /** Optional custom error handler (receives error). */
  onError?: (error: unknown) => void;
  /** Error notification title (skipped when notifyOnError is false). */
  errorTitle?: string;
  notifyOnError?: boolean;
}

/**
 * Principle #5 (Optimistic UI):
 * Applies an entity-scoped optimistic update at t=0ms, tracks a per-entity monotonic epoch,
 * reconciles with server truth on 2xx, and executes an entity-scoped inverse patch on failure
 * WITHOUT clobbering concurrent mutations on other entities or newer epochs of the same entity.
 */
export async function runOptimisticEntityMutation<TResult>(
  opts: OptimisticEntityMutationOptions<TResult>,
): Promise<{ ok: true; data: TResult } | { ok: false; error: unknown }> {
  const nextEpoch = (entityEpochs.get(opts.entityKey) ?? 0) + 1;
  entityEpochs.set(opts.entityKey, nextEpoch);

  opts.applyOptimistic();

  try {
    const data = await opts.execute();
    if (entityEpochs.get(opts.entityKey) === nextEpoch) {
      opts.onSuccess?.(data);
    }
    return { ok: true, data };
  } catch (error) {
    if (entityEpochs.get(opts.entityKey) === nextEpoch) {
      opts.rollbackEntity();
    }
    opts.onError?.(error);
    if (opts.notifyOnError !== false) {
      const message = error instanceof Error ? error.message : String(error);
      notifications.show({
        color: 'red',
        title: opts.errorTitle ?? 'Operation rolled back',
        message,
      });
    }
    return { ok: false, error };
  }
}
