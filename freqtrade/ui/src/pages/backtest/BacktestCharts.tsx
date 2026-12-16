import { useMemo } from 'react';
import { Center, Paper, SimpleGrid, Stack, Text } from '@mantine/core';
import dayjs from 'dayjs';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import type { BacktestMarketChange, WalletHistoryResponse } from '@/core/api/types';
import { toEpochMs } from '@/core/ws/dfPatcher';
import type { ParsedBacktestTrade } from './types';

function toNum(v: unknown): number | null {
  if (typeof v === 'number' && Number.isFinite(v)) {
    return v;
  }
  if (typeof v === 'string' && v.trim() !== '') {
    const n = Number(v);
    return Number.isFinite(n) ? n : null;
  }
  return null;
}

export interface BacktestEquityAndDistChartsProps {
  dailyProfit: Array<[string, number]>;
  trades: ParsedBacktestTrade[];
  stakeCurrency?: string;
}

export function BacktestEquityAndDistCharts({
  dailyProfit,
  trades,
  stakeCurrency = '',
}: BacktestEquityAndDistChartsProps) {
  const { t } = useTranslation('backtest');

  const equityOption = useMemo<echarts.EChartsOption | null>(() => {
    let labels: string[] = [];
    let dailyVals: number[] = [];
    let cumulativeVals: number[] = [];

    if (dailyProfit.length > 0) {
      let running = 0;
      for (const [dateStr, val] of dailyProfit) {
        running += val;
        labels.push(dateStr);
        dailyVals.push(Number(val.toFixed(6)));
        cumulativeVals.push(Number(running.toFixed(6)));
      }
    } else if (trades.length > 0) {
      const sorted = [...trades].sort(
        (a, b) => (a.close_timestamp ?? Date.parse(a.close_date)) - (b.close_timestamp ?? Date.parse(b.close_date)),
      );
      let running = 0;
      for (const tr of sorted) {
        running += tr.profit_abs;
        const ts = tr.close_timestamp ?? Date.parse(tr.close_date);
        labels.push(Number.isFinite(ts) ? dayjs(ts).format('MM-DD HH:mm') : tr.close_date);
        dailyVals.push(Number(tr.profit_abs.toFixed(6)));
        cumulativeVals.push(Number(running.toFixed(6)));
      }
    }

    if (labels.length === 0) {
      return null;
    }

    return {
      tooltip: { trigger: 'axis' },
      legend: { top: 4 },
      grid: { left: 56, right: 24, top: 36, bottom: 32 },
      xAxis: { type: 'category', data: labels },
      yAxis: {
        type: 'value',
        name: stakeCurrency || undefined,
      },
      series: [
        {
          name: t('charts.dailyProfitSeries'),
          type: 'bar',
          data: dailyVals.map((v) => ({
            value: v,
            itemStyle: { color: v >= 0 ? 'teal' : 'crimson' },
          })),
        },
        {
          name: t('charts.equitySeries'),
          type: 'line',
          smooth: false,
          showSymbol: false,
          lineStyle: { width: 2, color: 'dodgerblue' },
          areaStyle: { opacity: 0.12 },
          data: cumulativeVals,
        },
      ],
    };
  }, [dailyProfit, stakeCurrency, t, trades]);

  const distOption = useMemo<echarts.EChartsOption | null>(() => {
    if (trades.length === 0) {
      return null;
    }
    const pcts = trades
      .map((tr) => tr.profit_ratio * 100)
      .filter((n) => Number.isFinite(n));
    if (pcts.length === 0) {
      return null;
    }
    const minVal = Math.min(...pcts);
    const maxVal = Math.max(...pcts);
    const binCount = Math.min(20, Math.max(5, Math.ceil(Math.sqrt(pcts.length))));
    const span = maxVal - minVal || 1;
    const step = span / binCount;

    const counts = new Array<number>(binCount).fill(0);
    for (const v of pcts) {
      const idx = Math.min(binCount - 1, Math.max(0, Math.floor((v - minVal) / step)));
      counts[idx] += 1;
    }

    const labels = counts.map((_, i) => {
      const lo = minVal + i * step;
      const hi = lo + step;
      return `${lo.toFixed(1)}..${hi.toFixed(1)}%`;
    });

    return {
      tooltip: { trigger: 'axis' },
      grid: { left: 48, right: 20, top: 24, bottom: 48 },
      xAxis: {
        type: 'category',
        data: labels,
        axisLabel: { rotate: 25, fontSize: 10 },
      },
      yAxis: { type: 'value', minInterval: 1 },
      series: [
        {
          name: t('charts.distributionSeries'),
          type: 'bar',
          data: counts.map((count, i) => {
            const mid = minVal + (i + 0.5) * step;
            return {
              value: count,
              itemStyle: { color: mid >= 0 ? 'mediumseagreen' : 'indianred' },
            };
          }),
        },
      ],
    };
  }, [t, trades]);

  return (
    <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
      <Paper withBorder p="sm" radius="md" miw={0}>
        <Stack gap="xs" miw={0}>
          <Text fw={600} size="sm">
            {t('charts.equityTitle')}
          </Text>
          {equityOption ? (
            <EChartBox option={equityOption} height={280} />
          ) : (
            <Center h={220}>
              <Text size="sm" c="dimmed">
                {t('charts.emptyChart')}
              </Text>
            </Center>
          )}
        </Stack>
      </Paper>

      <Paper withBorder p="sm" radius="md" miw={0}>
        <Stack gap="xs" miw={0}>
          <Text fw={600} size="sm">
            {t('charts.distributionTitle')}
          </Text>
          {distOption ? (
            <EChartBox option={distOption} height={280} />
          ) : (
            <Center h={220}>
              <Text size="sm" c="dimmed">
                {t('charts.emptyChart')}
              </Text>
            </Center>
          )}
        </Stack>
      </Paper>
    </SimpleGrid>
  );
}

