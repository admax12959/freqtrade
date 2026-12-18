import { authCoordinator, normalizeBaseUrl } from './authCoordinator';
import type { BotProfile } from './types';

export const DEFAULT_TIMEOUT_MS = 15_000;
export const LLM_PROBE_TIMEOUT_MS = 65_000;

export class ApiError extends Error {
  readonly status: number;
  readonly detail: string;
  readonly url: string;
  readonly payload?: unknown;
  readonly isTimeout: boolean;
  readonly isAbort: boolean;
  readonly isNetwork: boolean;

  constructor(params: {
    status: number;
    detail: string;
    url: string;
    payload?: unknown;
    isTimeout?: boolean;
    isAbort?: boolean;
    isNetwork?: boolean;
  }) {
    super(params.detail);
    this.name = 'ApiError';
    this.status = params.status;
    this.detail = params.detail;
    this.url = params.url;
    this.payload = params.payload;
    this.isTimeout = Boolean(params.isTimeout);
    this.isAbort = Boolean(params.isAbort);
    this.isNetwork = Boolean(params.isNetwork);
  }
}

export interface BotFetchOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE' | 'HEAD';
  body?: unknown;
  query?: Record<string, string | number | boolean | string[] | null | undefined>;
  headers?: Record<string, string>;
  /** When true, path is resolved from botOrigin directly (e.g. `/ui_version`) instead of `/api/v1`. */
  rawPath?: boolean;
  timeoutMs?: number;
  signal?: AbortSignal;
  skipAuth?: boolean;
  skipAuthRetry?: boolean;
  /** Return the raw response body as text (e.g. NDJSON exports) instead of parsing JSON. */
  responseType?: 'text';
}

type BotLookup = (botId: string) => BotProfile | undefined;

let lookupBot: BotLookup = () => undefined;

export function configureApiClient(botLookup: BotLookup): void {
  lookupBot = botLookup;
}

export function buildQueryString(
  query?: Record<string, string | number | boolean | string[] | null | undefined>,
): string {
  if (!query) {
    return '';
  }
  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(query)) {
    if (v === undefined || v === null || v === '') {
      continue;
    }
    if (Array.isArray(v)) {
      for (const item of v) {
        params.append(k, item);
      }
    } else {
      params.append(k, String(v));
    }
  }
  const str = params.toString();
  return str ? `?${str}` : '';
}

function buildAuthHeader(bot: BotProfile, overrideAccessToken?: string): string | null {
  const token = overrideAccessToken ?? bot.accessToken;
  if (token) {
    return `Bearer ${token}`;
  }
  if (bot.authMode === 'basic' && bot.username) {
    const raw = `${bot.username}:${bot.basicPassword ?? ''}`;
    const bytes = new TextEncoder().encode(raw);
    let binary = '';
    for (const b of bytes) {
      binary += String.fromCharCode(b);
    }
    return `Basic ${btoa(binary)}`;
  }
  return null;
}

function createBoundedController(
  timeoutMs: number,
  externalSignal?: AbortSignal,
): { controller: AbortController; didTimeout: () => boolean; cleanup: () => void } {
  const controller = new AbortController();
  let timedOut = false;

  const onExternalAbort = () => {
    controller.abort(externalSignal?.reason);
  };

  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort(externalSignal.reason);
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  const timer = setTimeout(() => {
    timedOut = true;
    controller.abort(new DOMException('Request timed out', 'TimeoutError'));
  }, timeoutMs);

  return {
    controller,
    didTimeout: () => timedOut,
    cleanup: () => {
      clearTimeout(timer);
      externalSignal?.removeEventListener('abort', onExternalAbort);
    },
  };
}

async function extractErrorInfo(resp: Response): Promise<{ detail: string; payload?: unknown }> {
  try {
    const text = await resp.text();
    if (!text) {
      return { detail: `HTTP ${resp.status}` };
    }
    try {
      const parsed = JSON.parse(text) as { detail?: unknown; error?: unknown; message?: unknown };
      if (typeof parsed.detail === 'string') {
        return { detail: parsed.detail, payload: parsed };
      }
      if (Array.isArray(parsed.detail)) {
        const detail = parsed.detail
          .map((item: { msg?: string; loc?: unknown[] }) =>
            item.loc ? `${item.loc.join('.')}: ${item.msg ?? ''}` : (item.msg ?? JSON.stringify(item)),
          )
          .join('; ');
        return { detail, payload: parsed.detail };
      }
      if (parsed.detail && typeof parsed.detail === 'object') {
        const obj = parsed.detail as Record<string, unknown>;
        const detail =
          typeof obj.message === 'string' && obj.message.trim()
            ? obj.message
            : typeof obj.code === 'string' && obj.code.trim()
              ? obj.code
              : text.slice(0, 300);
        return { detail, payload: parsed.detail };
      }
      if (typeof parsed.error === 'string') {
        return { detail: parsed.error, payload: parsed };
      }
      if (typeof parsed.message === 'string') {
        return { detail: parsed.message, payload: parsed };
      }
      return { detail: text.slice(0, 300), payload: parsed };
    } catch {
      return { detail: text.slice(0, 300) };
    }
  } catch {
    return { detail: `HTTP ${resp.status}` };
  }
}

