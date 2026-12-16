import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  CopyButton,
  Divider,
  Drawer,
  Group,
  List,
  Modal,
  NumberInput,
  Pagination,
  Progress,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { useForm } from '@mantine/form';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconCheck,
  IconCopy,
  IconExternalLink,
  IconEye,
  IconFilter,
  IconInfoCircle,
  IconPlayerPlay,
  IconPlayerStop,
  IconRefresh,
  IconRotateClockwise,
} from '@tabler/icons-react';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { EChartBox } from '@/components/charts/EChartBox';
import { DecisionCardDrawer } from '@/components/llm/DecisionCardDrawer';
import { LlmPreflightHeader } from '@/components/llm/LlmPreflightHeader';
import {
  actionBadgeColor,
  errorBadgeColor,
  evalStatusBadgeColor,
  extractApiError,
  isAbortError,
  parseEvalSummary,
  shortHash,
  type EvalArmSummary,
} from '@/components/llm/formatters';
import { llmApi } from '@/core/api/llmApi';
import type {
  EvalRunCreatePayload,
  EvalRunOut,
  EvalSampleOut,
  GateCheckOut,
  LiveAttributionOut,
  LLMRole,
  PromptVersionOut,
  ProviderOut,
  SnapshotSource,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableMs,
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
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

interface EvalLaunchFormValues {
  name: string;
  quant_strategy: string;
  timeframe: string;
  role: LLMRole;
  snapshot_source: SnapshotSource;
  arm_a_provider_id: string;
  arm_a_prompt_id: string;
  arm_b_provider_id: string;
  arm_b_prompt_id: string;
  pair: string;
  since: string;
  until: string;
  limit: number;
  fee_stress_multiplier: number;
  min_samples: number;
  max_json_error_rate: number;
}

const EMPTY_PROVIDERS: ProviderOut[] = [];
const EMPTY_PROMPTS: PromptVersionOut[] = [];
const ROLES: readonly LLMRole[] = ['reviewer', 'critic'];

function resolveRunGateDisplay(
  run: EvalRunOut,
  t: (key: string) => string,
): { color: string; label: string; passed: boolean } {
  if (run.status === 'running' || run.status === 'pending') {
    return { color: 'gray', label: t('eval.replaySection.gatePending'), passed: false };
  }
  if (run.total_samples <= 0 || run.completed_samples <= 0) {
    return {
      color: 'orange',
      label: t('eval.replaySection.gateInsufficient'),
      passed: false,
    };
  }
  if (run.passed_gates === true) {
    return { color: 'teal', label: t('eval.replaySection.gatePassed'), passed: true };
  }
  return { color: 'red', label: t('eval.replaySection.gateFailed'), passed: false };
}

function formatHitCell(val: boolean | null): string {
  if (val === null) {
    return '—';
  }
  return val ? 'Y' : 'N';
}

function formatGateValue(value: unknown): string {
  if (value === null || value === undefined) {
    return '—';
  }
  if (typeof value === 'number') {
    return Number.isInteger(value) ? String(value) : value.toFixed(4);
  }
  return String(value);
}

function GateDetailsTable({
  gates,
  t,
}: {
  gates: GateCheckOut[];
  t: (key: string) => string;
}) {
  return (
    <Stack gap={6} miw={0} data-testid="eval-gate-details-table">
      <Text size="xs" fw={700} c="dimmed">
        {t('eval.twoLedger.gateTableTitle')}
      </Text>
      <Table.ScrollContainer minWidth={420}>
        <Table striped verticalSpacing="xs">
          <Table.Thead>
            <Table.Tr>
              <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.gateColCode')}</Table.Th>
              <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.gateColActual')}</Table.Th>
              <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.gateColThreshold')}</Table.Th>
              <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.gateColVerdict')}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {gates.map((g, idx) => {
              const isPass = g.verdict === 'PASS';
              return (
                <Table.Tr key={`${g.code}-${idx}`}>
                  <Table.Td ff="monospace">
                    <Text size="xs" fw={600} ff="monospace">
                      {g.code}
                    </Text>
                  </Table.Td>
                  <Table.Td ff="monospace">
                    <Text size="xs" ff="monospace">
                      {formatGateValue(g.actual)}
                    </Text>
                  </Table.Td>
                  <Table.Td ff="monospace">
                    <Text size="xs" ff="monospace">
                      {formatGateValue(g.threshold)}
                    </Text>
                  </Table.Td>
                  <Table.Td>
                    <Badge
                      size="xs"
                      variant="filled"
                      color={isPass ? 'green' : 'red'}
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                    >
                      {isPass ? t('eval.twoLedger.gatePass') : t('eval.twoLedger.gateFail')}
                    </Badge>
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      </Table.ScrollContainer>
    </Stack>
  );
}

export function LlmEvalPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const providers = botLlm?.providers ?? EMPTY_PROVIDERS;
  const prompts = botLlm?.prompts ?? EMPTY_PROMPTS;
  const currentStrategy =
    botLlm?.selectedStrategy ??
    botLlm?.status?.active_strategy ??
    runtime?.showConfig?.strategy ??
    '';

  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchPrompts = useLlmStore((s) => s.fetchPrompts);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);

  // Section 1: Live Attribution + Two-Ledger state
  const [liveDraftFilters, setLiveDraftFilters] = useState<LiveFilters>(EMPTY_LIVE_FILTERS);
  const [liveFilters, setLiveFilters] = useState<LiveFilters>(EMPTY_LIVE_FILTERS);
  const [liveData, setLiveData] = useState<LiveAttributionOut | null>(null);
  const [liveLoading, setLiveLoading] = useState(false);
  const [liveError, setLiveError] = useState<string | null>(null);
  const showLiveSkeleton = useDelayedBusy(liveLoading && !liveData);

  // Section 2: Offline Replay Runs state
  const [runs, setRuns] = useState<EvalRunOut[]>([]);
  const [runsLoading, setRunsLoading] = useState(false);
  const [runsError, setRunsError] = useState<string | null>(null);
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [launchModalOpened, setLaunchModalOpened] = useState(false);
  const [launching, setLaunching] = useState(false);
  const showRunsSkeleton = useDelayedBusy(runsLoading && runs.length === 0);

  // Samples Drawer state
  const [samplesDrawerRun, setSamplesDrawerRun] = useState<EvalRunOut | null>(null);
  const [samples, setSamples] = useState<EvalSampleOut[]>([]);
  const [samplesTotal, setSamplesTotal] = useState(0);
  const [samplesPage, setSamplesPage] = useState(1);
  const [samplesLoading, setSamplesLoading] = useState(false);
  const [samplesError, setSamplesError] = useState<string | null>(null);
  const samplesPageSize = 50;

  // Source trace inspection Drawer (reuses DecisionCardDrawer)
  const [inspectTraceId, setInspectTraceId] = useState<string | null>(null);

  const launchForm = useForm<EvalLaunchFormValues>({
    initialValues: {
      name: '',
      quant_strategy: currentStrategy,
      timeframe: '5m',
      role: 'reviewer',
      snapshot_source: 'live',
      arm_a_provider_id: '',
      arm_a_prompt_id: '',
      arm_b_provider_id: '',
      arm_b_prompt_id: '',
      pair: '',
      since: '',
      until: '',
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 20,
      max_json_error_rate: 0.05,
    },
    validate: {
      name: (v) => (v.trim() ? null : t('eval.replaySection.launchModal.validationRequired')),
      arm_a_provider_id: (v) =>
        v ? null : t('eval.replaySection.launchModal.validationRequired'),
      arm_a_prompt_id: (v) => (v ? null : t('eval.replaySection.launchModal.validationRequired')),
    },
  });

  const providerNameMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of providers) {
      map.set(p.id, p.name);
    }
    return map;
  }, [providers]);

  const promptLabelMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const p of prompts) {
      map.set(p.id, `${p.profile}@${p.version}`);
    }
    return map;
  }, [prompts]);

  const loadMetadata = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    try {
      await Promise.all([
        fetchProviders(activeBotId),
        fetchPrompts(activeBotId),
        fetchStatus(activeBotId),
      ]);
    } catch {
      // Errors handled individually by primary fetches
    }
  }, [activeBotId, fetchPrompts, fetchProviders, fetchStatus]);

  const loadLiveAttribution = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setLiveLoading(true);
    setLiveError(null);
    const resourceKey = `llm-eval-live:${activeBotId}`;
    try {
      await resourceCoordinator.run(
        resourceKey,
        activeBotId,
        (signal) =>
          llmApi.getLiveAttribution(
            activeBotId,
            {
              since: liveFilters.since.trim() || undefined,
              until: liveFilters.until.trim() || undefined,
              provider_id: liveFilters.provider_id || undefined,
              prompt_hash: liveFilters.prompt_hash.trim() || undefined,
              quant_strategy: currentStrategy || undefined,
            },
            { signal },
          ),
        (data) => {
          setLiveData(data);
        },
        () => useBotStore.getState().activeBotId,
      );
    } catch (err) {
      if (!isAbortError(err)) {
        setLiveError(extractApiError(err, t('common.unknownError')));
      }
    } finally {
      setLiveLoading(false);
    }
  }, [activeBotId, currentStrategy, liveFilters, t]);

  const loadEvalRuns = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!activeBotId) {
        return;
      }
      if (!opts?.silent) {
        setRunsLoading(true);
      }
      setRunsError(null);
      const resourceKey = `llm-eval-runs:${activeBotId}`;
      try {
        await resourceCoordinator.run(
          resourceKey,
          activeBotId,
          (signal) => llmApi.listEvalRuns(activeBotId, { signal }),
          (data) => {
            setRuns(data.runs);
          },
          () => useBotStore.getState().activeBotId,
        );
      } catch (err) {
        if (!isAbortError(err)) {
          setRunsError(extractApiError(err, t('common.unknownError')));
        }
      } finally {
        if (!opts?.silent) {
          setRunsLoading(false);
        }
      }
    },
    [activeBotId, t],
  );

  useEffect(() => {
    void loadMetadata();
  }, [loadMetadata]);

  useEffect(() => {
    void loadLiveAttribution();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-eval-live:${activeBotId}`);
      }
    };
  }, [activeBotId, loadLiveAttribution]);

  useEffect(() => {
    void loadEvalRuns();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-eval-runs:${activeBotId}`);
      }
    };
  }, [activeBotId, loadEvalRuns]);

  // Honor Path A deep-link query params (?snapshot_source=dry_run&role=...&strategy=...)
  useEffect(() => {
    const srcParam = searchParams.get('snapshot_source');
    if (srcParam !== 'dry_run') {
      return;
    }
    const roleParam: LLMRole = searchParams.get('role') === 'critic' ? 'critic' : 'reviewer';
    const stratParam = searchParams.get('strategy') || currentStrategy;
    const defaultProv = providers[0];
    const defaultPrompt = prompts.find((p) => p.role === roleParam) ?? prompts[0];

    launchForm.setValues({
      name: `DryRun PathA ${roleParam} ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`,
      quant_strategy: stratParam,
      timeframe: '5m',
      role: roleParam,
      snapshot_source: 'dry_run',
      arm_a_provider_id: defaultProv?.id ?? '',
      arm_a_prompt_id: defaultPrompt?.id ?? '',
      arm_b_provider_id: '',
      arm_b_prompt_id: '',
      pair: '',
      since: '',
      until: '',
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 20,
      max_json_error_rate: 0.05,
    });
    setLaunchModalOpened(true);

    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('snapshot_source');
    nextParams.delete('role');
    nextParams.delete('strategy');
    setSearchParams(nextParams, { replace: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [searchParams]);

  const hasActiveRun = useMemo(
    () => runs.some((r) => r.status === 'running' || r.status === 'pending'),
    [runs],
  );

  // Active run 3s polling with liveness unmount abort
  useEffect(() => {
    if (!activeBotId || !hasActiveRun) {
      return;
    }
    const timer = setInterval(() => {
      void loadEvalRuns({ silent: true });
    }, 3_000);
    return () => {
      clearInterval(timer);
      resourceCoordinator.abort(`llm-eval-runs:${activeBotId}`);
    };
  }, [activeBotId, hasActiveRun, loadEvalRuns]);

  const selectedRun = useMemo(() => {
    if (selectedRunId) {
      const found = runs.find((r) => r.id === selectedRunId);
      if (found) {
        return found;
      }
    }
    return runs[0] ?? null;
  }, [runs, selectedRunId]);

  const syncedDrawerRun = useMemo(() => {
    if (!samplesDrawerRun) {
      return null;
    }
    return runs.find((r) => r.id === samplesDrawerRun.id) ?? samplesDrawerRun;
  }, [runs, samplesDrawerRun]);

  // Fetch samples whenever Samples Drawer is open
  useEffect(() => {
    if (!activeBotId || !samplesDrawerRun) {
      setSamples([]);
      setSamplesTotal(0);
      setSamplesError(null);
      return;
    }
    const resourceKey = `llm-eval-samples:${activeBotId}`;
    let active = true;
    setSamplesLoading(true);
    setSamplesError(null);

    void resourceCoordinator
      .run(
        resourceKey,
        activeBotId,
        (signal) =>
          llmApi.listEvalSamples(
            activeBotId,
            samplesDrawerRun.id,
            { limit: samplesPageSize, offset: (samplesPage - 1) * samplesPageSize },
            { signal },
          ),
        (data) => {
          if (active) {
            setSamples(data.items);
            setSamplesTotal(data.total);
          }
        },
        () => useBotStore.getState().activeBotId,
      )
      .catch((err) => {
        if (!active || isAbortError(err)) {
          return;
        }
        setSamplesError(extractApiError(err, t('common.unknownError')));
      })
      .finally(() => {
        if (active) {
          setSamplesLoading(false);
        }
      });

    return () => {
      active = false;
      resourceCoordinator.abort(resourceKey);
    };
  }, [activeBotId, samplesDrawerRun, samplesPage, t]);

  const openLaunchModal = () => {
    const defaultProv = providers[0];
    const defaultPrompt = prompts[0];
    launchForm.setValues({
      name: `Eval ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`,
      quant_strategy: currentStrategy,
      timeframe: '5m',
      role: defaultPrompt?.role ?? 'reviewer',
      snapshot_source: 'live',
      arm_a_provider_id: defaultProv?.id ?? '',
      arm_a_prompt_id: defaultPrompt?.id ?? '',
      arm_b_provider_id: '',
      arm_b_prompt_id: '',
      pair: '',
      since: '',
      until: '',
      limit: 50,
      fee_stress_multiplier: 1.5,
      min_samples: 20,
      max_json_error_rate: 0.05,
    });
    setLaunchModalOpened(true);
  };

  const handleLaunchEval = launchForm.onSubmit(async (values) => {
    if (!activeBotId) {
      return;
    }
    setLaunching(true);
    try {
      const payload: EvalRunCreatePayload = {
        name: values.name.trim(),
        quant_strategy: values.quant_strategy.trim() || null,
        timeframe: values.timeframe.trim() || null,
        role: values.role,
        snapshot_source: values.snapshot_source,
        arm_a_provider_id: values.arm_a_provider_id,
        arm_a_prompt_id: values.arm_a_prompt_id,
        arm_b_provider_id: values.arm_b_provider_id || null,
        arm_b_prompt_id: values.arm_b_prompt_id || null,
        pair: values.pair.trim() || null,
        since: values.since.trim() || null,
        until: values.until.trim() || null,
        limit: values.limit,
        fee_stress_multiplier: values.fee_stress_multiplier,
        min_samples: values.min_samples,
        max_json_error_rate: values.max_json_error_rate,
      };
      const created = await llmApi.createEvalRun(activeBotId, payload);
      notifications.show({
        color: 'teal',
        message: t('eval.replaySection.launchModal.launchSuccess', { name: created.name }),
      });
      setLaunchModalOpened(false);
      setSelectedRunId(created.id);
      await loadEvalRuns();
    } catch (err) {
      notifications.show({
        color: 'red',
        message: extractApiError(err, t('common.unknownError')),
      });
    } finally {
      setLaunching(false);
    }
  });

  const handleCancelRun = async (run: EvalRunOut) => {
    if (!activeBotId) {
      return;
    }
    try {
      await llmApi.cancelEvalRun(activeBotId, run.id);
      notifications.show({
        color: 'orange',
        message: t('eval.replaySection.cancelSuccess', { name: run.name }),
      });
      await loadEvalRuns();
    } catch (err) {
      notifications.show({
        color: 'red',
        message: extractApiError(err, t('common.unknownError')),
      });
    }
  };

  // ECharts bar chart for by_group comparison (zero inline hex colors)
  const groupChartOption = useMemo<echarts.EChartsOption>(() => {
    const groups = liveData?.by_group ?? [];
    const labels = groups.map(
      (g) => `${shortHash(g.prompt_hash, 8)} / ${providerNameMap.get(g.provider_id) ?? shortHash(g.provider_id, 6)}`,
    );
    return {
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0 },
      grid: { left: 48, right: 20, top: 38, bottom: 36, containLabel: true },
      xAxis: { type: 'category', data: labels },
      yAxis: { type: 'value', axisLabel: { formatter: '{value}%' } },
      series: [
        {
          name: t('eval.liveSection.chartSeries.winRate'),
          type: 'bar',
          data: groups.map((g) => (g.trades > 0 ? Number((g.win_rate * 100).toFixed(2)) : null)),
        },
        {
          name: t('eval.liveSection.chartSeries.avgMfe'),
          type: 'bar',
          data: groups.map((g) => (g.trades > 0 ? Number(g.avg_mfe_pct.toFixed(2)) : null)),
        },
        {
          name: t('eval.liveSection.chartSeries.avgMae'),
          type: 'bar',
          data: groups.map((g) => (g.trades > 0 ? Number(g.avg_mae_pct.toFixed(2)) : null)),
        },
        {
          name: t('eval.liveSection.chartSeries.dodgedLoss4'),
          type: 'bar',
          data: groups.map((g) =>
            g.dodged_loss_rate_4 !== null ? Number((g.dodged_loss_rate_4 * 100).toFixed(2)) : null,
          ),
        },
      ],
    };
  }, [liveData, providerNameMap, t]);

  const providerSelectOptions = useMemo(
    () =>
      providers.map((p) => ({
        value: p.id,
        label: `${p.name} (${p.model})`,
      })),
    [providers],
  );

  const promptSelectOptions = useMemo(
    () =>
      prompts.map((p) => ({
        value: p.id,
        label: `${p.profile}@${p.version} [${p.role}] (${shortHash(p.prompt_hash, 8)})`,
      })),
    [prompts],
  );

  const selectedRunParsed = useMemo(
    () => (selectedRun ? parseEvalSummary(selectedRun.summary_metrics) : null),
    [selectedRun],
  );

  const machineRows = liveData?.machine_ledger ?? [];
  const liveRows = liveData?.live_ledger ?? [];
  const machineTotals = useMemo(() => {
    const totalSignals = machineRows.reduce((acc, r) => acc + r.n_signals, 0);
    const totalMissing = machineRows.reduce((acc, r) => acc + r.missing_fwd_n, 0);
    const coverage =
      totalSignals > 0 ? Math.max(0, Math.min(100, ((totalSignals - totalMissing) / totalSignals) * 100)) : null;
    return { totalSignals, totalMissing, coverage };
  }, [machineRows]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  const summary = liveData?.summary ?? null;
  const hasLinkedTrades = Boolean(summary && summary.linked_trades > 0);
  const samplesTotalPages = Math.max(1, Math.ceil(samplesTotal / samplesPageSize));

  const renderArmMetricsRow = (label: string, arm: EvalArmSummary | null) => {
    if (!arm) {
      return null;
    }
    return (
      <Table.Tr key={label}>
        <Table.Td>
          <Badge
            size="xs"
            variant="filled"
            color={label === 'Arm B' ? 'teal' : 'blue'}
            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
          >
            {label}
          </Badge>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {arm.samples}
          </Text>
        </Table.Td>
        <Table.Td>
          <Tooltip
            label={`${t('eval.replaySection.armMetrics.jsonErrorRate')}: ${formatNullablePercent(arm.json_error_rate, { isRatio: true })}`}
          >
            <Text size="xs" ff="monospace">
              {formatNullablePercent(arm.json_valid_rate, { isRatio: true })}
            </Text>
          </Tooltip>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
            {formatNullableMs(arm.latency_p50_ms)} / {formatNullableMs(arm.latency_p95_ms)}
          </Text>
        </Table.Td>
        <Table.Td>
          <Tooltip
            label={`${t('eval.replaySection.armMetrics.hitRate1')}: ${formatNullablePercent(arm.hit_rate_1, { isRatio: true })}`}
          >
            <Text size="xs" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
              {formatNullablePercent(arm.hit_rate_4, { isRatio: true })} /{' '}
              {formatNullablePercent(arm.hit_rate_12, { isRatio: true })}
            </Text>
          </Tooltip>
        </Table.Td>
        <Table.Td>
          <Text size="xs" fw={600} ff="monospace" style={{ whiteSpace: 'nowrap' }}>
            {formatNullableNumber(arm.avg_sim_pnl_bps, 2)} /{' '}
            {formatNullableNumber(arm.total_sim_pnl_bps, 2)} bps
          </Text>
        </Table.Td>
      </Table.Tr>
    );
  };

  return (
    <Stack gap="lg" miw={0} data-testid="llm-eval-page">
      <LlmPreflightHeader />

      <Title order={3}>{t('eval.title')}</Title>

      {/* ==================== SECTION 1: TWO-LEDGER ATTRIBUTION ==================== */}
      <Card withBorder radius="md" p="md" miw={0}>
        <Stack gap="md" miw={0}>
          <Group justify="space-between" align="center" wrap="wrap" gap="sm">
            <Title order={4}>{t('eval.liveSection.title')}</Title>
            <Button
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={liveLoading}
              onClick={() => void loadLiveAttribution()}
            >
              {t('common.refresh')}
            </Button>
          </Group>

          {/* Attribution Filters */}
          <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="xs">
            <TextInput
              size="xs"
              label={t('eval.liveSection.sinceLabel')}
              placeholder="2026-01-01T00:00:00Z"
              value={liveDraftFilters.since}
              onChange={(e) =>
                setLiveDraftFilters((f) => ({ ...f, since: e.currentTarget.value }))
              }
            />
            <TextInput
              size="xs"
              label={t('eval.liveSection.untilLabel')}
              placeholder="2026-12-31T23:59:59Z"
              value={liveDraftFilters.until}
              onChange={(e) =>
                setLiveDraftFilters((f) => ({ ...f, until: e.currentTarget.value }))
              }
            />
            <Select
              size="xs"
              label={t('eval.liveSection.providerLabel')}
              placeholder={t('common.all')}
              clearable
              data={providerSelectOptions}
              value={liveDraftFilters.provider_id}
              onChange={(v) => setLiveDraftFilters((f) => ({ ...f, provider_id: v }))}
            />
            <TextInput
              size="xs"
              label={t('eval.liveSection.promptHashLabel')}
              placeholder="Prompt hash"
              value={liveDraftFilters.prompt_hash}
              onChange={(e) =>
                setLiveDraftFilters((f) => ({ ...f, prompt_hash: e.currentTarget.value }))
              }
            />
          </SimpleGrid>

          <Group justify="flex-end" gap="xs">
            <Button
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
              size="xs"
              leftSection={<IconFilter size={14} />}
              onClick={() => setLiveFilters({ ...liveDraftFilters })}
            >
              {t('common.apply')}
            </Button>
          </Group>

          {/* Counterfactual Methodology Alert */}
          <Alert
            color="blue"
            variant="light"
            icon={<IconInfoCircle size={16} />}
            title={t('eval.liveSection.counterfactualTitle')}
            data-testid="counterfactual-note-alert"
          >
            <Text size="sm">
              {summary?.counterfactual_note || t('eval.liveSection.defaultCounterfactualNote')}
            </Text>
          </Alert>

          {liveError ? (
            <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text size="sm">{liveError}</Text>
            </Alert>
          ) : null}

          {showLiveSkeleton ? (
            <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm">
              <Skeleton height={86} />
              <Skeleton height={86} />
              <Skeleton height={86} />
              <Skeleton height={86} />
            </SimpleGrid>
          ) : summary ? (
            <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.decisions')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {summary.total_decisions} / {summary.linked_trades}
                </Text>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.gateSplit', {
                    approved: summary.approved_count,
                    blocked: summary.blocked_count,
                    degraded: summary.degraded_count,
                  })}
                </Text>
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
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
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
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
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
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
              </Card>
            </SimpleGrid>
          ) : null}

          {/* Spatially Separated Machine Ledger */}
          <Card withBorder radius="sm" p="sm" miw={0} data-testid="eval-machine-ledger">
            <Stack gap="xs" miw={0}>
              <Group justify="space-between" wrap="wrap" gap="xs">
                <Title order={5}>{t('eval.twoLedger.machineLedgerTitle')}</Title>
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
                <Table.ScrollContainer minWidth={920}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.strategy')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.role')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.prompt')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.model')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.signals')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.actionRate')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.vetoRate')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.avgFwd4Bps')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.filterAlphaBps')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.missingFwd')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.machineCols.coveragePct')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {machineRows.map((row) => (
                        <Table.Tr key={row.group_key}>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {row.quant_strategy}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Badge
                              size="xs"
                              variant="light"
                              color={row.role === 'critic' ? 'violet' : 'blue'}
                              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            >
                              {t(`roles.${row.role}`, { defaultValue: row.role })}
                            </Badge>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {promptLabelMap.get(row.prompt_version_id) ??
                                shortHash(row.prompt_version_id, 8)}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace" truncate="end" maw={160}>
                              {row.provider_model_snapshot || '—'}
                            </Text>
                          </Table.Td>
                          <Table.Td ff="monospace">{row.n_signals}</Table.Td>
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
          </Card>

          {/* Spatially Separated Live Ledger */}
          <Card withBorder radius="sm" p="sm" miw={0} data-testid="eval-live-ledger">
            <Stack gap="xs" miw={0}>
              <Title order={5}>{t('eval.twoLedger.liveLedgerTitle')}</Title>

              {liveRows.length === 0 ? (
                <Text size="xs" c="dimmed">
                  {t('eval.twoLedger.emptyLive')}
                </Text>
              ) : (
                <Table.ScrollContainer minWidth={920}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.strategy')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.prompt')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.trades')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.winRate')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.profitFactor')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.realizedPnl')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.avgMfePct')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.avgMaePct')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.humanApproved')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.humanRejected')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('eval.twoLedger.liveCols.humanExpired')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {liveRows.map((row) => (
                        <Table.Tr key={row.group_key}>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {row.quant_strategy}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {promptLabelMap.get(row.prompt_version_id) ??
                                shortHash(row.prompt_version_id, 8)}
                            </Text>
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
          </Card>

          {liveData && liveData.by_group.length > 0 ? (
            <>
              <Divider />
              <Stack gap={4} miw={0}>
                <Text size="sm" fw={600}>
                  {t('eval.liveSection.chartTitle')}
                </Text>
                <EChartBox option={groupChartOption} height={260} />
              </Stack>
            </>
          ) : null}
        </Stack>
      </Card>

      {/* ==================== SECTION 2: OFFLINE A/B REPLAY ==================== */}
      <Card withBorder radius="md" p="md" miw={0}>
        <Stack gap="md" miw={0}>
          <Group justify="space-between" align="center" wrap="wrap" gap="sm">
            <Title order={4}>{t('eval.replaySection.title')}</Title>
            <Group gap="xs" wrap="wrap">
              <Button
                size="xs"
                variant="default"
                leftSection={<IconRefresh size={14} />}
                loading={runsLoading}
                onClick={() => void loadEvalRuns()}
              >
                {t('common.refresh')}
              </Button>
              <Button
                size="xs"
                leftSection={<IconPlayerPlay size={14} />}
                onClick={openLaunchModal}
                data-testid="launch-eval-run-btn"
              >
                {t('eval.replaySection.newRunButton')}
              </Button>
            </Group>
          </Group>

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

          {showRunsSkeleton ? (
            <Stack gap="xs">
              <Skeleton height={38} />
              <Skeleton height={38} />
            </Stack>
          ) : runs.length === 0 ? (
            <Text size="sm" c="dimmed" ta="center" py="md">
              {t('eval.replaySection.emptyRuns')}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={720}>
              <Table striped highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.name')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.twoLedger.roleLabel')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.status')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.progress')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.gates')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.pnlDelta')}
                    </Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>
                      {t('eval.replaySection.columns.actions')}
                    </Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {runs.map((run) => {
                    const gate = resolveRunGateDisplay(run, t);
                    const parsed = parseEvalSummary(run.summary_metrics);
                    const progressRatio = safeRatio(run.completed_samples, run.total_samples);
                    const progressPct = progressRatio !== null ? Math.min(100, progressRatio * 100) : 0;
                    const isRunning = run.status === 'running' || run.status === 'pending';
                    const armALabel = `${providerNameMap.get(run.arm_a_provider_id) ?? shortHash(run.arm_a_provider_id, 8)} / ${promptLabelMap.get(run.arm_a_prompt_id) ?? shortHash(run.arm_a_prompt_id, 8)}`;
                    const armBLabel =
                      run.arm_b_provider_id || run.arm_b_prompt_id
                        ? `${run.arm_b_provider_id ? (providerNameMap.get(run.arm_b_provider_id) ?? shortHash(run.arm_b_provider_id, 8)) : '—'} / ${run.arm_b_prompt_id ? (promptLabelMap.get(run.arm_b_prompt_id) ?? shortHash(run.arm_b_prompt_id, 8)) : '—'}`
                        : null;
                    const runTooltip = armBLabel
                      ? `${run.name} | ${t('eval.replaySection.armA')}: ${armALabel} | ${t('eval.replaySection.armB')}: ${armBLabel}`
                      : `${run.name} | ${t('eval.replaySection.armA')}: ${armALabel}`;

                    return (
                      <Table.Tr
                        key={run.id}
                        style={{ cursor: 'pointer' }}
                        onClick={() => setSelectedRunId(run.id)}
                        data-testid={`eval-run-row-${run.id}`}
                      >
                        <Table.Td>
                          <Tooltip label={runTooltip}>
                            <Group gap={6} wrap="nowrap">
                              <Text size="xs" fw={600} truncate="end" maw={200}>
                                {run.name}
                              </Text>
                              {run.snapshot_source === 'dry_run' ? (
                                <Badge size="xs" variant="outline" color="blue">
                                  dry_run
                                </Badge>
                              ) : null}
                            </Group>
                          </Tooltip>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            color={run.role === 'critic' ? 'violet' : 'blue'}
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          >
                            {t(`roles.${run.role || 'reviewer'}`, {
                              defaultValue: run.role || 'reviewer',
                            })}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            color={evalStatusBadgeColor(run.status)}
                            variant="light"
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          >
                            {t(`evalStatuses.${run.status}`, { defaultValue: run.status })}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Stack gap={2} w={110}>
                            <Progress
                              value={progressPct}
                              size="xs"
                              animated={isRunning}
                              color={run.status === 'failed' ? 'red' : 'blue'}
                            />
                            <Text size="xs" ff="monospace" c="dimmed">
                              {run.completed_samples}/{run.total_samples}
                            </Text>
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            color={gate.color}
                            variant="filled"
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            data-testid={`eval-gate-badge-${run.id}`}
                          >
                            {gate.label}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Text
                            size="xs"
                            ff="monospace"
                            fw={600}
                            c={
                              parsed.simPnlDeltaBps !== null
                                ? parsed.simPnlDeltaBps >= 0
                                  ? 'teal'
                                  : 'red'
                                : undefined
                            }
                          >
                            {parsed.simPnlDeltaBps !== null
                              ? `${parsed.simPnlDeltaBps >= 0 ? '+' : ''}${parsed.simPnlDeltaBps.toFixed(2)}`
                              : '—'}
                          </Text>
                        </Table.Td>
                        <Table.Td
                          onClick={(e) => {
                            e.stopPropagation();
                          }}
                        >
                          <Group gap={4} wrap="nowrap">
                            {isRunning ? (
                              <Button
                                size="compact-xs"
                                color="red"
                                variant="light"
                                leftSection={<IconPlayerStop size={12} />}
                                onClick={() => void handleCancelRun(run)}
                              >
                                {t('eval.replaySection.cancelButton')}
                              </Button>
                            ) : null}
                            <Button
                              size="compact-xs"
                              variant="light"
                              color="blue"
                              leftSection={<IconEye size={12} />}
                              onClick={() => {
                                setSamplesPage(1);
                                setSamplesDrawerRun(run);
                              }}
                              data-testid={`inspect-samples-${run.id}`}
                            >
                              {t('eval.replaySection.inspectButton')}
                            </Button>
                            {gate.passed ? (
                              <Button
                                size="compact-xs"
                                color="teal"
                                variant="light"
                                rightSection={<IconExternalLink size={12} />}
                                onClick={() => navigate('/llm/prompts')}
                                data-testid={`go-to-binding-${run.id}`}
                              >
                                {t('eval.twoLedger.goToBindingButton')}
                              </Button>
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

          {/* Selected Run Arm Comparison & Structured Gate Table */}
          {selectedRun ? (
            <Card withBorder radius="sm" p="sm" miw={0}>
              <Stack gap="sm" miw={0}>
                <Group justify="space-between" wrap="wrap" gap="xs">
                  <Group gap="xs" wrap="wrap">
                    <Text size="sm" fw={700}>
                      {t('eval.replaySection.selectedRunSummaryTitle', {
                        name: selectedRun.name,
                      })}
                    </Text>
                    {selectedRun.quant_strategy ? (
                      <Badge size="xs" variant="outline" ff="monospace">
                        {selectedRun.quant_strategy}
                      </Badge>
                    ) : null}
                    {selectedRun.timeframe ? (
                      <Badge size="xs" variant="outline" ff="monospace">
                        {selectedRun.timeframe}
                      </Badge>
                    ) : null}
                  </Group>
                  {selectedRunParsed?.feeStressMultiplier !== null &&
                  selectedRunParsed?.feeStressMultiplier !== undefined ? (
                    <Badge
                      size="xs"
                      variant="outline"
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                    >
                      Fee Stress ×{selectedRunParsed.feeStressMultiplier}
                    </Badge>
                  ) : null}
                </Group>

                {selectedRun.error_msg ? (
                  <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                    <Text size="xs">{selectedRun.error_msg}</Text>
                  </Alert>
                ) : null}

                {selectedRun.gate_details && selectedRun.gate_details.length > 0 ? (
                  <GateDetailsTable gates={selectedRun.gate_details} t={t} />
                ) : selectedRun.gate_reasons.length > 0 ? (
                  <Alert
                    color={
                      selectedRun.passed_gates && selectedRun.completed_samples > 0 ? 'teal' : 'orange'
                    }
                    variant="light"
                    title={t('eval.replaySection.gateReasonsTitle')}
                  >
                    <List size="xs" spacing={2}>
                      {selectedRun.gate_reasons.map((reason, idx) => (
                        <List.Item key={idx}>{reason}</List.Item>
                      ))}
                    </List>
                  </Alert>
                ) : null}

                {selectedRunParsed?.armA ? (
                  <Table.ScrollContainer minWidth={640}>
                    <Table verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.arm')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.samples')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.jsonValidRate')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.latency')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.hitRate')}
                          </Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>
                            {t('eval.replaySection.armMetrics.simPnl')}
                          </Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {renderArmMetricsRow('Arm A', selectedRunParsed.armA)}
                        {renderArmMetricsRow('Arm B', selectedRunParsed.armB)}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                ) : null}
              </Stack>
            </Card>
          ) : null}
        </Stack>
      </Card>

      {/* Launch Offline A/B Eval Modal */}
      <Modal
        opened={launchModalOpened}
        onClose={() => setLaunchModalOpened(false)}
        size="lg"
        title={t('eval.replaySection.launchModal.title')}
        data-testid="eval-launch-modal"
      >
        <form onSubmit={handleLaunchEval}>
          <Stack gap="sm">
            <TextInput
              label={t('eval.replaySection.launchModal.nameLabel')}
              placeholder={t('eval.replaySection.launchModal.namePlaceholder')}
              required
              {...launchForm.getInputProps('name')}
            />

            <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
              <TextInput
                label={t('eval.twoLedger.strategyLabel')}
                placeholder="QwenBinancePerpsStrategy"
                {...launchForm.getInputProps('quant_strategy')}
              />
              <TextInput
                label={t('eval.twoLedger.timeframeLabel')}
                placeholder="5m"
                {...launchForm.getInputProps('timeframe')}
              />
              <Select
                label={t('eval.twoLedger.roleLabel')}
                allowDeselect={false}
                data={ROLES.map((r) => ({ value: r, label: t(`roles.${r}`) }))}
                data-testid="eval-launch-role"
                {...launchForm.getInputProps('role')}
              />
            </SimpleGrid>

            <Stack gap={4}>
              <Text size="xs" fw={500}>
                {t('eval.twoLedger.snapshotSourceLabel')}
              </Text>
              <SegmentedControl
                size="xs"
                fullWidth
                data={[
                  { value: 'live', label: t('eval.twoLedger.snapshotLive') },
                  { value: 'dry_run', label: t('eval.twoLedger.snapshotDryRun') },
                ]}
                data-testid="eval-launch-snapshot-source"
                {...launchForm.getInputProps('snapshot_source')}
              />
            </Stack>

            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              <Select
                label={t('eval.replaySection.launchModal.armAProvider')}
                data={providerSelectOptions}
                required
                searchable
                {...launchForm.getInputProps('arm_a_provider_id')}
              />
              <Select
                label={t('eval.replaySection.launchModal.armAPrompt')}
                data={promptSelectOptions}
                required
                searchable
                {...launchForm.getInputProps('arm_a_prompt_id')}
              />
              <Select
                label={t('eval.replaySection.launchModal.armBProvider')}
                data={providerSelectOptions}
                clearable
                searchable
                {...launchForm.getInputProps('arm_b_provider_id')}
              />
              <Select
                label={t('eval.replaySection.launchModal.armBPrompt')}
                data={promptSelectOptions}
                clearable
                searchable
                {...launchForm.getInputProps('arm_b_prompt_id')}
              />
            </SimpleGrid>

            <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
              <TextInput
                label={t('eval.replaySection.launchModal.pairLabel')}
                placeholder={t('eval.replaySection.launchModal.pairPlaceholder')}
                {...launchForm.getInputProps('pair')}
              />
              <TextInput
                label={t('eval.replaySection.launchModal.sinceLabel')}
                placeholder="2026-01-01T00:00:00Z"
                {...launchForm.getInputProps('since')}
              />
              <TextInput
                label={t('eval.replaySection.launchModal.untilLabel')}
                placeholder="2026-12-31T23:59:59Z"
                {...launchForm.getInputProps('until')}
              />
            </SimpleGrid>

            <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm">
              <NumberInput
                label={t('eval.replaySection.launchModal.limitLabel')}
                min={1}
                max={2000}
                {...launchForm.getInputProps('limit')}
              />
              <NumberInput
                label={t('eval.replaySection.launchModal.feeStressLabel')}
                min={1}
                max={5}
                step={0.1}
                decimalScale={2}
                {...launchForm.getInputProps('fee_stress_multiplier')}
              />
              <NumberInput
                label={t('eval.replaySection.launchModal.minSamplesLabel')}
                min={1}
                max={2000}
                {...launchForm.getInputProps('min_samples')}
              />
              <NumberInput
                label={t('eval.replaySection.launchModal.maxJsonErrorLabel')}
                min={0}
                max={1}
                step={0.01}
                decimalScale={3}
                {...launchForm.getInputProps('max_json_error_rate')}
              />
            </SimpleGrid>

            <Group justify="flex-end" mt="xs">
              <Button variant="default" onClick={() => setLaunchModalOpened(false)}>
                {t('common.cancel')}
              </Button>
              <Button type="submit" loading={launching} leftSection={<IconPlayerPlay size={14} />}>
                {t('eval.replaySection.launchModal.submitButton')}
              </Button>
            </Group>
          </Stack>
        </form>
      </Modal>

      {/* Eval Samples Detail Drawer */}
      <Drawer
        opened={Boolean(syncedDrawerRun)}
        onClose={() => setSamplesDrawerRun(null)}
        position="right"
        size="90%"
        title={
          syncedDrawerRun ? (
            <Group gap="xs" wrap="wrap">
              <Text fw={700}>
                {t('eval.replaySection.samplesDrawer.title', { name: syncedDrawerRun.name })}
              </Text>
              <Badge
                size="xs"
                color={evalStatusBadgeColor(syncedDrawerRun.status)}
                variant="light"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {t(`evalStatuses.${syncedDrawerRun.status}`, {
                  defaultValue: syncedDrawerRun.status,
                })}
              </Badge>
            </Group>
          ) : null
        }
        data-testid="eval-samples-drawer"
      >
        {syncedDrawerRun ? (
          <Stack gap="md" miw={0}>
            {(() => {
              const drawerGate = resolveRunGateDisplay(syncedDrawerRun, t);
              return (
                <Group justify="space-between" wrap="wrap" gap="xs">
                  <Group gap="xs" wrap="wrap">
                    <Text size="xs" fw={600} c="dimmed">
                      {t('eval.replaySection.samplesDrawer.serverGateTitle')}:
                    </Text>
                    <Badge
                      size="xs"
                      variant="filled"
                      color={drawerGate.color}
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                    >
                      {drawerGate.label}
                    </Badge>
                  </Group>

                  {drawerGate.passed ? (
                    <Button
                      size="xs"
                      color="teal"
                      variant="light"
                      rightSection={<IconExternalLink size={14} />}
                      onClick={() => {
                        setSamplesDrawerRun(null);
                        navigate('/llm/prompts');
                      }}
                    >
                      {t('eval.twoLedger.goToBindingButton')}
                    </Button>
                  ) : null}
                </Group>
              );
            })()}

            {syncedDrawerRun.gate_details && syncedDrawerRun.gate_details.length > 0 ? (
              <GateDetailsTable gates={syncedDrawerRun.gate_details} t={t} />
            ) : syncedDrawerRun.gate_reasons.length > 0 ? (
              <Alert
                color={
                  syncedDrawerRun.passed_gates && syncedDrawerRun.completed_samples > 0
                    ? 'teal'
                    : 'orange'
                }
                variant="light"
                title={t('eval.replaySection.gateReasonsTitle')}
              >
                <List size="xs" spacing={2}>
                  {syncedDrawerRun.gate_reasons.map((reason, idx) => (
                    <List.Item key={idx}>{reason}</List.Item>
                  ))}
                </List>
              </Alert>
            ) : null}

            {samplesError ? (
              <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                <Text size="sm">{samplesError}</Text>
              </Alert>
            ) : null}

            {samplesLoading && samples.length === 0 ? (
              <Stack gap="xs">
                <Skeleton height={34} />
                <Skeleton height={34} />
                <Skeleton height={34} />
              </Stack>
            ) : samples.length === 0 ? (
              <Text size="sm" c="dimmed" ta="center" py="lg">
                {t('eval.replaySection.samplesDrawer.empty')}
              </Text>
            ) : (
              <>
                <Table.ScrollContainer minWidth={620}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.arm')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.pair')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.decision')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.errorClass')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.simPnlBps')}
                        </Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>
                          {t('eval.replaySection.samplesDrawer.columns.trace')}
                        </Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {samples.map((s) => {
                        const detailTooltip = `${t('eval.replaySection.samplesDrawer.refPrice')}: ${formatNullableNumber(s.ref_price, 4)} · ${t('eval.replaySection.samplesDrawer.latency')}: ${formatNullableMs(s.total_ms)} · ${t('eval.replaySection.samplesDrawer.fwd1')}/${t('eval.replaySection.samplesDrawer.fwd4')}/${t('eval.replaySection.samplesDrawer.fwd12')}: ${formatNullablePercent(s.forward_ret_1, { isRatio: true })}/${formatNullablePercent(s.forward_ret_4, { isRatio: true })}/${formatNullablePercent(s.forward_ret_12, { isRatio: true })} · ${t('eval.replaySection.samplesDrawer.hits')}: ${formatHitCell(s.hit_1)}/${formatHitCell(s.hit_4)}/${formatHitCell(s.hit_12)}`;
                        return (
                          <Table.Tr key={s.id}>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="filled"
                                color={s.arm === 'B' ? 'teal' : 'blue'}
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {s.arm}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" fw={600} style={{ whiteSpace: 'nowrap' }}>
                                {s.pair}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Group gap={6} wrap="nowrap">
                                <Badge
                                  size="xs"
                                  color={actionBadgeColor(s.action)}
                                  variant="light"
                                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                >
                                  {s.action.toUpperCase()}
                                </Badge>
                                <Text size="xs" ff="monospace">
                                  {formatNullablePercent(s.confidence, { isRatio: true, decimals: 1 })}
                                </Text>
                              </Group>
                            </Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                color={errorBadgeColor(s.error_class)}
                                variant="light"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {s.error_class}
                              </Badge>
                            </Table.Td>
                            <Table.Td>
                              <Tooltip label={detailTooltip}>
                                <Text
                                  size="xs"
                                  ff="monospace"
                                  fw={600}
                                  c={
                                    s.sim_pnl_bps !== null
                                      ? s.sim_pnl_bps > 0
                                        ? 'teal'
                                        : s.sim_pnl_bps < 0
                                          ? 'red'
                                          : undefined
                                      : undefined
                                  }
                                >
                                  {formatNullableNumber(s.sim_pnl_bps, 2)}
                                </Text>
                              </Tooltip>
                            </Table.Td>
                            <Table.Td>
                              <Group gap={4} wrap="nowrap">
                                <Button
                                  size="compact-xs"
                                  variant="subtle"
                                  onClick={() => setInspectTraceId(s.source_trace_id)}
                                >
                                  {shortHash(s.source_trace_id, 8)}
                                </Button>
                                <CopyButton value={s.source_trace_id} timeout={1500}>
                                  {({ copied, copy }) => (
                                    <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                                      <ActionIcon
                                        size="xs"
                                        variant="subtle"
                                        onClick={copy}
                                        aria-label={t('common.copy')}
                                      >
                                        {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                                      </ActionIcon>
                                    </Tooltip>
                                  )}
                                </CopyButton>
                              </Group>
                            </Table.Td>
                          </Table.Tr>
                        );
                      })}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>

                <Group justify="space-between" align="center" wrap="wrap">
                  <Text size="xs" c="dimmed">
                    {t('common.paginationSummary', {
                      total: samplesTotal,
                      page: samplesPage,
                      pages: samplesTotalPages,
                    })}
                  </Text>
                  <Pagination
                    size="sm"
                    total={samplesTotalPages}
                    value={samplesPage}
                    onChange={setSamplesPage}
                    withEdges
                  />
                </Group>
              </>
            )}
          </Stack>
        ) : null}
      </Drawer>

      <DecisionCardDrawer
        opened={Boolean(inspectTraceId)}
        onClose={() => setInspectTraceId(null)}
        botId={activeBotId}
        traceId={inspectTraceId}
      />
    </Stack>
  );
}
