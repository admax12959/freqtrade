import { useCallback, useMemo } from 'react';
import { ActionIcon, Badge, Center, Group, Paper, Stack, Text, Tooltip } from '@mantine/core';
import { IconAdjustments } from '@tabler/icons-react';
import dayjs from 'dayjs';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import type { ChartAnnotation, PlotConfig, TradeSchema } from '@/core/api/types';
import { formatNullableNumber } from '@/core/state/selectors';
import { useCoyoteGrace } from '@/core/timing/useCoyoteGrace';
import { toEpochMs } from '@/core/ws/dfPatcher';
import { EChartBox } from './EChartBox';

export interface OhlcvReadout {
  tsLabel: string;
  open: number | null;
  high: number | null;
  low: number | null;
  close: number | null;
  volume: number | null;
}

export interface CandleChartProps {
  columns: string[];
  data: unknown[][];
  plotConfig?: PlotConfig | null;
  trades?: TradeSchema[];
  annotations?: ChartAnnotation[] | null;
  pair?: string;
  timeframe?: string;
  height?: number;
  onOpenPlotConfig?: () => void;
}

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

function nearestCategoryIndex(timestamps: number[], targetMs: number): number | null {
  if (timestamps.length === 0) {
    return null;
  }
  let lo = 0;
  let hi = timestamps.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (timestamps[mid] < targetMs) {
      lo = mid + 1;
    } else {
      hi = mid;
    }
  }
  if (lo > 0 && Math.abs(timestamps[lo - 1] - targetMs) < Math.abs(timestamps[lo] - targetMs)) {
    return lo - 1;
  }
  return lo;
}

/**
 * Multi-pane Apache ECharts v6 OHLCV + dynamic indicator chart:
 * - Supports arbitrary `main_plot` overlays (line, bar, scatter, `fill_to` band fills).
 * - Renders Volume + N stacked linked `subplots` with synchronized `axisPointer` & `dataZoom`.
 * - Overlays trade entry/exit markers and `PairHistory.annotations`.
 * - Principle #1 (Coyote Time): 150ms grace on the React OHLCV crosshair readout bar.
 */
