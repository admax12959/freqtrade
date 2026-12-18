import type { ReactNode } from 'react';
import { MantineProvider } from '@mantine/core';
import { act, cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { wickApi } from '@/core/api/wickApi';
import type {
  WickEpisodeDetail,
  WickEpisodeList,
  WickEpisodeRow,
  WickReplayResult,
} from '@/core/api/wickTypes';
import { initI18n } from '@/i18n';
import { RecordsPage } from '@/pages/wick/RecordsPage';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';
import { initialWickStreamState } from '@/core/wick/reducer';
import { makeEvent } from './fixtures';

vi.mock('@/core/api/wickApi', () => ({
  wickApi: {
    listEpisodes: vi.fn(),
    getEpisode: vi.fn(),
    exportEpisodes: vi.fn(),
    replayEpisodes: vi.fn(),
  },
}));

const api = vi.mocked(wickApi);

function deferred<T>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeRow(id: string, overrides: Partial<WickEpisodeRow> = {}): WickEpisodeRow {
  return {
    episode_id: id,
    origin_seq: 1,
    ts_ms: new Date(2026, 11, 17, 10, 0, 0).getTime(),
    symbol: 'BTC/USDT',
    mode: 'dry_run',
    regime: 'ISOLATED_WICK',
    outcome: 'EXITED_PROFIT',
    gate_reason: 'ELIGIBLE',
    p_lcb: 0.4123,
    ev_lcb_bps: 12.345,
    rho_venue: 0.8,
    result_bps: 8.5,
    approval_channel: 'web',
    ...overrides,
  };
}

function page(items: WickEpisodeRow[], next: string | null = null, total = items.length): WickEpisodeList {
  return { items, next_cursor: next, total };
}

const EP_ID = 'run-1:BTC/USDT:42';

function makeDetail(): WickEpisodeDetail {
  return {
    row: makeRow(EP_ID),
    events: [
      makeEvent(1, {
        payload: { prev: 'IDLE', event: 'QUOTE_PLACED', next: 'QUOTING', reason: 'gate_pass' },
      }),
      makeEvent(2, { event_kind: 'ORDER', payload: { side: 'buy' } }),
      makeEvent(3, {
        payload: { prev: 'QUOTING', event: 'ORDER_FILLED', next: 'IN_POSITION', reason: null },
      }),
    ],
    snapshot: {
      version: 3,
      inputs: { sigma: 0.123456789, venue: { rho: null, depth: [1, 2.5] }, ts_ms: 1734400000123 },
      outputs: { p_lcb: 0.4 },
    },
  };
}

let probe = '';
function LocationProbe() {
  probe = useLocation().pathname;
  return null;
}

function renderPage(path = '/wick/records') {
  const Wrap = ({ children }: { children: ReactNode }) => (
    <MantineProvider env="test">
      <MemoryRouter initialEntries={[path]}>
        <LocationProbe />
        {children}
      </MemoryRouter>
    </MantineProvider>
  );
  return render(
    <Routes>
      <Route path="/wick/records" element={<RecordsPage />} />
      <Route path="/wick/records/:episodeId" element={<RecordsPage />} />
    </Routes>,
    { wrapper: Wrap },
  );
}

beforeAll(() => {
  initI18n('en');
});

beforeEach(() => {
  vi.resetAllMocks();
  useBotStore.setState({ activeBotId: 'bot-1' });
  useWickStore.setState({ stream: { ...initialWickStreamState(), mode: 'dry_run' } });
  api.listEpisodes.mockResolvedValue(page([makeRow('run-1:BTC/USDT:1')]));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
});

async function pickOption(label: string, option: string) {
  const user = userEvent.setup();
  await user.click(screen.getByRole('textbox', { name: label }));
  await user.click(await screen.findByRole('option', { name: option }));
  return user;
}

describe('RecordsPage list', () => {
  it('loads the first page with the current mode and shows the per-row mode tag', async () => {
    renderPage();
    const table = await screen.findByRole('table');
    expect(within(table).getByText('BTC/USDT')).toBeInTheDocument();
    expect(api.listEpisodes).toHaveBeenCalledTimes(1);
    const [bot, filter, pageArg] = api.listEpisodes.mock.calls[0];
    expect(bot).toBe('bot-1');
    expect(filter).toEqual({ mode: 'dry_run' });
    expect(pageArg).toEqual({ cursor: undefined, limit: 100 });
    const row = within(table).getByText('BTC/USDT').closest('tr') as HTMLElement;
    expect(within(row).getByText('[Paper mode]')).toBeInTheDocument();
    expect(within(row).getByText('Exited in profit').getAttribute('style') ?? '').toMatch(/teal/);
    expect(screen.getByText('1 shown of 1')).toBeInTheDocument();
  });

  it('refetches on filter change, aborts the old request and drops its stale response', async () => {
    const first = deferred<WickEpisodeList>();
    api.listEpisodes.mockReset();
    api.listEpisodes.mockReturnValueOnce(first.promise);
    api.listEpisodes.mockResolvedValueOnce(
      page([makeRow('run-1:ETH/USDT:2', { symbol: 'ETH/USDT', outcome: 'EXITED_LOSS' })]),
    );
    renderPage();
    await waitFor(() => expect(api.listEpisodes).toHaveBeenCalledTimes(1));
    const firstSignal = api.listEpisodes.mock.calls[0][3]?.signal as AbortSignal;

    await pickOption('Outcome', 'Exited at a loss');

    await waitFor(() => expect(api.listEpisodes).toHaveBeenCalledTimes(2));
    expect(api.listEpisodes.mock.calls[1][1]).toEqual({ mode: 'dry_run', outcome: ['EXITED_LOSS'] });
    expect(firstSignal.aborted).toBe(true);
    const table = await screen.findByRole('table');
    expect(within(table).getByText('ETH/USDT')).toBeInTheDocument();

    await act(async () => {
      first.resolve(page([makeRow('run-1:BTC/USDT:1')], null, 99));
      await first.promise;
    });
    expect(within(table).queryByText('BTC/USDT')).not.toBeInTheDocument();
    expect(screen.getByText('1 shown of 1')).toBeInTheDocument();
  });

  it('changing mode is explicit and drops the mode key for all modes', async () => {
    renderPage();
    await screen.findByRole('table');
    const user = userEvent.setup();
    await user.click(screen.getByRole('textbox', { name: 'Mode' }));
    await user.click(await screen.findByRole('option', { name: 'All modes' }));
    await waitFor(() => expect(api.listEpisodes).toHaveBeenCalledTimes(2));
    expect(api.listEpisodes.mock.calls[1][1]).toEqual({});
  });

  it('load more appends rows with the server cursor and hides the button at the end', async () => {
    api.listEpisodes.mockReset();
    api.listEpisodes.mockResolvedValueOnce(page([makeRow('a:1')], 'cur-1', 2));
    api.listEpisodes.mockResolvedValueOnce(
      page([makeRow('a:2', { symbol: 'BNB/USDT' })], null, 2),
    );
    renderPage();
    const user = userEvent.setup();
    const table = await screen.findByRole('table');
    expect(within(table).getByText('BTC/USDT')).toBeInTheDocument();
    expect(screen.getByText('1 shown of 2')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Load more' }));

    expect(await within(table).findByText('BNB/USDT')).toBeInTheDocument();
    expect(within(table).getByText('BTC/USDT')).toBeInTheDocument();
    expect(api.listEpisodes.mock.calls[1][2]).toEqual({ cursor: 'cur-1', limit: 100 });
    expect(screen.getByText('2 shown of 2')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Load more' })).not.toBeInTheDocument();
  });

  it('shows the empty state', async () => {
    api.listEpisodes.mockResolvedValue(page([]));
    renderPage();
    expect(await screen.findByText('No records match the filters.')).toBeInTheDocument();
  });

  it('shows an error state and retry refetches', async () => {
    api.listEpisodes.mockReset();
    api.listEpisodes.mockRejectedValueOnce(new Error('boom'));
    api.listEpisodes.mockResolvedValueOnce(page([makeRow('a:1')]));
    renderPage();
    const user = userEvent.setup();
    expect(await screen.findByRole('alert')).toHaveTextContent('Failed to load records.');
    expect(screen.getByRole('alert')).toHaveTextContent('boom');
    await user.click(screen.getByRole('button', { name: 'Retry' }));
    const table = await screen.findByRole('table');
    expect(within(table).getByText('BTC/USDT')).toBeInTheDocument();
    expect(api.listEpisodes).toHaveBeenCalledTimes(2);
  });

  it('uses semantic text colors for outcome and result', async () => {
    api.listEpisodes.mockResolvedValue(
      page([
        makeRow('a:1', { outcome: 'EXITED_LOSS', result_bps: -4.2 }),
        makeRow('a:2', { outcome: 'UNFILLED', result_bps: null }),
      ]),
    );
    renderPage();
    const table = await screen.findByRole('table');
    const loss = within(table).getByText('Exited at a loss');
    expect(loss.getAttribute('data-c') ?? loss.getAttribute('style') ?? '').toMatch(/red/);
    expect(within(table).getByText('-4.20').getAttribute('style') ?? '').toMatch(/red/);
    expect(within(table).getByText('Unfilled').getAttribute('style') ?? '').toMatch(/dimmed/);
  });
});

describe('RecordsPage drawer', () => {
  it('opens the drawer from a deep link over the mounted list and closes back to the list', async () => {
    api.getEpisode.mockResolvedValue(makeDetail());
    renderPage(`/wick/records/${encodeURIComponent(EP_ID)}`);
    const user = userEvent.setup();

    expect(await screen.findByText('Decision detail')).toBeInTheDocument();
    expect(api.getEpisode).toHaveBeenCalledTimes(1);
    expect(api.getEpisode.mock.calls[0][1]).toBe(EP_ID);
    // list is mounted behind the drawer
    expect(await screen.findAllByText('BTC/USDT')).not.toHaveLength(0);

    const rows = await screen.findAllByTestId('transition-row');
    expect(rows).toHaveLength(2);
    expect(within(rows[0]).getByText('Idle')).toBeInTheDocument();
    expect(within(rows[0]).getByText('Quoting')).toBeInTheDocument();
    expect(within(rows[0]).getByText('Quote placed')).toBeInTheDocument();
    expect(within(rows[0]).getByText(/gate_pass/)).toBeInTheDocument();
    expect(within(rows[1]).getByText('In position')).toBeInTheDocument();

    const listCalls = api.listEpisodes.mock.calls.length;
    await user.click(screen.getByRole('button', { name: /close/i }));
    await waitFor(() => expect(probe).toBe('/wick/records'));
    expect(api.listEpisodes).toHaveBeenCalledTimes(listCalls);
    expect(screen.queryByText('Decision detail')).not.toBeInTheDocument();
  });

  it('opens the drawer from a row click with the URL-encoded id', async () => {
    api.listEpisodes.mockResolvedValue(page([makeRow(EP_ID)]));
    api.getEpisode.mockResolvedValue(makeDetail());
    renderPage();
    const user = userEvent.setup();
    const table = await screen.findByRole('table');
    await user.click(within(table).getByText('BTC/USDT'));
    await waitFor(() => expect(probe).toBe(`/wick/records/${encodeURIComponent(EP_ID)}`));
    await waitFor(() => expect(api.getEpisode).toHaveBeenCalledTimes(1));
    expect(api.getEpisode.mock.calls[0][1]).toBe(EP_ID);
    // list was not refetched by the navigation
    expect(api.listEpisodes).toHaveBeenCalledTimes(1);
  });

  it('renders grouped snapshot values and the raw JSON tab', async () => {
    api.getEpisode.mockResolvedValue(makeDetail());
    renderPage(`/wick/records/${encodeURIComponent(EP_ID)}`);
    const user = userEvent.setup();
    const groups = await screen.findAllByTestId('snapshot-group');
    expect(groups.map((g) => g.querySelector('p')?.textContent)).toEqual([
      'General',
      'inputs',
      'outputs',
    ]);
    const inputs = within(groups[1]);
    expect(inputs.getByText('sigma').nextSibling).toHaveTextContent('0.123457');
    expect(inputs.getByText('venue.rho').nextSibling).toHaveTextContent('-');
    expect(inputs.getByText('venue.depth').nextSibling).toHaveTextContent('1, 2.5');
    expect(inputs.getByText('ts_ms').nextSibling).toHaveTextContent('1734400000123');

    await user.click(screen.getByRole('tab', { name: 'Raw JSON' }));
    expect(await screen.findByText(/"version": 3/)).toBeInTheDocument();
  });

  it('shows a drawer error with retry', async () => {
    api.getEpisode.mockRejectedValueOnce(new Error('nope'));
    api.getEpisode.mockResolvedValueOnce(makeDetail());
    renderPage(`/wick/records/${encodeURIComponent(EP_ID)}`);
    const user = userEvent.setup();
    expect(await screen.findByText('Failed to load detail.')).toBeInTheDocument();
    const alert = screen.getByText('Failed to load detail.').closest('[role="alert"]') as HTMLElement;
    await user.click(within(alert).getByRole('button', { name: 'Retry' }));
    expect(await screen.findAllByTestId('transition-row')).toHaveLength(2);
  });
});

describe('RecordsPage export', () => {
  let downloads: string[];
  let createUrl: ReturnType<typeof vi.fn>;

  beforeEach(() => {
    downloads = [];
    createUrl = vi.fn(() => 'blob:mock');
    Object.assign(URL, { createObjectURL: createUrl, revokeObjectURL: vi.fn() });
    vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      downloads.push(this.download);
    });
  });

  it('shows pending immediately, calls the API once and downloads with the dated filename', async () => {
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date(2026, 11, 17, 23, 37, 5));
    const pending = deferred<string>();
    api.exportEpisodes.mockReturnValue(pending.promise);
    api.listEpisodes.mockResolvedValue(page([makeRow('a:1')], null, 321));
    renderPage();
    const user = userEvent.setup({ advanceTimers: () => undefined });
    const button = await screen.findByRole('button', { name: 'Export filtered (321)' });

    await user.click(button);
    const busy = await screen.findByRole('button', { name: 'Exporting' });
    expect(busy).toBeDisabled();
    await user.click(busy);
    expect(api.exportEpisodes).toHaveBeenCalledTimes(1);
    expect(api.exportEpisodes.mock.calls[0][0]).toBe('bot-1');
    expect(api.exportEpisodes.mock.calls[0][1]).toEqual({ mode: 'dry_run' });

    await act(async () => {
      pending.resolve('{"header":1}\n{"row":1}\n');
      await pending.promise;
    });
    await waitFor(() => expect(downloads).toEqual(['wick-records-dry_run-20261217-2337.jsonl']));
    const blob = createUrl.mock.calls[0][0] as Blob;
    const blobText = await new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result ?? ''));
      reader.onerror = () => reject(reader.error);
      reader.readAsText(blob);
    });
    expect(blobText).toBe('{"header":1}\n{"row":1}\n');
    expect(await screen.findByRole('button', { name: 'Export filtered (321)' })).toBeEnabled();
  });

  it('disables export above 50000 rows and asks to narrow the filters', async () => {
    api.listEpisodes.mockResolvedValue(page([makeRow('a:1')], 'c', 50_001));
    renderPage();
    const button = await screen.findByRole('button', { name: 'Export filtered (50001)' });
    expect(button).toBeDisabled();
    expect(screen.getByText('More than 50000 records. Narrow the filters.')).toBeInTheDocument();
    expect(api.exportEpisodes).not.toHaveBeenCalled();
  });

  it('shows an export failure without downloading', async () => {
    api.exportEpisodes.mockRejectedValue(new Error('x'));
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Export filtered (1)' }));
    expect(await screen.findByText('Export failed.')).toBeInTheDocument();
    expect(downloads).toEqual([]);
  });
});

