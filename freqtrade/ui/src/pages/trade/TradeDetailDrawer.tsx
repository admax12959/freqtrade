import { useEffect, useMemo, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  Accordion,
  Alert,
  Badge,
  Button,
  Card,
  Drawer,
  Group,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
} from '@mantine/core';
import { IconExternalLink, IconInfoCircle } from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { CustomDataEntry, TradeSchema } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

export interface TradeDetailDrawerProps {
  opened: boolean;
  botId: string;
  tradeId: number | null;
  initialTrade?: TradeSchema | null;
  onClose: () => void;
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

/**
 * 3-Tier Progressive Disclosure Trade Detail Drawer:
 * - Tier 1: Headline PnL, leverage, liquidation, funding, StopLoss, rates, & deep link to `/llm/logs?trade_id={id}`.
 * - Tier 2 (`Accordion`): Execution Orders + `custom_data`.
 * - Tier 3 (`Accordion`): Raw Trade JSON via Mantine `CodeHighlight`.
 */
export function TradeDetailDrawer({
  opened,
  botId,
  tradeId,
  initialTrade,
  onClose,
}: TradeDetailDrawerProps) {
  const { t } = useTranslation('trading');
  const navigate = useNavigate();

  const [trade, setTrade] = useState<TradeSchema | null>(initialTrade ?? null);
  const [customData, setCustomData] = useState<CustomDataEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [notFound, setNotFound] = useState(false);
  const showSkeleton = useDelayedBusy(loading);

  useEffect(() => {
    if (!opened || tradeId === null) {
      return;
    }
    setTrade(initialTrade ?? null);
    setCustomData([]);
    setNotFound(false);

    const key = `trade:detail:${botId}`;
    const token = resourceCoordinator.begin(key, botId);
    setLoading(true);

    void Promise.allSettled([
      freqtradeApi.tradeDetail(botId, tradeId, { signal: token.signal }),
      freqtradeApi.tradeCustomData(botId, tradeId, undefined, { signal: token.signal }),
    ]).then(([detailRes, customRes]) => {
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
      setLoading(false);
    });

    return () => {
      resourceCoordinator.abort(key);
    };
  }, [botId, initialTrade, opened, tradeId]);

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
              <Badge color={trade.is_open ? 'blue' : 'gray'} variant="light">
                {trade.is_open ? t('trade.openBadge') : t('trade.closedBadge')}
              </Badge>
              <Badge color={trade.is_short ? 'orange' : 'green'} variant="light">
                {trade.is_short ? t('trade.sideShort') : t('trade.sideLong')}
              </Badge>
              {trade.leverage && trade.leverage > 1 ? (
                <Badge color="violet" variant="outline">
                  {trade.leverage}x
                </Badge>
              ) : null}
              {trade.has_open_orders ? (
                <Badge color="yellow" variant="light">
                  {t('trade.hasOpenOrders')}
                </Badge>
              ) : null}
              <Badge variant="outline" color="gray">
                {trade.exchange}
              </Badge>
            </Group>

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
          <Accordion variant="separated" multiple defaultValue={['orders']}>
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
                  <Table.ScrollContainer minWidth={560}>
                    <Table striped verticalSpacing="xs">
                      <Table.Thead>
                        <Table.Tr>
                          <Table.Th>{t('trade.orderColSide')}</Table.Th>
                          <Table.Th>{t('trade.orderColType')}</Table.Th>
                          <Table.Th>{t('trade.orderColStatus')}</Table.Th>
                          <Table.Th>{t('trade.orderColPrice')}</Table.Th>
                          <Table.Th>{t('trade.orderColFilled')}</Table.Th>
                          <Table.Th>{t('trade.orderColCost')}</Table.Th>
                          <Table.Th>{t('trade.orderColTag')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {trade.orders.map((ord) => (
                          <Table.Tr key={ord.order_id}>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="light"
                                color={ord.ft_order_side === 'sell' ? 'red' : 'green'}
                              >
                                {ord.ft_order_side}
                              </Badge>
                            </Table.Td>
                            <Table.Td>{ord.order_type}</Table.Td>
                            <Table.Td>
                              <Badge
                                size="xs"
                                variant="outline"
                                color={ord.is_open ? 'yellow' : 'gray'}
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
                            <Table.Td>{ord.ft_order_tag || '—'}</Table.Td>
                          </Table.Tr>
                        ))}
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
                          <Table.Th>{t('trade.customColKey')}</Table.Th>
                          <Table.Th>{t('trade.customColType')}</Table.Th>
                          <Table.Th>{t('trade.customColValue')}</Table.Th>
                          <Table.Th>{t('trade.customColUpdated')}</Table.Th>
                        </Table.Tr>
                      </Table.Thead>
                      <Table.Tbody>
                        {customData.map((item) => (
                          <Table.Tr key={item.key}>
                            <Table.Td ff="monospace" fw={600}>
                              {item.key}
                            </Table.Td>
                            <Table.Td>
                              <Badge size="xs" variant="outline">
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
