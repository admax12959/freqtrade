import { authCoordinator, isJwtExpiringSoon } from '@/core/api/authCoordinator';
import { wickApi } from '@/core/api/wickApi';
import {
  WICK_WS_CLOSE_RESYNC,
  type WickClientFrame,
  type WickServerFrame,
  type WickSnapshotFrame,
} from '@/core/api/wickTypes';
import type { BotProfile } from '@/core/api/types';
import { buildWsUrl, computeBackoffMs, WS_REST_FALLBACK_INTERVAL_MS } from '@/core/ws/BotWsManager';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';
import {
  canTransitionWickConn,
  IllegalWickTransition,
  transitionWickConn,
  type WickConnEvent,
} from './connection';

/** Heartbeats arrive every 1s; 3s without any frame means the link is stale. */
export const WICK_STALE_MS = 3_000;
export const WICK_STALE_LONG_MS = 10_000;
/** Consecutive failed connection attempts before degrading to REST snapshots. */
export const WICK_WS_GIVE_UP_ATTEMPTS = 4;
const WATCHDOG_MS = 1_000;

export interface WickSocketLike {
  readyState: number;
  onopen: ((ev: unknown) => void) | null;
  onmessage: ((ev: { data: unknown }) => void) | null;
  onclose: ((ev: { code: number }) => void) | null;
  onerror: ((ev: unknown) => void) | null;
  send: (data: string) => void;
  close: () => void;
}

export interface WickStreamDeps {
  getBot: (botId: string) => BotProfile | undefined;
  createSocket: (url: string) => WickSocketLike;
  fetchSnapshot: (botId: string) => Promise<WickSnapshotFrame>;
  resolveToken: (bot: BotProfile, forceRefresh: boolean) => Promise<string | null>;
  now: () => number;
  isVisible: () => boolean;
}

const WS_OPEN = 1;

const defaultDeps: WickStreamDeps = {
  getBot: (botId) => useBotStore.getState().bots.find((b) => b.id === botId),
  createSocket: (url) => new WebSocket(url) as unknown as WickSocketLike,
  fetchSnapshot: (botId) => wickApi.getSnapshot(botId),
  resolveToken: async (bot, forceRefresh) => {
    if (bot.wsToken) {
      return bot.wsToken;
    }
    if (forceRefresh || isJwtExpiringSoon(bot.accessToken, 30_000)) {
      return await authCoordinator.refresh(bot.id);
    }
    return bot.accessToken ?? null;
  },
  now: () => Date.now(),
  isVisible: () => typeof document === 'undefined' || !document.hidden,
};

export function buildWickWsUrl(baseUrl: string, token: string): string {
  return buildWsUrl(baseUrl, token).replace('/api/v1/message/ws', '/api/v1/wick/ws');
}

export class WickStream {
  private readonly deps: WickStreamDeps;
  private botId: string | null = null;
  private socket: WickSocketLike | null = null;
  private attempt = 0;
  private forceRefresh = false;
  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private watchdog: ReturnType<typeof setInterval> | null = null;
  private restTimer: ReturnType<typeof setInterval> | null = null;
  private visibilityHandler: (() => void) | null = null;

  constructor(deps: Partial<WickStreamDeps> = {}) {
    this.deps = { ...defaultDeps, ...deps };
  }

  start(botId: string): void {
    if (this.botId === botId && useWickStore.getState().conn !== 'closed') {
      return;
    }
    this.stop();
    this.botId = botId;
    useWickStore.getState().bind(botId);
    this.attempt = 0;
    this.dispatch('START');
    this.watchdog = setInterval(() => this.tickWatchdog(), WATCHDOG_MS);
    if (typeof document !== 'undefined') {
      this.visibilityHandler = () => this.send({ type: 'visibility', visible: this.deps.isVisible() });
      document.addEventListener('visibilitychange', this.visibilityHandler);
    }
    void this.connect();
  }

  stop(): void {
    this.clearTimers();
    if (this.visibilityHandler && typeof document !== 'undefined') {
      document.removeEventListener('visibilitychange', this.visibilityHandler);
    }
    this.visibilityHandler = null;
    this.detachSocket();
    if (this.botId !== null && useWickStore.getState().conn !== 'closed') {
      this.dispatch('STOP');
    }
    this.botId = null;
  }

  private clearTimers(): void {
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
    if (this.watchdog) {
      clearInterval(this.watchdog);
      this.watchdog = null;
    }
    this.stopRestPolling();
  }

  private stopRestPolling(): void {
    if (this.restTimer) {
      clearInterval(this.restTimer);
      this.restTimer = null;
    }
  }

  private detachSocket(): void {
    const s = this.socket;
    this.socket = null;
    if (!s) {
      return;
    }
    s.onopen = null;
    s.onmessage = null;
    s.onclose = null;
    s.onerror = null;
    try {
      s.close();
    } catch {
      // already closed
    }
  }

  /** Applies a connection event; an illegal transition is a protocol fault and resets. */
  private dispatch(event: WickConnEvent): void {
    const store = useWickStore.getState();
    try {
      store.setConn(transitionWickConn(store.conn, event));
    } catch (err) {
      if (err instanceof IllegalWickTransition) {
        store.setConn(transitionWickConn(store.conn, 'RESET'));
        this.scheduleReconnect(true);
        return;
      }
      throw err;
    }
  }

