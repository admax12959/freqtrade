import { authCoordinator, isJwtExpiringSoon, normalizeBaseUrl } from '@/core/api/authCoordinator';
import {
  WS_SUBSCRIPTION_TOPICS,
  type BotProfile,
  type BotRunMode,
  type BotWsStatus,
  type WsServerMessage,
} from '@/core/api/types';

export const WS_BACKOFF_MIN_MS = 1_000;
export const WS_BACKOFF_MAX_MS = 30_000;
export const WS_SILENCE_PROBE_MS = 60_000;
export const WS_PROBE_REPLY_TIMEOUT_MS = 10_000;
export const WS_REST_FALLBACK_INTERVAL_MS = 5_000;

export function computeBackoffMs(attempt: number, rng: () => number = Math.random): number {
  const exp = Math.min(WS_BACKOFF_MAX_MS, WS_BACKOFF_MIN_MS * 2 ** Math.max(0, attempt));
  const jittered = exp * (0.75 + rng() * 0.25);
  return Math.max(WS_BACKOFF_MIN_MS, Math.min(WS_BACKOFF_MAX_MS, Math.round(jittered)));
}

export function buildWsUrl(baseUrl: string, token: string): string {
  const normalized = normalizeBaseUrl(baseUrl);
  let originUrl: URL;
  if (!normalized) {
    const loc = typeof window !== 'undefined' ? window.location : { origin: 'http://127.0.0.1:8080' };
    originUrl = new URL(loc.origin);
  } else {
    try {
      originUrl = new URL(normalized);
    } catch {
      throw new Error(`Invalid bot baseUrl: ${baseUrl}`);
    }
    if (originUrl.protocol !== 'http:' && originUrl.protocol !== 'https:') {
      throw new Error(`Invalid bot baseUrl protocol: ${originUrl.protocol}`);
    }
  }
  const protocol = originUrl.protocol === 'https:' ? 'wss:' : 'ws:';
  const basePath = originUrl.pathname.replace(/\/+$/, '');
  return `${protocol}//${originUrl.host}${basePath}/api/v1/message/ws?token=${encodeURIComponent(token)}`;
}

export interface BotWsCallbacks {
  getBot: (botId: string) => BotProfile | undefined;
  getRunMode: (botId: string) => BotRunMode;
  onStatusChange: (botId: string, status: BotWsStatus) => void;
  onMessage: (botId: string, message: WsServerMessage) => void;
  onRestFallbackPoll?: (botId: string) => Promise<void> | void;
  pingRest?: (botId: string) => Promise<boolean>;
}

interface BotSocketRuntime {
  ws: WebSocket | null;
  activeUrl: string | null;
  status: BotWsStatus;
  attempt: number;
  auth1008Count: number;
  bypassWsToken: boolean;
  opening: boolean;
  stopped: boolean;
  reconnectTimer: ReturnType<typeof setTimeout> | null;
  silenceTimer: ReturnType<typeof setTimeout> | null;
  probeTimeoutTimer: ReturnType<typeof setTimeout> | null;
  restFallbackTimer: ReturnType<typeof setInterval> | null;
  awaitingProbeReply: boolean;
}

/**
 * Principles #6 (Graceful Degradation), #9 (Liveness), #10 (Deadlock Freedom):
 * - Opens WebSocket ONLY in trading modes (`live` / `dry_run`), never in `webserver` mode.
 * - Derives `ws://`/`wss://` from `bot.baseUrl`, prefers `bot.wsToken`, else JWT access token.
 * - NEVER emits illegal `{"type":"ping"}` frames; after 60s silence probes liveness via
 *   valid `{"type":"whitelist"}` (10s reply timeout) + REST `/api/v1/ping` check.
 * - Handles CloseEvent 1008 (expired JWT) & proactive exp<=30s via single-flight
 *   `authCoordinator.refresh(botId)`; if refresh fails or Basic-only without wsToken,
 *   halts WS reconnects cleanly and falls back to 5s REST polling.
 */
