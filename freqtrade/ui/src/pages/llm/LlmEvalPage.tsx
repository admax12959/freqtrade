import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  CopyButton,
  Divider,
  Drawer,
  Group,
  List,
  Modal,
  NumberInput,
  Pagination,
  Progress,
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
  IconEye,
  IconFilter,
  IconInfoCircle,
  IconPlayerPlay,
  IconPlayerStop,
  IconRefresh,
  IconRotateClockwise,
  IconTrophy,
} from '@tabler/icons-react';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import { DecisionCardDrawer } from '@/components/llm/DecisionCardDrawer';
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
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import type {
  EvalRunCreatePayload,
  EvalRunOut,
  EvalSampleOut,
  LiveAttributionOut,
  PromptVersionOut,
  ProviderOut,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  evaluateGates,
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

function resolveRunGateDisplay(
  run: EvalRunOut,
  t: (key: string) => string,
): { color: string; label: string; canPromote: boolean } {
  if (run.status === 'running' || run.status === 'pending') {
    return { color: 'gray', label: t('eval.replaySection.gatePending'), canPromote: false };
  }
  if (run.total_samples <= 0 || run.completed_samples <= 0) {
    return {
      color: 'orange',
      label: t('eval.replaySection.gateInsufficient'),
      canPromote: false,
    };
  }
  if (run.passed_gates === true) {
    return { color: 'teal', label: t('eval.replaySection.gatePassed'), canPromote: true };
  }
  return { color: 'red', label: t('eval.replaySection.gateFailed'), canPromote: false };
}

function formatHitCell(val: boolean | null): string {
  if (val === null) {
    return '—';
  }
  return val ? '✓' : '✗';
}

export function LlmEvalPage() {
  const { t } = useTranslation('llm');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const providers = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.providers : undefined) ?? EMPTY_PROVIDERS,
  );
  const prompts = useLlmStore(
    (s) => (activeBotId ? s.byBot[activeBotId]?.prompts : undefined) ?? EMPTY_PROMPTS,
  );
  const fetchProviders = useLlmStore((s) => s.fetchProviders);
  const fetchPrompts = useLlmStore((s) => s.fetchPrompts);
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const setPromptActiveLocal = useLlmStore((s) => s.setPromptActiveLocal);

  // Section 1: Live Attribution state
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

  // Lookup maps for readable names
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
      await Promise.all([fetchProviders(activeBotId), fetchPrompts(activeBotId)]);
    } catch {
      // Errors handled individually by primary fetches
    }
  }, [activeBotId, fetchProviders, fetchPrompts]);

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
  }, [activeBotId, liveFilters, t]);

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

  // Keep selected run & drawer run synced with latest polled runs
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
    const activeProv = providers.find((p) => p.is_active) ?? providers[0];
    const activePrompt = prompts.find((p) => p.is_active) ?? prompts[0];
    launchForm.setValues({
      name: `Eval ${new Date().toISOString().slice(0, 16).replace('T', ' ')}`,
      arm_a_provider_id: activeProv?.id ?? '',
      arm_a_prompt_id: activePrompt?.id ?? '',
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

  const handleActivateWinningPrompt = async (run: EvalRunOut) => {
    if (!activeBotId) {
      return;
    }
    const winningPromptId = run.arm_b_prompt_id ?? run.arm_a_prompt_id;
    const winningLabel = promptLabelMap.get(winningPromptId) ?? shortHash(winningPromptId, 8);
    const prevActiveId = prompts.find((p) => p.is_active)?.id ?? null;

    await runOptimisticEntityMutation({
      entityKey: `llm-prompt-activate:${activeBotId}`,
      applyOptimistic: () => {
        setPromptActiveLocal(activeBotId, winningPromptId, true);
      },
      rollbackEntity: () => {
        if (prevActiveId) {
          setPromptActiveLocal(activeBotId, prevActiveId, true);
        } else {
          setPromptActiveLocal(activeBotId, winningPromptId, false);
        }
      },
      execute: () => llmApi.activatePrompt(activeBotId, winningPromptId),
      onSuccess: () => {
        notifications.show({
          color: 'teal',
          message: t('eval.replaySection.activateWinnerSuccess', { label: winningLabel }),
        });
        void fetchPrompts(activeBotId);
        void fetchStatus(activeBotId);
      },
      errorTitle: t('eval.replaySection.activateWinnerRollback'),
    });
  };

  // ECharts bar chart for by_group comparison (zero inline hex colors — uses ECharts built-in theme palette)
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
        label: `${p.name} (${p.model})${p.is_active ? ' ★' : ''}`,
      })),
    [providers],
  );

  const promptSelectOptions = useMemo(
    () =>
      prompts.map((p) => ({
        value: p.id,
        label: `${p.profile}@${p.version} (${shortHash(p.prompt_hash, 8)})${p.is_active ? ' ★' : ''}`,
      })),
    [prompts],
  );

  const selectedRunParsed = useMemo(
    () => (selectedRun ? parseEvalSummary(selectedRun.summary_metrics) : null),
    [selectedRun],
  );

  // Client-side non-vacuous gate check for Samples Drawer
  const clientGateChecks = useMemo(() => {
    const armASamples = samples.filter((s) => s.arm === 'A');
    const armBSamples = samples.filter((s) => s.arm === 'B');
    return {
      armA: evaluateGates(armASamples, 20, 0.05),
      armB: armBSamples.length > 0 || syncedDrawerRun?.arm_b_prompt_id ? evaluateGates(armBSamples, 20, 0.05) : null,
    };
  }, [samples, syncedDrawerRun]);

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
          <Badge size="xs" variant="filled" color={label === 'Arm B' ? 'teal' : 'blue'}>
            {label}
          </Badge>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {arm.samples}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullablePercent(arm.json_valid_rate, { isRatio: true })}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullablePercent(arm.json_error_rate, { isRatio: true })}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullableMs(arm.latency_p50_ms)}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullableMs(arm.latency_p95_ms)}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullablePercent(arm.hit_rate_1, { isRatio: true })}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullablePercent(arm.hit_rate_4, { isRatio: true })}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullablePercent(arm.hit_rate_12, { isRatio: true })}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" ff="monospace">
            {formatNullableNumber(arm.avg_sim_pnl_bps, 2, ' bps')}
          </Text>
        </Table.Td>
        <Table.Td>
          <Text size="xs" fw={600} ff="monospace">
            {formatNullableNumber(arm.total_sim_pnl_bps, 2, ' bps')}
          </Text>
        </Table.Td>
      </Table.Tr>
    );
  };

  return (
    <Stack gap="lg" miw={0} data-testid="llm-eval-page">
      <Stack gap={2} miw={0}>
        <Title order={3}>{t('eval.title')}</Title>
        <Text size="sm" c="dimmed">
          {t('eval.subtitle')}
        </Text>
      </Stack>

      {/* ==================== SECTION 1: LIVE / DRY-RUN ATTRIBUTION ==================== */}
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

          {/* Prominent Counterfactual Methodology Alert */}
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
                <Text size="xs" c="dimmed">
                  MFE / MAE
                </Text>
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.filterAlpha1')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {formatNullablePercent(summary.filter_alpha_1, { isRatio: true })}
                </Text>
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.filterAlpha4')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {formatNullablePercent(summary.filter_alpha_4, { isRatio: true })}
                </Text>
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.filterAlpha12')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {formatNullablePercent(summary.filter_alpha_12, { isRatio: true })}
                </Text>
              </Card>

              <Card withBorder radius="sm" p="sm" miw={0}>
                <Text size="xs" c="dimmed" truncate="end">
                  {t('eval.liveSection.kpi.dodgedLoss4')}
                </Text>
                <Text size="lg" fw={700} ff="monospace" data-testid="live-dodged-loss">
                  {formatNullablePercent(summary.dodged_loss_rate_4, { isRatio: true })}
                </Text>
              </Card>
            </SimpleGrid>
          ) : null}

          <Divider />

          {/* By-Group Table & Chart */}
          <Stack gap="sm" miw={0}>
            <Title order={5}>{t('eval.liveSection.groupTableTitle')}</Title>
            {!liveData || liveData.by_group.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t('eval.liveSection.emptyGroups')}
              </Text>
            ) : (
              <>
                <Table.ScrollContainer minWidth={780}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('eval.liveSection.columns.promptHash')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.provider')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.trades')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.realizedPnl')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.winRate')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.avgMfe')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.avgMae')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.filterAlpha4')}</Table.Th>
                        <Table.Th>{t('eval.liveSection.columns.dodgedLoss4')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {liveData.by_group.map((g) => {
                        const groupHasTrades = g.trades > 0;
                        const provLabel = providerNameMap.get(g.provider_id) ?? g.provider_id;
                        return (
                          <Table.Tr key={`${g.prompt_hash}:${g.provider_id}`}>
                            <Table.Td>
                              <Group gap={4} wrap="nowrap">
                                <Code>{shortHash(g.prompt_hash, 8)}</Code>
                                <CopyButton value={g.prompt_hash} timeout={1500}>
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
                            <Table.Td>
                              <Tooltip label={provLabel}>
                                <Text size="xs" truncate="end" maw={180}>
                                  {provLabel}
                                </Text>
                              </Tooltip>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {g.trades}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text
                                size="xs"
                                ff="monospace"
                                c={
                                  groupHasTrades
                                    ? g.realized_pnl_abs >= 0
                                      ? 'teal'
                                      : 'red'
                                    : undefined
                                }
                              >
                                {groupHasTrades ? formatNullableNumber(g.realized_pnl_abs, 4) : '—'}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {formatNullablePercent(groupHasTrades ? g.win_rate : null, {
                                  isRatio: true,
                                })}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {formatNullablePercent(groupHasTrades ? g.avg_mfe_pct : null, {
                                  isRatio: false,
                                })}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {formatNullablePercent(groupHasTrades ? g.avg_mae_pct : null, {
                                  isRatio: false,
                                })}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {formatNullablePercent(g.filter_alpha_4, { isRatio: true })}
                              </Text>
                            </Table.Td>
                            <Table.Td>
                              <Text size="xs" ff="monospace">
                                {formatNullablePercent(g.dodged_loss_rate_4, { isRatio: true })}
                              </Text>
                            </Table.Td>
                          </Table.Tr>
                        );
                      })}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>

                <Stack gap={4} miw={0} mt="xs">
                  <Text size="sm" fw={600}>
                    {t('eval.liveSection.chartTitle')}
                  </Text>
                  <EChartBox option={groupChartOption} height={280} />
                </Stack>
              </>
            )}
          </Stack>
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
            <Table.ScrollContainer minWidth={920}>
              <Table striped highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>{t('eval.replaySection.columns.name')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.status')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.progress')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.armA')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.armB')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.gates')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.pnlDelta')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.columns.actions')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {runs.map((run) => {
                    const gate = resolveRunGateDisplay(run, t);
                    const parsed = parseEvalSummary(run.summary_metrics);
                    const progressRatio = safeRatio(run.completed_samples, run.total_samples);
                    const progressPct = progressRatio !== null ? Math.min(100, progressRatio * 100) : 0;
                    const isRunning = run.status === 'running' || run.status === 'pending';

                    return (
                      <Table.Tr
                        key={run.id}
                        style={{ cursor: 'pointer' }}
                        onClick={() => setSelectedRunId(run.id)}
                        data-testid={`eval-run-row-${run.id}`}
                      >
                        <Table.Td>
                          <Tooltip label={run.name}>
                            <Text size="xs" fw={600} truncate="end" maw={180}>
                              {run.name}
                            </Text>
                          </Tooltip>
                        </Table.Td>
                        <Table.Td>
                          <Badge size="xs" color={evalStatusBadgeColor(run.status)} variant="light">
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
                          <Stack gap={0}>
                            <Text size="xs" truncate="end" maw={150}>
                              {providerNameMap.get(run.arm_a_provider_id) ??
                                shortHash(run.arm_a_provider_id, 8)}
                            </Text>
                            <Text size="xs" c="dimmed" truncate="end" maw={150}>
                              {promptLabelMap.get(run.arm_a_prompt_id) ??
                                shortHash(run.arm_a_prompt_id, 8)}
                            </Text>
                          </Stack>
                        </Table.Td>
                        <Table.Td>
                          {run.arm_b_provider_id || run.arm_b_prompt_id ? (
                            <Stack gap={0}>
                              <Text size="xs" truncate="end" maw={150}>
                                {run.arm_b_provider_id
                                  ? (providerNameMap.get(run.arm_b_provider_id) ??
                                    shortHash(run.arm_b_provider_id, 8))
                                  : '—'}
                              </Text>
                              <Text size="xs" c="dimmed" truncate="end" maw={150}>
                                {run.arm_b_prompt_id
                                  ? (promptLabelMap.get(run.arm_b_prompt_id) ??
                                    shortHash(run.arm_b_prompt_id, 8))
                                  : '—'}
                              </Text>
                            </Stack>
                          ) : (
                            <Text size="xs" c="dimmed">
                              —
                            </Text>
                          )}
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            color={gate.color}
                            variant="filled"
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
                            {gate.canPromote ? (
                              <Button
                                size="compact-xs"
                                color="teal"
                                leftSection={<IconTrophy size={12} />}
                                onClick={() => void handleActivateWinningPrompt(run)}
                                data-testid={`activate-winner-${run.id}`}
                              >
                                {t('eval.replaySection.activateWinnerButton')}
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

          {/* Selected Run Arm Comparison & Gate Reasons */}
          {selectedRun ? (
            <Card withBorder radius="sm" p="sm" miw={0}>
              <Stack gap="sm" miw={0}>
                <Group justify="space-between" wrap="wrap" gap="xs">
                  <Text size="sm" fw={700}>
                    {t('eval.replaySection.selectedRunSummaryTitle', {
                      name: selectedRun.name,
                    })}
                  </Text>
                  {selectedRunParsed?.feeStressMultiplier !== null &&
                  selectedRunParsed?.feeStressMultiplier !== undefined ? (
                    <Badge size="xs" variant="outline">
                      Fee Stress ×{selectedRunParsed.feeStressMultiplier}
                    </Badge>
                  ) : null}
                </Group>

                {selectedRun.error_msg ? (
                  <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
                    <Text size="xs">{selectedRun.error_msg}</Text>
                  </Alert>
                ) : null}

                {selectedRun.gate_reasons.length > 0 ? (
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
                  <Table.ScrollContainer minWidth={760}>
                    <Table verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th>{t('eval.replaySection.armMetrics.arm')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.samples')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.jsonValidRate')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.jsonErrorRate')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.latencyP50')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.latencyP95')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.hitRate1')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.hitRate4')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.hitRate12')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.avgSimPnlBps')}</Table.Th>
                          <Table.Th>{t('eval.replaySection.armMetrics.totalSimPnlBps')}</Table.Th>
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
      >
        <form onSubmit={handleLaunchEval}>
          <Stack gap="sm">
            <TextInput
              label={t('eval.replaySection.launchModal.nameLabel')}
              placeholder={t('eval.replaySection.launchModal.namePlaceholder')}
              required
              {...launchForm.getInputProps('name')}
            />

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
                max={1000}
                {...launchForm.getInputProps('limit')}
              />
              <NumberInput
                label={t('eval.replaySection.launchModal.feeStressLabel')}
                min={0}
                max={10}
                step={0.1}
                decimalScale={2}
                {...launchForm.getInputProps('fee_stress_multiplier')}
              />
              <NumberInput
                label={t('eval.replaySection.launchModal.minSamplesLabel')}
                min={1}
                max={1000}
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
              <Badge size="xs" color={evalStatusBadgeColor(syncedDrawerRun.status)} variant="light">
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
            <Group justify="space-between" wrap="wrap" gap="xs">
              <Group gap="xs" wrap="wrap">
                <Text size="xs" fw={600} c="dimmed">
                  {t('eval.replaySection.samplesDrawer.clientGateTitle')}:
                </Text>
                <Badge
                  size="xs"
                  variant="light"
                  color={
                    clientGateChecks.armA.status === 'passed'
                      ? 'teal'
                      : clientGateChecks.armA.status === 'insufficient'
                        ? 'orange'
                        : 'red'
                  }
                >
                  {t('eval.replaySection.samplesDrawer.armAGate')}: {clientGateChecks.armA.status}
                </Badge>
                {clientGateChecks.armB ? (
                  <Badge
                    size="xs"
                    variant="light"
                    color={
                      clientGateChecks.armB.status === 'passed'
                        ? 'teal'
                        : clientGateChecks.armB.status === 'insufficient'
                          ? 'orange'
                          : 'red'
                    }
                  >
                    {t('eval.replaySection.samplesDrawer.armBGate')}: {clientGateChecks.armB.status}
                  </Badge>
                ) : null}
              </Group>

              {resolveRunGateDisplay(syncedDrawerRun, t).canPromote ? (
                <Button
                  size="xs"
                  color="teal"
                  leftSection={<IconTrophy size={14} />}
                  onClick={() => void handleActivateWinningPrompt(syncedDrawerRun)}
                >
                  {t('eval.replaySection.activateWinnerButton')}
                </Button>
              ) : null}
            </Group>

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
                <Table.ScrollContainer minWidth={980}>
                  <Table striped highlightOnHover verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.arm')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.pair')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.action')}</Table.Th>
                        <Table.Th>
                          {t('eval.replaySection.samplesDrawer.columns.confidence')}
                        </Table.Th>
                        <Table.Th>
                          {t('eval.replaySection.samplesDrawer.columns.errorClass')}
                        </Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.latency')}</Table.Th>
                        <Table.Th>
                          {t('eval.replaySection.samplesDrawer.columns.refPrice')}
                        </Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.fwd1')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.fwd4')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.fwd12')}</Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.hits')}</Table.Th>
                        <Table.Th>
                          {t('eval.replaySection.samplesDrawer.columns.simPnlBps')}
                        </Table.Th>
                        <Table.Th>{t('eval.replaySection.samplesDrawer.columns.trace')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {samples.map((s) => (
                        <Table.Tr key={s.id}>
                          <Table.Td>
                            <Badge
                              size="xs"
                              variant="filled"
                              color={s.arm === 'B' ? 'teal' : 'blue'}
                            >
                              {s.arm}
                            </Badge>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" fw={600}>
                              {s.pair}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Badge size="xs" color={actionBadgeColor(s.action)} variant="light">
                              {s.action.toUpperCase()}
                            </Badge>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullablePercent(s.confidence, { isRatio: true, decimals: 1 })}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Badge size="xs" color={errorBadgeColor(s.error_class)} variant="light">
                              {s.error_class}
                            </Badge>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullableMs(s.total_ms)}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullableNumber(s.ref_price, 4)}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullablePercent(s.forward_ret_1, { isRatio: true })}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullablePercent(s.forward_ret_4, { isRatio: true })}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatNullablePercent(s.forward_ret_12, { isRatio: true })}
                            </Text>
                          </Table.Td>
                          <Table.Td>
                            <Text size="xs" ff="monospace">
                              {formatHitCell(s.hit_1)}/{formatHitCell(s.hit_4)}/
                              {formatHitCell(s.hit_12)}
                            </Text>
                          </Table.Td>
                          <Table.Td>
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
                          </Table.Td>
                          <Table.Td>
                            <Button
                              size="compact-xs"
                              variant="subtle"
                              onClick={() => setInspectTraceId(s.source_trace_id)}
                            >
                              {shortHash(s.source_trace_id, 8)}
                            </Button>
                          </Table.Td>
                        </Table.Tr>
                      ))}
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
