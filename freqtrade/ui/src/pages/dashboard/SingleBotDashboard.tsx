import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Grid,
  Group,
  NumberFormatter,
  SegmentedControl,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
  Title,
} from '@mantine/core';
import {
  IconArrowUpRight,
  IconChartBar,
  IconInfoCircle,
  IconRefresh,
  IconWallet,
} from '@tabler/icons-react';
import dayjs from 'dayjs';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { EChartBox } from '@/components/charts/EChartBox';
import { ApprovalQueueCard } from '@/components/trading/ApprovalQueueCard';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  BalancesResponse,
  CountResponse,
  DailyWeeklyMonthlyResponse,
  ProfitAllResponse,
  ProfitSummary,
  TradeSchema,
  WalletHistoryResponse,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { toEpochMs } from '@/core/ws/dfPatcher';
import { useBotStore } from '@/store/botStore';

type ProfitScope = 'all' | 'long' | 'short';
type PeriodKind = 'daily' | 'weekly' | 'monthly';

interface DashboardDataState {
  profitAll: ProfitAllResponse | null;
  balance: BalancesResponse | null;
  historicBalance: WalletHistoryResponse | null;
  count: CountResponse | null;
  closedTrades: TradeSchema[];
  totalClosedTrades: number;
  periodData: DailyWeeklyMonthlyResponse | null;
}

const EMPTY_DATA: DashboardDataState = {
  profitAll: null,
  balance: null,
  historicBalance: null,
  count: null,
  closedTrades: [],
  totalClosedTrades: 0,
  periodData: null,
};

function toFiniteNumber(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v)) {
    return v;
  }
  if (typeof v === 'string' && v.trim() !== '') {
    const parsed = Number(v);
    return Number.isFinite(parsed) ? parsed : null;
  }
  return null;
}

function ratioMetricOrNull(
  value: number | null | undefined,
  closedCount: number,
): number | null {
  if (closedCount <= 0 || value === null || value === undefined || !Number.isFinite(value)) {
    return null;
  }
  return value;
}

