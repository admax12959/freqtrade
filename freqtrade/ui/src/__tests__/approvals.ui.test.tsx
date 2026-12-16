import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { ModalsProvider } from '@mantine/modals';
import { Notifications, notifications } from '@mantine/notifications';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import dayjs from 'dayjs';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { formatLocalTimestamp } from '@/components/llm/formatters';
import { ApprovalQueueCard } from '@/components/trading/ApprovalQueueCard';
import { approvalsApi } from '@/core/api/approvalsApi';
import type { ApprovalsResponse, PendingApprovalSignal } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { initI18n } from '@/i18n';
import { tradingEn } from '@/i18n/locales/en/trading';
import { tradingZhCN } from '@/i18n/locales/zh-CN/trading';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';
import { useUiStore } from '@/store/uiStore';

function TestWrapper({ children }: { children: ReactNode }) {
  return (
    <MantineProvider defaultColorScheme="dark">
      <ModalsProvider>
        <Notifications position="top-right" />
        <MemoryRouter>{children}</MemoryRouter>
      </ModalsProvider>
    </MantineProvider>
  );
}

function makeSignal(overrides: Partial<PendingApprovalSignal> = {}): PendingApprovalSignal {
  return {
    id: 'SIG-1042',
    kind: 'entry',
    pair: 'BTC/USDT:USDT',
    side: 'long',
    trade_id: null,
    ref_price: 94250.5,
    stake_amount: 200,
    leverage: 3,
    notional: 600,
    available_margin: 400,
    min_notional: 300,
    sizing_options: [
      {
        label: '100%',
        fraction: 1.0,
        stake_amount: 380,
        notional: 1140,
        meets_min_notional: true,
        max_loss_usdt: 29.63,
        min_notional: 300,
      },
      {
        label: '75%',
        fraction: 0.75,
        stake_amount: 285,
        notional: 855,
        meets_min_notional: true,
        max_loss_usdt: 22.22,
        min_notional: 300,
      },
      {
        label: '50%',
        fraction: 0.5,
        stake_amount: 190,
        notional: 570,
        meets_min_notional: true,
        max_loss_usdt: 14.81,
        min_notional: 300,
      },
      {
        label: '25%',
        fraction: 0.25,
        stake_amount: 95,
        notional: 285,
        meets_min_notional: false,
        max_loss_usdt: 7.41,
        min_notional: 300,
      },
    ],
    stoploss_price: 91800.0,
    take_profit_price: 98500.0,
    retreat_plan: {
      hard_stop: 'Exchange STOP_MARKET at 91800.0 (-2.60%)',
      invalidation_exit: 'Exit on 15m close below EMA50 (93100.0)',
      profit_protection: 'Move stop to breakeven after +1.5% move',
      time_and_fallback: 'Close if flat after 12 candles (3h)',
      stop_distance_pct: -0.026,
      tp_distance_pct: 0.0451,
      max_margin_loss_pct: 0.078,
      breakeven_price: 96701.0,
      risk_reward_ratio: 1.73,
    },
    timeframe: '15m',
    entry_tag: 'llm_breakout_v2',
    confidence: 0.85,
    risk_scale: 1.0,
    reasoning: '15m structure breakout above prior swing high with rising spot CVD.',
    trace_id: 'trace-9988',
    ta_summary: 'EMA20>EMA50 | RSI=61.4 | ATR=1.1%',
    account_summary: 'Equity 5000 USDT | Free 4200 USDT | Open 1/5',
    risk_note: 'Funding rate elevated at +0.045% before NY open.',
    brief_text: 'Enter LONG BTC/USDT:USDT at 94250.5 with 3x leverage.',
    created_at: '2026-12-16T08:00:00Z',
    expires_at: '2026-12-16T08:05:00Z',
    ttl_remaining_secs: 240,
    status: 'pending',
    decision_note: '',
    executed_trade_id: null,
    ...overrides,
  };
}

function makeApprovalsResponse(overrides: Partial<ApprovalsResponse> = {}): ApprovalsResponse {
  return {
    manual_approval_required: true,
    pending: [],
    recent: [],
    ...overrides,
  };
}