describe('RecordsPage replay', () => {
  async function runReplay(result: WickReplayResult) {
    api.replayEpisodes.mockResolvedValue(result);
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole('button', { name: 'Replay check' }));
    return screen.findByTestId('replay-result');
  }

  it('reports divergence without success wording and links to the first diverged record', async () => {
    const box = await runReplay({
      total: 9,
      identical: 7,
      diverged: 2,
      first_diverged_episode_id: 'run-1:ETH/USDT:9',
    });
    expect(within(box).getByText('identical 7 / diverged 2')).toBeInTheDocument();
    expect(within(box).getByText('Some records differ from the original decision.')).toBeInTheDocument();
    expect(within(box).queryByText('All identical.')).not.toBeInTheDocument();
    expect(within(box).getByRole('link', { name: 'Open first diverged record' })).toHaveAttribute(
      'href',
      '/wick/records/run-1%3AETH%2FUSDT%3A9',
    );
    expect(api.replayEpisodes.mock.calls[0][1]).toEqual({ filter: { mode: 'dry_run' } });
  });

  it('uses success wording only when nothing diverged and the total is positive', async () => {
    const box = await runReplay({ total: 5, identical: 5, diverged: 0, first_diverged_episode_id: null });
    expect(within(box).getByText('identical 5 / diverged 0')).toBeInTheDocument();
    expect(within(box).getByText('All identical.')).toBeInTheDocument();
    expect(within(box).queryByRole('link')).not.toBeInTheDocument();
  });

  it('does not claim success for an empty replay', async () => {
    const box = await runReplay({ total: 0, identical: 0, diverged: 0, first_diverged_episode_id: null });
    expect(within(box).getByText('No records to replay.')).toBeInTheDocument();
    expect(within(box).queryByText('All identical.')).not.toBeInTheDocument();
  });

  it('clears the result when the filter changes', async () => {
    await runReplay({ total: 5, identical: 5, diverged: 0, first_diverged_episode_id: null });
    await pickOption('Outcome', 'Halted');
    await waitFor(() => expect(screen.queryByTestId('replay-result')).not.toBeInTheDocument());
  });
});
