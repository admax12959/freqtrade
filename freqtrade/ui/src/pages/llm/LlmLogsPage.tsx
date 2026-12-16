import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  CopyButton,
  Group,
  NumberInput,
  Pagination,
  Progress,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Title,
  Tooltip,
  useComputedColorScheme,
} from '@mantine/core';
import {
  IconAlertTriangle,
  IconCheck,
  IconCopy,
  IconFilter,
  IconRefresh,
  IconRotateClockwise,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import { DecisionCardDrawer } from '@/components/llm/DecisionCardDrawer';
import { LlmPreflightHeader } from '@/components/llm/LlmPreflightHeader';
import {
  actionBadgeColor,
  circuitBadgeColor,
  errorBadgeColor,
  extractApiError,
  formatUtcTimestamp,
  gateOutcomeBadgeColor,
  isAbortError,
  LLM_ACTIONS,
  LLM_ERROR_CLASSES,
  LLM_GATE_OUTCOMES,
  shortHash,
} from '@/components/llm/formatters';
import { llmApi } from '@/core/api/llmApi';
import type { AuditLogItemOut, AuditLogQuery, HumanDecision, LLMRole } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useImpactFrame } from '@/core/timing/useImpactFrame';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';
import { useUiStore } from '@/store/uiStore';

const LLM_ROLES: readonly LLMRole[] = ['reviewer', 'critic'];
const HUMAN_DECISIONS: readonly HumanDecision[] = [
  'none',
  'pending',
  'approved',
  'rejected',
  'expired',
  'voided_by_halt',
];

interface LogFilters {
  pair: string;
  action: string | null;
  error_class: string | null;
  gate_outcome: string | null;
  prompt_hash: string;
  trade_id: number | '';
  run_id: string;
  role: string | null;
  quant_strategy: string;
  human_decision: string | null;
}

const EMPTY_FILTERS: LogFilters = {
  pair: '',
  action: null,
  error_class: null,
  gate_outcome: null,
  prompt_hash: '',
  trade_id: '',
  run_id: '',
  role: null,
  quant_strategy: '',
  human_decision: null,
};

function parseTradeIdParam(raw: string | null): number | '' {
  if (!raw) {
    return '';
  }
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : '';
}

