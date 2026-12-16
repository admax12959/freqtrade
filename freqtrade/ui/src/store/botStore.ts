import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import { notifications } from '@mantine/notifications';
import { authCoordinator, normalizeBaseUrl } from '@/core/api/authCoordinator';
import { configureApiClient, loginWithCredentials } from '@/core/api/client';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  BackgroundTaskStatus,
  BotAuthMode,
  BotProfile,
  BotRunMode,
  BotWsStatus,
  LockModel,
  PairHistory,
  ShowConfig,
  TradeSchema,
  WsAnalyzedDfPayload,
  WsServerMessage,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { botWsManager } from '@/core/ws/BotWsManager';
import {
  makeDfBufferKey,
  mergeAnalyzedDataFrame,
  pairHistoryToBufferEntry,
  type CandleBufferEntry,
} from '@/core/ws/dfPatcher';
import { useLlmStore } from '@/store/llmStore';
import { useUiStore } from '@/store/uiStore';

const WS_EVENT_LABELS: Record<string, { zh: string; en: string }> = {
  entry_fill: { zh: '建仓成交', en: 'entry_fill' },
  exit_fill: { zh: '平仓成交', en: 'exit_fill' },
  entry: { zh: '建仓委托', en: 'entry' },
  entry_cancel: { zh: '建仓撤单', en: 'entry_cancel' },
  exit: { zh: '平仓委托', en: 'exit' },
  exit_cancel: { zh: '平仓撤单', en: 'exit_cancel' },
  liquidation_warning: { zh: '强平预警', en: 'liquidation_warning' },
  warning: { zh: '运行警告', en: 'warning' },
  exception: { zh: '系统异常', en: 'exception' },
  protection_trigger: { zh: '交易对风控熔断', en: 'protection_trigger' },
  protection_trigger_global: { zh: '全局风控熔断', en: 'protection_trigger_global' },
  strategy_msg: { zh: '策略通知', en: 'strategy_msg' },
  startup: { zh: '节点启动', en: 'startup' },
  status: { zh: '状态更新', en: 'status' },
};

function formatWsEventLabel(eventType: string, isZh: boolean): string {
  const entry = WS_EVENT_LABELS[eventType];
  if (!entry) {
    return eventType;
  }
  return isZh ? `${entry.zh} (${entry.en})` : entry.en;
}

function formatBotDisplayName(botName: string, isZh: boolean): string {
  if (isZh && botName === 'Local Bot') {
    return '本地节点 (Local Bot)';
  }
  if (!isZh && botName === '本地节点') {
    return 'Local Bot';
  }
  return botName;
}

export interface TradeFillPulse {
  seq: number;
  tradeId?: number;
  pair?: string;
  polarity: 'gain' | 'loss' | 'neutral';
  eventType: string;
  ts: number;
}

export interface BotRuntimeState {
  online: boolean;
  bootstrapping: boolean;
  wsStatus: BotWsStatus;
  runMode: BotRunMode;
  botState: string;
  showConfig: ShowConfig | null;
  version: string | null;
  uiVersion: string | null;
  openTrades: TradeSchema[];
  whitelist: string[];
  locks: LockModel[];
  activeBgJobs: BackgroundTaskStatus[];
  candlesByKey: Record<string, CandleBufferEntry>;
  lastFillPulse: TradeFillPulse | null;
  lastError: string | null;
  lastSyncTs: number | null;
}

export function createEmptyBotRuntime(): BotRuntimeState {
  return {
    online: false,
    bootstrapping: false,
    wsStatus: 'disconnected',
    runMode: 'unknown',
    botState: 'unknown',
    showConfig: null,
    version: null,
    uiVersion: null,
    openTrades: [],
    whitelist: [],
    locks: [],
    activeBgJobs: [],
    candlesByKey: {},
    lastFillPulse: null,
    lastError: null,
    lastSyncTs: null,
  };
}

function parseRunMode(raw?: string | null): BotRunMode {
  if (!raw) {
    return 'unknown';
  }
  const normalized = raw.toLowerCase();
  if (normalized === 'live') {
    return 'live';
  }
  if (normalized === 'dry_run') {
    return 'dry_run';
  }
  if (normalized === 'webserver') {
    return 'webserver';
  }
  if (normalized === 'backtest') {
    return 'backtest';
  }
  return 'unknown';
}

let fillSeqCounter = 0;

export interface BotStoreState {
  bots: BotProfile[];
  activeBotId: string | null;
  runtimeByBot: Record<string, BotRuntimeState>;