  private dispatchIfLegal(event: WickConnEvent): void {
    if (canTransitionWickConn(useWickStore.getState().conn, event)) {
      this.dispatch(event);
    }
  }

  private send(frame: WickClientFrame): void {
    if (this.socket && this.socket.readyState === WS_OPEN) {
      this.socket.send(JSON.stringify(frame));
    }
  }

  private async connect(): Promise<void> {
    const botId = this.botId;
    if (botId === null) {
      return;
    }
    const bot = this.deps.getBot(botId);
    if (!bot) {
      this.scheduleReconnect(false);
      return;
    }
    const token = await this.deps.resolveToken(bot, this.forceRefresh).catch(() => null);
    this.forceRefresh = false;
    if (this.botId !== botId) {
      return;
    }
    if (!token) {
      this.giveUpWs();
      return;
    }
    let url: string;
    try {
      url = buildWickWsUrl(bot.baseUrl, token);
    } catch {
      this.giveUpWs();
      return;
    }
    this.detachSocket();
    let socket: WickSocketLike;
    try {
      socket = this.deps.createSocket(url);
    } catch {
      this.scheduleReconnect(false);
      return;
    }
    this.socket = socket;
    socket.onopen = () => {
      if (this.socket !== socket) {
        return;
      }
      const { runId, lastSeq } = useWickStore.getState().stream;
      this.send({ type: 'hello', after_seq: runId === null ? 0 : lastSeq, run_id: runId });
      this.send({ type: 'visibility', visible: this.deps.isVisible() });
    };
    socket.onmessage = (ev) => {
      if (this.socket !== socket) {
        return;
      }
      this.onFrame(String(ev.data));
    };
    socket.onclose = (ev) => {
      if (this.socket !== socket) {
        return;
      }
      this.socket = null;
      if (ev.code === 1008) {
        this.forceRefresh = true;
      }
      this.onSocketClosed(ev.code);
    };
    socket.onerror = () => {
      // onclose follows; nothing to do here.
    };
  }

  private onFrame(raw: string): void {
    let frame: WickServerFrame;
    try {
      frame = JSON.parse(raw) as WickServerFrame;
    } catch {
      return;
    }
    const store = useWickStore.getState();
    const outcome = store.ingest(frame, this.deps.now());
    this.attempt = 0;
    this.stopRestPolling();
    if (outcome === 'resync') {
      this.dispatchIfLegal('GAP');
      this.send({ type: 'hello', after_seq: 0, run_id: null });
      return;
    }
    this.dispatchIfLegal(frame.kind === 'snapshot' ? 'SNAPSHOT' : 'FRAME');
  }

  private onSocketClosed(code: number): void {
    this.attempt += 1;
    if (code === WICK_WS_CLOSE_RESYNC) {
      // Server told us to resync: next hello must request a snapshot.
      useWickStore.getState().reset();
    }
    this.dispatchIfLegal('CLOSE');
    if (this.attempt >= WICK_WS_GIVE_UP_ATTEMPTS) {
      this.giveUpWs();
      return;
    }
    this.scheduleReconnect(false);
  }

  private scheduleReconnect(immediate: boolean): void {
    if (this.botId === null) {
      return;
    }
    if (this.reconnectTimer) {
      clearTimeout(this.reconnectTimer);
    }
    const delay = immediate ? 0 : computeBackoffMs(Math.max(0, this.attempt - 1));
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      void this.connect();
    }, delay);
  }

  private giveUpWs(): void {
    this.dispatchIfLegal('GIVE_UP_WS');
    this.startRestPolling();
    // Keep trying WebSocket at max backoff so the stream recovers by itself.
    this.scheduleReconnect(false);
  }

  private startRestPolling(): void {
    if (this.restTimer || this.botId === null) {
      return;
    }
    const botId = this.botId;
    const poll = async (): Promise<void> => {
      try {
        const snap = await this.deps.fetchSnapshot(botId);
        if (this.botId !== botId || useWickStore.getState().conn !== 'degraded_rest') {
          return;
        }
        useWickStore.getState().ingest({ ...snap, kind: 'snapshot', reset: true }, this.deps.now());
      } catch {
        // Stay degraded; the banner already says data is not live.
      }
    };
    void poll();
    this.restTimer = setInterval(() => void poll(), WS_REST_FALLBACK_INTERVAL_MS);
  }

  private tickWatchdog(): void {
    const { lastFrameAtMs, conn } = useWickStore.getState();
    if (lastFrameAtMs === null) {
      return;
    }
    const silent = this.deps.now() - lastFrameAtMs;
    if (silent >= WICK_STALE_LONG_MS && conn === 'stale') {
      this.dispatch('SILENT_LONG');
      this.startRestPolling();
    } else if (silent >= WICK_STALE_MS && (conn === 'live' || conn === 'resyncing')) {
      this.dispatch('SILENT');
    }
  }
}

export const wickStream = new WickStream();
