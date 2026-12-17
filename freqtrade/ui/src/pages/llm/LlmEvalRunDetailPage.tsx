import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Anchor,
  Badge,
  Button,
  Group,
  Pagination,
  Paper,
  Progress,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconLink,
  IconPlayerStop,
  IconRefresh,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useParams } from 'react-router-dom';
import {
  actionBadgeColor,
  errorBadgeColor,
  evalStatusBadgeColor,
  formatUtcTimestamp,
  isAbortError,
  parseEvalSummary,
  shortHash,
} from '@/components/llm/formatters';
import { LlmDeleteConfirmModal } from '@/components/llm/LlmDeleteConfirmModal';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { llmApi } from '@/core/api/llmApi';
import type { EvalRunOut, EvalSampleOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableMs,
  formatNullableNumber,
  formatNullablePercent,
} from '@/core/state/selectors';
import { useBotStore } from '@/store/botStore';

function formatGateValue(value: unknown): string {
  if (value === null || value === undefined || value === '') {
    return '—';
  }
  if (typeof value === 'number') {
    if (!Number.isFinite(value)) {
      return '—';
    }
    return Number.isInteger(value) ? String(value) : value.toFixed(4);
  }
  return String(value);
}

export function LlmEvalRunDetailPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const { runId } = useParams<{ runId: string }>();

  const activeBotId = useBotStore((s) => s.activeBotId);

  const [run, setRun] = useState<EvalRunOut | null>(null);
  const [samples, setSamples] = useState<EvalSampleOut[]>([]);
  const [samplesTotal, setSamplesTotal] = useState(0);
  const [page, setPage] = useState(1);
  const pageSize = 50;

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [cancelOpen, setCancelOpen] = useState(false);
  const [canceling, setCanceling] = useState(false);

  const loadRunAndSamples = useCallback(
    async (silent = false) => {
      if (!activeBotId || !runId) {
        return;
      }
      if (!silent) {
        setLoading(true);
      }
      setError(null);
      const token = resourceCoordinator.begin(`llm-eval-run-detail:${activeBotId}`, activeBotId);
      try {
        const [runData, samplesData] = await Promise.all([
          llmApi.getEvalRun(activeBotId, runId, { signal: token.signal }),
          llmApi.listEvalSamples(
            activeBotId,
            runId,
            { limit: pageSize, offset: (page - 1) * pageSize },
            { signal: token.signal },
          ),
        ]);
        if (resourceCoordinator.isCurrent(token)) {
          setRun(runData);
          setSamples(samplesData.items);
          setSamplesTotal(samplesData.total);
        }
      } catch (err) {
        if (!isAbortError(err) && resourceCoordinator.isCurrent(token)) {
          setError(parseLlmStructuredError(err, t).message);
        }
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }
    },
    [activeBotId, runId, page, t],
  );

  useEffect(() => {
    void loadRunAndSamples(false);
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-eval-run-detail:${activeBotId}`);
      }
    };
  }, [activeBotId, loadRunAndSamples]);

  const isRunning = run?.status === 'pending' || run?.status === 'running';

  useEffect(() => {
    if (!activeBotId || !isRunning) {
      return;
    }
    const timer = setInterval(() => {
      void loadRunAndSamples(true);
    }, 3000);
    return () => clearInterval(timer);
  }, [activeBotId, isRunning, loadRunAndSamples]);

  const handleConfirmCancel = async () => {
    if (!activeBotId || !run) {
      return;
    }
    setCanceling(true);
    try {
      const updated = await llmApi.cancelEvalRun(activeBotId, run.id);
      setRun(updated);
      notifications.show({
        color: 'teal',
        message: t('eval.replaySection.cancelSuccess', { name: run.name }),
      });
      setCancelOpen(false);
    } catch (err) {
      notifications.show({
        color: 'red',
        message: parseLlmStructuredError(err, t).message,
      });
    } finally {
      setCanceling(false);
    }
  };

  const parsedSummary = useMemo(
    () => (run ? parseEvalSummary(run.summary_metrics) : null),
    [run],
  );

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  if (loading && !run) {
    return (
      <Stack gap="md" data-testid="llm-eval-run-detail-page">
        <Skeleton height={44} />
        <Skeleton height={140} />
        <Skeleton height={240} />
      </Stack>
    );
  }

  if (error || !run) {
    return (
      <Stack gap="md" data-testid="llm-eval-run-detail-page">
        <LlmPageHeader
          title={t('eval.replaySection.runNotFound')}
          breadcrumbs={[
            { label: t('eval.title'), to: '/llm/eval?tab=runs' },
            { label: runId ?? '' },
          ]}
        />
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error ?? t('eval.replaySection.runNotFound')}</Text>
        </Alert>
      </Stack>
    );
  }

  const pct =
    run.total_samples > 0 ? Math.round((run.completed_samples / run.total_samples) * 100) : 0;
  const totalPages = Math.max(1, Math.ceil(samplesTotal / pageSize));
  const arms = [
    parsedSummary?.armA ? { label: t('eval.replaySection.armA'), data: parsedSummary.armA } : null,
    parsedSummary?.armB ? { label: t('eval.replaySection.armB'), data: parsedSummary.armB } : null,
  ].filter(Boolean) as Array<{
    label: string;
    data: NonNullable<NonNullable<typeof parsedSummary>['armA']>;
  }>;

  return (
    <Stack gap="lg" miw={0} data-testid="llm-eval-run-detail-page">
      <LlmPageHeader
        title={run.name}
        breadcrumbs={[
          { label: t('eval.title'), to: '/llm/eval?tab=runs' },
          { label: run.name },
        ]}
        badges={
          <>
            <Badge size="sm" variant="light" color={evalStatusBadgeColor(run.status)}>
              {t(`evalStatuses.${run.status}`, { defaultValue: run.status })}
            </Badge>
            <Badge
              size="sm"
              variant="light"
              color={run.role === 'critic' ? 'violet' : 'blue'}
            >
              {t(`roles.${run.role}`, { defaultValue: run.role })}
            </Badge>
            {run.passed_gates !== null ? (
              <Badge size="sm" variant="light" color={run.passed_gates ? 'green' : 'red'}>
                {run.passed_gates
                  ? t('eval.replaySection.gatePassed')
                  : t('eval.replaySection.gateFailed')}
              </Badge>
            ) : null}
          </>
        }
        actions={
          <>
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={loading}
              onClick={() => void loadRunAndSamples(false)}
            >
              {t('common.refresh')}
            </Button>
            {run.passed_gates === true ? (
              <Button
                type="button"
                size="xs"
                variant="light"
                color="teal"
                leftSection={<IconLink size={14} />}
                onClick={() => navigate('/llm/prompts?tab=bindings')}
                data-testid={`go-to-binding-${run.id}`}
              >
                {t('eval.twoLedger.goToBindingButton')}
              </Button>
            ) : null}
            {isRunning ? (
              <Button
                type="button"
                size="xs"
                variant="light"
                color="red"
                leftSection={<IconPlayerStop size={14} />}
                onClick={() => setCancelOpen(true)}
              >
                {t('eval.replaySection.cancelButton')}
              </Button>
            ) : null}
          </>
        }
      />

      {run.error_msg ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{run.error_msg}</Text>
        </Alert>
      ) : null}

      {/* Run Overview & Progress */}
      <Paper withBorder radius="md" p="md">
        <Stack gap="md">
          <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="md">
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('eval.twoLedger.strategyLabel')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {run.quant_strategy || '—'}
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('eval.twoLedger.snapshotSourceLabel')}
              </Text>
              <Text size="sm" ff="monospace">
                {run.snapshot_source} ({run.timeframe || '—'})
              </Text>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('eval.replaySection.armA')}
              </Text>
              <Group gap={6} wrap="wrap">
                <Anchor
                  size="xs"
                  ff="monospace"
                  href={`/llm/providers/${encodeURIComponent(run.arm_a_provider_id)}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/llm/providers/${encodeURIComponent(run.arm_a_provider_id)}`);
                  }}
                >
                  {shortHash(run.arm_a_provider_id, 8)}
                </Anchor>
                <Text size="xs" c="dimmed">
                  /
                </Text>
                <Anchor
                  size="xs"
                  ff="monospace"
                  href={`/llm/prompts/${encodeURIComponent(run.arm_a_prompt_id)}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/llm/prompts/${encodeURIComponent(run.arm_a_prompt_id)}`);
                  }}
                >
                  {shortHash(run.arm_a_prompt_id, 8)}
                </Anchor>
              </Group>
            </Stack>
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('prompts.columns.createdAt')}
              </Text>
              <Text size="xs" ff="monospace">
                {formatUtcTimestamp(run.started_at)}
              </Text>
            </Stack>
          </SimpleGrid>

          <Stack gap={4}>
            <Group justify="space-between">
              <Text size="xs" c="dimmed">
                {t('eval.replaySection.columns.progress')}
              </Text>
              <Text size="xs" ff="monospace">
                {run.completed_samples} / {run.total_samples} ({pct}%)
              </Text>
            </Group>
            <Progress value={pct} size="sm" animated={isRunning} />
          </Stack>
        </Stack>
      </Paper>

      {/* Gate Details Table */}
      {run.gate_details.length > 0 ? (
        <Paper withBorder radius="md" p="md">
          <Stack gap="sm">
            <Text size="sm" fw={600}>
              {t('eval.twoLedger.gateTableTitle')}
            </Text>
            <Table verticalSpacing="xs" data-testid="eval-gate-details-table">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t('eval.twoLedger.gateColCode')}</Table.Th>
                  <Table.Th>{t('eval.twoLedger.gateColActual')}</Table.Th>
                  <Table.Th>{t('eval.twoLedger.gateColThreshold')}</Table.Th>
                  <Table.Th>{t('eval.twoLedger.gateColVerdict')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {run.gate_details.map((g) => (
                  <Table.Tr key={g.code}>
                    <Table.Td ff="monospace">{g.code}</Table.Td>
                    <Table.Td ff="monospace">{formatGateValue(g.actual)}</Table.Td>
                    <Table.Td ff="monospace">{formatGateValue(g.threshold)}</Table.Td>
                    <Table.Td>
                      <Badge
                        size="xs"
                        variant={g.verdict === 'PASS' ? 'light' : 'filled'}
                        color={g.verdict === 'PASS' ? 'green' : 'red'}
                      >
                        {g.verdict === 'PASS'
                          ? t('eval.twoLedger.gatePass')
                          : t('eval.twoLedger.gateFail')}
                      </Badge>
                    </Table.Td>
                  </Table.Tr>
                ))}
              </Table.Tbody>
            </Table>
          </Stack>
        </Paper>
      ) : null}

      {/* Arm Metrics Comparison */}
      {arms.length > 0 ? (
        <Paper withBorder radius="md" p="md">
          <Stack gap="sm">
            <Text size="sm" fw={600}>
              {t('eval.replaySection.selectedRunSummaryTitle', { name: run.name })}
            </Text>
            <Table.ScrollContainer minWidth={680}>
              <Table verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>{t('eval.replaySection.armMetrics.arm')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.armMetrics.samples')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.armMetrics.jsonValidRate')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.armMetrics.latency')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.armMetrics.hitRate')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.armMetrics.simPnl')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {arms.map((entry) => (
                    <Table.Tr key={entry.label}>
                      <Table.Td fw={600}>{entry.label}</Table.Td>
                      <Table.Td ff="monospace">{entry.data.samples}</Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullablePercent(entry.data.json_valid_rate, { isRatio: true })}
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullableMs(entry.data.latency_p50_ms)} /{' '}
                        {formatNullableMs(entry.data.latency_p95_ms)}
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullablePercent(entry.data.hit_rate_4, { isRatio: true })} /{' '}
                        {formatNullablePercent(entry.data.hit_rate_12, { isRatio: true })}
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullableNumber(entry.data.avg_sim_pnl_bps, 2)} /{' '}
                        {formatNullableNumber(entry.data.total_sim_pnl_bps, 2)}
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          </Stack>
        </Paper>
      ) : null}

      {/* Replay Samples Table */}
      <Paper withBorder radius="md" p="md">
        <Stack gap="sm">
          <Group justify="space-between">
            <Text size="sm" fw={600}>
              {t('eval.replaySection.samplesDrawer.title', { name: run.name })}
            </Text>
            <Text size="xs" c="dimmed" ff="monospace">
              {samplesTotal}
            </Text>
          </Group>

          {samples.length === 0 ? (
            <Text size="xs" c="dimmed" py="md" ta="center">
              {t('eval.replaySection.samplesDrawer.empty')}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={760}>
              <Table highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.arm')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.pair')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.decision')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.errorClass')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.simPnlBps')}</Table.Th>
                    <Table.Th>{t('eval.replaySection.samplesDrawer.columns.trace')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {samples.map((s) => (
                    <Table.Tr key={s.id}>
                      <Table.Td ff="monospace">{s.arm}</Table.Td>
                      <Table.Td ff="monospace">{s.pair}</Table.Td>
                      <Table.Td>
                        <Badge size="xs" variant="light" color={actionBadgeColor(s.action)}>
                          {s.action}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Badge size="xs" variant="light" color={errorBadgeColor(s.error_class)}>
                          {s.error_class}
                        </Badge>
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullableNumber(s.sim_pnl_bps, 2)}
                      </Table.Td>
                      <Table.Td>
                        <Anchor
                          size="xs"
                          ff="monospace"
                          href={`/llm/logs/${encodeURIComponent(s.source_trace_id)}`}
                          onClick={(e) => {
                            e.preventDefault();
                            navigate(`/llm/logs/${encodeURIComponent(s.source_trace_id)}`);
                          }}
                        >
                          {shortHash(s.source_trace_id, 10)}
                        </Anchor>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          )}

          {samplesTotal > pageSize ? (
            <Group justify="flex-end">
              <Pagination value={page} onChange={setPage} total={totalPages} size="sm" />
            </Group>
          ) : null}
        </Stack>
      </Paper>

      <LlmDeleteConfirmModal
        opened={cancelOpen}
        onClose={() => setCancelOpen(false)}
        title={t('eval.replaySection.cancelConfirmTitle')}
        targetName={run.name}
        description={t('eval.replaySection.cancelConfirmDesc')}
        confirmLabel={t('eval.replaySection.cancelButton')}
        cancelLabel={t('common.cancel')}
        confirmColor="orange"
        loading={canceling}
        onConfirm={handleConfirmCancel}
        testId="eval-cancel-modal"
      />
    </Stack>
  );
}
