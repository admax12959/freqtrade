import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Group,
  Paper,
  Progress,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Tabs,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconEye,
  IconFilter,
  IconInfoCircle,
  IconLink,
  IconPlayerPlay,
  IconPlayerStop,
  IconRefresh,
  IconRotateClockwise,
} from '@tabler/icons-react';
import type { EChartsOption } from 'echarts';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { EChartBox } from '@/components/charts/EChartBox';
import { EvalLaunchModal } from '@/components/llm/EvalLaunchModal';
import {
  evalStatusBadgeColor,
  isAbortError,
  parseEvalSummary,
  shortHash,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { llmApi } from '@/core/api/llmApi';
import type {
  EvalRunOut,
  LiveAttributionOut,
  LLMRole,
  SnapshotSource,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

interface LiveFilters {
  since: string;
  until: string;
  provider_id: string | null;
  prompt_hash: string;
}

const EMPTY_LIVE_FILTERS: LiveFilters = {
  since: '',
  until: '',
  provider_id: null,
  prompt_hash: '',
};

function resolveRunGateBadge(
  run: EvalRunOut,
  t: (key: string) => string,
): { color: string; label: string } {
  if (run.passed_gates === true) {
    return { color: 'green', label: t('eval.replaySection.gatePassed') };
  }
  if (run.passed_gates === false) {
    return { color: 'red', label: t('eval.replaySection.gateFailed') };
  }
  if (run.status === 'completed') {
    return { color: 'yellow', label: t('eval.replaySection.gateInsufficient') };
  }
  return { color: 'gray', label: t('eval.replaySection.gatePending') };
}

export function LlmEvalPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const fetchProvidersStore = useLlmStore((s) => s.fetchProviders);
  const fetchPromptsStore = useLlmStore((s) => s.fetchPrompts);
  const fetchStatusStore = useLlmStore((s) => s.fetchStatus);

  const providers = useMemo(() => botLlm?.providers ?? [], [botLlm?.providers]);
  const prompts = useMemo(() => botLlm?.prompts ?? [], [botLlm?.prompts]);

  const querySnapshotSource = searchParams.get('snapshot_source');
  const queryRole = searchParams.get('role');
  const queryStrategy = searchParams.get('strategy');
  const tabParam = searchParams.get('tab');

  const activeTab =
    tabParam === 'runs' || querySnapshotSource === 'dry_run' ? 'runs' : 'live';

  const setActiveTab = (tab: string) => {
    const next = new URLSearchParams(searchParams);
    if (tab === 'live') {
      next.delete('tab');
    } else {
      next.set('tab', tab);
    }
    setSearchParams(next, { replace: true });
  };

  // Live attribution state
  const [liveDraftFilters, setLiveDraftFilters] = useState<LiveFilters>(EMPTY_LIVE_FILTERS);
  const [liveFilters, setLiveFilters] = useState<LiveFilters>(EMPTY_LIVE_FILTERS);
  const [liveData, setLiveData] = useState<LiveAttributionOut | null>(null);
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);

  // Offline replay runs state
  const [runs, setRuns] = useState<EvalRunOut[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState<string | null>(null);

  // Modals
  const [launchOpen, setLaunchOpen] = useState(false);
  const [cancelTarget, setCancelTarget] = useState<EvalRunOut | null>(null);
  const [canceling, setCanceling] = useState(false);

  const showLiveSkeleton = useCoyoteBoolean(liveLoading && !liveData, 200);
  const showRunsSkeleton = useCoyoteBoolean(runsLoading && runs.length === 0, 200);

  // Auto-open launch modal when navigated from Cold-Start Path A dry-run link
  useEffect(() => {
    if (querySnapshotSource === 'dry_run') {
      setLaunchOpen(true);
    }
  }, [querySnapshotSource]);

  const loadMeta = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    try {
      await Promise.all([
        fetchProvidersStore(activeBotId),
        fetchPromptsStore(activeBotId, true),
        fetchStatusStore(activeBotId),
      ]);
    } catch {
      // Non-fatal
    }
  }, [activeBotId, fetchPromptsStore, fetchProvidersStore, fetchStatusStore]);

  const loadLiveAttribution = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLiveLoading(true);
    setLiveError(null);
    const token = resourceCoordinator.begin(`llm-eval-live:${activeBotId}`, activeBotId);
    try {
      const res = await llmApi.getLiveAttribution(
        activeBotId,
        {
          since: liveFilters.since.trim() || undefined,
          until: liveFilters.until.trim() || undefined,
          provider_id: liveFilters.provider_id || undefined,
          prompt_hash: liveFilters.prompt_hash.trim() || undefined,
        },
        { signal: token.signal },
      );
      if (resourceCoordinator.isCurrent(token)) {
        setLiveData(res);
      }
    } catch (err) {
      if (!isAbortError(err) && resourceCoordinator.isCurrent(token)) {
        setLiveError(parseLlmStructuredError(err, t).message);
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLiveLoading(false);
      }
    }
  }, [activeBotId, liveFilters, t]);

  const loadEvalRuns = useCallback(
    async (silent = false) => {
      if (!activeBotId) {
        return;
      }
      if (!silent) {
        setRunsLoading(true);
      }
      setRunsError(null);
      const token = resourceCoordinator.begin(`llm-eval-runs:${activeBotId}`, activeBotId);
      try {
        const res = await llmApi.listEvalRuns(activeBotId, { signal: token.signal });
        if (resourceCoordinator.isCurrent(token)) {
          setRuns(res.runs);
        }
      } catch (err) {
        if (!isAbortError(err) && resourceCoordinator.isCurrent(token)) {
          setRunsError(parseLlmStructuredError(err, t).message);
        }
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setRunsLoading(false);
        }
      }
    },
    [activeBotId, t],
  );

  useEffect(() => {
    void loadMeta();
    void loadEvalRuns(false);
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-eval-live:${activeBotId}`);
        resourceCoordinator.abort(`llm-eval-runs:${activeBotId}`);
      }
    };
  }, [activeBotId, loadMeta, loadEvalRuns]);

  useEffect(() => {
    void loadLiveAttribution();
  }, [loadLiveAttribution]);

  const hasActiveRun = useMemo(
    () => runs.some((r) => r.status === 'pending' || r.status === 'running'),
    [runs],
  );

  useEffect(() => {
    if (!activeBotId || !hasActiveRun) {
      return;
    }
    const timer = setInterval(() => {
      void loadEvalRuns(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [activeBotId, hasActiveRun, loadEvalRuns]);

  const providerOptions = useMemo(
    () => providers.map((p) => ({ value: p.id, label: `${p.name} (${p.model})` })),
    [providers],
  );

  const promptLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of prompts) {
      map.set(p.id, `${p.profile}@${p.version}`);
    }
    return map;
  }, [prompts]);

  const groupChartOption = useMemo<EChartsOption>(() => {
    const groups = liveData?.by_group ?? [];
    const labels = groups.map((g) => shortHash(g.prompt_hash, 8));
    return {
      tooltip: { trigger: 'axis' },
      legend: { bottom: 4 },
      grid: { left: 44, right: 16, top: 24, bottom: 56 },
      xAxis: { type: 'category', data: labels, axisLabel: { margin: 10 } },
      yAxis: { type: 'value', axisLabel: { formatter: '{value}%' } },
      series: [
        {
          name: t('eval.liveSection.chartSeries.winRate'),
          type: 'bar',
          data: groups.map((g) => Number((g.win_rate * 100).toFixed(2))),
        },
        {
          name: t('eval.liveSection.chartSeries.avgMfe'),
          type: 'bar',
          data: groups.map((g) => Number(g.avg_mfe_pct.toFixed(2))),
        },
        {
          name: t('eval.liveSection.chartSeries.avgMae'),
          type: 'bar',
          data: groups.map((g) => Number(g.avg_mae_pct.toFixed(2))),
        },
      ],
    };
  }, [liveData, t]);

  const handleConfirmCancel = async () => {
    if (!activeBotId || !cancelTarget) {
      return;
    }
    setCanceling(true);
    try {
      await llmApi.cancelEvalRun(activeBotId, cancelTarget.id);
      notifications.show({
        color: 'teal',
        message: t('eval.replaySection.cancelSuccess', { name: cancelTarget.name }),
      });
      setCancelTarget(null);
      await loadEvalRuns(false);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setCanceling(false);
    }
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  const summary = liveData?.summary ?? null;
  const hasLinkedTrades = Boolean(summary && summary.linked_trades > 0);
  const machineRows = liveData?.machine_ledger ?? [];
  const liveRows = liveData?.live_ledger ?? [];

  const machineTotals = useMemo(() => {
    const totalSignals = machineRows.reduce((acc, r) => acc + (r.n_signals || 0), 0);
    const totalMissing = machineRows.reduce((acc, r) => acc + (r.missing_fwd_n || 0), 0);
    const coverage =
      totalSignals > 0 ? ((totalSignals - totalMissing) / totalSignals) * 100 : null;
    return { totalSignals, totalMissing, coverage };
  }, [machineRows]);

  const defaultRole: LLMRole = queryRole === 'critic' ? 'critic' : 'reviewer';
  const defaultSnapshotSource: SnapshotSource =
    querySnapshotSource === 'dry_run' ? 'dry_run' : 'live';
  const defaultStrategy = queryStrategy ?? botLlm?.selectedStrategy ?? botLlm?.status?.active_strategy ?? '';

  return (
    <Stack gap="lg" miw={0} data-testid="llm-eval-page">
      <LlmPageHeader
        title={t('eval.title')}
        actions={
          <>
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={activeTab === 'runs' ? runsLoading : liveLoading}
              onClick={() => {
                if (activeTab === 'runs') {
                  void loadEvalRuns(false);
                } else {
                  void loadLiveAttribution();
                }
              }}
            >
              {t('common.refresh')}
            </Button>
            <Button
              type="button"
              size="xs"
              leftSection={<IconPlayerPlay size={14} />}
              onClick={() => setLaunchOpen(true)}
              data-testid="launch-eval-run-btn"
            >
              {t('eval.replaySection.newRunButton')}
            </Button>
          </>
        }
      />

      <Tabs value={activeTab} onChange={(v) => setActiveTab(v ?? 'live')}>
        <Tabs.List>
          <Tabs.Tab value="live" data-testid="eval-tab-live">
            {t('eval.liveSection.title')}
          </Tabs.Tab>
          <Tabs.Tab value="runs" data-testid="eval-tab-runs">
            {t('eval.replaySection.title')} ({runs.length})
          </Tabs.Tab>
        </Tabs.List>

        {/* Tab 1: Live / Dry-Run Attribution */}
        <Tabs.Panel value="live" pt="md">
          <Stack gap="md" miw={0}>
            <Group align="flex-end" wrap="wrap" gap="xs">
              <Select
                size="xs"
                label={t('eval.liveSection.providerLabel')}
                placeholder={t('common.all')}
                clearable
                w={220}
                data={providerOptions}
                value={liveDraftFilters.provider_id}
                onChange={(v) => setLiveDraftFilters((f) => ({ ...f, provider_id: v }))}
              />
              <TextInput
                size="xs"
                label={t('eval.liveSection.promptHashLabel')}
                placeholder="Prompt hash"
                w={180}
                value={liveDraftFilters.prompt_hash}
                onChange={(e) =>
                  setLiveDraftFilters((f) => ({ ...f, prompt_hash: e.currentTarget.value }))
                }
              />
              <TextInput
                size="xs"
                label={t('eval.liveSection.sinceLabel')}
                placeholder="2026-12-01T00:00:00Z"
                w={180}
                value={liveDraftFilters.since}
                onChange={(e) =>
                  setLiveDraftFilters((f) => ({ ...f, since: e.currentTarget.value }))
                }
              />
              <TextInput
                size="xs"
                label={t('eval.liveSection.untilLabel')}
                placeholder="2026-12-31T23:59:59Z"
                w={180}
                value={liveDraftFilters.until}
                onChange={(e) =>
                  setLiveDraftFilters((f) => ({ ...f, until: e.currentTarget.value }))
                }
              />
              <Button
                type="button"
                size="xs"
                variant="default"
                leftSection={<IconRotateClockwise size={14} />}
                onClick={() => {
                  setLiveDraftFilters(EMPTY_LIVE_FILTERS);
                  setLiveFilters(EMPTY_LIVE_FILTERS);
                }}
              >
                {t('common.reset')}
              </Button>
              <Button
                type="button"
                size="xs"
                leftSection={<IconFilter size={14} />}
                onClick={() => setLiveFilters({ ...liveDraftFilters })}
              >
                {t('common.apply')}
              </Button>
            </Group>

            {liveError ? (
              <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text size="sm">{liveError}</Text>
              </Alert>
            ) : null}

            {showLiveSkeleton ? (
              <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm">
                <Skeleton height={80} />
                <Skeleton height={80} />
                <Skeleton height={80} />
                <Skeleton height={80} />
              </SimpleGrid>
            ) : summary ? (
              <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
                <Paper withBorder radius="md" p="sm">
                  <Text size="xs" c="dimmed">
                    {t('eval.liveSection.kpi.decisions')}
                  </Text>
                  <Text size="lg" fw={700} ff="monospace">
                    {summary.total_decisions} / {summary.linked_trades}
                  </Text>
                  <Text size="xs" c="dimmed">
                    {t('eval.liveSection.kpi.gateSplit', {
                      approved: summary.approved_count,
                      blocked: summary.blocked_count,
                      degraded: summary.degraded_count,
                    })}
                  </Text>
                </Paper>

                <Paper withBorder radius="md" p="sm">
                  <Text size="xs" c="dimmed">
                    {t('eval.liveSection.kpi.realizedPnl')}
                  </Text>
                  <Text
                    size="lg"
                    fw={700}
                    ff="monospace"
                    c={
                      hasLinkedTrades
                        ? summary.realized_pnl_abs >= 0
                          ? 'teal'
                          : 'red'
                        : undefined
                    }
                  >
                    {hasLinkedTrades ? formatNullableNumber(summary.realized_pnl_abs, 4) : '—'}
                  </Text>
                  <Text size="xs" c="dimmed" ff="monospace">
                    {t('eval.liveSection.kpi.profitFactor', {
                      pf: formatNullableNumber(summary.profit_factor, 2),
                    })}
                  </Text>
                </Paper>

                <Paper withBorder radius="md" p="sm">
                  <Text size="xs" c="dimmed">
                    {t('eval.liveSection.kpi.winRateAvgProfit')}
                  </Text>
                  <Text size="lg" fw={700} ff="monospace" data-testid="live-win-rate">
                    {formatNullablePercent(hasLinkedTrades ? summary.win_rate : null, {
                      isRatio: true,
                    })}
                  </Text>
                  <Text size="xs" c="dimmed" ff="monospace" data-testid="live-avg-profit">
                    {t('eval.liveSection.kpi.avgProfitLabel', {
                      pct: formatNullablePercent(hasLinkedTrades ? summary.avg_profit_pct : null, {
                        isRatio: false,
                      }),
                    })}
                  </Text>
                </Paper>

                <Paper withBorder radius="md" p="sm">
                  <Text size="xs" c="dimmed">
                    {t('eval.liveSection.kpi.mfeMae')}
                  </Text>
                  <Text size="lg" fw={700} ff="monospace" data-testid="live-mfe-mae">
                    {formatNullablePercent(hasLinkedTrades ? summary.avg_mfe_pct : null, {
                      isRatio: false,
                    })}{' '}
                    /{' '}
                    {formatNullablePercent(hasLinkedTrades ? summary.avg_mae_pct : null, {
                      isRatio: false,
                    })}
                  </Text>
                </Paper>
              </SimpleGrid>
            ) : null}

            <Group gap={6} wrap="nowrap" data-testid="counterfactual-note-alert">
              <IconInfoCircle size={14} />
              <Text size="xs" c="dimmed">
                {summary?.counterfactual_note || t('eval.liveSection.defaultCounterfactualNote')}
              </Text>
            </Group>

            {/* Spatially Separated Machine Ledger */}
            <Paper withBorder radius="md" p="md" data-testid="eval-machine-ledger">
              <Stack gap="sm">
                <Group justify="space-between" wrap="wrap">
                  <Text size="sm" fw={600}>
                    {t('eval.twoLedger.machineLedgerTitle')}
                  </Text>
                  {machineTotals.totalSignals > 0 ? (
                    <Badge size="xs" variant="light" color="blue" ff="monospace">
                      {t('eval.twoLedger.missingFwdDisclosure', {
                        missing: machineTotals.totalMissing,
                        coverage:
                          machineTotals.coverage !== null ? machineTotals.coverage.toFixed(1) : '—',
                      })}
                    </Badge>
                  ) : null}
                </Group>

                {machineRows.length === 0 ? (
                  <Text size="xs" c="dimmed">
                    {t('eval.twoLedger.emptyMachine')}
                  </Text>
                ) : (
                  <Table.ScrollContainer minWidth={1020}>
                    <Table highlightOnHover verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th>{t('eval.twoLedger.machineCols.strategy')}</Table.Th>
                          <Table.Th miw={96} style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.role')}
                          </Table.Th>
                          <Table.Th>{t('eval.twoLedger.machineCols.prompt')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.machineCols.model')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.signals')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.degraded')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.actionRate')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.vetoRate')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.avgFwd4Bps')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.filterAlphaBps')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.missingFwd')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.twoLedger.machineCols.coveragePct')}
                          </Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {machineRows.map((row) => (
                          <Table.Tr key={row.group_key}>
                            <Table.Td ff="monospace">{row.quant_strategy}</Table.Td>
                            <Table.Td style={{ whiteSpace: 'nowrap' }}>
                              <Badge
                                size="xs"
                                variant="light"
                                tt="none"
                                color={row.role === 'critic' ? 'violet' : 'blue'}
                              >
                                {t(`roles.${row.role}`, { defaultValue: row.role })}
                              </Badge>
                            </Table.Td>
                            <Table.Td ff="monospace" style={{ whiteSpace: 'nowrap' }}>
                              {promptLabelMap.get(row.prompt_version_id) ??
                                shortHash(row.prompt_version_id, 8)}
                            </Table.Td>
                            <Table.Td>
                              <Tooltip label={row.provider_model_snapshot || '—'}>
                                <Text size="xs" ff="monospace" truncate="end" maw={220}>
                                  {row.provider_model_snapshot || '—'}
                                </Text>
                              </Tooltip>
                            </Table.Td>
                            <Table.Td ff="monospace">{row.n_signals}</Table.Td>
                            <Table.Td ff="monospace">
                              <Text
                                size="xs"
                                ff="monospace"
                                c={(row.degraded_n ?? 0) > 0 ? 'orange' : 'dimmed'}
                              >
                                {row.degraded_n ?? 0}
                              </Text>
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullablePercent(row.action_rate, { isRatio: true })}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullablePercent(row.veto_rate, { isRatio: true })}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {row.avg_fwd_ret_4_bps !== null
                                ? `${row.avg_fwd_ret_4_bps.toFixed(2)} bps`
                                : '—'}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {row.filter_alpha_bps !== null
                                ? `${row.filter_alpha_bps.toFixed(2)} bps`
                                : '—'}
                            </Table.Td>
                            <Table.Td ff="monospace">{row.missing_fwd_n}</Table.Td>
                            <Table.Td ff="monospace">
                              {row.coverage_pct !== null ? `${row.coverage_pct.toFixed(1)}%` : '—'}
                            </Table.Td>
                          </Table.Tr>
                        ))}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                )}
              </Stack>
            </Paper>

            {/* Spatially Separated Live Ledger */}
            <Paper withBorder radius="md" p="md" data-testid="eval-live-ledger">
              <Stack gap="sm">
                <Text size="sm" fw={600}>
                  {t('eval.twoLedger.liveLedgerTitle')}
                </Text>

                {liveRows.length === 0 ? (
                  <Text size="xs" c="dimmed">
                    {t('eval.twoLedger.emptyLive')}
                  </Text>
                ) : (
                  <Table.ScrollContainer minWidth={920}>
                    <Table highlightOnHover verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th>{t('eval.twoLedger.liveCols.strategy')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.prompt')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.trades')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.winRate')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.profitFactor')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.realizedPnl')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.avgMfePct')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.avgMaePct')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.humanApproved')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.humanRejected')}</Table.Th>
                          <Table.Th>{t('eval.twoLedger.liveCols.humanExpired')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {liveRows.map((row) => (
                          <Table.Tr key={row.group_key}>
                            <Table.Td ff="monospace">{row.quant_strategy}</Table.Td>
                            <Table.Td ff="monospace">
                              {promptLabelMap.get(row.prompt_version_id) ??
                                shortHash(row.prompt_version_id, 8)}
                            </Table.Td>
                            <Table.Td ff="monospace">{row.n_trades}</Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullablePercent(row.win_rate, { isRatio: true })}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullableNumber(row.profit_factor, 2)}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              <Text
                                size="xs"
                                ff="monospace"
                                c={row.realized_pnl_abs >= 0 ? 'teal' : 'red'}
                              >
                                {formatNullableNumber(row.realized_pnl_abs, 4)}
                              </Text>
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullablePercent(row.avg_mfe_pct, { isRatio: false })}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {formatNullablePercent(row.avg_mae_pct, { isRatio: false })}
                            </Table.Td>
                            <Table.Td ff="monospace">{row.human_approved_n}</Table.Td>
                            <Table.Td ff="monospace">{row.human_rejected_n}</Table.Td>
                            <Table.Td ff="monospace">{row.human_expired_n}</Table.Td>
                          </Table.Tr>
                        ))}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                )}
              </Stack>
            </Paper>

            {liveData && liveData.by_group.length > 0 ? (
              <Paper withBorder radius="md" p="md">
                <Text size="sm" fw={600} mb="xs">
                  {t('eval.liveSection.chartTitle')}
                </Text>
                {liveData.by_group.every((g) => g.trades === 0) ? (
                  <Text size="xs" c="dimmed" py="md" ta="center">
                    {t('eval.liveSection.emptyGroupChart')}
                  </Text>
                ) : (
                  <EChartBox option={groupChartOption} height={260} />
                )}
              </Paper>
            ) : null}
          </Stack>
        </Tabs.Panel>

        {/* Tab 2: Offline A/B Replay Runs List */}
        <Tabs.Panel value="runs" pt="md">
          <Stack gap="md" miw={0}>
            {hasActiveRun ? (
              <Alert color="blue" variant="light" icon={<IconInfoCircle size={16} />}>
                <Text size="xs">{t('eval.replaySection.pollingActive')}</Text>
              </Alert>
            ) : null}

            {runsError ? (
              <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text size="sm">{runsError}</Text>
              </Alert>
            ) : null}

            <Paper withBorder radius="md">
              {showRunsSkeleton ? (
                <Stack gap="xs" p="md">
                  <Skeleton height={38} />
                  <Skeleton height={38} />
                </Stack>
              ) : runs.length === 0 ? (
                <Stack align="center" gap="sm" py="xl" px="md">
                  <Text size="sm" c="dimmed">
                    {t('eval.replaySection.emptyRuns')}
                  </Text>
                  <Button
                    type="button"
                    size="xs"
                    variant="light"
                    leftSection={<IconPlayerPlay size={14} />}
                    onClick={() => setLaunchOpen(true)}
                  >
                    {t('eval.replaySection.newRunButton')}
                  </Button>
                </Stack>
              ) : (
                <Table.ScrollContainer minWidth={820}>
                  <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('eval.replaySection.columns.name')}</Table.Th>
                        <Table.Th>{t('eval.twoLedger.roleLabel')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.columns.status')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.columns.progress')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.columns.gates')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.columns.pnlDelta')}</Table.Th>
                        <Table.Th ta="right">{t('eval.replaySection.columns.actions')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {runs.map((run) => {
                        const gate = resolveRunGateBadge(run, t);
                        const parsed = parseEvalSummary(run.summary_metrics);
                        const pct =
                          run.total_samples > 0
                            ? Math.round((run.completed_samples / run.total_samples) * 100)
                            : 0;
                        const isActive = run.status === 'pending' || run.status === 'running';
                        const detailPath = `/llm/eval/runs/${encodeURIComponent(run.id)}`;

                        return (
                          <Table.Tr
                            key={run.id}
                            data-testid={`eval-run-row-${run.id}`}
                            style={{ cursor: 'pointer' }}
                            onClick={() => navigate(detailPath)}
                          >
                            <Table.Td>
                              <Stack gap={2}>
                                <Anchor
                                  size="sm"
                                  fw={600}
                                  href={detailPath}
                                  onClick={(e) => {
                                    e.preventDefault();
                                    e.stopPropagation();
                                    navigate(detailPath);
                                  }}
                                >
                                  {run.name}
                                </Anchor>
                                <Text size="xs" c="dimmed" ff="monospace">
                                  {run.quant_strategy || '—'} · {run.snapshot_source}
                                </Text>
                              </Stack>
                            </Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="light"
                                color={run.role === 'critic' ? 'violet' : 'blue'}
                              >
                                {t(`roles.${run.role}`, { defaultValue: run.role })}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="light"
                                color={evalStatusBadgeColor(run.status)}
                              >
                                {t(`evalStatuses.${run.status}`, { defaultValue: run.status })}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              <Stack gap={2} w={110}>
                                <Progress value={pct} size="xs" />
                                <Text size="xs" c="dimmed" ff="monospace">
                                  {run.completed_samples}/{run.total_samples}
                                </Text>
                              </Stack>
                            </Table.Td>
                            <Table.Td>
                              <Badge size="xs" variant="light" color={gate.color}>
                                {gate.label}
                              </Badge>
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {parsed.simPnlDeltaBps !== null
                                ? `${parsed.simPnlDeltaBps >= 0 ? '+' : ''}${parsed.simPnlDeltaBps.toFixed(2)}`
                                : '—'}
                            </Table.Td>
                            <Table.Td ta="right" onClick={(e) => e.stopPropagation()}>
                              <Group gap={4} justify="flex-end" wrap="nowrap">
                                <Tooltip label={t('common.viewDetail')}>
                                  <ActionIcon
                                    size="sm"
                                    variant="subtle"
                                    aria-label={t('common.viewDetail')}
                                    onClick={() => navigate(detailPath)}
                                    data-testid={`view-eval-run-${run.id}`}
                                  >
                                    <IconEye size={14} />
                                  </ActionIcon>
                                </Tooltip>
                                {run.passed_gates === true ? (
                                  <Tooltip label={t('eval.twoLedger.goToBindingButton')}>
                                    <ActionIcon
                                      size="sm"
                                      variant="subtle"
                                      color="teal"
                                      aria-label={t('eval.twoLedger.goToBindingButton')}
                                      onClick={() => navigate('/llm/prompts?tab=bindings')}
                                      data-testid={`go-to-binding-${run.id}`}
                                    >
                                      <IconLink size={14} />
                                    </ActionIcon>
                                  </Tooltip>
                                ) : null}
                                {isActive ? (
                                  <Tooltip label={t('eval.replaySection.cancelButton')}>
                                    <ActionIcon
                                      size="sm"
                                      variant="subtle"
                                      color="red"
                                      aria-label={t('eval.replaySection.cancelButton')}
                                      onClick={() => setCancelTarget(run)}
                                      data-testid={`cancel-eval-run-${run.id}`}
                                    >
                                      <IconPlayerStop size={14} />
                                    </ActionIcon>
                                  </Tooltip>
                                ) : null}
                              </Group>
                            </Table.Td>
                          </Table.Tr>
                        );
                      })}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Paper>
          </Stack>
        </Tabs.Panel>
      </Tabs>

      <EvalLaunchModal
        opened={launchOpen}
        onClose={() => setLaunchOpen(false)}
        botId={activeBotId}
        providers={providers}
        prompts={prompts}
        defaultStrategy={defaultStrategy}
        defaultRole={defaultRole}
        defaultSnapshotSource={defaultSnapshotSource}
        onCreated={(created) => {
          void loadEvalRuns(false);
          navigate(`/llm/eval/runs/${encodeURIComponent(created.id)}`);
        }}
      />

      {cancelTarget ? (
        <LlmDeleteConfirmModal
          opened={cancelTarget !== null}
          onClose={() => setCancelTarget(null)}
          title={t('eval.replaySection.cancelConfirmTitle')}
          targetName={cancelTarget.name}
          description={t('eval.replaySection.cancelConfirmDesc')}
          confirmLabel={t('eval.replaySection.cancelButton')}
          cancelLabel={t('common.cancel')}
          confirmColor="orange"
          loading={canceling}
          onConfirm={handleConfirmCancel}
          testId="eval-cancel-modal"
        />
      ) : null}
    </Stack>
  );
}
