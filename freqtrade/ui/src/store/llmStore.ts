import { create } from 'zustand';
import { llmApi } from '@/core/api/llmApi';
import type { LLMStatusOut, PromptVersionOut, ProviderOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';

export interface BotLlmState {
  status: LLMStatusOut | null;
  providers: ProviderOut[];
  prompts: PromptVersionOut[];
  loadingStatus: boolean;
  error: string | null;
}

export function createEmptyBotLlmState(): BotLlmState {
  return {
    status: null,
    providers: [],
    prompts: [],
    loadingStatus: false,
    error: null,
  };
}

export interface LlmStoreState {
  byBot: Record<string, BotLlmState>;
  fetchStatus: (botId: string) => Promise<LLMStatusOut | null>;
  fetchProviders: (botId: string) => Promise<ProviderOut[]>;
  fetchPrompts: (botId: string) => Promise<PromptVersionOut[]>;
  setProviders: (botId: string, providers: ProviderOut[]) => void;
  setPrompts: (botId: string, prompts: PromptVersionOut[]) => void;
  setProviderActiveLocal: (botId: string, providerId: string, active: boolean) => void;
  setPromptActiveLocal: (botId: string, promptId: string, active: boolean) => void;
  clearBotLlmState: (botId: string) => void;
}

export const useLlmStore = create<LlmStoreState>()((set) => ({
  byBot: {},

  fetchStatus: async (botId) => {
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          loadingStatus: true,
        },
      },
    }));

    const token = resourceCoordinator.begin(`llm-status:${botId}`, botId);
    try {
      const status = await llmApi.getStatus(botId, { signal: token.signal });
      if (!resourceCoordinator.isCurrent(token)) {
        return null;
      }
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            status,
            loadingStatus: false,
            error: null,
          },
        },
      }));
      return status;
    } catch (err) {
      if (!resourceCoordinator.isCurrent(token)) {
        return null;
      }
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            loadingStatus: false,
            error: err instanceof Error ? err.message : String(err),
          },
        },
      }));
      return null;
    }
  },

  fetchProviders: async (botId) => {
    const token = resourceCoordinator.begin(`llm-providers:${botId}`, botId);
    const resp = await llmApi.listProviders(botId, { signal: token.signal });
    if (resourceCoordinator.isCurrent(token)) {
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            providers: resp.providers,
          },
        },
      }));
    }
    return resp.providers;
  },

  fetchPrompts: async (botId) => {
    const token = resourceCoordinator.begin(`llm-prompts:${botId}`, botId);
    const resp = await llmApi.listPrompts(botId, { signal: token.signal });
    if (resourceCoordinator.isCurrent(token)) {
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            prompts: resp.prompts,
          },
        },
      }));
    }
    return resp.prompts;
  },

  setProviders: (botId, providers) =>
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          providers,
        },
      },
    })),

  setPrompts: (botId, prompts) =>
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          prompts,
        },
      },
    })),

  setProviderActiveLocal: (botId, providerId, active) =>
    set((state) => {
      const cur = state.byBot[botId] ?? createEmptyBotLlmState();
      return {
        byBot: {
          ...state.byBot,
          [botId]: {
            ...cur,
            providers: cur.providers.map((p) =>
              p.id === providerId
                ? { ...p, is_active: active }
                : active
                  ? { ...p, is_active: false }
                  : p,
            ),
          },
        },
      };
    }),

  setPromptActiveLocal: (botId, promptId, active) =>
    set((state) => {
      const cur = state.byBot[botId] ?? createEmptyBotLlmState();
      return {
        byBot: {
          ...state.byBot,
          [botId]: {
            ...cur,
            prompts: cur.prompts.map((p) =>
              p.id === promptId
                ? { ...p, is_active: active }
                : active
                  ? { ...p, is_active: false }
                  : p,
            ),
          },
        },
      };
    }),

  clearBotLlmState: (botId) => {
    for (const prefix of [
      'llm-status',
      'llm-providers',
      'llm-prompts',
      'llm-logs',
      'llm-log-detail',
      'llm-prompt-diff',
      'llm-preview-traces',
      'llm-eval-live',
      'llm-eval-runs',
      'llm-eval-samples',
    ]) {
      resourceCoordinator.abort(`${prefix}:${botId}`);
    }
    set((state) => {
      if (!(botId in state.byBot)) {
        return state;
      }
      const next = { ...state.byBot };
      delete next[botId];
      return { byBot: next };
    });
  },
}));
