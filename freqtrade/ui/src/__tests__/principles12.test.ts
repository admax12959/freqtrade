import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { authCoordinator } from '@/core/api/authCoordinator';
import { ApiError, botFetch, configureApiClient } from '@/core/api/client';
import {
  resetOptimisticEpochsForTest,
  runOptimisticEntityMutation,
} from '@/core/api/optimistic';
import { probeGate } from '@/core/api/probeGate';
import type { BotProfile } from '@/core/api/types';
import { isCapabilitySatisfied } from '@/core/capability/BotCapabilityGuard';
import { resourceCoordinator } from '@/core/state/epochResource';
import { evaluateGates, safeEvery, safeRatio } from '@/core/state/selectors';
import { useCoyoteBoolean, useCoyoteGrace } from '@/core/timing/useCoyoteGrace';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { resolveImpactMantineBg, useImpactFrame } from '@/core/timing/useImpactFrame';
import {
  BotWsManager,
  WS_BACKOFF_MAX_MS,
  WS_BACKOFF_MIN_MS,
  WS_PROBE_REPLY_TIMEOUT_MS,
  WS_SILENCE_PROBE_MS,
  computeBackoffMs,
} from '@/core/ws/BotWsManager';
import { mergeAnalyzedDataFrame, parseWireDataFrame } from '@/core/ws/dfPatcher';

function makeBot(overrides: Partial<BotProfile> = {}): BotProfile {
  return {
    id: 'bot-1',
    name: 'Test Bot',
    baseUrl: 'http://127.0.0.1:8080',
    authMode: 'jwt',
    username: 'freqtrader',
    accessToken: 'access-old',
    refreshToken: 'refresh-1',
    autoConnectWs: true,
    ...overrides,
  };
}