  addOrUpdateBot: (profile: BotProfile) => void;
  removeBot: (botId: string) => void;
  selectBot: (botId: string) => void;
  setAccessToken: (botId: string, accessToken: string) => void;
  clearTokens: (botId: string) => void;

  loginBot: (params: {
    id?: string;
    name: string;
    baseUrl: string;
    username: string;
    password: string;
    authMode?: BotAuthMode;
    wsToken?: string;
    autoConnectWs?: boolean;
  }) => Promise<BotProfile>;
  logoutBot: (botId: string) => void;

  bootstrapBot: (botId: string) => Promise<void>;
  refreshLiveSnapshot: (botId: string) => Promise<void>;
  setOpenTrades: (botId: string, trades: TradeSchema[]) => void;
  setLocks: (botId: string, locks: LockModel[]) => void;
  setWhitelist: (botId: string, whitelist: string[]) => void;
  setBackgroundJobs: (botId: string, jobs: BackgroundTaskStatus[]) => void;
  setCandleHistory: (botId: string, history: PairHistory) => void;
  setWsStatus: (botId: string, status: BotWsStatus) => void;
  handleWsMessage: (botId: string, message: WsServerMessage) => void;
}

export const useBotStore = create<BotStoreState>()(
  persist(
    (set, get) => ({
      bots: [],
      activeBotId: null,
      runtimeByBot: {},

      addOrUpdateBot: (profile) =>
        set((state) => {
          const normalized: BotProfile = {
            ...profile,
            baseUrl: normalizeBaseUrl(profile.baseUrl),
          };
          const exists = state.bots.some((b) => b.id === normalized.id);
          const bots = exists
            ? state.bots.map((b) => (b.id === normalized.id ? normalized : b))
            : [...state.bots, normalized];
          return {
            bots,
            activeBotId: state.activeBotId ?? normalized.id,
            runtimeByBot: state.runtimeByBot[normalized.id]
              ? state.runtimeByBot
              : { ...state.runtimeByBot, [normalized.id]: createEmptyBotRuntime() },
          };
        }),

      removeBot: (botId) => {
        botWsManager.disconnect(botId);
        resourceCoordinator.abort(`bootstrap:${botId}`);
        resourceCoordinator.abort(`snapshot:${botId}`);
        useLlmStore.getState().clearBotLlmState(botId);
        set((state) => {
          const bots = state.bots.filter((b) => b.id !== botId);
          const nextRuntime = { ...state.runtimeByBot };
          delete nextRuntime[botId];
          const activeBotId =
            state.activeBotId === botId
              ? (bots.find((b) => isBotAuthenticated(b))?.id ?? bots[0]?.id ?? null)
              : state.activeBotId;
          return { bots, activeBotId, runtimeByBot: nextRuntime };
        });
      },

      selectBot: (botId) => {
        const target = get().bots.find((b) => b.id === botId);
        if (!target) {
          return;
        }
        if (get().activeBotId === botId) {
          void get().bootstrapBot(botId);
          return;
        }
        set({ activeBotId: botId });
      },

      setAccessToken: (botId, accessToken) =>
        set((state) => ({
          bots: state.bots.map((b) => (b.id === botId ? { ...b, accessToken } : b)),
        })),

      clearTokens: (botId) =>
        set((state) => ({
          bots: state.bots.map((b) =>
            b.id === botId
              ? { ...b, accessToken: undefined, refreshToken: undefined }
              : b,
          ),
        })),

      loginBot: async (params) => {
        const baseUrl = normalizeBaseUrl(params.baseUrl);
        const authMode: BotAuthMode = params.authMode ?? 'jwt';
        const id = params.id ?? `bot-${Date.now().toString(36)}`;

        let accessToken: string | undefined;
        let refreshToken: string | undefined;

        if (authMode === 'jwt') {
          const tokens = await loginWithCredentials(baseUrl, params.username, params.password);
          accessToken = tokens.access_token;
          refreshToken = tokens.refresh_token;
        }

        const profile: BotProfile = {
          id,
          name: params.name.trim() || (baseUrl || 'Local Freqtrade'),
          baseUrl,
          authMode,
          username: params.username,
          basicPassword: authMode === 'basic' ? params.password : undefined,
          accessToken,
          refreshToken,
          wsToken: params.wsToken?.trim() || undefined,
          autoConnectWs: params.autoConnectWs ?? true,
        };

        const prevActiveId = get().activeBotId;
        get().addOrUpdateBot(profile);
        set({ activeBotId: profile.id });

        if (authMode === 'basic') {
          // Verify credentials immediately against show_config
          try {
            await freqtradeApi.showConfig(profile.id);
          } catch (err) {
            get().removeBot(profile.id);
            throw err;
          }
        }

        if (prevActiveId === profile.id) {
          void get().bootstrapBot(profile.id);
        }
        return profile;
      },

      logoutBot: (botId) => {
        botWsManager.disconnect(botId);
        resourceCoordinator.abort(`bootstrap:${botId}`);
        resourceCoordinator.abort(`snapshot:${botId}`);
        useLlmStore.getState().clearBotLlmState(botId);
        get().clearTokens(botId);
        set((state) => {
          const nextBots = state.bots.map((b) =>
            b.id === botId ? { ...b, basicPassword: undefined } : b,
          );
          const nextActiveBotId =
            state.activeBotId === botId
              ? (nextBots.find((b) => b.id !== botId && isBotAuthenticated(b))?.id ?? null)
              : state.activeBotId;
          return {
            bots: nextBots,
            activeBotId: nextActiveBotId,
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: createEmptyBotRuntime(),
            },
          };
        });
      },

      bootstrapBot: async (botId) => {
        const bot = get().bots.find((b) => b.id === botId);
        if (!bot || !isBotAuthenticated(bot)) {
          return;
        }
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              bootstrapping: true,
              lastError: null,
            },
          },
        }));

        const token = resourceCoordinator.begin(`bootstrap:${botId}`, botId);
        try {
          const [cfgRes, uiVerRes] = await Promise.allSettled([
            freqtradeApi.showConfig(botId, { signal: token.signal }),
            freqtradeApi.uiVersion(botId, { signal: token.signal }),
          ]);

          if (!resourceCoordinator.isCurrent(token)) {
            return;
          }
          const latestBot = get().bots.find((b) => b.id === botId);
          if (!isBotAuthenticated(latestBot)) {
            return;
          }

          if (cfgRes.status === 'rejected') {
            throw cfgRes.reason;
          }

          const showConfig = cfgRes.value;
          const runMode = parseRunMode(showConfig.runmode);
          const uiVersion = uiVerRes.status === 'fulfilled' ? uiVerRes.value.version : null;

          set((state) => ({
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                online: true,
                bootstrapping: false,
                showConfig,
                version: showConfig.version,
                uiVersion,
                runMode,
                botState: showConfig.state || 'unknown',
                lastError: null,
                lastSyncTs: Date.now(),
              },
            },
          }));

          await get().refreshLiveSnapshot(botId);

          const postSnapshotBot = get().bots.find((b) => b.id === botId);
          if (!resourceCoordinator.isCurrent(token) || !isBotAuthenticated(postSnapshotBot)) {
            return;
          }

          if (runMode === 'live' || runMode === 'dry_run') {
            botWsManager.connect(botId);
          } else {
            botWsManager.disconnect(botId, 'disabled');
          }
        } catch (err) {
          if (!resourceCoordinator.isCurrent(token)) {
            return;
          }
          const message = err instanceof Error ? err.message : String(err);
          set((state) => ({
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                online: false,
                bootstrapping: false,
                lastError: message,
              },
            },
          }));
        }
      },

      refreshLiveSnapshot: async (botId) => {
        const rt = get().runtimeByBot[botId];
        const runMode = rt?.runMode ?? 'unknown';
        const token = resourceCoordinator.begin(`snapshot:${botId}`, botId);

        if (runMode === 'webserver') {
          const jobsRes = await Promise.allSettled([
            freqtradeApi.backgroundJobs(botId, { signal: token.signal }),
          ]);
          if (!resourceCoordinator.isCurrent(token)) {
            return;
          }
          const jobsResult = jobsRes[0];
          if (jobsResult.status === 'fulfilled') {
            const activeBgJobs = jobsResult.value;
            set((state) => ({
              runtimeByBot: {
                ...state.runtimeByBot,
                [botId]: {
                  ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                  activeBgJobs,
                  lastSyncTs: Date.now(),
                },
              },
            }));
          }
          return;
        }

        if (runMode === 'live' || runMode === 'dry_run') {
          const [tradesRes, wlRes, locksRes] = await Promise.allSettled([
            freqtradeApi.status(botId, { signal: token.signal }),
            freqtradeApi.whitelist(botId, { signal: token.signal }),
            freqtradeApi.locks(botId, { signal: token.signal }),
          ]);
          if (!resourceCoordinator.isCurrent(token)) {
            return;
          }
          set((state) => {
            const cur = state.runtimeByBot[botId] ?? createEmptyBotRuntime();
            return {
              runtimeByBot: {
                ...state.runtimeByBot,
                [botId]: {
                  ...cur,
                  online: true,
                  openTrades: tradesRes.status === 'fulfilled' ? tradesRes.value : cur.openTrades,
                  whitelist: wlRes.status === 'fulfilled' ? wlRes.value.whitelist : cur.whitelist,
                  locks: locksRes.status === 'fulfilled' ? locksRes.value.locks : cur.locks,
                  lastSyncTs: Date.now(),
                },
              },
            };
          });
        }
      },

      setOpenTrades: (botId, openTrades) =>
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              openTrades,
              lastSyncTs: Date.now(),
            },
          },
        })),

      setLocks: (botId, locks) =>
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              locks,
            },
          },
        })),

      setWhitelist: (botId, whitelist) =>
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              whitelist,
            },
          },
        })),

      setBackgroundJobs: (botId, activeBgJobs) =>
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              activeBgJobs,
            },
          },
        })),

      setCandleHistory: (botId, history) =>
        set((state) => {
          const cur = state.runtimeByBot[botId] ?? createEmptyBotRuntime();
          const key = makeDfBufferKey(botId, history.pair, history.timeframe);
          return {
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...cur,
                candlesByKey: {
                  ...cur.candlesByKey,
                  [key]: pairHistoryToBufferEntry(botId, history),
                },
              },
            },
          };
        }),

      setWsStatus: (botId, wsStatus) =>
        set((state) => ({
          runtimeByBot: {
            ...state.runtimeByBot,
            [botId]: {
              ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
              wsStatus,
            },
          },
        })),

      handleWsMessage: (botId, msg) => {
        const type = String(msg.type ?? '');
        const botName = get().bots.find((b) => b.id === botId)?.name ?? botId;
        const isZh = useUiStore.getState().locale === 'zh-CN';
        const displayBotName = formatBotDisplayName(botName, isZh);
        const eventLabel = formatWsEventLabel(type, isZh);

        if (type === 'whitelist' && Array.isArray(msg.data)) {
          get().setWhitelist(botId, msg.data.map(String));
          return;
        }

        if (type === 'analyzed_df' && msg.data && typeof msg.data === 'object') {
          const payload = msg.data as WsAnalyzedDfPayload;
          if (Array.isArray(payload.key) && payload.key.length >= 2 && payload.df) {
            const [pair, timeframe] = payload.key;
            const bufferKey = makeDfBufferKey(botId, pair, timeframe);
            set((state) => {
              const cur = state.runtimeByBot[botId] ?? createEmptyBotRuntime();
              const merged = mergeAnalyzedDataFrame(cur.candlesByKey[bufferKey], {
                botId,
                pair,
                timeframe,
                df: payload.df,
              });
              if (!merged) {
                return state;
              }
              return {
                runtimeByBot: {
                  ...state.runtimeByBot,
                  [botId]: {
                    ...cur,
                    candlesByKey: {
                      ...cur.candlesByKey,
                      [bufferKey]: merged,
                    },
                  },
                },
              };
            });
          }
          return;
        }

        if (type === 'new_candle') {
          set((state) => ({
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                lastSyncTs: Date.now(),
              },
            },
          }));
          return;
        }

        if (type === 'status' && typeof msg.status === 'string') {
          set((state) => ({
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                botState: String(msg.status),
              },
            },
          }));
          return;
        }

        const isTradeEvent =
          type === 'entry' ||
          type === 'entry_fill' ||
          type === 'entry_cancel' ||
          type === 'exit' ||
          type === 'exit_fill' ||
          type === 'exit_cancel';

        if (isTradeEvent) {
          const profitRatio = typeof msg.profit_ratio === 'number' ? msg.profit_ratio : null;
          const polarity: 'gain' | 'loss' | 'neutral' =
            type === 'exit_fill' && profitRatio !== null
              ? profitRatio >= 0
                ? 'gain'
                : 'loss'
              : type === 'entry_fill'
                ? 'gain'
                : type.endsWith('_cancel')
                  ? 'loss'
                  : 'neutral';

          const pulse: TradeFillPulse = {
            seq: ++fillSeqCounter,
            tradeId: typeof msg.trade_id === 'number' ? msg.trade_id : undefined,
            pair: typeof msg.pair === 'string' ? msg.pair : undefined,
            polarity,
            eventType: type,
            ts: Date.now(),
          };
          set((state) => ({
            runtimeByBot: {
              ...state.runtimeByBot,
              [botId]: {
                ...(state.runtimeByBot[botId] ?? createEmptyBotRuntime()),
                lastFillPulse: pulse,
              },
            },
          }));

          notifications.show({
            color: polarity === 'gain' ? 'green' : polarity === 'loss' ? 'red' : 'blue',
            title: `${displayBotName} · ${eventLabel}`,
            message: `${typeof msg.pair === 'string' ? msg.pair : ''} ${
              typeof msg.trade_id === 'number' ? `#${msg.trade_id}` : ''
            }`.trim(),
          });
          void get().refreshLiveSnapshot(botId);
          return;
        }

        if (type === 'liquidation_warning') {
          const pair = typeof msg.pair === 'string' ? msg.pair : '';
          const tradeId = typeof msg.trade_id === 'number' ? `#${msg.trade_id}` : '';
          const liqPrice =
            typeof msg.liquidation_price === 'number'
              ? isZh
                ? `强平价 ${msg.liquidation_price}`
                : `Liq ${msg.liquidation_price}`
              : '';
          const remRatio =
            typeof msg.remaining_ratio === 'number'
              ? isZh
                ? `剩余缓冲 ${(msg.remaining_ratio * 100).toFixed(1)}%`
                : `${(msg.remaining_ratio * 100).toFixed(1)}% left`
              : '';
          const summary =
            [pair, tradeId, liqPrice, remRatio].filter(Boolean).join(' · ') || eventLabel;
          notifications.show({
            color: 'red',
            title: `${displayBotName} · ${eventLabel}`,
            message: summary,
          });
          return;
        }

        if (
          type === 'warning' ||
          type === 'exception' ||
          type === 'protection_trigger' ||
          type === 'protection_trigger_global' ||
          type === 'strategy_msg' ||
          type === 'startup'
        ) {
          const text =
            typeof msg.msg === 'string'
              ? msg.msg
              : typeof msg.status === 'string'
                ? msg.status
                : typeof msg.reason === 'string'
                  ? msg.reason
                  : typeof msg.data === 'string'
                    ? msg.data
                    : eventLabel;
          notifications.show({
            color:
              type === 'exception'
                ? 'red'
                : type === 'warning' || type.startsWith('protection_trigger')
                  ? 'yellow'
                  : 'blue',
            title: `${displayBotName} · ${eventLabel}`,
            message: text,
          });
          if (type.startsWith('protection_trigger')) {
            void get().refreshLiveSnapshot(botId);
          }
          if (type === 'warning') {
            void useLlmStore.getState().fetchStatus(botId);
          }
        }
      },
    }),
    {
      name: 'freqtrade-bots-v1',
      partialize: (state) => ({
        bots: state.bots,
        activeBotId: state.activeBotId,
      }),
    },
  ),
);

