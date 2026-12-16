import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { ModalsProvider } from '@mantine/modals';
import { Notifications } from '@mantine/notifications';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApprovalQueueCard } from '@/components/trading/ApprovalQueueCard';
import { approvalsApi } from '@/core/api/approvalsApi';
import type { ApprovalsResponse, PendingApprovalSignal } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { initI18n } from '@/i18n';
import { tradingEn } from '@/i18n/locales/en/trading';
import { tradingZhCN } from '@/i18n/locales/zh-CN/trading';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';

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
    sizing_options: [
      { label: '100%', fraction: 1.0, stake_amount: 380, notional: 1140, meets_min_notional: true },
      { label: '75%', fraction: 0.75, stake_amount: 285, notional: 855, meets_min_notional: true },
      { label: '50%', fraction: 0.5, stake_amount: 190, notional: 570, meets_min_notional: true },
      { label: '25%', fraction: 0.25, stake_amount: 95, notional: 285, meets_min_notional: false },
    ],
    stoploss_price: 91800.0,
    take_profit_price: 98500.0,
    timeframe: '15m',
    entry_tag: 'llm_breakout_v2',
    confidence: 0.85,
    risk_scale: 1.0,
    reasoning: '15m structure breakout above prior swing high with rising spot CVD.',
    trace_id: 'trace-9988',
    ta_summary: 'EMA20>EMA50 | RSI=61.4 | ATR=1.1%',
    account_summary: 'Equity 5000 USDT | Free 4200 USDT | Open 1/5',
    risk_note: 'Funding rate elevated at +0.045% before NY open.',
    brief_text: 'BLUF: Enter LONG BTC/USDT:USDT at 94250.5 with 3x leverage.',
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

describe('ApprovalQueueCard (Pentagon Decision Brief Approval Queue)', () => {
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
      'No pending decision briefs; auto-orders are blocked',
    );
  });

  it('renders Pentagon decision card, requires Hitstop confirmation modal before approveSignal, and supports rejectSignal', async () => {
    const sig1 = makeSignal({ id: 'SIG-1042' });
    const sig2 = makeSignal({
      id: 'SIG-1043',
      kind: 'exit',
      pair: 'ETH/USDT:USDT',
      side: 'short',
      trade_id: 12,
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
    expect(within(card1).getByText('[BRIEF // SIG-1042]')).toBeInTheDocument();
    expect(within(card1).getByText('BTC/USDT:USDT')).toBeInTheDocument();
    expect(within(card1).getByText('Confidence: 85%')).toBeInTheDocument();
    expect(screen.getByTestId('approval-ttl-SIG-1042')).toHaveTextContent('TTL 240s');
    expect(within(card1).getByText(sig1.reasoning)).toBeInTheDocument();
    expect(within(card1).getByText(sig1.ta_summary)).toBeInTheDocument();
    expect(screen.getByTestId('approval-risk-note-SIG-1042')).toHaveTextContent(sig1.risk_note);
    expect(screen.getByText('SOL/USDT:USDT')).toBeInTheDocument();

    // Override stake input on entry signal
    const stakeInput = screen.getByTestId('approval-stake-input-SIG-1042');
    fireEvent.change(stakeInput, { target: { value: '350' } });

    // Exit signal should NOT render stake override input or 4-tier selector
    expect(screen.queryByTestId('approval-stake-input-SIG-1043')).not.toBeInTheDocument();
    expect(screen.queryByTestId('approval-tier-selector-SIG-1043')).not.toBeInTheDocument();

    // Clicking Approve must open Hitstop confirmation modal first — NOT immediately fire approveSignal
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
    expect(screen.getByTestId('approval-tier-SIG-1042-25')).toHaveTextContent('Below min notional');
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

    // Clicking Reject on SIG-1043 dispatches rejectSignal
    fireEvent.click(screen.getByTestId('approval-reject-btn-SIG-1043'));
    await waitFor(() => {
      expect(rejectSpy).toHaveBeenCalledWith('bot-1', 'SIG-1043', {});
    });

    expect(getSpy.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('disables Approve on zero/empty custom stake, handles undersized-tier { ok: false, detail }, renders bluf/executing status, and formats small balances', async () => {
    const sigEntry = makeSignal({
      id: 'SIG-2001',
      bluf: 'Enter LONG BTC/USDT:USDT at 94250.5 with hard stop 91800.0.',
      strategy_name: 'QwenBinancePerpsStrategy',
      available_margin: 8.79,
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

    // Small available_margin (8.79) uses 0.95 safety ratio (8.3505 -> 8.35U) with 2 decimals (< 100)
    expect(screen.getByTestId('approval-tier-SIG-2001-100')).toHaveTextContent('8.35U');

    // Zero or empty custom stake disables Approve & Execute (no silent fallback to signal.stake_amount)
    const stakeInput = screen.getByTestId('approval-stake-input-SIG-2001');
    const approveBtn = screen.getByTestId('approval-approve-btn-SIG-2001');
    fireEvent.change(stakeInput, { target: { value: '0' } });
    expect(approveBtn).toBeDisabled();
    fireEvent.change(stakeInput, { target: { value: '' } });
    expect(approveBtn).toBeDisabled();

    // Selecting 25% tier re-enables Approve; undersized { ok: false, detail } shows inline alert
    fireEvent.click(screen.getByTestId('approval-tier-SIG-2001-25'));
    expect(approveBtn).toBeEnabled();
    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Confirm Approve' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(screen.getByTestId('approval-action-error-SIG-2001')).toHaveTextContent(
        'Notional below exchange minimum 50 USDT',
      );
    });
    expect(approveSpy).toHaveBeenNthCalledWith(1, 'bot-1', 'SIG-2001', { position_fraction: 0.25 });

    // Selecting larger tier (75%) clears inline error and approves successfully
    fireEvent.click(screen.getByTestId('approval-tier-SIG-2001-75'));
    expect(screen.queryByTestId('approval-action-error-SIG-2001')).not.toBeInTheDocument();

    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'Confirm Approve' })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole('button', { name: 'Confirm Approve' }));

    await waitFor(() => {
      expect(approveSpy).toHaveBeenNthCalledWith(2, 'bot-1', 'SIG-2001', { position_fraction: 0.75 });
    });
  });

  it('contains strictly ZERO emoji in all zh-CN and en approvals i18n strings', () => {
    const emojiRegex = /[\p{Extended_Pictographic}\u2600-\u27BF]/u;

    for (const [key, val] of Object.entries(tradingZhCN.approvals)) {
      expect(emojiRegex.test(val), `Emoji detected in zh-CN approvals.${key}: ${val}`).toBe(
        false,
      );
    }
    for (const [key, val] of Object.entries(tradingEn.approvals)) {
      expect(emojiRegex.test(val), `Emoji detected in en approvals.${key}: ${val}`).toBe(false);
    }
  });
});
