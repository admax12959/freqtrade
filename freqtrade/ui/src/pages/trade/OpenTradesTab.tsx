import { useEffect, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Button,
  Group,
  Table,
  Text,
  Tooltip,
  useComputedColorScheme,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconBan,
  IconChartCandle,
  IconEye,
  IconLogout,
  IconRefresh,
  IconTrash,
} from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { TradeSchema } from '@/core/api/types';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useHitstop } from '@/core/timing/useHitstop';
import { useImpactFrame } from '@/core/timing/useImpactFrame';
import { useBotStore } from '@/store/botStore';

export interface OpenTradesTabProps {
  botId: string;
  onInspectTrade: (trade: TradeSchema) => void;
  onRequestForceExit: (trade: TradeSchema) => void;
  onFocusPair?: (pair: string) => void;
}

interface OpenTradeRowProps {
  botId: string;
  trade: TradeSchema;
  impactBg?: string;
  onInspectTrade: (trade: TradeSchema) => void;
  onRequestForceExit: (trade: TradeSchema) => void;
  onFocusPair?: (pair: string) => void;
}

function OpenTradeRow({
  botId,
  trade,
  impactBg,
  onInspectTrade,
  onRequestForceExit,
  onFocusPair,
}: OpenTradeRowProps) {
  const { t } = useTranslation('trading');
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);

  const [reloading, setReloading] = useState(false);
  const cancelOrderHitstop = useHitstop({ durationMs: 400 });
  const deleteTradeHitstop = useHitstop({ durationMs: 400 });

  const pnlAbs = trade.total_profit_abs ?? trade.profit_abs ?? null;
  const pnlPct =
    trade.profit_pct ??
    (trade.profit_ratio !== null && trade.profit_ratio !== undefined
      ? trade.profit_ratio * 100
      : null);
  const isGain = (pnlAbs ?? pnlPct ?? 0) >= 0;

  const handleReload = async () => {
    setReloading(true);
    try {
      await freqtradeApi.reloadTrade(botId, trade.trade_id);
      notifications.show({
        color: 'blue',
        title: t('trade.actionReloadTrade'),
        message: t('trade.tradeReloaded', { id: trade.trade_id }),
      });
      await refreshLiveSnapshot(botId);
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
    cancelOrderHitstop.trigger(async () => {
      try {
        await freqtradeApi.cancelOpenOrder(botId, trade.trade_id);
        notifications.show({
          color: 'yellow',
          title: t('trade.actionCancelOrder'),
          message: t('trade.orderCancelled', { id: trade.trade_id }),
        });
        await refreshLiveSnapshot(botId);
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
    deleteTradeHitstop.trigger(async () => {
      try {
        await freqtradeApi.deleteTrade(botId, trade.trade_id);
        notifications.show({
          color: 'red',
          title: t('trade.actionDeleteTrade'),
          message: t('trade.tradeDeleted', { id: trade.trade_id }),
        });
        await refreshLiveSnapshot(botId);
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'deleteTrade' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  return (
    <Table.Tr
      bg={impactBg}
      data-testid={`open-trade-row-${trade.trade_id}`}
      style={{ cursor: 'pointer' }}
      onClick={() => onInspectTrade(trade)}
    >
      <Table.Td ff="monospace">#{trade.trade_id}</Table.Td>
      <Table.Td>
        <Group gap={6} wrap="nowrap">
          <Text size="sm" fw={600}>
            {trade.pair}
          </Text>
          {trade.has_open_orders ? (
            <Badge size="xs" color="yellow" variant="light">
              {t('trade.hasOpenOrders')}
            </Badge>
          ) : null}
        </Group>
      </Table.Td>
      <Table.Td>
        <Group gap={4} wrap="nowrap">
          <Badge size="xs" variant="light" color={trade.is_short ? 'orange' : 'green'}>
            {trade.is_short ? t('trade.sideShort') : t('trade.sideLong')}
          </Badge>
          {trade.leverage && trade.leverage > 1 ? (
            <Badge size="xs" variant="outline" color="violet">
              {trade.leverage}x
            </Badge>
          ) : null}
        </Group>
      </Table.Td>
      <Table.Td ff="monospace">
        {formatNullableNumber(trade.stake_amount, 3, ` ${trade.quote_currency}`)}
      </Table.Td>
      <Table.Td ff="monospace">{formatNullableNumber(trade.open_rate, 6)}</Table.Td>
      <Table.Td ff="monospace">{formatNullableNumber(trade.current_rate, 6)}</Table.Td>
      <Table.Td ff="monospace">
        <Text size="sm" fw={600} c={isGain ? 'green' : 'red'}>
          {formatNullableNumber(pnlAbs, 4)} ({formatNullablePercent(pnlPct)})
        </Text>
      </Table.Td>
      <Table.Td ff="monospace">
        {formatNullableNumber(trade.stop_loss_abs, 6)} (
        {formatNullablePercent(trade.stoploss_current_dist_pct)})
      </Table.Td>
      <Table.Td ff="monospace">
        {trade.open_timestamp
          ? dayjs(trade.open_timestamp).format('MM-DD HH:mm')
          : trade.open_date}
      </Table.Td>
      <Table.Td onClick={(e) => e.stopPropagation()}>
        <Group gap={4} wrap="nowrap">
          <Tooltip label={t('trade.actionForceExit')}>
            <ActionIcon
              size="sm"
              variant="light"
              color="red"
              aria-label={t('trade.actionForceExit')}
              onClick={() => onRequestForceExit(trade)}
            >
              <IconLogout size={14} />
            </ActionIcon>
          </Tooltip>

          <Tooltip label={t('trade.actionReloadTrade')}>
            <ActionIcon
              size="sm"
              variant="subtle"
              loading={reloading}
              aria-label={t('trade.actionReloadTrade')}
              onClick={() => void handleReload()}
            >
              <IconRefresh size={14} />
            </ActionIcon>
          </Tooltip>

          {trade.has_open_orders ? (
            cancelOrderHitstop.isArmed ? (
              <Button
                size="compact-xs"
                color="orange"
                variant="filled"
                onClick={handleCancelOrder}
              >
                {t('trade.armedCancelOrder')}
              </Button>
            ) : (
              <Tooltip label={t('trade.actionCancelOrder')}>
                <ActionIcon
                  size="sm"
                  variant="light"
                  color="yellow"
                  loading={cancelOrderHitstop.isExecuting}
                  aria-label={t('trade.actionCancelOrder')}
                  onClick={handleCancelOrder}
                >
                  <IconBan size={14} />
                </ActionIcon>
              </Tooltip>
            )
          ) : null}

          {deleteTradeHitstop.isArmed ? (
            <Button
              size="compact-xs"
              color="orange"
              variant="filled"
              onClick={handleDeleteTrade}
            >
              {t('trade.armedDeleteTrade')}
            </Button>
          ) : (
            <Tooltip label={t('trade.actionDeleteTrade')}>
              <ActionIcon
                size="sm"
                variant="subtle"
                color="red"
                loading={deleteTradeHitstop.isExecuting}
                aria-label={t('trade.actionDeleteTrade')}
                onClick={handleDeleteTrade}
              >
                <IconTrash size={14} />
              </ActionIcon>
            </Tooltip>
          )}

          {onFocusPair ? (
            <Tooltip label={t('trade.actionFocusChart')}>
              <ActionIcon
                size="sm"
                variant="subtle"
                color="blue"
                aria-label={t('trade.actionFocusChart')}
                onClick={() => onFocusPair(trade.pair)}
              >
                <IconChartCandle size={14} />
              </ActionIcon>
            </Tooltip>
          ) : null}

          <Tooltip label={t('trade.actionInspect')}>
            <ActionIcon
              size="sm"
              variant="subtle"
              aria-label={t('trade.actionInspect')}
              onClick={() => onInspectTrade(trade)}
            >
              <IconEye size={14} />
            </ActionIcon>
          </Tooltip>
        </Group>
      </Table.Td>
    </Table.Tr>
  );
}

export function OpenTradesTab({
  botId,
  onInspectTrade,
  onRequestForceExit,
  onFocusPair,
}: OpenTradesTabProps) {
  const { t } = useTranslation('trading');
  const colorScheme = useComputedColorScheme('dark', { getInitialValueInEffect: true });

  const openTrades = useBotStore((s) => s.runtimeByBot[botId]?.openTrades ?? []);
  const lastFillPulse = useBotStore((s) => s.runtimeByBot[botId]?.lastFillPulse ?? null);

  const impactFrame = useImpactFrame(180);

  useEffect(() => {
    if (!lastFillPulse) {
      return;
    }
    if (lastFillPulse.tradeId !== undefined) {
      impactFrame.triggerImpact(lastFillPulse.tradeId, lastFillPulse.polarity);
    } else if (lastFillPulse.pair) {
      for (const tr of openTrades) {
        if (tr.pair === lastFillPulse.pair) {
          impactFrame.triggerImpact(tr.trade_id, lastFillPulse.polarity);
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lastFillPulse?.seq]);

  if (openTrades.length === 0) {
    return (
      <Text size="sm" c="dimmed" py="md">
        {t('trade.emptyOpenTrades')}
      </Text>
    );
  }

  return (
    <Table.ScrollContainer minWidth={880}>
      <Table striped highlightOnHover verticalSpacing="xs">
        <Table.Thead>
          <Table.Tr>
            <Table.Th>{t('trade.colId')}</Table.Th>
            <Table.Th>{t('trade.colPair')}</Table.Th>
            <Table.Th>{t('trade.colSide')}</Table.Th>
            <Table.Th>{t('trade.colStake')}</Table.Th>
            <Table.Th>{t('trade.colOpenRate')}</Table.Th>
            <Table.Th>{t('trade.colCurrentRate')}</Table.Th>
            <Table.Th>{t('trade.colPnl')}</Table.Th>
            <Table.Th>{t('trade.colStopLoss')}</Table.Th>
            <Table.Th>{t('trade.colOpenDate')}</Table.Th>
            <Table.Th>{t('trade.colActions')}</Table.Th>
          </Table.Tr>
        </Table.Thead>
        <Table.Tbody>
          {openTrades.map((trade) => (
            <OpenTradeRow
              key={trade.trade_id}
              botId={botId}
              trade={trade}
              impactBg={impactFrame.getImpactBg(trade.trade_id, colorScheme)}
              onInspectTrade={onInspectTrade}
              onRequestForceExit={onRequestForceExit}
              onFocusPair={onFocusPair}
            />
          ))}
        </Table.Tbody>
      </Table>
    </Table.ScrollContainer>
  );
}
