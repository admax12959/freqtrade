import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { WickPlainSummaryProps } from '@/components/wick/inspector/WickPlainSummary';
import { approvalsApi } from '@/core/api/approvalsApi';
import { initI18n } from '@/i18n';
import { InspectorPage } from '@/pages/wick/InspectorPage';
import { isTypingTarget } from '@/pages/wick/useWickHotkeys';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';
import { makeHb, makeSnapshot, makeState } from './fixtures';

/**
 * Render budget of the live monitor. Before the rewrite every frame of any symbol, every
 * heartbeat and a 1 Hz page-root timer re-rendered the whole inspector. Now:
 * - a tick on another symbol renders neither the page nor the verdict block;
 * - a tick on the selected symbol renders the verdict block but not the page;
 * - a heartbeat that changes nothing the page shows renders nothing.
 * The chart mock renders exactly when the page renders, so it counts page renders.
 */
const counts = vi.hoisted(() => ({ summary: 0, page: 0 }));

vi.mock('@/components/wick/inspector/WickPlainSummary', async (importOriginal) => {
  const mod = await importOriginal<typeof import('@/components/wick/inspector/WickPlainSummary')>();
  const Real = mod.WickPlainSummary;
  return {
    WickPlainSummary: (p: WickPlainSummaryProps) => {
      counts.summary += 1;
      return <Real {...p} />;
    },
  };
});

vi.mock('@/components/wick/inspector/PriceChart', () => ({
  PriceChart: () => {
    counts.page += 1;
    return <div data-testid="wick-chart" />;
  },
}));

function Wrapper({ children, path }: { children: ReactNode; path: string }) {
  return (
    <MantineProvider defaultColorScheme="dark">
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="*" element={children} />
        </Routes>
      </MemoryRouter>
    </MantineProvider>
  );
}

const T0 = Date.now();

function seed() {
  const store = useWickStore.getState();
  store.bind('bot-1');
  store.setConn('live');
  store.ingest(
    makeSnapshot(1, {
      symbols: [
        makeState('BTC/USDT', { ts_ms: T0, price: 60_000 }),
        makeState('ETH/USDT', { ts_ms: T0, price: 3_000 }),
        makeState('BNB/USDT', { ts_ms: T0, price: 500 }),
      ],
    }),
    T0,
  );
  store.ingest(makeHb(1), T0);
}

async function renderPage(path = '/wick?s=BTC/USDT') {
  render(
    <Wrapper path={path}>
      <InspectorPage />
    </Wrapper>,
  );
  await screen.findByTestId('wick-inspector');
  // Let the approvals fetch settle before counting.
  await waitFor(() => expect(approvalsApi.getApprovals).toHaveBeenCalled());
  await act(async () => {});
  counts.summary = 0;
  counts.page = 0;
}

beforeAll(() => {
  initI18n('zh-CN');
});

beforeEach(async () => {
  await initI18n('zh-CN').changeLanguage('zh-CN');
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
  vi.spyOn(approvalsApi, 'getApprovals').mockResolvedValue({
    manual_approval_required: true,
    pending: [],
    recent: [],
  });
  useWickStore.getState().bind(null);
  seed();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe('InspectorPage render isolation', () => {
  it('ticks on another symbol re-render neither the page nor the verdict block', async () => {
    await renderPage();
    act(() => {
      for (let i = 1; i <= 20; i += 1) {
        useWickStore
          .getState()
          .ingest(makeState('ETH/USDT', { ts_ms: T0 + i * 500, price: 3_000 + i }), T0 + i * 500);
      }
    });
    expect(counts.page).toBe(0);
    expect(counts.summary).toBe(0);
    // The ETH row itself did update.
    expect(screen.getByTestId('wick-rail-ETH/USDT')).toHaveTextContent('3,020');
  });

  it('a tick on the selected symbol repaints the verdict block only', async () => {
    await renderPage();
    act(() => {
      useWickStore
        .getState()
        .ingest(makeState('BTC/USDT', { ts_ms: T0 + 500, price: 60_100 }), T0 + 500);
    });
    expect(counts.summary).toBe(1);
    expect(counts.page).toBe(0);
  });

  it('a heartbeat that changes nothing on screen renders nothing on the page', async () => {
    await renderPage();
    act(() => {
      useWickStore.getState().ingest(makeHb(1, { ts_ms: T0 + 1_000 }), T0 + 1_000);
    });
    expect(counts.page).toBe(0);
    expect(counts.summary).toBe(0);
  });
});

describe('InspectorPage keyboard', () => {
  it('j / k step through symbols, number keys jump, and typing in a field is ignored', async () => {
    await renderPage();
    const user = userEvent.setup();
    const pressed = (s: string) => screen.getByTestId(`wick-rail-${s}`).getAttribute('aria-pressed');

    // Sorted order: BNB, BTC, ETH.
    await user.keyboard('j');
    expect(pressed('ETH/USDT')).toBe('true');
    await user.keyboard('k');
    expect(pressed('BTC/USDT')).toBe('true');
    await user.keyboard('1');
    expect(pressed('BNB/USDT')).toBe('true');

    const field = document.createElement('input');
    document.body.appendChild(field);
    expect(isTypingTarget(field)).toBe(true);
    field.focus();
    await user.keyboard('j');
    expect(pressed('BNB/USDT')).toBe('true');
    field.remove();
  });

  it('ArrowDown inside the rail moves selection and focus together', async () => {
    await renderPage();
    const user = userEvent.setup();
    const btc = screen.getByTestId('wick-rail-BTC/USDT');
    btc.focus();
    await user.keyboard('{ArrowDown}');
    const eth = screen.getByTestId('wick-rail-ETH/USDT');
    expect(eth).toHaveAttribute('aria-pressed', 'true');
    expect(eth).toHaveFocus();
  });
});
