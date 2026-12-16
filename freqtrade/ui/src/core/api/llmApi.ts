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
  LiveAttributionOut,
  LLMStatusOut,
  PromptCreatePayload,
  PromptDiffOut,
  PromptPreviewRequest,
  PromptPreviewResponse,
  PromptVersionOut,
  ProviderCreatePayload,
  ProviderOut,
  ProviderTestOut,
  ProviderUpdatePayload,
} from './types';

export const llmApi = {
  // --- Providers ---
  listProviders: (botId: string, opts?: RequestOpts) =>
    botFetch<{ providers: ProviderOut[] }>(botId, '/llm/providers', opts),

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

  activateProvider: (botId: string, providerId: string, opts?: RequestOpts) =>
    botFetch<ProviderOut>(botId, `/llm/providers/${encodeURIComponent(providerId)}/activate`, {
      method: 'POST',
      ...opts,
    }),

  testProvider: (botId: string, providerId: string, opts?: RequestOpts) =>
    probeGate.run(botId, () =>
      botFetch<ProviderTestOut>(botId, `/llm/providers/${encodeURIComponent(providerId)}/test`, {
        method: 'POST',
        timeoutMs: opts?.timeoutMs ?? LLM_PROBE_TIMEOUT_MS,
        signal: opts?.signal,
      }),
    ),

  // --- Prompts ---
  listPrompts: (botId: string, opts?: RequestOpts) =>
    botFetch<{ prompts: PromptVersionOut[] }>(botId, '/llm/prompts', opts),

  createPrompt: (botId: string, payload: PromptCreatePayload, opts?: RequestOpts) =>
    botFetch<PromptVersionOut>(botId, '/llm/prompts', { method: 'POST', body: payload, ...opts }),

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

  activatePrompt: (botId: string, promptId: string, opts?: RequestOpts) =>
    botFetch<PromptVersionOut>(botId, `/llm/prompts/${encodeURIComponent(promptId)}/activate`, {
      method: 'POST',
      ...opts,
    }),

  // --- Status & Request Audit Logs ---
  getStatus: (botId: string, opts?: RequestOpts) =>
    botFetch<LLMStatusOut>(botId, '/llm/status', opts),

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
    query: { since?: string; until?: string; prompt_hash?: string; provider_id?: string } = {},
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
