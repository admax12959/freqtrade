import type {
  EntityId,
  EvalRunCreatePayload,
  EvalRunOut,
  EvalSampleOut,
  LiveAttributionResponse,
  LlmLogDetail,
  LlmLogsQuery,
  LlmLogSummary,
  LlmStatusResponse,
  PromptCreatePayload,
  PromptDiffResult,
  PromptPreviewPayload,
  PromptPreviewResult,
  PromptVersionOut,
  ProviderOut,
  ProviderTestResult,
  ProviderUpsertPayload,
} from './types';

const ACCESS_TOKEN_KEY = 'ft_llm_access_token';
const REFRESH_TOKEN_KEY = 'ft_llm_refresh_token';
const USERNAME_KEY = 'ft_llm_username';

export class ApiError extends Error {
  status: number;
  detail: unknown;

  constructor(status: number, message: string, detail?: unknown) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
  }
}

function encodeBasicAuth(username: string, password: string): string {
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  let binary = '';
  for (const byte of bytes) {
    binary += String.fromCharCode(byte);
  }
  return btoa(binary);
}

function extractErrorMessage(status: number, body: unknown): string {
  if (body && typeof body === 'object') {
    const obj = body as Record<string, unknown>;
    if (typeof obj.detail === 'string' && obj.detail.trim()) {
      return obj.detail;
    }
    if (Array.isArray(obj.detail) && obj.detail.length > 0) {
      return obj.detail
        .map((item) => {
          if (item && typeof item === 'object' && 'msg' in item) {
            const loc = Array.isArray((item as { loc?: unknown[] }).loc)
              ? (item as { loc: unknown[] }).loc.join('.')
              : '';
            return loc ? `${loc}: ${String((item as { msg: unknown }).msg)}` : String((item as { msg: unknown }).msg);
          }
          return JSON.stringify(item);
        })
        .join('；');
    }
    if (typeof obj.error === 'string' && obj.error.trim()) {
      return obj.error;
    }
    if (typeof obj.message === 'string' && obj.message.trim()) {
      return obj.message;
    }
  }
  if (status === 401) {
    return '登录已过期或凭证无效，请重新登录。';
  }
  if (status === 403) {
    return '没有权限执行此操作。';
  }
  if (status === 404) {
    return '请求的接口或记录不存在。';
  }
  return `请求失败（HTTP ${status}）`;
}

export function getStoredSession(): {
  accessToken: string | null;
  refreshToken: string | null;
  username: string | null;
} {
  return {
    accessToken: sessionStorage.getItem(ACCESS_TOKEN_KEY),
    refreshToken: sessionStorage.getItem(REFRESH_TOKEN_KEY),
    username: sessionStorage.getItem(USERNAME_KEY),
  };
}

export function clearStoredSession(): void {
  sessionStorage.removeItem(ACCESS_TOKEN_KEY);
  sessionStorage.removeItem(REFRESH_TOKEN_KEY);
  sessionStorage.removeItem(USERNAME_KEY);
}

function saveSession(accessToken: string, refreshToken: string | null, username: string | null): void {
  sessionStorage.setItem(ACCESS_TOKEN_KEY, accessToken);
  if (refreshToken !== null) {
    sessionStorage.setItem(REFRESH_TOKEN_KEY, refreshToken);
  }
  if (username !== null) {
    sessionStorage.setItem(USERNAME_KEY, username);
  }
}

let unauthorizedHandler: (() => void) | null = null;
let refreshPromise: Promise<string | null> | null = null;

