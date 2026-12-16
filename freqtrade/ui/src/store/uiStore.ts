import { create } from 'zustand';
import { persist } from 'zustand/middleware';
import type { PlotConfig } from '@/core/api/types';

export type AppLocale = 'zh-CN' | 'en';
export type TradeLayoutPreset = 'split' | 'table' | 'chart';

export interface UiStoreState {
  locale: AppLocale;
  tradeLayout: TradeLayoutPreset;
  autoRefreshMs: number;
  llmLogsAutoRefresh: boolean;
  customPlotConfigs: Record<string, PlotConfig>;
  setLocale: (locale: AppLocale) => void;
  setTradeLayout: (layout: TradeLayoutPreset) => void;
  setAutoRefreshMs: (ms: number) => void;
  setLlmLogsAutoRefresh: (enabled: boolean) => void;
  savePlotConfig: (name: string, config: PlotConfig) => void;
  deletePlotConfig: (name: string) => void;
}

export const useUiStore = create<UiStoreState>()(
  persist(
    (set) => ({
      locale: 'zh-CN',
      tradeLayout: 'split',
      autoRefreshMs: 10_000,
      llmLogsAutoRefresh: false,
      customPlotConfigs: {},
      setLocale: (locale) => set({ locale }),
      setTradeLayout: (tradeLayout) => set({ tradeLayout }),
      setAutoRefreshMs: (autoRefreshMs) => set({ autoRefreshMs: Math.max(2_000, autoRefreshMs) }),
      setLlmLogsAutoRefresh: (llmLogsAutoRefresh) => set({ llmLogsAutoRefresh }),
      savePlotConfig: (name, config) =>
        set((state) => ({
          customPlotConfigs: { ...state.customPlotConfigs, [name]: config },
        })),
      deletePlotConfig: (name) =>
        set((state) => {
          const next = { ...state.customPlotConfigs };
          delete next[name];
          return { customPlotConfigs: next };
        }),
    }),
    {
      name: 'freqtrade-ui-prefs-v1',
    },
  ),
);
