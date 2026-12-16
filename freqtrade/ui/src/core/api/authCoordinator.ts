import type { BotProfile } from './types';

export interface AuthStoreAdapter {
  getBot: (botId: string) => BotProfile | undefined;
  setAccessToken: (botId: string, accessToken: string) => void;
  clearTokens: (botId: string) => void;
  onAuthExpired?: (botId: string) => void;
}

export function normalizeBaseUrl(baseUrl: string): string {
  const trimmed = baseUrl.trim();
  if (!trimmed) {
    return '';
  }
  return trimmed.replace(/\/+$/, '');
}

export function parseJwtExpiryMs(token: string | null | undefined): number | null {
  if (!token) {
    return null;
  }
  const parts = token.split('.');
  if (parts.length !== 3) {
    return null;
  }
  try {
    const b64 = parts[1].replace(/-/g, '+').replace(/_/g, '/');
    const padded = b64.padEnd(b64.length + ((4 - (b64.length % 4)) % 4), '=');
    const json = atob(padded);
    const payload = JSON.parse(json) as { exp?: unknown };
    if (typeof payload.exp === 'number' && Number.isFinite(payload.exp)) {
      return payload.exp * 1000;
    }
    return null;
  } catch {
    return null;
  }
}

export function isJwtExpiringSoon(
  token: string | null | undefined,
  leadMs = 30_000,
  nowMs = Date.now(),
): boolean {
  const expMs = parseJwtExpiryMs(token);
  if (expMs === null) {
    return false;
  }
  return expMs <= nowMs + leadMs;
}

/**
 * Principle #10 (Deadlock Freedom):
 * Single-flight per-bot JWT refresh coordinator.
 * - N concurrent 401 or WS-1008 events coalesce onto ONE `/api/v1/token/refresh` call per botId.
 * - The refresh fetch calls native `fetch` directly (bypassing the 401 retry interceptor),
 *   so a 401 on `/token/refresh` terminates immediately without recursion or deadlock.
 */
export class AuthCoordinator {
  private readonly inFlight = new Map<string, Promise<string | null>>();
  private adapter: AuthStoreAdapter | null = null;
  private fetchImpl: typeof fetch = (...args) => globalThis.fetch(...args);

  configure(adapter: AuthStoreAdapter, fetchImpl?: typeof fetch): void {
    this.adapter = adapter;
    if (fetchImpl) {
      this.fetchImpl = fetchImpl;
    }
  }

  resetForTest(): void {
    this.inFlight.clear();
  }

  hasInFlight(botId: string): boolean {
    return this.inFlight.has(botId);
  }

  async refresh(botId: string, timeoutMs = 10_000): Promise<string | null> {
    const existing = this.inFlight.get(botId);
    if (existing) {
      return existing;
    }

    const promise = this.performRefresh(botId, timeoutMs).finally(() => {
      this.inFlight.delete(botId);
    });
    this.inFlight.set(botId, promise);
    return promise;
  }

  private async performRefresh(botId: string, timeoutMs: number): Promise<string | null> {
    const adapter = this.adapter;
    if (!adapter) {
      return null;
    }
    const bot = adapter.getBot(botId);
    if (!bot || !bot.refreshToken) {
      adapter.clearTokens(botId);
      adapter.onAuthExpired?.(botId);
      return null;
    }

    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeoutMs);
    try {
      const url = `${normalizeBaseUrl(bot.baseUrl)}/api/v1/token/refresh`;
      const resp = await this.fetchImpl(url, {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${bot.refreshToken}`,
          Accept: 'application/json',
        },
        signal: controller.signal,
      });

      if (!resp.ok) {
        adapter.clearTokens(botId);
        adapter.onAuthExpired?.(botId);
        return null;
      }

      const data = (await resp.json()) as { access_token?: string };
      if (!data.access_token) {
        adapter.clearTokens(botId);
        adapter.onAuthExpired?.(botId);
        return null;
      }

      adapter.setAccessToken(botId, data.access_token);
      return data.access_token;
    } catch {
      return null;
    } finally {
      clearTimeout(timer);
    }
  }
}

export const authCoordinator = new AuthCoordinator();
