import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import * as fc from 'fast-check';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  HISTORY_DEBOUNCE_MS,
  sortHistoryItems,
  WickHistoryView,
  type HistorySortKey,
} from '@/components/wick/records/WickHistoryView';
import { wickApi } from '@/core/api/wickApi';
import type {
  WickHistoryItem,
  WickHistoryResponse,
  WickLlmAnalysis,
} from '@/core/api/wickTypes';
import { initialWickStreamState } from '@/core/wick/reducer';
import { initI18n } from '@/i18n';
import { RecordsPage } from '@/pages/wick/RecordsPage';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';

vi.mock('@/components/charts/EChartBox', () => ({
  EChartBox: () => <div data-testid="mock-echart" />,
}));

vi.mock('@/core/api/wickApi', () => ({
  wickApi: {
    getHistoryWicks: vi.fn(),
    triggerHistoryBackfill: vi.fn(),
    listHistoryAnalyses: vi.fn(),
    analyzeHistory: vi.fn(),
    getHistoryLlmBundle: vi.fn(),
    listEpisodes: vi.fn(),
    getEpisode: vi.fn(),
    exportEpisodes: vi.fn(),
    replayEpisodes: vi.fn(),
  },
}));

const api = vi.mocked(wickApi);

function deferred<T>() {
  let resolve!: (v: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

function makeItem(symbol: string, overrides: Partial<WickHistoryItem> = {}): WickHistoryItem {
  const ts = overrides.ts_ms ?? 1_797_580_000_000;
  return {
    id: `${symbol}:${ts}`,
    symbol,
    ts_ms: ts,
    open: 100,
    high: 101,
    low: 98,
    close: 100,
    drawdown: 0.02,
    sigma_mad: 0.001,
    z_score: 4,
    rebound_in_bar: 0.5,
    ref_drawdown: 0.01,
    ref_source: 'okx',
    rho_venue: 0.9,
    basket_breadth: 0.2,
    regime: 'ISOLATED_WICK',
    reason_code: 'ISOLATED',
    touched_tier1: true,
    tier1_price: 99,
    shadow_entry_price: 99,
    shadow_hard_stop_price: 84,
    shadow_target_price: 100,
    recovery_half_life_s: 120,
    end_recovery_ratio: 0.8,
    shadow_exit_reason: 'wick_target',
    shadow_exit_price: 100,
    shadow_exit_offset_s: 120,
    shadow_exit_bar_ts_ms: ts + 120_000,
    shadow_pnl_bps: 10,
    max_rebound_pct: 0.01,
    max_adverse_pct: 0.002,
    candles: [[ts, 100, 101, 98, 100, 1]],
    ...overrides,
  };
}

function response(items: WickHistoryItem[]): WickHistoryResponse {
  return {
    summary: {
      total_wicks: items.length,
      regime_counts: { ISOLATED_WICK: items.length, MARKET_PANIC_LIQUIDITY: 0, ADVERSE_TREND_REGIME: 0 },
      touched_tier1_count: items.length,
      shadow_win_rate: 0.5,
      avg_shadow_pnl_bps: 5,
      median_recovery_half_life_s: 120,
      by_hour_utc: Array.from({ length: 24 }, (_, hour) => ({
        hour,
        ISOLATED_WICK: 0,
        MARKET_PANIC_LIQUIDITY: 0,
        ADVERSE_TREND_REGIME: 0,
      })),
      by_symbol: {},
    },
    items,
    symbols_scanned: ['BTC/USDT'],
    bars_per_symbol: {},
    okx_aligned: true,
    generated_at_ms: 1_797_580_500_000,
  };
}

function analysisFor(headline: string): WickLlmAnalysis {
  return {
    analysis_id: `llm-${headline}`,
    ts_ms: 1_797_580_600_000,
    provider_name: 'local',
    model: 'qwen-local',
    latency_ms: 100,
    scope: 'single',
    wick_count: 1,
    headline,
    regime_audit: 'audit',
    risk_warnings: [],
    parameter_suggestions: [],
    beginner_takeaway: '',
  };
}

/** Three wicks whose time, drop and PnL orders all differ. */
const THREE = [
  makeItem('AAA/USDT', { ts_ms: 1_000_000, drawdown: 0.01, shadow_pnl_bps: 10 }),
  makeItem('BBB/USDT', { ts_ms: 2_000_000, drawdown: 0.03, shadow_pnl_bps: -5 }),
  makeItem('CCC/USDT', { ts_ms: 3_000_000, drawdown: 0.02, shadow_pnl_bps: 20 }),
];

function Wrap({ children, path = '/' }: { children: ReactNode; path?: string }) {
  return (
    <MantineProvider env="test">
      <MemoryRouter initialEntries={[path]}>{children}</MemoryRouter>
    </MantineProvider>
  );
}

function rowSymbols(): string[] {
  return screen
    .getAllByTestId('wick-history-row')
    .map((row) => within(row).getAllByRole('cell')[1].textContent ?? '');
}

beforeAll(() => {
  initI18n('en');
});

beforeEach(() => {
  vi.resetAllMocks();
  api.listHistoryAnalyses.mockResolvedValue({ items: [] });
  useBotStore.setState({ activeBotId: 'bot-1' });
  useWickStore.setState({ stream: { ...initialWickStreamState(), mode: 'dry_run' } });
});

afterEach(() => {
  cleanup();
});

describe('sortHistoryItems', () => {
  const itemArb = fc
    .record({
      sym: fc.constantFrom('AAA/USDT', 'BBB/USDT', 'CCC/USDT'),
      ts: fc.integer({ min: 0, max: 50 }),
      dd: fc.integer({ min: 0, max: 5 }),
      z: fc.integer({ min: 0, max: 5 }),
      pnl: fc.integer({ min: -5, max: 5 }),
    })
    .map((r) =>
      makeItem(r.sym, { ts_ms: r.ts, drawdown: r.dd / 100, z_score: r.z, shadow_pnl_bps: r.pnl }),
    );
  const keyArb = fc.constantFrom<HistorySortKey>('time', 'drop', 'z', 'pnl');
  const value = (it: WickHistoryItem, k: HistorySortKey) =>
    k === 'time' ? it.ts_ms : k === 'drop' ? it.drawdown : k === 'z' ? it.z_score : it.shadow_pnl_bps;

  it('returns a permutation ordered by the key, with ties broken by id, without mutating input', () => {
    fc.assert(
      fc.property(fc.array(itemArb, { maxLength: 40 }), keyArb, fc.constantFrom('asc', 'desc'), (items, key, dir) => {
        const before = items.map((i) => i.id);
        const out = sortHistoryItems(items, key, dir as 'asc' | 'desc');
        expect(items.map((i) => i.id)).toEqual(before);
        expect([...out.map((i) => i.id)].sort()).toEqual([...before].sort());
        for (let i = 1; i < out.length; i++) {
          const d = value(out[i - 1], key) - value(out[i], key);
          if (d === 0) {
            expect(out[i - 1].id <= out[i].id).toBe(true);
          } else {
            expect(dir === 'asc' ? d < 0 : d > 0).toBe(true);
          }
        }
      }),
    );
  });
});

describe('WickHistoryView', () => {
  it('debounces preset changes into one request and drops a late response from an aborted one', async () => {
    const user = userEvent.setup();
    const slow = deferred<WickHistoryResponse>();
    api.getHistoryWicks
      .mockResolvedValueOnce(response([THREE[0]]))
      .mockReturnValueOnce(slow.promise)
      .mockResolvedValueOnce(response([THREE[2]]));

    render(
      <Wrap>
        <WickHistoryView botId="bot-1" />
      </Wrap>,
    );
    await waitFor(() => expect(rowSymbols()).toEqual(['AAA/USDT']));
    expect(api.getHistoryWicks).toHaveBeenCalledTimes(1);

    // Two quick changes inside one debounce window produce a single request.
    await user.click(screen.getByText('Custom'));
    await user.click(screen.getByText('Deep'));
    await waitFor(() => expect(api.getHistoryWicks).toHaveBeenCalledTimes(2), {
      timeout: HISTORY_DEBOUNCE_MS * 4,
    });
    expect(api.getHistoryWicks.mock.calls[1][1]).toMatchObject({ min_dd: 0.005, min_z: 3 });
    const slowSignal = api.getHistoryWicks.mock.calls[1][2]?.signal;

    await user.click(screen.getByText('Extreme'));
    await waitFor(() => expect(api.getHistoryWicks).toHaveBeenCalledTimes(3), {
      timeout: HISTORY_DEBOUNCE_MS * 4,
    });
    expect(slowSignal?.aborted).toBe(true);
    await waitFor(() => expect(rowSymbols()).toEqual(['CCC/USDT']));

    slow.resolve(response([THREE[1]]));
    await new Promise((r) => setTimeout(r, 20));
    expect(rowSymbols()).toEqual(['CCC/USDT']);
  });

  it('sorts by clickable headers and reports aria-sort', async () => {
    const user = userEvent.setup();
    api.getHistoryWicks.mockResolvedValue(response(THREE));
    render(
      <Wrap>
        <WickHistoryView botId="bot-1" />
      </Wrap>,
    );
    await waitFor(() => expect(rowSymbols()).toEqual(['CCC/USDT', 'BBB/USDT', 'AAA/USDT']));
    const timeTh = screen.getByTestId('wick-history-sort-time').closest('th');
    expect(timeTh).toHaveAttribute('aria-sort', 'descending');

    await user.click(screen.getByTestId('wick-history-sort-drop'));
    expect(rowSymbols()).toEqual(['BBB/USDT', 'CCC/USDT', 'AAA/USDT']);
    expect(screen.getByTestId('wick-history-sort-drop').closest('th')).toHaveAttribute(
      'aria-sort',
      'descending',
    );
    expect(timeTh).toHaveAttribute('aria-sort', 'none');

    await user.click(screen.getByTestId('wick-history-sort-drop'));
    expect(rowSymbols()).toEqual(['AAA/USDT', 'CCC/USDT', 'BBB/USDT']);
    expect(screen.getByTestId('wick-history-sort-drop').closest('th')).toHaveAttribute(
      'aria-sort',
      'ascending',
    );
  });

  it('steps the replay drawer with arrow keys and keeps each AI reply on its own wick', async () => {
    const user = userEvent.setup();
    api.getHistoryWicks.mockResolvedValue(response(THREE));
    const reply = deferred<WickLlmAnalysis>();
    api.analyzeHistory.mockReturnValueOnce(reply.promise);

    render(
      <Wrap>
        <WickHistoryView botId="bot-1" />
      </Wrap>,
    );
    await waitFor(() => expect(rowSymbols()).toHaveLength(3));

    await user.click(screen.getAllByRole('button', { name: 'Replay' })[0]);
    const position = await screen.findByTestId('wick-replay-position');
    expect(position).toHaveTextContent('1 / 3');
    expect(screen.getByTestId('wick-replay-prev')).toBeDisabled();
    expect(screen.getByRole('dialog')).toHaveTextContent('CCC/USDT');

    await user.click(screen.getByTestId('wick-replay-analyze'));
    expect(api.analyzeHistory).toHaveBeenCalledTimes(1);
    expect(api.analyzeHistory.mock.calls[0][1]).toMatchObject({ wick_id: THREE[2].id });

    await user.keyboard('{ArrowRight}');
    expect(screen.getByTestId('wick-replay-position')).toHaveTextContent('2 / 3');
    expect(screen.getByRole('dialog')).toHaveTextContent('BBB/USDT');

    reply.resolve(analysisFor('verdict-for-CCC'));
    await waitFor(() => expect(screen.getByTestId('wick-llm-result')).toHaveTextContent('verdict-for-CCC'));
    expect(screen.queryByTestId('wick-replay-analysis')).toBeNull();

    await user.keyboard('{ArrowLeft}');
    expect(screen.getByTestId('wick-replay-position')).toHaveTextContent('1 / 3');
    expect(screen.getByTestId('wick-replay-analysis')).toHaveTextContent('verdict-for-CCC');

    await user.keyboard('{ArrowRight}{ArrowRight}{ArrowRight}');
    expect(screen.getByTestId('wick-replay-position')).toHaveTextContent('3 / 3');
    expect(screen.getByTestId('wick-replay-next')).toBeDisabled();
  });

  it('switches multi-week history window and triggers 14d dual-venue backfill', async () => {
    const user = userEvent.setup();
    api.getHistoryWicks.mockResolvedValue(response(THREE));
    api.triggerHistoryBackfill.mockResolvedValue({
      started: true,
      backfill: {
        state: 'running',
        days: 14,
        symbols: ['BTC/USDT'],
        fetched_binance: 0,
        fetched_okx: 0,
        started_ms: 1,
        finished_ms: null,
        error: null,
      },
      coverage: {
        db_path: 'wick_history_1m.sqlite',
        generation: 1,
        total_binance_bars: 1000,
        total_okx_bars: 1000,
        min_coverage_hours: 16.7,
        symbols: {},
      },
    });

    render(
      <Wrap>
        <WickHistoryView botId="bot-1" />
      </Wrap>,
    );
    await waitFor(() => expect(api.getHistoryWicks).toHaveBeenCalledTimes(1));

    await user.click(screen.getByText('14d'));
    await waitFor(() => expect(api.getHistoryWicks).toHaveBeenCalledTimes(2), {
      timeout: HISTORY_DEBOUNCE_MS * 4,
    });
    expect(api.getHistoryWicks.mock.calls[1][1]).toMatchObject({ hours: 336 });

    await user.click(screen.getByTestId('wick-history-backfill-btn'));
    await waitFor(() => expect(api.triggerHistoryBackfill).toHaveBeenCalledWith('bot-1', { days: 14 }));
  });
});

describe('RecordsPage tabs', () => {
  function renderRecords(path: string) {
    return render(
      <Wrap path={path}>
        <Routes>
          <Route path="/wick/records" element={<RecordsPage />} />
          <Route path="/wick/records/:episodeId" element={<RecordsPage />} />
        </Routes>
      </Wrap>,
    );
  }

  beforeEach(() => {
    api.getHistoryWicks.mockResolvedValue(response(THREE));
    api.listEpisodes.mockResolvedValue({ items: [], next_cursor: null, total: 0 });
    api.getEpisode.mockReturnValue(new Promise(() => {}));
  });

  it('opens the history lab by default and mounts episodes only on first visit', async () => {
    const user = userEvent.setup();
    renderRecords('/wick/records');
    expect(screen.getByRole('tab', { name: 'Past wicks' })).toHaveAttribute('aria-selected', 'true');
    await waitFor(() => expect(api.getHistoryWicks).toHaveBeenCalledTimes(1));
    expect(api.listEpisodes).not.toHaveBeenCalled();

    await user.click(screen.getByRole('tab', { name: 'Decision records' }));
    await waitFor(() => expect(api.listEpisodes).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('tab', { name: 'Decision records' })).toHaveAttribute(
      'aria-selected',
      'true',
    );

    await user.click(screen.getByRole('tab', { name: 'Past wicks' }));
    expect(api.getHistoryWicks).toHaveBeenCalledTimes(1);
  });

  it('forces the episodes tab for an episode deep link', async () => {
    renderRecords(`/wick/records/${encodeURIComponent('run-1:BTC/USDT:42')}`);
    expect(screen.getByRole('tab', { name: 'Decision records' })).toHaveAttribute(
      'aria-selected',
      'true',
    );
    await waitFor(() => expect(api.listEpisodes).toHaveBeenCalledTimes(1));
    expect(api.getHistoryWicks).not.toHaveBeenCalled();
  });
});