describe('ApprovalQueueCard', () => {
  const initialBotState = useBotStore.getState();

  beforeAll(() => {
    initI18n('en');
  });

  beforeEach(() => {
    resourceCoordinator.abortAll();
    const runtime = createEmptyBotRuntime();
    runtime.online = true;
    runtime.runMode = 'dry_run';
    useBotStore.setState({
      ...initialBotState,
      bots: [
        {
          id: 'bot-1',
          name: 'DryBot',
          baseUrl: 'http://127.0.0.1:8080',
          authMode: 'jwt',
          username: 'freqtrader',
          accessToken: 'tok',
          autoConnectWs: false,
        },
      ],
      activeBotId: 'bot-1',
      runtimeByBot: { 'bot-1': runtime },
    });
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    resourceCoordinator.abortAll();
    useBotStore.setState(initialBotState, true);
  });

  it('renders nothing when manual_approval_required is false and pending is empty', async () => {
    const getSpy = vi
      .spyOn(approvalsApi, 'getApprovals')
      .mockResolvedValue(makeApprovalsResponse({ manual_approval_required: false, pending: [] }));

    render(
      <TestWrapper>
        <ApprovalQueueCard botId="bot-1" />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(getSpy).toHaveBeenCalledWith(
        'bot-1',
        expect.objectContaining({ signal: expect.any(AbortSignal) }),
      );
    });

    expect(screen.queryByTestId('approval-queue-card')).not.toBeInTheDocument();
  });

  it('renders manual approval banner and empty status when manual_approval_required is true with no pending signals', async () => {
    vi.spyOn(approvalsApi, 'getApprovals').mockResolvedValue(
      makeApprovalsResponse({ manual_approval_required: true, pending: [] }),
    );

    render(
      <TestWrapper>
        <ApprovalQueueCard botId="bot-1" />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('approval-queue-card')).toBeInTheDocument();
    });

    expect(screen.getByTestId('approval-mode-badge')).toHaveTextContent(
      'MANUAL APPROVAL · AUTO-ORDER DISABLED',
    );
    expect(screen.getByTestId('approval-pending-count')).toHaveTextContent('Pending 0');
    expect(screen.getByTestId('approval-empty-status')).toHaveTextContent(
      'No pending signals; auto-orders are blocked',
    );
  });

  it('renders signal card with retreat plan, local timestamps, max loss per tier, requires confirmation modal before approveSignal, and supports rejectSignal', async () => {
    const sig1 = makeSignal({ id: 'SIG-1042' });
    const sig2 = makeSignal({
      id: 'SIG-1043',
      kind: 'exit',
      pair: 'ETH/USDT:USDT',
      side: 'short',
      trade_id: 12,
      retreat_plan: null,
      risk_note: '',
    });

    const getSpy = vi
      .spyOn(approvalsApi, 'getApprovals')
      .mockResolvedValue(
        makeApprovalsResponse({
          manual_approval_required: true,
          pending: [sig1, sig2],
          recent: [
            makeSignal({
              id: 'SIG-1001',
              pair: 'SOL/USDT:USDT',
              status: 'executed',
              ttl_remaining_secs: 0,
            }),
          ],
        }),
      );

    const approveSpy = vi.spyOn(approvalsApi, 'approveSignal').mockResolvedValue({
      ok: true,
      signal: { ...sig1, status: 'approved' },
      detail: 'Order dispatched',
    });

    const rejectSpy = vi.spyOn(approvalsApi, 'rejectSignal').mockResolvedValue({
      ok: true,
      signal: { ...sig2, status: 'rejected' },
      detail: 'Signal rejected',
    });

    render(
      <TestWrapper>
        <ApprovalQueueCard botId="bot-1" />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('approval-signal-SIG-1042')).toBeInTheDocument();
    });

    expect(screen.getByTestId('approval-pending-count')).toHaveTextContent('Pending 2');
    const card1 = screen.getByTestId('approval-signal-SIG-1042');
    const expectedLocalTime = dayjs('2026-12-16T08:00:00Z').format('YYYY-MM-DD HH:mm:ss');
    expect(within(card1).getByText('[SIGNAL // SIG-1042]')).toBeInTheDocument();
    expect(within(card1).getByText('BTC/USDT:USDT')).toBeInTheDocument();
    expect(within(card1).getByText('Confidence: 85%')).toBeInTheDocument();
    expect(screen.getByTestId('approval-time-SIG-1042')).toHaveTextContent(expectedLocalTime);
    expect(screen.getByTestId('approval-ttl-SIG-1042')).toHaveTextContent('TTL 240s');
    expect(within(card1).getByText(sig1.reasoning)).toBeInTheDocument();
    expect(within(card1).getByText(sig1.ta_summary)).toBeInTheDocument();
    expect(screen.getByTestId('approval-risk-note-SIG-1042')).toHaveTextContent(sig1.risk_note);
    expect(screen.getByText('SOL/USDT:USDT')).toBeInTheDocument();

    // Retreat plan section displays all 4 retreat dimensions + R:R
    const retreatBox = screen.getByTestId('approval-retreat-plan-SIG-1042');
    expect(retreatBox).toHaveTextContent('R:R: 1.73');
    expect(retreatBox).toHaveTextContent('Exchange STOP_MARKET at 91800.0 (-2.60%)');
    expect(retreatBox).toHaveTextContent('Exit on 15m close below EMA50 (93100.0)');
    expect(retreatBox).toHaveTextContent('Move stop to breakeven after +1.5% move');
    expect(retreatBox).toHaveTextContent('Close if flat after 12 candles (3h)');

    // 4-tier sizing displays max loss (-X.XX U), disables undersized 25% tier, and exposes one-click Min Executable button
    expect(screen.getByTestId('approval-tier-SIG-1042-100')).toHaveTextContent('-29.63 U');
    expect(screen.getByTestId('approval-tier-SIG-1042-25')).toHaveTextContent('-7.41 U');
    expect(screen.getByTestId('approval-tier-SIG-1042-25')).toHaveTextContent('Below Min');
    expect(screen.getByTestId('approval-tier-SIG-1042-25')).toBeDisabled();
    const minBtn = screen.getByTestId('approval-tier-SIG-1042-min');
    expect(minBtn).toBeEnabled();
    expect(minBtn).toHaveTextContent('100');

    // Override stake input on entry signal
    const stakeInput = screen.getByTestId('approval-stake-input-SIG-1042');
    fireEvent.change(stakeInput, { target: { value: '350' } });

    // Exit signal should NOT render stake override input or 4-tier selector
    expect(screen.queryByTestId('approval-stake-input-SIG-1043')).not.toBeInTheDocument();
    expect(screen.queryByTestId('approval-tier-selector-SIG-1043')).not.toBeInTheDocument();

    // Clicking Approve must open confirmation modal first — NOT immediately fire approveSignal
    fireEvent.click(screen.getByTestId('approval-approve-btn-SIG-1042'));
    expect(approveSpy).not.toHaveBeenCalled();

    await waitFor(() => {
      expect(
        screen.getByText('Confirm Approval & Execution: BTC/USDT:USDT'),
      ).toBeInTheDocument();
    });

    // Confirm inside modal -> dispatches approveSignal with overridden stake_amount
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith('bot-1', 'SIG-1042', { stake_amount: 350 });
    });

    // Now select 3/4 (75%) tier button -> sends position_fraction: 0.75
    fireEvent.click(screen.getByTestId('approval-tier-SIG-1042-75'));
    expect(within(card1).getByText('285.00 USDT')).toBeInTheDocument();
    expect(within(card1).getByText('855.00 USDT')).toBeInTheDocument();

    fireEvent.click(screen.getByTestId('approval-approve-btn-SIG-1042'));
    await waitFor(() => {
      expect(
        screen.getByText('Confirm Approval & Execution: BTC/USDT:USDT'),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith('bot-1', 'SIG-1042', { position_fraction: 0.75 });
    });

    // Selecting one-click Min Executable sends use_min_stake: true
    fireEvent.click(screen.getByTestId('approval-tier-SIG-1042-min'));
    fireEvent.click(screen.getByTestId('approval-approve-btn-SIG-1042'));
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Confirm Approve' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenCalledWith('bot-1', 'SIG-1042', { use_min_stake: true });
    });

    // Clicking Reject on SIG-1043 dispatches rejectSignal
    fireEvent.click(screen.getByTestId('approval-reject-btn-SIG-1043'));
    await waitFor(() => {
      expect(rejectSpy).toHaveBeenCalledWith('bot-1', 'SIG-1043', {});
    });

    expect(getSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('disables Approve on zero/empty custom stake, handles undersized-tier { ok: false, detail }, renders summary/executing status, and formats small balances', async () => {
    const sigEntry = makeSignal({
      id: 'SIG-2001',
      bluf: 'Enter LONG BTC/USDT:USDT at 94250.5 with hard stop 91800.0.',
      strategy_name: 'QwenBinancePerpsStrategy',
      available_margin: 8.79,
      min_notional: 15,
      sizing_options: undefined,
      leverage: 3,
    });
    const sigExit = makeSignal({
      id: 'SIG-2002',
      kind: 'exit',
      pair: 'ETH/USDT:USDT',
      side: 'short',
      stoploss_price: null,
      take_profit_price: null,
      risk_note: '',
    });

    vi.spyOn(approvalsApi, 'getApprovals').mockResolvedValue(
      makeApprovalsResponse({
        manual_approval_required: true,
        pending: [sigEntry, sigExit],
        recent: [
          makeSignal({
            id: 'SIG-1999',
            pair: 'BNB/USDT:USDT',
            status: 'executing',
            ttl_remaining_secs: 0,
          }),
        ],
      }),
    );

    const approveSpy = vi
      .spyOn(approvalsApi, 'approveSignal')
      .mockResolvedValueOnce({
        ok: false,
        signal: sigEntry,
        detail: 'Notional below exchange minimum 50 USDT',
      })
      .mockResolvedValueOnce({
        ok: true,
        signal: { ...sigEntry, status: 'executing' },
        detail: 'Execution started',
      });

    render(
      <TestWrapper>
        <ApprovalQueueCard botId="bot-1" />
      </TestWrapper>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('approval-signal-SIG-2001')).toBeInTheDocument();
    });

    const card1 = screen.getByTestId('approval-signal-SIG-2001');
    const card2 = screen.getByTestId('approval-signal-SIG-2002');

    // Renders signal.bluf directly, strategy_name badge, and executing status label
    expect(within(card1).getByText(sigEntry.bluf!)).toBeInTheDocument();
    expect(within(card1).getByText('QwenBinancePerpsStrategy')).toBeInTheDocument();
    expect(screen.getByText('Executing')).toBeInTheDocument();
    expect(tradingZhCN.approvals.statusExecuting).toBe('执行中');

    // Exit card without stoploss_price does not render "hard stop —"
    expect(within(card2).queryByText(/hard stop —/i)).not.toBeInTheDocument();

    // Small available_margin (8.79) uses 0.95 safety ratio (8.3505 -> 8.35U) with 2 decimals (< 100) and derives max loss
    const tier100 = screen.getByTestId('approval-tier-SIG-2001-100');
    expect(tier100).toHaveTextContent('8.35U');
    expect(tier100).toHaveTextContent('-0.65 U');

    // Zero, empty, or below-min custom stake disables Approve & Execute (no silent fallback)
    const stakeInput = screen.getByTestId('approval-stake-input-SIG-2001');
    const approveBtn = screen.getByTestId('approval-approve-btn-SIG-2001');
    fireEvent.change(stakeInput, { target: { value: '0' } });
    expect(approveBtn).toBeDisabled();
    fireEvent.change(stakeInput, { target: { value: '' } });
    expect(approveBtn).toBeDisabled();
    fireEvent.change(stakeInput, { target: { value: '3' } });
    expect(approveBtn).toBeDisabled();
    expect(screen.getByTestId('approval-min-notional-hint-SIG-2001')).toBeInTheDocument();

    // Undersized 25% tier (2.09 * 3 = 6.27 < 15) is disabled; selecting executable 75% tier enables Approve
    expect(screen.getByTestId('approval-tier-SIG-2001-25')).toBeDisabled();
    fireEvent.click(screen.getByTestId('approval-tier-SIG-2001-75'));
    expect(approveBtn).toBeEnabled();
    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Confirm Approve' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    // Server-side { ok: false, detail } shows inline alert and clears on next selection
    await waitFor(() => {
      expect(screen.getByTestId('approval-action-error-SIG-2001')).toHaveTextContent(
        'Notional below exchange minimum 50 USDT',
      );
    });
    expect(approveSpy).toHaveBeenNthCalledWith(1, 'bot-1', 'SIG-2001', { position_fraction: 0.75 });

    // Selecting larger tier (100%) clears inline error and approves successfully
    fireEvent.click(screen.getByTestId('approval-tier-SIG-2001-100'));
    expect(screen.queryByTestId('approval-action-error-SIG-2001')).not.toBeInTheDocument();

    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Confirm Approve' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenNthCalledWith(2, 'bot-1', 'SIG-2001', { position_fraction: 1.0 });
    });
  });

  it('formats local timestamps as YYYY-MM-DD HH:mm:ss and enforces i18n parity without emoji or banned jargon', () => {
    const utcIso = '2026-12-16T08:00:00Z';
    const expected = dayjs(utcIso).format('YYYY-MM-DD HH:mm:ss');
    expect(formatLocalTimestamp(utcIso)).toBe(expected);
    expect(formatLocalTimestamp('2026-12-16 08:00:00')).toBe(expected);
    expect(formatLocalTimestamp(null)).toBe('—');

    const emojiRegex = /[\p{Extended_Pictographic}\u2600-\u27BF]/u;
    const bannedRegex = /bluf|pentagon|五角大楼|零\s*emoji/i;

    const zhKeys = Object.keys(tradingZhCN.approvals).sort();
    const enKeys = Object.keys(tradingEn.approvals).sort();
    expect(zhKeys).toEqual(enKeys);

    for (const [key, val] of Object.entries(tradingZhCN.approvals)) {
      expect(emojiRegex.test(val), `Emoji detected in zh-CN approvals.${key}: ${val}`).toBe(
        false,
      );
      expect(bannedRegex.test(val), `Banned jargon in zh-CN approvals.${key}: ${val}`).toBe(
        false,
      );
    }
    for (const [key, val] of Object.entries(tradingEn.approvals)) {
      expect(emojiRegex.test(val), `Emoji detected in en approvals.${key}: ${val}`).toBe(false);
      expect(bannedRegex.test(val), `Banned jargon in en approvals.${key}: ${val}`).toBe(false);
    }
  });

  it('localizes WebSocket notification titles and liquidation warning summaries by uiStore locale', () => {
    const showSpy = vi.spyOn(notifications, 'show').mockImplementation(() => '');
    const refreshSpy = vi
      .spyOn(useBotStore.getState(), 'refreshLiveSnapshot')
      .mockResolvedValue(undefined);
    const prevLocale = useUiStore.getState().locale;

    try {
      useBotStore.setState({
        bots: [
          {
            id: 'local-1',
            name: 'Local Bot',
            baseUrl: '',
            authMode: 'jwt',
            username: 'freqtrader',
            autoConnectWs: false,
          },
        ],
      });

      useUiStore.getState().setLocale('zh-CN');
      useBotStore.getState().handleWsMessage('local-1', {
        type: 'entry_fill',
        pair: 'BTC/USDT:USDT',
        trade_id: 7,
      });
      expect(showSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          title: '本地节点 (Local Bot) · 建仓成交 (entry_fill)',
          message: 'BTC/USDT:USDT #7',
        }),
      );

      useBotStore.getState().handleWsMessage('local-1', {
        type: 'liquidation_warning',
        pair: 'ETH/USDT:USDT',
        trade_id: 9,
        liquidation_price: 2800,
        remaining_ratio: 0.125,
      });
      expect(showSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          title: '本地节点 (Local Bot) · 强平预警 (liquidation_warning)',
          message: 'ETH/USDT:USDT · #9 · 强平价 2800 · 剩余缓冲 12.5%',
        }),
      );

      useUiStore.getState().setLocale('en');
      useBotStore.getState().handleWsMessage('local-1', {
        type: 'exit_fill',
        pair: 'BTC/USDT:USDT',
        trade_id: 7,
        profit_ratio: 0.02,
      });
      expect(showSpy).toHaveBeenLastCalledWith(
        expect.objectContaining({
          title: 'Local Bot · exit_fill',
          message: 'BTC/USDT:USDT #7',
        }),
      );
      expect(refreshSpy).toHaveBeenCalledTimes(2);
    } finally {
      useUiStore.getState().setLocale(prevLocale);
    }
  });
});
