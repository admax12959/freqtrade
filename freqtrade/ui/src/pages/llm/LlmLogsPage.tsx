import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Collapse,
  Group,
  NumberInput,
  Pagination,
  Paper,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Tooltip,
  UnstyledButton,
} from '@mantine/core';
import {
  IconAlertTriangle,
  IconChevronDown,
  IconChevronRight,
  IconEye,
  IconFilter,
  IconRefresh,
  IconRotateClockwise,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate, useSearchParams } from 'react-router-dom';
import {
  actionBadgeColor,
  circuitBadgeColor,
  errorBadgeColor,
  formatCircuitLabel,
  formatErrorClassLabel,
  formatGateOutcomeLabel,
  formatUtcTimestamp,
  gateOutcomeBadgeColor,
  isAbortError,
  isAuditError,
  LLM_ACTIONS,
  LLM_ERROR_CLASSES,
  LLM_GATE_OUTCOMES,
  shortHash,
} from '@/components/llm/formatters';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { llmApi } from '@/core/api/llmApi';
import type { AuditLogItemOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs, formatNullablePercent } from '@/core/state/selectors';
import { useCoyoteBoolean } from '@/core/timing/useCoyoteGrace';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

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

const HUMAN_DECISION_OPTIONS = [
  'none',
  'pending',
  'approved',
  'rejected',
  'expired',
  'voided_by_halt',
] as const;

function parseTradeIdParam(raw: string | null): number | '' {
  if (!raw) {
    return '';
  }
  const n = Number.parseInt(raw, 10);
  return Number.isFinite(n) && n > 0 ? n : '';
}

