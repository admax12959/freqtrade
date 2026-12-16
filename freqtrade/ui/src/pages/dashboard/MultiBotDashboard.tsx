import { useCallback, useEffect, useMemo, useState } from 'react';
import {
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
  Tooltip,
} from '@mantine/core';
import { IconArrowUpRight, IconRefresh } from '@tabler/icons-react';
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
          let cfg: ShowConfig | null = null;
          let cfgError: string | null = null;
          try {
            cfg = await freqtradeApi.showConfig(bot.id, { signal: token.signal, timeoutMs: 8_000 });
          } catch (err) {
            cfgError = err instanceof Error ? err.message : String(err);
          }

          if (cfg && cfg.runmode.toLowerCase() === 'webserver') {
            return {
              bot,
              online: true,
              error: null,
              config: cfg,
              profit: null,
              balance: null,
              openTrades: [],
            };
          }

          const [profitRes, balanceRes, statusRes] = await Promise.allSettled([
            freqtradeApi.profit(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
            freqtradeApi.balance(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
            freqtradeApi.status(bot.id, { signal: token.signal, timeoutMs: 8_000 }),
          ]);

          const online = cfg !== null || balanceRes.status === 'fulfilled';
          const firstErr =
            cfgError ??
            (balanceRes.status === 'rejected'
              ? balanceRes.reason instanceof Error
                ? balanceRes.reason.message
                : String(balanceRes.reason)
              : null);

          return {
            bot,
            online,
            error: !online ? firstErr : null,
            config: cfg,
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
    let totalOpenTrades = 0;
    const balanceByUnit = new Map<string, number>();
    const pnlByUnit = new Map<string, number>();
    let totalFiatBalance = 0;
    let totalFiatPnl = 0;
    const fiatSymbols = new Set<string>();
    let allHaveFiat = true;
    let tradingBotCount = 0;

    for (const r of rows) {
      if (!r.online) {
        continue;
      }
      onlineCount += 1;
      if (r.config?.runmode?.toLowerCase() === 'webserver') {
        continue;
      }
      tradingBotCount += 1;
      totalOpenTrades += r.openTrades.length;

      const stake = r.balance?.stake || r.config?.stake_currency || '';
      if (r.balance) {
        balanceByUnit.set(stake, (balanceByUnit.get(stake) ?? 0) + r.balance.total);
        if (r.balance.symbol) {
          fiatSymbols.add(r.balance.symbol);
          totalFiatBalance += r.balance.value ?? 0;
        } else {
          allHaveFiat = false;
        }
      }
      if (r.profit) {
        pnlByUnit.set(stake, (pnlByUnit.get(stake) ?? 0) + r.profit.profit_closed_coin);
        if (r.balance?.symbol) {
          totalFiatPnl += r.profit.profit_closed_fiat ?? 0;
        }
      }
    }

    const useFiat =
      tradingBotCount > 0 && allHaveFiat && fiatSymbols.size === 1 && balanceByUnit.size > 1;
    const singleFiat = useFiat ? Array.from(fiatSymbols)[0] : null;
    const mixedCurrencies = !useFiat && balanceByUnit.size > 1;

    const formatUnitMap = (m: Map<string, number>, decimals: number) => {
      if (m.size === 0) {
        return '—';
      }
      return Array.from(m.entries())
        .map(([unit, val]) => `${formatNullableNumber(val, decimals)}${unit ? ` ${unit}` : ''}`)
        .join(' + ');
    };

    const balanceDisplay = singleFiat
      ? `${formatNullableNumber(totalFiatBalance, 2)} ${singleFiat}`
      : formatUnitMap(balanceByUnit, 2);

    const pnlDisplay = singleFiat
      ? `${formatNullableNumber(totalFiatPnl, 2)} ${singleFiat}`
      : formatUnitMap(pnlByUnit, 4);

    const singlePnlPositive = singleFiat
      ? totalFiatPnl >= 0
      : pnlByUnit.size === 1
        ? Array.from(pnlByUnit.values())[0] >= 0
        : undefined;

    return {
      onlineCount,
      totalOpenTrades,
      balanceDisplay,
      pnlDisplay,
      singlePnlPositive,
      mixedCurrencies,
      useFiat,
    };
  }, [rows]);

  const compareChartOption = useMemo<echarts.EChartsOption | null>(() => {
    const healthy = rows.filter(
      (r) => r.online && r.config?.runmode?.toLowerCase() !== 'webserver' && (r.balance || r.profit),
    );
    if (healthy.length === 0) {
      return null;
    }
    const useFiat = summary.useFiat;
    const names = healthy.map((r) => {
      const stake = r.balance?.stake ?? r.config?.stake_currency ?? '';
      return !useFiat && summary.mixedCurrencies && stake ? `${r.bot.name} (${stake})` : r.bot.name;
    });
    const balances = healthy.map((r) =>
      Number((useFiat ? (r.balance?.value ?? 0) : (r.balance?.total ?? 0)).toFixed(2)),
    );
    const pnls = healthy.map((r) => {
      const val = useFiat ? (r.profit?.profit_closed_fiat ?? 0) : (r.profit?.profit_closed_coin ?? 0);
      return {
        value: Number(val.toFixed(4)),
        itemStyle: { color: val >= 0 ? 'teal' : 'crimson' },
      };
    });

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
  }, [rows, summary.mixedCurrencies, summary.useFiat, t]);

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
              {summary.balanceDisplay}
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
              c={
                summary.singlePnlPositive === undefined
                  ? undefined
                  : summary.singlePnlPositive
                    ? 'green'
                    : 'red'
              }
            >
              {summary.pnlDisplay}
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
          <Group justify="space-between" mb="xs" wrap="wrap">
            <Title order={5}>{t('dashboard.multiCompareChart')}</Title>
            {summary.mixedCurrencies ? (
              <Badge size="xs" variant="outline" color="gray" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                {t('dashboard.multiCurrencyNote')}
              </Badge>
            ) : null}
          </Group>
          <EChartBox option={compareChartOption} height={260} />
        </Card>
      ) : null}

      <Card withBorder radius="md" p="md">
        <Table.ScrollContainer minWidth={640}>
          <Table striped highlightOnHover verticalSpacing="xs">
            <Table.Thead>
              <Table.Tr>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.botName')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.status')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.strategy')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.totalBalance')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.closedPnl')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colActions')}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {rows.map((r) => {
                const winrate = r.profit
                  ? safeRatio(r.profit.winning_trades, r.profit.closed_trade_count)
                  : null;
                const stake = r.balance?.stake ?? r.config?.stake_currency ?? '';
                const isWebserver = r.config?.runmode?.toLowerCase() === 'webserver';
                return (
                  <Table.Tr key={r.bot.id}>
                    <Table.Td>
                      <Tooltip label={r.bot.baseUrl || 'same-origin'}>
                        <Text size="sm" fw={600}>
                          {r.bot.name}
                        </Text>
                      </Tooltip>
                    </Table.Td>
                    <Table.Td>
                      <Group gap={4} wrap="nowrap">
                        <Badge
                          size="sm"
                          color={r.online ? 'green' : 'red'}
                          variant="light"
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {r.online ? t('dashboard.online') : t('dashboard.offline')}
                        </Badge>
                        {r.config?.runmode ? (
                          <Badge
                            size="xs"
                            variant="outline"
                            style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                          >
                            {r.config.runmode}
                          </Badge>
                        ) : null}
                      </Group>
                    </Table.Td>
                    <Table.Td>{r.config?.strategy ?? '—'}</Table.Td>
                    <Table.Td ff="monospace">
                      {isWebserver
                        ? '—'
                        : r.balance
                          ? formatNullableNumber(r.balance.total, 2, stake ? ` ${stake}` : '')
                          : '—'}
                    </Table.Td>
                    <Table.Td ff="monospace">
                      {isWebserver ? (
                        '—'
                      ) : r.profit ? (
                        <Tooltip
                          label={`${t('dashboard.winRate')}: ${formatNullablePercent(winrate, { isRatio: true, decimals: 1 })} · ${t('dashboard.openTrades')}: ${r.openTrades.length}`}
                        >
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
                        </Tooltip>
                      ) : (
                        <Text size="xs" c="dimmed">
                          {r.error ?? '—'}
                        </Text>
                      )}
                    </Table.Td>
                    <Table.Td>
                      <Button
                        size="xs"
                        variant="light"
                        rightSection={<IconArrowUpRight size={13} />}
                        onClick={() => {
                          selectBot(r.bot.id);
                          navigate(isWebserver ? '/backtest' : '/trade');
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
