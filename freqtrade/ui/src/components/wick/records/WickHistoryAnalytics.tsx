import { useMemo } from 'react';
import { Box, SimpleGrid, Stack, Text } from '@mantine/core';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import type { WickHistoryItem, WickHistorySummary, WickRegime } from '@/core/api/wickTypes';
import { fmtNumber, fmtPercent } from '../format';

const REGIME_COLOR: Record<WickRegime, string> = {
  MARKET_PANIC_LIQUIDITY: '#339af0',
  ISOLATED_WICK: '#fd7e14',
  ADVERSE_TREND_REGIME: '#fa5252',
};

export interface WickHistoryAnalyticsProps {
  summary: WickHistorySummary;
  items: WickHistoryItem[];
  onSelectWick: (item: WickHistoryItem) => void;
}

export function WickHistoryAnalytics({
  summary,
  items,
  onSelectWick,
}: WickHistoryAnalyticsProps) {
  const { t } = useTranslation('wick');

  const total = summary.total_wicks;
  const panicCount = summary.regime_counts.MARKET_PANIC_LIQUIDITY ?? 0;
  const isolatedCount = summary.regime_counts.ISOLATED_WICK ?? 0;
  const adverseCount = summary.regime_counts.ADVERSE_TREND_REGIME ?? 0;
  const panicShare = total > 0 ? panicCount / total : null;

  const { scatterOption, hourlyOption } = useMemo(() => {
    const byRegime: Record<WickRegime, Array<{ value: [number, number]; wickId: string; symbol: string }>> = {
      MARKET_PANIC_LIQUIDITY: [],
      ISOLATED_WICK: [],
      ADVERSE_TREND_REGIME: [],
    };
    for (const it of items) {
      byRegime[it.regime].push({
        value: [Number((it.drawdown * 100).toFixed(3)), Number(it.shadow_pnl_bps.toFixed(1))],
        wickId: it.id,
        symbol: it.symbol,
      });
    }

    const scatter: echarts.EChartsOption = {
      animation: false,
      grid: { left: 56, right: 16, top: 32, bottom: 36 },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      tooltip: {
        trigger: 'item',
        formatter: (params: unknown) => {
          const p = params as { seriesName?: string; data?: { value?: [number, number]; symbol?: string } };
          const v = p.data?.value;
          if (!v) return '';
          return `${p.data?.symbol ?? ''} · ${p.seriesName ?? ''}<br/>-${v[0].toFixed(2)}% -> ${v[1] >= 0 ? '+' : ''}${v[1].toFixed(1)} bps`;
        },
      },
      xAxis: {
        type: 'value',
        name: t('records.history.scatterX'),
        nameLocation: 'middle',
        nameGap: 22,
        nameTextStyle: { fontSize: 11 },
      },
      yAxis: {
        type: 'value',
        name: t('records.history.scatterY'),
        nameTextStyle: { fontSize: 11 },
      },
      series: (['MARKET_PANIC_LIQUIDITY', 'ISOLATED_WICK', 'ADVERSE_TREND_REGIME'] as WickRegime[]).map(
        (reg) => ({
          type: 'scatter' as const,
          name: t(`enums.regime.${reg}`),
          symbolSize: 10,
          itemStyle: { color: REGIME_COLOR[reg], opacity: 0.85 },
          data: byRegime[reg],
        }),
      ),
    };

    const hours = summary.by_hour_utc.map((b) => `${String(b.hour).padStart(2, '0')}:00`);
    const hourly: echarts.EChartsOption = {
      animation: false,
      grid: { left: 42, right: 12, top: 32, bottom: 28 },
      legend: { top: 0, textStyle: { fontSize: 11 } },
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      xAxis: { type: 'category', data: hours, axisLabel: { fontSize: 10, interval: 2 } },
      yAxis: { type: 'value', minInterval: 1 },
      series: (['MARKET_PANIC_LIQUIDITY', 'ISOLATED_WICK', 'ADVERSE_TREND_REGIME'] as WickRegime[]).map(
        (reg) => ({
          type: 'bar' as const,
          stack: 'wicks',
          name: t(`enums.regime.${reg}`),
          itemStyle: { color: REGIME_COLOR[reg] },
          data: summary.by_hour_utc.map((b) => b[reg]),
        }),
      ),
    };

    return { scatterOption: scatter, hourlyOption: hourly };
  }, [items, summary, t]);

  const kpiStyle = {
    padding: '10px 12px',
    border: '1px solid var(--mantine-color-default-border)',
    borderRadius: 6,
    fontVariantNumeric: 'tabular-nums' as const,
  };

  return (
    <Stack gap="sm" data-testid="wick-history-analytics">
      <SimpleGrid cols={{ base: 2, lg: 4 }} spacing="sm">
        <Box style={kpiStyle}>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiTotal')}
          </Text>
          <Text fz={22} fw={700}>
            {total}
          </Text>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiHalfLifeSub', { count: summary.touched_tier1_count })}
          </Text>
        </Box>
        <Box style={kpiStyle}>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiPanicRatio')}
          </Text>
          <Text fz={22} fw={700} c="blue">
            {panicShare !== null ? fmtPercent(panicShare, 1) : '-'}
          </Text>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiPanicSub', {
              isolated: isolatedCount,
              panic: panicCount,
              adverse: adverseCount,
            })}
          </Text>
        </Box>
        <Box style={kpiStyle}>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiWinRate')}
          </Text>
          <Text
            fz={22}
            fw={700}
            c={
              summary.avg_shadow_pnl_bps !== null && summary.avg_shadow_pnl_bps > 0
                ? 'teal'
                : 'red'
            }
          >
            {summary.shadow_win_rate !== null ? fmtPercent(summary.shadow_win_rate, 1) : '-'}
          </Text>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiAvgPnl', {
              bps:
                summary.avg_shadow_pnl_bps !== null
                  ? `${summary.avg_shadow_pnl_bps >= 0 ? '+' : ''}${summary.avg_shadow_pnl_bps.toFixed(1)}`
                  : '-',
            })}
          </Text>
        </Box>
        <Box style={kpiStyle}>
          <Text size="xs" c="dimmed">
            {t('records.history.kpiHalfLife')}
          </Text>
          <Text fz={22} fw={700}>
            {summary.median_recovery_half_life_s !== null
              ? `${fmtNumber(summary.median_recovery_half_life_s / 60, 1)} min`
              : '-'}
          </Text>
          <Text size="xs" c="dimmed">
            {summary.median_recovery_half_life_s !== null
              ? `${Math.round(summary.median_recovery_half_life_s)} s`
              : '-'}
          </Text>
        </Box>
      </SimpleGrid>

      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        <Box
          p="xs"
          style={{ border: '1px solid var(--mantine-color-default-border)', borderRadius: 6 }}
        >
          <Text size="xs" fw={600} mb={4}>
            {t('records.history.scatterTitle')}
          </Text>
          <EChartBox
            option={scatterOption}
            height={230}
            onPointClick={(params) => {
              const p = params as { data?: { wickId?: string } };
              const id = p.data?.wickId;
              const match = id ? items.find((x) => x.id === id) : undefined;
              if (match) onSelectWick(match);
            }}
          />
        </Box>
        <Box
          p="xs"
          style={{ border: '1px solid var(--mantine-color-default-border)', borderRadius: 6 }}
        >
          <Text size="xs" fw={600} mb={4}>
            {t('records.history.hourlyTitle')}
          </Text>
          <EChartBox option={hourlyOption} height={230} />
        </Box>
      </SimpleGrid>
    </Stack>
  );
}
