import { botFetch } from './client';
import type {
  AvailablePairsResponse,
  BackgroundTaskStatus,
  BacktestHistoryEntry,
  BacktestMarketChange,
  BacktestRequest,
  BacktestResponse,
  BalancesResponse,
  BgJobStarted,
  BlacklistResponse,
  CountResponse,
  CreateLockPayload,
  DailyWeeklyMonthlyResponse,
  DeleteTradeResponse,
  DownloadDataPayload,
  EntryTagStat,
  ExchangeInfo,
  ExitReasonStat,
  ForceEnterPayload,
  ForceExitPayload,
  HealthResponse,
  LocksResponse,
  LogsResponse,
  LookaheadAnalysisRequest,
  LookaheadAnalysisResponse,
  MarketResponse,
  MixTagStat,
  PairCandlesRequest,
  PairHistory,
  PairHistoryRequest,
  PairlistSpec,
  PairlistsEvaluatePayload,
  PerformanceEntry,
  PingResponse,
  PlotConfig,
  ProfitAllResponse,
  ProfitSummary,
  RecursiveAnalysisRequest,
  RecursiveAnalysisResponse,
  ResultMsg,
  ShowConfig,
  StatsResponse,
  StatusMsg,
  StrategyDetailResponse,
  SysInfo,
  TradeCustomData,
  TradeListResponse,
  TradeSchema,
  UIVersionResponse,
  VersionResponse,
  WalletHistoryResponse,
  WhitelistEvaluateResponse,
  WhitelistResponse,
} from './types';

export interface RequestOpts {
  signal?: AbortSignal;
  timeoutMs?: number;
}