export class BotWsManager {
  private readonly sockets = new Map<string, BotSocketRuntime>();
  private callbacks: BotWsCallbacks | null = null;

  configure(callbacks: BotWsCallbacks): void {
    this.callbacks = callbacks;
  }

  connect(botId: string): void {
    const cb = this.callbacks;
    if (!cb) {
      return;
    }
    const bot = cb.getBot(botId);
    if (!bot || !bot.autoConnectWs) {
      this.setStatus(botId, 'disabled');
      return;
    }

    const runMode = cb.getRunMode(botId);
    if (runMode === 'webserver' || runMode === 'backtest') {
      this.disconnect(botId, 'disabled');
      return;
    }

    let rt = this.sockets.get(botId);
    if (rt && !rt.stopped) {
      const candidateToken = (!rt.bypassWsToken && bot.wsToken) ? bot.wsToken : bot.accessToken;
      if (candidateToken && (rt.opening || (rt.ws && (rt.ws.readyState === WebSocket.OPEN || rt.ws.readyState === WebSocket.CONNECTING)))) {
        try {
          const expectedUrl = buildWsUrl(bot.baseUrl, candidateToken);
          if (rt.activeUrl === expectedUrl) {
            return;
          }
        } catch {
          // Proceed to openSocket error handling
        }
      }
    }
    if (!rt) {
      rt = this.createRuntime();
      this.sockets.set(botId, rt);
    }
    rt.stopped = false;
    rt.auth1008Count = 0;
    rt.bypassWsToken = false;
    void this.openSocket(botId, rt);
  }

  disconnect(botId: string, finalStatus: BotWsStatus = 'disconnected'): void {
    const rt = this.sockets.get(botId);
    if (rt) {
      rt.stopped = true;
      this.clearTimers(rt);
      if (rt.ws) {
        try {
          rt.ws.onopen = null;
          rt.ws.onmessage = null;
          rt.ws.onerror = null;
          rt.ws.onclose = null;
          rt.ws.close(1000, 'Client disconnect');
        } catch {
          // Ignore close errors on already-closed sockets
        }
        rt.ws = null;
      }
      this.sockets.delete(botId);
    }
    this.setStatus(botId, finalStatus);
  }

  disconnectAll(): void {
    for (const botId of Array.from(this.sockets.keys())) {
      this.disconnect(botId);
    }
  }

  send(botId: string, payload: { type: 'subscribe' | 'whitelist' | 'analyzed_df'; data?: unknown }): boolean {
    const rt = this.sockets.get(botId);
    if (!rt?.ws || rt.ws.readyState !== WebSocket.OPEN) {
      return false;
    }
    rt.ws.send(JSON.stringify(payload));
    return true;
  }

  requestAnalyzedDf(botId: string, pair?: string, limit = 1500): boolean {
    return this.send(botId, {
      type: 'analyzed_df',
      data: pair ? { pair, limit } : { limit },
    });
  }

  getStatus(botId: string): BotWsStatus {
    return this.sockets.get(botId)?.status ?? 'disconnected';
  }

  private createRuntime(): BotSocketRuntime {
    return {
      ws: null,
      activeUrl: null,
      status: 'disconnected',
      attempt: 0,
      auth1008Count: 0,
      bypassWsToken: false,
      opening: false,
      stopped: false,
      reconnectTimer: null,
      silenceTimer: null,
      probeTimeoutTimer: null,
      restFallbackTimer: null,
      awaitingProbeReply: false,
    };
  }

  private clearTimers(rt: BotSocketRuntime): void {
    if (rt.reconnectTimer) {
      clearTimeout(rt.reconnectTimer);
      rt.reconnectTimer = null;
    }
    if (rt.silenceTimer) {
      clearTimeout(rt.silenceTimer);
      rt.silenceTimer = null;
    }
    if (rt.probeTimeoutTimer) {
      clearTimeout(rt.probeTimeoutTimer);
      rt.probeTimeoutTimer = null;
    }
    if (rt.restFallbackTimer) {
      clearInterval(rt.restFallbackTimer);
      rt.restFallbackTimer = null;
    }
    rt.awaitingProbeReply = false;
  }