export function SingleBotDashboard({ botId }: { botId: string }) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const navigate = useNavigate();

  const runtime = useBotStore((s) => s.runtimeByBot[botId]);
  const runMode = runtime?.runMode ?? 'unknown';
  const isTradingMode = runMode === 'live' || runMode === 'dry_run';
  const openTrades = runtime?.openTrades ?? [];
  const stakeCurrency = runtime?.showConfig?.stake_currency ?? 'USDT';

  const [profitScope, setProfitScope] = useState<ProfitScope>('all');
  const [periodKind, setPeriodKind] = useState<PeriodKind>('daily');
  const [showAllPeriods, setShowAllPeriods] = useState(false);
  const [data, setData] = useState<DashboardDataState>(EMPTY_DATA);
  const [loading, setLoading] = useState(false);
  const [periodLoading, setPeriodLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const showSkeleton = useDelayedBusy(loading);
  const showPeriodSkeleton = useDelayedBusy(periodLoading);

  const fetchPeriod = useCallback(
    async (targetBotId: string, kind: PeriodKind) => {
      const token = resourceCoordinator.begin(`dashboard:period:${targetBotId}`, targetBotId);
      setPeriodLoading(true);
      try {
        const res =
          kind === 'daily'
            ? await freqtradeApi.daily(targetBotId, 30, { signal: token.signal })
            : kind === 'weekly'
              ? await freqtradeApi.weekly(targetBotId, 24, { signal: token.signal })
              : await freqtradeApi.monthly(targetBotId, 12, { signal: token.signal });
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setData((prev) => ({ ...prev, periodData: res }));
      } catch {
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setData((prev) => ({ ...prev, periodData: null }));
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setPeriodLoading(false);
        }
      }
    },
    [],
  );

  const fetchAll = useCallback(
    async (targetBotId: string, kind: PeriodKind) => {
      const token = resourceCoordinator.begin(`dashboard:main:${targetBotId}`, targetBotId);
      setLoading(true);
      setErrorMsg(null);

      try {
        const [profitAllRes, profitFallbackRes, balanceRes, histRes, countRes, tradesRes] =
          await Promise.allSettled([
            freqtradeApi.profitAll(targetBotId, { signal: token.signal }),
            freqtradeApi.profit(targetBotId, { signal: token.signal }),
            freqtradeApi.balance(targetBotId, { signal: token.signal }),
            freqtradeApi.historicBalance(targetBotId, { signal: token.signal }),
            freqtradeApi.count(targetBotId, { signal: token.signal }),
            freqtradeApi.trades(targetBotId, { limit: 1000, offset: 0 }, { signal: token.signal }),
          ]);

        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }

        let resolvedProfitAll: ProfitAllResponse | null = null;
        if (profitAllRes.status === 'fulfilled' && profitAllRes.value?.all) {
          resolvedProfitAll = profitAllRes.value;
        } else if (profitFallbackRes.status === 'fulfilled') {
          resolvedProfitAll = { all: profitFallbackRes.value };
        }

        const closedTrades =
          tradesRes.status === 'fulfilled'
            ? tradesRes.value.trades.filter((tr) => !tr.is_open)
            : [];
        const totalClosedTrades =
          tradesRes.status === 'fulfilled' ? tradesRes.value.total_trades : 0;

        const allFailed =
          !resolvedProfitAll &&
          balanceRes.status === 'rejected' &&
          countRes.status === 'rejected';

        if (allFailed) {
          const reason =
            balanceRes.status === 'rejected' && balanceRes.reason instanceof Error
              ? balanceRes.reason.message
              : 'Unable to fetch bot metrics';
          setErrorMsg(reason);
        }

        setData((prev) => ({
          ...prev,
          profitAll: resolvedProfitAll,
          balance: balanceRes.status === 'fulfilled' ? balanceRes.value : null,
          historicBalance: histRes.status === 'fulfilled' ? histRes.value : null,
          count: countRes.status === 'fulfilled' ? countRes.value : null,
          closedTrades,
          totalClosedTrades,
        }));
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }

      void fetchPeriod(targetBotId, kind);
    },
    [fetchPeriod],
  );

  useEffect(() => {
    setProfitScope('all');
    setShowAllPeriods(false);
    setData(EMPTY_DATA);
    if (!isTradingMode) {
      return () => {
        resourceCoordinator.abort(`dashboard:main:${botId}`);
        resourceCoordinator.abort(`dashboard:period:${botId}`);
      };
    }
    void fetchAll(botId, periodKind);
    return () => {
      resourceCoordinator.abort(`dashboard:main:${botId}`);
      resourceCoordinator.abort(`dashboard:period:${botId}`);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [botId, isTradingMode]);

  const handlePeriodChange = (next: string) => {
    const kind = next as PeriodKind;
    setPeriodKind(kind);
    void fetchPeriod(botId, kind);
  };

  const activeProfit: ProfitSummary | null = useMemo(() => {
    if (!data.profitAll) {
      return null;
    }
    if (profitScope === 'long') {
      return data.profitAll.long ?? data.profitAll.all;
    }
    if (profitScope === 'short') {
      return data.profitAll.short ?? data.profitAll.all;
    }
    return data.profitAll.all;
  }, [data.profitAll, profitScope]);

  const closedTradeCount = activeProfit?.closed_trade_count ?? 0;
  const computedWinrate = useMemo(() => {
    if (!activeProfit) {
      return null;
    }
    return safeRatio(activeProfit.winning_trades, activeProfit.closed_trade_count);
  }, [activeProfit]);

  const historicBalanceOption = useMemo<echarts.EChartsOption | null>(() => {
    const hb = data.historicBalance;
    if (!hb || !Array.isArray(hb.data) || hb.data.length === 0) {
      return null;
    }
    const cols = hb.columns ?? [];
    const dateIdx = cols.indexOf('date') >= 0 ? cols.indexOf('date') : 0;
    const totalIdx =
      cols.indexOf('total_quote') >= 0
        ? cols.indexOf('total_quote')
        : cols.indexOf('balance') >= 0
          ? cols.indexOf('balance')
          : cols.length > 1
            ? 1
            : -1;
    const botIdx = cols.indexOf('bot_managed_quote');

    if (totalIdx < 0) {
      return null;
    }

    const timestamps: number[] = [];
    const labels: string[] = [];
    const totalSeries: Array<number | null> = [];
    const botSeries: Array<number | null> = [];

    for (const row of hb.data) {
      const ms = toEpochMs(row[dateIdx]) ?? 0;
      timestamps.push(ms);
      labels.push(ms ? dayjs(ms).format('YYYY-MM-DD HH:mm') : String(row[dateIdx] ?? ''));
      totalSeries.push(toFiniteNumber(row[totalIdx]));
      if (botIdx >= 0) {
        botSeries.push(toFiniteNumber(row[botIdx]));
      }
    }

    let captureMarkIdx: number | null = null;
    if (hb.capture_start_ts) {
      const targetMs = toEpochMs(hb.capture_start_ts);
      if (targetMs !== null && timestamps.length > 0) {
        let bestIdx = 0;
        let bestDiff = Math.abs(timestamps[0] - targetMs);
        for (let i = 1; i < timestamps.length; i += 1) {
          const diff = Math.abs(timestamps[i] - targetMs);
          if (diff < bestDiff) {
            bestDiff = diff;
            bestIdx = i;
          }
        }
        captureMarkIdx = bestIdx;
      }
    }

    const series: echarts.SeriesOption[] = [
      {
        name: t('dashboard.totalBalance'),
        type: 'line',
        data: totalSeries,
        smooth: true,
        showSymbol: false,
        areaStyle: { opacity: 0.14 },
        lineStyle: { width: 2, color: 'teal' },
        itemStyle: { color: 'teal' },
        markLine:
          captureMarkIdx !== null
            ? {
                symbol: 'none',
                label: { formatter: t('dashboard.captureStartMarker') },
                lineStyle: { type: 'dashed', color: 'orange' },
                data: [{ xAxis: captureMarkIdx }],
              }
            : undefined,
      },
    ];

    if (botIdx >= 0 && botSeries.some((v) => v !== null)) {
      series.push({
        name: t('dashboard.botManagedBalance'),
        type: 'line',
        data: botSeries,
        smooth: true,
        showSymbol: false,
        lineStyle: { width: 1.5, type: 'dashed', color: 'dodgerblue' },
        itemStyle: { color: 'dodgerblue' },
      });
    }

    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      legend: { top: 0 },
      grid: { left: 56, right: 20, top: 34, bottom: 28 },
      xAxis: { type: 'category', data: labels },
      yAxis: { type: 'value', scale: true },
      series,
    };
  }, [data.historicBalance, t]);

  const periodChartOption = useMemo<echarts.EChartsOption | null>(() => {
    const records = data.periodData?.data ?? [];
    if (records.length === 0) {
      return null;
    }
    const ordered = [...records].reverse();
    const dates = ordered.map((r) => r.date);
    const absProfits = ordered.map((r) => ({
      value: Number.isFinite(r.abs_profit) ? r.abs_profit : 0,
      itemStyle: { color: r.abs_profit >= 0 ? 'teal' : 'crimson' },
    }));
    const relProfits = ordered.map((r) =>
      Number.isFinite(r.rel_profit) ? Number((r.rel_profit * 100).toFixed(2)) : 0,
    );

    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      legend: { top: 0 },
      grid: { left: 56, right: 50, top: 34, bottom: 28 },
      xAxis: { type: 'category', data: dates },
      yAxis: [
        { type: 'value', name: data.periodData?.stake_currency ?? stakeCurrency },
        { type: 'value', name: '%' },
      ],
      series: [
        {
          name: t('dashboard.absProfit'),
          type: 'bar',
          yAxisIndex: 0,
          data: absProfits,
        },
        {
          name: t('dashboard.relProfit'),
          type: 'line',
          yAxisIndex: 1,
          smooth: true,
          showSymbol: false,
          lineStyle: { color: 'orange', width: 2 },
          itemStyle: { color: 'orange' },
          data: relProfits,
        },
      ],
    };
  }, [data.periodData, stakeCurrency, t]);

  const { profitDistOption, cumProfitOption } = useMemo(() => {
    const closed = [...data.closedTrades]
      .filter((tr) => tr.close_timestamp !== null && tr.close_timestamp !== undefined)
      .sort((a, b) => (a.close_timestamp ?? 0) - (b.close_timestamp ?? 0));

    if (closed.length === 0) {
      return { profitDistOption: null, cumProfitOption: null };
    }

    // Cumulative profit series
    let runningAbs = 0;
    const cumDates: string[] = [];
    const cumValues: number[] = [];
    const pctValues: number[] = [];

    for (const tr of closed) {
      const absPnl = tr.close_profit_abs ?? tr.profit_abs ?? 0;
      const pctPnl =
        tr.close_profit_pct ??
        (tr.close_profit !== null && tr.close_profit !== undefined ? tr.close_profit * 100 : 0);
      runningAbs += Number.isFinite(absPnl) ? absPnl : 0;
      cumDates.push(
        tr.close_timestamp ? dayjs(tr.close_timestamp).format('MM-DD HH:mm') : `#${tr.trade_id}`,
      );
      cumValues.push(Number(runningAbs.toFixed(4)));
      if (Number.isFinite(pctPnl)) {
        pctValues.push(pctPnl);
      }
    }

    const cumOption: echarts.EChartsOption = {
      animation: false,
      tooltip: { trigger: 'axis' },
      grid: { left: 56, right: 20, top: 20, bottom: 28 },
      xAxis: { type: 'category', data: cumDates },
      yAxis: { type: 'value', scale: true },
      series: [
        {
          name: t('dashboard.cumProfitTitle'),
          type: 'line',
          data: cumValues,
          showSymbol: false,
          areaStyle: { opacity: 0.14 },
          lineStyle: { width: 2, color: runningAbs >= 0 ? 'teal' : 'crimson' },
          itemStyle: { color: runningAbs >= 0 ? 'teal' : 'crimson' },
        },
      ],
    };

    // Profit Distribution histogram (10 bins across pctValues)
    let distOption: echarts.EChartsOption | null = null;
    if (pctValues.length > 0) {
      const minVal = Math.min(...pctValues);
      const maxVal = Math.max(...pctValues);
      const binCount = Math.min(12, Math.max(5, Math.ceil(Math.sqrt(pctValues.length))));
      const span = maxVal - minVal;
      const step = span > 0 ? span / binCount : 1;
      const counts = new Array<number>(binCount).fill(0);
      const labels: string[] = [];
      const binMids: number[] = [];

      for (let i = 0; i < binCount; i += 1) {
        const lo = minVal + i * step;
        const hi = lo + step;
        binMids.push((lo + hi) / 2);
        labels.push(`${lo.toFixed(1)}%`);
      }

      for (const v of pctValues) {
        const idx =
          span > 0 ? Math.min(binCount - 1, Math.max(0, Math.floor((v - minVal) / step))) : 0;
        counts[idx] += 1;
      }

      distOption = {
        animation: false,
        tooltip: { trigger: 'axis' },
        grid: { left: 44, right: 16, top: 20, bottom: 32 },
        xAxis: { type: 'category', data: labels },
        yAxis: { type: 'value', minInterval: 1 },
        series: [
          {
            name: t('dashboard.trades'),
            type: 'bar',
            data: counts.map((count, i) => ({
              value: count,
              itemStyle: { color: binMids[i] >= 0 ? 'teal' : 'crimson' },
            })),
          },
        ],
      };
    }

    return { profitDistOption: distOption, cumProfitOption: cumOption };
  }, [data.closedTrades, t]);

  const hasLongScope = Boolean(data.profitAll?.long);
  const hasShortScope = Boolean(data.profitAll?.short);

  const riskMetrics = useMemo(
    () => [
      {
        label: t('dashboard.sharpe'),
        value: formatNullableNumber(ratioMetricOrNull(activeProfit?.sharpe, closedTradeCount), 2),
      },
      {
        label: t('dashboard.sortino'),
        value: formatNullableNumber(ratioMetricOrNull(activeProfit?.sortino, closedTradeCount), 2),
      },
      {
        label: t('dashboard.sqn'),
        value: formatNullableNumber(ratioMetricOrNull(activeProfit?.sqn, closedTradeCount), 2),
      },
      {
        label: t('dashboard.calmar'),
        value: formatNullableNumber(ratioMetricOrNull(activeProfit?.calmar, closedTradeCount), 2),
      },
      {
        label: t('dashboard.cagr'),
        value: formatNullablePercent(ratioMetricOrNull(activeProfit?.cagr, closedTradeCount), {
          isRatio: true,
          decimals: 2,
        }),
      },
      {
        label: t('dashboard.profitFactor'),
        value: formatNullableNumber(
          ratioMetricOrNull(activeProfit?.profit_factor, closedTradeCount),
          2,
        ),
      },
      {
        label: t('dashboard.expectancy'),
        value: formatNullableNumber(
          ratioMetricOrNull(activeProfit?.expectancy, closedTradeCount),
          3,
          ` ${stakeCurrency}`,
        ),
      },
      {
        label: t('dashboard.maxDrawdown'),
        value: formatNullablePercent(
          ratioMetricOrNull(activeProfit?.max_drawdown, closedTradeCount),
          { isRatio: true, decimals: 2 },
        ),
      },
      {
        label: t('dashboard.currentDrawdown'),
        value: formatNullablePercent(
          ratioMetricOrNull(activeProfit?.current_drawdown, closedTradeCount),
          { isRatio: true, decimals: 2 },
        ),
      },
      {
        label: t('dashboard.tradingVolume'),
        value: formatNullableNumber(activeProfit?.trading_volume ?? null, 2, ` ${stakeCurrency}`),
      },
    ],
    [activeProfit, closedTradeCount, stakeCurrency, t],
  );

  return (
    <Stack gap="md">
      <Group justify="space-between" wrap="wrap" gap="sm">
        <SegmentedControl
          size="xs"
          value={profitScope}
          onChange={(v) => setProfitScope(v as ProfitScope)}
          data={[
            { value: 'all', label: t('dashboard.profitScopeAll') },
            { value: 'long', label: t('dashboard.profitScopeLong'), disabled: !hasLongScope },
            { value: 'short', label: t('dashboard.profitScopeShort'), disabled: !hasShortScope },
          ]}
        />
        <Button
          size="xs"
          variant="light"
          leftSection={<IconRefresh size={14} />}
          loading={loading}
          onClick={() => void fetchAll(botId, periodKind)}
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      <ApprovalQueueCard
        botId={botId}
        onDecisionSettled={() => {
          void fetchAll(botId, periodKind);
        }}
      />

      {errorMsg ? (
        <Alert color="yellow" variant="light" icon={<IconInfoCircle size={16} />}>
          <Text size="sm">{errorMsg}</Text>
        </Alert>
      ) : null}

      {showSkeleton && !activeProfit ? (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }}>
          <Skeleton h={96} radius="md" />
          <Skeleton h={96} radius="md" />
          <Skeleton h={96} radius="md" />
          <Skeleton h={96} radius="md" />
        </SimpleGrid>
      ) : (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }}>
          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.closedPnl')}
            </Text>
            <Group gap="xs" align="baseline" mt={4}>
              <Text
                size="xl"
                fw={700}
                c={
                  activeProfit
                    ? activeProfit.profit_closed_coin >= 0
                      ? 'green'
                      : 'red'
                    : undefined
                }
              >
                {activeProfit ? (
                  <NumberFormatter
                    value={activeProfit.profit_closed_coin}
                    decimalScale={4}
                    suffix={` ${stakeCurrency}`}
                  />
                ) : (
                  '—'
                )}
              </Text>
              <Badge
                size="sm"
                variant="light"
                color={
                  activeProfit
                    ? activeProfit.profit_closed_percent >= 0
                      ? 'green'
                      : 'red'
                    : 'gray'
                }
                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
              >
                {formatNullablePercent(activeProfit?.profit_closed_percent)}
              </Badge>
            </Group>
            <Text size="xs" c="dimmed" mt={4}>
              {t('dashboard.allPnl')}:{' '}
              {formatNullableNumber(activeProfit?.profit_all_coin, 4, ` ${stakeCurrency}`)} (
              {formatNullablePercent(activeProfit?.profit_all_percent)})
            </Text>
          </Card>

          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.winRate')}
            </Text>
            <Text size="xl" fw={700} mt={4}>
              {formatNullablePercent(computedWinrate, { isRatio: true, decimals: 1 })}
            </Text>
            <Text size="xs" c="dimmed" mt={4}>
              {activeProfit
                ? t('dashboard.winsLosses', {
                    wins: activeProfit.winning_trades,
                    losses: activeProfit.losing_trades,
                  })
                : '—'}
            </Text>
          </Card>

          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.tradeCount')}
            </Text>
            <Text size="xl" fw={700} mt={4}>
              {data.count
                ? t('dashboard.openCount', { open: data.count.current, max: data.count.max })
                : t('dashboard.openCount', {
                    open: openTrades.length,
                    max: runtime?.showConfig?.max_open_trades ?? 0,
                  })}
            </Text>
            <Text size="xs" c="dimmed" mt={4}>
              {t('dashboard.closedCount', { count: closedTradeCount })}
            </Text>
          </Card>

          <Card withBorder radius="md" p="md">
            <Text size="xs" c="dimmed">
              {t('dashboard.bestPair')}
            </Text>
            <Text size="xl" fw={700} mt={4}>
              {activeProfit?.best_pair || '—'}
            </Text>
            <Text size="xs" c="dimmed" mt={4}>
              {t('dashboard.avgDuration')}: {activeProfit?.avg_duration || '—'}
            </Text>
          </Card>
        </SimpleGrid>
      )}

      <Card withBorder radius="md" p="md">
        <Title order={5} mb="xs">
          {t('dashboard.riskMetricsTitle')}
        </Title>
        <SimpleGrid cols={{ base: 2, sm: 5 }}>
          {riskMetrics.map((m) => (
            <Stack key={m.label} gap={2}>
              <Text size="xs" c="dimmed">
                {m.label}
              </Text>
              <Text size="sm" fw={600} ff="monospace">
                {m.value}
              </Text>
            </Stack>
          ))}
        </SimpleGrid>
      </Card>

      <Grid gutter="md">
        <Grid.Col span={{ base: 12, lg: 5 }}>
          <Card withBorder radius="md" p="md" h="100%">
            <Group justify="space-between" mb="xs" wrap="wrap">
              <Group gap="xs">
                <IconWallet size={16} />
                <Title order={5}>{t('dashboard.balanceTitle')}</Title>
              </Group>
              {data.balance ? (
                <Group gap="xs" wrap="wrap">
                  <Badge variant="light" color="teal" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                    {t('dashboard.totalBalance')}:{' '}
                    {formatNullableNumber(data.balance.total, 2, ` ${data.balance.stake}`)}
                  </Badge>
                  <Badge variant="light" color="blue" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                    {t('dashboard.botManagedBalance')}:{' '}
                    {formatNullableNumber(data.balance.total_bot, 2, ` ${data.balance.stake}`)}
                  </Badge>
                  {data.balance.symbol ? (
                    <Badge variant="outline" color="gray" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                      {formatNullableNumber(data.balance.value, 2, ` ${data.balance.symbol}`)}
                    </Badge>
                  ) : null}
                  <Badge variant="outline" color="blue" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                    {t('dashboard.startingCapital')}:{' '}
                    {formatNullableNumber(data.balance.starting_capital, 2)} (
                    {formatNullablePercent(data.balance.starting_capital_pct)})
                  </Badge>
                  {data.balance.note ? (
                    <Badge variant="outline" color="yellow" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                      {data.balance.note}
                    </Badge>
                  ) : null}
                </Group>
              ) : null}
            </Group>

            {data.balance && data.balance.currencies.length > 0 ? (
              <Table.ScrollContainer minWidth={420}>
                <Table striped highlightOnHover verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.currency')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.free')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.used')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>
                        {t('dashboard.balance')} / {t('dashboard.positionLabel')}
                      </Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.estStake')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {data.balance.currencies.map((c) => (
                      <Table.Tr key={`${c.currency}-${c.side}-${c.is_position}`}>
                        <Table.Td>
                          <Group gap={6} wrap="nowrap">
                            <Text size="sm" fw={600}>
                              {c.currency}
                            </Text>
                            {c.is_position ? (
                              <Badge
                                size="xs"
                                variant="light"
                                color={c.side === 'short' ? 'orange' : 'green'}
                                style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                              >
                                {c.side}
                              </Badge>
                            ) : null}
                          </Group>
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {c.is_position ? '—' : formatNullableNumber(c.free, 4)}
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {c.is_position ? '—' : formatNullableNumber(c.used, 4)}
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {formatNullableNumber(c.is_position ? c.position : c.balance, 4)}
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {formatNullableNumber(c.est_stake, 2, ` ${c.stake}`)}
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            ) : (
              <Text size="sm" c="dimmed">
                {tCommon('app.noData')}
              </Text>
            )}
          </Card>
        </Grid.Col>

        <Grid.Col span={{ base: 12, lg: 7 }}>
          <Card withBorder radius="md" p="md" h="100%">
            <Title order={5} mb="xs">
              {t('dashboard.historicBalanceTitle')}
            </Title>
            {historicBalanceOption ? (
              <EChartBox option={historicBalanceOption} height={280} />
            ) : (
              <Text size="sm" c="dimmed">
                {t('dashboard.noHistoricBalance')}
              </Text>
            )}
          </Card>
        </Grid.Col>
      </Grid>

      <Card withBorder radius="md" p="md">
        <Group justify="space-between" mb="sm" wrap="wrap">
          <Group gap="xs">
            <IconChartBar size={16} />
            <Title order={5}>{t('dashboard.periodPerformanceTitle')}</Title>
          </Group>
          <SegmentedControl
            size="xs"
            value={periodKind}
            onChange={handlePeriodChange}
            data={[
              { value: 'daily', label: t('dashboard.periodDaily') },
              { value: 'weekly', label: t('dashboard.periodWeekly') },
              { value: 'monthly', label: t('dashboard.periodMonthly') },
            ]}
          />
        </Group>

        {showPeriodSkeleton ? (
          <Skeleton h={240} radius="md" />
        ) : periodChartOption ? (
          <Stack gap="md">
            <EChartBox option={periodChartOption} height={250} />
            <Table.ScrollContainer minWidth={520}>
              <Table striped highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.periodDate')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.absProfit')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.relProfit')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.fiatValue')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.trades')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {(showAllPeriods
                    ? (data.periodData?.data ?? [])
                    : (data.periodData?.data ?? []).slice(0, 14)
                  ).map((row) => (
                    <Table.Tr key={row.date}>
                      <Table.Td ff="monospace">{row.date}</Table.Td>
                      <Table.Td ff="monospace">
                        <Text size="sm" c={row.abs_profit >= 0 ? 'green' : 'red'}>
                          {formatNullableNumber(
                            row.abs_profit,
                            4,
                            ` ${data.periodData?.stake_currency ?? stakeCurrency}`,
                          )}
                        </Text>
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullablePercent(row.rel_profit, { isRatio: true, decimals: 2 })}
                      </Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullableNumber(
                          row.fiat_value,
                          2,
                          data.periodData?.fiat_display_currency
                            ? ` ${data.periodData.fiat_display_currency}`
                            : '',
                        )}
                      </Table.Td>
                      <Table.Td ff="monospace">{row.trade_count}</Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
            {(data.periodData?.data?.length ?? 0) > 14 ? (
              <Group justify="flex-end">
                <Button
                  size="xs"
                  variant="subtle"
                  onClick={() => setShowAllPeriods((prev) => !prev)}
                >
                  {showAllPeriods
                    ? t('dashboard.showRecentPeriods')
                    : t('dashboard.showAllPeriods', { count: data.periodData?.data.length ?? 0 })}
                </Button>
              </Group>
            ) : null}
          </Stack>
        ) : (
          <Text size="sm" c="dimmed">
            {tCommon('app.noData')}
          </Text>
        )}
      </Card>

      <Grid gutter="md">
        <Grid.Col span={{ base: 12, lg: 6 }}>
          <Card withBorder radius="md" p="md">
            <Title order={5} mb="xs">
              {t('dashboard.profitDistTitle')}
            </Title>
            {profitDistOption ? (
              <EChartBox option={profitDistOption} height={240} />
            ) : (
              <Text size="sm" c="dimmed">
                {t('dashboard.noClosedTradesChart')}
              </Text>
            )}
          </Card>
        </Grid.Col>
        <Grid.Col span={{ base: 12, lg: 6 }}>
          <Card withBorder radius="md" p="md">
            <Group justify="space-between" mb="xs" wrap="wrap">
              <Title order={5}>{t('dashboard.cumProfitTitle')}</Title>
              {data.totalClosedTrades > data.closedTrades.length ? (
                <Badge size="xs" variant="light" color="gray" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
                  {t('dashboard.closedTradesPartial', {
                    shown: data.closedTrades.length,
                    total: data.totalClosedTrades,
                  })}
                </Badge>
              ) : null}
            </Group>
            {cumProfitOption ? (
              <EChartBox option={cumProfitOption} height={240} />
            ) : (
              <Text size="sm" c="dimmed">
                {t('dashboard.noClosedTradesChart')}
              </Text>
            )}
          </Card>
        </Grid.Col>
      </Grid>

      <Card withBorder radius="md" p="md">
        <Group justify="space-between" mb="xs">
          <Title order={5}>
            {t('dashboard.openTradesTitle')} ({openTrades.length})
          </Title>
          <Button
            size="xs"
            variant="subtle"
            rightSection={<IconArrowUpRight size={14} />}
            onClick={() => navigate('/trade')}
          >
            {t('dashboard.inspectTrade')}
          </Button>
        </Group>

        {openTrades.length === 0 ? (
          <Text size="sm" c="dimmed">
            {t('dashboard.openTradesEmpty')}
          </Text>
        ) : (
          <Table.ScrollContainer minWidth={600}>
            <Table striped highlightOnHover verticalSpacing="xs">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colId')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colPair')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colSide')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colOpenRate')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colCurrentRate')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colPnl')}</Table.Th>
                  <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colActions')}</Table.Th>
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {openTrades.map((tr) => {
                  const pnlAbs = tr.total_profit_abs ?? tr.profit_abs ?? null;
                  const pnlPct =
                    tr.profit_pct ??
                    (tr.profit_ratio !== null && tr.profit_ratio !== undefined
                      ? tr.profit_ratio * 100
                      : null);
                  const positive = (pnlAbs ?? pnlPct ?? 0) >= 0;
                  return (
                    <Table.Tr key={tr.trade_id}>
                      <Table.Td ff="monospace">#{tr.trade_id}</Table.Td>
                      <Table.Td fw={600}>{tr.pair}</Table.Td>
                      <Table.Td>
                        <Badge
                          size="xs"
                          variant="light"
                          color={tr.is_short ? 'orange' : 'green'}
                          style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                        >
                          {tr.is_short ? t('trade.sideShort') : t('trade.sideLong')}
                        </Badge>
                      </Table.Td>
                      <Table.Td ff="monospace">{formatNullableNumber(tr.open_rate, 6)}</Table.Td>
                      <Table.Td ff="monospace">
                        {formatNullableNumber(tr.current_rate, 6)}
                      </Table.Td>
                      <Table.Td ff="monospace">
                        <Text size="sm" c={positive ? 'green' : 'red'}>
                          {formatNullableNumber(pnlAbs, 4, ` ${tr.quote_currency}`)} (
                          {formatNullablePercent(pnlPct)})
                        </Text>
                      </Table.Td>
                      <Table.Td>
                        <Button
                          size="xs"
                          variant="light"
                          rightSection={<IconArrowUpRight size={13} />}
                          onClick={() => navigate(`/trade?tradeId=${tr.trade_id}`)}
                        >
                          {t('trade.actionInspect')}
                        </Button>
                      </Table.Td>
                    </Table.Tr>
                  );
                })}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </Card>
    </Stack>
  );
}
