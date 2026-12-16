import type { ReactNode } from 'react';
import { CodeHighlightAdapterProvider, createHighlightJsAdapter } from '@mantine/code-highlight';
import { Alert, Box, Button, MantineProvider, Skeleton, Text } from '@mantine/core';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import hljs from 'highlight.js/lib/core';
import jsonLang from 'highlight.js/lib/languages/json';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { DecisionCardDrawer } from '@/components/llm/DecisionCardDrawer';
import { AppShellLayout } from '@/components/shell/AppShellLayout';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { llmApi } from '@/core/api/llmApi';
import type { AuditLogDetailOut, TradeSchema } from '@/core/api/types';
import { BotCapabilityGuard } from '@/core/capability/BotCapabilityGuard';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { useImpactFrame } from '@/core/timing/useImpactFrame';
import { initI18n } from '@/i18n';
import { TradeDetailDrawer } from '@/pages/trade/TradeDetailDrawer';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';
import { createEmptyBotLlmState, useLlmStore } from '@/store/llmStore';

hljs.registerLanguage('json', jsonLang);
const codeHighlightAdapter = createHighlightJsAdapter(hljs);

function TestProviders({
  children,
  initialEntries = ['/'],
  colorScheme = 'dark',
}: {
  children: ReactNode;
  initialEntries?: string[];
  colorScheme?: 'light' | 'dark';
}) {
  return (
    <MantineProvider defaultColorScheme={colorScheme}>
      <CodeHighlightAdapterProvider adapter={codeHighlightAdapter}>
        <MemoryRouter initialEntries={initialEntries}>{children}</MemoryRouter>
      </CodeHighlightAdapterProvider>
    </MantineProvider>
  );
}

function HitstopButtonHarness({ onCommit }: { onCommit: () => void }) {
  const hitstop = useHitstop({ durationMs: 400 });
  return (
    <Button
      data-testid="hitstop-btn"
      data-armed={hitstop.isArmed ? 'true' : 'false'}
      onClick={() => hitstop.trigger(onCommit)}
    >
      {hitstop.isArmed ? 'Armed' : 'ForceExit'}
    </Button>
  );
}

function DelayedBusyHarness({ busy }: { busy: boolean }) {
  const showSkeleton = useDelayedBusy(busy, { delayMs: 120, minHoldMs: 250 });
  return showSkeleton ? <Skeleton data-testid="busy-skeleton" h={40} /> : <Text>Loaded</Text>;
}

function ImpactFrameHarness({ scheme }: { scheme: 'light' | 'dark' }) {
  const impact = useImpactFrame(180);
  const bg = impact.getImpactBg('row-1', scheme);
  return (
    <Box data-testid="impact-row" data-bg={bg ?? 'none'}>
      <Button data-testid="trigger-gain" onClick={() => impact.triggerImpact('row-1', 'gain')}>
        Gain
      </Button>
      <Button data-testid="trigger-loss" onClick={() => impact.triggerImpact('row-1', 'loss')}>
        Loss
      </Button>
    </Box>
  );
}

const SAMPLE_LOG_DETAIL: AuditLogDetailOut = {
  trace_id: 'trace-abc-123456',
  ts_utc: '2026-12-16T00:00:00Z',
  pair: 'BTC/USDT',
  timeframe: '5m',
  candle_ts: 1765843200000,
  provider_id: 'openai-main',
  prompt_version_id: 'pv-1',
  prompt_hash: 'deadbeef12345678',
  action: 'enter_long',
  confidence: 0.82,
  risk_scale: 1.0,
  gate_outcome: 'PASSED',
  error_class: 'NONE',
  http_status: 200,
  queue_wait_ms: 12,
  http_ms: 340,
  parse_ms: 8,
  total_ms: 360,
  prompt_tokens: 450,
  completion_tokens: 90,
  ref_price: 92000,
  was_entry_candidate: true,
  candidate_side: 'long',
  linked_trade_id: 7,
  run_id: 'run-abc-123',
  role: 'reviewer',
  execution_status: 'completed',
  veto: null,
  risk_multiplier: null,
  is_truncated: false,
  quant_strategy: 'QwenPerpsStrategy',
  human_decision: 'approved',
  rendered_system: 'SYSTEM_PROMPT_SECRET_TIER3',
  rendered_user: 'USER_PROMPT_PAYLOAD_TIER3',
  thinking_text: 'THINKING_TRACE_TIER3',
  raw_output: '{"action":"enter_long","confidence":0.82}',
  parsed_decision: { action: 'enter_long', reason: 'Momentum breakout', confidence: 0.82 },
  input_snapshot: { pair: 'BTC/USDT', close: 92000 },
  error_detail: '',
};