export function LlmLogsPage() {
  const { t } = useTranslation('llm');
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: true });
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const status = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId]?.status ?? null : null));
  const fetchStatus = useLlmStore((s) => s.fetchStatus);

  const autoRefresh = useUiStore((s) => s.llmLogsAutoRefresh);
  const setAutoRefresh = useUiStore((s) => s.setLlmLogsAutoRefresh);

  const urlTradeId = parseTradeIdParam(
    searchParams.get('trade_id') ?? searchParams.get('tradeId'),
  );
  const urlTraceId = (searchParams.get('trace_id') ?? '').trim();

  const [draftFilters, setDraftFilters] = useState<LogFilters>(() => ({
    ...EMPTY_FILTERS,
    trade_id: urlTradeId,
  }));
  const [appliedFilters, setAppliedFilters] = useState<LogFilters>(() => ({
    ...EMPTY_FILTERS,
    trade_id: urlTradeId,
  }));

  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(50);
  const [total, setTotal] = useState(0);
  const [items, setItems] = useState<AuditLogItemOut[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const [selectedItem, setSelectedItem] = useState<AuditLogItemOut | null>(null);
  const [selectedTraceId, setSelectedTraceId] = useState<string | null>(urlTraceId || null);
  const [drawerOpened, setDrawerOpened] = useState(Boolean(urlTraceId));

  const showSkeleton = useDelayedBusy(loading && items.length === 0);
  const { triggerImpact, getImpactBg, clearAll } = useImpactFrame(180);
  const seenTracesRef = useRef<Set<string>>(new Set());
  const hasHydratedRef = useRef(false);

  // Sync URL ?trade_id= & ?trace_id= query params on mount/change
  useEffect(() => {
    const paramTradeId = parseTradeIdParam(
      searchParams.get('trade_id') ?? searchParams.get('tradeId'),
    );
    if (paramTradeId !== '') {
      setDraftFilters((prev) =>
        prev.trade_id === paramTradeId ? prev : { ...prev, trade_id: paramTradeId },
      );
      setAppliedFilters((prev) =>
        prev.trade_id === paramTradeId ? prev : { ...prev, trade_id: paramTradeId },
      );
      setPage(1);
    }

    const paramTraceId = (searchParams.get('trace_id') ?? '').trim();
    if (paramTraceId) {
      setSelectedTraceId(paramTraceId);
      setDrawerOpened(true);
    }
  }, [searchParams]);

  // Match initialItem for ?trace_id= once items arrive
  useEffect(() => {
    if (!selectedTraceId) {
      return;
    }
    const found = items.find((r) => r.trace_id === selectedTraceId);
    if (found && selectedItem?.trace_id !== found.trace_id) {
      setSelectedItem(found);
    }
  }, [items, selectedItem?.trace_id, selectedTraceId]);

  // Reset seen traces on bot switch
  useEffect(() => {
    seenTracesRef.current = new Set();
    hasHydratedRef.current = false;
    clearAll();
  }, [activeBotId, clearAll]);

  const loadLogs = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!activeBotId) {
        return;
      }
      if (!opts?.silent) {
        setLoading(true);
      }
      setError(null);

      const query: AuditLogQuery = {
        pair: appliedFilters.pair.trim() || undefined,
        action: appliedFilters.action || undefined,
        error_class: appliedFilters.error_class || undefined,
        gate_outcome: appliedFilters.gate_outcome || undefined,
        prompt_hash: appliedFilters.prompt_hash.trim() || undefined,
        trade_id:
          typeof appliedFilters.trade_id === 'number' && Number.isFinite(appliedFilters.trade_id)
            ? appliedFilters.trade_id
            : undefined,
        run_id: appliedFilters.run_id.trim() || undefined,
        role: appliedFilters.role || undefined,
        quant_strategy: appliedFilters.quant_strategy.trim() || undefined,
        human_decision: appliedFilters.human_decision || undefined,
        limit: pageSize,
        offset: (page - 1) * pageSize,
      };

      const resourceKey = `llm-logs:${activeBotId}`;
      try {
        await resourceCoordinator.run(
          resourceKey,
          activeBotId,
          (signal) => llmApi.listLogs(activeBotId, query, { signal }),
          (data) => {
            if (hasHydratedRef.current) {
              for (const row of data.items) {
                if (!seenTracesRef.current.has(row.trace_id)) {
                  const polarity =
                    row.error_class !== 'NONE'
                      ? 'loss'
                      : row.action === 'long'
                        ? 'gain'
                        : 'neutral';
                  triggerImpact(row.trace_id, polarity);
                }
              }
            }
            for (const row of data.items) {
              seenTracesRef.current.add(row.trace_id);
            }
            hasHydratedRef.current = true;
            setTotal(data.total);
            setItems(data.items);
          },
          () => useBotStore.getState().activeBotId,
        );
      } catch (err) {
        if (!isAbortError(err)) {
          setError(extractApiError(err, t('common.unknownError')));
        }
      } finally {
        if (!opts?.silent) {
          setLoading(false);
        }
      }
    },
    [activeBotId, appliedFilters, page, pageSize, t, triggerImpact],
  );

  const handleRefreshAll = useCallback(
    async (silent = false) => {
      if (!activeBotId) {
        return;
      }
      await Promise.all([fetchStatus(activeBotId), loadLogs({ silent })]);
    },
    [activeBotId, fetchStatus, loadLogs],
  );

  useEffect(() => {
    void handleRefreshAll(false);
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-logs:${activeBotId}`);
      }
    };
  }, [activeBotId, handleRefreshAll]);

  // 10s auto-refresh timer (Principle #9 Liveness)
  useEffect(() => {
    if (!activeBotId || !autoRefresh) {
      return;
    }
    const timer = setInterval(() => {
      void handleRefreshAll(true);
    }, 10_000);
    return () => clearInterval(timer);
  }, [activeBotId, autoRefresh, handleRefreshAll]);

  const handleApplyFilters = () => {
    setPage(1);
    setAppliedFilters({ ...draftFilters });
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('tradeId');
    if (typeof draftFilters.trade_id === 'number' && Number.isFinite(draftFilters.trade_id)) {
      nextParams.set('trade_id', String(draftFilters.trade_id));
    } else {
      nextParams.delete('trade_id');
    }
    setSearchParams(nextParams, { replace: true });
  };

  const handleResetFilters = () => {
    setDraftFilters(EMPTY_FILTERS);
    setAppliedFilters(EMPTY_FILTERS);
    setPage(1);
    const nextParams = new URLSearchParams(searchParams);
    nextParams.delete('trade_id');
    nextParams.delete('tradeId');
    setSearchParams(nextParams, { replace: true });
  };

  const handleCloseDrawer = () => {
    setDrawerOpened(false);
    setSelectedTraceId(null);
    setSelectedItem(null);
    if (searchParams.has('trace_id')) {
      const nextParams = new URLSearchParams(searchParams);
      nextParams.delete('trace_id');
      setSearchParams(nextParams, { replace: true });
    }
  };

  const totalPages = Math.max(1, Math.ceil(total / pageSize));

  const errorCountBadges = useMemo(() => {
    if (!status?.error_counts_1h) {
      return [];
    }
    return Object.entries(status.error_counts_1h).filter(([, count]) => count > 0);
  }, [status]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="md" miw={0} data-testid="llm-logs-page">
      <LlmPreflightHeader />

      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Title order={3}>{t('logs.title')}</Title>
        <Group gap="sm" wrap="wrap">
          <Switch
            size="xs"
            label={t('logs.autoRefreshLabel')}
            checked={autoRefresh}
            onChange={(e) => setAutoRefresh(e.currentTarget.checked)}
            data-testid="llm-logs-autorefresh-switch"
          />
          <Button
            size="xs"
            variant="default"
            leftSection={<IconRefresh size={14} />}
            loading={loading}
            onClick={() => void handleRefreshAll(false)}
          >
            {t('common.refresh')}
          </Button>
        </Group>
      </Group>

      {/* Top Health KPI Cards */}
      <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
        <Card withBorder radius="md" p="sm" miw={0}>
          <Stack gap={6} miw={0}>
            <Text size="xs" fw={600} c="dimmed" truncate="end">
              {t('logs.kpi.circuitTitle')}
            </Text>
            <Group gap="xs" wrap="wrap">
              <Badge
                color={circuitBadgeColor(status?.circuit_state)}
                variant="filled"
                size="sm"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                data-testid="llm-circuit-badge"
              >
                {status?.circuit_state
                  ? t(`circuitStates.${status.circuit_state}`, {
                      defaultValue: status.circuit_state,
                    })
                  : '—'}
              </Badge>
              <Badge
                size="xs"
                variant="light"
                color={status?.runtime_attached ? 'teal' : 'gray'}
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {status?.runtime_attached
                  ? t('logs.kpi.runtimeAttached')
                  : t('logs.kpi.runtimeStandalone')}
              </Badge>
            </Group>
            <Text size="xs" c="dimmed" truncate="end">
              {status && !status.enabled
                ? t('logs.kpi.llmDisabled')
                : t('logs.kpi.consecutiveFailures', {
                    count: status?.consecutive_failures ?? 0,
                  })}
            </Text>
          </Stack>
        </Card>

        <Card withBorder radius="md" p="sm" miw={0}>
          <Stack gap={6} miw={0}>
            <Text size="xs" fw={600} c="dimmed" truncate="end">
              {t('logs.kpi.activeTargetTitle')}
            </Text>
            {status?.active_provider ? (
              <Stack gap={2} miw={0}>
                <Tooltip label={status.active_provider.name}>
                  <Text size="sm" fw={600} truncate="end">
                    {status.active_provider.name}
                  </Text>
                </Tooltip>
                <Tooltip label={status.active_provider.model}>
                  <Text size="xs" c="dimmed" ff="monospace" truncate="end">
                    {status.active_provider.model}
                  </Text>
                </Tooltip>
              </Stack>
            ) : (
              <Text size="xs" c="dimmed">
                {t('logs.kpi.noActiveProvider')}
              </Text>
            )}
            {status?.active_prompt ? (
              <Group gap={6} wrap="nowrap" miw={0}>
                <Tooltip
                  label={`${status.active_prompt.profile}@${status.active_prompt.version}`}
                >
                  <Text size="xs" truncate="end" miw={0}>
                    {status.active_prompt.profile}@{status.active_prompt.version}
                  </Text>
                </Tooltip>
                <Code>{shortHash(status.active_prompt.prompt_hash, 8)}</Code>
                <CopyButton value={status.active_prompt.prompt_hash} timeout={1500}>
                  {({ copied, copy }) => (
                    <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                      <ActionIcon size="xs" variant="subtle" onClick={copy} aria-label={t('common.copy')}>
                        {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                      </ActionIcon>
                    </Tooltip>
                  )}
                </CopyButton>
              </Group>
            ) : (
              <Text size="xs" c="dimmed">
                {t('logs.kpi.noActivePrompt')}
              </Text>
            )}
          </Stack>
        </Card>

        <Card withBorder radius="md" p="sm" miw={0}>
          <Stack gap={6} miw={0}>
            <Text size="xs" fw={600} c="dimmed" truncate="end">
              {t('logs.kpi.latencyTitle')}
            </Text>
            <Group gap="md" wrap="nowrap">
              <Stack gap={0} miw={0}>
                <Text size="xs" c="dimmed">
                  {t('logs.kpi.p50')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {formatNullableMs(status?.latency_p50_ms)}
                </Text>
              </Stack>
              <Stack gap={0} miw={0}>
                <Text size="xs" c="dimmed">
                  {t('logs.kpi.p95')}
                </Text>
                <Text size="lg" fw={700} ff="monospace">
                  {formatNullableMs(status?.latency_p95_ms)}
                </Text>
              </Stack>
            </Group>
          </Stack>
        </Card>

        <Card withBorder radius="md" p="sm" miw={0}>
          <Stack gap={6} miw={0}>
            <Text size="xs" fw={600} c="dimmed" truncate="end">
              {t('logs.kpi.errorRateTitle')}
            </Text>
            <Group justify="space-between" align="baseline" wrap="nowrap">
              <Text size="lg" fw={700} ff="monospace">
                {formatNullablePercent(
                  status && status.total_requests_1h > 0 ? status.error_rate_1h : null,
                  { isRatio: true, decimals: 1 },
                )}
              </Text>
              <Text size="xs" c="dimmed">
                {t('logs.kpi.requestsCount', { count: status?.total_requests_1h ?? 0 })}
              </Text>
            </Group>
            {errorCountBadges.length > 0 ? (
              <Group gap={4} wrap="wrap">
                {errorCountBadges.slice(0, 4).map(([cls, count]) => (
                  <Badge
                    key={cls}
                    size="xs"
                    variant="light"
                    color={errorBadgeColor(cls)}
                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                  >
                    {cls}: {count}
                  </Badge>
                ))}
              </Group>
            ) : null}
          </Stack>
        </Card>
      </SimpleGrid>

      {/* Per-Pair TTL Freshness Table */}
      <Card withBorder radius="md" p="sm" miw={0}>
        <Stack gap="xs" miw={0}>
          <Group justify="space-between" wrap="nowrap">
            <Title order={5}>{t('logs.freshness.title')}</Title>
            <Badge
              size="xs"
              variant="light"
              color="gray"
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {status?.pair_freshness.length ?? 0}
            </Badge>
          </Group>
          {!status || status.pair_freshness.length === 0 ? (
            <Text size="xs" c="dimmed">
              {t('logs.freshness.empty')}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={660}>
              <Table verticalSpacing="xs" highlightOnHover>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.pair')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.action')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.confidence')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.ageSecs')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.actionable')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.errorClass')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.freshness.lastCandle')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {status.pair_freshness.map((pf) => (
                    <Table.Tr key={pf.pair}>
                      <Table.Td>
                        <Text size="xs" fw={600} style={{ whiteSpace: 'nowrap' }}>
                          {pf.pair}
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          color={actionBadgeColor(pf.action)}
                          variant="light"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {pf.action.toUpperCase()}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Text size="xs" ff="monospace">
                          {formatNullablePercent(pf.confidence, { isRatio: true, decimals: 1 })}
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Text size="xs" ff="monospace">
                          {pf.age_secs.toFixed(1)}s
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          color={pf.is_actionable ? 'teal' : 'gray'}
                          variant="light"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {pf.is_actionable ? t('common.yes') : t('common.no')}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          color={errorBadgeColor(pf.error_class)}
                          variant="light"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {pf.error_class}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Text size="xs" c="dimmed" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
                          {formatUtcTimestamp(pf.last_candle_ts)}
                        </Text>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          )}
        </Stack>
      </Card>

      {/* Filter Bar (including run_id, role, quant_strategy, human_decision) */}
      <Card withBorder radius="md" p="sm" miw={0}>
        <Stack gap="xs">
          <SimpleGrid cols={{ base: 1, sm: 2, md: 3, lg: 5 }} spacing="xs">
            <TextInput
              size="xs"
              label={t('logs.filters.pair')}
              placeholder={t('logs.filters.pairPlaceholder')}
              value={draftFilters.pair}
              onChange={(e) => setDraftFilters((f) => ({ ...f, pair: e.currentTarget.value }))}
            />
            <TextInput
              size="xs"
              label={t('logs.filters.runId')}
              placeholder={t('logs.filters.runIdPlaceholder')}
              value={draftFilters.run_id}
              onChange={(e) => setDraftFilters((f) => ({ ...f, run_id: e.currentTarget.value }))}
              data-testid="llm-logs-run-id-filter"
            />
            <Select
              size="xs"
              label={t('logs.filters.role')}
              placeholder={t('common.all')}
              clearable
              data={LLM_ROLES.map((r) => ({ value: r, label: t(`roles.${r}`) }))}
              value={draftFilters.role}
              onChange={(v) => setDraftFilters((f) => ({ ...f, role: v }))}
              data-testid="llm-logs-role-filter"
            />
            <TextInput
              size="xs"
              label={t('logs.filters.quantStrategy')}
              placeholder={t('logs.filters.quantStrategyPlaceholder')}
              value={draftFilters.quant_strategy}
              onChange={(e) =>
                setDraftFilters((f) => ({ ...f, quant_strategy: e.currentTarget.value }))
              }
              data-testid="llm-logs-strategy-filter"
            />
            <Select
              size="xs"
              label={t('logs.filters.humanDecision')}
              placeholder={t('common.all')}
              clearable
              data={HUMAN_DECISIONS.map((h) => ({
                value: h,
                label: t(`logs.humanDecisions.${h}`),
              }))}
              value={draftFilters.human_decision}
              onChange={(v) => setDraftFilters((f) => ({ ...f, human_decision: v }))}
              data-testid="llm-logs-human-decision-filter"
            />
            <Select
              size="xs"
              label={t('logs.filters.action')}
              placeholder={t('common.all')}
              clearable
              data={LLM_ACTIONS.map((a) => ({ value: a, label: t(`actions.${a}`) }))}
              value={draftFilters.action}
              onChange={(v) => setDraftFilters((f) => ({ ...f, action: v }))}
            />
            <Select
              size="xs"
              label={t('logs.filters.errorClass')}
              placeholder={t('common.all')}
              clearable
              searchable
              data={LLM_ERROR_CLASSES.map((e) => ({ value: e, label: e }))}
              value={draftFilters.error_class}
              onChange={(v) => setDraftFilters((f) => ({ ...f, error_class: v }))}
            />
            <Select
              size="xs"
              label={t('logs.filters.gateOutcome')}
              placeholder={t('common.all')}
              clearable
              data={LLM_GATE_OUTCOMES.map((g) => ({ value: g, label: t(`gateOutcomes.${g}`) }))}
              value={draftFilters.gate_outcome}
              onChange={(v) => setDraftFilters((f) => ({ ...f, gate_outcome: v }))}
            />
            <TextInput
              size="xs"
              label={t('logs.filters.promptHash')}
              placeholder={t('logs.filters.promptHashPlaceholder')}
              value={draftFilters.prompt_hash}
              onChange={(e) =>
                setDraftFilters((f) => ({ ...f, prompt_hash: e.currentTarget.value }))
              }
            />
            <NumberInput
              size="xs"
              label={t('logs.filters.tradeId')}
              placeholder={t('logs.filters.tradeIdPlaceholder')}
              min={1}
              hideControls
              value={draftFilters.trade_id}
              onChange={(v) =>
                setDraftFilters((f) => ({
                  ...f,
                  trade_id: typeof v === 'number' ? v : '',
                }))
              }
              data-testid="llm-logs-trade-id-filter"
            />
          </SimpleGrid>

          <Group justify="flex-end" gap="xs">
            <Button
              size="xs"
              variant="default"
              leftSection={<IconRotateClockwise size={14} />}
              onClick={handleResetFilters}
            >
              {t('common.reset')}
            </Button>
            <Button
              size="xs"
              leftSection={<IconFilter size={14} />}
              onClick={handleApplyFilters}
              data-testid="llm-logs-apply-filters-btn"
            >
              {t('common.apply')}
            </Button>
          </Group>
        </Stack>
      </Card>

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      {/* Server-Paginated Audit Log Table */}
      <Card withBorder radius="md" p="sm" miw={0}>
        {showSkeleton ? (
          <Stack gap="xs" p="xs">
            <Skeleton height={34} />
            <Skeleton height={34} />
            <Skeleton height={34} />
            <Skeleton height={34} />
          </Stack>
        ) : items.length === 0 ? (
          <Text size="sm" c="dimmed" ta="center" py="lg">
            {t('logs.table.empty')}
          </Text>
        ) : (
          <Stack gap="sm" miw={0}>
            <Table.ScrollContainer minWidth={820}>
              <Table striped highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.time')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.pair')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.role')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.runId')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.action')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.confidence')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.latency')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('logs.table.status')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {items.map((row) => {
                    const impactBg = getImpactBg(row.trace_id, colorScheme);
                    const hasError = row.error_class !== 'NONE';
                    const isCritic = row.role === 'critic';
                    return (
                      <Table.Tr
                        key={row.trace_id}
                        bg={impactBg}
                        style={{ cursor: 'pointer' }}
                        onClick={() => {
                          setSelectedItem(row);
                          setSelectedTraceId(row.trace_id);
                          setDrawerOpened(true);
                        }}
                        data-testid={`llm-log-row-${row.trace_id}`}
                      >
                        <Table.Td>
                          <Text size="xs" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
                            {formatUtcTimestamp(row.ts_utc)}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Group gap={6} wrap="nowrap">
                            <Text size="xs" fw={600} style={{ whiteSpace: 'nowrap' }}>
                              {row.pair}
                            </Text>
                            <Badge
                              size="xs"
                              variant="outline"
                              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            >
                              {row.timeframe}
                            </Badge>
                          </Group>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            color={isCritic ? 'violet' : 'blue'}
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          >
                            {t(`roles.${row.role || 'reviewer'}`, {
                              defaultValue: row.role || 'reviewer',
                            })}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Text size="xs" ff="monospace" c="dimmed">
                            {row.run_id ? shortHash(row.run_id, 8) : '—'}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          {isCritic && row.veto !== null ? (
                            <Badge
                              size="xs"
                              color={row.veto ? 'red' : 'teal'}
                              variant="filled"
                              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            >
                              {row.veto ? t('logs.vetoYes') : t('logs.vetoNo')}
                            </Badge>
                          ) : (
                            <Badge
                              size="xs"
                              color={actionBadgeColor(row.action)}
                              variant="filled"
                              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                            >
                              {row.action.toUpperCase()}
                            </Badge>
                          )}
                        </Table.Td>
                        <Table.Td>
                          <Group gap={6} wrap="nowrap" w={92}>
                            <Progress
                              value={Math.max(0, Math.min(100, row.confidence * 100))}
                              size="xs"
                              style={{ flex: 1 }}
                              color={row.confidence >= 0.65 ? 'teal' : 'blue'}
                            />
                            <Text size="xs" ff="monospace">
                              {Math.round(row.confidence * 100)}%
                            </Text>
                          </Group>
                        </Table.Td>
                        <Table.Td>
                          <Text size="xs" ff="monospace" style={{ whiteSpace: 'nowrap' }}>
                            {formatNullableMs(row.total_ms)}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Group gap={4} wrap="nowrap">
                            {hasError ? (
                              <Badge
                                size="xs"
                                variant="light"
                                color={errorBadgeColor(row.error_class)}
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {row.error_class}
                              </Badge>
                            ) : (
                              <Badge
                                size="xs"
                                variant="light"
                                color={gateOutcomeBadgeColor(row.gate_outcome)}
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {row.gate_outcome}
                              </Badge>
                            )}
                            {row.execution_status === 'cancelled_early' ? (
                              <Badge
                                size="xs"
                                variant="outline"
                                color="orange"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {t('logs.executionStatuses.cancelled_early')}
                              </Badge>
                            ) : null}
                            {row.is_truncated ? (
                              <Badge
                                size="xs"
                                variant="outline"
                                color="yellow"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {t('logs.table.truncated')}
                              </Badge>
                            ) : null}
                            {row.linked_trade_id !== null ? (
                              <Badge
                                size="xs"
                                variant="outline"
                                color="blue"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                #{row.linked_trade_id}
                              </Badge>
                            ) : null}
                          </Group>
                        </Table.Td>
                      </Table.Tr>
                    );
                  })}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>

            <Group justify="space-between" align="center" wrap="wrap" gap="sm">
              <Group gap="xs" wrap="nowrap">
                <Text size="xs" c="dimmed">
                  {t('common.paginationSummary', { total, page, pages: totalPages })}
                </Text>
                <Select
                  size="xs"
                  w={84}
                  allowDeselect={false}
                  value={String(pageSize)}
                  onChange={(v) => {
                    const nextSize = Number(v || 50);
                    setPageSize(nextSize);
                    setPage(1);
                  }}
                  data={[
                    { value: '25', label: '25' },
                    { value: '50', label: '50' },
                    { value: '100', label: '100' },
                  ]}
                />
              </Group>
              <Pagination
                size="sm"
                total={totalPages}
                value={page}
                onChange={setPage}
                withEdges
              />
            </Group>
          </Stack>
        )}
      </Card>

      <DecisionCardDrawer
        opened={drawerOpened}
        onClose={handleCloseDrawer}
        botId={activeBotId}
        traceId={selectedTraceId}
        initialItem={selectedItem}
      />
    </Stack>
  );
}
