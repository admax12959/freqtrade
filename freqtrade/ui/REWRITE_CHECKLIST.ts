// Persisted machine-checkable rewrite tracker (TypeScript module, zero .json in src/).
// Validated in Wave 3 by `src/__tests__/checklist.test.ts` so zero pages, endpoints,
// WS topics, or principles can drift across context windows.

export type ChecklistStatus = 'pending' | 'wave1_ready' | 'done' | 'verified';

export interface ChecklistPageItem {
  id: string;
  route: string;
  owner: 'sonnet-trading' | 'sonnet-backtest' | 'sonnet-llm' | 'sonnet-ops' | 'arch-opus';
  entrypoint: string;
  localeNamespace: 'common' | 'trading' | 'backtest' | 'llm' | 'ops';
  status: ChecklistStatus;
}

export interface ChecklistPrincipleItem {
  id: number;
  name: string;
  module: string;
  status: ChecklistStatus;
}

export const REWRITE_CHECKLIST = {
  stackLock: {
    forbiddenPackages: [
      '@tanstack/react-query',
      '@tanstack/react-table',
      'antd',
      '@ant-design/icons',
    ],
    zeroCssInSrc: true,
    zeroJsonInSrc: true,
    zeroCustomTokens: true,
  },
  pages: [
    {
      id: 'shell-auth',
      route: '/login',
      owner: 'arch-opus',
      entrypoint: 'src/components/shell/AppShellLayout.tsx',
      localeNamespace: 'common',
      status: 'done',
    },
    {
      id: 'page-1-dashboard',
      route: '/',
      owner: 'sonnet-trading',
      entrypoint: 'src/pages/dashboard/index.tsx',
      localeNamespace: 'trading',
      status: 'wave1_ready',
    },
    {
      id: 'page-2-trade',
      route: '/trade',
      owner: 'sonnet-trading',
      entrypoint: 'src/pages/trade/index.tsx',
      localeNamespace: 'trading',
      status: 'wave1_ready',
    },
    {
      id: 'page-3-charts',
      route: '/charts',
      owner: 'sonnet-trading',
      entrypoint: 'src/pages/charts/index.tsx',
      localeNamespace: 'trading',
      status: 'wave1_ready',
    },
    {
      id: 'page-4-backtest',
      route: '/backtest',
      owner: 'sonnet-backtest',
      entrypoint: 'src/pages/backtest/index.tsx',
      localeNamespace: 'backtest',
      status: 'wave1_ready',
    },
    {
      id: 'page-5-llm-providers',
      route: '/llm/providers',
      owner: 'sonnet-llm',
      entrypoint: 'src/pages/llm/index.tsx',
      localeNamespace: 'llm',
      status: 'wave1_ready',
    },
    {
      id: 'page-6-llm-prompts',
      route: '/llm/prompts',
      owner: 'sonnet-llm',
      entrypoint: 'src/pages/llm/index.tsx',
      localeNamespace: 'llm',
      status: 'wave1_ready',
    },
    {
      id: 'page-7-llm-logs',
      route: '/llm/logs',
      owner: 'sonnet-llm',
      entrypoint: 'src/pages/llm/index.tsx',
      localeNamespace: 'llm',
      status: 'wave1_ready',
    },
    {
      id: 'page-8-llm-eval',
      route: '/llm/eval',
      owner: 'sonnet-llm',
      entrypoint: 'src/pages/llm/index.tsx',
      localeNamespace: 'llm',
      status: 'wave1_ready',
    },
    {
      id: 'page-9-logs',
      route: '/logs',
      owner: 'sonnet-ops',
      entrypoint: 'src/pages/logs/index.tsx',
      localeNamespace: 'ops',
      status: 'wave1_ready',
    },
    {
      id: 'page-9-notifications',
      route: '/notifications',
      owner: 'sonnet-ops',
      entrypoint: 'src/pages/notifications/index.tsx',
      localeNamespace: 'ops',
      status: 'done',
    },
    {
      id: 'page-9-settings',
      route: '/settings',
      owner: 'sonnet-ops',
      entrypoint: 'src/pages/settings/index.tsx',
      localeNamespace: 'ops',
      status: 'wave1_ready',
    },
  ] as readonly ChecklistPageItem[],
  principles12: [
    { id: 1, name: 'coyote time', module: 'src/core/timing/useCoyoteGrace.ts', status: 'done' },
    { id: 2, name: 'hitstop', module: 'src/core/timing/useHitstop.ts', status: 'done' },
    { id: 3, name: 'impact frame', module: 'src/core/timing/useImpactFrame.ts', status: 'done' },
    { id: 4, name: 'perceived latency', module: 'src/core/timing/useDelayedBusy.ts', status: 'done' },
    { id: 5, name: 'optimistic UI', module: 'src/core/api/optimistic.ts', status: 'done' },
    {
      id: 6,
      name: 'graceful degradation',
      module: 'src/core/capability/BotCapabilityGuard.tsx',
      status: 'done',
    },
    {
      id: 7,
      name: 'progressive disclosure',
      module: 'src/components/charts/PlotConfiguratorDrawer.tsx',
      status: 'wave1_ready',
    },
    {
      id: 8,
      name: 'information scent',
      module: 'src/components/shell/AppShellLayout.tsx',
      status: 'done',
    },
    { id: 9, name: 'liveness', module: 'src/core/ws/BotWsManager.ts', status: 'done' },
    {
      id: 10,
      name: 'deadlock freedom',
      module: 'src/core/api/authCoordinator.ts',
      status: 'done',
    },
    {
      id: 11,
      name: 'linearizability',
      module: 'src/core/state/epochResource.ts',
      status: 'done',
    },
    { id: 12, name: 'vacuously true', module: 'src/core/state/selectors.ts', status: 'done' },
  ] as readonly ChecklistPrincipleItem[],
  wsTopics: [
    'status',
    'warning',
    'exception',
    'startup',
    'entry',
    'entry_fill',
    'entry_cancel',
    'exit',
    'exit_fill',
    'exit_cancel',
    'protection_trigger',
    'protection_trigger_global',
    'liquidation_warning',
    'strategy_msg',
    'whitelist',
    'analyzed_df',
    'new_candle',
  ] as const,
  legacyPathsMustNotExist: [
    'freqtrade/llm/ui',
    'freqtrade/rpc/api_server/llm_ui.py',
    'freqtrade/rpc/api_server/ui',
    'tests/llm/test_llm_ui_assets.py',
  ] as const,
} as const;
