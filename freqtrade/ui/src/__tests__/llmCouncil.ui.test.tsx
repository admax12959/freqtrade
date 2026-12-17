import type { ReactNode } from 'react';
import { CodeHighlightAdapterProvider, createHighlightJsAdapter } from '@mantine/code-highlight';
import { Alert, MantineProvider } from '@mantine/core';
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import hljs from 'highlight.js/lib/core';
import diffLang from 'highlight.js/lib/languages/diff';
import jsonLang from 'highlight.js/lib/languages/json';
import markdownLang from 'highlight.js/lib/languages/markdown';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { LlmPreflightHeader } from '@/components/llm/LlmPreflightHeader';
import { AppShellLayout } from '@/components/shell/AppShellLayout';
import { ApiError } from '@/core/api/client';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { llmApi } from '@/core/api/llmApi';
import type {
  AuditLogDetailOut,
  EvalRunOut,
  LiveAttributionOut,
  LLMStatusOut,
  PromptTemplateOut,
  PromptVersionOut,
  ProviderOut,
  StrategyBindingListOut,
  TradeAttributionOut,
  TradeSchema,
} from '@/core/api/types';
import { initI18n } from '@/i18n';
import { LlmEvalPage } from '@/pages/llm/LlmEvalPage';
import { LlmEvalRunDetailPage } from '@/pages/llm/LlmEvalRunDetailPage';
import { LlmLogDetailPage } from '@/pages/llm/LlmLogDetailPage';
import { LlmLogsPage } from '@/pages/llm/LlmLogsPage';
import { LlmPromptDetailPage } from '@/pages/llm/LlmPromptDetailPage';
import { LlmPromptsPage } from '@/pages/llm/LlmPromptsPage';
import { LlmProviderDetailPage } from '@/pages/llm/LlmProviderDetailPage';
import { LlmProvidersPage } from '@/pages/llm/LlmProvidersPage';
import { TradeDetailDrawer } from '@/pages/trade/TradeDetailDrawer';
import { createEmptyBotRuntime, useBotStore } from '@/store/botStore';
import { createEmptyBotLlmState, useLlmStore } from '@/store/llmStore';

hljs.registerLanguage('json', jsonLang);
hljs.registerLanguage('diff', diffLang);
hljs.registerLanguage('markdown', markdownLang);
const codeHighlightAdapter = createHighlightJsAdapter(hljs);

function LocationProbe() {
  const loc = useLocation();
  return <div data-testid="location-probe">{`${loc.pathname}${loc.search}`}</div>;
}

function TestProviders({
  children,
  initialEntries = ['/'],
}: {
  children: ReactNode;
  initialEntries?: string[];
}) {
  return (
    <MantineProvider defaultColorScheme="dark">
      <CodeHighlightAdapterProvider adapter={codeHighlightAdapter}>
        <MemoryRouter initialEntries={initialEntries}>{children}</MemoryRouter>
      </CodeHighlightAdapterProvider>
    </MantineProvider>
  );
}

function makeStatus(overrides: Partial<LLMStatusOut> = {}): LLMStatusOut {
  return {
    enabled: true,
    runtime_attached: true,
    circuit_state: 'CLOSED',
    consecutive_failures: 0,
    active_provider: null,
    active_prompt: null,
    active_strategy: 'QwenBinancePerpsStrategy',
    epoch_initialized: true,
    agent_mode: 'multi',
    binding_epoch: 3,
    heterogeneity_status: 'heterogeneous',
    preflight_invariants: [
      { key: 'reviewer', status: 'ok', code: 'PASSED', detail: 'Live cert passed', link_path: '/llm/prompts' },
      { key: 'critic', status: 'ok', code: 'PASSED', detail: 'Live cert passed', link_path: '/llm/prompts' },
      { key: 'distinct', status: 'ok', code: 'heterogeneous', detail: 'Distinct models', link_path: '/llm/providers' },
      { key: 'risk', status: 'ok', code: 'CLOSED', detail: 'Healthy', link_path: '/llm/providers' },
    ],
    halt_state: {
      is_halted: false,
      halt_code: '',
      actual_value: null,
      threshold_value: null,
      trigger_detail: {},
      halted_at: null,
      active_epoch_id: 2,
      current_baseline_capital: 12500,
      snapshot_is_degraded: false,
    },
    latency_p50_ms: 140,
    latency_p95_ms: 420,
    total_requests_1h: 25,
    error_rate_1h: 0.04,
    error_counts_1h: {},
    pair_freshness: [],
    ...overrides,
  };
}

const SAMPLE_PROVIDERS: ProviderOut[] = [
  {
    id: 'prov-rev',
    name: 'Qwen3-32B Local',
    base_url: 'http://127.0.0.1:8001/v1',
    model: 'qwen3-32b',
    role_slot: 'fast',
    has_api_key: false,
    api_key_masked: '',
    response_format_mode: 'json_object',
    send_chat_template_kwargs: false,
    timeout_connect_s: 5,
    timeout_read_s: 45,
    max_tokens: 1024,
    rpm_limit: 60,
    daily_token_limit: 2_000_000,
    is_active: false,
    bound_roles: ['QwenBinancePerpsStrategy:reviewer'],
    circuit_state: 'CLOSED',
    today_requests: 42,
    today_tokens: 1_800_000,
    daily_token_ratio: 0.9,
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
  },
  {
    id: 'prov-crit',
    name: 'DeepSeek Critic',
    base_url: 'http://127.0.0.1:8002/v1',
    model: 'deepseek-r1-distill',
    role_slot: 'reasoning',
    has_api_key: true,
    api_key_masked: 'sk-***1234',
    response_format_mode: 'json_schema',
    send_chat_template_kwargs: true,
    timeout_connect_s: 5,
    timeout_read_s: 45,
    max_tokens: 1024,
    rpm_limit: 60,
    daily_token_limit: 1_000_000,
    is_active: false,
    bound_roles: [],
    circuit_state: 'HALF_OPEN',
    today_requests: 5,
    today_tokens: 100_000,
    daily_token_ratio: 0.1,
    created_at: '2026-12-15T00:00:00Z',
    updated_at: '2026-12-16T00:00:00Z',
  },
];