  private setStatus(botId: string, status: BotWsStatus): void {
    const rt = this.sockets.get(botId);
    if (rt) {
      rt.status = status;
    }
    this.callbacks?.onStatusChange(botId, status);
  }

  private startRestFallback(botId: string, rt: BotSocketRuntime): void {
    this.clearTimers(rt);
    this.setStatus(botId, 'degraded_rest');
    if (!this.callbacks?.onRestFallbackPoll) {
      return;
    }
    void this.callbacks.onRestFallbackPoll(botId);
    rt.restFallbackTimer = setInterval(() => {
      if (rt.stopped) {
        return;
      }
      void this.callbacks?.onRestFallbackPoll?.(botId);
    }, WS_REST_FALLBACK_INTERVAL_MS);
  }

  private async resolveWsToken(
    botId: string,
    rt: BotSocketRuntime,
    forceRefresh = false,
  ): Promise<string | null> {
    const bot = this.callbacks?.getBot(botId);
    if (!bot) {
      return null;
    }
    if (bot.wsToken && !rt.bypassWsToken) {
      return bot.wsToken;
    }
    if (bot.authMode === 'basic' && !bot.refreshToken) {
      return null;
    }
    if (forceRefresh || isJwtExpiringSoon(bot.accessToken, 30_000)) {
      return await authCoordinator.refresh(botId);
    }
    return bot.accessToken ?? null;
  }

  private async openSocket(botId: string, rt: BotSocketRuntime, forceRefresh = false): Promise<void> {
    if (rt.stopped) {
      return;
    }
    const cb = this.callbacks;
    const bot = cb?.getBot(botId);
    if (!cb || !bot) {
      return;
    }

    const runMode = cb.getRunMode(botId);
    if (runMode === 'webserver' || runMode === 'backtest') {
      this.disconnect(botId, 'disabled');
      return;
    }

    rt.opening = true;
    this.setStatus(botId, rt.attempt > 0 ? 'reconnecting' : 'connecting');

    const token = await this.resolveWsToken(botId, rt, forceRefresh);
    rt.opening = false;
    if (rt.stopped) {
      return;
    }
    if (!token) {
      // Basic-only without wsToken or expired refresh -> halt WS loop and degrade to 5s REST
      this.startRestFallback(botId, rt);
      return;
    }

    let wsUrl: string;
    try {
      wsUrl = buildWsUrl(bot.baseUrl, token);
    } catch {
      this.startRestFallback(botId, rt);
      return;
    }
    rt.activeUrl = wsUrl;
    if (rt.ws) {
      try {
        rt.ws.onopen = null;
        rt.ws.onmessage = null;
        rt.ws.onerror = null;
        rt.ws.onclose = null;
        rt.ws.close();
      } catch {
        // Ignore
      }
      rt.ws = null;
    }

    let socket: WebSocket;
    try {
      socket = new WebSocket(wsUrl);
    } catch {
      this.scheduleReconnect(botId, rt, false);
      return;
    }
    rt.ws = socket;

    socket.onopen = () => {
      if (rt.stopped || rt.ws !== socket) {
        return;
      }
      if (rt.restFallbackTimer) {
        clearInterval(rt.restFallbackTimer);
        rt.restFallbackTimer = null;
      }
      rt.attempt = 0;
      rt.auth1008Count = 0;
      this.setStatus(botId, 'connected');
      socket.send(JSON.stringify({ type: 'subscribe', data: [...WS_SUBSCRIPTION_TOPICS] }));
      socket.send(JSON.stringify({ type: 'whitelist' }));
      this.armSilenceWatchdog(botId, rt);
    };

    socket.onmessage = (event) => {
      if (rt.stopped || rt.ws !== socket) {
        return;
      }
      rt.awaitingProbeReply = false;
      if (rt.probeTimeoutTimer) {
        clearTimeout(rt.probeTimeoutTimer);
        rt.probeTimeoutTimer = null;
      }
      this.armSilenceWatchdog(botId, rt);
      try {
        const parsed = JSON.parse(String(event.data)) as WsServerMessage;
        cb.onMessage(botId, parsed);
      } catch {
        // Malformed frame ignored safely
      }
    };

    socket.onerror = () => {
      // onclose handles reconnect cleanly
    };

    socket.onclose = (event) => {
      if (rt.stopped || rt.ws !== socket) {
        return;
      }
      rt.ws = null;
      rt.activeUrl = null;
      if (rt.silenceTimer) {
        clearTimeout(rt.silenceTimer);
        rt.silenceTimer = null;
      }
      if (rt.probeTimeoutTimer) {
        clearTimeout(rt.probeTimeoutTimer);
        rt.probeTimeoutTimer = null;
      }
      const isPolicyAuthClose = event.code === 1008;
      if (isPolicyAuthClose) {
        rt.auth1008Count += 1;
        const curBot = cb.getBot(botId);
        if (curBot?.wsToken && !rt.bypassWsToken) {
          if (curBot.authMode === 'jwt' && (curBot.accessToken || curBot.refreshToken)) {
            rt.bypassWsToken = true;
          } else {
            this.startRestFallback(botId, rt);
            return;
          }
        } else if (rt.auth1008Count >= 2) {
          this.startRestFallback(botId, rt);
          return;
        }
      }
      this.scheduleReconnect(botId, rt, isPolicyAuthClose);
    };
  }

