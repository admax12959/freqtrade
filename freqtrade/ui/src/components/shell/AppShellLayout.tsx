import { useEffect, useState } from 'react';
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
  Modal,
  NavLink,
  Popover,
  ScrollArea,
  SegmentedControl,
  Stack,
  Text,
  Textarea,
  Tooltip,
  useComputedColorScheme,
  useMantineColorScheme,
} from '@mantine/core';
import { useDisclosure } from '@mantine/hooks';
import { notifications } from '@mantine/notifications';
import { spotlight } from '@mantine/spotlight';
import {
  IconActivity,
  IconAlertOctagon,
  IconBell,
  IconBrain,
  IconChartCandle,
  IconChartLine,
  IconChevronRight,
  IconDashboard,
  IconFileText,
  IconFlask,
  IconLogout,
  IconMoon,
  IconSearch,
  IconServer,
  IconSettings,
  IconSun,
  IconTargetArrow,
  IconTerminal2,
  IconWifiOff,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { Outlet, useLocation, useNavigate } from 'react-router-dom';
import {
  invariantBadgeColor,
  resolvePreflightInvariants,
} from '@/components/llm/LlmPreflightHeader';
import { ApiError } from '@/core/api/client';
import type {
  AgentMode,
  BotRunMode,
  BotWsStatus,
  LLMStatusOut,
  PreflightInvariantOut,
  StructuredApiErrorPayload,
} from '@/core/api/types';
import {
  isCapabilitySatisfied,
  PageErrorBoundary,
} from '@/core/capability/BotCapabilityGuard';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { useHitstop } from '@/core/timing/useHitstop';
import { changeAppLocale } from '@/i18n';
import { useBotStore } from '@/store/botStore';
import { hasCouncilCapability, useLlmStore } from '@/store/llmStore';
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

function extractStructuredErrorCode(err: unknown): string | null {
  if (!(err instanceof ApiError)) {
    return null;
  }
  const payload = err.payload as StructuredApiErrorPayload | undefined;
  return typeof payload?.code === 'string' && payload.code ? payload.code : null;
}

interface CapsulePresentation {
  label: string;
  color: string;
  variant: 'filled' | 'light';
}

function resolveStatusCapsule(
  status: LLMStatusOut,
  invariants: PreflightInvariantOut[],
  runMode: BotRunMode,
  t: (key: string, opts?: Record<string, unknown>) => string,
): CapsulePresentation {
  const modeLabel =
    status.agent_mode === 'multi' ? t('llm:shell.modeMulti') : t('llm:shell.modeSingle');

  if (status.halt_state?.is_halted) {
    return {
      label: t('llm:shell.capsuleHalt', { mode: modeLabel }),
      color: 'red',
      variant: 'filled',
    };
  }
  if (status.circuit_state === 'OPEN') {
    return {
      label: t('llm:shell.capsuleOpen', { mode: modeLabel }),
      color: 'red',
      variant: 'filled',
    };
  }
  if (status.circuit_state === 'HALF_OPEN') {
    return {
      label: t('llm:shell.capsuleHalf', { mode: modeLabel }),
      color: 'yellow',
      variant: 'light',
    };
  }
  if (invariants.some((inv) => inv.status === 'error')) {
    return {
      label: t('llm:shell.capsuleErr', { mode: modeLabel }),
      color: 'red',
      variant: 'light',
    };
  }
  if (invariants.some((inv) => inv.status === 'warn')) {
    return {
      label: t('llm:shell.capsuleWarn', { mode: modeLabel }),
      color: 'yellow',
      variant: 'light',
    };
  }
  if (status.agent_mode === 'single' && runMode === 'live') {
    return {
      label: t('llm:shell.capsuleSingleLive'),
      color: 'orange',
      variant: 'light',
    };
  }
  if (status.agent_mode === 'multi') {
    return {
      label: t('llm:shell.capsuleMultiOk'),
      color: 'green',
      variant: 'light',
    };
  }
  return {
    label: t('llm:shell.capsuleSingleOk'),
    color: 'teal',
    variant: 'light',
  };
}

export function AppShellLayout() {
  const { t } = useTranslation(['common', 'llm']);
  const location = useLocation();
  const navigate = useNavigate();
  const [mobileOpened, { toggle: toggleMobile, close: closeMobile }] = useDisclosure();
  const [capsuleOpened, setCapsuleOpened] = useState(false);
  const [switchingMode, setSwitchingMode] = useState(false);
  const [resumeReason, setResumeReason] = useState('');
  const [resuming, setResuming] = useState(false);
  const [resumeError, setResumeError] = useState<string | null>(null);

  const { setColorScheme } = useMantineColorScheme();
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: true });

  const locale = useUiStore((s) => s.locale);
  const setLocale = useUiStore((s) => s.setLocale);

  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (s.activeBotId ? s.runtimeByBot[s.activeBotId] : undefined));
  const bootstrapBot = useBotStore((s) => s.bootstrapBot);
  const logoutBot = useBotStore((s) => s.logoutBot);

  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const llmStatus = botLlm?.status ?? null;
  const councilUnsupported = botLlm?.councilUnsupported ?? false;
  const fetchLlmStatus = useLlmStore((s) => s.fetchStatus);
  const updateAgentMode = useLlmStore((s) => s.updateAgentMode);
  const resumeHalt = useLlmStore((s) => s.resumeHalt);
  const haltResumeModalOpen = useLlmStore((s) => s.haltResumeModalOpen);
  const setHaltResumeModalOpen = useLlmStore((s) => s.setHaltResumeModalOpen);

  const modeHitstop = useHitstop({ durationMs: 400 });

  const { cancel: cancelModeHitstop } = modeHitstop;

  useEffect(() => {
    cancelModeHitstop();
    setCapsuleOpened(false);
    setResumeReason('');
    setResumeError(null);
    if (!activeBotId) {
      return;
    }
    void bootstrapBot(activeBotId);
    void fetchLlmStatus(activeBotId);
  }, [activeBotId, bootstrapBot, cancelModeHitstop, fetchLlmStatus]);

  const wsStatus: BotWsStatus = runtime?.wsStatus ?? 'disconnected';
  const runMode = runtime?.runMode ?? 'unknown';
  const isTradingMode = isCapabilitySatisfied('trading', runMode);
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
  const providersList = botLlm?.providers ?? [];
  const anyProviderOpen =
    providersList.some((p) => p.circuit_state === 'OPEN') || llmCircuitOpen;
  const anyProviderHalf =
    !anyProviderOpen &&
    (providersList.some((p) => p.circuit_state === 'HALF_OPEN') || llmCircuitHalf);

  // Principle #6 (Graceful Degradation): silently hide new council capsule on legacy backends
  const councilSupported = Boolean(
    activeBotId && hasCouncilCapability(llmStatus) && !councilUnsupported,
  );
  const invariants = councilSupported && llmStatus ? resolvePreflightInvariants(llmStatus) : [];
  const capsule =
    councilSupported && llmStatus ? resolveStatusCapsule(llmStatus, invariants, runMode, t) : null;

  const haltState = councilSupported ? llmStatus?.halt_state ?? null : null;
  const isHalted = Boolean(haltState?.is_halted);
  const baselineCapital = haltState?.current_baseline_capital ?? null;
  const snapshotDegraded = Boolean(haltState?.snapshot_is_degraded);
  const runtimeAttached = Boolean(llmStatus?.runtime_attached);

  const resolveErrorText = (err: unknown, fallback: string): string => {
    const code = extractStructuredErrorCode(err);
    if (code) {
      const key = `llm:errors.${code}`;
      const translated = t(key, { defaultValue: '' });
      if (translated) {
        return translated;
      }
    }
    if (err instanceof ApiError && err.detail) {
      return err.detail;
    }
    if (err instanceof Error && err.message) {
      return err.message;
    }
    return fallback;
  };

  const commitModeSwitch = async (nextMode: AgentMode) => {
    if (!activeBotId) {
      return;
    }
    setSwitchingMode(true);
    try {
      await updateAgentMode(activeBotId, nextMode);
      notifications.show({
        color: 'green',
        message: t('llm:shell.modeSwitchSuccess', {
          mode: nextMode === 'multi' ? t('llm:shell.modeMulti') : t('llm:shell.modeSingle'),
        }),
      });
    } catch (err) {
      if (err instanceof ApiError && err.status === 404) {
        setCapsuleOpened(false);
        return;
      }
      notifications.show({
        color: 'red',
        title: t('llm:shell.modeSwitchFailed'),
        message: resolveErrorText(err, t('llm:common.unknownError')),
      });
    } finally {
      setSwitchingMode(false);
    }
  };

  const handleModeChange = (value: string) => {
    const nextMode: AgentMode = value === 'multi' ? 'multi' : 'single';
    if (!llmStatus || nextMode === llmStatus.agent_mode) {
      if (modeHitstop.isArmed) {
        modeHitstop.cancel();
      }
      return;
    }
    if (nextMode === 'single' && runMode === 'live') {
      modeHitstop.trigger(() => commitModeSwitch('single'));
      return;
    }
    if (modeHitstop.isArmed) {
      modeHitstop.cancel();
    }
    void commitModeSwitch(nextMode);
  };

  const handleOpenHaltResume = () => {
    setResumeError(null);
    setResumeReason('');
    setHaltResumeModalOpen(true);
  };

  const handleSubmitResume = async () => {
    if (
      !activeBotId ||
      !runtimeAttached ||
      snapshotDegraded ||
      baselineCapital === null ||
      baselineCapital <= 0
    ) {
      return;
    }
    const trimmed = resumeReason.trim();
    if (!trimmed) {
      return;
    }
    setResuming(true);
    setResumeError(null);
    try {
      await resumeHalt(activeBotId, {
        audit_reason: trimmed,
        confirmed_capital: baselineCapital,
      });
      setHaltResumeModalOpen(false);
      setResumeReason('');
      notifications.show({
        color: 'green',
        message: t('llm:shell.haltResumeSuccess'),
      });
    } catch (err) {
      const code = extractStructuredErrorCode(err);
      if (code === 'CAPITAL_STALE') {
        void fetchLlmStatus(activeBotId);
      }
      setResumeError(resolveErrorText(err, t('llm:shell.haltResumeFailed')));
    } finally {
      setResuming(false);
    }
  };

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

  const haltCodeLabel = haltState?.halt_code
    ? t(`llm:haltCodes.${haltState.halt_code}`, { defaultValue: haltState.halt_code })
    : '';

  const canSubmitResume =
    !resuming &&
    runtimeAttached &&
    !snapshotDegraded &&
    baselineCapital !== null &&
    baselineCapital > 0 &&
    resumeReason.trim().length > 0;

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
            {councilSupported && llmStatus && capsule ? (
              <Popover
                opened={capsuleOpened}
                onChange={(opened) => {
                  if (!opened && modeHitstop.isArmed) {
                    modeHitstop.cancel();
                  }
                  setCapsuleOpened(opened);
                }}
                closeOnEscape={!modeHitstop.isArmed}
                position="bottom-end"
                withArrow
                shadow="md"
                width={280}
              >
                <Popover.Target>
                  <Button
                    size="compact-xs"
                    radius="xl"
                    variant={capsule.variant}
                    color={capsule.color}
                    onClick={() => setCapsuleOpened((o) => !o)}
                    data-testid="nav-badge-llm-circuit"
                  >
                    {capsule.label}
                  </Button>
                </Popover.Target>
                <Popover.Dropdown data-testid="llm-status-popover">
                  <Stack gap="xs">
                    <Group justify="space-between" wrap="nowrap">
                      <Text size="xs" fw={700}>
                        {t('llm:shell.popoverTitle')}
                      </Text>
                      <Badge size="xs" variant="outline" ff="monospace">
                        {t('llm:shell.epochLabel', { epoch: llmStatus.binding_epoch })}
                      </Badge>
                    </Group>

                    <SegmentedControl
                      fullWidth
                      size="xs"
                      aria-label={t('llm:shell.agentModeLabel')}
                      value={llmStatus.agent_mode}
                      disabled={switchingMode || modeHitstop.isExecuting}
                      onChange={handleModeChange}
                      data-testid="llm-agent-mode-control"
                      data={[
                        { label: t('llm:shell.modeSingle'), value: 'single' },
                        { label: t('llm:shell.modeMulti'), value: 'multi' },
                      ]}
                    />

                    {modeHitstop.isArmed ? (
                      <Button
                        size="compact-xs"
                        color="orange"
                        variant="filled"
                        fullWidth
                        onClick={modeHitstop.cancel}
                        data-testid="llm-mode-hitstop-abort"
                      >
                        {t('llm:shell.armedSingleAbort')}
                      </Button>
                    ) : null}

                    <Divider />

                    <Stack gap={4}>
                      {invariants.map((inv) => (
                        <Button
                          key={inv.key}
                          size="compact-sm"
                          variant="subtle"
                          color="gray"
                          justify="space-between"
                          fullWidth
                          rightSection={<IconChevronRight size={14} />}
                          data-testid={`popover-link-${inv.key}`}
                          onClick={() => {
                            setCapsuleOpened(false);
                            if (inv.key === 'risk' && isHalted) {
                              handleOpenHaltResume();
                            } else {
                              handleNav(inv.link_path);
                            }
                          }}
                        >
                          <Group gap="xs" wrap="nowrap">
                            <Badge
                              size="xs"
                              variant={inv.status === 'error' ? 'filled' : 'light'}
                              color={invariantBadgeColor(inv.status)}
                            >
                              {t(`llm:preflight.status.${inv.status}`)}
                            </Badge>
                            <Text size="xs" fw={600}>
                              {t(`llm:preflight.${inv.key}`)}
                            </Text>
                          </Group>
                        </Button>
                      ))}
                    </Stack>
                  </Stack>
                </Popover.Dropdown>
              </Popover>
            ) : null}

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
              {t('nav.sectionWick')}
            </Text>
            <NavLink
              label={t('nav.wickInspector')}
              leftSection={<IconTargetArrow size={16} />}
              active={location.pathname === '/wick'}
              onClick={() => handleNav('/wick')}
            />
            <NavLink
              label={t('nav.wickSymbols')}
              leftSection={<IconServer size={16} />}
              active={location.pathname === '/wick/symbols'}
              onClick={() => handleNav('/wick/symbols')}
            />
            <NavLink
              label={t('nav.wickRecords')}
              leftSection={<IconFileText size={16} />}
              active={location.pathname.startsWith('/wick/records')}
              onClick={() => handleNav('/wick/records')}
            />

            <Divider my="xs" />

            <Text size="xs" fw={600} c="dimmed" px="xs" py={4}>
              {t('nav.sectionLlm')}
            </Text>
            <NavLink
              label={t('nav.llmProviders')}
              leftSection={<IconServer size={16} />}
              active={
                location.pathname === '/llm/providers' ||
                location.pathname.startsWith('/llm/providers/')
              }
              rightSection={
                anyProviderOpen ? (
                  <Badge
                    size="xs"
                    variant="filled"
                    color="red"
                    data-testid="nav-badge-provider-health"
                  >
                    {t('llm:circuitStates.OPEN', { defaultValue: 'OPEN' })}
                  </Badge>
                ) : anyProviderHalf ? (
                  <Badge
                    size="xs"
                    variant="light"
                    color="yellow"
                    data-testid="nav-badge-provider-health"
                  >
                    {t('llm:circuitStates.HALF_OPEN', { defaultValue: 'HALF_OPEN' })}
                  </Badge>
                ) : null
              }
              onClick={() => handleNav('/llm/providers')}
            />
            <NavLink
              label={t('nav.llmPrompts')}
              leftSection={<IconFileText size={16} />}
              active={
                location.pathname === '/llm/prompts' ||
                location.pathname.startsWith('/llm/prompts/')
              }
              onClick={() => handleNav('/llm/prompts')}
            />
            <NavLink
              label={t('nav.llmLogs')}
              leftSection={<IconBrain size={16} />}
              active={
                location.pathname === '/llm/logs' ||
                location.pathname.startsWith('/llm/logs/')
              }
              rightSection={
                !councilSupported && llmCircuitOpen ? (
                  <Badge size="xs" variant="filled" color="red" data-testid="nav-badge-llm-circuit">
                    OPEN
                  </Badge>
                ) : !councilSupported && llmCircuitHalf ? (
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
              active={
                location.pathname === '/llm/eval' ||
                location.pathname.startsWith('/llm/eval/')
              }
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
          {isHalted && haltState ? (
            <Alert
              color="red"
              variant="filled"
              icon={<IconAlertOctagon size={18} />}
              data-testid="llm-halt-banner"
            >
              <Group justify="space-between" gap="xs" wrap="wrap">
                <Stack gap={2}>
                  <Text size="sm" fw={700}>
                    {t('llm:shell.haltBannerTitle', { code: haltCodeLabel })}
                  </Text>
                  <Group gap="sm">
                    {haltState.actual_value !== null && haltState.threshold_value !== null ? (
                      <Text size="xs" ff="monospace">
                        {t('llm:shell.haltBannerValues', {
                          actual: haltState.actual_value,
                          threshold: haltState.threshold_value,
                        })}
                      </Text>
                    ) : null}
                    {haltState.halted_at ? (
                      <Text size="xs" ff="monospace">
                        {t('llm:shell.haltBannerTime', { time: haltState.halted_at })}
                      </Text>
                    ) : null}
                  </Group>
                </Stack>
                <Button
                  size="xs"
                  variant="white"
                  color="red"
                  onClick={handleOpenHaltResume}
                  data-testid="llm-halt-resume-open"
                >
                  {t('llm:shell.haltResumeButton')}
                </Button>
              </Group>
            </Alert>
          ) : null}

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

      <Modal
        opened={haltResumeModalOpen && isHalted}
        onClose={() => setHaltResumeModalOpen(false)}
        title={t('llm:shell.haltModalTitle')}
        centered
        data-testid="llm-halt-resume-modal"
      >
        {haltState ? (
          <Stack gap="sm">
            <Group justify="space-between">
              <Text size="xs" c="dimmed">
                {t('llm:shell.haltCodeLabel')}
              </Text>
              <Badge color="red" variant="light">
                {haltCodeLabel}
              </Badge>
            </Group>

            {haltState.active_epoch_id !== null ? (
              <Group justify="space-between">
                <Text size="xs" c="dimmed">
                  {t('llm:shell.haltEpochLabel')}
                </Text>
                <Text size="xs" ff="monospace">
                  #{haltState.active_epoch_id}
                </Text>
              </Group>
            ) : null}

            <Group justify="space-between">
              <Text size="xs" c="dimmed">
                {t('llm:shell.haltBaselineCapitalLabel')}
              </Text>
              <Text size="sm" fw={700} ff="monospace" data-testid="llm-halt-baseline-capital">
                {baselineCapital !== null ? baselineCapital.toFixed(2) : '—'}
              </Text>
            </Group>

            {!runtimeAttached ? (
              <Alert color="yellow" variant="light" data-testid="llm-halt-runtime-required">
                <Text size="xs">{t('llm:shell.haltRuntimeRequiredBlocked')}</Text>
              </Alert>
            ) : null}

            {snapshotDegraded ? (
              <Alert color="red" variant="light" data-testid="llm-halt-degraded-alert">
                <Text size="xs">{t('llm:shell.haltDegradedBlocked')}</Text>
              </Alert>
            ) : null}

            {runtimeAttached && !snapshotDegraded && (baselineCapital === null || baselineCapital <= 0) ? (
              <Alert color="red" variant="light">
                <Text size="xs">{t('llm:shell.haltCapitalUnavailable')}</Text>
              </Alert>
            ) : null}

            <Textarea
              required
              minRows={2}
              label={t('llm:shell.haltAuditReasonLabel')}
              placeholder={t('llm:shell.haltAuditReasonPlaceholder')}
              value={resumeReason}
              onChange={(e) => setResumeReason(e.currentTarget.value)}
              data-testid="llm-halt-resume-reason"
            />

            {resumeError ? (
              <Alert color="red" variant="light" data-testid="llm-halt-resume-error">
                <Text size="xs">{resumeError}</Text>
              </Alert>
            ) : null}

            <Group justify="flex-end" gap="xs">
              <Button variant="default" size="xs" onClick={() => setHaltResumeModalOpen(false)}>
                {t('app.cancel')}
              </Button>
              <Button
                color="red"
                size="xs"
                loading={resuming}
                disabled={!canSubmitResume}
                onClick={() => void handleSubmitResume()}
                data-testid="llm-halt-resume-submit"
              >
                {t('llm:shell.haltResumeConfirm')}
              </Button>
            </Group>
          </Stack>
        ) : null}
      </Modal>
    </AppShell>
  );
}