const SAMPLE_PROMPTS: PromptVersionOut[] = [
  {
    id: 'pv-rev-1',
    profile: 'perps-reviewer',
    version: 'v1',
    role: 'reviewer',
    hash_version: 2,
    source_template_id: 'perps_reviewer_trend_v1',
    prompt_hash: 'aaaa111122223333',
    system_template: 'Reviewer system',
    user_template: 'Pair {{ pair }}',
    required_vars: ['pair', 'close'],
    temperature: 0.1,
    max_tokens: 512,
    allow_thinking: false,
    output_schema_version: 'reviewer_v1',
    is_active: false,
    created_at: '2026-12-16T00:00:00Z',
  },
  {
    id: 'pv-crit-1',
    profile: 'perps-critic',
    version: 'v1',
    role: 'critic',
    hash_version: 2,
    source_template_id: 'perps_critic_falsifier_v1',
    prompt_hash: 'bbbb444455556666',
    system_template: 'Critic system',
    user_template: 'Pair {{ pair }}',
    required_vars: ['pair', 'close'],
    temperature: 0.1,
    max_tokens: 512,
    allow_thinking: false,
    output_schema_version: 'critic_v1',
    is_active: false,
    created_at: '2026-12-16T00:00:00Z',
  },
];

const SAMPLE_TEMPLATES: PromptTemplateOut[] = [
  {
    template_id: 'perps_reviewer_trend_v1',
    role: 'reviewer',
    profile: 'perps_reviewer_trend',
    version: 'v1',
    system_template: 'Trend reviewer system',
    user_template: 'Pair {{ pair }} close {{ close }}',
    required_vars: ['pair', 'close', 'rsi'],
    temperature: 0.1,
    max_tokens: 512,
    allow_thinking: false,
    output_schema_version: 'reviewer_v1',
    prompt_hash: 'tplhash1111',
  },
  {
    template_id: 'perps_critic_falsifier_v1',
    role: 'critic',
    profile: 'perps_critic_falsifier',
    version: 'v1',
    system_template: 'Falsifier critic system',
    user_template: 'Pair {{ pair }} funding {{ funding_rate }}',
    required_vars: ['pair', 'funding_rate'],
    temperature: 0.1,
    max_tokens: 512,
    allow_thinking: false,
    output_schema_version: 'critic_v1',
    prompt_hash: 'tplhash2222',
  },
];

const SAMPLE_TRADE: TradeSchema = {
  trade_id: 99,
  pair: 'BTC/USDT:USDT',
  base_currency: 'BTC',
  quote_currency: 'USDT',
  is_open: false,
  is_short: false,
  exchange: 'binance',
  amount: 0.05,
  amount_requested: 0.05,
  stake_amount: 1000,
  strategy: 'QwenBinancePerpsStrategy',
  timeframe: 5,
  open_date: '2026-12-16 00:00:00',
  open_timestamp: 1765843200000,
  open_rate: 90000,
  open_trade_value: 1000,
  realized_profit: 32.5,
  nr_of_successful_entries: 2,
  nr_of_successful_exits: 2,
  has_open_orders: false,
  orders: [],
  profit_abs: 32.5,
  profit_pct: 3.25,
};

function setupBot(
  runMode: 'live' | 'dry_run' | 'webserver' = 'live',
  status: LLMStatusOut | null = makeStatus(),
) {
  const rt = createEmptyBotRuntime();
  rt.online = true;
  rt.runMode = runMode;
  rt.wsStatus = runMode === 'webserver' ? 'disabled' : 'connected';
  rt.showConfig = {
    strategy: status?.active_strategy ?? undefined,
    dry_run: runMode !== 'live',
  } as typeof rt.showConfig;

  const llmState = createEmptyBotLlmState();
  llmState.status = status;
  llmState.providers = SAMPLE_PROVIDERS;
  llmState.prompts = SAMPLE_PROMPTS;
  llmState.templates = SAMPLE_TEMPLATES;

  useBotStore.setState({
    bots: [
      {
        id: 'bot-1',
        name: 'Perps Primary',
        baseUrl: 'http://127.0.0.1:8080',
        authMode: 'jwt',
        username: 'freqtrader',
        accessToken: 'tok',
        autoConnectWs: false,
      },
    ],
    activeBotId: 'bot-1',
    runtimeByBot: { 'bot-1': rt },
    bootstrapBot: async () => {},
  });

  useLlmStore.setState({
    byBot: { 'bot-1': llmState },
    haltResumeModalOpen: false,
  });
}

