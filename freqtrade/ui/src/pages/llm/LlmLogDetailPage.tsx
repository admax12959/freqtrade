import { useCallback, useEffect, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  ActionIcon,
  Alert,
  Anchor,
  Badge,
  Button,
  Code,
  CopyButton,
  Divider,
  Group,
  List,
  Paper,
  Progress,
  ScrollArea,
  SimpleGrid,
  Skeleton,
  Stack,
  Tabs,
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
import { useNavigate, useParams } from 'react-router-dom';
import {
  actionBadgeColor,
  errorBadgeColor,
  formatErrorClassLabel,
  formatUtcTimestamp,
  gateOutcomeBadgeColor,
  isAbortError,
  isAuditError,
  shortHash,
} from '@/components/llm/formatters';
import { parseLlmStructuredError } from '@/components/llm/LlmErrorHelpers';
import { LlmPageHeader } from '@/components/llm/LlmPageHeader';
import { llmApi } from '@/core/api/llmApi';
import type { AuditLogDetailOut } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableMs } from '@/core/state/selectors';
import { useBotStore } from '@/store/botStore';

interface CouncilPairState {
  reviewer: AuditLogDetailOut | null;
  critic: AuditLogDetailOut | null;
}

function getParsedDecision(detail: AuditLogDetailOut | null): Record<string, unknown> {
  if (!detail?.parsed_decision || typeof detail.parsed_decision !== 'object') {
    return {};
  }
  return detail.parsed_decision;
}