export interface MarketAndWalletChartsProps {
  marketChange?: BacktestMarketChange | null;
  walletHistory?: WalletHistoryResponse | null;
  marketChangeError?: string | null;
  walletError?: string | null;
}

export function MarketAndWalletCharts({
  marketChange,
  walletHistory,
  marketChangeError,
  walletError,
}: MarketAndWalletChartsProps) {
  const { t } = useTranslation('backtest');

  const marketOption = useMemo<echarts.EChartsOption | null>(() => {
    if (!marketChange || marketChange.data.length === 0) {
      return null;
    }
    const cols = marketChange.columns;
    const dateIdx = cols.indexOf('date') >= 0 ? cols.indexOf('date') : 0;
    const valIdx =
      cols.indexOf('rel_mean') >= 0
        ? cols.indexOf('rel_mean')
        : cols.indexOf('mean') >= 0
          ? cols.indexOf('mean')
          : cols.length > 1
            ? 1
            : -1;
    if (valIdx < 0) {
      return null;
    }

    const x: string[] = [];
    const y: Array<number | null> = [];
    for (const row of marketChange.data) {
      const ms = toEpochMs(row[dateIdx]);
      x.push(ms ? dayjs(ms).format('YYYY-MM-DD HH:mm') : String(row[dateIdx] ?? ''));
      const val = toNum(row[valIdx]);
      y.push(val !== null ? Number((val * 100).toFixed(3)) : null);
    }

    return {
      tooltip: { trigger: 'axis' },
      grid: { left: 56, right: 20, top: 24, bottom: 32 },
      xAxis: { type: 'category', data: x },
      yAxis: { type: 'value', axisLabel: { formatter: '{value}%' } },
      series: [
        {
          name: t('charts.marketChangeSeries'),
          type: 'line',
          showSymbol: false,
          lineStyle: { width: 2, color: 'orange' },
          areaStyle: { opacity: 0.1 },
          data: y,
        },
      ],
    };
  }, [marketChange, t]);

  const walletOption = useMemo<echarts.EChartsOption | null>(() => {
    if (!walletHistory || walletHistory.data.length === 0) {
      return null;
    }
    const cols = walletHistory.columns;
    const tsIdx =
      cols.indexOf('__date_ts') >= 0
        ? cols.indexOf('__date_ts')
        : cols.indexOf('date') >= 0
          ? cols.indexOf('date')
          : 0;
    const valIdx =
      cols.indexOf('total_quote') >= 0
        ? cols.indexOf('total_quote')
        : cols.indexOf('balance') >= 0
          ? cols.indexOf('balance')
          : cols.length - 1;
    if (valIdx < 0) {
      return null;
    }

    const x: string[] = [];
    const y: Array<number | null> = [];
    for (const row of walletHistory.data) {
      const ms = toEpochMs(row[tsIdx]);
      x.push(ms ? dayjs(ms).format('YYYY-MM-DD HH:mm') : String(row[tsIdx] ?? ''));
      y.push(toNum(row[valIdx]));
    }

    return {
      tooltip: { trigger: 'axis' },
      grid: { left: 60, right: 20, top: 24, bottom: 32 },
      xAxis: { type: 'category', data: x },
      yAxis: { type: 'value', scale: true },
      series: [
        {
          name: t('charts.walletSeries'),
          type: 'line',
          showSymbol: false,
          lineStyle: { width: 2, color: 'deepskyblue' },
          areaStyle: { opacity: 0.12 },
          data: y,
        },
      ],
    };
  }, [t, walletHistory]);

  return (
    <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
      <Paper withBorder p="sm" radius="md" miw={0}>
        <Stack gap="xs" miw={0}>
          <Text fw={600} size="sm">
            {t('charts.marketChangeTitle')}
          </Text>
          {marketOption ? (
            <EChartBox option={marketOption} height={260} />
          ) : (
            <Center h={200}>
              <Text size="sm" c="dimmed">
                {marketChangeError ?? t('charts.emptyChart')}
              </Text>
            </Center>
          )}
        </Stack>
      </Paper>

      <Paper withBorder p="sm" radius="md" miw={0}>
        <Stack gap="xs" miw={0}>
          <Text fw={600} size="sm">
            {t('charts.walletTitle')}
          </Text>
          {walletOption ? (
            <EChartBox option={walletOption} height={260} />
          ) : (
            <Center h={200}>
              <Text size="sm" c="dimmed">
                {walletError ?? t('charts.emptyChart')}
              </Text>
            </Center>
          )}
        </Stack>
      </Paper>
    </SimpleGrid>
  );
}