export function setUnauthorizedHandler(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

async function parseJsonSafe(res: Response): Promise<unknown> {
  const text = await res.text();
  if (!text) {
    return null;
  }
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

export async function loginWithBasicAuth(username: string, password: string): Promise<{ username: string }> {
  const res = await fetch('/api/v1/token/login', {
    method: 'POST',
    headers: {
      Authorization: `Basic ${encodeBasicAuth(username, password)}`,
    },
  });
  const body = await parseJsonSafe(res);
  if (!res.ok) {
    throw new ApiError(res.status, extractErrorMessage(res.status, body), body);
  }
  const data = body as { access_token?: string; refresh_token?: string };
  if (!data?.access_token || !data?.refresh_token) {
    throw new ApiError(500, '登录响应缺少 JWT Token 字段。', body);
  }
  saveSession(data.access_token, data.refresh_token, username);
  return { username };
}

async function refreshAccessToken(): Promise<string | null> {
  if (refreshPromise) {
    return refreshPromise;
  }
  refreshPromise = (async () => {
    const { refreshToken, username } = getStoredSession();
    if (!refreshToken) {
      return null;
    }
    try {
      const res = await fetch('/api/v1/token/refresh', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${refreshToken}`,
        },
      });
      if (!res.ok) {
        return null;
      }
      const data = (await parseJsonSafe(res)) as { access_token?: string } | null;
      if (!data?.access_token) {
        return null;
      }
      saveSession(data.access_token, refreshToken, username);
      return data.access_token;
    } catch {
      return null;
    } finally {
      refreshPromise = null;
    }
  })();
  return refreshPromise;
}

async function request<T>(path: string, init: RequestInit = {}, allowRetry = true): Promise<T> {
  const { accessToken } = getStoredSession();
  const headers = new Headers(init.headers);
  if (accessToken) {
    headers.set('Authorization', `Bearer ${accessToken}`);
  }
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json');
  }

  const res = await fetch(path, { ...init, headers });
  if (res.status === 401 && allowRetry) {
    const nextToken = await refreshAccessToken();
    if (nextToken) {
      return request<T>(path, init, false);
    }
    clearStoredSession();
    unauthorizedHandler?.();
  } else if (res.status === 401) {
    clearStoredSession();
    unauthorizedHandler?.();
  }

  const body = await parseJsonSafe(res);
  if (!res.ok) {
    throw new ApiError(res.status, extractErrorMessage(res.status, body), body);
  }
  return body as T;
}

function buildQuery(params: Record<string, string | number | boolean | undefined | null>): string {
  const sp = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== '') {
      sp.set(k, String(v));
    }
  }
  const qs = sp.toString();
  return qs ? `?${qs}` : '';
}

export const llmApi = {
  // Providers
  listProviders: () => request<{ providers: ProviderOut[] }>('/api/v1/llm/providers'),
  createProvider: (payload: ProviderUpsertPayload) =>
    request<ProviderOut>('/api/v1/llm/providers', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  updateProvider: (id: EntityId, payload: ProviderUpsertPayload) =>
    request<ProviderOut>(`/api/v1/llm/providers/${encodeURIComponent(String(id))}`, {
      method: 'PUT',
      body: JSON.stringify(payload),
    }),
  deleteProvider: (id: EntityId) =>
    request<{ deleted: boolean; id: EntityId }>(`/api/v1/llm/providers/${encodeURIComponent(String(id))}`, {
      method: 'DELETE',
    }),
  activateProvider: (id: EntityId) =>
    request<ProviderOut>(`/api/v1/llm/providers/${encodeURIComponent(String(id))}/activate`, {
      method: 'POST',
    }),
  testProvider: (id: EntityId) =>
    request<ProviderTestResult>(`/api/v1/llm/providers/${encodeURIComponent(String(id))}/test`, {
      method: 'POST',
    }),

  // Prompts
  listPrompts: () => request<{ prompts: PromptVersionOut[] }>('/api/v1/llm/prompts'),
  createPrompt: (payload: PromptCreatePayload) =>
    request<PromptVersionOut>('/api/v1/llm/prompts', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  diffPrompt: (id: EntityId, againstId: EntityId) =>
    request<PromptDiffResult>(
      `/api/v1/llm/prompts/${encodeURIComponent(String(id))}/diff${buildQuery({ against: againstId })}`,
    ),
  previewPrompt: (payload: PromptPreviewPayload) =>
    request<PromptPreviewResult>('/api/v1/llm/prompts/preview', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  activatePrompt: (id: EntityId) =>
    request<PromptVersionOut>(`/api/v1/llm/prompts/${encodeURIComponent(String(id))}/activate`, {
      method: 'POST',
    }),

  // Status & Logs
  getStatus: () => request<LlmStatusResponse>('/api/v1/llm/status'),
  listLogs: (query: LlmLogsQuery = {}) =>
    request<{ total: number; items: LlmLogSummary[] }>(
      `/api/v1/llm/logs${buildQuery(query as Record<string, string | number | undefined>)}`,
    ),
  getLogDetail: (traceId: string) =>
    request<LlmLogDetail>(`/api/v1/llm/logs/${encodeURIComponent(traceId)}`),

  // Evaluation
  getLiveAttribution: (query: {
    since?: string;
    until?: string;
    prompt_hash?: string;
    provider_id?: EntityId;
  } = {}) =>
    request<LiveAttributionResponse>(`/api/v1/llm/eval/live-attribution${buildQuery(query)}`),
  listEvalRuns: () => request<{ runs: EvalRunOut[] }>('/api/v1/llm/eval/runs'),
  createEvalRun: (payload: EvalRunCreatePayload) =>
    request<EvalRunOut>('/api/v1/llm/eval/runs', {
      method: 'POST',
      body: JSON.stringify(payload),
    }),
  getEvalRun: (id: EntityId) =>
    request<EvalRunOut>(`/api/v1/llm/eval/runs/${encodeURIComponent(String(id))}`),
  getEvalRunSamples: (id: EntityId, limit = 100, offset = 0) =>
    request<{ total: number; items: EvalSampleOut[] }>(
      `/api/v1/llm/eval/runs/${encodeURIComponent(String(id))}/samples${buildQuery({ limit, offset })}`,
    ),
  cancelEvalRun: (id: EntityId) =>
    request<EvalRunOut>(`/api/v1/llm/eval/runs/${encodeURIComponent(String(id))}/cancel`, {
      method: 'POST',
    }),
};