let bridgeInitialized = false;

export function initBotRuntimeBridge(): void {
  if (bridgeInitialized) {
    return;
  }
  bridgeInitialized = true;

  const getBot = (botId: string) => useBotStore.getState().bots.find((b) => b.id === botId);

  configureApiClient(getBot);

  authCoordinator.configure({
    getBot,
    setAccessToken: (botId, token) => useBotStore.getState().setAccessToken(botId, token),
    clearTokens: (botId) => useBotStore.getState().clearTokens(botId),
    onAuthExpired: (botId) => {
      botWsManager.disconnect(botId, 'disconnected');
    },
  });

  botWsManager.configure({
    getBot,
    getRunMode: (botId) => useBotStore.getState().runtimeByBot[botId]?.runMode ?? 'unknown',
    onStatusChange: (botId, status) => useBotStore.getState().setWsStatus(botId, status),
    onMessage: (botId, message) => useBotStore.getState().handleWsMessage(botId, message),
    onRestFallbackPoll: (botId) => useBotStore.getState().refreshLiveSnapshot(botId),
    pingRest: async (botId) => {
      try {
        await freqtradeApi.ping(botId, { timeoutMs: 5_000 });
        return true;
      } catch {
        return false;
      }
    },
  });
}

export function isBotAuthenticated(bot: BotProfile | undefined): boolean {
  if (!bot) {
    return false;
  }
  if (bot.authMode === 'basic') {
    return Boolean(bot.username && bot.basicPassword !== undefined);
  }
  return Boolean(bot.accessToken || bot.refreshToken);
}
