import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BotProfile } from '@/core/api/types';
import { WICK_WS_CLOSE_RESYNC } from '@/core/api/wickTypes';
import {
  WickStream,
  WICK_STALE_LONG_MS,
  WICK_STALE_MS,
  WICK_WS_GIVE_UP_ATTEMPTS,
  type WickSocketLike,
} from '@/core/wick/WickStream';
import { getSeriesSet, WICK_SERIES_CAPACITY } from '@/core/wick/seriesRegistry';
import { useWickStore } from '@/store/wickStore';
import { makeEvent, makeHb, makeSnapshot, makeState } from './fixtures';

class FakeSocket implements WickSocketLike {
  readyState = 0;
  onopen: ((ev: unknown) => void) | null = null;
  onmessage: ((ev: { data: unknown }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  onerror: ((ev: unknown) => void) | null = null;
  sent: string[] = [];
  closed = false;

  send(data: string): void {
    this.sent.push(data);
  }

  close(): void {
    this.closed = true;
    this.readyState = 3;
  }

  open(): void {
    this.readyState = 1;
    this.onopen?.({});
  }

  receive(payload: unknown): void {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }

  disconnect(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}

const BOT: BotProfile = {
  id: 'bot-1',
  name: 'wick-bot',
  baseUrl: 'http://127.0.0.1:8080',
  authMode: 'jwt',
  username: 'u',
  accessToken: 'tok-1',
  autoConnectWs: true,
};

async function flushMicrotasks(): Promise<void> {
  await Promise.resolve();
  await Promise.resolve();
}

describe('WickStream lifecycle, resync and ring buffer', () => {
  let nowMs: number;
  let sockets: FakeSocket[];
  let fetchSnapshot: ReturnType<typeof vi.fn>;
  let stream: WickStream;

  beforeEach(() => {
    vi.useFakeTimers();
    nowMs = 10_000;
    sockets = [];
    fetchSnapshot = vi.fn().mockResolvedValue(makeSnapshot(10));
    useWickStore.getState().bind(null);
    stream = new WickStream({
      getBot: (id) => (id === BOT.id ? BOT : undefined),
      createSocket: () => {
        const s = new FakeSocket();
        sockets.push(s);
        return s;
      },
      fetchSnapshot,
      resolveToken: async () => 'tok-1',
      now: () => nowMs,
      isVisible: () => true,
    });
  });

  afterEach(() => {
    stream.stop();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('sends hello, applies snapshot + ordered events, and resyncs on seq gap', async () => {
    stream.start(BOT.id);
    await flushMicrotasks();
    expect(sockets).toHaveLength(1);
    const sock = sockets[0];
    sock.open();

    expect(sock.sent.map((s) => JSON.parse(s))).toEqual([
      { type: 'hello', after_seq: 0, run_id: null },
      { type: 'visibility', visible: true },
    ]);

    sock.receive(makeSnapshot(2));
    expect(useWickStore.getState().conn).toBe('live');
    expect(useWickStore.getState().stream.lastSeq).toBe(2);

    // Duplicate seq=2 is ignored; seq=3 applies
    sock.receive(makeEvent(2));
    sock.receive(makeEvent(3));
    expect(useWickStore.getState().stream.lastSeq).toBe(3);

    // Gap seq=7 forces resyncing and sends fresh hello
    sock.receive(makeEvent(7));
    expect(useWickStore.getState().conn).toBe('resyncing');
    expect(JSON.parse(sock.sent[sock.sent.length - 1])).toEqual({
      type: 'hello',
      after_seq: 0,
      run_id: null,
    });

    // Recovery snapshot brings stream back to live
    sock.receive(makeSnapshot(7));
    expect(useWickStore.getState().conn).toBe('live');
    expect(useWickStore.getState().stream.lastSeq).toBe(7);
  });

  it('resets state on close code 4001 and requests a full snapshot on reconnect', async () => {
    stream.start(BOT.id);
    await flushMicrotasks();
    const s1 = sockets[0];
    s1.open();
    s1.receive(makeSnapshot(5));
    expect(useWickStore.getState().stream.lastSeq).toBe(5);

    s1.disconnect(WICK_WS_CLOSE_RESYNC);
    expect(useWickStore.getState().stream.runId).toBeNull();
    expect(useWickStore.getState().stream.lastSeq).toBe(0);

    await vi.advanceTimersByTimeAsync(2_000);
    await flushMicrotasks();
    expect(sockets).toHaveLength(2);
    sockets[1].open();
    expect(JSON.parse(sockets[1].sent[0])).toEqual({
      type: 'hello',
      after_seq: 0,
      run_id: null,
    });
  });

  it('transitions live -> stale -> degraded_rest on silence and polls REST snapshot', async () => {
    stream.start(BOT.id);
    await flushMicrotasks();
    const sock = sockets[0];
    sock.open();
    sock.receive(makeSnapshot(1));
    sock.receive(makeHb(1));
    expect(useWickStore.getState().conn).toBe('live');

    nowMs += WICK_STALE_MS + 100;
    await vi.advanceTimersByTimeAsync(1_000);
    expect(useWickStore.getState().conn).toBe('stale');

    nowMs += WICK_STALE_LONG_MS;
    await vi.advanceTimersByTimeAsync(1_000);
    await flushMicrotasks();
    expect(useWickStore.getState().conn).toBe('degraded_rest');
    expect(fetchSnapshot).toHaveBeenCalledWith(BOT.id);
    expect(useWickStore.getState().stream.lastSeq).toBe(10);
  });

  it('degrades to REST after consecutive WS close failures', async () => {
    stream.start(BOT.id);
    for (let i = 0; i < WICK_WS_GIVE_UP_ATTEMPTS; i += 1) {
      await flushMicrotasks();
      sockets[sockets.length - 1].disconnect(1006);
      await vi.advanceTimersByTimeAsync(35_000);
    }
    await flushMicrotasks();
    expect(useWickStore.getState().conn).toBe('degraded_rest');
    expect(fetchSnapshot).toHaveBeenCalled();
  });

  it('bounds ring buffer memory under a 3000-frame tick storm', async () => {
    stream.start(BOT.id);
    await flushMicrotasks();
    const sock = sockets[0];
    sock.open();
    sock.receive(makeSnapshot(1));

    const total = WICK_SERIES_CAPACITY + 600;
    for (let i = 1; i <= total; i += 1) {
      sock.receive(makeState('BTC/USDT', { ts_ms: 10_000 + i * 500, price: 60_000 - i }));
    }
    const ring = getSeriesSet('BTC/USDT').price;
    expect(ring.length).toBe(WICK_SERIES_CAPACITY);
    const pairs = ring.toPairs();
    expect(pairs[pairs.length - 1][1]).toBe(60_000 - total);
  });
});