export function LlmLogsPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const botLlm = useLlmStore((s) => (activeBotId ? s.byBot[activeBotId] : undefined));
  const fetchStatus = useLlmStore((s) => s.fetchStatus);
  const status = botLlm?.status ?? null;

  const initialTradeId = parseTradeIdParam(
    searchParams.get('trade_id') ?? searchParams.get('tradeId'),
  );
  const deepLinkTraceId = searchParams.get('trace_id');

  const [draftFilters, setDraftFilters] = useState<LogFilters>(() => ({
    ...EMPTY_FILTERS,
    trade_id: initialTradeId,
  }));
  const [appliedFilters, setAppliedFilters] = useState<LogFilters>(() => ({
    ...EMPTY_FILTERS,
    trade_id: initialTradeId,
  }));
  const [moreFiltersOpen, setMoreFiltersOpen] = useState(Boolean(initialTradeId));
  const [freshnessOpen, setFreshnessOpen] = useState(false);

  const [items, setItems] = useState<AuditLogItemOut[]>([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const pageSize = 25;

  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [autoRefresh, setAutoRefresh] = useState(true);

  const showSkeleton = useCoyoteBoolean(loading && items.length === 0, 200);

  // Redirect legacy ?trace_id=... deep-links directly to dedicated detail page
  useEffect(() => {
    if (deepLinkTraceId && deepLinkTraceId.trim()) {
      navigate(`/llm/logs/${encodeURIComponent(deepLinkTraceId.trim())}`, { replace: true });
    }
  }, [deepLinkTraceId, navigate]);

  const loadLogs = useCallback(
    async (opts?: { silent?: boolean }) => {
      if (!activeBotId) {
        return;
      }
      if (!opts?.silent) {
        setLoading(true);
      }
      setError(null);
      const token = resourceCoordinator.begin(`llm-logs:${activeBotId}`, activeBotId);
      try {
        const res = await llmApi.listLogs(
          activeBotId,
          {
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
          },
          { signal: token.signal },
        );
        if (resourceCoordinator.isCurrent(token)) {
          setItems(res.items);
          setTotal(res.total);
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
    [activeBotId, appliedFilters, page, t],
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

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const pairFreshness = useMemo(() => status?.pair_freshness ?? [], [status?.pair_freshness]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  return (
    <Stack gap="lg" miw={0} data-testid="llm-logs-page">
      <LlmPageHeader
        title={t('logs.title')}
        actions={
          <>
            <Switch
              size="xs"
              label={t('logs.autoRefreshLabel')}
              checked={autoRefresh}
              onChange={(e) => setAutoRefresh(e.currentTarget.checked)}
              data-testid="llm-logs-autorefresh-switch"
            />
            <Button
              type="button"
              size="xs"
              variant="default"
              leftSection={<IconRefresh size={14} />}
              loading={loading}
              onClick={() => void handleRefreshAll(false)}
            >
              {t('common.refresh')}
            </Button>
          </>
        }
      />

      {/* Compact Single-Row Health Summary Strip */}
      <Paper withBorder radius="md" p="sm">
        <Stack gap="xs">
          <Group justify="space-between" align="center" wrap="wrap" gap="md">
            <Group gap="lg" wrap="wrap">
              <Group gap={6} wrap="nowrap">
                <Text size="xs" c="dimmed">
                  {t('logs.kpi.circuitTitle')}
                </Text>
                <Badge
                  color={circuitBadgeColor(status?.circuit_state)}
                  variant={status?.circuit_state === 'CLOSED' ? 'light' : 'filled'}
                  size="sm"
                  data-testid="llm-circuit-badge"
                >
                  {status?.circuit_state ? formatCircuitLabel(status.circuit_state, t) : '—'}
                </Badge>
              </Group>

              <Group gap={6} wrap="nowrap">
                <Text size="xs" c="dimmed">
                  P50 / P95
                </Text>
                <Text size="xs" fw={600} ff="monospace">
                  {formatNullableMs(status?.latency_p50_ms)} /{' '}
                  {formatNullableMs(status?.latency_p95_ms)}
                </Text>
              </Group>

              <Group gap={6} wrap="nowrap">
                <Text size="xs" c="dimmed">
                  {t('logs.kpi.errorRateTitle')}
                </Text>
                <Text size="xs" fw={600} ff="monospace">
                  {status?.total_requests_1h ?? 0} ·{' '}
                  {formatNullablePercent(status?.error_rate_1h ?? null, { isRatio: true })}
                </Text>
              </Group>
            </Group>

            {pairFreshness.length > 0 ? (
              <UnstyledButton
                type="button"
                onClick={() => setFreshnessOpen((o) => !o)}
                aria-expanded={freshnessOpen}
              >
                <Group gap={4}>
                  {freshnessOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                  <Text size="xs" c="dimmed">
                    {t('logs.freshness.title')} ({pairFreshness.length})
                  </Text>
                </Group>
              </UnstyledButton>
            ) : null}
          </Group>

          <Collapse in={freshnessOpen}>
            <Table.ScrollContainer minWidth={600} mt="xs">
              <Table verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th>{t('logs.freshness.pair')}</Table.Th>
                    <Table.Th>{t('logs.freshness.action')}</Table.Th>
                    <Table.Th>{t('logs.freshness.confidence')}</Table.Th>
                    <Table.Th>{t('logs.freshness.ageSecs')}</Table.Th>
                    <Table.Th>{t('logs.freshness.errorClass')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {pairFreshness.map((pf) => (
                    <Table.Tr key={pf.pair}>
                      <Table.Td ff="monospace">{pf.pair}</Table.Td>
                      <Table.Td>
                        <Badge size="xs" variant="light" color={actionBadgeColor(pf.action)}>
                          {pf.action}
                        </Badge>
                      </Table.Td>
                      <Table.Td ff="monospace">{(pf.confidence * 100).toFixed(0)}%</Table.Td>
                      <Table.Td ff="monospace">{pf.age_secs.toFixed(1)}s</Table.Td>
                      <Table.Td>
                        <Badge size="xs" variant="light" color={errorBadgeColor(pf.error_class)}>
                          {pf.error_class}
                        </Badge>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          </Collapse>
        </Stack>
      </Paper>

      {/* Progressive Filter Bar */}
      <Stack gap="xs">
        <Group align="flex-end" wrap="wrap" gap="xs">
          <TextInput
            size="xs"
            label={t('logs.filters.pair')}
            placeholder={t('logs.filters.pairPlaceholder')}
            value={draftFilters.pair}
            onChange={(e) => setDraftFilters((f) => ({ ...f, pair: e.currentTarget.value }))}
            style={{ minWidth: 160, flex: 1, maxWidth: 220 }}
          />
          <Select
            size="xs"
            label={t('logs.filters.role')}
            placeholder={t('common.all')}
            clearable
            w={130}
            data={[
              { value: 'reviewer', label: t('roles.reviewer') },
              { value: 'critic', label: t('roles.critic') },
            ]}
            value={draftFilters.role}
            onChange={(v) => setDraftFilters((f) => ({ ...f, role: v }))}
          />
          <Select
            size="xs"
            label={t('logs.filters.action')}
            placeholder={t('common.all')}
            clearable
            w={140}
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
            w={160}
            data={LLM_ERROR_CLASSES.map((c) => ({ value: c, label: c }))}
            value={draftFilters.error_class}
            onChange={(v) => setDraftFilters((f) => ({ ...f, error_class: v }))}
          />
          <Button
            type="button"
            size="xs"
            variant="subtle"
            color="gray"
            leftSection={
              moreFiltersOpen ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />
            }
            onClick={() => setMoreFiltersOpen((o) => !o)}
          >
            {t('logs.filters.moreFilters')}
          </Button>
          <Button
            type="button"
            size="xs"
            variant="default"
            leftSection={<IconRotateClockwise size={14} />}
            onClick={handleResetFilters}
          >
            {t('common.reset')}
          </Button>
          <Button
            type="button"
            size="xs"
            leftSection={<IconFilter size={14} />}
            onClick={handleApplyFilters}
          >
            {t('common.apply')}
          </Button>
        </Group>

        <Collapse in={moreFiltersOpen}>
          <SimpleGrid cols={{ base: 2, sm: 3, lg: 6 }} spacing="xs" pt="xs">
            <Select
              size="xs"
              label={t('logs.filters.gateOutcome')}
              placeholder={t('common.all')}
              clearable
              data={LLM_GATE_OUTCOMES.map((g) => ({ value: g, label: t(`gateOutcomes.${g}`) }))}
              value={draftFilters.gate_outcome}
              onChange={(v) => setDraftFilters((f) => ({ ...f, gate_outcome: v }))}
            />
            <Select
              size="xs"
              label={t('logs.filters.humanDecision')}
              placeholder={t('common.all')}
              clearable
              data={HUMAN_DECISION_OPTIONS.map((d) => ({
                value: d,
                label: t(`logs.humanDecisions.${d}`),
              }))}
              value={draftFilters.human_decision}
              onChange={(v) => setDraftFilters((f) => ({ ...f, human_decision: v }))}
            />
            <TextInput
              size="xs"
              label={t('logs.filters.runId')}
              placeholder={t('logs.filters.runIdPlaceholder')}
              value={draftFilters.run_id}
              onChange={(e) => setDraftFilters((f) => ({ ...f, run_id: e.currentTarget.value }))}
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
            <TextInput
              size="xs"
              label={t('logs.filters.quantStrategy')}
              placeholder={t('logs.filters.quantStrategyPlaceholder')}
              value={draftFilters.quant_strategy}
              onChange={(e) =>
                setDraftFilters((f) => ({ ...f, quant_strategy: e.currentTarget.value }))
              }
            />
            <NumberInput
              size="xs"
              label={t('logs.filters.tradeId')}
              placeholder={t('logs.filters.tradeIdPlaceholder')}
              min={1}
              value={draftFilters.trade_id}
              onChange={(v) =>
                setDraftFilters((f) => ({
                  ...f,
                  trade_id: typeof v === 'number' && Number.isFinite(v) ? v : '',
                }))
              }
            />
          </SimpleGrid>
        </Collapse>
      </Stack>

      {error ? (
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error}</Text>
        </Alert>
      ) : null}

      {/* Audit Log Table */}
      <Paper withBorder radius="md">
        {showSkeleton ? (
          <Stack gap="xs" p="md">
            <Skeleton height={36} />
            <Skeleton height={36} />
            <Skeleton height={36} />
          </Stack>
        ) : items.length === 0 ? (
          <Text size="sm" c="dimmed" ta="center" py="xl">
            {t('logs.table.empty')}
          </Text>
        ) : (
          <Table.ScrollContainer minWidth={880}>
            <Table highlightOnHover verticalSpacing="sm" horizontalSpacing="md">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th>{t('logs.table.time')}</Table.Th>
                  <Table.Th>{t('logs.table.pair')}</Table.Th>
                  <Table.Th>{t('logs.table.role')}</Table.Th>
                  <Table.Th>{t('logs.table.action')}</Table.Th>
                  <Table.Th>{t('logs.table.confidence')}</Table.Th>
                  <Table.Th>{t('logs.table.latency')}</Table.Th>
                  <Table.Th>{t('logs.table.status')}</Table.Th>
                  <Table.Th ta="right">{t('prompts.columns.actions')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {items.map((row) => {
                  const detailPath = `/llm/logs/${encodeURIComponent(row.trace_id)}`;
                  return (
                    <Table.Tr
                      key={row.trace_id}
                      data-testid={`log-row-${row.trace_id}`}
                      style={{ cursor: 'pointer' }}
                      onClick={() => navigate(detailPath)}
                    >
                      <Table.Td>
                        <Text size="xs" ff="monospace" c="dimmed">
                          {formatUtcTimestamp(row.ts_utc)}
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Stack gap={2}>
                          <Anchor
                            size="xs"
                            fw={600}
                            ff="monospace"
                            href={detailPath}
                            onClick={(e) => {
                              e.preventDefault();
                              e.stopPropagation();
                              navigate(detailPath);
                            }}
                          >
                            {row.pair}
                          </Anchor>
                          {row.run_id ? (
                            <Text size="xs" c="dimmed" ff="monospace">
                              run:{shortHash(row.run_id, 8)}
                            </Text>
                          ) : null}
                        </Stack>
                      </Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          variant="light"
                          color={row.role === 'critic' ? 'violet' : 'blue'}
                        >
                          {t(`roles.${row.role}`, { defaultValue: row.role })}
                        </Badge>
                      </Table.Td>
                      <Table.Td>
                        <Group gap={4} wrap="nowrap">
                          <Badge size="xs" variant="light" color={actionBadgeColor(row.action)}>
                            {row.action}
                          </Badge>
                          {row.role === 'critic' && isAuditError(row.error_class) ? (
                            <Badge
                              size="xs"
                              variant="light"
                              color="orange"
                              data-testid={`log-degraded-fallback-${row.trace_id}`}
                            >
                              {t('logs.degradedFallback')}
                            </Badge>
                          ) : row.role === 'critic' && row.veto !== null ? (
                            <Badge
                              size="xs"
                              variant={row.veto ? 'filled' : 'outline'}
                              color={row.veto ? 'red' : 'teal'}
                            >
                              {row.veto ? t('logs.vetoYes') : t('logs.vetoNo')}
                            </Badge>
                          ) : null}
                        </Group>
                      </Table.Td>
                      <Table.Td>
                        <Text size="xs" ff="monospace">
                          {(row.confidence * 100).toFixed(0)}%
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Text size="xs" ff="monospace">
                          {formatNullableMs(row.total_ms)}
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Group gap={4} wrap="wrap">
                          <Badge size="xs" variant="light" color={errorBadgeColor(row.error_class)}>
                            {formatErrorClassLabel(row.error_class, t)}
                          </Badge>
                          {row.gate_outcome && row.gate_outcome !== 'none' ? (
                            <Badge
                              size="xs"
                              variant="outline"
                              color={gateOutcomeBadgeColor(row.gate_outcome)}
                            >
                              {formatGateOutcomeLabel(row.gate_outcome, t)}
                            </Badge>
                          ) : null}
                          {row.is_truncated ? (
                            <Badge size="xs" variant="filled" color="orange">
                              {t('logs.table.truncated')}
                            </Badge>
                          ) : null}
                        </Group>
                      </Table.Td>
                      <Table.Td ta="right" onClick={(e) => e.stopPropagation()}>
                        <Tooltip label={t('common.viewDetail')}>
                          <ActionIcon
                            size="sm"
                            variant="subtle"
                            aria-label={t('common.viewDetail')}
                            onClick={() => navigate(detailPath)}
                            data-testid={`view-log-${row.trace_id}`}
                          >
                            <IconEye size={14} />
                          </ActionIcon>
                        </Tooltip>
                      </Table.Td>
                    </Table.Tr>
                  );
                })}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </Paper>

      {total > 0 ? (
        <Group justify="space-between" align="center" wrap="wrap">
          <Text size="xs" c="dimmed">
            {t('common.paginationSummary', { total, page, pages: totalPages })}
          </Text>
          <Pagination value={page} onChange={setPage} total={totalPages} size="sm" />
        </Group>
      ) : null}
    </Stack>
  );
}
