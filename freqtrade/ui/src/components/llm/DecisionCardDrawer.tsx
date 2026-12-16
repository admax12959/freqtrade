import { useEffect, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  Accordion,
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  CopyButton,
  Drawer,
  Group,
  List,
  Progress,
  ScrollArea,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Tooltip,
} from '@mantine/core';
import {
  IconAlertTriangle,
  IconCheck,
  IconCopy,
  IconExternalLink,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { llmApi } from '@/core/api/llmApi';
import type { AuditLogDetailOut, AuditLogItemOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableMs,
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import {
  actionBadgeColor,
  errorBadgeColor,
  extractApiError,
  formatUtcTimestamp,
  gateOutcomeBadgeColor,
  isAbortError,
  shortHash,
} from './formatters';

export interface DecisionCardDrawerProps {
  opened: boolean;
  onClose: () => void;
  botId: string | null;
  traceId: string | null;
  initialItem?: AuditLogItemOut | null;
}

interface CouncilPairState {
  reviewer: AuditLogItemOut | AuditLogDetailOut | null;
  critic: AuditLogItemOut | AuditLogDetailOut | null;
}

function CopyableCodeBlock({
  label,
  value,
  emptyLabel,
  copyLabel,
  copiedLabel,
}: {
  label: string;
  value: string;
  emptyLabel: string;
  copyLabel: string;
  copiedLabel: string;
}) {
  const hasValue = Boolean(value && value.trim().length > 0);
  return (
    <Stack gap={4} miw={0}>
      <Group justify="space-between" wrap="nowrap">
        <Text size="xs" fw={600} c="dimmed">
          {label}
        </Text>
        {hasValue ? (
          <CopyButton value={value} timeout={1500}>
            {({ copied, copy }) => (
              <Tooltip label={copied ? copiedLabel : copyLabel}>
                <ActionIcon size="xs" variant="subtle" onClick={copy} aria-label={copyLabel}>
                  {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                </ActionIcon>
              </Tooltip>
            )}
          </CopyButton>
        ) : null}
      </Group>
      {hasValue ? (
        <ScrollArea.Autosize mah={240} type="auto">
          <Code block>{value}</Code>
        </ScrollArea.Autosize>
      ) : (
        <Text size="xs" c="dimmed">
          {emptyLabel}
        </Text>
      )}
    </Stack>
  );
}

function getParsedDecision(
  row: AuditLogItemOut | AuditLogDetailOut | null,
): Record<string, unknown> | null {
  if (!row || !('parsed_decision' in row)) {
    return null;
  }
  return row.parsed_decision ?? null;
}

export function DecisionCardDrawer({
  opened,
  onClose,
  botId,
  traceId,
  initialItem = null,
}: DecisionCardDrawerProps) {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();

  const [detail, setDetail] = useState<AuditLogDetailOut | null>(null);
  const [councilPair, setCouncilPair] = useState<CouncilPairState>({
    reviewer: null,
    critic: null,
  });
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const showSkeleton = useDelayedBusy(loading);

  useEffect(() => {
    if (!opened || !botId || !traceId) {
      setDetail(null);
      setCouncilPair({ reviewer: null, critic: null });
      setError(null);
      setLoading(false);
      return;
    }

    const resourceKey = `llm-log-detail:${botId}`;
    let active = true;
    setLoading(true);
    setError(null);
    setDetail(null);
    setCouncilPair({ reviewer: null, critic: null });

    void resourceCoordinator
      .run(
        resourceKey,
        botId,
        (signal) => llmApi.getLogDetail(botId, traceId, { signal }),
        (data) => {
          if (active) {
            setDetail(data);
          }
        },
      )
      .catch((err) => {
        if (!active || isAbortError(err)) {
          return;
        }
        setError(extractApiError(err, t('drawer.loadError')));
      })
      .finally(() => {
        if (active) {
          setLoading(false);
        }
      });

    return () => {
      active = false;
      resourceCoordinator.abort(resourceKey);
    };
  }, [opened, botId, traceId, t]);

  const summary: AuditLogItemOut | null = detail ?? initialItem;
  const activeRunId = summary?.run_id ?? null;

  // Fetch council siblings when run_id is present so Reviewer & Critic vote cards render side-by-side
  useEffect(() => {
    if (!opened || !botId || !activeRunId) {
      setCouncilPair({ reviewer: null, critic: null });
      return;
    }

    const controller = new AbortController();
    let active = true;

    void llmApi
      .listLogs(botId, { run_id: activeRunId, limit: 10, offset: 0 }, { signal: controller.signal })
      .then(async (resp) => {
        if (!active) {
          return;
        }
        const reviewerRow = resp.items.find((item) => item.role === 'reviewer') ?? null;
        const criticRow = resp.items.find((item) => item.role === 'critic') ?? null;
        if (!reviewerRow || !criticRow) {
          setCouncilPair({ reviewer: null, critic: null });
          return;
        }

        const [reviewerDetail, criticDetail] = await Promise.all([
          detail && detail.trace_id === reviewerRow.trace_id
            ? Promise.resolve(detail)
            : llmApi
                .getLogDetail(botId, reviewerRow.trace_id, { signal: controller.signal })
                .catch(() => reviewerRow),
          detail && detail.trace_id === criticRow.trace_id
            ? Promise.resolve(detail)
            : llmApi
                .getLogDetail(botId, criticRow.trace_id, { signal: controller.signal })
                .catch(() => criticRow),
        ]);

        if (active) {
          setCouncilPair({ reviewer: reviewerDetail, critic: criticDetail });
        }
      })
      .catch(() => {
        if (active) {
          setCouncilPair({ reviewer: null, critic: null });
        }
      });

    return () => {
      active = false;
      controller.abort();
    };
  }, [opened, botId, activeRunId, detail]);

  const confidencePct = summary ? Math.max(0, Math.min(100, summary.confidence * 100)) : 0;
  const riskScalePct = summary ? Math.max(0, Math.min(100, summary.risk_scale * 100)) : 0;

  const reasonText =
    detail?.parsed_decision && typeof detail.parsed_decision.reason === 'string'
      ? detail.parsed_decision.reason
      : null;

  const totalStageMs = detail
    ? Math.max(detail.total_ms, detail.queue_wait_ms + detail.http_ms + detail.parse_ms)
    : 0;
  const queuePct = detail ? (safeRatio(detail.queue_wait_ms, totalStageMs) ?? 0) * 100 : 0;
  const httpPct = detail ? (safeRatio(detail.http_ms, totalStageMs) ?? 0) * 100 : 0;
  const parsePct = detail ? (safeRatio(detail.parse_ms, totalStageMs) ?? 0) * 100 : 0;

  const hasCouncilPair = Boolean(councilPair.reviewer && councilPair.critic);
  const reviewerParsed = getParsedDecision(councilPair.reviewer);
  const criticParsed = getParsedDecision(councilPair.critic);
  const reviewerReason =
    reviewerParsed && typeof reviewerParsed.reason === 'string' ? reviewerParsed.reason : null;
  const criticReasonCode =
    criticParsed && typeof criticParsed.reason_code === 'string' ? criticParsed.reason_code : null;
  const criticFalsifiers =
    criticParsed && Array.isArray(criticParsed.thesis_falsifiers)
      ? criticParsed.thesis_falsifiers.filter((f): f is string => typeof f === 'string')
      : [];

  return (
    <Drawer
      opened={opened}
      onClose={onClose}
      position="right"
      size="xl"
      title={
        <Group gap="xs" wrap="nowrap" miw={0}>
          <Text fw={700} truncate="end">
            {t('drawer.title')}
          </Text>
          {summary ? (
            <Badge
              color={actionBadgeColor(summary.action)}
              variant="filled"
              size="sm"
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {t(`actions.${summary.action}`, { defaultValue: summary.action.toUpperCase() })}
            </Badge>
          ) : null}
          {summary?.role ? (
            <Badge
              color={summary.role === 'critic' ? 'violet' : 'blue'}
              variant="light"
              size="sm"
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {t(`roles.${summary.role}`, { defaultValue: summary.role })}
            </Badge>
          ) : null}
        </Group>
      }
      data-testid="decision-card-drawer"
    >
      <Stack gap="md" miw={0}>
        {error ? (
          <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
            <Text size="sm">{error}</Text>
          </Alert>
        ) : null}

        {/* Tier 1: Headline Decision */}
        {summary ? (
          <Card withBorder radius="md" p="md">
            <Stack gap="sm" miw={0}>
              <Group justify="space-between" wrap="wrap" gap="xs">
                <Group gap="xs" wrap="wrap" miw={0}>
                  <Text fw={700} size="lg">
                    {summary.pair}
                  </Text>
                  <Badge variant="outline" size="sm" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                    {summary.timeframe}
                  </Badge>
                  <Badge
                    color={gateOutcomeBadgeColor(summary.gate_outcome)}
                    variant="light"
                    size="sm"
                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                  >
                    {t(`gateOutcomes.${summary.gate_outcome}`, {
                      defaultValue: summary.gate_outcome,
                    })}
                  </Badge>
                  <Badge
                    color={errorBadgeColor(summary.error_class)}
                    variant="light"
                    size="sm"
                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                  >
                    {summary.error_class}
                  </Badge>
                  {summary.execution_status ? (
                    <Badge
                      color={summary.execution_status === 'cancelled_early' ? 'orange' : 'teal'}
                      variant="outline"
                      size="sm"
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                      data-testid="decision-execution-status"
                    >
                      {t(`logs.executionStatuses.${summary.execution_status}`, {
                        defaultValue: summary.execution_status,
                      })}
                    </Badge>
                  ) : null}
                  {summary.is_truncated ? (
                    <Badge
                      color="yellow"
                      variant="filled"
                      size="sm"
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                      data-testid="decision-truncated-badge"
                    >
                      {t('drawer.truncatedBadge')}
                    </Badge>
                  ) : null}
                </Group>
                <Text size="xs" c="dimmed" ff="monospace">
                  {formatUtcTimestamp(summary.ts_utc)}
                </Text>
              </Group>

              <Group gap="md" wrap="wrap">
                <Group gap={6} wrap="nowrap">
                  <Text size="xs" c="dimmed">
                    {t('drawer.traceId')}:
                  </Text>
                  <Code>{shortHash(summary.trace_id, 12)}</Code>
                  <CopyButton value={summary.trace_id} timeout={1500}>
                    {({ copied, copy }) => (
                      <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                        <ActionIcon size="xs" variant="subtle" onClick={copy} aria-label={t('common.copy')}>
                          {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                        </ActionIcon>
                      </Tooltip>
                    )}
                  </CopyButton>
                </Group>
                {summary.run_id ? (
                  <Group gap={6} wrap="nowrap">
                    <Text size="xs" c="dimmed">
                      {t('drawer.runId')}:
                    </Text>
                    <Code data-testid="decision-run-id">{shortHash(summary.run_id, 12)}</Code>
                  </Group>
                ) : null}
                <Group gap={6} wrap="nowrap">
                  <Text size="xs" c="dimmed">
                    {t('drawer.promptHash')}:
                  </Text>
                  <Code>{shortHash(summary.prompt_hash, 8)}</Code>
                  <CopyButton value={summary.prompt_hash} timeout={1500}>
                    {({ copied, copy }) => (
                      <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                        <ActionIcon size="xs" variant="subtle" onClick={copy} aria-label={t('common.copy')}>
                          {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                        </ActionIcon>
                      </Tooltip>
                    )}
                  </CopyButton>
                </Group>
              </Group>

              <Group gap="md" wrap="wrap">
                {summary.quant_strategy ? (
                  <Group gap={6} wrap="nowrap">
                    <Text size="xs" c="dimmed">
                      {t('drawer.quantStrategy')}:
                    </Text>
                    <Text size="xs" fw={600} ff="monospace" data-testid="decision-strategy">
                      {summary.quant_strategy}
                    </Text>
                  </Group>
                ) : null}
                {summary.human_decision ? (
                  <Group gap={6} wrap="nowrap">
                    <Text size="xs" c="dimmed">
                      {t('drawer.humanDecision')}:
                    </Text>
                    <Badge
                      size="xs"
                      variant="light"
                      color={
                        summary.human_decision === 'approved'
                          ? 'green'
                          : summary.human_decision === 'rejected' ||
                              summary.human_decision === 'voided_by_halt'
                            ? 'red'
                            : summary.human_decision === 'pending'
                              ? 'yellow'
                              : 'gray'
                      }
                      data-testid="decision-human-decision"
                    >
                      {t(`logs.humanDecisions.${summary.human_decision}`, {
                        defaultValue: summary.human_decision,
                      })}
                    </Badge>
                  </Group>
                ) : null}
              </Group>

              <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                <Stack gap={4} miw={0}>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('drawer.confidence')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullablePercent(summary.confidence, { isRatio: true, decimals: 1 })}
                    </Text>
                  </Group>
                  <Progress
                    value={confidencePct}
                    color={confidencePct >= 65 ? 'teal' : confidencePct >= 40 ? 'yellow' : 'gray'}
                    size="sm"
                    radius="xl"
                  />
                </Stack>

                <Stack gap={4} miw={0}>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('drawer.riskScale')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullablePercent(summary.risk_scale, { isRatio: true, decimals: 1 })}
                    </Text>
                  </Group>
                  <Progress value={riskScalePct} color="blue" size="sm" radius="xl" />
                </Stack>
              </SimpleGrid>

              {reasonText ? (
                <Card withBorder radius="sm" p="xs">
                  <Text size="xs" fw={600} c="dimmed" mb={2}>
                    {t('drawer.reason')}
                  </Text>
                  <Text size="sm">{reasonText}</Text>
                </Card>
              ) : null}

              {summary.error_class !== 'NONE' ? (
                <Alert
                  color={errorBadgeColor(summary.error_class)}
                  variant="light"
                  icon={<IconAlertTriangle size={16} />}
                  title={t('drawer.errorAlertTitle', { errorClass: summary.error_class })}
                >
                  <Stack gap={4}>
                    {summary.http_status !== null ? (
                      <Badge
                        size="xs"
                        variant="outline"
                        color="red"
                        w="fit-content"
                        style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                      >
                        {t('drawer.httpStatus', { status: summary.http_status })}
                      </Badge>
                    ) : null}
                    {detail?.error_detail ? <Text size="xs">{detail.error_detail}</Text> : null}
                  </Stack>
                </Alert>
              ) : null}

              {summary.linked_trade_id !== null ? (
                <Group justify="flex-end">
                  <Button
                    size="xs"
                    variant="light"
                    rightSection={<IconExternalLink size={14} />}
                    onClick={() => {
                      onClose();
                      navigate(`/trade?tradeId=${summary.linked_trade_id}`);
                    }}
                    data-testid="decision-card-open-trade"
                  >
                    {t('drawer.openTradeButton', { tradeId: summary.linked_trade_id })}
                  </Button>
                </Group>
              ) : null}
            </Stack>
          </Card>
        ) : showSkeleton ? (
          <Stack gap="sm">
            <Skeleton height={120} radius="md" />
            <Skeleton height={160} radius="md" />
          </Stack>
        ) : null}

        {/* Side-by-Side Council Votes (when run_id has both Reviewer and Critic) */}
        {hasCouncilPair && councilPair.reviewer && councilPair.critic ? (
          <Stack gap="xs" miw={0} data-testid="council-votes-comparison">
            <Text size="xs" fw={700} c="dimmed">
              {t('logs.councilComparisonTitle')}
            </Text>
            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              {/* Reviewer Vote Card */}
              <Card withBorder radius="sm" p="sm" data-testid="council-reviewer-card">
                <Stack gap="xs">
                  <Group justify="space-between" wrap="nowrap">
                    <Badge size="xs" variant="light" color="blue">
                      {t('logs.reviewerCardTitle')}
                    </Badge>
                    <Badge
                      size="xs"
                      variant="filled"
                      color={actionBadgeColor(councilPair.reviewer.action)}
                    >
                      {councilPair.reviewer.action.toUpperCase()}
                    </Badge>
                  </Group>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('drawer.confidence')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullablePercent(councilPair.reviewer.confidence, {
                        isRatio: true,
                        decimals: 1,
                      })}
                    </Text>
                  </Group>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('drawer.riskScale')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullablePercent(councilPair.reviewer.risk_scale, {
                        isRatio: true,
                        decimals: 1,
                      })}
                    </Text>
                  </Group>
                  {reviewerReason ? (
                    <Text size="xs" c="dimmed">
                      {reviewerReason}
                    </Text>
                  ) : null}
                </Stack>
              </Card>

              {/* Critic Vote Card */}
              <Card withBorder radius="sm" p="sm" data-testid="council-critic-card">
                <Stack gap="xs">
                  <Group justify="space-between" wrap="nowrap">
                    <Badge size="xs" variant="light" color="violet">
                      {t('logs.criticCardTitle')}
                    </Badge>
                    <Badge
                      size="xs"
                      variant="filled"
                      color={councilPair.critic.veto ? 'red' : 'teal'}
                    >
                      {councilPair.critic.veto ? t('logs.vetoYes') : t('logs.vetoNo')}
                    </Badge>
                  </Group>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('drawer.confidence')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullablePercent(councilPair.critic.confidence, {
                        isRatio: true,
                        decimals: 1,
                      })}
                    </Text>
                  </Group>
                  <Group justify="space-between">
                    <Text size="xs" c="dimmed">
                      {t('logs.table.riskMultiplier')}
                    </Text>
                    <Text size="xs" fw={600} ff="monospace">
                      {formatNullableNumber(councilPair.critic.risk_multiplier, 2)}x
                    </Text>
                  </Group>
                  {criticReasonCode ? (
                    <Group justify="space-between" wrap="nowrap">
                      <Text size="xs" c="dimmed">
                        {t('logs.reasonCodeLabel')}
                      </Text>
                      <Code>{criticReasonCode}</Code>
                    </Group>
                  ) : null}
                  {criticFalsifiers.length > 0 ? (
                    <Stack gap={2}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('logs.thesisFalsifiersLabel')}
                      </Text>
                      <List size="xs" spacing={2}>
                        {criticFalsifiers.map((f, idx) => (
                          <List.Item key={idx}>{f}</List.Item>
                        ))}
                      </List>
                    </Stack>
                  ) : null}
                </Stack>
              </Card>
            </SimpleGrid>
          </Stack>
        ) : null}

        {/* Tier 2: Latency Breakdown & Metadata */}
        {showSkeleton && !detail ? (
          <Skeleton height={140} radius="md" />
        ) : detail ? (
          <>
            <Accordion variant="separated" defaultValue={['tier2']} multiple>
              <Accordion.Item value="tier2">
                <Accordion.Control>
                  <Group justify="space-between" pr="xs">
                    <Text size="sm" fw={600}>
                      {t('drawer.tier2Title')}
                    </Text>
                    <Text size="xs" c="dimmed" ff="monospace">
                      {formatNullableMs(detail.total_ms)}
                    </Text>
                  </Group>
                </Accordion.Control>
                <Accordion.Panel>
                  <Stack gap="sm" miw={0}>
                    <Stack gap={6}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('drawer.latencyBreakdown')}
                      </Text>
                      <Progress.Root size="md" radius="xl">
                        <Tooltip label={`${t('drawer.queueWaitMs')}: ${formatNullableMs(detail.queue_wait_ms)}`}>
                          <Progress.Section value={queuePct} color="blue" />
                        </Tooltip>
                        <Tooltip label={`${t('drawer.httpMs')}: ${formatNullableMs(detail.http_ms)}`}>
                          <Progress.Section value={httpPct} color="teal" />
                        </Tooltip>
                        <Tooltip label={`${t('drawer.parseMs')}: ${formatNullableMs(detail.parse_ms)}`}>
                          <Progress.Section value={parsePct} color="grape" />
                        </Tooltip>
                      </Progress.Root>
                      <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="xs">
                        <Card withBorder p="xs" radius="sm" miw={0}>
                          <Text size="xs" c="dimmed">
                            {t('drawer.queueWaitMs')}
                          </Text>
                          <Text size="sm" fw={600} ff="monospace">
                            {formatNullableMs(detail.queue_wait_ms)}
                          </Text>
                        </Card>
                        <Card withBorder p="xs" radius="sm" miw={0}>
                          <Text size="xs" c="dimmed">
                            {t('drawer.httpMs')}
                          </Text>
                          <Text size="sm" fw={600} ff="monospace">
                            {formatNullableMs(detail.http_ms)}
                          </Text>
                        </Card>
                        <Card withBorder p="xs" radius="sm" miw={0}>
                          <Text size="xs" c="dimmed">
                            {t('drawer.parseMs')}
                          </Text>
                          <Text size="sm" fw={600} ff="monospace">
                            {formatNullableMs(detail.parse_ms)}
                          </Text>
                        </Card>
                        <Card withBorder p="xs" radius="sm" miw={0}>
                          <Text size="xs" c="dimmed">
                            {t('drawer.totalMs')}
                          </Text>
                          <Text size="sm" fw={700} ff="monospace">
                            {formatNullableMs(detail.total_ms)}
                          </Text>
                        </Card>
                      </SimpleGrid>
                    </Stack>

                    <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="xs">
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.tokensLabel')}
                        </Text>
                        <Text size="xs" fw={600} ff="monospace">
                          {t('drawer.tokensDetail', {
                            prompt: detail.prompt_tokens,
                            completion: detail.completion_tokens,
                            total: detail.prompt_tokens + detail.completion_tokens,
                          })}
                        </Text>
                      </Stack>
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.refPrice')}
                        </Text>
                        <Text size="xs" fw={600} ff="monospace">
                          {formatNullableNumber(detail.ref_price, 6)}
                        </Text>
                      </Stack>
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.entryCandidate')} / {t('drawer.candidateSide')}
                        </Text>
                        <Text size="xs" fw={600}>
                          {detail.was_entry_candidate ? t('common.yes') : t('common.no')} /{' '}
                          {detail.candidate_side || '—'}
                        </Text>
                      </Stack>
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.providerId')}
                        </Text>
                        <Tooltip label={detail.provider_id}>
                          <Text size="xs" ff="monospace" truncate="end">
                            {detail.provider_id || '—'}
                          </Text>
                        </Tooltip>
                      </Stack>
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.promptVersionId')}
                        </Text>
                        <Tooltip label={detail.prompt_version_id}>
                          <Text size="xs" ff="monospace" truncate="end">
                            {detail.prompt_version_id || '—'}
                          </Text>
                        </Tooltip>
                      </Stack>
                      <Stack gap={2} miw={0}>
                        <Text size="xs" c="dimmed">
                          {t('drawer.gateOutcome')}
                        </Text>
                        <Badge
                          size="xs"
                          variant="light"
                          color={gateOutcomeBadgeColor(detail.gate_outcome)}
                          w="fit-content"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {t(`gateOutcomes.${detail.gate_outcome}`, {
                            defaultValue: detail.gate_outcome,
                          })}
                        </Badge>
                      </Stack>
                    </SimpleGrid>
                  </Stack>
                </Accordion.Panel>
              </Accordion.Item>
            </Accordion>

            {/* Tier 3: Collapsed by default */}
            <Accordion variant="separated" defaultValue={[]} multiple>
              <Accordion.Item value="tier3">
                <Accordion.Control>
                  <Text size="sm" fw={600}>
                    {t('drawer.tier3Title')}
                  </Text>
                </Accordion.Control>
                <Accordion.Panel>
                  <Stack gap="md" miw={0}>
                    <CopyableCodeBlock
                      label={t('drawer.renderedSystem')}
                      value={detail.rendered_system}
                      emptyLabel={t('drawer.emptyField')}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />
                    <CopyableCodeBlock
                      label={t('drawer.renderedUser')}
                      value={detail.rendered_user}
                      emptyLabel={t('drawer.emptyField')}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />
                    <CopyableCodeBlock
                      label={t('drawer.thinkingText')}
                      value={detail.thinking_text}
                      emptyLabel={t('drawer.emptyField')}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />
                    <CopyableCodeBlock
                      label={t('drawer.rawOutput')}
                      value={detail.raw_output}
                      emptyLabel={t('drawer.emptyField')}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                    />

                    <Stack gap={4} miw={0}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('drawer.parsedDecision')}
                      </Text>
                      {detail.parsed_decision ? (
                        <CodeHighlight
                          code={JSON.stringify(detail.parsed_decision, null, 2)}
                          language="json"
                          withBorder
                          radius="sm"
                          copyLabel={t('common.copy')}
                          copiedLabel={t('common.copied')}
                        />
                      ) : (
                        <Text size="xs" c="dimmed">
                          {t('drawer.emptyField')}
                        </Text>
                      )}
                    </Stack>

                    <Stack gap={4} miw={0}>
                      <Text size="xs" fw={600} c="dimmed">
                        {t('drawer.inputSnapshot')}
                      </Text>
                      {detail.input_snapshot && Object.keys(detail.input_snapshot).length > 0 ? (
                        <CodeHighlight
                          code={JSON.stringify(detail.input_snapshot, null, 2)}
                          language="json"
                          withBorder
                          radius="sm"
                          copyLabel={t('common.copy')}
                          copiedLabel={t('common.copied')}
                        />
                      ) : (
                        <Text size="xs" c="dimmed">
                          {t('drawer.emptyField')}
                        </Text>
                      )}
                    </Stack>
                  </Stack>
                </Accordion.Panel>
              </Accordion.Item>
            </Accordion>
          </>
        ) : null}
      </Stack>
    </Drawer>
  );
}
