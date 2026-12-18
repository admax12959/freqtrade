import { botFetch } from './client';
import type { RequestOpts } from './freqtradeApi';
import type {
  WickAdmissionRequest,
  WickAdmissionResponse,
  WickCancelRequest,
  WickCancelResponse,
  WickEpisodeDetail,
  WickEpisodeFilter,
  WickEpisodeList,
  WickEventsPage,
  WickHaltRequest,
  WickHaltResponse,
  WickReplayRequest,
  WickReplayResult,
  WickSnapshotFrame,
  WickStatus,
} from './wickTypes';

type Query = Record<string, string | number | boolean | string[] | null | undefined>;

export function filterToQuery(filter: WickEpisodeFilter): Query {
  return {
    symbol: filter.symbol,
    regime: filter.regime,
    outcome: filter.outcome,
    mode: filter.mode,
    from_ms: filter.from_ms,
    to_ms: filter.to_ms,
  };
}

export const wickApi = {
  getStatus: (botId: string, opts?: RequestOpts) =>
    botFetch<WickStatus>(botId, '/wick/status', opts),

  getSnapshot: (botId: string, opts?: RequestOpts) =>
    botFetch<WickSnapshotFrame>(botId, '/wick/snapshot', opts),

  getEvents: (botId: string, afterSeq: number, limit = 500, opts?: RequestOpts) =>
    botFetch<WickEventsPage>(botId, '/wick/events', {
      query: { after_seq: afterSeq, limit },
      ...opts,
    }),

  setAdmission: (botId: string, payload: WickAdmissionRequest, opts?: RequestOpts) =>
    botFetch<WickAdmissionResponse>(botId, '/wick/admission', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  haltOrResume: (botId: string, payload: WickHaltRequest, opts?: RequestOpts) =>
    botFetch<WickHaltResponse>(botId, '/wick/halt', { method: 'POST', body: payload, ...opts }),

  cancelOrders: (botId: string, payload: WickCancelRequest, opts?: RequestOpts) =>
    botFetch<WickCancelResponse>(botId, '/wick/cancel', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  listEpisodes: (
    botId: string,
    filter: WickEpisodeFilter,
    page: { cursor?: string | null; limit?: number },
    opts?: RequestOpts,
  ) =>
    botFetch<WickEpisodeList>(botId, '/wick/episodes', {
      query: { ...filterToQuery(filter), cursor: page.cursor, limit: page.limit ?? 100 },
      ...opts,
    }),

  getEpisode: (botId: string, episodeId: string, opts?: RequestOpts) =>
    botFetch<WickEpisodeDetail>(botId, '/wick/episodes/by-id', {
      query: { episode_id: episodeId },
      ...opts,
    }),

  /** Returns the NDJSON body: a header line followed by one decision snapshot per line. */
  exportEpisodes: (botId: string, filter: WickEpisodeFilter, opts?: RequestOpts) =>
    botFetch<string>(botId, '/wick/exports', {
      method: 'POST',
      body: { filter },
      responseType: 'text',
      timeoutMs: 120_000,
      ...opts,
    }),

  replayEpisodes: (botId: string, payload: WickReplayRequest, opts?: RequestOpts) =>
    botFetch<WickReplayResult>(botId, '/wick/replays', {
      method: 'POST',
      body: payload,
      timeoutMs: 120_000,
      ...opts,
    }),
};