  private armSilenceWatchdog(botId: string, rt: BotSocketRuntime): void {
    if (rt.silenceTimer) {
      clearTimeout(rt.silenceTimer);
    }
    rt.silenceTimer = setTimeout(() => {
      if (rt.stopped || !rt.ws || rt.ws.readyState !== WebSocket.OPEN) {
        return;
      }
      // Valid Freqtrade WS request (never illegal {"type":"ping"})
      rt.awaitingProbeReply = true;
      try {
        rt.ws.send(JSON.stringify({ type: 'whitelist' }));
      } catch {
        this.scheduleReconnect(botId, rt, false);
        return;
      }
      rt.probeTimeoutTimer = setTimeout(async () => {
        if (rt.stopped || !rt.awaitingProbeReply) {
          return;
        }
        const restOk = this.callbacks?.pingRest
          ? await this.callbacks.pingRest(botId).catch(() => false)
          : false;
        if (rt.stopped) {
          return;
        }
        if (!restOk || rt.awaitingProbeReply) {
          try {
            rt.ws?.close(4000, 'Silence probe timeout');
          } catch {
            // Ignore
          }
          rt.ws = null;
          this.scheduleReconnect(botId, rt, false);
        }
      }, WS_PROBE_REPLY_TIMEOUT_MS);
    }, WS_SILENCE_PROBE_MS);
  }

  private scheduleReconnect(botId: string, rt: BotSocketRuntime, forceRefresh: boolean): void {
    if (rt.stopped) {
      return;
    }
    const delayMs = computeBackoffMs(rt.attempt);
    rt.attempt += 1;
    this.setStatus(botId, 'reconnecting');
    // Keep UI fresh via REST fallback while WS is reconnecting
    if (!rt.restFallbackTimer && this.callbacks?.onRestFallbackPoll) {
      rt.restFallbackTimer = setInterval(() => {
        if (!rt.stopped) {
          void this.callbacks?.onRestFallbackPoll?.(botId);
        }
      }, WS_REST_FALLBACK_INTERVAL_MS);
    }
    rt.reconnectTimer = setTimeout(() => {
      rt.reconnectTimer = null;
      void this.openSocket(botId, rt, forceRefresh);
    }, delayMs);
  }
}

export const botWsManager = new BotWsManager();
