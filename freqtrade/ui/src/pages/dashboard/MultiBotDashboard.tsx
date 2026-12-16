import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Group,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
  Title,
} from '@mantine/core';
import { IconAlertTriangle, IconArrowUpRight, IconRefresh } from '@tabler/icons-react';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { EChartBox } from '@/components/charts/EChartBox';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  BalancesResponse,
  BotProfile,
  ProfitSummary,
  ShowConfig,
  TradeSchema,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

interface MultiBotRow {
  bot: BotProfile;
  online: boolean;
  error: string | null;
  config: ShowConfig | null;
  profit: ProfitSummary | null;
  balance: BalancesResponse | null;
  openTrades: TradeSchema[];
}

export function MultiBotDashboard() {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const navigate = useNavigate();

  const bots = useBotStore((s) => s.bots);
  const selectBot = useBotStore((s) => s.selectBot);

  const [rows, setRows] = useState<MultiBotRow[]>([]);
  const [loading, setLoading] = useState(false);
  const showSkeleton = useDelayedBusy(loading);

  const fetchAllBots = useCallback(async () => {
    const token = resourceCoordinator.begin('dashboard:multi-bot', '__all__');
    setLoading(true);
    try {
      const settled = await Promise.allSettled(
        bots.map(async (bot): Promise<MultiBotRow> => {
          const [cfgRes, profitRes, balanceRes, statusRes] = await Promise.allSettled([
            freqtradeApi.showConfig(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
            freqtradeApi.profit(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
            freqtradeApi.balance(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
            freqtradeApi.status(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
          ]);

          const online = cfgRes.status === 'fulfilled' || balanceRes.status === 'fulfilled';
          const firstErr =
            cfgRes.status === 'rejected'
              ? cfgRes.reason
              : balanceRes.status === 'rejected'
                ? balanceRes.reason
                : null;
          const error =
            !online && firstErr
              ? firstErr instanceof Error
                ? firstErr.message
                : String(firstErr)
              : null;

          return {
            bot,
            online,
            error,
            config: cfgRes.status === 'fulfilled' ? cfgRes.value : null,
            profit: profitRes.status === 'fulfilled' ? profitRes.value : null,
            balance: balanceRes.status === 'fulfilled' ? balanceRes.value : null,
            openTrades: statusRes.status === 'fulfilled' ? statusRes.value : [],
          };
        }),
      );

      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }

      const nextRows: MultiBotRow[] = settled.map((item, idx) => {
        if (item.status === 'fulfilled') {
          return item.value;
        }
        return {
          bot: bots[idx],
          online: false,
          error: item.reason instanceof Error ? item.reason.message : String(item.reason),
          config: null,
          profit: null,
          balance: null,
          openTrades: [],
        };
      });

      setRows(nextRows);
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoading(false);
      }
    }
  }, [bots]);

  useEffect(() => {
    void fetchAllBots();
    return () => {
      resourceCoordinator.abort('dashboard:multi-bot');
    };
  }, [fetchAllBots]);

  const summary = useMemo(() => {
    let onlineCount = 0;
    let totalBalance = 0;
    let totalClosedPnl = 0;
    let totalOpenTrades = 0;
    let hasOffline = false;

    for (const r of rows) {
      if (r.online) {
        onlineCount += 1;
        totalBalance += r.balance?.total ?? 0;
        totalClosedPnl += r.profit?.profit_closed_coin ?? 0;
        totalOpenTrades += r.openTrades.length;
      } else {
        hasOffline = true;
      }
    }
    return { onlineCount, totalBalance, totalClosedPnl, totalOpenTrades, hasOffline };
  }, [rows]);

  const compareChartOption = useMemo<echarts.EChartsOption | null>(() => {
    const healthy = rows.filter((r) => r.online);
    if (healthy.length === 0) {
      return null;
    }
    const names = healthy.map((r) => r.bot.name);
    const balances = healthy.map((r) => Number((r.balance?.total ?? 0).toFixed(2)));
    const pnls = healthy.map((r) => ({
      value: Number((r.profit?.profit_closed_coin ?? 0).toFixed(4)),
      itemStyle: { color: (r.profit?.profit_closed_coin ?? 0) >= 0 ? 'teal' : 'crimson' },
    }));

    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      legend: { top: 0 },
      grid: { left: 56, right: 56, top: 36, bottom: 28 },
      xAxis: { type: 'category', data: names },
      yAxis: [
        { type: 'value', name: t('dashboard.balance') },
        { type: 'value', name: t('dashboard.closedPnl') },
      ],
      series: [
        {
          name: t('dashboard.totalBalance'),
          type: 'bar',
          yAxisIndex: 0,
          itemStyle: { color: 'steelblue' },
          data: balances,
        },
        {
          name: t('dashboard.closedPnl'),
          type: 'bar',
          yAxisIndex: 1,
          data: pnls,
        },
      ],
    };
  }, [rows, t]);

  return (
    <Stack gap="md">
      <Group justify="space-between" wrap="wrap">
        <Title order={5}>{t('dashboard.multiTitle')}</Title>
        <Button
          size="xs"
          variant="light"
          leftSection={<IconRefresh size={14} />}
          loading={loading}
          onClick={() => void fetchAllBots()}
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      {summary.hasOffline ? (
        <Alert color="yellow" variant="light" icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{t('dashboard.partialFailureHint')}</Text>
        </Alert>
      ) : null}

      {showSkeleton && rows.length === 0 ? (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }}>
          <Skeleton h={88} radius="md" />
          <Skeleton h={88} radius="md" />
          <Skeleton h={88} radius="md" />
          <Skeleton h={88} radius="md" />
        </SimpleGrid>
      ) : (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }}>
          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.multiOnlineBots')}
            </Text>
            <Text size="xl" fw={700} mt={4}>
              {summary.onlineCount} / {rows.length}
            </Text>
          </Card>
          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.multiTotalBalance')}
            </Text>
            <Text size="xl" fw={700} mt={4} ff="monospace">
              {formatNullableNumber(summary.totalBalance, 2)}
            </Text>
          </Card>
          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.multiTotalClosedPnl')}
            </Text>
            <Text
              size="xl"
              fw={700}
              mt={4}
              ff="monospace"
              c={summary.totalClosedPnl >= 0 ? 'green' : 'red'}
            >
              {formatNullableNumber(summary.totalClosedPnl, 4)}
            </Text>
          </Card>
          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.multiTotalOpenTrades')}
            </Text>
            <Text size="xl" fw={700} mt={4} ff="monospace">
              {summary.totalOpenTrades}
            </Text>
          </Card>
        </SimpleGrid>
      )}

      {compareChartOption ? (
        <Card withBorder radius="md" p="md">
          <Title order={5} mb="xs">
            {t('dashboard.multiCompareChart')}
          </Title>
          <EChartBox option={compareChartOption} height={260} />
        </Card>
      ) : null}

      <Card withBorder radius="md" p="md">
        <Table.ScrollContainer minWidth={720}>
          <Table striped highlightOnHover verticalSpacing="xs">
            <Table.Thead>
              <Table.Tr>
                <Table.Th>{t('dashboard.botName')}</Table.Th>
                <Table.Th>{t('dashboard.status')}</Table.Th>
                <Table.Th>{t('dashboard.runMode')}</Table.Th>
                <Table.Th>{t('dashboard.strategy')}</Table.Th>
                <Table.Th>{t('dashboard.totalBalance')}</Table.Th>
                <Table.Th>{t('dashboard.closedPnl')}</Table.Th>
                <Table.Th>{t('dashboard.winRate')}</Table.Th>
                <Table.Th>{t('dashboard.openTrades')}</Table.Th>
                <Table.Th>{t('trade.colActions')}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {rows.map((r) => {
                const winrate = r.profit
                  ? safeRatio(r.profit.winning_trades, r.profit.closed_trade_count)
                  : null;
                const stake = r.balance?.stake ?? r.config?.stake_currency ?? '';
                return (
                  <Table.Tr key={r.bot.id}>
                    <Table.Td>
                      <Stack gap={0}>
                        <Text size="sm" fw={600}>
                          {r.bot.name}
                        </Text>
                        <Text size="xs" c="dimmed">
                          {r.bot.baseUrl || 'same-origin'}
                        </Text>
                      </Stack>
                    </Table.Td>
                    <Table.Td>
                      <Badge size="sm" color={r.online ? 'green' : 'red'} variant="light">
                        {r.online ? t('dashboard.online') : t('dashboard.offline')}
                      </Badge>
                    </Table.Td>
                    <Table.Td>
                      <Badge size="xs" variant="outline">
                        {r.config?.runmode ?? '—'}
                      </Badge>
                    </Table.Td>
                    <Table.Td>{r.config?.strategy ?? '—'}</Table.Td>
                    <Table.Td ff="monospace">
                      {r.balance
                        ? formatNullableNumber(r.balance.total, 2, stake ? ` ${stake}` : '')
                        : '—'}
                    </Table.Td>
                    <Table.Td ff="monospace">
                      {r.profit ? (
                        <Text
                          size="sm"
                          c={r.profit.profit_closed_coin >= 0 ? 'green' : 'red'}
                        >
                          {formatNullableNumber(
                            r.profit.profit_closed_coin,
                            4,
                            stake ? ` ${stake}` : '',
                          )}{' '}
                          ({formatNullablePercent(r.profit.profit_closed_percent)})
                        </Text>
                      ) : (
                        <Text size="xs" c="dimmed">
                          {r.error ?? '—'}
                        </Text>
                      )}
                    </Table.Td>
                    <Table.Td ff="monospace">
                      {formatNullablePercent(winrate, { isRatio: true, decimals: 1 })}
                    </Table.Td>
                    <Table.Td ff="monospace">{r.online ? r.openTrades.length : '—'}</Table.Td>
                    <Table.Td>
                      <Button
                        size="xs"
                        variant="light"
                        rightSection={<IconArrowUpRight size={13} />}
                        onClick={() => {
                          selectBot(r.bot.id);
                          navigate('/trade');
                        }}
                      >
                        {t('dashboard.switchAndTrade')}
                      </Button>
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      </Card>
    </Stack>
  );
}