export function CandleChart({
  columns,
  data,
  plotConfig,
  trades = [],
  annotations,
  pair,
  timeframe,
  height = 520,
  onOpenPlotConfig,
}: CandleChartProps) {
  const { t } = useTranslation('common');
  const coyoteReadout = useCoyoteGrace<OhlcvReadout>(150);

  const parsed = useMemo(() => {
    const colMap = new Map(columns.map((c, idx) => [c, idx]));
    const dateIdx = colMap.get('date') ?? 0;
    const openIdx = colMap.get('open') ?? -1;
    const highIdx = colMap.get('high') ?? -1;
    const lowIdx = colMap.get('low') ?? -1;
    const closeIdx = colMap.get('close') ?? -1;
    const volIdx = colMap.get('volume') ?? -1;

    const timestamps: number[] = [];
    const labels: string[] = [];
    const ohlc: Array<[number | null, number | null, number | null, number | null]> = [];
    const volumes: Array<number | null> = [];
    const readouts: OhlcvReadout[] = [];

    for (const row of data) {
      const ms = toEpochMs(row[dateIdx]) ?? 0;
      const tsLabel = ms ? dayjs(ms).format('YYYY-MM-DD HH:mm') : String(row[dateIdx] ?? '');
      const o = openIdx >= 0 ? toNum(row[openIdx]) : null;
      const h = highIdx >= 0 ? toNum(row[highIdx]) : null;
      const l = lowIdx >= 0 ? toNum(row[lowIdx]) : null;
      const c = closeIdx >= 0 ? toNum(row[closeIdx]) : null;
      const v = volIdx >= 0 ? toNum(row[volIdx]) : null;

      timestamps.push(ms);
      labels.push(tsLabel);
      // ECharts candlestick order: [open, close, lowest, highest]
      ohlc.push([o, c, l, h]);
      volumes.push(v);
      readouts.push({ tsLabel, open: o, high: h, low: l, close: c, volume: v });
    }

    return { colMap, timestamps, labels, ohlc, volumes, readouts, hasVolume: volIdx >= 0 };
  }, [columns, data]);

  const handleAxisHoverIndex = useCallback(
    (idx: number | null) => {
      if (idx === null) {
        coyoteReadout.leave();
        return;
      }
      const item = parsed.readouts[idx];
      if (item) {
        coyoteReadout.enter(item);
      }
    },
    [coyoteReadout, parsed.readouts],
  );

  const option = useMemo<echarts.EChartsOption>(() => {
    const subplotEntries = Object.entries(plotConfig?.subplots ?? {});
    const totalSubplots = (parsed.hasVolume ? 1 : 0) + subplotEntries.length;

    const topMargin = 8;
    const bottomSliderReserve = 12;
    const gapPct = totalSubplots >= 4 ? 2.5 : 3.5;
    const usableHeight = 100 - topMargin - bottomSliderReserve;
    const perSubplotTarget = totalSubplots >= 4 ? 11 : 15;
    const mainHeightPct =
      totalSubplots === 0
        ? usableHeight
        : Math.max(30, usableHeight - totalSubplots * perSubplotTarget);
    const subHeightPct =
      totalSubplots > 0
        ? Math.max(6, (usableHeight - mainHeightPct - totalSubplots * gapPct) / totalSubplots)
        : 0;

    const grids: echarts.GridComponentOption[] = [];
    const xAxes: echarts.XAXisComponentOption[] = [];
    const yAxes: echarts.YAXisComponentOption[] = [];
    const titles: echarts.TitleComponentOption[] = [];
    const series: echarts.SeriesOption[] = [];

    let cursorTop = topMargin;
    const pushPane = (paneHeight: number, showXAxisLabels: boolean, paneTitle?: string) => {
      const idx = grids.length;
      if (paneTitle) {
        titles.push({
          text: paneTitle,
          left: 64,
          top: `${Math.max(0, cursorTop - 2.2)}%`,
          textStyle: { fontSize: 11, fontWeight: 500 },
        });
      }
      grids.push({
        left: 60,
        right: 24,
        top: `${cursorTop}%`,
        height: `${paneHeight}%`,
      });
      xAxes.push({
        type: 'category',
        gridIndex: idx,
        data: parsed.labels,
        boundaryGap: true,
        axisLine: { onZero: false },
        splitLine: { show: false },
        axisLabel: { show: showXAxisLabels },
      });
      yAxes.push({
        type: 'value',
        gridIndex: idx,
        scale: true,
        splitNumber: idx === 0 ? 5 : 2,
      });
      cursorTop += paneHeight + gapPct;
      return idx;
    };

    const mainGridIdx = pushPane(mainHeightPct, totalSubplots === 0);

    // Trade markers & PairHistory annotations on main candlestick series (index-addressed for uniqueness)
    const markPoints: Array<{
      name: string;
      coord: [number, number];
      value: string;
      symbol?: string;
      symbolSize?: number;
      symbolRotate?: number;
      itemStyle?: { color: string };
      z?: number;
    }> = [];
    const markLines: Array<
      | {
          name: string;
          yAxis?: number;
          xAxis?: number;
          lineStyle?: { color?: string; width?: number; type?: 'solid' | 'dashed' | 'dotted' };
          z?: number;
        }
      | [
          {
            name: string;
            coord: [number, number];
            lineStyle?: { color?: string; width?: number; type?: 'solid' | 'dashed' | 'dotted' };
            z?: number;
          },
          { coord: [number, number] },
        ]
    > = [];
    const markAreas: Array<
      [
        {
          name: string;
          xAxis?: number;
          yAxis?: number;
          itemStyle: { color?: string; opacity: number };
          z?: number;
        },
        { xAxis?: number; yAxis?: number },
      ]
    > = [];

    const firstTs = parsed.timestamps[0] ?? -Infinity;
    const lastTs = parsed.timestamps[parsed.timestamps.length - 1] ?? Infinity;
    const isInWindow = (ts: number) => ts >= firstTs && ts <= lastTs;

    const pairTrades = pair ? trades.filter((tr) => tr.pair === pair) : trades;
    for (const tr of pairTrades) {
      if (isInWindow(tr.open_timestamp)) {
        const openIdx = nearestCategoryIndex(parsed.timestamps, tr.open_timestamp);
        if (openIdx !== null) {
          markPoints.push({
            name: `Entry #${tr.trade_id}`,
            coord: [openIdx, tr.open_rate],
            value: tr.is_short ? 'S' : 'L',
            symbolSize: 28,
            itemStyle: { color: tr.is_short ? 'orange' : 'green' },
          });
        }
      }
      if (tr.close_timestamp && tr.close_rate && isInWindow(tr.close_timestamp)) {
        const closeIdx = nearestCategoryIndex(parsed.timestamps, tr.close_timestamp);
        if (closeIdx !== null) {
          markPoints.push({
            name: `Exit #${tr.trade_id}`,
            coord: [closeIdx, tr.close_rate],
            value: 'X',
            symbolSize: 26,
            itemStyle: { color: (tr.close_profit ?? 0) >= 0 ? 'teal' : 'red' },
          });
        }
      }
    }

    for (const ann of annotations ?? []) {
      if (ann.type === 'area') {
        const hasX = ann.start !== undefined && ann.end !== undefined;
        const hasY = ann.y_start !== undefined && ann.y_end !== undefined;
        if (hasX) {
          const sMs = toEpochMs(ann.start);
          const eMs = toEpochMs(ann.end);
          const sIdx = sMs !== null ? nearestCategoryIndex(parsed.timestamps, sMs) : null;
          const eIdx = eMs !== null ? nearestCategoryIndex(parsed.timestamps, eMs) : null;
          if (sIdx !== null && eIdx !== null) {
            markAreas.push([
              {
                name: ann.label ?? '',
                xAxis: sIdx,
                yAxis: ann.y_start,
                itemStyle: ann.color ? { color: ann.color, opacity: 0.18 } : { opacity: 0.15 },
                z: ann.z_level,
              },
              { xAxis: eIdx, yAxis: ann.y_end },
            ]);
          }
        } else if (hasY) {
          markAreas.push([
            {
              name: ann.label ?? '',
              yAxis: ann.y_start,
              itemStyle: ann.color ? { color: ann.color, opacity: 0.18 } : { opacity: 0.15 },
              z: ann.z_level,
            },
            { yAxis: ann.y_end },
          ]);
        }
      } else if (ann.type === 'line') {
        const lineStyle = {
          ...(ann.color ? { color: ann.color } : {}),
          ...(ann.width !== undefined ? { width: ann.width } : {}),
          ...(ann.line_style ? { type: ann.line_style } : {}),
        };
        const hasStyle = Object.keys(lineStyle).length > 0;
        if (
          ann.start !== undefined &&
          ann.end !== undefined &&
          ann.y_start !== undefined &&
          ann.y_end !== undefined
        ) {
          const sMs = toEpochMs(ann.start);
          const eMs = toEpochMs(ann.end);
          const sIdx = sMs !== null ? nearestCategoryIndex(parsed.timestamps, sMs) : null;
          const eIdx = eMs !== null ? nearestCategoryIndex(parsed.timestamps, eMs) : null;
          if (sIdx !== null && eIdx !== null) {
            markLines.push([
              {
                name: ann.label ?? '',
                coord: [sIdx, ann.y_start],
                lineStyle: hasStyle ? lineStyle : undefined,
                z: ann.z_level,
              },
              { coord: [eIdx, ann.y_end] },
            ]);
          }
        } else if (ann.y_start !== undefined || ann.y !== undefined) {
          markLines.push({
            name: ann.label ?? '',
            yAxis: ann.y_start ?? ann.y,
            lineStyle: hasStyle ? lineStyle : undefined,
            z: ann.z_level,
          });
        } else if (ann.start !== undefined) {
          const sMs = toEpochMs(ann.start);
          const sIdx = sMs !== null ? nearestCategoryIndex(parsed.timestamps, sMs) : null;
          if (sIdx !== null) {
            markLines.push({
              name: ann.label ?? '',
              xAxis: sIdx,
              lineStyle: hasStyle ? lineStyle : undefined,
              z: ann.z_level,
            });
          }
        }
      } else if (ann.type === 'point' && ann.x !== undefined && ann.y !== undefined) {
        const ms = toEpochMs(ann.x);
        const idx = ms !== null ? nearestCategoryIndex(parsed.timestamps, ms) : null;
        if (idx !== null) {
          markPoints.push({
            name: ann.label ?? '',
            coord: [idx, ann.y],
            value: ann.label ?? '•',
            symbol: ann.shape,
            symbolSize: ann.size,
            symbolRotate: ann.rotate,
            itemStyle: ann.color ? { color: ann.color } : undefined,
            z: ann.z_level,
          });
        }
      }
    }

    series.push({
      name: pair ?? 'OHLC',
      type: 'candlestick',
      xAxisIndex: mainGridIdx,
      yAxisIndex: mainGridIdx,
      data: parsed.ohlc,
      markPoint: markPoints.length > 0 ? { data: markPoints } : undefined,
      markLine: markLines.length > 0 ? { symbol: 'none', data: markLines as never } : undefined,
      markArea: markAreas.length > 0 ? { data: markAreas as never } : undefined,
    });

    // Entry/exit strategy signal scatter markers on mainGridIdx
    const closeIdx = parsed.colMap.get('close');
    const signalSpecs: Array<{
      name: string;
      priceCol: string;
      flagCols: string[];
      color: string;
      rotate: number;
    }> = [
      {
        name: 'Enter Long',
        priceCol: '_enter_long_signal_close',
        flagCols: ['enter_long', 'buy'],
        color: 'teal',
        rotate: 0,
      },
      {
        name: 'Exit Long',
        priceCol: '_exit_long_signal_close',
        flagCols: ['exit_long', 'sell'],
        color: 'orange',
        rotate: 180,
      },
      {
        name: 'Enter Short',
        priceCol: '_enter_short_signal_close',
        flagCols: ['enter_short'],
        color: 'red',
        rotate: 180,
      },
      {
        name: 'Exit Short',
        priceCol: '_exit_short_signal_close',
        flagCols: ['exit_short'],
        color: 'cyan',
        rotate: 0,
      },
    ];
    for (const sig of signalSpecs) {
      const priceColIdx = parsed.colMap.get(sig.priceCol);
      const flagColIdx = sig.flagCols
        .map((c) => parsed.colMap.get(c))
        .find((idx) => idx !== undefined);
      if (priceColIdx === undefined && (flagColIdx === undefined || closeIdx === undefined)) {
        continue;
      }
      const pts: Array<number | null> = data.map((row) => {
        if (priceColIdx !== undefined) {
          return toNum(row[priceColIdx]);
        }
        if (flagColIdx !== undefined && closeIdx !== undefined && row[flagColIdx] === 1) {
          return toNum(row[closeIdx]);
        }
        return null;
      });
      if (pts.some((v) => v !== null)) {
        series.push({
          name: sig.name,
          type: 'scatter',
          xAxisIndex: mainGridIdx,
          yAxisIndex: mainGridIdx,
          data: pts,
          symbol: 'triangle',
          symbolSize: 10,
          symbolRotate: sig.rotate,
          itemStyle: { color: sig.color },
          z: 5,
        });
      }
    }

    // Helper to append indicator series + optional fill_to band
    const addIndicatorSeries = (
      gridIndex: number,
      indicators: Record<
        string,
        { color?: string; type?: string; fill_to?: string; fill_label?: string; fill_color?: string }
      >,
    ) => {
      for (const [colName, cfg] of Object.entries(indicators)) {
        const colIdx = parsed.colMap.get(colName);
        if (colIdx === undefined) {
          continue;
        }
        const values = data.map((row) => toNum(row[colIdx]));
        const seriesType = cfg.type === 'bar' || cfg.type === 'scatter' ? cfg.type : 'line';

        series.push({
          name: colName,
          type: seriesType,
          xAxisIndex: gridIndex,
          yAxisIndex: gridIndex,
          data: values,
          showSymbol: seriesType === 'scatter',
          smooth: false,
          lineStyle: cfg.color ? { color: cfg.color, width: 1.5 } : { width: 1.5 },
          itemStyle: cfg.color ? { color: cfg.color } : undefined,
        });

        // Band fill between `colName` and `cfg.fill_to`
        if (cfg.fill_to) {
          const targetIdx = parsed.colMap.get(cfg.fill_to);
          if (targetIdx !== undefined) {
            const stackId = `band_${gridIndex}_${colName}_${cfg.fill_to}`;
            const lower: Array<number | null> = [];
            const diff: Array<number | null> = [];
            for (let i = 0; i < data.length; i += 1) {
              const a = values[i];
              const b = toNum(data[i][targetIdx]);
              if (a === null || b === null) {
                lower.push(null);
                diff.push(null);
              } else {
                const lo = Math.min(a, b);
                lower.push(lo);
                diff.push(Math.abs(a - b));
              }
            }
            series.push({
              name: `${colName}__base`,
              type: 'line',
              xAxisIndex: gridIndex,
              yAxisIndex: gridIndex,
              stack: stackId,
              stackStrategy: 'all',
              data: lower,
              lineStyle: { opacity: 0 },
              showSymbol: false,
              silent: true,
              tooltip: { show: false },
            });
            series.push({
              name: cfg.fill_label || `${colName}–${cfg.fill_to}`,
              type: 'line',
              xAxisIndex: gridIndex,
              yAxisIndex: gridIndex,
              stack: stackId,
              stackStrategy: 'all',
              data: diff,
              lineStyle: { opacity: 0 },
              showSymbol: false,
              silent: true,
              areaStyle: {
                color: cfg.fill_color || cfg.color,
                opacity: 0.14,
              },
              tooltip: { show: false },
            });
          }
        }
      }
    };

    if (plotConfig?.main_plot) {
      addIndicatorSeries(mainGridIdx, plotConfig.main_plot);
    }

    // Volume subplot
    if (parsed.hasVolume) {
      const volGridIdx = pushPane(subHeightPct, subplotEntries.length === 0, 'Volume');
      series.push({
        name: 'Volume',
        type: 'bar',
        xAxisIndex: volGridIdx,
        yAxisIndex: volGridIdx,
        data: parsed.volumes,
      });
    }

    // Custom subplots
    subplotEntries.forEach(([subName, subIndicators], idx) => {
      const isLast = idx === subplotEntries.length - 1;
      const subGridIdx = pushPane(subHeightPct, isLast, subName);
      addIndicatorSeries(subGridIdx, subIndicators);
    });

    const allXAxisIndices = xAxes.map((_, i) => i);

    return {
      animation: false,
      title: titles,
      legend: {
        top: 0,
        type: 'scroll',
        data: series
          .map((s) => s.name)
          .filter((name): name is string => typeof name === 'string' && !name.endsWith('__base')),
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'cross' },
      },
      axisPointer: {
        link: [{ xAxisIndex: 'all' }],
      },
      grid: grids,
      xAxis: xAxes,
      yAxis: yAxes,
      dataZoom: [
        {
          type: 'inside',
          xAxisIndex: allXAxisIndices,
          start: parsed.labels.length > 120 ? Math.max(0, 100 - (120 / parsed.labels.length) * 100) : 0,
          end: 100,
        },
        {
          type: 'slider',
          xAxisIndex: allXAxisIndices,
          bottom: 4,
          height: 22,
          start: parsed.labels.length > 120 ? Math.max(0, 100 - (120 / parsed.labels.length) * 100) : 0,
          end: 100,
        },
      ],
      series,
    };
  }, [annotations, data, pair, parsed, plotConfig, trades]);

  const activeReadout = coyoteReadout.value ?? parsed.readouts[parsed.readouts.length - 1] ?? null;

  return (
    <Paper withBorder p="sm" radius="md" miw={0}>
      <Stack gap="xs" miw={0}>
        <Group justify="space-between" wrap="wrap" gap="xs">
          <Group gap="xs" wrap="wrap" miw={0}>
            {pair ? (
              <Text fw={600} size="sm">
                {pair}
              </Text>
            ) : null}
            {timeframe ? (
              <Badge size="sm" variant="light">
                {timeframe}
              </Badge>
            ) : null}
            <Badge size="sm" variant="outline" color="gray">
              {t('chart.candlesCount', { count: data.length })}
            </Badge>
            {activeReadout ? (
              <Group gap="xs" wrap="wrap" data-testid="ohlcv-readout-bar">
                <Text size="xs" c="dimmed" ff="monospace">
                  {activeReadout.tsLabel}
                </Text>
                <Text size="xs" ff="monospace">
                  {t('chart.ohlcOpen')}:{formatNullableNumber(activeReadout.open, 4)}
                </Text>
                <Text size="xs" ff="monospace">
                  {t('chart.ohlcHigh')}:{formatNullableNumber(activeReadout.high, 4)}
                </Text>
                <Text size="xs" ff="monospace">
                  {t('chart.ohlcLow')}:{formatNullableNumber(activeReadout.low, 4)}
                </Text>
                <Text size="xs" ff="monospace">
                  {t('chart.ohlcClose')}:{formatNullableNumber(activeReadout.close, 4)}
                </Text>
                <Text size="xs" c="dimmed" ff="monospace">
                  {t('chart.ohlcVol')}:{formatNullableNumber(activeReadout.volume, 2)}
                </Text>
              </Group>
            ) : null}
          </Group>

          {onOpenPlotConfig ? (
            <Tooltip label={t('chart.openPlotConfig')}>
              <ActionIcon
                variant="light"
                onClick={onOpenPlotConfig}
                aria-label={t('chart.openPlotConfig')}
              >
                <IconAdjustments size={16} />
              </ActionIcon>
            </Tooltip>
          ) : null}
        </Group>

        {data.length === 0 ? (
          <Center h={height}>
            <Text size="sm" c="dimmed">
              {t('chart.emptyCandles')}
            </Text>
          </Center>
        ) : (
          <EChartBox
            option={option}
            height={height}
            resetZoomKey={`${pair ?? ''}::${timeframe ?? ''}`}
            onAxisHoverIndex={handleAxisHoverIndex}
            onMouseLeave={coyoteReadout.leave}
          />
        )}
      </Stack>
    </Paper>
  );
}
