import { useMemo, useState } from 'react';
import { Alert, Badge, Box, Button, Divider, Drawer, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import { wickApi } from '@/core/api/wickApi';
import type { WickHistoryItem, WickLlmAnalysis } from '@/core/api/wickTypes';
import { fmtClock, fmtNumber, fmtPercent, fmtPrice } from '../format';
import { formatTs } from './recordsFormat';

export interface WickReplayDrawerProps {
  botId: string;
  item: WickHistoryItem | null;
  onClose: () => void;
  onAnalyzed?: (analysis: WickLlmAnalysis) => void;
}

export function WickReplayDrawer({ botId, item, onClose, onAnalyzed }: WickReplayDrawerProps) {
  const { t } = useTranslation('wick');
  const [analyzing, setAnalyzing] = useState(false);
  const [analysis, setAnalysis] = useState<WickLlmAnalysis | null>(null);
  const [error, setError] = useState<string | null>(null);

  const chartOption = useMemo<echarts.EChartsOption | null>(() => {
    if (!item || item.candles.length === 0) return null;
    const labels = item.candles.map((c) => fmtClock(c[0]));
    // ECharts candlestick expects [open, close, lowest, highest]
    const kData = item.candles.map((c) => [c[1], c[4], c[3], c[2]]);
    const wickIdx = item.candles.findIndex((c) => c[0] === item.ts_ms);
    const exitIdx = item.candles.findIndex((c) => c[0] === item.shadow_exit_bar_ts_ms);

    const markLines: Array<Record<string, unknown>> = [
      {
        yAxis: item.shadow_entry_price,
        name: 'Entry',
        lineStyle: { color: '#339af0', type: 'dashed' },
        label: { formatter: `接针 ${fmtPrice(item.shadow_entry_price)}` },
      },
      {
        yAxis: item.shadow_target_price,
        name: 'Target',
        lineStyle: { color: '#20c997', type: 'dashed' },
        label: { formatter: `目标 ${fmtPrice(item.shadow_target_price)}` },
      },
    ];
    if (wickIdx >= 0) {
      markLines.push({
        xAxis: labels[wickIdx],
        lineStyle: { color: '#fd7e14', type: 'dotted' },
        label: { formatter: '插针 t0' },
      });
    }
    if (exitIdx >= 0) {
      markLines.push({
        xAxis: labels[exitIdx],
        lineStyle: { color: '#20c997', type: 'dotted' },
        label: { formatter: '模拟出场' },
      });
    }

    return {
      animation: false,
      grid: { left: 64, right: 20, top: 28, bottom: 28 },
      tooltip: { trigger: 'axis', axisPointer: { type: 'cross' } },
      xAxis: { type: 'category', data: labels, boundaryGap: true },
      yAxis: { type: 'value', scale: true },
      series: [
        {
          type: 'candlestick',
          name: item.symbol,
          data: kData,
          itemStyle: {
            color: '#20c997',
            color0: '#fa5252',
            borderColor: '#20c997',
            borderColor0: '#fa5252',
          },
          markLine: {
            symbol: 'none',
            silent: true,
            animation: false,
            data: markLines,
          },
        },
      ],
    };
  }, [item]);

  const runSingleAnalysis = async () => {
    if (!item) return;
    setAnalyzing(true);
    setError(null);
    setAnalysis(null);
    try {
      const res = await wickApi.analyzeHistory(botId, {
        scope: 'single',
        wick_id: item.id,
        symbol: [item.symbol],
        min_dd: Math.min(0.001, item.drawdown * 0.9),
        min_z: Math.min(1.5, item.z_score * 0.9),
      });
      setAnalysis(res);
      onAnalyzed?.(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setAnalyzing(false);
    }
  };

  return (
    <Drawer
      opened={item !== null}
      onClose={() => {
        setAnalysis(null);
        setError(null);
        onClose();
      }}
      position="right"
      size="xl"
      title={item ? t('records.history.drawerTitle', { symbol: item.symbol }) : ''}
    >
      {item ? (
        <Stack gap="md" data-testid="wick-replay-drawer">
          <Box
            p="sm"
            style={{
              borderLeft: '3px solid var(--mantine-color-blue-6)',
              background: 'var(--mantine-color-default)',
              borderRadius: 4,
            }}
          >
            <Text size="xs" fw={700} c="dimmed" mb={4}>
              {t('records.history.drawerPlainTitle')}
            </Text>
            <Text size="sm" lh={1.6}>
              {t('records.history.drawerPlainBody', {
                time: formatTs(item.ts_ms),
                symbol: item.symbol,
                drop: fmtPercent(item.drawdown, 2),
                z: fmtNumber(item.z_score, 1),
                rebound: fmtPercent(item.rebound_in_bar, 0),
                regime: t(`enums.regime.${item.regime}`),
                entry: fmtPrice(item.shadow_entry_price),
                exit: t(`records.history.exitLabels.${item.shadow_exit_reason}`, {
                  defaultValue: item.shadow_exit_reason,
                }),
                pnl: `${item.shadow_pnl_bps >= 0 ? '+' : ''}${item.shadow_pnl_bps.toFixed(1)}`,
                maxReb: fmtPercent(item.max_rebound_pct, 2),
                maxAdv: fmtPercent(item.max_adverse_pct, 2),
              })}
            </Text>
          </Box>

          {chartOption ? (
            <div>
              <Text size="xs" fw={600} mb={4}>
                {t('records.history.drawerChartTitle')}
              </Text>
              <EChartBox option={chartOption} height={300} />
            </div>
          ) : null}

          <SimpleGrid cols={3} spacing="sm" style={{ fontVariantNumeric: 'tabular-nums' }}>
            <div>
              <Text size="xs" c="dimmed">
                {t('records.history.cols.drop')}
              </Text>
              <Text size="sm" fw={600}>
                -{fmtPercent(item.drawdown, 2)} ({fmtNumber(item.z_score, 1)}x)
              </Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">
                {t('records.history.cols.rho')}
              </Text>
              <Text size="sm" fw={600}>
                {item.rho_venue !== null ? fmtPercent(item.rho_venue, 0) : '-'} (OKX{' '}
                {item.ref_drawdown !== null ? `-${fmtPercent(item.ref_drawdown, 2)}` : '-'})
              </Text>
            </div>
            <div>
              <Text size="xs" c="dimmed">
                {t('records.history.cols.pnl')}
              </Text>
              <Text size="sm" fw={600} c={item.shadow_pnl_bps >= 0 ? 'teal' : 'red'}>
                {item.shadow_pnl_bps >= 0 ? '+' : ''}
                {item.shadow_pnl_bps.toFixed(1)} bps
              </Text>
            </div>
          </SimpleGrid>

          <Divider />

          <Stack gap="xs">
            <Group justify="space-between" align="center">
              <Text size="sm" fw={600}>
                {t('records.llm.title')}
              </Text>
              <Button size="xs" loading={analyzing} onClick={runSingleAnalysis}>
                {analyzing ? t('records.llm.running') : t('records.llm.runSingle')}
              </Button>
            </Group>
            {error ? (
              <Alert color="red" role="alert">
                {t('records.llm.failed')}: {error}
              </Alert>
            ) : null}
            {analysis ? (
              <Box
                p="sm"
                style={{
                  border: '1px solid var(--mantine-color-default-border)',
                  borderRadius: 6,
                }}
              >
                <Stack gap={6}>
                  <Group gap="xs">
                    <Badge size="xs" variant="light" color="blue">
                      {analysis.model}
                    </Badge>
                    {analysis.latency_ms ? (
                      <Text size="xs" c="dimmed">
                        {analysis.latency_ms} ms
                      </Text>
                    ) : null}
                  </Group>
                  <Text size="sm" fw={700}>
                    {analysis.headline}
                  </Text>
                  <Text size="sm" lh={1.55}>
                    {analysis.regime_audit}
                  </Text>
                  {analysis.beginner_takeaway ? (
                    <Text size="sm" c="teal" lh={1.5}>
                      {t('records.llm.beginnerTakeaway')}: {analysis.beginner_takeaway}
                    </Text>
                  ) : null}
                </Stack>
              </Box>
            ) : null}
          </Stack>
        </Stack>
      ) : null}
    </Drawer>
  );
}
