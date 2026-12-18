import { useCallback, useEffect, useState } from 'react';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type { WickEpisodeFilter, WickEpisodeRow } from '@/core/api/wickTypes';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { PAGE_SIZE } from './recordsFormat';

const LIST_KEY = 'wick:records:list';

export interface EpisodeListState {
  items: WickEpisodeRow[];
  total: number | null;
  cursor: string | null;
  /** loading: first page for the current filter; more: appending; error keeps loaded rows. */
  status: 'loading' | 'ready' | 'more' | 'error';
  error: string | null;
  /** True when the failure happened while appending, so retry means load more. */
  errorOnMore: boolean;
}

const INITIAL: EpisodeListState = {
  items: [],
  total: null,
  cursor: null,
  status: 'loading',
  error: null,
  errorOnMore: false,
};

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * Keyset-paginated episode list. Every fetch begins a new epoch on a single resource key:
 * a filter change (or retry) aborts the in-flight request and any late response is dropped.
 */
export function useEpisodeList(botId: string | null, filter: WickEpisodeFilter) {
  const [state, setState] = useState<EpisodeListState>(INITIAL);

  const fetchPage = useCallback(
    (cursor: string | null) => {
      if (!botId) return;
      const token = resourceCoordinator.begin(LIST_KEY, botId);
      const isFirst = cursor === null;
      setState((s) =>
        isFirst ? { ...INITIAL } : { ...s, status: 'more', error: null, errorOnMore: false },
      );
      wickApi
        .listEpisodes(botId, filter, { cursor: cursor ?? undefined, limit: PAGE_SIZE }, { signal: token.signal })
        .then((res) => {
          if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
            return;
          }
          setState((s) => {
            const base = isFirst ? [] : s.items;
            const seen = new Set(base.map((r) => r.episode_id));
            return {
              items: [...base, ...res.items.filter((r) => !seen.has(r.episode_id))],
              total: res.total,
              cursor: res.next_cursor,
              status: 'ready',
              error: null,
              errorOnMore: false,
            };
          });
        })
        .catch((err: unknown) => {
          if (isAbortError(err) || !resourceCoordinator.isCurrent(token)) return;
          setState((s) => ({ ...s, status: 'error', error: messageOf(err), errorOnMore: !isFirst }));
        });
    },
    [botId, filter],
  );

  useEffect(() => {
    fetchPage(null);
    return () => resourceCoordinator.abort(LIST_KEY);
  }, [fetchPage]);

  const reload = useCallback(() => fetchPage(null), [fetchPage]);
  const loadMore = useCallback(() => {
    if (state.cursor) fetchPage(state.cursor);
  }, [fetchPage, state.cursor]);

  return { ...state, reload, loadMore };
}
