import { useMemo } from 'react';
import { Stack, Text } from '@mantine/core';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import type { WickEventFrame, WickFsmState } from '@/core/api/wickTypes';
import { getSeriesSet, type WickSeriesKey } from '@/core/wick/seriesRegistry';
import { useWickStore } from '@/store/wickStore';
import { useThrottledValue } from '../useThrottledValue';

export const WICK_CHART_WINDOW_MS = 120_000;
const CHART_REFRESH_MS = 250;
const POSITION_STATES: ReadonlySet<WickFsmState> = new Set(['IN_POSITION', 'TRAILING', 'EXITING']);

function toData(symbol: string, key: WickSeriesKey, sinceMs: number): Array<[number, number | null]> {
  return getSeriesSet(symbol)[key]
    .toPairs(sinceMs)
    .map(([t, v]) => [t, Number.isNaN(v) ? null : v]);
}

function latestTs(symbol: string): number | null {
  const pairs = getSeriesSet(symbol).price.toPairs();
  return pairs.length > 0 ? pairs[pairs.length - 1][0] : null;
}

export interface PriceChartProps {
  symbol: string;
  fsmState: WickFsmState;
  events: WickEventFrame[];
  height?: number;
}

export function PriceChart({ symbol, fsmState, events, height = 320 }: PriceChartProps) {
  const { t } = useTranslation('wick');
  const version = useThrottledValue(
    useWickStore((s) => s.seriesVersion),
    CHART_REFRESH_MS,
  );
  const hasPosition = POSITION_STATES.has(fsmState);

  const { main, sub, empty } = useMemo(() => {
    void version;
    const end = latestTs(symbol);
    if (end === null) {
      return { main: null, sub: null, empty: true };
    }
    const start = end - WICK_CHART_WINDOW_MS;
    const line = (
      key: WickSeriesKey,
      name: string,
      extra: Partial<echarts.LineSeriesOption> = {},
    ): echarts.LineSeriesOption => ({
      type: 'line',
      name,
      showSymbol: false,
      data: toData(symbol, key, start),
      connectNulls: false,
      animation: false,
      ...extra,
    });
    const marks = events
      .filter((e) => e.symbol === symbol && e.event_kind === 'TRANSITION' && e.ts_ms >= start)
      .map((e) => ({
        xAxis: e.ts_ms,
        label: {
          formatter:
            typeof e.payload.event === 'string'
              ? t(`enums.fsmEvent.${e.payload.event}`, { defaultValue: e.payload.event })
              : '',
        },
      }));
    const xAxis: echarts.XAXisComponentOption = { type: 'time', min: start, max: end };
    const priceSeries = line('price', t('inspector.chart.price'), {
      lineStyle: { width: 2, color: '#adb5bd' },
      markLine: { symbol: 'none', silent: true, animation: false, data: marks, lineStyle: { type: 'dotted' } },
    });
    const mainOption: echarts.EChartsOption = {
      animation: false,
      grid: { left: 64, right: 16, top: 28, bottom: 28 },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      tooltip: { trigger: 'axis' },
      xAxis,
      yAxis: { type: 'value', scale: true },
      series: [
        priceSeries,
        line('refPrice', t('inspector.chart.refPrice'), {
          lineStyle: { width: 1.5, type: 'dashed', color: '#845ef7' },
        }),
        line('candleLow', t('inspector.chart.candleLow'), {
          lineStyle: { width: 1.25, type: 'dotted', color: '#fd7e14' },
        }),
        line('tier1Price', t('inspector.chart.tier1Price'), {
          step: 'end',
          lineStyle: { width: 1.25, type: 'dashed', color: '#15aabf' },
        }),
        line('quote', t('inspector.chart.quote'), { step: 'end', lineStyle: { type: 'dashed', color: '#339af0' } }),
        line('hardStop', t('inspector.chart.hardStop'), { step: 'end', lineStyle: { color: '#fa5252' } }),
        line('trailing', t('inspector.chart.trailing'), { step: 'end', lineStyle: { color: '#20c997' } }),
        line('target', t('inspector.chart.target'), { lineStyle: { type: 'dashed', color: '#20c997' } }),
      ],
    };
    const subOption: echarts.EChartsOption = {
      animation: false,
      grid: { left: 64, right: 16, top: 24, bottom: 24 },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      tooltip: { trigger: 'axis' },
      xAxis,
      yAxis: { type: 'value', min: 0, max: 1 },
      series: [
        line('pAdverse', t('inspector.chart.pAdverse'), { lineStyle: { color: '#fcc419' } }),
        line('pAdverseThreshold', t('inspector.chart.threshold'), { lineStyle: { type: 'dashed', color: '#fa5252' } }),
      ],
    };
    return { main: mainOption, sub: subOption, empty: false };
  }, [version, symbol, events, t]);

  if (empty || main === null) {
    return (
      <Text size="sm" c="dimmed" data-testid="wick-chart-empty">
        {t('inspector.chart.empty')}
      </Text>
    );
  }
  return (
    <Stack gap={0} data-testid="wick-chart">
      <EChartBox option={main} height={height} />
      {hasPosition && sub ? <EChartBox option={sub} height={120} /> : null}
    </Stack>
  );
}
