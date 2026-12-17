import { botFetch, LLM_PROBE_TIMEOUT_MS } from './client';
import { probeGate } from './probeGate';
import type { RequestOpts } from './freqtradeApi';
import type {
  AuditLogDetailOut,
  AuditLogListOut,
  AuditLogQuery,
  EvalRunCreatePayload,
  EvalRunOut,
  EvalSampleListOut,
  HaltResumeRequest,
  HaltResumeResponse,
  LiveAttributionOut,
  LLMRole,
  LLMStatusOut,
  PromptCreatePayload,
  PromptDeleteOut,
  PromptDiffOut,
  PromptPreviewRequest,
  PromptPreviewResponse,
  PromptTemplateOut,
  PromptVersionOut,
  ProviderCreatePayload,
  ProviderOut,
  ProviderTestOut,
  ProviderUpdatePayload,
  RuntimeConfigUpdate,
  StrategyBindingListOut,
  StrategyBindingOut,
  StrategyBindingUpdate,
  TradeAttributionOut,
} from './types';

export const llmApi = {
  // --- Providers ---
  listProviders: (botId: string, opts?: RequestOpts) =>
    botFetch<{ providers: ProviderOut[] }>(botId, '/llm/providers', opts),

  getProvider: (botId: string, providerId: string, opts?: RequestOpts) =>
    botFetch<ProviderOut>(botId, `/llm/providers/${encodeURIComponent(providerId)}`, opts),

  createProvider: (botId: string, payload: ProviderCreatePayload, opts?: RequestOpts) =>
    botFetch<ProviderOut>(botId, '/llm/providers', { method: 'POST', body: payload, ...opts }),

  updateProvider: (
    botId: string,
    providerId: string,
    payload: ProviderUpdatePayload,
    opts?: RequestOpts,
  ) =>
    botFetch<ProviderOut>(botId, `/llm/providers/${encodeURIComponent(providerId)}`, {
      method: 'PUT',
      body: payload,
      ...opts,
    }),

  deleteProvider: (botId: string, providerId: string, opts?: RequestOpts) =>
    botFetch<{ deleted: boolean; id: string }>(
      botId,
      `/llm/providers/${encodeURIComponent(providerId)}`,
      { method: 'DELETE', ...opts },
    ),

  testProvider: (botId: string, providerId: string, opts?: RequestOpts) =>
    probeGate.run(botId, () =>
      botFetch<ProviderTestOut>(botId, `/llm/providers/${encodeURIComponent(providerId)}/test`, {
        method: 'POST',
        timeoutMs: opts?.timeoutMs ?? LLM_PROBE_TIMEOUT_MS,
        signal: opts?.signal,
      }),
    ),

  // --- Prompts & Starter Templates ---
  listTemplates: (botId: string, opts?: RequestOpts) =>
    botFetch<{ templates: PromptTemplateOut[] }>(botId, '/llm/templates', opts),

  listPrompts: (botId: string, opts?: RequestOpts & { includeArchived?: boolean }) =>
    botFetch<{ prompts: PromptVersionOut[] }>(botId, '/llm/prompts', {
      query: opts?.includeArchived ? { include_archived: true } : undefined,
      signal: opts?.signal,
      timeoutMs: opts?.timeoutMs,
    }),

  getPrompt: (botId: string, promptId: string, opts?: RequestOpts) =>
    botFetch<PromptVersionOut>(botId, `/llm/prompts/${encodeURIComponent(promptId)}`, opts),

  createPrompt: (botId: string, payload: PromptCreatePayload, opts?: RequestOpts) =>
    botFetch<PromptVersionOut>(botId, '/llm/prompts', { method: 'POST', body: payload, ...opts }),

  deletePrompt: (botId: string, promptId: string, opts?: RequestOpts) =>
    botFetch<PromptDeleteOut>(botId, `/llm/prompts/${encodeURIComponent(promptId)}`, {
      method: 'DELETE',
      ...opts,
    }),

  diffPrompts: (botId: string, promptId: string, againstId: string, opts?: RequestOpts) =>
    botFetch<PromptDiffOut>(botId, `/llm/prompts/${encodeURIComponent(promptId)}/diff`, {
      query: { against: againstId },
      ...opts,
    }),

  previewPrompt: (botId: string, payload: PromptPreviewRequest, opts?: RequestOpts) => {
    const exec = () =>
      botFetch<PromptPreviewResponse>(botId, '/llm/prompts/preview', {
        method: 'POST',
        body: payload,
        timeoutMs: opts?.timeoutMs ?? (payload.run_real_ai ? LLM_PROBE_TIMEOUT_MS : 15_000),
        signal: opts?.signal,
      });
    return payload.run_real_ai ? probeGate.run(botId, exec) : exec();
  },

  // --- Council Config, 2D Bindings & Halt Control ---
  updateConfig: (
    botId: string,
    payload: RuntimeConfigUpdate,
    opts?: RequestOpts & { strategy?: string | null },
  ) =>
    botFetch<LLMStatusOut>(botId, '/llm/config', {
      method: 'PUT',
      body: payload,
      query: { strategy: opts?.strategy || undefined },
      signal: opts?.signal,
      timeoutMs: opts?.timeoutMs,
    }),

  listBindings: (botId: string, strategy?: string | null, opts?: RequestOpts) =>
    botFetch<StrategyBindingListOut>(botId, '/llm/bindings', {
      query: { strategy: strategy || undefined },
      ...opts,
    }),

  updateBinding: (
    botId: string,
    strategy: string,
    role: LLMRole,
    payload: StrategyBindingUpdate,
    opts?: RequestOpts,
  ) =>
    botFetch<StrategyBindingOut>(
      botId,
      `/llm/bindings/${encodeURIComponent(strategy)}/${encodeURIComponent(role)}`,
      { method: 'PUT', body: payload, ...opts },
    ),

  resumeHalt: (botId: string, payload: HaltResumeRequest, opts?: RequestOpts) =>
    botFetch<HaltResumeResponse>(botId, '/llm/halt/resume', {
      method: 'POST',
      body: payload,
      ...opts,
    }),

  getTradeAttribution: (botId: string, tradeId: number, opts?: RequestOpts) =>
    botFetch<TradeAttributionOut>(
      botId,
      `/llm/trades/${encodeURIComponent(String(tradeId))}/attribution`,
      opts,
    ),

  // --- Status & Request Audit Logs ---
  getStatus: (botId: string, opts?: RequestOpts & { strategy?: string | null }) =>
    botFetch<LLMStatusOut>(botId, '/llm/status', {
      query: { strategy: opts?.strategy || undefined },
      signal: opts?.signal,
      timeoutMs: opts?.timeoutMs,
    }),

  listLogs: (botId: string, query: AuditLogQuery = {}, opts?: RequestOpts) =>
    botFetch<AuditLogListOut>(botId, '/llm/logs', {
      query: {
        pair: query.pair,
        provider_id: query.provider_id,
        prompt_hash: query.prompt_hash,
        error_class: query.error_class,
        action: query.action,
        gate_outcome: query.gate_outcome,
        trade_id: query.trade_id,
        run_id: query.run_id,
        role: query.role,
        quant_strategy: query.quant_strategy,
        human_decision: query.human_decision,
        since: query.since,
        until: query.until,
        limit: query.limit ?? 50,
        offset: query.offset ?? 0,
      },
      ...opts,
    }),

  getLogDetail: (botId: string, traceId: string, opts?: RequestOpts) =>
    botFetch<AuditLogDetailOut>(botId, `/llm/logs/${encodeURIComponent(traceId)}`, opts),

  // --- Evaluation & Offline A/B Replay ---
  getLiveAttribution: (
    botId: string,
    query: {
      since?: string;
      until?: string;
      prompt_hash?: string;
      provider_id?: string;
      quant_strategy?: string;
    } = {},
    opts?: RequestOpts,
  ) => botFetch<LiveAttributionOut>(botId, '/llm/eval/live-attribution', { query, ...opts }),

  listEvalRuns: (botId: string, opts?: RequestOpts) =>
    botFetch<{ runs: EvalRunOut[] }>(botId, '/llm/eval/runs', opts),

  createEvalRun: (botId: string, payload: EvalRunCreatePayload, opts?: RequestOpts) =>
    botFetch<EvalRunOut>(botId, '/llm/eval/runs', { method: 'POST', body: payload, ...opts }),

  getEvalRun: (botId: string, runId: string, opts?: RequestOpts) =>
    botFetch<EvalRunOut>(botId, `/llm/eval/runs/${encodeURIComponent(runId)}`, opts),

  listEvalSamples: (
    botId: string,
    runId: string,
    query: { limit?: number; offset?: number } = {},
    opts?: RequestOpts,
  ) =>
    botFetch<EvalSampleListOut>(botId, `/llm/eval/runs/${encodeURIComponent(runId)}/samples`, {
      query: { limit: query.limit ?? 100, offset: query.offset ?? 0 },
      ...opts,
    }),

  cancelEvalRun: (botId: string, runId: string, opts?: RequestOpts) =>
    botFetch<EvalRunOut>(botId, `/llm/eval/runs/${encodeURIComponent(runId)}/cancel`, {
      method: 'POST',
      ...opts,
    }),
};