describe('12 Engineering Principles — Core Logic & Hooks', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    resetOptimisticEpochsForTest();
    authCoordinator.resetForTest();
    probeGate.resetForTest();
    resourceCoordinator.abortAll();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    resourceCoordinator.abortAll();
  });

  // Principle #1: Coyote Time
  it('1. Coyote Time: useCoyoteGrace(150) preserves value during 150ms grace and cancels on re-enter; useCoyoteBoolean latches only after full grace', () => {
    const { result } = renderHook(() => useCoyoteGrace<string>(150));

    act(() => {
      result.current.enter('BTC/USDT');
    });
    expect(result.current.isActive).toBe(true);
    expect(result.current.value).toBe('BTC/USDT');

    // Leave starts 150ms timer; still active at 100ms
    act(() => {
      result.current.leave();
    });
    act(() => {
      vi.advanceTimersByTime(100);
    });
    expect(result.current.isActive).toBe(true);
    expect(result.current.value).toBe('BTC/USDT');

    // Re-enter cancels teardown and retains active past 200ms
    act(() => {
      result.current.enter('ETH/USDT');
    });
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(result.current.isActive).toBe(true);
    expect(result.current.value).toBe('ETH/USDT');

    // Full un-cancelled leave clears at exactly 150ms
    act(() => {
      result.current.leave();
    });
    act(() => {
      vi.advanceTimersByTime(149);
    });
    expect(result.current.isActive).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.isActive).toBe(false);
    expect(result.current.value).toBeNull();

    // useCoyoteBoolean: brief glitch <1500ms never latches; continuous >=1500ms latches
    const { result: boolRes, rerender } = renderHook(
      ({ signal }: { signal: boolean }) => useCoyoteBoolean(signal, 1500),
      { initialProps: { signal: false } },
    );
    expect(boolRes.current).toBe(false);

    rerender({ signal: true });
    act(() => {
      vi.advanceTimersByTime(1400);
    });
    expect(boolRes.current).toBe(false);

    // Recovers before 1500ms -> resets grace
    rerender({ signal: false });
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(boolRes.current).toBe(false);

    // Continuous 1500ms outage -> latches true, clears immediately on recovery
    rerender({ signal: true });
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    expect(boolRes.current).toBe(true);

    rerender({ signal: false });
    expect(boolRes.current).toBe(false);
  });

  // Principle #2: Hitstop
  it('2. Hitstop: useHitstop(400) fires 0 times on cancel/Escape/second-click within 400ms, and fires exactly once after full 400ms', async () => {
    const action = vi.fn().mockResolvedValue(undefined);
    const { result } = renderHook(() => useHitstop({ durationMs: 400 }));

    // Case A: Escape key within 400ms aborts cleanly
    act(() => {
      result.current.trigger(action);
    });
    expect(result.current.isArmed).toBe(true);
    act(() => {
      vi.advanceTimersByTime(200);
      window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }));
      vi.advanceTimersByTime(500);
    });
    expect(result.current.phase).toBe('idle');
    expect(action).not.toHaveBeenCalled();

    // Case B: cancel() within 400ms aborts cleanly
    act(() => {
      result.current.trigger(action);
    });
    act(() => {
      vi.advanceTimersByTime(399);
      result.current.cancel();
      vi.advanceTimersByTime(100);
    });
    expect(result.current.phase).toBe('idle');
    expect(action).not.toHaveBeenCalled();

    // Case C: Second click while armed aborts cleanly
    act(() => {
      result.current.trigger(action);
    });
    expect(result.current.isArmed).toBe(true);
    act(() => {
      result.current.trigger(action);
      vi.advanceTimersByTime(500);
    });
    expect(result.current.phase).toBe('idle');
    expect(action).not.toHaveBeenCalled();

    // Case D: Full 400ms elapses -> fires exactly once
    act(() => {
      result.current.trigger(action);
    });
    expect(result.current.isArmed).toBe(true);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(action).toHaveBeenCalledTimes(1);
    expect(result.current.phase).toBe('idle');
  });

  // Principle #3: Impact Frame
  it('3. Impact Frame: useImpactFrame(180) + resolveImpactMantineBg use dark green.9/red.9 vs light green.1/red.1 and auto-clear at 180ms', () => {
    expect(resolveImpactMantineBg('gain', 'dark')).toBe('green.9');
    expect(resolveImpactMantineBg('loss', 'dark')).toBe('red.9');
    expect(resolveImpactMantineBg('gain', 'light')).toBe('green.1');
    expect(resolveImpactMantineBg('loss', 'light')).toBe('red.1');
    expect(resolveImpactMantineBg('neutral', 'dark')).toBe('blue.9');
    expect(resolveImpactMantineBg('neutral', 'light')).toBe('blue.1');
    expect(resolveImpactMantineBg(null, 'dark')).toBeUndefined();

    const { result } = renderHook(() => useImpactFrame(180));
    act(() => {
      result.current.triggerImpact('trade-42', 'gain');
      result.current.triggerImpact('trade-99', 'loss');
    });

    expect(result.current.getImpactBg('trade-42', 'dark')).toBe('green.9');
    expect(result.current.getImpactBg('trade-42', 'light')).toBe('green.1');
    expect(result.current.getImpactBg('trade-99', 'dark')).toBe('red.9');
    expect(result.current.getImpactBg('trade-99', 'light')).toBe('red.1');

    act(() => {
      vi.advanceTimersByTime(179);
    });
    expect(result.current.getImpact('trade-42')).toBe('gain');
    expect(result.current.getImpact('trade-99')).toBe('loss');

    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current.getImpact('trade-42')).toBeNull();
    expect(result.current.getImpact('trade-99')).toBeNull();
    expect(result.current.getImpactBg('trade-42', 'dark')).toBeUndefined();
  });

  // Principle #4: Perceived Latency
  it('4. Perceived Latency: useDelayedBusy(120, 250) hides 60ms fetch completely, shows 200ms fetch at 120ms and holds until 370ms', () => {
    const { result, rerender } = renderHook(
      ({ busy }: { busy: boolean }) => useDelayedBusy(busy, { delayMs: 120, minHoldMs: 250 }),
      { initialProps: { busy: true } },
    );

    // 60ms fast fetch -> 0 skeletons ever shown
    act(() => {
      vi.advanceTimersByTime(60);
    });
    expect(result.current).toBe(false);
    rerender({ busy: false });
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(result.current).toBe(false);

    // 200ms fetch -> hidden until 120ms, visible at 120ms, held until 120 + 250 = 370ms
    rerender({ busy: true });
    act(() => {
      vi.advanceTimersByTime(119);
    });
    expect(result.current).toBe(false);

    act(() => {
      vi.advanceTimersByTime(1); // t = 120ms
    });
    expect(result.current).toBe(true);

    act(() => {
      vi.advanceTimersByTime(80); // t = 200ms
    });
    rerender({ busy: false });
    expect(result.current).toBe(true);

    act(() => {
      vi.advanceTimersByTime(169); // t = 369ms
    });
    expect(result.current).toBe(true);

    act(() => {
      vi.advanceTimersByTime(1); // t = 370ms
    });
    expect(result.current).toBe(false);
  });

  // Principle #5: Optimistic UI
  it('5. Optimistic UI: runOptimisticEntityMutation rolls back failed entity WITHOUT clobbering concurrent successful mutation on another entity', async () => {
    const state = new Map<string, boolean>([
      ['provider-A', false],
      ['provider-B', false],
    ]);

    let rejectA!: (err: Error) => void;
    let resolveB!: (val: string) => void;

    const mutA = runOptimisticEntityMutation({
      entityKey: 'provider:bot1:A',
      applyOptimistic: () => state.set('provider-A', true),
      rollbackEntity: () => state.set('provider-A', false),
      execute: () =>
        new Promise<string>((_, reject) => {
          rejectA = reject;
        }),
      notifyOnError: false,
    });

    const mutB = runOptimisticEntityMutation({
      entityKey: 'provider:bot1:B',
      applyOptimistic: () => state.set('provider-B', true),
      rollbackEntity: () => state.set('provider-B', false),
      execute: () =>
        new Promise<string>((resolve) => {
          resolveB = resolve;
        }),
      onSuccess: () => state.set('provider-B', true),
      notifyOnError: false,
    });

    // Immediate t=0 optimistic state for both entities
    expect(state.get('provider-A')).toBe(true);
    expect(state.get('provider-B')).toBe(true);

    // B succeeds first, A fails later
    resolveB('ok');
    const resB = await mutB;
    expect(resB.ok).toBe(true);
    expect(state.get('provider-B')).toBe(true);

    rejectA(new Error('500 Server Error'));
    const resA = await mutA;
    expect(resA.ok).toBe(false);

    // Only entity A rolled back; entity B remains untouched
    expect(state.get('provider-A')).toBe(false);
    expect(state.get('provider-B')).toBe(true);
  });

  // Principle #6: Graceful Degradation (capability helper)
  it('6. Graceful Degradation: isCapabilitySatisfied separates trading vs webserver modes cleanly', () => {
    expect(isCapabilitySatisfied('trading', 'live')).toBe(true);
    expect(isCapabilitySatisfied('trading', 'dry_run')).toBe(true);
    expect(isCapabilitySatisfied('trading', 'webserver')).toBe(false);
    expect(isCapabilitySatisfied('webserver', 'webserver')).toBe(true);
    expect(isCapabilitySatisfied('webserver', 'dry_run')).toBe(false);
    expect(isCapabilitySatisfied('any', 'webserver')).toBe(true);
  });

  // Principle #9: Liveness
  it('9. Liveness: client.ts aborts on timeout with ApiError(408), BotWsManager uses bounded [1000, 30000]ms backoff and never emits ping frames', async () => {
    const bot = makeBot();
    configureApiClient((id) => (id === bot.id ? bot : undefined));

    const fetchMock = vi.fn((_url: string, init?: RequestInit) => {
      return new Promise<Response>((_resolve, reject) => {
        init?.signal?.addEventListener('abort', () => {
          reject(new DOMException('Aborted', 'AbortError'));
        });
      });
    });
    vi.stubGlobal('fetch', fetchMock);

    const pending = botFetch(bot.id, '/status', { timeoutMs: 250 });
    const assertion = expect(pending).rejects.toMatchObject({
      name: 'ApiError',
      status: 408,
      isTimeout: true,
    } satisfies Partial<ApiError>);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(250);
    });
    await assertion;

    // Backoff bounds [1000, 30000]ms across all attempts and rng extremes
    for (let attempt = 0; attempt <= 20; attempt += 1) {
      for (const r of [0, 0.5, 1]) {
        const delay = computeBackoffMs(attempt, () => r);
        expect(delay).toBeGreaterThanOrEqual(WS_BACKOFF_MIN_MS);
        expect(delay).toBeLessThanOrEqual(WS_BACKOFF_MAX_MS);
      }
    }

    // BotWsManager silence probe sends valid whitelist request, never illegal {"type":"ping"}
    const sentPayloads: string[] = [];
    class MockWebSocket {
      static readonly OPEN = 1;
      readyState = 1;
      onopen: (() => void) | null = null;
      onmessage: ((e: { data: string }) => void) | null = null;
      onerror: (() => void) | null = null;
      onclose: ((e: { code: number }) => void) | null = null;
      constructor(public readonly url: string) {
        queueMicrotask(() => this.onopen?.());
      }
      send(data: string) {
        sentPayloads.push(data);
      }
      close(code = 1000) {
        this.readyState = 3;
        this.onclose?.({ code });
      }
    }
    vi.stubGlobal('WebSocket', MockWebSocket);

    const statuses: string[] = [];
    const wsManager = new BotWsManager();
    wsManager.configure({
      getBot: (id) => (id === bot.id ? { ...bot, accessToken: undefined, wsToken: 'ws-tok' } : undefined),
      getRunMode: () => 'dry_run',
      onStatusChange: (_id, status) => statuses.push(status),
      onMessage: () => {},
      pingRest: vi.fn().mockResolvedValue(false),
    });

    wsManager.connect(bot.id);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(0);
    });
    expect(statuses).toContain('connected');

    // Advance 60s silence watchdog -> must send {"type":"whitelist","data":""}, zero "ping"
    await act(async () => {
      await vi.advanceTimersByTimeAsync(WS_SILENCE_PROBE_MS);
    });
    const parsedFrames = sentPayloads.map((raw) => JSON.parse(raw) as { type: string });
    expect(parsedFrames.some((f) => f.type === 'ping')).toBe(false);
    expect(parsedFrames.filter((f) => f.type === 'whitelist').length).toBeGreaterThanOrEqual(2);

    // Advance 10s probe reply timeout -> transitions cleanly to reconnecting
    await act(async () => {
      await vi.advanceTimersByTimeAsync(WS_PROBE_REPLY_TIMEOUT_MS);
    });
    expect(statuses).toContain('reconnecting');
    wsManager.disconnectAll();
  });

  // Principle #10: Deadlock Freedom
  it('10. Deadlock Freedom: 5 concurrent 401s trigger exactly 1 /token/refresh; refresh 401 terminates without recursion; probeGate serializes concurrent probes', async () => {
    let bot = makeBot({ accessToken: 'expired-jwt', refreshToken: 'refresh-jwt' });
    const clearTokens = vi.fn(() => {
      bot = { ...bot, accessToken: undefined, refreshToken: undefined };
    });
    const onAuthExpired = vi.fn();

    configureApiClient(() => bot);
    authCoordinator.configure({
      getBot: () => bot,
      setAccessToken: (_id, tok) => {
        bot = { ...bot, accessToken: tok };
      },
      clearTokens,
      onAuthExpired,
    });

    let refreshCalls = 0;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      if (url.endsWith('/api/v1/token/refresh')) {
        refreshCalls += 1;
        await new Promise((r) => setTimeout(r, 20));
        return new Response(JSON.stringify({ access_token: 'fresh-jwt' }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      const authHeader = (init?.headers as Record<string, string> | undefined)?.Authorization;
      if (authHeader === 'Bearer fresh-jwt') {
        return new Response(JSON.stringify({ ok: true }), {
          status: 200,
          headers: { 'content-type': 'application/json' },
        });
      }
      return new Response(JSON.stringify({ detail: 'Unauthorized' }), {
        status: 401,
        headers: { 'content-type': 'application/json' },
      });
    });

    vi.stubGlobal('fetch', fetchMock);
    authCoordinator.configure(
      {
        getBot: () => bot,
        setAccessToken: (_id, tok) => {
          bot = { ...bot, accessToken: tok };
        },
        clearTokens,
        onAuthExpired,
      },
      fetchMock as unknown as typeof fetch,
    );

    const calls = Promise.all([
      botFetch<{ ok: boolean }>(bot.id, '/status'),
      botFetch<{ ok: boolean }>(bot.id, '/balance'),
      botFetch<{ ok: boolean }>(bot.id, '/profit'),
      botFetch<{ ok: boolean }>(bot.id, '/count'),
      botFetch<{ ok: boolean }>(bot.id, '/locks'),
    ]);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(50);
    });

    const results = await calls;
    expect(results).toHaveLength(5);
    expect(results.every((r) => r.ok)).toBe(true);
    expect(refreshCalls).toBe(1);

    // Refresh returning 401 terminates cleanly without recursion
    refreshCalls = 0;
    bot = makeBot({ accessToken: 'expired-again', refreshToken: 'bad-refresh' });
    const failFetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith('/api/v1/token/refresh')) {
        refreshCalls += 1;
      }
      return new Response(JSON.stringify({ detail: 'Invalid refresh token' }), {
        status: 401,
        headers: { 'content-type': 'application/json' },
      });
    });
    vi.stubGlobal('fetch', failFetch);
    authCoordinator.configure(
      {
        getBot: () => bot,
        setAccessToken: (_id, tok) => {
          bot = { ...bot, accessToken: tok };
        },
        clearTokens,
        onAuthExpired,
      },
      failFetch as unknown as typeof fetch,
    );

    await expect(botFetch(bot.id, '/status')).rejects.toMatchObject({ status: 401 });
    expect(refreshCalls).toBe(1);
    expect(clearTokens).toHaveBeenCalledWith(bot.id);
    expect(onAuthExpired).toHaveBeenCalledWith(bot.id);

    // probeGate serializes concurrent probes per botId
    let releaseFirst!: () => void;
    const firstProbe = probeGate.run(
      'bot-1',
      () =>
        new Promise<string>((resolve) => {
          releaseFirst = () => resolve('probe-done');
        }),
    );
    expect(probeGate.isBusy('bot-1')).toBe(true);
    await expect(probeGate.run('bot-1', async () => 'second')).rejects.toThrow('PROBE_BUSY');

    // Different botId is isolated and runs concurrently
    await expect(probeGate.run('bot-2', async () => 'bot2-ok')).resolves.toBe('bot2-ok');

    releaseFirst();
    await expect(firstProbe).resolves.toBe('probe-done');
    expect(probeGate.isBusy('bot-1')).toBe(false);
  });

  // Principle #11: Linearizability
  it('11. Linearizability: resourceCoordinator discards slow #1 resolving after fast #2; dfPatcher parses double-JSON and merges snapshot + incremental frames by timestamp', async () => {
    const committed: string[] = [];
    let resolveSlow!: (val: string) => void;
    let resolveFast!: (val: string) => void;

    const slowReq = resourceCoordinator.run(
      'candles:bot-1',
      'bot-1',
      () =>
        new Promise<string>((resolve) => {
          resolveSlow = resolve;
        }),
      (val) => committed.push(val),
    );

    const fastReq = resourceCoordinator.run(
      'candles:bot-1',
      'bot-1',
      () =>
        new Promise<string>((resolve) => {
          resolveFast = resolve;
        }),
      (val) => committed.push(val),
    );

    resolveFast('fast-2');
    expect(await fastReq).toEqual({ committed: true, data: 'fast-2' });

    resolveSlow('slow-1');
    expect(await slowReq).toEqual({ committed: false });
    expect(committed).toEqual(['fast-2']);

    // dfPatcher double-JSON parsing + snapshot & incremental timestamp merge
    const snapshotWire = {
      __type__: 'dataframe' as const,
      __value__: JSON.stringify({
        columns: ['date', 'open', 'high', 'low', 'close', 'volume'],
        index: [0, 1, 2],
        data: [
          [1700000000000, 100, 105, 99, 104, 10],
          [1700000300000, 104, 106, 103, 105, 12],
          [1700000600000, 105, 108, 104, 107, 15],
        ],
      }),
    };

    const parsed = parseWireDataFrame(snapshotWire);
    expect(parsed?.columns).toEqual(['date', 'open', 'high', 'low', 'close', 'volume']);
    expect(parsed?.data).toHaveLength(3);

    const buf1 = mergeAnalyzedDataFrame(undefined, {
      botId: 'bot-1',
      pair: 'BTC/USDT',
      timeframe: '5m',
      df: snapshotWire,
    });
    expect(buf1?.data).toHaveLength(3);
    expect(buf1?.maxDateMs).toBe(1700000600000);

    // Incremental update: upserts 1700000600000 and appends 1700000900000
    const incWire = {
      __type__: 'dataframe' as const,
      __value__: JSON.stringify({
        columns: ['date', 'open', 'high', 'low', 'close', 'volume'],
        data: [
          [1700000600000, 105, 109, 104, 108.5, 22],
          [1700000900000, 108.5, 110, 108, 109, 8],
        ],
      }),
    };
    const buf2 = mergeAnalyzedDataFrame(buf1 ?? undefined, {
      botId: 'bot-1',
      pair: 'BTC/USDT',
      timeframe: '5m',
      df: incWire,
    });
    expect(buf2?.data).toHaveLength(4);
    expect(buf2?.data[2][4]).toBe(108.5);
    expect(buf2?.maxDateMs).toBe(1700000900000);

    // Stale incremental frame behind current maxDateMs must be dropped
    const staleWire = {
      __type__: 'dataframe' as const,
      __value__: JSON.stringify({
        columns: ['date', 'open', 'high', 'low', 'close', 'volume'],
        data: [[1700000300000, 104, 104, 104, 104, 1]],
      }),
    };
    const buf3 = mergeAnalyzedDataFrame(buf2 ?? undefined, {
      botId: 'bot-1',
      pair: 'BTC/USDT',
      timeframe: '5m',
      df: staleWire,
    });
    expect(buf3).toBe(buf2);
    expect(buf3?.data[1][4]).toBe(105);
  });

  // Principle #12: Vacuously True Prevention
  it('12. Vacuously True: evaluateGates([], 20) returns insufficient/false; safeRatio(0, 0) === null; safeEvery([]) === false', () => {
    const emptyGate = evaluateGates([], 20);
    expect(emptyGate.status).toBe('insufficient');
    expect(emptyGate.passed).toBe(false);
    expect(emptyGate.reasons[0]).toContain('insufficient_samples');

    expect(evaluateGates([{ error_class: 'NONE' }], 20)).toMatchObject({
      status: 'insufficient',
      passed: false,
    });

    const passingSamples = Array.from({ length: 20 }, () => ({ error_class: 'NONE' }));
    expect(evaluateGates(passingSamples, 20)).toMatchObject({
      status: 'passed',
      passed: true,
    });

    expect(safeRatio(0, 0)).toBeNull();
    expect(safeRatio(10, 0)).toBeNull();
    expect(safeRatio(10, -1)).toBeNull();
    expect(safeRatio(Number.NaN, 5)).toBeNull();
    expect(safeRatio(3, 6)).toBe(0.5);

    expect(safeEvery([], () => true)).toBe(false);
    expect(safeEvery([1, 2], (x) => x > 0)).toBe(true);
  });
});
