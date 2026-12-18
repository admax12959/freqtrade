import { memo, useCallback, useEffect, useMemo, useRef } from 'react';
import { Stack, Text } from '@mantine/core';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import type { WickFsmState } from '@/core/api/wickTypes';
import { getSeriesSet, latestSeriesTs, type WickSeriesKey } from '@/core/wick/seriesRegistry';
import { useWickStore } from '@/store/wickStore';

export const WICK_CHART_WINDOW_MS = 120_000;
/** Minimum gap between two data pushes; ECharts' lazyUpdate aligns the paint to a frame. */
export const CHART_REFRESH_MS = 250;
const POSITION_STATES: ReadonlySet<WickFsmState> = new Set(['IN_POSITION', 'TRAILING', 'EXITING']);

const MAIN_KEYS = [
  'price',
  'refPrice',
  'candleLow',
  'tier1Price',
  'quote',
  'hardStop',
  'trailing',
  'target',
] as const satisfies readonly WickSeriesKey[];
const SUB_KEYS = ['pAdverse', 'pAdverseThreshold'] as const satisfies readonly WickSeriesKey[];

function toData(symbol: string, key: WickSeriesKey, sinceMs: number): Array<[number, number | null]> {
  return getSeriesSet(symbol)
    [key].toPairs(sinceMs)
    .map(([t, v]) => [t, Number.isNaN(v) ? null : v]);
}

function line(
  key: WickSeriesKey,
  name: string,
  extra: Partial<echarts.LineSeriesOption> = {},
): echarts.LineSeriesOption {
  return {
    id: key,
    type: 'line',
    name,
    showSymbol: false,
    data: [],
    connectNulls: false,
    animation: false,
    ...extra,
  };
}

export interface PriceChartProps {
  symbol: string;
  fsmState: WickFsmState;
  height?: number;
}

/**
 * Live chart with a fixed structure and streamed data.
 * The structural option depends only on the locale, so a tick never re-applies it; data
 * reaches ECharts through merge-mode patches pushed straight from the store subscription.
 * Legend selection, tooltip hover and zoom therefore survive every tick, and a tick
 * costs zero React renders.
 */
export const PriceChart = memo(function PriceChart({ symbol, fsmState, height = 320 }: PriceChartProps) {
  const { t } = useTranslation('wick');
  const hasData = useWickStore((s) => {
    void s.seriesVersion;
    return latestSeriesTs(symbol) !== null;
  });
  const hasPosition = POSITION_STATES.has(fsmState);

  const charts = useRef<{ main: echarts.ECharts | null; sub: echarts.ECharts | null }>({
    main: null,
    sub: null,
  });
  const symbolRef = useRef(symbol);
  symbolRef.current = symbol;
  const tRef = useRef(t);
  tRef.current = t;

  const push = useCallback(() => {
    const sym = symbolRef.current;
    const end = latestSeriesTs(sym);
    if (end === null) return;
    const start = end - WICK_CHART_WINDOW_MS;
    const xAxis = { min: start, max: end };
    const { main, sub } = charts.current;
    if (main) {
      const tr = tRef.current;
      const marks = useWickStore
        .getState()
        .stream.events.filter(
          (e) => e.symbol === sym && e.event_kind === 'TRANSITION' && e.ts_ms >= start,
        )
        .map((e) => ({
          xAxis: e.ts_ms,
          label: {
            formatter:
              typeof e.payload.event === 'string'
                ? tr(`enums.fsmEvent.${e.payload.event}`, { defaultValue: e.payload.event })
                : '',
          },
        }));
      main.setOption(
        {
          xAxis,
          series: MAIN_KEYS.map((k) =>
            k === 'price'
              ? { id: k, data: toData(sym, k, start), markLine: { data: marks } }
              : { id: k, data: toData(sym, k, start) },
          ),
        },
        { lazyUpdate: true },
      );
    }
    if (sub) {
      sub.setOption(
        { xAxis, series: SUB_KEYS.map((k) => ({ id: k, data: toData(sym, k, start) })) },
        { lazyUpdate: true },
      );
    }
  }, []);

  // Store-driven, throttled pushes. Only series and event changes matter here.
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | null = null;
    let lastAt = 0;
    const schedule = () => {
      if (timer !== null) return;
      const wait = Math.max(0, lastAt + CHART_REFRESH_MS - Date.now());
      timer = setTimeout(() => {
        timer = null;
        lastAt = Date.now();
        push();
      }, wait);
    };
    const unsubscribe = useWickStore.subscribe((s, prev) => {
      if (s.seriesVersion !== prev.seriesVersion || s.stream.events !== prev.stream.events) {
        schedule();
      }
    });
    return () => {
      unsubscribe();
      if (timer !== null) clearTimeout(timer);
    };
  }, [push]);

  // Switching symbol repaints at once instead of waiting for the next tick.
  useEffect(() => {
    push();
  }, [symbol, push]);

  const onMainReady = useCallback(
    (c: echarts.ECharts | null) => {
      charts.current.main = c;
      if (c) push();
    },
    [push],
  );
  const onSubReady = useCallback(
    (c: echarts.ECharts | null) => {
      charts.current.sub = c;
      if (c) push();
    },
    [push],
  );

  const { mainOption, subOption } = useMemo(() => {
    const mainOpt: echarts.EChartsOption = {
      animation: false,
      grid: { left: 64, right: 16, top: 38, bottom: 28 },
      legend: { type: 'scroll', top: 0, left: 0, right: 0, textStyle: { fontSize: 11 } },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'time' },
      yAxis: { type: 'value', scale: true },
      series: [
        line('price', t('inspector.chart.price'), {
          lineStyle: { width: 2, color: '#adb5bd' },
          markLine: {
            symbol: 'none',
            silent: true,
            animation: false,
            data: [],
            lineStyle: { type: 'dotted' },
          },
        }),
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
        line('quote', t('inspector.chart.quote'), {
          step: 'end',
          lineStyle: { type: 'dashed', color: '#339af0' },
        }),
        line('hardStop', t('inspector.chart.hardStop'), { step: 'end', lineStyle: { color: '#fa5252' } }),
        line('trailing', t('inspector.chart.trailing'), { step: 'end', lineStyle: { color: '#20c997' } }),
        line('target', t('inspector.chart.target'), { lineStyle: { type: 'dashed', color: '#20c997' } }),
      ],
    };
    const subOpt: echarts.EChartsOption = {
      animation: false,
      grid: { left: 64, right: 16, top: 24, bottom: 24 },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      tooltip: { trigger: 'axis' },
      xAxis: { type: 'time' },
      yAxis: { type: 'value', min: 0, max: 1 },
      series: [
        line('pAdverse', t('inspector.chart.pAdverse'), { lineStyle: { color: '#fcc419' } }),
        line('pAdverseThreshold', t('inspector.chart.threshold'), {
          lineStyle: { type: 'dashed', color: '#fa5252' },
        }),
      ],
    };
    return { mainOption: mainOpt, subOption: subOpt };
  }, [t]);

  if (!hasData) {
    return (
      <Text size="sm" c="dimmed" data-testid="wick-chart-empty">
        {t('inspector.chart.empty')}
      </Text>
    );
  }
  return (
    <Stack gap={0} data-testid="wick-chart">
      <EChartBox option={mainOption} height={height} onReady={onMainReady} />
      {hasPosition ? <EChartBox option={subOption} height={120} onReady={onSubReady} /> : null}
    </Stack>
  );
});