export const freqtradeApi = {
  // --- Public & System ---
  ping: (botId: string, opts?: RequestOpts) =>
    botFetch<PingResponse>(botId, '/ping', { skipAuth: true, ...opts }),

  /** Root-mounted GET ${botOrigin}/ui_version (NOT /api/v1/ui_version) */
  uiVersion: (botId: string, opts?: RequestOpts) =>
    botFetch<UIVersionResponse>(botId, '/ui_version', { rawPath: true, skipAuth: true, ...opts }),

  version: (botId: string, opts?: RequestOpts) =>
    botFetch<VersionResponse>(botId, '/version', opts),

  showConfig: (botId: string, opts?: RequestOpts) =>
    botFetch<ShowConfig>(botId, '/show_config', opts),

  logs: (botId: string, limit?: number, opts?: RequestOpts) =>
    botFetch<LogsResponse>(botId, '/logs', { query: { limit }, ...opts }),

  sysinfo: (botId: string, opts?: RequestOpts) =>
    botFetch<SysInfo>(botId, '/sysinfo', opts),

  health: (botId: string, opts?: RequestOpts) =>
    botFetch<HealthResponse>(botId, '/health', opts),

  // --- Dashboard & Portfolio ---
  balance: (botId: string, opts?: RequestOpts) =>
    botFetch<BalancesResponse>(botId, '/balance', opts),

  historicBalance: (botId: string, opts?: RequestOpts) =>
    botFetch<WalletHistoryResponse>(botId, '/historic_balance', opts),

  count: (botId: string, opts?: RequestOpts) =>
    botFetch<CountResponse>(botId, '/count', opts),

  profit: (botId: string, opts?: RequestOpts) =>
    botFetch<ProfitSummary>(botId, '/profit', opts),

  profitAll: (botId: string, opts?: RequestOpts) =>
    botFetch<ProfitAllResponse>(botId, '/profit_all', opts),

  daily: (botId: string, timescale?: number, opts?: RequestOpts) =>
    botFetch<DailyWeeklyMonthlyResponse>(botId, '/daily', { query: { timescale }, ...opts }),

  weekly: (botId: string, timescale?: number, opts?: RequestOpts) =>
    botFetch<DailyWeeklyMonthlyResponse>(botId, '/weekly', { query: { timescale }, ...opts }),

  monthly: (botId: string, timescale?: number, opts?: RequestOpts) =>
    botFetch<DailyWeeklyMonthlyResponse>(botId, '/monthly', { query: { timescale }, ...opts }),

  performance: (botId: string, opts?: RequestOpts) =>
    botFetch<PerformanceEntry[]>(botId, '/performance', opts),

  entries: (botId: string, pair?: string, opts?: RequestOpts) =>
    botFetch<EntryTagStat[]>(botId, '/entries', { query: { pair }, ...opts }),

  exits: (botId: string, pair?: string, opts?: RequestOpts) =>
    botFetch<ExitReasonStat[]>(botId, '/exits', { query: { pair }, ...opts }),

  mixTags: (botId: string, pair?: string, opts?: RequestOpts) =>
    botFetch<MixTagStat[]>(botId, '/mix_tags', { query: { pair }, ...opts }),

  stats: (botId: string, opts?: RequestOpts) =>
    botFetch<StatsResponse>(botId, '/stats', opts),

  // --- Bot Control & Trades ---
  start: (botId: string, opts?: RequestOpts) =>
    botFetch<StatusMsg>(botId, '/start', { method: 'POST', ...opts }),

  stop: (botId: string, opts?: RequestOpts) =>
    botFetch<StatusMsg>(botId, '/stop', { method: 'POST', ...opts }),

  pause: (botId: string, opts?: RequestOpts) =>
    botFetch<StatusMsg>(botId, '/pause', { method: 'POST', ...opts }),

  reloadConfig: (botId: string, opts?: RequestOpts) =>
    botFetch<StatusMsg>(botId, '/reload_config', { method: 'POST', ...opts }),

  status: (botId: string, opts?: RequestOpts) =>
    botFetch<TradeSchema[]>(botId, '/status', opts),

  trades: (
    botId: string,
    params: { limit?: number; offset?: number; order_by_id?: boolean } = {},
    opts?: RequestOpts,
  ) =>
    botFetch<TradeListResponse>(botId, '/trades', {
      query: {
        limit: params.limit ?? 50,
        offset: params.offset ?? 0,
        order_by_id: params.order_by_id ?? false,
      },
      ...opts,
    }),

  tradeDetail: (botId: string, tradeId: number, opts?: RequestOpts) =>
    botFetch<TradeSchema>(botId, `/trade/${tradeId}`, opts),

  deleteTrade: (botId: string, tradeId: number, opts?: RequestOpts) =>
    botFetch<DeleteTradeResponse>(botId, `/trades/${tradeId}`, { method: 'DELETE', ...opts }),

  cancelOpenOrder: (botId: string, tradeId: number, opts?: RequestOpts) =>
    botFetch<TradeSchema>(botId, `/trades/${tradeId}/open-order`, { method: 'DELETE', ...opts }),

  reloadTrade: (botId: string, tradeId: number, opts?: RequestOpts) =>
    botFetch<TradeSchema>(botId, `/trades/${tradeId}/reload`, { method: 'POST', ...opts }),

  openTradesCustomData: (
    botId: string,
    params: { key?: string; limit?: number; offset?: number } = {},
    opts?: RequestOpts,
  ) =>
    botFetch<TradeCustomData[]>(botId, '/trades/open/custom-data', { query: params, ...opts }),

  tradeCustomData: (botId: string, tradeId: number, key?: string, opts?: RequestOpts) =>
    botFetch<TradeCustomData[]>(botId, `/trades/${tradeId}/custom-data`, {
      query: { key },
      ...opts,
    }),

  forceEnter: (botId: string, payload: ForceEnterPayload, opts?: RequestOpts) =>
    botFetch<TradeSchema | StatusMsg>(botId, '/forceenter', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  forceExit: (botId: string, payload: ForceExitPayload, opts?: RequestOpts) =>
    botFetch<ResultMsg>(botId, '/forceexit', { method: 'POST', body: payload, ...opts }),

  // --- Locks & Pairlists ---
  locks: (botId: string, opts?: RequestOpts) =>
    botFetch<LocksResponse>(botId, '/locks', opts),

  createLocks: (botId: string, payload: CreateLockPayload[], opts?: RequestOpts) =>
    botFetch<LocksResponse>(botId, '/locks', { method: 'POST', body: payload, ...opts }),

  deleteLock: (botId: string, lockId: number, opts?: RequestOpts) =>
    botFetch<LocksResponse>(botId, `/locks/${lockId}`, { method: 'DELETE', ...opts }),

  deleteLockByFilter: (botId: string, payload: { lockid?: number; pair?: string }, opts?: RequestOpts) =>
    botFetch<LocksResponse>(botId, '/locks/delete', { method: 'POST', body: payload, ...opts }),

  whitelist: (botId: string, opts?: RequestOpts) =>
    botFetch<WhitelistResponse>(botId, '/whitelist', opts),

  blacklist: (botId: string, opts?: RequestOpts) =>
    botFetch<BlacklistResponse>(botId, '/blacklist', opts),

  addBlacklist: (botId: string, pairs: string[], opts?: RequestOpts) =>
    botFetch<BlacklistResponse>(botId, '/blacklist', {
      method: 'POST',
      body: { blacklist: pairs },
      ...opts,
    }),

  deleteBlacklist: (botId: string, pairs: string[], opts?: RequestOpts) =>
    botFetch<BlacklistResponse>(botId, '/blacklist', {
      method: 'DELETE',
      query: { pairs_to_delete: pairs },
      ...opts,
    }),

  // --- Candles, Plot Config, History ---
  pairCandles: (botId: string, payload: PairCandlesRequest, opts?: RequestOpts) =>
    botFetch<PairHistory>(botId, '/pair_candles', { method: 'POST', body: payload, ...opts }),

  plotConfig: (botId: string, strategy?: string, opts?: RequestOpts) =>
    botFetch<PlotConfig>(botId, '/plot_config', { query: { strategy }, ...opts }),

  pairHistory: (botId: string, payload: PairHistoryRequest, opts?: RequestOpts) =>
    botFetch<PairHistory>(botId, '/pair_history', {
      method: 'POST',
      body: payload,
      timeoutMs: opts?.timeoutMs ?? 60_000,
      signal: opts?.signal,
    }),

  // --- Background Jobs ---
  backgroundJobs: (botId: string, opts?: RequestOpts) =>
    botFetch<BackgroundTaskStatus[]>(botId, '/background', opts),

  backgroundJob: (botId: string, jobId: string, opts?: RequestOpts) =>
    botFetch<BackgroundTaskStatus>(botId, `/background/${encodeURIComponent(jobId)}`, opts),

  clearBackgroundJobs: (botId: string, opts?: RequestOpts) =>
    botFetch<BackgroundTaskStatus[]>(botId, '/background/clear', { method: 'DELETE', ...opts }),

  deleteBackgroundJob: (botId: string, jobId: string, opts?: RequestOpts) =>
    botFetch<BackgroundTaskStatus>(botId, `/background/${encodeURIComponent(jobId)}`, {
      method: 'DELETE',
      ...opts,
    }),

  // --- Backtesting & History ---
  startBacktest: (botId: string, payload: BacktestRequest, opts?: RequestOpts) =>
    botFetch<BacktestResponse>(botId, '/backtest', { method: 'POST', body: payload, ...opts }),

  getBacktest: (botId: string, opts?: RequestOpts) =>
    botFetch<BacktestResponse>(botId, '/backtest', opts),

  resetBacktest: (botId: string, opts?: RequestOpts) =>
    botFetch<BacktestResponse>(botId, '/backtest', { method: 'DELETE', ...opts }),

  abortBacktest: (botId: string, opts?: RequestOpts) =>
    botFetch<BacktestResponse>(botId, '/backtest/abort', opts),

  backtestHistory: (botId: string, opts?: RequestOpts) =>
    botFetch<BacktestHistoryEntry[]>(botId, '/backtest/history', opts),

  backtestHistoryResult: (
    botId: string,
    filename: string,
    strategy: string,
    opts?: RequestOpts,
  ) =>
    botFetch<BacktestResponse>(botId, '/backtest/history/result', {
      query: { filename, strategy },
      timeoutMs: opts?.timeoutMs ?? 30_000,
      signal: opts?.signal,
    }),

  deleteBacktestHistory: (botId: string, file: string, opts?: RequestOpts) =>
    botFetch<BacktestHistoryEntry[]>(botId, `/backtest/history/${encodeURIComponent(file)}`, {
      method: 'DELETE',
      ...opts,
    }),

  patchBacktestNotes: (
    botId: string,
    file: string,
    strategy: string,
    notes: string,
    opts?: RequestOpts,
  ) =>
    botFetch<BacktestHistoryEntry[]>(botId, `/backtest/history/${encodeURIComponent(file)}`, {
      method: 'PATCH',
      body: { strategy, notes },
      ...opts,
    }),

  backtestMarketChange: (botId: string, file: string, opts?: RequestOpts) =>
    botFetch<BacktestMarketChange>(
      botId,
      `/backtest/history/${encodeURIComponent(file)}/market_change`,
      opts,
    ),

  backtestWallet: (botId: string, file: string, strategy: string, opts?: RequestOpts) =>
    botFetch<WalletHistoryResponse>(
      botId,
      `/backtest/history/${encodeURIComponent(file)}/${encodeURIComponent(strategy)}/wallet`,
      opts,
    ),

  backtestPairHistory: (
    botId: string,
    file: string,
    strategy: string,
    payload: { pair: string; columns?: string[]; timerange?: string },
    opts?: RequestOpts,
  ) =>
    botFetch<PairHistory>(
      botId,
      `/backtest/history/${encodeURIComponent(file)}/${encodeURIComponent(strategy)}/pair_history`,
      {
        method: 'POST',
        body: payload,
        timeoutMs: opts?.timeoutMs ?? 60_000,
        signal: opts?.signal,
      },
    ),

  // --- Discovery, Analysis, Pairlist Lab, Download Data ---
  strategies: (botId: string, opts?: RequestOpts) =>
    botFetch<{ strategies: string[] }>(botId, '/strategies', opts),

  strategyDetail: (botId: string, strategy: string, opts?: RequestOpts) =>
    botFetch<StrategyDetailResponse>(botId, `/strategy/${encodeURIComponent(strategy)}`, opts),

  freqaiModels: (botId: string, opts?: RequestOpts) =>
    botFetch<{ freqaimodels: string[] }>(botId, '/freqaimodels', opts),

  hyperoptLoss: (botId: string, opts?: RequestOpts) =>
    botFetch<{ loss_functions: Array<{ name: string; description: string }> }>(
      botId,
      '/hyperoptloss',
      opts,
    ),

  exchanges: (botId: string, opts?: RequestOpts) =>
    botFetch<{ exchanges: ExchangeInfo[] }>(botId, '/exchanges', opts),

  markets: (
    botId: string,
    query?: {
      base?: string;
      quote?: string;
      include_inactive?: boolean;
      exchange?: string;
      trading_mode?: string;
      margin_mode?: string;
    },
    opts?: RequestOpts,
  ) => botFetch<MarketResponse>(botId, '/markets', { query, ...opts }),

  availablePairs: (
    botId: string,
    query?: { timeframe?: string; stake_currency?: string; candletype?: string },
    opts?: RequestOpts,
  ) => botFetch<AvailablePairsResponse>(botId, '/available_pairs', { query, ...opts }),

  downloadData: (botId: string, payload: DownloadDataPayload, opts?: RequestOpts) =>
    botFetch<BgJobStarted>(botId, '/download_data', { method: 'POST', body: payload, ...opts }),

  availablePairlists: (botId: string, opts?: RequestOpts) =>
    botFetch<{ pairlists: PairlistSpec[] }>(botId, '/pairlists/available', opts),

  evaluatePairlists: (botId: string, payload: PairlistsEvaluatePayload, opts?: RequestOpts) =>
    botFetch<BgJobStarted>(botId, '/pairlists/evaluate', { method: 'POST', body: payload, ...opts }),

  getPairlistEvaluation: (botId: string, jobId: string, opts?: RequestOpts) =>
    botFetch<WhitelistEvaluateResponse>(
      botId,
      `/pairlists/evaluate/${encodeURIComponent(jobId)}`,
      opts,
    ),

  startLookaheadAnalysis: (
    botId: string,
    payload: LookaheadAnalysisRequest,
    opts?: RequestOpts,
  ) =>
    botFetch<BgJobStarted>(botId, '/lookahead_analysis', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  getLookaheadAnalysis: (botId: string, jobId: string, opts?: RequestOpts) =>
    botFetch<LookaheadAnalysisResponse>(
      botId,
      `/lookahead_analysis/${encodeURIComponent(jobId)}`,
      opts,
    ),

  startRecursiveAnalysis: (
    botId: string,
    payload: RecursiveAnalysisRequest,
    opts?: RequestOpts,
  ) =>
    botFetch<BgJobStarted>(botId, '/recursive_analysis', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  getRecursiveAnalysis: (botId: string, jobId: string, opts?: RequestOpts) =>
    botFetch<RecursiveAnalysisResponse>(
      botId,
      `/recursive_analysis/${encodeURIComponent(jobId)}`,
      opts,
    ),
};