const SAMPLE_TRADE: TradeSchema = {
  trade_id: 7,
  pair: 'BTC/USDT',
  base_currency: 'BTC',
  quote_currency: 'USDT',
  is_open: true,
  is_short: false,
  exchange: 'binance',
  amount: 0.01,
  amount_requested: 0.01,
  stake_amount: 920,
  strategy: 'QwenPerpsStrategy',
  timeframe: 5,
  open_date: '2026-12-16 00:00:00',
  open_timestamp: 1765843200000,
  open_rate: 92000,
  open_trade_value: 920,
  realized_profit: 0,
  nr_of_successful_entries: 1,
  nr_of_successful_exits: 0,
  has_open_orders: false,
  orders: [],
  profit_abs: 25.5,
  profit_pct: 2.77,
};

describe('12 Engineering Principles — UI Components (RTL + Mantine)', () => {
  beforeAll(() => {
    initI18n('en');
  });

  const initialBotState = useBotStore.getState();
  const initialLlmState = useLlmStore.getState();

  beforeEach(() => {
    useBotStore.setState({
      ...initialBotState,
      bots: [],
      activeBotId: null,
      runtimeByBot: {},
    });
    useLlmStore.setState({
      ...initialLlmState,
      byBot: {},
    });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    useBotStore.setState(initialBotState, true);
    useLlmStore.setState(initialLlmState, true);
  });

  it('2. Hitstop UI: Escape cancels armed ForceExit button; full 400ms commits exactly once', async () => {
    vi.useFakeTimers();
    const onCommit = vi.fn();
    render(
      <TestProviders>
        <HitstopButtonHarness onCommit={onCommit} />
      </TestProviders>,
    );

    const btn = screen.getByTestId('hitstop-btn');
    fireEvent.click(btn);
    expect(btn).toHaveAttribute('data-armed', 'true');

    fireEvent.keyDown(window, { key: 'Escape' });
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(btn).toHaveAttribute('data-armed', 'false');
    expect(onCommit).not.toHaveBeenCalled();

    fireEvent.click(btn);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(onCommit).toHaveBeenCalledTimes(1);
  });

  it('3. Impact Frame UI: dark scheme resolves green.9/red.9, light resolves green.1/red.1 and clears at 180ms', () => {
    vi.useFakeTimers();
    const { rerender } = render(
      <TestProviders colorScheme="dark">
        <ImpactFrameHarness scheme="dark" />
      </TestProviders>,
    );

    fireEvent.click(screen.getByTestId('trigger-gain'));
    expect(screen.getByTestId('impact-row')).toHaveAttribute('data-bg', 'green.9');
    fireEvent.click(screen.getByTestId('trigger-loss'));
    expect(screen.getByTestId('impact-row')).toHaveAttribute('data-bg', 'red.9');

    act(() => {
      vi.advanceTimersByTime(180);
    });
    expect(screen.getByTestId('impact-row')).toHaveAttribute('data-bg', 'none');

    rerender(
      <TestProviders colorScheme="light">
        <ImpactFrameHarness scheme="light" />
      </TestProviders>,
    );
    fireEvent.click(screen.getByTestId('trigger-gain'));
    expect(screen.getByTestId('impact-row')).toHaveAttribute('data-bg', 'green.1');
    fireEvent.click(screen.getByTestId('trigger-loss'));
    expect(screen.getByTestId('impact-row')).toHaveAttribute('data-bg', 'red.1');
  });

  it('4. Perceived Latency UI: 60ms fetch renders 0 skeletons; 200ms fetch shows skeleton at 120ms and holds until 370ms', () => {
    vi.useFakeTimers();
    const { rerender } = render(
      <TestProviders>
        <DelayedBusyHarness busy={true} />
      </TestProviders>,
    );

    act(() => {
      vi.advanceTimersByTime(60);
    });
    expect(screen.queryByTestId('busy-skeleton')).toBeNull();
    rerender(
      <TestProviders>
        <DelayedBusyHarness busy={false} />
      </TestProviders>,
    );
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(screen.queryByTestId('busy-skeleton')).toBeNull();

    // 200ms fetch
    rerender(
      <TestProviders>
        <DelayedBusyHarness busy={true} />
      </TestProviders>,
    );
    act(() => {
      vi.advanceTimersByTime(119);
    });
    expect(screen.queryByTestId('busy-skeleton')).toBeNull();

    act(() => {
      vi.advanceTimersByTime(1); // t = 120ms
    });
    expect(screen.getByTestId('busy-skeleton')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(80); // t = 200ms
    });
    rerender(
      <TestProviders>
        <DelayedBusyHarness busy={false} />
      </TestProviders>,
    );
    expect(screen.getByTestId('busy-skeleton')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(169); // t = 369ms
    });
    expect(screen.getByTestId('busy-skeleton')).toBeInTheDocument();

    act(() => {
      vi.advanceTimersByTime(1); // t = 370ms
    });
    expect(screen.queryByTestId('busy-skeleton')).toBeNull();
  });

  it('6. Graceful Degradation: BotCapabilityGuard renders Mantine Alert for dry_run on webserver route & webserver on trading route with 0 unhandled errors', () => {
    const consoleErr = vi.spyOn(console, 'error').mockImplementation(() => {});

    const { rerender } = render(
      <TestProviders>
        <BotCapabilityGuard required="webserver" runMode="dry_run">
          <div data-testid="protected-backtest">Backtest Runner</div>
        </BotCapabilityGuard>
      </TestProviders>,
    );

    expect(screen.getByTestId('capability-degraded-alert')).toBeInTheDocument();
    expect(screen.queryByTestId('protected-backtest')).toBeNull();

    rerender(
      <TestProviders>
        <BotCapabilityGuard required="trading" runMode="webserver">
          <div data-testid="protected-trade">ForceExit Controls</div>
        </BotCapabilityGuard>
      </TestProviders>,
    );

    expect(screen.getByTestId('capability-degraded-alert')).toBeInTheDocument();
    expect(screen.queryByTestId('protected-trade')).toBeNull();

    rerender(
      <TestProviders>
        <BotCapabilityGuard required="trading" runMode="dry_run">
          <div data-testid="protected-trade">ForceExit Controls</div>
        </BotCapabilityGuard>
      </TestProviders>,
    );
    expect(screen.queryByTestId('capability-degraded-alert')).toBeNull();
    expect(screen.getByTestId('protected-trade')).toBeInTheDocument();

    expect(consoleErr).not.toHaveBeenCalled();
  });

  it('7. Progressive Disclosure: DecisionCardDrawer & TradeDetailDrawer keep Tier 3 Accordion panels collapsed (aria-expanded="false") until clicked', async () => {
    vi.spyOn(llmApi, 'getLogDetail').mockResolvedValue(SAMPLE_LOG_DETAIL);
    vi.spyOn(freqtradeApi, 'tradeDetail').mockResolvedValue(SAMPLE_TRADE);
    vi.spyOn(freqtradeApi, 'tradeCustomData').mockResolvedValue([]);

    render(
      <TestProviders>
        <DecisionCardDrawer
          opened={true}
          onClose={() => {}}
          botId="bot-1"
          traceId={SAMPLE_LOG_DETAIL.trace_id}
        />
      </TestProviders>,
    );

    const tier3Btn = await screen.findByRole('button', {
      name: /Tier 3|Prompt|Raw/i,
    });
    expect(tier3Btn).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(tier3Btn);
    await waitFor(() => {
      expect(tier3Btn).toHaveAttribute('aria-expanded', 'true');
    });
    expect(screen.getByText(/SYSTEM_PROMPT_SECRET_TIER3/)).toBeInTheDocument();

    cleanup();

    render(
      <TestProviders>
        <TradeDetailDrawer
          opened={true}
          onClose={() => {}}
          botId="bot-1"
          tradeId={7}
          initialTrade={SAMPLE_TRADE}
        />
      </TestProviders>,
    );

    const rawJsonBtn = await screen.findByRole('button', {
      name: /Raw Trade Payload/i,
    });
    expect(rawJsonBtn).toHaveAttribute('aria-expanded', 'false');

    fireEvent.click(rawJsonBtn);
    await waitFor(() => {
      expect(rawJsonBtn).toHaveAttribute('aria-expanded', 'true');
    });
    expect(screen.getByText(/amount_requested/)).toBeInTheDocument();
  });

  it('8. Information Scent: AppShellLayout nav badges reflect live store openTrades, activeBgJobs, and LLM circuit_state', () => {
    const rt = createEmptyBotRuntime();
    rt.online = true;
    rt.runMode = 'dry_run';
    rt.wsStatus = 'connected';
    rt.openTrades = [SAMPLE_TRADE, { ...SAMPLE_TRADE, trade_id: 8, pair: 'ETH/USDT' }];
    rt.activeBgJobs = [
      {
        job_id: 'job-1',
        job_category: 'backtest',
        status: 'running',
        running: true,
        progress: 0.4,
        progress_tasks: null,
        error: null,
      },
    ];

    const llmSt = createEmptyBotLlmState();
    llmSt.status = {
      enabled: true,
      runtime_attached: true,
      circuit_state: 'OPEN',
      consecutive_failures: 3,
      active_provider: null,
      active_prompt: { id: 'pv1', profile: 'default', version: 'v1', prompt_hash: 'abcd1234' },
      active_strategy: 'QwenPerpsStrategy',
      epoch_initialized: true,
      agent_mode: 'single',
      binding_epoch: 1,
      heterogeneity_status: 'single',
      preflight_invariants: [
        { key: 'reviewer', status: 'ok', code: 'OK', detail: '', link_path: '/llm/prompts' },
        { key: 'critic', status: 'na', code: 'NA', detail: '', link_path: '/llm/prompts' },
        { key: 'distinct', status: 'na', code: 'single', detail: '', link_path: '/llm/providers' },
        { key: 'risk', status: 'warn', code: 'OPEN', detail: '', link_path: '/llm/providers' },
      ],
      halt_state: {
        is_halted: false,
        halt_code: '',
        actual_value: null,
        threshold_value: null,
        trigger_detail: {},
        halted_at: null,
        active_epoch_id: 1,
        current_baseline_capital: 10000,
        snapshot_is_degraded: false,
      },
      latency_p50_ms: 120,
      latency_p95_ms: 350,
      total_requests_1h: 10,
      error_rate_1h: 0.1,
      error_counts_1h: { TIMEOUT: 1 },
      pair_freshness: [],
    };

    useBotStore.setState({
      bots: [
        {
          id: 'bot-1',
          name: 'Primary Dry-Run',
          baseUrl: 'http://127.0.0.1:8080',
          authMode: 'jwt',
          username: 'freqtrader',
          accessToken: 'tok',
          autoConnectWs: true,
        },
      ],
      activeBotId: 'bot-1',
      runtimeByBot: { 'bot-1': rt },
      bootstrapBot: async () => {},
    });

    useLlmStore.setState({
      byBot: { 'bot-1': llmSt },
      fetchStatus: async () => llmSt.status,
    });

    render(
      <TestProviders initialEntries={['/']}>
        <Routes>
          <Route element={<AppShellLayout />}>
            <Route path="/" element={<Alert>Dashboard Content</Alert>} />
          </Route>
        </Routes>
      </TestProviders>,
    );

    expect(screen.getByTestId('nav-badge-open-trades')).toHaveTextContent('2');
    expect(screen.getByTestId('nav-badge-bg-jobs')).toHaveTextContent('1');
    expect(screen.getByTestId('nav-badge-llm-circuit')).toHaveTextContent('OPEN');

    // Update LLM circuit_state to HALF_OPEN and clear openTrades -> badges update live
    act(() => {
      useLlmStore.setState((prev) => ({
        byBot: {
          'bot-1': {
            ...prev.byBot['bot-1'],
            status: { ...llmSt.status!, circuit_state: 'HALF_OPEN' },
          },
        },
      }));
      useBotStore.getState().setOpenTrades('bot-1', []);
    });

    expect(screen.queryByTestId('nav-badge-open-trades')).toBeNull();
    expect(screen.getByTestId('nav-badge-llm-circuit')).toHaveTextContent('HALF');
  });
});
