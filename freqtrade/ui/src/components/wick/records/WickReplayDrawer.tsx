import { useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Box,
  Button,
  Divider,
  Drawer,
  Group,
  SimpleGrid,
  Stack,
  Text,
} from '@mantine/core';
import { IconChevronLeft, IconChevronRight } from '@tabler/icons-react';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type { WickHistoryItem, WickLlmAnalysis } from '@/core/api/wickTypes';
import { fmtClock, fmtNumber, fmtPercent, fmtPrice } from '../format';
import { formatTs } from './recordsFormat';

export interface WickReplayDrawerProps {
  botId: string;
  /** The list the user is stepping through, in display order. */
  items: readonly WickHistoryItem[];
  /** Index of the open item in `items`; -1 means closed. */
  index: number;
  onIndexChange: (index: number) => void;
  onClose: () => void;
  onAnalyzed?: (analysis: WickLlmAnalysis) => void;
}

const NUM = { fontVariantNumeric: 'tabular-nums' } as const;

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
}

export function WickReplayDrawer({
  botId,
  items,
  index,
  onIndexChange,
  onClose,
  onAnalyzed,
}: WickReplayDrawerProps) {
  const { t } = useTranslation('wick');
  const item = index >= 0 ? (items[index] ?? null) : null;
  const total = items.length;

  /** Results are keyed by wick id, so a reply can never land on a different wick. */
  const [analyses, setAnalyses] = useState<Record<string, WickLlmAnalysis>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [analyzingId, setAnalyzingId] = useState<string | null>(null);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => () => controllerRef.current?.abort(), []);

  const opened = item !== null;
  useEffect(() => {
    if (!opened) return undefined;
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || isTypingTarget(e.target)) {
        return;
      }
      if (e.key === 'ArrowLeft' && index > 0) {
        e.preventDefault();
        onIndexChange(index - 1);
      } else if (e.key === 'ArrowRight' && index < total - 1) {
        e.preventDefault();
        onIndexChange(index + 1);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [opened, index, total, onIndexChange]);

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
        lineStyle: { color: '#339af0', type: 'dashed' },
        label: {
          position: 'insideEndBottom',
          formatter: t('records.history.mark.entry', { price: fmtPrice(item.shadow_entry_price) }),
        },
      },
      {
        yAxis: item.shadow_target_price,
        lineStyle: { color: '#20c997', type: 'dashed' },
        label: {
          position: 'insideEndTop',
          formatter: t('records.history.mark.target', { price: fmtPrice(item.shadow_target_price) }),
        },
      },
    ];
    if (wickIdx >= 0) {
      markLines.push({
        xAxis: labels[wickIdx],
        lineStyle: { color: '#fd7e14', type: 'dotted' },
        label: { position: 'insideEndTop', formatter: t('records.history.mark.wick') },
      });
    }
    if (exitIdx >= 0) {
      const adjacentToWick = wickIdx >= 0 && Math.abs(exitIdx - wickIdx) <= 2;
      markLines.push({
        xAxis: labels[exitIdx],
        lineStyle: { color: '#20c997', type: 'dotted' },
        label: {
          position: adjacentToWick ? 'insideMiddleTop' : 'insideEndTop',
          formatter: t('records.history.mark.exit'),
        },
      });
    }

    return {
      animation: false,
      grid: { left: 64, right: 24, top: 36, bottom: 28 },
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
  }, [item, t]);

  const runSingleAnalysis = async (target: WickHistoryItem) => {
    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    const { signal } = controller;
    setAnalyzingId(target.id);
    setErrors((prev) => {
      const next = { ...prev };
      delete next[target.id];
      return next;
    });
    try {
      const res = await wickApi.analyzeHistory(
        botId,
        {
          scope: 'single',
          wick_id: target.id,
          symbol: [target.symbol],
          min_dd: Math.min(0.001, target.drawdown * 0.9),
          min_z: Math.min(1.5, target.z_score * 0.9),
        },
        { signal },
      );
      if (signal.aborted) return;
      setAnalyses((prev) => ({ ...prev, [target.id]: res }));
      onAnalyzed?.(res);
    } catch (err) {
      if (signal.aborted || isAbortError(err)) return;
      setErrors((prev) => ({
        ...prev,
        [target.id]: err instanceof Error ? err.message : String(err),
      }));
    } finally {
      if (controllerRef.current === controller) {
        controllerRef.current = null;
        setAnalyzingId(null);
      }
    }
  };

  const close = () => {
    controllerRef.current?.abort();
    controllerRef.current = null;
    setAnalyzingId(null);
    setErrors({});
    onClose();
  };

  const analysis = item ? (analyses[item.id] ?? null) : null;
  const error = item ? (errors[item.id] ?? null) : null;
  const analyzing = item !== null && analyzingId === item.id;

  return (
    <Drawer
      opened={opened}
      onClose={close}
      position="right"
      size="xl"
      title={
        item ? (
          <Group gap="sm" wrap="nowrap">
            <Text fw={600}>{t('records.history.drawerTitle', { symbol: item.symbol })}</Text>
            <Group gap={6} wrap="nowrap" aria-keyshortcuts="ArrowLeft ArrowRight">
              <ActionIcon
                variant="subtle"
                size="sm"
                disabled={index <= 0}
                onClick={() => onIndexChange(index - 1)}
                aria-label={t('records.history.step.prev')}
                data-testid="wick-replay-prev"
              >
                <IconChevronLeft size={16} />
              </ActionIcon>
              <Text size="xs" c="dimmed" style={NUM} data-testid="wick-replay-position">
                {t('records.history.step.position', { index: index + 1, total })}
              </Text>
              <ActionIcon
                variant="subtle"
                size="sm"
                disabled={index >= total - 1}
                onClick={() => onIndexChange(index + 1)}
                aria-label={t('records.history.step.next')}
                data-testid="wick-replay-next"
              >
                <IconChevronRight size={16} />
              </ActionIcon>
            </Group>
          </Group>
        ) : null
      }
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
                maxReb: fmtPercent(
                  Math.abs(item.max_rebound_pct) < 1e-6 ? 0 : item.max_rebound_pct,
                  2,
                ),
                maxAdv: fmtPercent(
                  Math.abs(item.max_adverse_pct) < 1e-6 ? 0 : item.max_adverse_pct,
                  2,
                ),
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

          <SimpleGrid cols={3} spacing="sm" style={NUM}>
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
              <Button
                size="xs"
                loading={analyzing}
                onClick={() => void runSingleAnalysis(item)}
                data-testid="wick-replay-analyze"
              >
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
                data-testid="wick-replay-analysis"
                style={{
                  borderLeft: '3px solid var(--mantine-color-violet-5)',
                  background: 'var(--mantine-color-default)',
                  borderRadius: 4,
                }}
              >
                <Stack gap={6}>
                  <Group gap="xs">
                    <Badge size="xs" variant="light" color="violet">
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
