import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { Notifications } from '@mantine/notifications';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { HaltControl } from '@/components/wick/HaltControl';
import { ModeBadge } from '@/components/wick/ModeBadge';
import { WickBannerView } from '@/components/wick/WickBannerView';
import { WickHistoryView } from '@/components/wick/records/WickHistoryView';
import { approvalsApi } from '@/core/api/approvalsApi';
import { resetOptimisticEpochsForTest } from '@/core/api/optimistic';
import type { PendingApprovalSignal } from '@/core/api/types';
import { wickApi } from '@/core/api/wickApi';
import type { WickMode, WickStatus } from '@/core/api/wickTypes';
import { initI18n } from '@/i18n';
import { InspectorPage } from '@/pages/wick/InspectorPage';
import { SymbolsPage } from '@/pages/wick/SymbolsPage';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';
import { makeEvent, makeHb, makeSnapshot, makeState } from './fixtures';

vi.mock('@/components/charts/EChartBox', () => ({
  EChartBox: ({ height }: { height?: number | string }) => (
    <div data-testid="mock-echart" data-height={height} />
  ),
}));

function Wrapper({ children, path = '/wick' }: { children: ReactNode; path?: string }) {
  return (
    <MantineProvider defaultColorScheme="dark">
      <Notifications position="top-right" />
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/wick" element={children} />
          <Route path="/wick/symbols" element={children} />
          <Route path="*" element={children} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

function seedStream(mode: WickMode, opts: { confirmHb?: boolean; hbMode?: WickMode } = {}) {
  const store = useWickStore.getState();
  store.bind('bot-1');
  store.setConn('live');
  const now = Date.now();
  store.ingest(
    makeSnapshot(10, {
      mode,
      symbols: [
        makeState('BTC/USDT', {
          ts_ms: now,
          decided_at_ms: now - 1000,
          price: 61800,
          fsm_state: 'IDLE',
          gate_reason: 'EV_LCB_NONPOSITIVE',
          attribution: {
            status: 'LABELED',
            remaining_s: null,
            r_local: 0.062,
            r_ref: 0.011,
            rho_venue: 0.18,
            breadth: 0.15,
            major_z: -0.9,
            regime: 'ISOLATED_WICK',
            reason_code: 'VENUE_ISOLATED_CALM_MARKET',
          },
        }),
        makeState('ETH/USDT', {
          ts_ms: now,
          decided_at_ms: now - 500,
          price: 3412.5,
          fsm_state: 'QUOTING',
          gate_reason: 'ELIGIBLE',
          quote: {
            tier: 2,
            price: 3412.5,
            qty: 0.4,
            filled_qty: 0,
            phase: 'PENDING_APPROVAL',
            approval_signal_id: 'SIG-1',
          },
        }),
        makeState('BNB/USDT', { ts_ms: now, decided_at_ms: now - 500, price: 610 }),
      ],
    }),
    now,
  );
  if (opts.confirmHb !== false) {
    store.ingest(
      makeHb(10, {
        mode: opts.hbMode ?? mode,
        portfolio_budget: { limit: 1000, pending_approval: 200, resting: 150, position: 600 },
      }),
      now,
    );
  }
}

function makeApproval(overrides: Partial<PendingApprovalSignal> = {}): PendingApprovalSignal {
  return {
    id: 'SIG-1',
    kind: 'entry',
    pair: 'ETH/USDT',
    side: 'long',
    trade_id: null,
    ref_price: 3412.5,
    stake_amount: 1365,
    leverage: 1,
    notional: 1365,
    stoploss_price: 2900,
    take_profit_price: 3600,
    timeframe: '1m',
    entry_tag: 'wick_tier_2',
    confidence: 0.8,
    risk_scale: 1,
    reasoning: 'wick quote',
    trace_id: 'run-1:ETH/USDT:10',
    ta_summary: '',
    account_summary: '',
    risk_note: '',
    brief_text: '',
    created_at: new Date(Date.now() - 5_000).toISOString(),
    expires_at: new Date(Date.now() + 120_000).toISOString(),
    ttl_remaining_secs: 120,
    status: 'pending',
    decision_note: '',
    executed_trade_id: null,
    decision_channel: null,
    decided_at: null,
    ...overrides,
  };
}

function makeStatus(mode: WickMode = 'dry_run'): WickStatus {
  return {
    mode,
    run_id: 'run-1',
    boot_state: 'READY',
    head_seq: 10,
    halted_reason: null,
    manual_approval_required: true,
    symbols: [
      {
        symbol: 'BTC/USDT',
        admission: 'OPEN',
        effective_admission: 'OPEN',
        fsm_state: 'IDLE',
        position_qty: 0,
        open_order_count: 0,
        budget_used: 0,
        last_episode_ts_ms: null,
      },
      {
        symbol: 'ETH/USDT',
        admission: 'OPEN',
        effective_admission: 'OPEN',
        fsm_state: 'QUOTING',
        position_qty: 0.8,
        open_order_count: 1,
        budget_used: 350,
        last_episode_ts_ms: Date.now() - 60_000,
      },
      {
        symbol: 'BNB/USDT',
        admission: 'OPEN',
        effective_admission: 'DRAINING',
        fsm_state: 'IN_POSITION',
        position_qty: 2,
        open_order_count: 0,
        budget_used: 150,
        last_episode_ts_ms: Date.now() - 120_000,
      },
    ],
  };
}

beforeAll(() => {
  initI18n('zh-CN');
});

beforeEach(async () => {
  const i18n = initI18n('zh-CN');
  await i18n.changeLanguage('zh-CN');
  resetOptimisticEpochsForTest();
  useBotStore.setState({
    bots: [
      {
        id: 'bot-1',
        name: 'wick-bot',
        baseUrl: 'http://127.0.0.1:8080',
        authMode: 'jwt',
        username: 'u',
        accessToken: 'tok',
        autoConnectWs: false,
      },
    ],
    activeBotId: 'bot-1',
    runtimeByBot: { 'bot-1': createEmptyBotRuntime() },
  });
  useWickStore.getState().bind(null);
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('ModeBadge single control point (zh-CN)', () => {
  it.each<[WickMode, string]>([
    ['test', '[测试模式]'],
    ['dry_run', '[模拟盘模式]'],
    ['live', '[实战模式]'],
  ])('renders %s as %s when snapshot and heartbeat agree', (mode, expected) => {
    seedStream(mode);
    render(
      <Wrapper>
        <ModeBadge />
      </Wrapper>,
    );
    const badge = screen.getByTestId('wick-mode-badge');
    expect(badge).toHaveAttribute('data-mode', mode);
    expect(badge).toHaveTextContent(expected);
  });

  it('shows unconfirmed when snapshot and heartbeat modes disagree', () => {
    seedStream('live', { hbMode: 'dry_run' });
    render(
      <Wrapper>
        <ModeBadge />
      </Wrapper>,
    );
    const badge = screen.getByTestId('wick-mode-badge');
    expect(badge).toHaveAttribute('data-mode', 'unconfirmed');
    expect(badge).toHaveTextContent('模式未确认');
  });
});

describe('WickBannerView mutual exclusion and priority', () => {
  it('shows engine_halt over ref_stale and link_stale', () => {
    seedStream('dry_run');
    const now = Date.now();
    useWickStore.getState().setConn('stale');
    useWickStore.getState().ingest(
      makeHb(10, {
        halted_reason: 'RECONCILE_DIVERGENCE',
        feed: { own_age_ms: 5000, ref_age_ms: 9000, loop_lag_ms: 50, own_stale: true, ref_stale: true },
      }),
      now - 5_000,
    );
    render(
      <Wrapper>
        <WickBannerView />
      </Wrapper>,
    );
    const banners = screen.getAllByTestId('wick-banner');
    expect(banners).toHaveLength(1);
    expect(banners[0]).toHaveAttribute('data-kind', 'engine_halt');
    expect(banners[0]).toHaveTextContent('RECONCILE_DIVERGENCE');
  });

  it('shows ref_stale as secondary warning when own feed is healthy', () => {
    seedStream('dry_run');
    const now = Date.now();
    useWickStore.getState().ingest(
      makeHb(10, {
        feed: { own_age_ms: 100, ref_age_ms: 9000, loop_lag_ms: 20, own_stale: false, ref_stale: true },
      }),
      now,
    );
    render(
      <Wrapper>
        <WickBannerView />
      </Wrapper>,
    );
    expect(screen.getByTestId('wick-banner')).toHaveAttribute('data-kind', 'ref_stale');
    expect(screen.getByTestId('wick-banner')).toHaveTextContent('归因学习已暂停');
  });

  it('shows link_stale when WS is silent and engine is healthy', () => {
    seedStream('dry_run');
    useWickStore.getState().setConn('stale');
    render(
      <Wrapper>
        <WickBannerView />
      </Wrapper>,
    );
    const banner = screen.getByTestId('wick-banner');
    expect(banner).toHaveAttribute('data-kind', 'link_stale');
    expect(banner).toHaveTextContent('行情推送中断');
  });
});

describe('InspectorPage and multi-channel ApprovalPanel sync', () => {
  it('keeps fixed focus by default, renders gate/attribution/budget, and syncs Discord conflict + Telegram WS event', async () => {
    seedStream('dry_run');
    const sig1 = makeApproval({ id: 'SIG-1', pair: 'ETH/USDT' });
    const sig2 = makeApproval({ id: 'SIG-2', pair: 'BTC/USDT' });
    const getApprovals = vi.spyOn(approvalsApi, 'getApprovals').mockResolvedValue({
      manual_approval_required: true,
      pending: [sig1, sig2],
      recent: [
        makeApproval({
          id: 'SIG-0',
          pair: 'BNB/USDT',
          status: 'approved',
          decision_channel: 'telegram',
          decided_at: new Date().toISOString(),
        }),
      ],
    });
    const approveSignal = vi.spyOn(approvalsApi, 'approveSignal').mockResolvedValue({
      ok: false,
      detail: 'already decided',
      signal: { ...sig1, status: 'approved', decision_channel: 'discord' },
    });

    render(
      <Wrapper path="/wick?s=BTC/USDT">
        <InspectorPage />
      </Wrapper>,
    );

    // Fixed focus stays on BTC/USDT even though ETH/USDT is QUOTING
    expect(screen.getByTestId('wick-rail-BTC/USDT')).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByTestId('wick-rail-ETH/USDT')).toHaveAttribute('data-active', 'true');
    expect(screen.getByTestId('wick-gate-table')).toBeInTheDocument();
    expect(screen.getByTestId('wick-attribution')).toHaveAttribute('data-status', 'LABELED');
    expect(screen.getByTestId('wick-attribution')).toHaveTextContent('0.18');
    // Budget 950 / 1000 >= 90% triggers warning
    expect(screen.getByTestId('wick-budget')).toHaveAttribute('data-warn', 'true');

    // Pending approvals appear and recent decision shows Telegram channel
    expect(await screen.findByTestId('wick-approval-SIG-1')).toBeInTheDocument();
    expect(screen.getByTestId('wick-approvals-recent')).toHaveTextContent('Telegram');

    // Approving SIG-1 when already approved on Discord surfaces the conflict cleanly
    const user = userEvent.setup();
    await user.click(screen.getByTestId('wick-approve-SIG-1'));
    await waitFor(() => expect(approveSignal).toHaveBeenCalledWith('bot-1', 'SIG-1'));
    expect(await screen.findByTestId('wick-approval-note-SIG-1')).toHaveTextContent('Discord');

    // Incoming WS APPROVAL event for SIG-2 hides SIG-2 immediately and triggers refresh
    const callsBefore = getApprovals.mock.calls.length;
    act(() => {
      useWickStore.getState().ingest(
        makeEvent(11, {
          event_kind: 'APPROVAL',
          symbol: 'BTC/USDT',
          payload: { signal_id: 'SIG-2', status: 'rejected', channel: 'telegram', expires_at_ms: null },
        }),
        Date.now(),
      );
    });
    expect(screen.queryByTestId('wick-approval-SIG-2')).not.toBeInTheDocument();
    await waitFor(() => expect(getApprovals.mock.calls.length).toBeGreaterThan(callsBefore));
  });
});

describe('SymbolsPage admission guardrails and explicit cancel confirmation', () => {
  it('enforces typed symbol confirmation in live mode and lists orders before cancel', async () => {
    seedStream('live');
    vi.spyOn(wickApi, 'getStatus').mockResolvedValue(makeStatus('live'));
    const setAdmission = vi.spyOn(wickApi, 'setAdmission').mockResolvedValue({
      symbol: 'ETH/USDT',
      admission: 'DRAINING',
      changed_seq: 12,
      open_orders: [
        { order_id: 'ORD-99', symbol: 'ETH/USDT', side: 'buy', price: 3412.5, qty: 0.4, tier: 2 },
      ],
    });
    const cancelOrders = vi.spyOn(wickApi, 'cancelOrders').mockResolvedValue({
      cancelled: ['ORD-99'],
      failed: [],
    });

    render(
      <Wrapper path="/wick/symbols">
        <SymbolsPage />
      </Wrapper>,
    );

    const ethToggle = await screen.findByTestId('wick-symbol-toggle-ETH/USDT');
    // BNB/USDT removed from whitelist -> disabled toggle + notice
    expect(screen.getByTestId('wick-symbol-toggle-BNB/USDT')).toBeDisabled();
    expect(screen.getByText('已从配置白名单移除,仅管理出场')).toBeInTheDocument();

    const user = userEvent.setup();
    await user.click(ethToggle);

    // Confirm button stays disabled until exact symbol name is typed in live mode
    const submit = await screen.findByTestId('wick-confirm-submit');
    expect(submit).toBeDisabled();
    const input = screen.getByRole('textbox');
    await user.type(input, 'ETH');
    expect(submit).toBeDisabled();
    await user.clear(input);
    await user.type(input, 'ETH/USDT');
    expect(submit).toBeEnabled();

    await user.click(submit);
    await waitFor(() =>
      expect(setAdmission).toHaveBeenCalledWith('bot-1', {
        symbol: 'ETH/USDT',
        state: 'DRAINING',
        confirm_symbol: 'ETH/USDT',
      }),
    );

    // Explicit cancel confirmation modal lists ORD-99; cancelOrders NOT called until confirmed
    expect(await screen.findByTestId('wick-cancel-order-ORD-99')).toHaveTextContent('3,412.5');
    expect(cancelOrders).not.toHaveBeenCalled();

    const cancelInput = screen.getByRole('textbox');
    await user.type(cancelInput, 'ETH/USDT');
    await user.click(screen.getByTestId('wick-confirm-submit'));
    await waitFor(() =>
      expect(cancelOrders).toHaveBeenCalledWith('bot-1', {
        order_ids: ['ORD-99'],
        confirm_symbol: 'ETH/USDT',
      }),
    );
  });

  it('disables admission toggles when mode is unconfirmed', async () => {
    seedStream('dry_run', { confirmHb: false });
    vi.spyOn(wickApi, 'getStatus').mockResolvedValue(makeStatus('dry_run'));

    render(
      <Wrapper path="/wick/symbols">
        <SymbolsPage />
      </Wrapper>,
    );

    expect(await screen.findByTestId('wick-symbol-toggle-BTC/USDT')).toBeDisabled();
    expect(screen.getByTestId('wick-symbol-toggle-ETH/USDT')).toBeDisabled();
  });
});

describe('HaltControl live resume confirmation', () => {
  it('requires typing RESUME in live mode and passes confirm_symbol to haltOrResume', async () => {
    seedStream('live');
    useWickStore.getState().ingest(
      makeHb(10, { mode: 'live', halted_reason: 'MANUAL_HALT' }),
      Date.now(),
    );
    const haltOrResume = vi.spyOn(wickApi, 'haltOrResume').mockResolvedValue({
      halted_reason: null,
      boot_state: 'READY',
      changed_seq: 11,
    });

    render(
      <Wrapper>
        <HaltControl />
      </Wrapper>,
    );

    const user = userEvent.setup();
    await user.click(screen.getByTestId('wick-halt-button'));
    const submit = await screen.findByTestId('wick-confirm-submit');
    expect(submit).toBeDisabled();
    await user.type(screen.getByRole('textbox'), 'RESUME');
    expect(submit).toBeEnabled();
    await user.click(submit);

    await waitFor(() =>
      expect(haltOrResume).toHaveBeenCalledWith('bot-1', {
        action: 'resume',
        confirm_symbol: 'RESUME',
      }),
    );
  });
});

describe('Observe-only banner and beginner real-time Wick Radar UI', () => {
  it('shows observe-only banner when execution_policy is observe_only and no higher-priority halt exists', () => {
    seedStream('live');
    useWickStore.getState().ingest(
      makeHb(10, { mode: 'live', execution_policy: 'observe_only' }),
      Date.now(),
    );
    render(
      <Wrapper>
        <WickBannerView />
      </Wrapper>,
    );
    expect(screen.getByTestId('wick-observe-banner')).toHaveTextContent('实战只观测模式');
  });

  it('renders plain-language summary, radar strip, and spike tape for live wick telemetry', () => {
    seedStream('live');
    const now = Date.now();
    useWickStore.getState().ingest(
      makeSnapshot(12, {
        mode: 'live',
        execution_policy: 'observe_only',
        symbols: [
          makeState('BTC/USDT', {
            ts_ms: now,
            decided_at_ms: now - 500,
            price: 44_300,
            gate_reason: 'COLD_START',
            wick_radar: {
              own_price: 44_300,
              own_candle_open: 45_000,
              own_candle_high: 45_020,
              own_candle_low: 44_100,
              own_wick_dd: 0.02,
              own_rebound_ratio: 0.222,
              own_wick_z: 4.5,
              ref_price: 44_290,
              ref_wick_dd: 0.019,
              venue_spread_bps: 2.26,
              rho_venue_live: 0.95,
              basket_total: 15,
              basket_dropping: 11,
              basket_breadth: 11 / 15,
              activity: 'MARKET_PANIC_SPIKE',
              theoretical_ladder: [
                {
                  tier: 0,
                  alpha: 0.95,
                  depth: 0.012,
                  limit_price: 43_768.4,
                  distance_pct: 0.012,
                  p_lcb: 0,
                  ev_lcb_bps: null,
                  posterior_obs: 0,
                },
              ],
              warmup: {
                z_count: 168,
                z_required: 30,
                returns_count: 168,
                returns_window: 168,
                posterior_obs: 0,
              },
            },
          }),
        ],
        events: [
          makeEvent(12, {
            symbol: 'BTC/USDT',
            event_kind: 'REF_SNAPSHOT',
            payload: {
              kind: 'live_wick_spike',
              activity: 'MARKET_PANIC_SPIKE',
              own_wick_dd: 0.02,
              own_wick_z: 4.5,
              own_rebound_ratio: 0.22,
              rho_venue: 0.95,
              basket_breadth: 0.73,
            },
          }),
        ],
      }),
      now,
    );
    useWickStore.getState().ingest(
      makeHb(12, { mode: 'live', execution_policy: 'observe_only' }),
      now,
    );

    render(
      <Wrapper>
        <InspectorPage />
      </Wrapper>,
    );

    expect(screen.getByTestId('wick-plain-summary')).toHaveAttribute(
      'data-activity',
      'MARKET_PANIC_SPIKE',
    );
    expect(screen.getByTestId('wick-activity-badge')).toHaveTextContent('全市场恐慌急跌');
    expect(screen.getByTestId('wick-plain-summary')).toHaveTextContent('只观测模式');
    expect(screen.getByTestId('wick-radar-strip')).toHaveTextContent('11 / 15');
    expect(screen.getByTestId('wick-price-ruler')).toHaveTextContent('接针距离直观标尺');
    expect(screen.getByTestId('wick-breadth-heatmap')).toBeInTheDocument();
    expect(screen.getByTestId('wick-spike-tape')).toHaveTextContent('BTC/USDT');
  });

  it('renders historical wick visualization and invokes local LLM post-hoc analyst', async () => {
    vi.spyOn(wickApi, 'getHistoryWicks').mockResolvedValue({
      summary: {
        total_wicks: 1,
        regime_counts: {
          ISOLATED_WICK: 0,
          MARKET_PANIC_LIQUIDITY: 1,
          ADVERSE_TREND_REGIME: 0,
        },
        touched_tier1_count: 1,
        shadow_win_rate: 1.0,
        avg_shadow_pnl_bps: 42.5,
        median_recovery_half_life_s: 240,
        by_hour_utc: Array.from({ length: 24 }, (_, hour) => ({
          hour,
          ISOLATED_WICK: 0,
          MARKET_PANIC_LIQUIDITY: hour === 7 ? 1 : 0,
          ADVERSE_TREND_REGIME: 0,
        })),
        by_symbol: { 'BTC/USDT': 1 },
      },
      items: [
        {
          id: 'BTC/USDT:1797580000000',
          symbol: 'BTC/USDT',
          ts_ms: 1_797_580_000_000,
          open: 45_000,
          high: 45_050,
          low: 44_100,
          close: 44_700,
          drawdown: 0.02,
          sigma_mad: 0.001,
          z_score: 20.0,
          rebound_in_bar: 0.66,
          ref_drawdown: 0.019,
          ref_source: 'okx',
          rho_venue: 0.95,
          basket_breadth: 0.8,
          regime: 'MARKET_PANIC_LIQUIDITY',
          reason_code: 'MARKET_WIDE_PANIC',
          touched_tier1: true,
          tier1_price: 44_550,
          shadow_entry_price: 44_550,
          shadow_hard_stop_price: 37_867.5,
          shadow_target_price: 44_775,
          recovery_half_life_s: 240,
          end_recovery_ratio: 0.85,
          shadow_exit_reason: 'wick_target',
          shadow_exit_price: 44_775,
          shadow_exit_offset_s: 240,
          shadow_exit_bar_ts_ms: 1_797_580_240_000,
          shadow_pnl_bps: 42.5,
          max_rebound_pct: 0.012,
          max_adverse_pct: 0.004,
          candles: [[1_797_580_000_000, 45_000, 45_050, 44_100, 44_700, 100]],
        },
      ],
      symbols_scanned: ['BTC/USDT'],
      bars_per_symbol: { 'BTC/USDT': 500 },
      okx_aligned: true,
      generated_at_ms: 1_797_580_500_000,
    });
    vi.spyOn(wickApi, 'listHistoryAnalyses').mockResolvedValue({ items: [] });
    const analyzeSpy = vi.spyOn(wickApi, 'analyzeHistory').mockResolvedValue({
      analysis_id: 'llm-test-1',
      ts_ms: 1_797_580_600_000,
      provider_name: 'Colab Qwen 4 35B (llama.cpp 8001)',
      model: 'himalaya-qwen4-35b-a3b-uncensored',
      latency_ms: 910,
      scope: 'batch',
      wick_count: 1,
      headline: '本轮插针属于全市场恐慌流动性溢价窗口',
      regime_audit: '跨所同步率 95%，非孤立假针。',
      risk_warnings: ['样本量偏小，需继续积累观测。'],
      parameter_suggestions: ['维持 -15% 硬止损不变。'],
      beginner_takeaway: '全市场一起急跌后的快速反弹更容易盈利。',
    });

    render(
      <Wrapper>
        <WickHistoryView botId="bot-1" />
      </Wrapper>,
    );

    expect(await screen.findByTestId('wick-history-analytics')).toHaveTextContent('100.0%');
    const user = userEvent.setup();
    await user.click(screen.getByTestId('wick-llm-run-btn'));
    await waitFor(() => expect(analyzeSpy).toHaveBeenCalledTimes(1));
    expect(await screen.findByTestId('wick-llm-result')).toHaveTextContent(
      '本轮插针属于全市场恐慌流动性溢价窗口',
    );
  });
});