export function LlmLogDetailPage() {
  const { t } = useTranslation('llm');
  const navigate = useNavigate();
  const { traceId } = useParams<{ traceId: string }>();

  const activeBotId = useBotStore((s) => s.activeBotId);

  const [detail, setDetail] = useState<AuditLogDetailOut | null>(null);
  const [councilPair, setCouncilPair] = useState<CouncilPairState>({
    reviewer: null,
    critic: null,
  });
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadDetail = useCallback(async () => {
    if (!activeBotId || !traceId) {
      return;
    }
    setLoading(true);
    setError(null);
    setCouncilPair({ reviewer: null, critic: null });
    const token = resourceCoordinator.begin(`llm-log-detail:${activeBotId}`, activeBotId);
    try {
      const data = await llmApi.getLogDetail(activeBotId, traceId, { signal: token.signal });
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      setDetail(data);

      if (data.run_id) {
        try {
          const listRes = await llmApi.listLogs(
            activeBotId,
            { run_id: data.run_id, limit: 10, offset: 0 },
            { signal: token.signal },
          );
          if (!resourceCoordinator.isCurrent(token)) {
            return;
          }
          const revItem = listRes.items.find((i) => i.role === 'reviewer');
          const critItem = listRes.items.find((i) => i.role === 'critic');
          const [revDetail, critDetail] = await Promise.all([
            revItem
              ? revItem.trace_id === data.trace_id
                ? Promise.resolve(data)
                : llmApi.getLogDetail(activeBotId, revItem.trace_id, { signal: token.signal })
              : Promise.resolve(data.role === 'reviewer' ? data : null),
            critItem
              ? critItem.trace_id === data.trace_id
                ? Promise.resolve(data)
                : llmApi.getLogDetail(activeBotId, critItem.trace_id, { signal: token.signal })
              : Promise.resolve(data.role === 'critic' ? data : null),
          ]);
          if (resourceCoordinator.isCurrent(token)) {
            setCouncilPair({ reviewer: revDetail, critic: critDetail });
          }
        } catch {
          // Sibling lookup is best-effort
        }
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
  }, [activeBotId, traceId, t]);

  useEffect(() => {
    void loadDetail();
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`llm-log-detail:${activeBotId}`);
      }
    };
  }, [activeBotId, loadDetail]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light">
        <Text size="sm">{t('common.noBot')}</Text>
      </Alert>
    );
  }

  if (loading && !detail) {
    return (
      <Stack gap="md" data-testid="llm-log-detail-page">
        <Skeleton height={44} />
        <Skeleton height={120} />
        <Skeleton height={280} />
      </Stack>
    );
  }

  if (error || !detail) {
    return (
      <Stack gap="md" data-testid="llm-log-detail-page">
        <LlmPageHeader
          title={t('drawer.loadError')}
          breadcrumbs={[
            { label: t('logs.title'), to: '/llm/logs' },
            { label: traceId ?? '' },
          ]}
        />
        <Alert color="red" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{error ?? t('drawer.loadError')}</Text>
        </Alert>
      </Stack>
    );
  }

  const totalLatency = Math.max(detail.total_ms || 0, 1);
  const queuePct = Math.min(100, (Math.max(detail.queue_wait_ms, 0) / totalLatency) * 100);
  const httpPct = Math.min(100 - queuePct, (Math.max(detail.http_ms, 0) / totalLatency) * 100);
  const parsePct = Math.min(
    100 - queuePct - httpPct,
    (Math.max(detail.parse_ms, 0) / totalLatency) * 100,
  );

  const hasCouncilPair = Boolean(councilPair.reviewer && councilPair.critic);
  const revParsed = getParsedDecision(councilPair.reviewer);
  const critParsed = getParsedDecision(councilPair.critic);
  const critFalsifiers = Array.isArray(critParsed.thesis_falsifiers)
    ? critParsed.thesis_falsifiers.map((x) => String(x))
    : [];

  return (
    <Stack gap="lg" miw={0} data-testid="llm-log-detail-page">
      <LlmPageHeader
        title={`${detail.pair} · ${formatUtcTimestamp(detail.ts_utc)}`}
        breadcrumbs={[
          { label: t('logs.title'), to: '/llm/logs' },
          { label: shortHash(detail.trace_id, 12) },
        ]}
        badges={
          <>
            <Badge
              size="sm"
              variant="light"
              color={detail.role === 'critic' ? 'violet' : 'blue'}
            >
              {t(`roles.${detail.role}`, { defaultValue: detail.role })}
            </Badge>
            <Badge size="sm" variant="light" color={actionBadgeColor(detail.action)}>
              {detail.action}
            </Badge>
            <Badge size="sm" variant="light" color={errorBadgeColor(detail.error_class)}>
              {formatErrorClassLabel(detail.error_class, t)}
            </Badge>
            {detail.is_truncated ? (
              <Badge
                size="sm"
                variant="filled"
                color="orange"
                data-testid="decision-truncated-badge"
              >
                {t('drawer.truncatedBadge')}
              </Badge>
            ) : null}
          </>
        }
        actions={
          detail.linked_trade_id !== null ? (
            <Button
              type="button"
              size="xs"
              variant="light"
              rightSection={<IconExternalLink size={14} />}
              onClick={() => navigate(`/trade?tradeId=${detail.linked_trade_id}`)}
            >
              {t('drawer.openTradeButton', { tradeId: detail.linked_trade_id })}
            </Button>
          ) : undefined
        }
      />

      {detail.error_class !== 'NONE' ? (
        <Alert
          color="red"
          variant="light"
          icon={<IconAlertTriangle size={16} />}
          title={t('drawer.errorAlertTitle', { errorClass: detail.error_class })}
        >
          <Text size="sm">
            {detail.error_detail || t('drawer.emptyField')}
            {detail.http_status !== null ? ` (${t('drawer.httpStatus', { status: detail.http_status })})` : ''}
          </Text>
        </Alert>
      ) : null}

      {/* Summary & Metadata */}
      <Paper withBorder radius="md" p="md">
        <Stack gap="md">
          <SimpleGrid cols={{ base: 2, sm: 3, lg: 6 }} spacing="md">
            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.traceId')}
              </Text>
              <Group gap={4} wrap="nowrap">
                <Code>{shortHash(detail.trace_id, 10)}</Code>
                <CopyButton value={detail.trace_id} timeout={1500}>
                  {({ copied, copy }) => (
                    <Tooltip label={copied ? t('common.copied') : t('common.copy')}>
                      <ActionIcon size="xs" variant="subtle" color="gray" onClick={copy}>
                        {copied ? <IconCheck size={12} /> : <IconCopy size={12} />}
                      </ActionIcon>
                    </Tooltip>
                  )}
                </CopyButton>
              </Group>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.confidence')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {(detail.confidence * 100).toFixed(1)}%
              </Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.riskScale')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {detail.risk_scale.toFixed(2)}
              </Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.gateOutcome')}
              </Text>
              <Badge size="xs" variant="light" color={gateOutcomeBadgeColor(detail.gate_outcome)}>
                {detail.gate_outcome}
              </Badge>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.tokensLabel')}
              </Text>
              <Text size="xs" ff="monospace">
                {detail.prompt_tokens} + {detail.completion_tokens}
              </Text>
            </Stack>

            <Stack gap={2}>
              <Text size="xs" c="dimmed">
                {t('drawer.totalMs')}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {formatNullableMs(detail.total_ms)}
              </Text>
            </Stack>
          </SimpleGrid>

          <Divider />

          <Stack gap={6}>
            <Group justify="space-between" wrap="wrap" gap="xs">
              <Text size="xs" c="dimmed">
                {t('drawer.latencyBreakdown')}
              </Text>
              <Text size="xs" c="dimmed" ff="monospace">
                {t('drawer.queueWaitMs')}: {formatNullableMs(detail.queue_wait_ms)} ·{' '}
                {t('drawer.httpMs')}: {formatNullableMs(detail.http_ms)} ·{' '}
                {t('drawer.parseMs')}: {formatNullableMs(detail.parse_ms)}
              </Text>
            </Group>
            <Progress.Root size="sm">
              <Progress.Section value={queuePct} color="yellow" />
              <Progress.Section value={httpPct} color="blue" />
              <Progress.Section value={parsePct} color="teal" />
            </Progress.Root>
          </Stack>

          <Group gap="lg" wrap="wrap">
            {detail.provider_id ? (
              <Group gap={6}>
                <Text size="xs" c="dimmed">
                  {t('drawer.providerId')}:
                </Text>
                <Anchor
                  size="xs"
                  ff="monospace"
                  href={`/llm/providers/${encodeURIComponent(detail.provider_id)}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/llm/providers/${encodeURIComponent(detail.provider_id)}`);
                  }}
                >
                  {detail.provider_id}
                </Anchor>
              </Group>
            ) : null}
            {detail.prompt_version_id ? (
              <Group gap={6}>
                <Text size="xs" c="dimmed">
                  {t('drawer.promptVersionId')}:
                </Text>
                <Anchor
                  size="xs"
                  ff="monospace"
                  href={`/llm/prompts/${encodeURIComponent(detail.prompt_version_id)}`}
                  onClick={(e) => {
                    e.preventDefault();
                    navigate(`/llm/prompts/${encodeURIComponent(detail.prompt_version_id)}`);
                  }}
                >
                  {detail.prompt_version_id}
                </Anchor>
              </Group>
            ) : null}
            {detail.quant_strategy ? (
              <Group gap={6}>
                <Text size="xs" c="dimmed">
                  {t('drawer.quantStrategy')}:
                </Text>
                <Text size="xs" ff="monospace">
                  {detail.quant_strategy}
                </Text>
              </Group>
            ) : null}
            {detail.human_decision && detail.human_decision !== 'none' ? (
              <Group gap={6}>
                <Text size="xs" c="dimmed">
                  {t('drawer.humanDecision')}:
                </Text>
                <Badge size="xs" variant="outline">
                  {t(`logs.humanDecisions.${detail.human_decision}`, {
                    defaultValue: detail.human_decision,
                  })}
                </Badge>
              </Group>
            ) : null}
          </Group>
        </Stack>
      </Paper>

      {/* Side-by-Side Council Votes */}
      {hasCouncilPair ? (
        <Stack gap="xs" data-testid="council-votes-comparison">
          <Text size="sm" fw={600}>
            {t('logs.councilComparisonTitle')}
          </Text>
          <SimpleGrid cols={{ base: 1, md: 2 }} spacing="md">
            <Paper withBorder radius="md" p="md" data-testid="council-reviewer-card">
              <Stack gap="xs">
                <Group justify="space-between">
                  <Badge size="sm" variant="light" color="blue">
                    {t('logs.reviewerCardTitle')}
                  </Badge>
                  <Badge
                    size="sm"
                    variant="light"
                    color={actionBadgeColor(councilPair.reviewer?.action)}
                  >
                    {councilPair.reviewer?.action}
                  </Badge>
                </Group>
                <Text size="xs" ff="monospace" c="dimmed">
                  {t('drawer.confidence')}:{' '}
                  {((councilPair.reviewer?.confidence ?? 0) * 100).toFixed(0)}% ·{' '}
                  {t('drawer.riskScale')}: {(councilPair.reviewer?.risk_scale ?? 0).toFixed(2)}
                </Text>
                <Text size="sm">
                  {typeof revParsed.reason === 'string' && revParsed.reason
                    ? revParsed.reason
                    : t('drawer.emptyField')}
                </Text>
              </Stack>
            </Paper>

            <Paper withBorder radius="md" p="md" data-testid="council-critic-card">
              <Stack gap="xs">
                <Group justify="space-between">
                  <Badge size="sm" variant="light" color="violet">
                    {t('logs.criticCardTitle')}
                  </Badge>
                  {isAuditError(councilPair.critic?.error_class) ? (
                    <Badge
                      size="sm"
                      variant="light"
                      color="orange"
                      data-testid="council-critic-degraded-badge"
                    >
                      {t('logs.degradedFallback')}
                    </Badge>
                  ) : (
                    <Badge
                      size="sm"
                      variant={councilPair.critic?.veto ? 'filled' : 'light'}
                      color={councilPair.critic?.veto ? 'red' : 'teal'}
                    >
                      {councilPair.critic?.veto ? t('logs.vetoYes') : t('logs.vetoNo')}
                    </Badge>
                  )}
                </Group>
                <Text size="xs" ff="monospace" c="dimmed">
                  {t('drawer.confidence')}:{' '}
                  {((councilPair.critic?.confidence ?? 0) * 100).toFixed(0)}% ·{' '}
                  {t('logs.table.riskMultiplier')}:{' '}
                  {councilPair.critic?.risk_multiplier !== null &&
                  councilPair.critic?.risk_multiplier !== undefined
                    ? councilPair.critic.risk_multiplier.toFixed(2)
                    : '—'}
                </Text>
                {typeof critParsed.reason_code === 'string' && critParsed.reason_code ? (
                  <Code>{critParsed.reason_code}</Code>
                ) : null}
                {critFalsifiers.length > 0 ? (
                  <List size="xs" spacing={2}>
                    {critFalsifiers.map((item, idx) => (
                      <List.Item key={idx}>{item}</List.Item>
                    ))}
                  </List>
                ) : null}
              </Stack>
            </Paper>
          </SimpleGrid>
        </Stack>
      ) : null}

      {/* Payloads Tabs */}
      <Tabs defaultValue="decision">
        <Tabs.List>
          <Tabs.Tab value="decision">{t('logs.detail.tabDecision')}</Tabs.Tab>
          <Tabs.Tab value="prompts">{t('logs.detail.tabPrompts')}</Tabs.Tab>
          <Tabs.Tab value="snapshot">{t('logs.detail.tabSnapshot')}</Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="decision" pt="md">
          <Stack gap="md" miw={0}>
            <Stack gap={6} miw={0}>
              <Text size="sm" fw={600}>
                {t('drawer.parsedDecision')}
              </Text>
              {detail.parsed_decision ? (
                <CodeHighlight
                  code={JSON.stringify(detail.parsed_decision, null, 2)}
                  language="json"
                  withBorder
                  radius="md"
                  copyLabel={t('common.copy')}
                  copiedLabel={t('common.copied')}
                />
              ) : (
                <Text size="xs" c="dimmed">
                  {t('drawer.emptyField')}
                </Text>
              )}
            </Stack>

            {detail.thinking_text ? (
              <Stack gap={6} miw={0}>
                <Text size="sm" fw={600}>
                  {t('drawer.thinkingText')}
                </Text>
                <ScrollArea.Autosize mah={320}>
                  <Code block>{detail.thinking_text}</Code>
                </ScrollArea.Autosize>
              </Stack>
            ) : null}

            <Stack gap={6} miw={0}>
              <Text size="sm" fw={600}>
                {t('drawer.rawOutput')}
              </Text>
              <ScrollArea.Autosize mah={320}>
                <Code block>{detail.raw_output || t('drawer.emptyField')}</Code>
              </ScrollArea.Autosize>
            </Stack>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="prompts" pt="md">
          <Stack gap="md" miw={0}>
            <Stack gap={6} miw={0}>
              <Text size="sm" fw={600}>
                {t('drawer.renderedSystem')}
              </Text>
              <CodeHighlight
                code={detail.rendered_system || t('drawer.emptyField')}
                language="markdown"
                withBorder
                radius="md"
                copyLabel={t('common.copy')}
                copiedLabel={t('common.copied')}
              />
            </Stack>

            <Stack gap={6} miw={0}>
              <Text size="sm" fw={600}>
                {t('drawer.renderedUser')}
              </Text>
              <CodeHighlight
                code={detail.rendered_user || t('drawer.emptyField')}
                language="markdown"
                withBorder
                radius="md"
                copyLabel={t('common.copy')}
                copiedLabel={t('common.copied')}
              />
            </Stack>
          </Stack>
        </Tabs.Panel>

        <Tabs.Panel value="snapshot" pt="md">
          <CodeHighlight
            code={JSON.stringify(detail.input_snapshot ?? {}, null, 2)}
            language="json"
            withBorder
            radius="md"
            copyLabel={t('common.copy')}
            copiedLabel={t('common.copied')}
          />
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