/**
 * Thin, explicit REST client enforcing:
 * - Principle #9 (Liveness): bounded timeout on every request via AbortController.
 * - Principle #10 (Deadlock Freedom): single-flight 401 JWT refresh with max 1 replay.
 */
export async function botFetch<T>(
  botId: string,
  path: string,
  options: BotFetchOptions = {},
): Promise<T> {
  const bot = lookupBot(botId);
  if (!bot) {
    throw new ApiError({ status: 0, detail: `Unknown bot: ${botId}`, url: path, isNetwork: true });
  }

  const prefix = options.rawPath ? '' : '/api/v1';
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  const url = `${normalizeBaseUrl(bot.baseUrl)}${prefix}${normalizedPath}${buildQueryString(options.query)}`;
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS;

  const execOnce = async (overrideToken?: string): Promise<Response> => {
    const headers: Record<string, string> = {
      Accept: 'application/json',
      ...options.headers,
    };
    if (options.body !== undefined) {
      headers['Content-Type'] = 'application/json';
    }
    if (!options.skipAuth && !headers.Authorization) {
      const auth = buildAuthHeader(bot, overrideToken);
      if (auth) {
        headers.Authorization = auth;
      }
    }

    const { controller, didTimeout, cleanup } = createBoundedController(timeoutMs, options.signal);
    try {
      return await fetch(url, {
        method: options.method ?? 'GET',
        headers,
        body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
        signal: controller.signal,
      });
    } catch (err) {
      if (didTimeout()) {
        throw new ApiError({
          status: 408,
          detail: `Request timed out after ${timeoutMs}ms`,
          url,
          isTimeout: true,
        });
      }
      if (options.signal?.aborted || (err instanceof DOMException && err.name === 'AbortError')) {
        throw new ApiError({ status: 0, detail: 'Request aborted', url, isAbort: true });
      }
      throw new ApiError({
        status: 0,
        detail: err instanceof Error ? err.message : 'Network error',
        url,
        isNetwork: true,
      });
    } finally {
      cleanup();
    }
  };

  let resp = await execOnce();

  if (resp.status === 401 && !options.skipAuth && !options.skipAuthRetry && bot.refreshToken) {
    const refreshed = await authCoordinator.refresh(botId);
    if (refreshed) {
      resp = await execOnce(refreshed);
    }
  }

  if (!resp.ok) {
    const { detail, payload } = await extractErrorInfo(resp);
    throw new ApiError({ status: resp.status, detail, url, payload });
  }

  if (options.method === 'HEAD' || resp.status === 204) {
    return undefined as T;
  }

  if (options.responseType === 'text') {
    return (await resp.text()) as T;
  }

  const contentType = resp.headers.get('content-type') ?? '';
  if (contentType.includes('application/json')) {
    return (await resp.json()) as T;
  }
  const text = await resp.text();
  return (text ? JSON.parse(text) : undefined) as T;
}

/** Direct Basic-Auth login helper (works before a bot is persisted in store). */
export async function loginWithCredentials(
  baseUrl: string,
  username: string,
  password: string,
  timeoutMs = DEFAULT_TIMEOUT_MS,
): Promise<{ access_token: string; refresh_token: string }> {
  const url = `${normalizeBaseUrl(baseUrl)}/api/v1/token/login`;
  const bytes = new TextEncoder().encode(`${username}:${password}`);
  let binary = '';
  for (const b of bytes) {
    binary += String.fromCharCode(b);
  }
  const { controller, didTimeout, cleanup } = createBoundedController(timeoutMs);
  try {
    const resp = await fetch(url, {
      method: 'POST',
      headers: {
        Authorization: `Basic ${btoa(binary)}`,
        Accept: 'application/json',
      },
      signal: controller.signal,
    });
    if (!resp.ok) {
      const { detail, payload } = await extractErrorInfo(resp);
      throw new ApiError({ status: resp.status, detail, url, payload });
    }
    return (await resp.json()) as { access_token: string; refresh_token: string };
  } catch (err) {
    if (err instanceof ApiError) {
      throw err;
    }
    if (didTimeout()) {
      throw new ApiError({ status: 408, detail: `Login timed out after ${timeoutMs}ms`, url, isTimeout: true });
    }
    throw new ApiError({
      status: 0,
      detail: err instanceof Error ? err.message : 'Network error',
      url,
      isNetwork: true,
    });
  } finally {
    cleanup();
  }
}
