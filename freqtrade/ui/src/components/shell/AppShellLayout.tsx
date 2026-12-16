import { useEffect } from 'react';
import {
  ActionIcon,
  Alert,
  AppShell,
  Badge,
  Burger,
  Button,
  Divider,
  Group,
  Indicator,
  NavLink,
  ScrollArea,
  SegmentedControl,
  Stack,
  Text,
  Tooltip,
  useComputedColorScheme,
  useMantineColorScheme,
} from '@mantine/core';
import { useDisclosure } from '@mantine/hooks';
import { spotlight } from '@mantine/spotlight';
import {
  IconActivity,
  IconBell,
  IconBrain,
  IconChartCandle,
  IconChartLine,
  IconDashboard,
  IconFileText,
  IconFlask,
  IconLogout,
  IconMoon,
  IconSearch,
  IconServer,
  IconSettings,
  IconSun,
  IconTerminal2,
  IconWifiOff,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import type { BotWsStatus } from '@/core/api/types';
import { PageErrorBoundary } from '@/core/capability/BotCapabilityGuard';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { changeAppLocale } from '@/i18n';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';
import { useUiStore } from '@/store/uiStore';
import { BotSwitcher } from './BotSwitcher';

function wsBadgeColor(status: BotWsStatus): string {
  switch (status) {
    case 'connected':
      return 'green';
    case 'connecting':
    case 'reconnecting':
      return 'yellow';
    case 'degraded_rest':
      return 'orange';
    case 'disabled':
      return 'blue';
    default:
      return 'red';
  }
}

export function AppShellLayout() {
  const { t } = useTranslation('common');
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileOpened, { toggle: toggleMobile, close: closeMobile }] = useDisclosure();
  const { setColorScheme } = useMantineColorScheme();
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: true });

  const locale = useUiStore((s) => s.locale);
  const setLocale = useUiStore((s) => s.setLocale);

  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (s.activeBotId ? s.runtimeByBot[s.activeBotId] : undefined));
  const bootstrapBot = useBotStore((s) => s.bootstrapBot);
  const logoutBot = useBotStore((s) => s.logoutBot);

  const llmStatus = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId]?.status : null));
  const fetchLlmStatus = useLlmStore((s) => s.fetchStatus);

  useEffect(() => {
    if (!activeBotId) {
      return;
    }
    void bootstrapBot(activeBotId);
    void fetchLlmStatus(activeBotId);
  }, [activeBotId, bootstrapBot, fetchLlmStatus]);

  const wsStatus: BotWsStatus = runtime?.wsStatus ?? 'disconnected';
  const runMode = runtime?.runMode ?? 'unknown';
  const isTradingMode = runMode === 'live' || runMode === 'dry_run';
  // Principle #1 (Coyote Time): 1500ms grace before showing soft WS disconnect banner
  const showWsDegradedBanner = useCoyoteBoolean(
    isTradingMode && (wsStatus === 'reconnecting' || wsStatus === 'degraded_rest' || wsStatus === 'disconnected'),
    1500,
  );

  // Principle #8 (Information Scent): live counts & health badges on nav items
  const openTradesCount = runtime?.openTrades.length ?? 0;
  const runningJobsCount = runtime?.activeBgJobs.filter((j) => j.running).length ?? 0;
  const llmCircuitOpen = llmStatus?.circuit_state === 'OPEN';
  const llmCircuitHalf = llmStatus?.circuit_state === 'HALF_OPEN';

  const handleNav = (path: string) => {
    navigate(path);
    closeMobile();
  };

  const handleLogout = () => {
    if (activeBotId) {
      logoutBot(activeBotId);
    }
    navigate('/login', { replace: true });
  };

  return (
    <AppShell
      header={{ height: 56 }}
      navbar={{ width: 248, breakpoint: 'sm', collapsed: { mobile: !mobileOpened } }}
      padding="md"
    >
      <AppShell.Header>
        <Group h="100%" px="md" justify="space-between" wrap="nowrap" gap="xs">
          <Group gap="xs" wrap="nowrap" miw={0}>
            <Burger opened={mobileOpened} onClick={toggleMobile} hiddenFrom="sm" size="sm" />
            <Text fw={700} size="md" truncate>
              {t('app.brand')}
            </Text>
            <BotSwitcher />
            <Badge size="sm" variant="light" color={runMode === 'live' ? 'red' : 'blue'}>
              {t(`runmode.${runMode}`)}
            </Badge>
            <Indicator
              color={wsBadgeColor(wsStatus)}
              processing={wsStatus === 'connecting' || wsStatus === 'reconnecting'}
              size={8}
              offset={-2}
            >
              <Badge size="sm" variant="outline" color={wsBadgeColor(wsStatus)}>
                {t(`ws.${wsStatus}`)}
              </Badge>
            </Indicator>
          </Group>

          <Group gap="xs" wrap="nowrap">
            <Button
              size="xs"
              variant="default"
              visibleFrom="md"
              leftSection={<IconSearch size={14} />}
              onClick={() => spotlight.open()}
            >
              {t('app.searchShortcut')}
            </Button>
            <ActionIcon
              variant="default"
              hiddenFrom="md"
              aria-label={t('app.searchShortcut')}
              onClick={() => spotlight.open()}
            >
              <IconSearch size={16} />
            </ActionIcon>

            <SegmentedControl
              size="xs"
              aria-label={t('app.toggleLocale')}
              value={locale}
              onChange={(v) => {
                const next = v === 'en' ? 'en' : 'zh-CN';
                setLocale(next);
                changeAppLocale(next);
              }}
              data={[
                { label: '中', value: 'zh-CN' },
                { label: 'EN', value: 'en' },
              ]}
            />

            <Tooltip label={t('app.toggleTheme')}>
              <ActionIcon
                variant="default"
                aria-label={t('app.toggleTheme')}
                onClick={() => setColorScheme(colorScheme === 'dark' ? 'light' : 'dark')}
              >
                {colorScheme === 'dark' ? <IconSun size={16} /> : <IconMoon size={16} />}
              </ActionIcon>
            </Tooltip>

            <Tooltip label={t('app.logout')}>
              <ActionIcon
                variant="subtle"
                color="red"
                aria-label={t('app.logout')}
                onClick={handleLogout}
              >
                <IconLogout size={16} />
              </ActionIcon>
            </Tooltip>
          </Group>
        </Group>
      </AppShell.Header>

      <AppShell.Navbar p="xs">
        <AppShell.Section grow component={ScrollArea}>
          <Stack gap={4} miw={0}>
            <Text size="xs" fw={600} c="dimmed" px="xs" py={4}>
              {t('nav.sectionCore')}
            </Text>
            <NavLink
              label={t('nav.dashboard')}
              leftSection={<IconDashboard size={16} />}
              active={location.pathname === '/'}
              onClick={() => handleNav('/')}
            />
            <NavLink
              label={t('nav.trade')}
              leftSection={<IconActivity size={16} />}
              active={location.pathname === '/trade'}
              rightSection={
                openTradesCount > 0 ? (
                  <Badge size="xs" variant="filled" color="teal" data-testid="nav-badge-open-trades">
                    {openTradesCount}
                  </Badge>
                ) : null
              }
              onClick={() => handleNav('/trade')}
            />
            <NavLink
              label={t('nav.charts')}
              leftSection={<IconChartCandle size={16} />}
              active={location.pathname === '/charts'}
              onClick={() => handleNav('/charts')}
            />
            <NavLink
              label={t('nav.backtest')}
              leftSection={<IconFlask size={16} />}
              active={location.pathname === '/backtest'}
              rightSection={
                runningJobsCount > 0 ? (
                  <Badge size="xs" variant="filled" color="blue" data-testid="nav-badge-bg-jobs">
                    {runningJobsCount}
                  </Badge>
                ) : null
              }
              onClick={() => handleNav('/backtest')}
            />

            <Divider my="xs" />

            <Text size="xs" fw={600} c="dimmed" px="xs" py={4}>
              {t('nav.sectionLlm')}
            </Text>
            <NavLink
              label={t('nav.llmProviders')}
              leftSection={<IconServer size={16} />}
              active={location.pathname === '/llm/providers'}
              onClick={() => handleNav('/llm/providers')}
            />
            <NavLink
              label={t('nav.llmPrompts')}
              leftSection={<IconFileText size={16} />}
              active={location.pathname === '/llm/prompts'}
              onClick={() => handleNav('/llm/prompts')}
            />
            <NavLink
              label={t('nav.llmLogs')}
              leftSection={<IconBrain size={16} />}
              active={location.pathname === '/llm/logs'}
              rightSection={
                llmCircuitOpen ? (
                  <Badge size="xs" variant="filled" color="red" data-testid="nav-badge-llm-circuit">
                    OPEN
                  </Badge>
                ) : llmCircuitHalf ? (
                  <Badge size="xs" variant="light" color="yellow" data-testid="nav-badge-llm-circuit">
                    HALF
                  </Badge>
                ) : null
              }
              onClick={() => handleNav('/llm/logs')}
            />
            <NavLink
              label={t('nav.llmEval')}
              leftSection={<IconChartLine size={16} />}
              active={location.pathname === '/llm/eval'}
              onClick={() => handleNav('/llm/eval')}
            />

            <Divider my="xs" />

            <Text size="xs" fw={600} c="dimmed" px="xs" py={4}>
              {t('nav.sectionSystem')}
            </Text>
            <NavLink
              label={t('nav.logs')}
              leftSection={<IconTerminal2 size={16} />}
              active={location.pathname === '/logs'}
              onClick={() => handleNav('/logs')}
            />
            <NavLink
              label={t('nav.notifications')}
              leftSection={<IconBell size={16} />}
              active={location.pathname === '/notifications'}
              onClick={() => handleNav('/notifications')}
            />
            <NavLink
              label={t('nav.settings')}
              leftSection={<IconSettings size={16} />}
              active={location.pathname === '/settings'}
              rightSection={
                bots.length > 0 ? (
                  <Badge size="xs" variant="light" color="gray">
                    {bots.length}
                  </Badge>
                ) : null
              }
              onClick={() => handleNav('/settings')}
            />
          </Stack>
        </AppShell.Section>

        <AppShell.Section pt="xs">
          <Divider mb="xs" />
          <Group justify="space-between" px="xs">
            <Text size="xs" c="dimmed" truncate>
              {runtime?.showConfig?.strategy ?? runtime?.showConfig?.bot_name ?? t('app.subtitle')}
            </Text>
            {runtime?.version ? (
              <Text size="xs" c="dimmed" ff="monospace">
                v{runtime.version}
              </Text>
            ) : null}
          </Group>
        </AppShell.Section>
      </AppShell.Navbar>

      <AppShell.Main miw={0}>
        <Stack gap="md" miw={0}>
          {showWsDegradedBanner ? (
            <Alert
              color="orange"
              variant="light"
              icon={<IconWifiOff size={16} />}
              data-testid="ws-degraded-banner"
            >
              <Text size="sm">{t('ws.bannerDisconnected')}</Text>
            </Alert>
          ) : null}
          <PageErrorBoundary key={location.pathname}>
            <Outlet />
          </PageErrorBoundary>
        </Stack>
      </AppShell.Main>
    </AppShell>
  );
}