describe('LLM Prompt Library & Council UI (Phase 4 Item 26)', () => {
  beforeAll(() => {
    initI18n('en');
  });

  const initialBotState = useBotStore.getState();
  const initialLlmState = useLlmStore.getState();

  beforeEach(() => {
    useBotStore.setState({ ...initialBotState, bots: [], activeBotId: null, runtimeByBot: {} });
    useLlmStore.setState({ ...initialLlmState, byBot: {}, haltResumeModalOpen: false });
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    useBotStore.setState(initialBotState, true);
    useLlmStore.setState(initialLlmState, true);
  });

  it('renders top-bar status capsule + Popover and enforces 400ms Hitstop (with abort) when switching live bot to Single', async () => {
    setupBot('live', makeStatus({ agent_mode: 'multi' }));
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus({ agent_mode: 'multi' }));
    const updateConfigSpy = vi
      .spyOn(llmApi, 'updateConfig')
      .mockResolvedValue(makeStatus({ agent_mode: 'single' }));

    render(
      <TestProviders initialEntries={['/']}>
        <Routes>
          <Route element={<AppShellLayout />}>
            <Route path="/" element={<Alert>Home</Alert>} />
            <Route path="/llm/prompts" element={<LocationProbe />} />
            <Route path="/llm/providers" element={<LocationProbe />} />
          </Route>
        </Routes>
      </TestProviders>,
    );

    const capsule = screen.getByTestId('nav-badge-llm-circuit');
    expect(capsule).toHaveTextContent('Multi OK');

    fireEvent.click(capsule);
    const popover = await screen.findByTestId('llm-status-popover');
    expect(popover).toBeInTheDocument();
    expect(screen.getByTestId('popover-link-reviewer')).toBeInTheDocument();
    expect(screen.getByTestId('popover-link-critic')).toBeInTheDocument();
    expect(screen.getByTestId('popover-link-distinct')).toBeInTheDocument();
    expect(screen.getByTestId('popover-link-risk')).toBeInTheDocument();

    // Switch live bot to Single -> arms 400ms Hitstop, abort before commit
    vi.useFakeTimers();
    const singleRadio = within(screen.getByTestId('llm-agent-mode-control')).getByLabelText('Single');
    fireEvent.click(singleRadio);
    expect(screen.getByTestId('llm-mode-hitstop-abort')).toBeInTheDocument();
    expect(updateConfigSpy).not.toHaveBeenCalled();

    fireEvent.click(screen.getByTestId('llm-mode-hitstop-abort'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(500);
    });
    expect(updateConfigSpy).not.toHaveBeenCalled();

    // Trigger again and let 400ms expire -> commits updateConfig once
    fireEvent.click(singleRadio);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(updateConfigSpy).toHaveBeenCalledTimes(1);
    expect(updateConfigSpy).toHaveBeenCalledWith('bot-1', { agent_mode: 'single' });
  });

  it('refreshes /llm/status on WS warning, shows Halt Banner, and blocks manual resume when snapshot_is_degraded', async () => {
    const haltedDegraded = makeStatus({
      halt_state: {
        is_halted: true,
        halt_code: 'HALT_DAILY_LOSS',
        actual_value: -0.024,
        threshold_value: -0.02,
        trigger_detail: {},
        halted_at: '2026-12-16T10:00:00Z',
        active_epoch_id: 4,
        current_baseline_capital: 12500,
        snapshot_is_degraded: true,
      },
    });
    setupBot('live', makeStatus());

    const getStatusSpy = vi.spyOn(llmApi, 'getStatus').mockResolvedValue(haltedDegraded);
    const resumeSpy = vi.spyOn(llmApi, 'resumeHalt').mockResolvedValue({ epoch_id: 5 });

    render(
      <TestProviders initialEntries={['/']}>
        <Routes>
          <Route element={<AppShellLayout />}>
            <Route path="/" element={<Alert>Home</Alert>} />
          </Route>
        </Routes>
      </TestProviders>,
    );

    // WS warning triggers fetchStatus
    await act(async () => {
      useBotStore.getState().handleWsMessage('bot-1', {
        type: 'warning',
        msg: 'HALT_DAILY_LOSS triggered',
      });
    });

    await waitFor(() => {
      expect(getStatusSpy).toHaveBeenCalled();
      expect(screen.getByTestId('llm-halt-banner')).toBeInTheDocument();
    });

    fireEvent.click(screen.getByTestId('llm-halt-resume-open'));
    expect(await screen.findByTestId('llm-halt-baseline-capital')).toHaveTextContent('12500.00');
    expect(screen.getByTestId('llm-halt-resume-modal')).toBeInTheDocument();
    expect(screen.getByTestId('llm-halt-degraded-alert')).toBeInTheDocument();

    fireEvent.change(screen.getByTestId('llm-halt-resume-reason'), {
      target: { value: 'Verified risk limits' },
    });
    // Still disabled because snapshot_is_degraded === true
    expect(screen.getByTestId('llm-halt-resume-submit')).toBeDisabled();

    // Clear degraded flag -> submit enabled & sends confirmed_capital
    act(() => {
      useLlmStore.setState((prev) => ({
        byBot: {
          'bot-1': {
            ...prev.byBot['bot-1'],
            status: {
              ...haltedDegraded,
              halt_state: { ...haltedDegraded.halt_state, snapshot_is_degraded: false },
            },
          },
        },
      }));
    });

    const submitBtn = screen.getByTestId('llm-halt-resume-submit');
    expect(submitBtn).not.toBeDisabled();
    fireEvent.click(submitBtn);

    await waitFor(() => {
      expect(resumeSpy).toHaveBeenCalledWith('bot-1', {
        audit_reason: 'Verified risk limits',
        confirmed_capital: 12500,
      });
    });
  });

  it('renders LlmPreflightHeader 4-chip matrix and webserver strategy selector', async () => {
    const webserverStatus = makeStatus({
      runtime_attached: false,
      active_strategy: null,
      agent_mode: 'multi',
      preflight_invariants: [
        { key: 'reviewer', status: 'ok', code: 'PASSED', detail: '', link_path: '/llm/prompts' },
        { key: 'critic', status: 'warn', code: 'LEGACY_MIGRATED', detail: '', link_path: '/llm/prompts' },
        { key: 'distinct', status: 'error', code: 'IDENTICAL_COUNCIL_PAIR', detail: '', link_path: '/llm/providers' },
        { key: 'risk', status: 'ok', code: 'CLOSED', detail: '', link_path: '/llm/providers' },
      ],
    });
    setupBot('webserver', webserverStatus);
    vi.spyOn(freqtradeApi, 'strategies').mockResolvedValue({
      strategies: ['QwenBinancePerpsStrategy', 'AltStrategy'],
    });
    const fetchStatusSpy = vi.spyOn(llmApi, 'getStatus').mockImplementation(async (_botId, opts) =>
      makeStatus({
        ...webserverStatus,
        active_strategy: opts?.strategy ?? null,
      }),
    );
    const fetchBindingsSpy = vi.spyOn(llmApi, 'listBindings').mockResolvedValue({
      quant_strategy: 'AltStrategy',
      agent_mode: 'multi',
      binding_epoch: 1,
      heterogeneity_status: 'heterogeneous',
      bindings: [],
    });
    const updateConfigSpy = vi
      .spyOn(llmApi, 'updateConfig')
      .mockResolvedValue(makeStatus({ ...webserverStatus, active_strategy: 'AltStrategy' }));

    render(
      <TestProviders initialEntries={['/llm/prompts']}>
        <LlmPreflightHeader />
      </TestProviders>,
    );

    expect(screen.getByTestId('preflight-chip-reviewer')).toBeInTheDocument();
    expect(screen.getByTestId('preflight-chip-critic')).toBeInTheDocument();
    expect(screen.getByTestId('preflight-chip-distinct')).toBeInTheDocument();
    expect(screen.getByTestId('preflight-chip-risk')).toBeInTheDocument();

    const selector = screen.getByTestId('llm-strategy-selector');
    fireEvent.click(selector);
    const option = await screen.findByText('AltStrategy');
    fireEvent.click(option);

    await waitFor(() => {
      expect(useLlmStore.getState().byBot['bot-1'].selectedStrategy).toBe('AltStrategy');
      expect(fetchStatusSpy).toHaveBeenCalledWith(
        'bot-1',
        expect.objectContaining({ strategy: 'AltStrategy' }),
      );
      expect(fetchBindingsSpy).toHaveBeenCalledWith('bot-1', 'AltStrategy', expect.anything());
    });

    // Regression: selector must stay mounted even after backend echoes active_strategy='AltStrategy'
    expect(screen.getByTestId('llm-strategy-selector')).toBeInTheDocument();

    // Regression: updateAgentMode forwards selectedStrategy to PUT /llm/config?strategy=
    await act(async () => {
      await useLlmStore.getState().updateAgentMode('bot-1', 'multi');
    });
    expect(updateConfigSpy).toHaveBeenCalledWith(
      'bot-1',
      { agent_mode: 'multi' },
      { strategy: 'AltStrategy' },
    );
  });

  it('supports Starter template 1-click clone and Cold-Start Path A/B modal in LlmPromptsPage', async () => {
    setupBot('live', makeStatus());
    const bindingsResp: StrategyBindingListOut = {
      quant_strategy: 'QwenBinancePerpsStrategy',
      agent_mode: 'multi',
      binding_epoch: 2,
      heterogeneity_status: 'heterogeneous',
      cold_start_status: {
        live_scored_samples: 6,
        path_a_dryrun_available: true,
        path_a_dryrun_samples: 35,
        path_a_has_matching_cert: true,
        path_b_eligible: true,
        path_b_used: false,
      },
      bindings: [
        {
          quant_strategy: 'QwenBinancePerpsStrategy',
          role: 'reviewer',
          prompt_version_id: 'pv-rev-1',
          provider_id: 'prov-rev',
          enabled: true,
          updated_at: '2026-12-16T00:00:00Z',
          activation_key: 'ak-1',
          certificate_status: 'legacy_migrated',
          latest_certificate: null,
          cold_start_status: {
            live_scored_samples: 6,
            path_a_dryrun_available: true,
            path_a_dryrun_samples: 35,
            path_a_has_matching_cert: true,
            path_b_eligible: true,
            path_b_used: false,
          },
        },
      ],
    };

    vi.spyOn(llmApi, 'listPrompts').mockResolvedValue({ prompts: SAMPLE_PROMPTS });
    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: SAMPLE_PROVIDERS });
    vi.spyOn(llmApi, 'listTemplates').mockResolvedValue({ templates: SAMPLE_TEMPLATES });
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());
    vi.spyOn(llmApi, 'listBindings').mockResolvedValue(bindingsResp);
    const createPromptSpy = vi.spyOn(llmApi, 'createPrompt').mockResolvedValue(SAMPLE_PROMPTS[0]);
    const updateBindingSpy = vi
      .spyOn(llmApi, 'updateBinding')
      .mockResolvedValue(bindingsResp.bindings[0]);

    render(
      <TestProviders initialEntries={['/llm/prompts']}>
        <LlmPromptsPage />
      </TestProviders>,
    );

    // Legacy migrated badge visible
    await waitFor(() => {
      expect(screen.getByTestId('binding-cert-reviewer')).toHaveTextContent(
        'Legacy Migrated (Re-Eval Required)',
      );
    });

    // Switch to Starter Templates tab & 1-click clone
    fireEvent.click(screen.getByTestId('prompts-tab-templates'));
    expect(screen.getByTestId('starter-template-perps_reviewer_trend_v1')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('clone-template-perps_reviewer_trend_v1'));

    await waitFor(() => {
      expect(createPromptSpy).toHaveBeenCalledWith(
        'bot-1',
        expect.objectContaining({
          source_template_id: 'perps_reviewer_trend_v1',
          role: 'reviewer',
        }),
      );
    });

    // Open 2D Binding modal -> Path A import & Path B 400ms hitstop override
    fireEvent.click(screen.getByTestId('bind-role-reviewer'));
    expect(await screen.findByTestId('cold-start-path-a')).toBeInTheDocument();
    expect(screen.getByTestId('binding-modal')).toBeInTheDocument();
    expect(screen.getByTestId('cold-start-path-b')).toBeInTheDocument();

    // Path A import_dryrun
    fireEvent.click(screen.getByTestId('cold-start-import-btn'));
    await waitFor(() => {
      expect(updateBindingSpy).toHaveBeenCalledWith(
        'bot-1',
        'QwenBinancePerpsStrategy',
        'reviewer',
        expect.objectContaining({ cold_start_action: 'import_dryrun' }),
      );
    });

    // Reopen & verify Path B override with 400ms Hitstop
    fireEvent.click(screen.getByTestId('bind-role-reviewer'));
    const auditReasonInput = await screen.findByTestId('cold-start-audit-reason');
    fireEvent.change(auditReasonInput, {
      target: { value: 'Bootstrap live deployment' },
    });
    vi.useFakeTimers();
    fireEvent.click(screen.getByTestId('cold-start-override-btn'));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(400);
    });
    expect(updateBindingSpy).toHaveBeenCalledWith(
      'bot-1',
      'QwenBinancePerpsStrategy',
      'reviewer',
      expect.objectContaining({
        cold_start_action: 'override',
        audit_reason: 'Bootstrap live deployment',
      }),
    );
  });

  it('displays bound roles, circuit/quota, disables delete for in-use provider, and warns on activation_key edit', async () => {
    setupBot('live', makeStatus());
    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: SAMPLE_PROVIDERS });
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());

    render(
      <TestProviders initialEntries={['/llm/providers']}>
        <LlmProvidersPage />
      </TestProviders>,
    );

    await waitFor(() => {
      expect(screen.getByTestId('provider-row-prov-rev')).toBeInTheDocument();
    });

    expect(screen.getByTestId('provider-bound-role-prov-rev')).toHaveTextContent(
      'QwenBinancePerpsStrategy:reviewer',
    );
    expect(screen.getByTestId('provider-circuit-prov-crit')).toHaveTextContent('Half-Open');
    expect(screen.getByTestId('provider-quota-prov-rev')).toHaveTextContent('90%');
    expect(screen.getByTestId('delete-provider-prov-rev')).toBeDisabled();
    expect(screen.getByTestId('delete-provider-prov-crit')).not.toBeDisabled();

    // Editing model triggers live-cert invalidation warning and isolates browser credential autofill
    fireEvent.click(screen.getByTestId('edit-provider-prov-rev'));
    const modelInput = await screen.findByLabelText(/Model Name/i);
    expect(modelInput).toHaveAttribute('autocomplete', 'off');
    expect(modelInput).toHaveAttribute('name', 'llm_provider_model');
    const apiKeyInput = screen.getByTestId('provider-form-apikey-input');
    expect(apiKeyInput).toHaveAttribute('autocomplete', 'new-password');
    expect(apiKeyInput).toHaveAttribute('name', 'llm_provider_api_key');
    expect(screen.queryByTestId('activation-key-warning')).toBeNull();
    fireEvent.change(modelInput, { target: { value: 'qwen3-72b' } });
    expect(screen.getByTestId('activation-key-warning')).toBeInTheDocument();
  });

  it('separates Machine Ledger & Live Ledger with explicit units and renders structured gate_details table in LlmEvalPage', async () => {
    setupBot('live', makeStatus());
    const liveAttr: LiveAttributionOut = {
      summary: {
        total_decisions: 40,
        linked_trades: 12,
        realized_pnl_abs: 245.5,
        win_rate: 0.667,
        profit_factor: 1.9,
        avg_profit_pct: 2.1,
        avg_mfe_pct: 3.4,
        avg_mae_pct: -1.1,
        approved_count: 15,
        blocked_count: 25,
        degraded_count: 0,
        filter_alpha_1: 0.01,
        filter_alpha_4: 0.025,
        filter_alpha_12: 0.04,
        dodged_loss_rate_4: 0.72,
        counterfactual_note: 'Unleveraged close-to-close forward return',
      },
      by_group: [],
      machine_ledger: [
        {
          group_key: 'g1',
          quant_strategy: 'QwenBinancePerpsStrategy',
          role: 'reviewer',
          prompt_version_id: 'pv-rev-1',
          provider_model_snapshot: 'qwen3-32b',
          n_signals: 40,
          action_rate: 0.375,
          veto_rate: null,
          avg_fwd_ret_4_bps: 18.5,
          filter_alpha_bps: 12.4,
          missing_fwd_n: 2,
          coverage_pct: 95.0,
        },
      ],
      live_ledger: [
        {
          group_key: 'g1',
          quant_strategy: 'QwenBinancePerpsStrategy',
          prompt_version_id: 'pv-rev-1',
          n_trades: 12,
          win_rate: 0.667,
          profit_factor: 1.9,
          realized_pnl_abs: 245.5,
          avg_mfe_pct: 3.4,
          avg_mae_pct: -1.1,
          human_approved_n: 10,
          human_rejected_n: 2,
          human_expired_n: 1,
        },
      ],
    };

    const evalRun: EvalRunOut = {
      id: 'eval-1',
      name: 'Critic V1 Dry-Run Replay',
      status: 'completed',
      arm_a_provider_id: 'prov-crit',
      arm_a_prompt_id: 'pv-crit-1',
      arm_b_provider_id: null,
      arm_b_prompt_id: null,
      quant_strategy: 'QwenBinancePerpsStrategy',
      timeframe: '5m',
      role: 'critic',
      snapshot_source: 'dry_run',
      activation_key: 'ak-crit',
      total_samples: 30,
      completed_samples: 30,
      summary_metrics: {},
      passed_gates: true,
      gate_reasons: [],
      gate_details: [
        { code: 'MIN_SCORED_SAMPLES', actual: 30, threshold: 20, verdict: 'PASS' },
        { code: 'JSON_ERROR_RATE', actual: 0.0, threshold: 0.05, verdict: 'PASS' },
      ],
      error_msg: '',
      started_at: '2026-12-16T00:00:00Z',
      finished_at: '2026-12-16T00:05:00Z',
    };

    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: SAMPLE_PROVIDERS });
    vi.spyOn(llmApi, 'listPrompts').mockResolvedValue({ prompts: SAMPLE_PROMPTS });
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());
    vi.spyOn(llmApi, 'getLiveAttribution').mockResolvedValue(liveAttr);
    vi.spyOn(llmApi, 'listEvalRuns').mockResolvedValue({ runs: [evalRun] });
    vi.spyOn(llmApi, 'getEvalRun').mockResolvedValue(evalRun);
    vi.spyOn(llmApi, 'listEvalSamples').mockResolvedValue({ total: 0, items: [] });

    render(
      <TestProviders initialEntries={['/llm/eval']}>
        <Routes>
          <Route path="/llm/eval" element={<LlmEvalPage />} />
          <Route path="/llm/eval/runs/:runId" element={<LlmEvalRunDetailPage />} />
        </Routes>
      </TestProviders>,
    );

    const machineCard = await screen.findByTestId('eval-machine-ledger');
    const liveCard = screen.getByTestId('eval-live-ledger');

    expect(within(machineCard).getByText('Signals (n)')).toBeInTheDocument();
    expect(within(machineCard).getByText('Avg Fwd +4 (bps)')).toBeInTheDocument();
    expect(within(machineCard).getByText('18.50 bps')).toBeInTheDocument();
    expect(within(machineCard).getByText('95.0%')).toBeInTheDocument();

    expect(within(liveCard).getByText('Trades (n)')).toBeInTheDocument();
    expect(within(liveCard).getByText('Realized PnL (Quote)')).toBeInTheDocument();
    expect(within(liveCard).getByText('Approved (n)')).toBeInTheDocument();

    // Switch to Offline Replay tab and navigate into dedicated run detail page
    fireEvent.click(screen.getByTestId('eval-tab-runs'));
    const runRow = await screen.findByTestId('eval-run-row-eval-1');
    fireEvent.click(runRow);

    const gateTable = await screen.findByTestId('eval-gate-details-table');
    expect(within(gateTable).getByText('MIN_SCORED_SAMPLES')).toBeInTheDocument();
    expect(within(gateTable).getByText('JSON_ERROR_RATE')).toBeInTheDocument();
    expect(screen.getByTestId('go-to-binding-eval-1')).toBeInTheDocument();
  });

  it('redirects LlmLogsPage ?trace_id= deep-link to LlmLogDetailPage and renders side-by-side Reviewer/Critic votes', async () => {
    setupBot('live', makeStatus());

    const revDetail: AuditLogDetailOut = {
      trace_id: 'trace-rev-1',
      ts_utc: '2026-12-16T12:00:00Z',
      pair: 'ETH/USDT:USDT',
      timeframe: '5m',
      candle_ts: 1765886400000,
      provider_id: 'prov-rev',
      prompt_version_id: 'pv-rev-1',
      prompt_hash: 'aaaa111122223333',
      action: 'long',
      confidence: 0.85,
      risk_scale: 0.75,
      error_class: 'NONE',
      http_status: 200,
      total_ms: 210,
      prompt_tokens: 400,
      completion_tokens: 80,
      was_entry_candidate: true,
      gate_outcome: 'approved',
      linked_trade_id: 99,
      run_id: 'run-council-77',
      role: 'reviewer',
      execution_status: 'completed',
      veto: null,
      risk_multiplier: null,
      is_truncated: true,
      quant_strategy: 'QwenBinancePerpsStrategy',
      human_decision: 'approved',
      input_snapshot: {},
      rendered_system: 'sys',
      rendered_user: 'usr',
      thinking_text: '',
      raw_output: '{}',
      parsed_decision: { action: 'long', reason: 'Strong EMA trend continuation' },
      error_detail: '',
      queue_wait_ms: 5,
      http_ms: 200,
      parse_ms: 5,
      candidate_side: 'long',
      ref_price: 3400,
    };

    const critDetail: AuditLogDetailOut = {
      ...revDetail,
      trace_id: 'trace-crit-1',
      provider_id: 'prov-crit',
      prompt_version_id: 'pv-crit-1',
      role: 'critic',
      action: 'hold',
      confidence: 0.78,
      veto: true,
      risk_multiplier: 0.5,
      is_truncated: false,
      parsed_decision: {
        veto: true,
        confidence: 0.78,
        risk_multiplier: 0.5,
        reason_code: 'CROWDED_FUNDING',
        thesis_falsifiers: ['Funding rate > +0.08%', 'OI divergence on 5m'],
      },
    };

    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());
    vi.spyOn(llmApi, 'listLogs').mockResolvedValue({ total: 2, items: [revDetail, critDetail] });
    vi.spyOn(llmApi, 'getLogDetail').mockImplementation(async (_botId, traceId) =>
      traceId === 'trace-crit-1' ? critDetail : revDetail,
    );

    render(
      <TestProviders initialEntries={['/llm/logs?trace_id=trace-rev-1']}>
        <Routes>
          <Route path="/llm/logs" element={<LlmLogsPage />} />
          <Route path="/llm/logs/:traceId" element={<LlmLogDetailPage />} />
        </Routes>
      </TestProviders>,
    );

    const detailPage = await screen.findByTestId('llm-log-detail-page');
    expect(detailPage).toBeInTheDocument();
    expect(await screen.findByTestId('decision-truncated-badge')).toBeInTheDocument();

    const councilComparison = await screen.findByTestId('council-votes-comparison');
    expect(within(councilComparison).getByTestId('council-reviewer-card')).toHaveTextContent(
      'Strong EMA trend continuation',
    );
    expect(within(councilComparison).getByTestId('council-critic-card')).toHaveTextContent(
      'CROWDED_FUNDING',
    );
    expect(within(councilComparison).getByTestId('council-critic-card')).toHaveTextContent(
      'Funding rate > +0.08%',
    );
  });

  it('renders 6-event lifecycle timeline in TradeDetailDrawer and degrades silently on 404 or legacy backend', async () => {
    const consoleErr = vi.spyOn(console, 'error').mockImplementation(() => {});
    setupBot('live', makeStatus());

    const attr: TradeAttributionOut = {
      trade_id: 99,
      runs: [],
      events: [
        {
          id: 1,
          trade_id: 99,
          order_id: 'ord-1',
          event_type: 'entry',
          trigger_source: 'llm_council',
          run_id: 'run-1',
          trace_id: 'trace-entry-1',
          quant_enter_tag: 'ema_breakout',
          exit_reason: '',
          ts_utc: '2026-12-16T00:00:00Z',
        },
        {
          id: 2,
          trade_id: 99,
          order_id: 'ord-2',
          event_type: 'pos_adjust',
          trigger_source: 'strategy_ta',
          run_id: null,
          trace_id: null,
          quant_enter_tag: 'dca_add',
          exit_reason: '',
          ts_utc: '2026-12-16T00:15:00Z',
        },
        {
          id: 3,
          trade_id: 99,
          order_id: 'ord-3',
          event_type: 'partial_exit',
          trigger_source: 'llm_single',
          run_id: 'run-2',
          trace_id: 'trace-part-1',
          quant_enter_tag: '',
          exit_reason: 'tp_partial',
          ts_utc: '2026-12-16T00:30:00Z',
        },
        {
          id: 4,
          trade_id: 99,
          order_id: 'ord-4',
          event_type: 'exit',
          trigger_source: 'human_approval',
          run_id: 'run-3',
          trace_id: 'trace-exit-1',
          quant_enter_tag: '',
          exit_reason: 'roi',
          ts_utc: '2026-12-16T00:45:00Z',
        },
        {
          id: 5,
          trade_id: 99,
          order_id: 'ord-5',
          event_type: 'stoploss',
          trigger_source: 'exchange_stoploss',
          run_id: null,
          trace_id: null,
          quant_enter_tag: '',
          exit_reason: 'stop_loss_on_exchange',
          ts_utc: '2026-12-16T01:00:00Z',
        },
        {
          id: 6,
          trade_id: 99,
          order_id: 'ord-6',
          event_type: 'force_exit',
          trigger_source: 'human_force',
          run_id: null,
          trace_id: null,
          quant_enter_tag: '',
          exit_reason: 'force_exit',
          ts_utc: '2026-12-16T01:10:00Z',
        },
      ],
    };

    vi.spyOn(freqtradeApi, 'tradeDetail').mockResolvedValue(SAMPLE_TRADE);
    vi.spyOn(freqtradeApi, 'tradeCustomData').mockResolvedValue([]);
    vi.spyOn(llmApi, 'getTradeAttribution').mockResolvedValue(attr);

    render(
      <TestProviders initialEntries={['/trade']}>
        <Routes>
          <Route
            path="/trade"
            element={
              <TradeDetailDrawer
                opened={true}
                onClose={() => {}}
                botId="bot-1"
                tradeId={99}
                initialTrade={SAMPLE_TRADE}
              />
            }
          />
          <Route path="/llm/logs" element={<LocationProbe />} />
        </Routes>
      </TestProviders>,
    );

    const timeline = await screen.findByTestId('trade-attribution-timeline');
    expect(within(timeline).getByTestId('attribution-event-entry-1')).toBeInTheDocument();
    expect(within(timeline).getByTestId('attribution-event-pos_adjust-2')).toBeInTheDocument();
    expect(within(timeline).getByTestId('attribution-event-partial_exit-3')).toBeInTheDocument();
    expect(within(timeline).getByTestId('attribution-event-exit-4')).toBeInTheDocument();
    expect(within(timeline).getByTestId('attribution-event-stoploss-5')).toBeInTheDocument();
    expect(within(timeline).getByTestId('attribution-event-force_exit-6')).toBeInTheDocument();

    // Non-LLM nodes carry explicit Non-LLM badge & source label
    expect(screen.getByTestId('attribution-nonllm-2')).toHaveTextContent('Non-LLM');
    expect(screen.getByTestId('attribution-source-2')).toHaveTextContent('Strategy TA');
    expect(screen.getByTestId('attribution-nonllm-5')).toHaveTextContent('Non-LLM');
    expect(screen.getByTestId('attribution-source-5')).toHaveTextContent('Exchange Stoploss');

    // LLM node navigates directly to /llm/logs?trace_id=...
    fireEvent.click(screen.getByTestId('attribution-trace-link-1'));
    expect(screen.getByTestId('location-probe')).toHaveTextContent('/llm/logs?trace_id=trace-entry-1');

    // 404 degradation: hides attribution timeline & marks councilUnsupported
    cleanup();
    setupBot('live', makeStatus());
    vi.spyOn(llmApi, 'getTradeAttribution').mockRejectedValue(
      new ApiError({ status: 404, detail: 'Not Found', url: '/llm/trades/99/attribution' }),
    );

    render(
      <TestProviders initialEntries={['/trade']}>
        <TradeDetailDrawer
          opened={true}
          onClose={() => {}}
          botId="bot-1"
          tradeId={99}
          initialTrade={SAMPLE_TRADE}
        />
      </TestProviders>,
    );

    await waitFor(() => {
      expect(useLlmStore.getState().byBot['bot-1'].councilUnsupported).toBe(true);
    });
    expect(screen.queryByTestId('trade-attribution-timeline')).toBeNull();

    // Legacy backend (missing agent_mode) hides council capsule in AppShellLayout cleanly
    cleanup();
    const legacyStatus = {
      ...makeStatus(),
      agent_mode: undefined as unknown as 'single',
    };
    setupBot('dry_run', legacyStatus);
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(legacyStatus);

    render(
      <TestProviders initialEntries={['/']}>
        <Routes>
          <Route element={<AppShellLayout />}>
            <Route path="/" element={<Alert>Legacy</Alert>} />
          </Route>
        </Routes>
      </TestProviders>,
    );

    expect(screen.queryByTestId('llm-status-popover')).toBeNull();
    expect(consoleErr).not.toHaveBeenCalled();
  });

  it('supports Prompt list -> create modal -> detail page -> 3-state delete/archive modal flow', async () => {
    setupBot('live', makeStatus());

    const promptBound: PromptVersionOut = {
      ...SAMPLE_PROMPTS[0],
      id: 'pv-bound',
      profile: 'bound_profile',
      version: 'v1',
      bound_roles: ['QwenBinancePerpsStrategy:reviewer'],
      audit_log_count: 5,
      eval_run_count: 1,
    };
    const promptRef: PromptVersionOut = {
      ...SAMPLE_PROMPTS[1],
      id: 'pv-ref',
      profile: 'ref_profile',
      version: 'v1',
      bound_roles: [],
      audit_log_count: 12,
      eval_run_count: 2,
    };
    const promptFree: PromptVersionOut = {
      ...SAMPLE_PROMPTS[1],
      id: 'pv-free',
      profile: 'free_profile',
      version: 'v2',
      bound_roles: [],
      audit_log_count: 0,
      eval_run_count: 0,
    };

    vi.spyOn(llmApi, 'listPrompts').mockResolvedValue({
      prompts: [promptBound, promptRef, promptFree],
    });
    vi.spyOn(llmApi, 'getPrompt').mockResolvedValue(promptRef);
    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: SAMPLE_PROVIDERS });
    vi.spyOn(llmApi, 'listTemplates').mockResolvedValue({ templates: SAMPLE_TEMPLATES });
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());
    vi.spyOn(llmApi, 'listBindings').mockResolvedValue({
      quant_strategy: 'QwenBinancePerpsStrategy',
      agent_mode: 'multi',
      binding_epoch: 1,
      heterogeneity_status: 'heterogeneous',
      bindings: [],
      cold_start_status: null,
    });
    const deletePromptSpy = vi.spyOn(llmApi, 'deletePrompt').mockResolvedValue({
      id: 'pv-ref',
      disposition: 'archived',
      audit_log_count: 12,
      eval_run_count: 2,
      detail: 'Archived',
    });

    render(
      <TestProviders initialEntries={['/llm/prompts']}>
        <Routes>
          <Route path="/llm/prompts" element={<LlmPromptsPage />} />
          <Route path="/llm/prompts/:promptId" element={<LlmPromptDetailPage />} />
        </Routes>
      </TestProviders>,
    );

    // List renders cleanly without permanent create form
    expect(await screen.findByTestId('prompt-row-pv-bound')).toBeInTheDocument();
    expect(screen.queryByTestId('prompt-form-profile')).toBeNull();

    // Open Create Modal -> advanced section collapsed by default
    fireEvent.click(screen.getByTestId('open-create-prompt-btn'));
    const advancedToggle = await screen.findByTestId('prompt-form-advanced-toggle');
    expect(advancedToggle).toHaveAttribute('aria-expanded', 'false');
    fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

    // Bound prompt delete modal blocks confirmation button
    fireEvent.click(screen.getByTestId('delete-prompt-pv-bound'));
    const blockedCancel = await screen.findByTestId('prompt-delete-modal-cancel');
    expect(screen.getByTestId('prompt-delete-modal')).toHaveTextContent(
      'QwenBinancePerpsStrategy:reviewer',
    );
    expect(screen.queryByTestId('prompt-delete-modal-confirm')).toBeNull();
    fireEvent.click(blockedCancel);

    // Referenced prompt delete modal shows archive mode & calls deletePrompt
    fireEvent.click(screen.getByTestId('delete-prompt-pv-ref'));
    const archiveConfirm = await screen.findByTestId('prompt-delete-modal-confirm');
    expect(archiveConfirm).toHaveTextContent('Confirm Archive');
    fireEvent.click(archiveConfirm);
    await waitFor(() => {
      expect(deletePromptSpy).toHaveBeenCalledWith('bot-1', 'pv-ref');
    });

    // Click row to navigate into dedicated Prompt Detail Page
    fireEvent.click(screen.getByTestId('prompt-row-pv-ref'));
    expect(await screen.findByTestId('llm-prompt-detail-page')).toBeInTheDocument();
    expect(screen.getByTestId('prompt-detail-tab-diff')).toBeInTheDocument();
    expect(screen.getByTestId('prompt-detail-tab-preview')).toBeInTheDocument();
  });

  it('supports Provider list -> detail page navigation and delete confirmation modal', async () => {
    setupBot('live', makeStatus());
    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: SAMPLE_PROVIDERS });
    vi.spyOn(llmApi, 'getProvider').mockResolvedValue(SAMPLE_PROVIDERS[1]);
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus());
    const deleteProviderSpy = vi
      .spyOn(llmApi, 'deleteProvider')
      .mockResolvedValue({ deleted: true, id: 'prov-crit' });

    render(
      <TestProviders initialEntries={['/llm/providers']}>
        <Routes>
          <Route path="/llm/providers" element={<LlmProvidersPage />} />
          <Route path="/llm/providers/:providerId" element={<LlmProviderDetailPage />} />
        </Routes>
      </TestProviders>,
    );

    const critRow = await screen.findByTestId('provider-row-prov-crit');
    fireEvent.click(critRow);

    expect(await screen.findByTestId('llm-provider-detail-page')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('detail-delete-provider-btn'));
    const confirmBtn = await screen.findByTestId('provider-delete-modal-confirm');
    fireEvent.click(confirmBtn);
    await waitFor(() => {
      expect(deleteProviderSpy).toHaveBeenCalledWith('bot-1', 'prov-crit');
    });
  });

  it('guards prompt deletion via loaded bindings fallback and isolates provider outage states across logs and sidebar', async () => {
    const openProvider: ProviderOut = {
      ...SAMPLE_PROVIDERS[0],
      id: 'prov-open',
      name: 'Colab Open Node',
      circuit_state: 'OPEN',
      consecutive_failures: 242,
      last_error_class: 'CONNECTION_ERROR',
      last_error_detail: 'All connection attempts failed',
    };
    const promptNoBackendBound: PromptVersionOut = {
      ...SAMPLE_PROMPTS[0],
      id: 'pv-lagging',
      profile: 'lagging_reviewer',
      version: '1.0.0',
      is_active: false,
      bound_roles: undefined,
    };

    setupBot('live', makeStatus({ circuit_state: 'OPEN' }));
    useLlmStore.getState().setProviders('bot-1', [openProvider]);

    vi.spyOn(llmApi, 'listPrompts').mockResolvedValue({ prompts: [promptNoBackendBound] });
    vi.spyOn(llmApi, 'listProviders').mockResolvedValue({ providers: [openProvider] });
    vi.spyOn(llmApi, 'listTemplates').mockResolvedValue({ templates: [] });
    vi.spyOn(llmApi, 'getStatus').mockResolvedValue(makeStatus({ circuit_state: 'OPEN' }));
    vi.spyOn(llmApi, 'listBindings').mockResolvedValue({
      quant_strategy: 'QwenBinancePerpsStrategy',
      agent_mode: 'multi',
      binding_epoch: 1,
      heterogeneity_status: 'heterogeneous',
      bindings: [
        {
          quant_strategy: 'QwenBinancePerpsStrategy',
          role: 'reviewer',
          prompt_version_id: 'pv-lagging',
          provider_id: 'prov-open',
          enabled: true,
          activation_key: 'act-key-demo',
          updated_at: '2026-12-17T00:00:00Z',
          certificate_status: 'passed',
          latest_certificate: null,
          cold_start_status: null,
        },
      ],
      cold_start_status: null,
    });
    vi.spyOn(llmApi, 'listLogs').mockResolvedValue({
      total: 1,
      items: [
        {
          trace_id: 'tr-outage-1',
          ts_utc: '2026-12-17T02:00:05Z',
          pair: 'BTC/USDT:USDT',
          timeframe: '5m',
          candle_ts: 1797500000,
          provider_id: 'prov-open',
          prompt_version_id: 'pv-lagging',
          prompt_hash: 'abc12345',
          action: 'hold',
          confidence: 0,
          risk_scale: 0,
          error_class: 'CONNECTION_ERROR',
          http_status: null,
          total_ms: 12,
          prompt_tokens: 0,
          completion_tokens: 0,
          was_entry_candidate: true,
          gate_outcome: 'degraded',
          linked_trade_id: null,
          run_id: 'run-outage-1',
          role: 'critic',
          execution_status: 'completed',
          veto: true,
          risk_multiplier: 0,
          is_truncated: false,
          quant_strategy: 'QwenBinancePerpsStrategy',
          human_decision: null,
        },
      ],
    });

    // 1. Prompt delete blocks even when backend omitted bound_roles (falls back to loaded bindings)
    render(
      <TestProviders initialEntries={['/llm/prompts']}>
        <Routes>
          <Route element={<AppShellLayout />}>
            <Route path="/llm/prompts" element={<LlmPromptsPage />} />
            <Route path="/llm/logs" element={<LlmLogsPage />} />
          </Route>
        </Routes>
      </TestProviders>,
    );

    expect(await screen.findByTestId('prompt-row-pv-lagging')).toBeInTheDocument();
    expect(screen.getByTestId('nav-badge-provider-health')).toHaveTextContent('Circuit Open');
    expect(screen.getByTestId('prompt-row-pv-lagging')).toHaveTextContent(
      'QwenBinancePerpsStrategy:reviewer',
    );
    fireEvent.click(screen.getByTestId('delete-prompt-pv-lagging'));
    await screen.findByTestId('prompt-delete-modal');
    expect(screen.queryByTestId('prompt-delete-modal-confirm')).toBeNull();
    fireEvent.click(screen.getByTestId('prompt-delete-modal-cancel'));

    // 2. Critic CONNECTION_ERROR row renders Degraded Fallback instead of red VETO
    cleanup();
    render(
      <TestProviders initialEntries={['/llm/logs']}>
        <LlmLogsPage />
      </TestProviders>,
    );
    const degradedBadge = await screen.findByTestId('log-degraded-fallback-tr-outage-1');
    expect(degradedBadge).toHaveTextContent('Degraded Fallback');
    expect(screen.queryByText('VETO')).toBeNull();
  });
});
