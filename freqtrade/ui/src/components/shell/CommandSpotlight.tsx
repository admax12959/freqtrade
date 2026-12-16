import { useMemo } from 'react';
import { useMantineColorScheme } from '@mantine/core';
import { Spotlight, type SpotlightActionGroupData } from '@mantine/spotlight';
import {
  IconActivity,
  IconAdjustments,
  IconBell,
  IconBrain,
  IconChartCandle,
  IconChartLine,
  IconDashboard,
  IconFileText,
  IconFlask,
  IconLanguage,
  IconMoonStars,
  IconPlus,
  IconRefresh,
  IconSearch,
  IconServer,
  IconSettings,
  IconTerminal2,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { changeAppLocale } from '@/i18n';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';
import { useUiStore } from '@/store/uiStore';

export function CommandSpotlight() {
  const { t } = useTranslation('common');
  const navigate = useNavigate();
  const { toggleColorScheme } = useMantineColorScheme();
  const locale = useUiStore((s) => s.locale);
  const setLocale = useUiStore((s) => s.setLocale);

  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (s.activeBotId ? s.runtimeByBot[s.activeBotId] : undefined));
  const selectBot = useBotStore((s) => s.selectBot);
  const bootstrapBot = useBotStore((s) => s.bootstrapBot);
  const llmStatus = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId]?.status : null));

  const actions = useMemo<SpotlightActionGroupData[]>(() => {
    const openCount = runtime?.openTrades.length ?? 0;
    const runningJobs = runtime?.activeBgJobs.filter((j) => j.running).length ?? 0;
    const circuitLabel = llmStatus?.circuit_state ?? '';

    return [
      {
        group: t('spotlight.groupNav'),
        actions: [
          {
            id: 'nav-dashboard',
            label: t('nav.dashboard'),
            description: '/',
            leftSection: <IconDashboard size={18} />,
            onClick: () => navigate('/'),
          },
          {
            id: 'nav-trade',
            label: t('nav.trade'),
            description: openCount > 0 ? `/trade · ${openCount}` : '/trade',
            leftSection: <IconActivity size={18} />,
            onClick: () => navigate('/trade'),
          },
          {
            id: 'nav-charts',
            label: t('nav.charts'),
            description: '/charts',
            leftSection: <IconChartCandle size={18} />,
            onClick: () => navigate('/charts'),
          },
          {
            id: 'nav-backtest',
            label: t('nav.backtest'),
            description: runningJobs > 0 ? `/backtest · ${runningJobs}` : '/backtest',
            leftSection: <IconFlask size={18} />,
            onClick: () => navigate('/backtest'),
          },
          {
            id: 'nav-llm-providers',
            label: t('nav.llmProviders'),
            description: '/llm/providers',
            leftSection: <IconServer size={18} />,
            onClick: () => navigate('/llm/providers'),
          },
          {
            id: 'nav-llm-prompts',
            label: t('nav.llmPrompts'),
            description: '/llm/prompts',
            leftSection: <IconFileText size={18} />,
            onClick: () => navigate('/llm/prompts'),
          },
          {
            id: 'nav-llm-logs',
            label: t('nav.llmLogs'),
            description: circuitLabel ? `/llm/logs · ${circuitLabel}` : '/llm/logs',
            leftSection: <IconBrain size={18} />,
            onClick: () => navigate('/llm/logs'),
          },
          {
            id: 'nav-llm-eval',
            label: t('nav.llmEval'),
            description: '/llm/eval',
            leftSection: <IconChartLine size={18} />,
            onClick: () => navigate('/llm/eval'),
          },
          {
            id: 'nav-logs',
            label: t('nav.logs'),
            description: '/logs',
            leftSection: <IconTerminal2 size={18} />,
            onClick: () => navigate('/logs'),
          },
          {
            id: 'nav-notifications',
            label: t('nav.notifications'),
            description: '/notifications',
            leftSection: <IconBell size={18} />,
            onClick: () => navigate('/notifications'),
          },
          {
            id: 'nav-settings',
            label: t('nav.settings'),
            description: '/settings',
            leftSection: <IconSettings size={18} />,
            onClick: () => navigate('/settings'),
          },
        ],
      },
      {
        group: t('spotlight.groupBots'),
        actions: [
          ...bots.map((bot) => ({
            id: `bot-${bot.id}`,
            label: bot.name,
            description: bot.baseUrl || window.location.origin,
            leftSection: <IconAdjustments size={18} />,
            onClick: () => selectBot(bot.id),
          })),
          {
            id: 'bot-add',
            label: t('app.addBot'),
            description: '/login',
            leftSection: <IconPlus size={18} />,
            onClick: () => navigate('/login?add=1'),
          },
        ],
      },
      {
        group: t('spotlight.groupActions'),
        actions: [
          {
            id: 'action-refresh',
            label: t('app.refresh'),
            leftSection: <IconRefresh size={18} />,
            onClick: () => {
              if (activeBotId) {
                void bootstrapBot(activeBotId);
              }
            },
          },
          {
            id: 'action-theme',
            label: t('app.toggleTheme'),
            leftSection: <IconMoonStars size={18} />,
            onClick: () => toggleColorScheme(),
          },
          {
            id: 'action-locale',
            label: t('app.toggleLocale'),
            leftSection: <IconLanguage size={18} />,
            onClick: () => {
              const next = locale === 'zh-CN' ? 'en' : 'zh-CN';
              setLocale(next);
              changeAppLocale(next);
            },
          },
        ],
      },
    ];
  }, [
    activeBotId,
    bootstrapBot,
    bots,
    llmStatus?.circuit_state,
    locale,
    navigate,
    runtime?.activeBgJobs,
    runtime?.openTrades.length,
    selectBot,
    setLocale,
    t,
    toggleColorScheme,
  ]);

  return (
    <Spotlight
      actions={actions}
      nothingFound={t('spotlight.nothingFound')}
      highlightQuery
      shortcut={['mod + K', '/']}
      searchProps={{
        leftSection: <IconSearch size={18} />,
        placeholder: t('spotlight.placeholder'),
      }}
    />
  );
}
