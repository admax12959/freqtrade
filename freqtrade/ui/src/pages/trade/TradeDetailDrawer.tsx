import { useEffect, useMemo, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  Accordion,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  Drawer,
  Group,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
  Timeline,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconBan,
  IconChartCandle,
  IconExternalLink,
  IconInfoCircle,
  IconLogout,
  IconRefresh,
  IconTrash,
} from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { ApiError } from '@/core/api/client';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { llmApi } from '@/core/api/llmApi';
import type {
  CustomDataEntry,
  OrderAttributionOut,
  TradeAttributionOut,
  TradeSchema,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { useBotStore } from '@/store/botStore';
import { useLlmStore } from '@/store/llmStore';

export interface TradeDetailDrawerProps {
  opened: boolean;
  botId: string;
  tradeId: number | null;
  initialTrade?: TradeSchema | null;
  onClose: () => void;
  onRequestForceExit?: (trade: TradeSchema) => void;
  onFocusPair?: (pair: string) => void;
  onTradeChanged?: () => void;
}

function formatCustomValue(val: unknown): string {
  if (val === null || val === undefined) {
    return '—';
  }
  if (typeof val === 'string' || typeof val === 'number' || typeof val === 'boolean') {
    return String(val);
  }
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

function triggerSourceBadgeColor(source: string): string {
  switch (source) {
    case 'llm_council':
      return 'teal';
    case 'llm_single':
      return 'blue';
    case 'strategy_ta':
      return 'indigo';
    case 'exchange_stoploss':
      return 'orange';
    case 'human_force':
      return 'red';
    case 'human_approval':
      return 'violet';
    default:
      return 'gray';
  }
}

function eventTypeBadgeColor(eventType: string): string {
  switch (eventType) {
    case 'entry':
      return 'green';
    case 'pos_adjust':
      return 'blue';
    case 'partial_exit':
      return 'cyan';
    case 'exit':
      return 'gray';
    case 'stoploss':
      return 'orange';
    case 'force_exit':
      return 'red';
    default:
      return 'gray';
  }
}

function isLlmTriggerSource(source: string): boolean {
  return source === 'llm_council' || source === 'llm_single';
}

/**
 * 3-Tier Progressive Disclosure Trade Detail Drawer:
 * - Tier 1: Headline PnL, leverage, liquidation, funding, StopLoss, rates, & deep link to `/llm/logs?trade_id={id}`.
 * - Tier 2 (`Accordion`): 6-Event Lifecycle Attribution Timeline + Execution Orders + `custom_data`.
 * - Tier 3 (`Accordion`): Raw Trade JSON via Mantine `CodeHighlight`.
 */
export function TradeDetailDrawer({
  opened,
  botId,
  tradeId,
  initialTrade,
  onClose,
  onRequestForceExit,
  onFocusPair,
  onTradeChanged,
}: TradeDetailDrawerProps) {
  const { t } = useTranslation('trading');
  const navigate = useNavigate();
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);
  const councilUnsupported = useLlmStore((s) => s.byBot[botId]?.councilUnsupported ?? false);
  const markCouncilUnsupported = useLlmStore((s) => s.markCouncilUnsupported);

  const [trade, setTrade] = useState<TradeSchema | null>(initialTrade ?? null);
  const [customData, setCustomData] = useState<CustomDataEntry[]>([]);
  const [attribution, setAttribution] = useState<TradeAttributionOut | null>(null);
  const [loading, setLoading] = useState(false);
  const [reloading, setReloading] = useState(false);
  const [notFound, setNotFound] = useState(false);
  const showSkeleton = useDelayedBusy(loading);
  const cancelOrderHitstop = useHitstop({ durationMs: 400 });
  const deleteTradeHitstop = useHitstop({ durationMs: 400 });

  useEffect(() => {
    if (!opened || tradeId === null) {
      return;
    }
    setTrade(initialTrade ?? null);
    setCustomData([]);
    setAttribution(null);
    setNotFound(false);

    const key = `trade:detail:${botId}`;
    const token = resourceCoordinator.begin(key, botId);
    setLoading(true);

    const attributionPromise = councilUnsupported
      ? Promise.resolve<TradeAttributionOut | null>(null)
      : llmApi.getTradeAttribution(botId, tradeId, { signal: token.signal });

    void Promise.allSettled([
      freqtradeApi.tradeDetail(botId, tradeId, { signal: token.signal }),
      freqtradeApi.tradeCustomData(botId, tradeId, undefined, { signal: token.signal }),
      attributionPromise,
    ]).then(([detailRes, customRes, attrRes]) => {
      if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
        return;
      }
      if (detailRes.status === 'fulfilled') {
        setTrade(detailRes.value);
      } else if (!initialTrade) {
        setNotFound(true);
      }

      if (customRes.status === 'fulfilled') {
        const entries = customRes.value.flatMap((entry) => entry.custom_data ?? []);
        setCustomData(entries);
      }

      if (attrRes.status === 'fulfilled') {
        setAttribution(attrRes.value);
      } else if (attrRes.reason instanceof ApiError && attrRes.reason.status === 404) {
        markCouncilUnsupported(botId, true);
        setAttribution(null);
      }
      setLoading(false);
    });

    return () => {
      resourceCoordinator.abort(key);
    };
  }, [botId, councilUnsupported, initialTrade, markCouncilUnsupported, opened, tradeId]);

  const rawJson = useMemo(() => {
    if (!trade) {
      return '';
    }
    return JSON.stringify(trade, null, 2);
  }, [trade]);

  const pnlAbs = trade
    ? trade.is_open
      ? (trade.total_profit_abs ?? trade.profit_abs ?? null)
      : (trade.close_profit_abs ?? trade.profit_abs ?? null)
    : null;
  const pnlPct = trade
    ? trade.is_open
      ? (trade.profit_pct ??
        (trade.profit_ratio !== null && trade.profit_ratio !== undefined
          ? trade.profit_ratio * 100
          : null))
      : (trade.close_profit_pct ??
        (trade.close_profit !== null && trade.close_profit !== undefined
          ? trade.close_profit * 100
          : null))
    : null;
  const isGain = (pnlAbs ?? pnlPct ?? 0) >= 0;

  const handleReloadTrade = async () => {
    if (!trade) {
      return;
    }
    setReloading(true);
    try {
      const updated = await freqtradeApi.reloadTrade(botId, trade.trade_id);
      setTrade(updated);
      notifications.show({
        color: 'blue',
        title: t('trade.actionReloadTrade'),
        message: t('trade.tradeReloaded', { id: trade.trade_id }),
      });
      await refreshLiveSnapshot(botId);
      onTradeChanged?.();
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('trade.actionFailed', { action: 'reloadTrade' }),
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setReloading(false);
    }
  };

  const handleCancelOrder = () => {
    if (!trade) {
      return;
    }
    cancelOrderHitstop.trigger(async () => {
      try {
        const updated = await freqtradeApi.cancelOpenOrder(botId, trade.trade_id);
        setTrade(updated);
        notifications.show({
          color: 'yellow',
          title: t('trade.actionCancelOrder'),
          message: t('trade.orderCancelled', { id: trade.trade_id }),
        });
        await refreshLiveSnapshot(botId);
        onTradeChanged?.();
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'cancelOpenOrder' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  const handleDeleteTrade = () => {
    if (!trade) {
      return;
    }
    const targetId = trade.trade_id;
    deleteTradeHitstop.trigger(async () => {
      try {
        await freqtradeApi.deleteTrade(botId, targetId);
        notifications.show({
          color: 'red',
          title: t('trade.actionDeleteTrade'),
          message: t('trade.tradeDeleted', { id: targetId }),
        });
        await refreshLiveSnapshot(botId);
        onTradeChanged?.();
        onClose();
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'deleteTrade' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  const renderAttributionEvent = (ev: OrderAttributionOut) => {
    const eventLabel = t(`trade.attribution.events.${ev.event_type}`, {
      defaultValue: ev.event_type,
    });
    const sourceLabel = t(`trade.attribution.sources.${ev.trigger_source}`, {
      defaultValue: ev.trigger_source,
    });
    const isNonLlm = ev.run_id === null && !isLlmTriggerSource(ev.trigger_source);

    return (
      <Timeline.Item
        key={ev.id}
        color={eventTypeBadgeColor(ev.event_type)}
        title={
          <Group gap={6} wrap="wrap">
            <Badge
              size="xs"
              variant="filled"
              color={eventTypeBadgeColor(ev.event_type)}
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {eventLabel}
            </Badge>
            <Badge
              size="xs"
              variant="light"
              color={triggerSourceBadgeColor(ev.trigger_source)}
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              data-testid={`attribution-source-${ev.id}`}
            >
              {sourceLabel}
            </Badge>
            {isNonLlm ? (
              <Badge
                size="xs"
                variant="outline"
                color="gray"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                data-testid={`attribution-nonllm-${ev.id}`}
              >
                {t('trade.attribution.unlinkedSource')}
              </Badge>
            ) : null}
          </Group>
        }
        data-testid={`attribution-event-${ev.event_type}-${ev.id}`}
      >
        <Stack gap={4} mt={4}>
          <Group gap="xs" wrap="wrap">
            <Text size="xs" c="dimmed" ff="monospace">
              {ev.ts_utc}
            </Text>
            {ev.order_id ? (
              <Text size="xs" c="dimmed" ff="monospace">
                {t('trade.attribution.orderId')}: {ev.order_id}
              </Text>
            ) : null}
            {ev.run_id ? (
              <Code>{`${t('trade.attribution.runId')}: ${ev.run_id.slice(0, 8)}`}</Code>
            ) : null}
            {ev.quant_enter_tag ? (
              <Text size="xs" c="dimmed">
                {t('trade.attribution.enterTag')}: {ev.quant_enter_tag}
              </Text>
            ) : null}
            {ev.exit_reason ? (
              <Text size="xs" c="dimmed">
                {t('trade.attribution.exitReason')}: {ev.exit_reason}
              </Text>
            ) : null}
          </Group>

          {ev.trace_id ? (
            <Group gap="xs">
              <Button
                size="compact-xs"
                variant="light"
                rightSection={<IconExternalLink size={12} />}
                onClick={() => {
                  onClose();
                  navigate(`/llm/logs?trace_id=${encodeURIComponent(ev.trace_id!)}`);
                }}
                data-testid={`attribution-trace-link-${ev.id}`}
              >
                {t('trade.attribution.inspectTrace')}
              </Button>
            </Group>
          ) : null}
        </Stack>
      </Timeline.Item>
    );
  };

  return (
    <Drawer
      opened={opened}
      onClose={onClose}
      position="right"
      size="xl"
      title={
        trade
          ? t('trade.drawerTitle', { id: trade.trade_id, pair: trade.pair })
          : tradeId !== null
            ? `#${tradeId}`
            : ''
      }
    >
      {showSkeleton && !trade ? (
        <Stack gap="md">
          <Skeleton h={90} radius="md" />
          <Skeleton h={140} radius="md" />
          <Skeleton h={200} radius="md" />
        </Stack>
      ) : notFound && !trade ? (
        <Alert color="yellow" variant="light" icon={<IconInfoCircle size={16} />}>
          <Text size="sm">{t('trade.drawerNotFound', { id: tradeId })}</Text>
        </Alert>
      ) : trade ? (
        <Stack gap="md">
          {/* Tier 1: Headline summary + LLM Logs Deep Link */}
          <Group justify="space-between" wrap="wrap" gap="xs">
            <Group gap="xs" wrap="wrap">
              <Badge
                color={trade.is_open ? 'blue' : 'gray'}
                variant="light"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {trade.is_open ? t('trade.openBadge') : t('trade.closedBadge')}
              </Badge>
              <Badge
                color={trade.is_short ? 'orange' : 'green'}
                variant="light"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {trade.is_short ? t('trade.sideShort') : t('trade.sideLong')}
              </Badge>
              {trade.leverage && trade.leverage > 1 ? (
                <Badge
                  color="violet"
                  variant="outline"
                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                >
                  {trade.leverage}x
                </Badge>
              ) : null}
              {trade.has_open_orders ? (
                <Badge
                  color="yellow"
                  variant="light"
                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                >
                  {t('trade.hasOpenOrders')}
                </Badge>
              ) : null}
              <Badge
                variant="outline"
                color="gray"
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {trade.exchange}
              </Badge>
            </Group>

            <Group gap="xs" wrap="wrap">
              {trade.is_open && onRequestForceExit ? (
                <Button
                  size="xs"
                  color="red"
                  variant="light"
                  leftSection={<IconLogout size={13} />}
                  onClick={() => onRequestForceExit(trade)}
                >
                  {t('trade.actionForceExit')}
                </Button>
              ) : null}
              {trade.is_open ? (
                <Button
                  size="xs"
                  variant="subtle"
                  leftSection={<IconRefresh size={13} />}
                  loading={reloading}
                  onClick={() => void handleReloadTrade()}
                >
                  {t('trade.actionReloadTrade')}
                </Button>
              ) : null}
              {trade.is_open && trade.has_open_orders ? (
                <Button
                  size="xs"
                  color={cancelOrderHitstop.isArmed ? 'orange' : 'yellow'}
                  variant={cancelOrderHitstop.isArmed ? 'filled' : 'light'}
                  leftSection={<IconBan size={13} />}
                  loading={cancelOrderHitstop.isExecuting}
                  onClick={handleCancelOrder}
                >
                  {cancelOrderHitstop.isArmed
                    ? t('trade.armedCancelOrder')
                    : t('trade.actionCancelOrder')}
                </Button>
              ) : null}
              <Button
                size="xs"
                color={deleteTradeHitstop.isArmed ? 'orange' : 'red'}
                variant={deleteTradeHitstop.isArmed ? 'filled' : 'subtle'}
                leftSection={<IconTrash size={13} />}
                loading={deleteTradeHitstop.isExecuting}
                onClick={handleDeleteTrade}
              >
                {deleteTradeHitstop.isArmed
                  ? t('trade.armedDeleteTrade')
                  : t('trade.actionDeleteTrade')}
              </Button>
              {onFocusPair ? (
                <Button
                  size="xs"
                  variant="subtle"
                  color="blue"
                  leftSection={<IconChartCandle size={13} />}
                  onClick={() => {
                    onFocusPair(trade.pair);
                    onClose();
                  }}
                >
                  {t('trade.actionFocusChart')}
                </Button>
              ) : null}
              <Button
                size="xs"
                variant="light"
                rightSection={<IconExternalLink size={14} />}
                onClick={() => {
                  onClose();
                  navigate(`/llm/logs?trade_id=${trade.trade_id}`);
                }}
                data-testid="trade-drawer-llm-logs-link"
              >
                {t('trade.drawerOpenLlmLogs')}
              </Button>
            </Group>
          </Group>

          <Card withBorder radius="md" p="md">
            <SimpleGrid cols={{ base: 2, sm: 3 }} spacing="sm">
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerHeadlinePnl')}
                </Text>
                <Text size="lg" fw={700} ff="monospace" c={isGain ? 'green' : 'red'}>
                  {formatNullableNumber(pnlAbs, 4, ` ${trade.quote_currency}`)}
                </Text>
                <Text size="xs" ff="monospace" c={isGain ? 'green' : 'red'}>
                  {formatNullablePercent(pnlPct)}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerOpenCloseRate')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {formatNullableNumber(trade.open_rate, 6)}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {formatNullableNumber(
                    trade.is_open ? trade.current_rate : trade.close_rate,
                    6,
                  )}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerStakeAmount')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {formatNullableNumber(trade.stake_amount, 4, ` ${trade.quote_currency}`)}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {formatNullableNumber(trade.amount, 6, ` ${trade.base_currency}`)}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerLeverage')} / {t('trade.drawerLiquidation')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {formatNullableNumber(trade.leverage, 1, 'x')} /{' '}
                  {formatNullableNumber(trade.liquidation_price, 6)}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {t('trade.drawerFundingFees')}: {formatNullableNumber(trade.funding_fees, 4)}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerStopLoss')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {formatNullableNumber(trade.stop_loss_abs, 6)} (
                  {formatNullablePercent(trade.stop_loss_pct)})
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {t('trade.drawerStopLossDist')}:{' '}
                  {formatNullablePercent(trade.stoploss_current_dist_pct)}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerStrategyTags')}
                </Text>
                <Text size="sm" fw={600}>
                  {trade.strategy}
                </Text>
                <Text size="xs" c="dimmed">
                  {trade.enter_tag || '—'} / {trade.exit_reason || '—'}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerRealizedPnl')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {formatNullableNumber(trade.realized_profit, 4, ` ${trade.quote_currency}`)}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {formatNullableNumber(trade.min_rate, 6)} –{' '}
                  {formatNullableNumber(trade.max_rate, 6)}
                </Text>
              </Stack>

              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('trade.drawerEntriesExits')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {trade.nr_of_successful_entries} / {trade.nr_of_successful_exits}
                  {trade.max_stake_amount
                    ? ` (max ${formatNullableNumber(trade.max_stake_amount, 2)})`
                    : ''}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {formatNullableNumber(trade.fee_open_cost, 4)} /{' '}
                  {formatNullableNumber(trade.fee_close_cost, 4)}
                </Text>
              </Stack>
            </SimpleGrid>

            <Text size="xs" c="dimmed" mt="sm" ff="monospace">
              {t('trade.drawerDuration')}:{' '}
              {trade.open_timestamp
                ? dayjs(trade.open_timestamp).format('YYYY-MM-DD HH:mm:ss')
                : trade.open_date}{' '}
              →{' '}
              {trade.close_timestamp
                ? dayjs(trade.close_timestamp).format('YYYY-MM-DD HH:mm:ss')
                : trade.close_date || '—'}
            </Text>
          </Card>

          {/* Tier 2 & Tier 3: Accordion progressive disclosure */}
          <Accordion variant="separated" multiple defaultValue={['attribution', 'orders']}>
            {attribution !== null && !councilUnsupported ? (
              <Accordion.Item value="attribution" data-testid="trade-attribution-section">
                <Accordion.Control>
                  <Text size="sm" fw={600}>
                    {t('trade.attribution.title', { count: attribution.events.length })}
                  </Text>
                </Accordion.Control>
                <Accordion.Panel>
                  {attribution.events.length === 0 ? (
                    <Text size="sm" c="dimmed">
                      {t('trade.attribution.empty')}
                    </Text>
                  ) : (
                    <Timeline
                      bulletSize={18}
                      lineWidth={2}
                      data-testid="trade-attribution-timeline"
                    >
                      {attribution.events.map(renderAttributionEvent)}
                    </Timeline>
                  )}
                </Accordion.Panel>
              </Accordion.Item>
            ) : null}

            <Accordion.Item value="orders">
              <Accordion.Control>
                <Text size="sm" fw={600}>
                  {t('trade.drawerOrdersTitle', { count: trade.orders?.length ?? 0 })}
                </Text>
              </Accordion.Control>
              <Accordion.Panel>
                {!trade.orders || trade.orders.length === 0 ? (
                  <Text size="sm" c="dimmed">
                    {t('trade.drawerNoOrders')}
                  </Text>
                ) : (
                  <Table.ScrollContainer minWidth={640}>
                    <Table striped verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColSide')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColType')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColStatus')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColPrice')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColFilled')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColCost')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColFee')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColTime')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.orderColTag')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {trade.orders.map((ord, idx) => {
                          const sideColor =
                            ord.ft_order_side === 'stoploss'
                              ? 'orange'
                              : ord.ft_order_side === 'sell'
                                ? 'red'
                                : 'green';
                          const ts = ord.order_filled_timestamp ?? ord.order_timestamp;
                          return (
                            <Table.Tr key={ord.order_id || `ord-${idx}`}>
                              <Table.Td>
                                <Tooltip label={ord.order_id}>
                                  <Badge
                                    size="xs"
                                    variant="light"
                                    color={sideColor}
                                    style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                  >
                                    {ord.ft_order_side}
                                  </Badge>
                                </Tooltip>
                              </Table.Td>
                              <Table.Td>{ord.order_type}</Table.Td>
                              <Table.Td>
                                <Badge
                                  size="xs"
                                  variant="outline"
                                  color={ord.is_open ? 'yellow' : 'gray'}
                                  style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                                >
                                  {ord.status}
                                </Badge>
                              </Table.Td>
                              <Table.Td ff="monospace">
                                {formatNullableNumber(ord.safe_price, 6)}
                              </Table.Td>
                              <Table.Td ff="monospace">
                                {formatNullableNumber(ord.filled, 6)} /{' '}
                                {formatNullableNumber(ord.amount, 6)}
                              </Table.Td>
                              <Table.Td ff="monospace">
                                {formatNullableNumber(ord.cost, 4)}
                              </Table.Td>
                              <Table.Td ff="monospace">
                                {formatNullableNumber(ord.ft_fee_base, 6)}
                              </Table.Td>
                              <Table.Td ff="monospace">
                                {ts ? dayjs(ts).format('MM-DD HH:mm:ss') : '—'}
                              </Table.Td>
                              <Table.Td>{ord.ft_order_tag || '—'}</Table.Td>
                            </Table.Tr>
                          );
                        })}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                )}
              </Accordion.Panel>
            </Accordion.Item>

            <Accordion.Item value="custom-data">
              <Accordion.Control>
                <Text size="sm" fw={600}>
                  {t('trade.drawerCustomDataTitle', { count: customData.length })}
                </Text>
              </Accordion.Control>
              <Accordion.Panel>
                {customData.length === 0 ? (
                  <Text size="sm" c="dimmed">
                    {t('trade.drawerNoCustomData')}
                  </Text>
                ) : (
                  <Table.ScrollContainer minWidth={480}>
                    <Table striped verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.customColKey')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.customColType')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.customColValue')}</Table.Th>
                          <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.customColUpdated')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {customData.map((item) => (
                          <Table.Tr key={item.key}>
                            <Table.Td ff="monospace" fw={600}>
                              {item.key}
                            </Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="outline"
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {item.type}
                              </Badge>
                            </Table.Td>
                            <Table.Td ff="monospace" style={{ overflowWrap: 'anywhere' }}>
                              {formatCustomValue(item.value)}
                            </Table.Td>
                            <Table.Td ff="monospace">
                              {item.updated_at || item.created_at}
                            </Table.Td>
                          </Table.Tr>
                        ))}
                      </Table.Tbody>
                    </Table>
                  </Table.ScrollContainer>
                )}
              </Accordion.Panel>
            </Accordion.Item>

            {/* Tier 3: Raw JSON via CodeHighlight */}
            <Accordion.Item value="raw-json">
              <Accordion.Control>
                <Text size="sm" fw={600}>
                  {t('trade.drawerRawJsonTitle')}
                </Text>
              </Accordion.Control>
              <Accordion.Panel>
                <CodeHighlight code={rawJson} language="json" copyLabel="Copy" copiedLabel="Copied" />
              </Accordion.Panel>
            </Accordion.Item>
          </Accordion>
        </Stack>
      ) : null}
    </Drawer>
  );
}
