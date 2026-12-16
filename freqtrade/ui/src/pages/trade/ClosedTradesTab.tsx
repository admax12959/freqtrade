import { useCallback, useEffect, useState } from 'react';
import {
  Badge,
  Button,
  Group,
  Pagination,
  Skeleton,
  Stack,
  Table,
  Text,
} from '@mantine/core';
import { IconRefresh } from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { TradeSchema } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

const PAGE_SIZE = 25;

export interface ClosedTradesTabProps {
  botId: string;
  onInspectTrade: (trade: TradeSchema) => void;
}

export function ClosedTradesTab({ botId, onInspectTrade }: ClosedTradesTabProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');

  const [page, setPage] = useState(1);
  const [trades, setTrades] = useState<TradeSchema[]>([]);
  const [totalTrades, setTotalTrades] = useState(0);
  const [loading, setLoading] = useState(false);

  const showSkeleton = useDelayedBusy(loading);

  const fetchPage = useCallback(
    async (targetBotId: string, targetPage: number) => {
      const key = `trade:closed:${targetBotId}`;
      const token = resourceCoordinator.begin(key, targetBotId);
      setLoading(true);
      try {
        const res = await freqtradeApi.trades(
          targetBotId,
          { limit: PAGE_SIZE, offset: (targetPage - 1) * PAGE_SIZE, order_by_id: false },
          { signal: token.signal },
        );
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setTrades(res.trades);
        setTotalTrades(res.total_trades);
      } catch {
        if (!resourceCoordinator.isCurrent(token)) {
          return;
        }
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }
    },
    [],
  );

  useEffect(() => {
    setPage(1);
    void fetchPage(botId, 1);
    return () => {
      resourceCoordinator.abort(`trade:closed:${botId}`);
    };
  }, [botId, fetchPage]);

  const handlePageChange = (nextPage: number) => {
    setPage(nextPage);
    void fetchPage(botId, nextPage);
  };

  const totalPages = Math.max(1, Math.ceil(totalTrades / PAGE_SIZE));

  return (
    <Stack gap="sm">
      <Group justify="space-between" wrap="wrap">
        <Text size="xs" c="dimmed">
          {t('trade.totalTradesCount', { total: totalTrades })}
        </Text>
        <Button
          size="xs"
          variant="subtle"
          leftSection={<IconRefresh size={14} />}
          loading={loading}
          onClick={() => void fetchPage(botId, page)}
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      {showSkeleton && trades.length === 0 ? (
        <Stack gap="xs">
          <Skeleton h={32} radius="sm" />
          <Skeleton h={32} radius="sm" />
          <Skeleton h={32} radius="sm" />
        </Stack>
      ) : trades.length === 0 ? (
        <Text size="sm" c="dimmed" py="sm">
          {t('trade.emptyClosedTrades')}
        </Text>
      ) : (
        <Table.ScrollContainer minWidth={820}>
          <Table striped highlightOnHover verticalSpacing="xs">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t('trade.colId')}</Table.Th>
                <Table.Th>{t('trade.colPair')}</Table.Th>
                <Table.Th>{t('trade.colSide')}</Table.Th>
                <Table.Th>{t('trade.colStake')}</Table.Th>
                <Table.Th>{t('trade.colOpenRate')}</Table.Th>
                <Table.Th>{t('trade.colCloseRate')}</Table.Th>
                <Table.Th>{t('trade.colPnl')}</Table.Th>
                <Table.Th>{t('trade.colExitReason')}</Table.Th>
                <Table.Th>{t('trade.colCloseDate')}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {trades.map((tr) => {
                const pnlAbs = tr.close_profit_abs ?? tr.profit_abs ?? null;
                const pnlPct =
                  tr.close_profit_pct ??
                  (tr.close_profit !== null && tr.close_profit !== undefined
                    ? tr.close_profit * 100
                    : null);
                const isGain = (pnlAbs ?? pnlPct ?? 0) >= 0;
                return (
                  <Table.Tr
                    key={tr.trade_id}
                    style={{ cursor: 'pointer' }}
                    onClick={() => onInspectTrade(tr)}
                  >
                    <Table.Td ff="monospace">#{tr.trade_id}</Table.Td>
                    <Table.Td fw={600}>{tr.pair}</Table.Td>
                    <Table.Td>
                      <Badge size="xs" variant="light" color={tr.is_short ? 'orange' : 'green'}>
                        {tr.is_short ? t('trade.sideShort') : t('trade.sideLong')}
                      </Badge>
                    </Table.Td>
                    <Table.Td ff="monospace">
                      {formatNullableNumber(tr.stake_amount, 3, ` ${tr.quote_currency}`)}
                    </Table.Td>
                    <Table.Td ff="monospace">{formatNullableNumber(tr.open_rate, 6)}</Table.Td>
                    <Table.Td ff="monospace">{formatNullableNumber(tr.close_rate, 6)}</Table.Td>
                    <Table.Td ff="monospace">
                      <Text size="sm" fw={600} c={isGain ? 'green' : 'red'}>
                        {formatNullableNumber(pnlAbs, 4)} ({formatNullablePercent(pnlPct)})
                      </Text>
                    </Table.Td>
                    <Table.Td>
                      <Badge size="xs" variant="outline" color="gray">
                        {tr.exit_reason || '—'}
                      </Badge>
                    </Table.Td>
                    <Table.Td ff="monospace">
                      {tr.close_timestamp
                        ? dayjs(tr.close_timestamp).format('MM-DD HH:mm')
                        : tr.close_date || '—'}
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      )}

      {totalPages > 1 ? (
        <Group justify="center">
          <Pagination value={page} onChange={handlePageChange} total={totalPages} size="sm" />
        </Group>
      ) : null}
    </Stack>
  );
}
