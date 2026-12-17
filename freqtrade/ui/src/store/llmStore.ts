import { create } from 'zustand';
import { ApiError } from '@/core/api/client';
import { llmApi } from '@/core/api/llmApi';
import type {
  AgentMode,
  ColdStartStatusOut,
  HaltResumeRequest,
  HaltResumeResponse,
  HeterogeneityStatus,
  LLMRole,
  LLMStatusOut,
  PromptTemplateOut,
  PromptVersionOut,
  ProviderOut,
  StrategyBindingListOut,
  StrategyBindingOut,
  StrategyBindingUpdate,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';

export interface BotLlmBindingsMeta {
  quant_strategy: string | null;
  agent_mode: AgentMode;
  binding_epoch: number;
  heterogeneity_status: HeterogeneityStatus;
  cold_start_status: ColdStartStatusOut | null;
}

export interface BotLlmState {
  status: LLMStatusOut | null;
  providers: ProviderOut[];
  prompts: PromptVersionOut[];
  templates: PromptTemplateOut[];
  bindings: StrategyBindingOut[];
  bindingsMeta: BotLlmBindingsMeta | null;
  selectedStrategy: string | null;
  councilUnsupported: boolean;
  loadingStatus: boolean;
  loadingBindings: boolean;
  loadingTemplates: boolean;
  error: string | null;
}

export function createEmptyBotLlmState(): BotLlmState {
  return {
    status: null,
    providers: [],
    prompts: [],
    templates: [],
    bindings: [],
    bindingsMeta: null,
    selectedStrategy: null,
    councilUnsupported: false,
    loadingStatus: false,
    loadingBindings: false,
    loadingTemplates: false,
    error: null,
  };
}

export function hasCouncilCapability(status: LLMStatusOut | null | undefined): boolean {
  if (!status || typeof status !== 'object') {
    return false;
  }
  return typeof (status as Partial<LLMStatusOut>).agent_mode === 'string';
}

export interface LlmStoreState {
  byBot: Record<string, BotLlmState>;
  haltResumeModalOpen: boolean;
  setHaltResumeModalOpen: (open: boolean) => void;
  setSelectedStrategy: (botId: string, strategy: string | null) => void;
  markCouncilUnsupported: (botId: string, unsupported?: boolean) => void;
  fetchStatus: (botId: string, strategy?: string | null) => Promise<LLMStatusOut | null>;
  fetchProviders: (botId: string) => Promise<ProviderOut[]>;
  fetchPrompts: (botId: string, includeArchived?: boolean) => Promise<PromptVersionOut[]>;
  fetchTemplates: (botId: string) => Promise<PromptTemplateOut[]>;
  fetchBindings: (botId: string, strategy?: string | null) => Promise<StrategyBindingListOut | null>;
  updateAgentMode: (botId: string, agentMode: AgentMode) => Promise<LLMStatusOut>;
  updateBinding: (
    botId: string,
    strategy: string,
    role: LLMRole,
    payload: StrategyBindingUpdate,
  ) => Promise<StrategyBindingOut>;
  resumeHalt: (botId: string, payload: HaltResumeRequest) => Promise<HaltResumeResponse>;
  setProviders: (botId: string, providers: ProviderOut[]) => void;
  setPrompts: (botId: string, prompts: PromptVersionOut[]) => void;
  clearBotLlmState: (botId: string) => void;
}

export const useLlmStore = create<LlmStoreState>()((set, get) => ({
  byBot: {},
  haltResumeModalOpen: false,

  setHaltResumeModalOpen: (open) => set({ haltResumeModalOpen: open }),

  setSelectedStrategy: (botId, strategy) =>
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          selectedStrategy: strategy,
        },
      },
    })),

  markCouncilUnsupported: (botId, unsupported = true) =>
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          councilUnsupported: unsupported,
        },
      },
    })),

  fetchStatus: async (botId, strategy) => {
    const resolvedStrategy =
      strategy !== undefined ? strategy : (get().byBot[botId]?.selectedStrategy ?? null);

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
      const status = await llmApi.getStatus(botId, {
        strategy: resolvedStrategy,
        signal: token.signal,
      });
      if (!resourceCoordinator.isCurrent(token)) {
        return null;
      }
      const supported = hasCouncilCapability(status);
      set((state) => {
        const cur = state.byBot[botId] ?? createEmptyBotLlmState();
        return {
          byBot: {
            ...state.byBot,
            [botId]: {
              ...cur,
              status,
              councilUnsupported: cur.councilUnsupported || !supported,
              loadingStatus: false,
              error: null,
            },
          },
        };
      });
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

  fetchPrompts: async (botId, includeArchived = false) => {
    const token = resourceCoordinator.begin(`llm-prompts:${botId}`, botId);
    const resp = await llmApi.listPrompts(
      botId,
      includeArchived
        ? { signal: token.signal, includeArchived: true }
        : { signal: token.signal },
    );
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

  fetchTemplates: async (botId) => {
    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          loadingTemplates: true,
        },
      },
    }));

    const token = resourceCoordinator.begin(`llm-templates:${botId}`, botId);
    try {
      const resp = await llmApi.listTemplates(botId, { signal: token.signal });
      if (resourceCoordinator.isCurrent(token)) {
        set((state) => ({
          byBot: {
            ...state.byBot,
            [botId]: {
              ...(state.byBot[botId] ?? createEmptyBotLlmState()),
              templates: resp.templates,
              loadingTemplates: false,
            },
          },
        }));
      }
      return resp.templates;
    } catch (err) {
      if (!resourceCoordinator.isCurrent(token)) {
        return [];
      }
      const is404 = err instanceof ApiError && err.status === 404;
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            councilUnsupported: is404 ? true : (state.byBot[botId]?.councilUnsupported ?? false),
            loadingTemplates: false,
          },
        },
      }));
      if (is404) {
        return [];
      }
      throw err;
    }
  },

  fetchBindings: async (botId, strategy) => {
    const curState = get().byBot[botId];
    const resolvedStrategy =
      strategy !== undefined
        ? strategy
        : (curState?.selectedStrategy ?? curState?.status?.active_strategy ?? null);

    set((state) => ({
      byBot: {
        ...state.byBot,
        [botId]: {
          ...(state.byBot[botId] ?? createEmptyBotLlmState()),
          loadingBindings: true,
        },
      },
    }));

    const token = resourceCoordinator.begin(`llm-bindings:${botId}`, botId);
    try {
      const resp = await llmApi.listBindings(botId, resolvedStrategy, { signal: token.signal });
      if (resourceCoordinator.isCurrent(token)) {
        set((state) => ({
          byBot: {
            ...state.byBot,
            [botId]: {
              ...(state.byBot[botId] ?? createEmptyBotLlmState()),
              bindings: resp.bindings,
              bindingsMeta: {
                quant_strategy: resp.quant_strategy,
                agent_mode: resp.agent_mode,
                binding_epoch: resp.binding_epoch,
                heterogeneity_status: resp.heterogeneity_status,
                cold_start_status: resp.cold_start_status ?? null,
              },
              loadingBindings: false,
            },
          },
        }));
      }
      return resp;
    } catch (err) {
      if (!resourceCoordinator.isCurrent(token)) {
        return null;
      }
      const is404 = err instanceof ApiError && err.status === 404;
      set((state) => ({
        byBot: {
          ...state.byBot,
          [botId]: {
            ...(state.byBot[botId] ?? createEmptyBotLlmState()),
            councilUnsupported: is404 ? true : (state.byBot[botId]?.councilUnsupported ?? false),
            loadingBindings: false,
          },
        },
      }));
      if (is404) {
        return null;
      }
      throw err;
    }
  },

  updateAgentMode: async (botId, agentMode) => {
    const selectedStrategy = get().byBot[botId]?.selectedStrategy ?? null;
    try {
      const updated = selectedStrategy
        ? await llmApi.updateConfig(botId, { agent_mode: agentMode }, { strategy: selectedStrategy })
        : await llmApi.updateConfig(botId, { agent_mode: agentMode });
      const refreshed = await get().fetchStatus(botId);
      return refreshed ?? updated;
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        get().markCouncilUnsupported(botId, true);
      }
      throw err;
    }
  },

  updateBinding: async (botId, strategy, role, payload) => {
    try {
      const updated = await llmApi.updateBinding(botId, strategy, role, payload);
      await Promise.all([
        get().fetchStatus(botId, strategy),
        get().fetchBindings(botId, strategy),
      ]);
      return updated;
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        get().markCouncilUnsupported(botId, true);
      }
      throw err;
    }
  },

  resumeHalt: async (botId, payload) => {
    try {
      const resp = await llmApi.resumeHalt(botId, payload);
      await get().fetchStatus(botId);
      return resp;
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        get().markCouncilUnsupported(botId, true);
      }
      throw err;
    }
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

  clearBotLlmState: (botId) => {
    for (const prefix of [
      'llm-status',
      'llm-providers',
      'llm-prompts',
      'llm-templates',
      'llm-bindings',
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
