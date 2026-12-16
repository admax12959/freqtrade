import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Button,
  Card,
  Group,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Table,
  Text,
  Title,
} from '@mantine/core';
import { IconRefresh } from '@tabler/icons-react';
import type * as echarts from 'echarts';
import { useTranslation } from 'react-i18next';
import { EChartBox } from '@/components/charts/EChartBox';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  EntryTagStat,
  ExitReasonStat,
  MixTagStat,
  PerformanceEntry,
  StatsResponse,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

type AnalyticsSubView = 'performance' | 'tags' | 'stats';

export interface AnalyticsTabProps {
  botId: string;
}

function formatDurationSeconds(seconds: number | null | undefined): string {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds)) {
    return '—';
  }
  const totalSec = Math.max(0, Math.round(seconds));
  const hrs = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  if (hrs > 0) {
    return `${hrs}h ${mins}m`;
  }
  if (mins > 0) {
    return `${mins}m ${secs}s`;
  }
  return `${secs}s`;
}

export function AnalyticsTab({ botId }: AnalyticsTabProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const stakeCurrency = useBotStore((s) => s.runtimeByBot[botId]?.showConfig?.stake_currency ?? 'USDT');

  const [subView, setSubView] = useState<AnalyticsSubView>('performance');
  const [pairFilter, setPairFilter] = useState<string | null>(null);
  const [performance, setPerformance] = useState<PerformanceEntry[]>([]);
  const [entries, setEntries] = useState<EntryTagStat[]>([]);
  const [exits, setExits] = useState<ExitReasonStat[]>([]);
  const [mixTags, setMixTags] = useState<MixTagStat[]>([]);
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [loading, setLoading] = useState(false);

  const showSkeleton = useDelayedBusy(loading);

  const fetchAnalytics = useCallback(async (targetBotId: string, pair?: string | null) => {
    const key = `trade:analytics:${targetBotId}`;
    const token = resourceCoordinator.begin(key, targetBotId);
    setLoading(true);
    try {
      const [perfRes, entRes, extRes, mixRes, statsRes] = await Promise.allSettled([
        freqtradeApi.performance(targetBotId, { signal: token.signal }),
        freqtradeApi.entries(targetBotId, pair || undefined, { signal: token.signal }),
        freqtradeApi.exits(targetBotId, pair || undefined, { signal: token.signal }),
        freqtradeApi.mixTags(targetBotId, pair || undefined, { signal: token.signal }),
        freqtradeApi.stats(targetBotId, { signal: token.signal }),
      ]);
      if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
        return;
      }
      if (perfRes.status === 'fulfilled') {
        setPerformance(perfRes.value);
      }
      if (entRes.status === 'fulfilled') {
        setEntries(entRes.value);
      }
      if (extRes.status === 'fulfilled') {
        setExits(extRes.value);
      }
      if (mixRes.status === 'fulfilled') {
        setMixTags(mixRes.value);
      }
      if (statsRes.status === 'fulfilled') {
        setStats(statsRes.value);
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoading(false);
      }
    }
  }, []);

  useEffect(() => {
    void fetchAnalytics(botId, pairFilter);
    return () => {
      resourceCoordinator.abort(`trade:analytics:${botId}`);
    };
  }, [botId, fetchAnalytics, pairFilter]);

  const perfChartOption = useMemo<echarts.EChartsOption | null>(() => {
    if (performance.length === 0) {
      return null;
    }
    const top = performance.slice(0, 15);
    return {
      animation: false,
      tooltip: { trigger: 'axis' },
      grid: { left: 90, right: 24, top: 16, bottom: 24 },
      xAxis: { type: 'value', name: '%' },
      yAxis: {
        type: 'category',
        data: top.map((p) => p.pair).reverse(),
      },
      series: [
        {
          name: t('trade.colPnl'),
          type: 'bar',
          data: top
            .map((p) => ({
              value: Number((p.profit_pct ?? 0).toFixed(2)),
              itemStyle: { color: (p.profit_pct ?? 0) >= 0 ? 'teal' : 'crimson' },
            }))
            .reverse(),
        },
      ],
    };
  }, [performance, t]);

  const pairOptions = useMemo(() => performance.map((p) => p.pair), [performance]);

  return (
    <Stack gap="md">
      <Group justify="space-between" wrap="wrap" gap="sm">
        <SegmentedControl
          size="xs"
          value={subView}
          onChange={(v) => setSubView(v as AnalyticsSubView)}
          data={[
            { value: 'performance', label: t('trade.analyticsPerformance') },
            { value: 'tags', label: t('trade.analyticsTags') },
            { value: 'stats', label: t('trade.analyticsStats') },
          ]}
        />

        <Group gap="xs">
          {subView === 'tags' ? (
            <Select
              size="xs"
              w={190}
              clearable
              searchable
              placeholder={t('trade.analyticsAllPairs')}
              data={pairOptions}
              value={pairFilter}
              onChange={setPairFilter}
            />
          ) : null}
          <Button
            size="xs"
            variant="subtle"
            leftSection={<IconRefresh size={14} />}
            loading={loading}
            onClick={() => void fetchAnalytics(botId, pairFilter)}
          >
            {tCommon('app.refresh')}
          </Button>
        </Group>
      </Group>

      {showSkeleton && performance.length === 0 && !stats ? (
        <Skeleton h={220} radius="md" />
      ) : null}

      {subView === 'performance' ? (
        performance.length === 0 ? (
          <Text size="sm" c="dimmed">
            {t('trade.analyticsNoData')}
          </Text>
        ) : (
          <Stack gap="md">
            {perfChartOption ? <EChartBox option={perfChartOption} height={240} /> : null}
            <Table.ScrollContainer minWidth={540}>
              <Table striped highlightOnHover verticalSpacing="xs">
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colPair')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.trades')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.relProfit')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.absProfit')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {performance.map((row) => (
                    <Table.Tr key={row.pair}>
                      <Table.Td fw={600}>{row.pair}</Table.Td>
                      <Table.Td ff="monospace">{row.count}</Table.Td>
                      <Table.Td ff="monospace">
                        <Text size="sm" c={row.profit_pct >= 0 ? 'green' : 'red'}>
                          {formatNullablePercent(row.profit_pct)}
                        </Text>
                      </Table.Td>
                      <Table.Td ff="monospace">
                        <Text size="sm" c={row.profit_abs >= 0 ? 'green' : 'red'}>
                          {formatNullableNumber(row.profit_abs, 4, ` ${stakeCurrency}`)}
                        </Text>
                      </Table.Td>
                    </Table.Tr>
                  ))}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          </Stack>
        )
      ) : null}

      {subView === 'tags' ? (
        <Stack gap="md">
          <Card withBorder radius="md" p="sm">
            <Title order={6} mb="xs">
              {t('trade.analyticsEntryTags')}
            </Title>
            {entries.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t('trade.analyticsNoData')}
              </Text>
            ) : (
              <Table.ScrollContainer minWidth={480}>
                <Table striped verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colEnterTag')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.trades')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.relProfit')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.absProfit')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {entries.map((row) => (
                      <Table.Tr key={row.enter_tag}>
                        <Table.Td fw={600}>{row.enter_tag || '—'}</Table.Td>
                        <Table.Td ff="monospace">{row.count}</Table.Td>
                        <Table.Td ff="monospace">
                          <Text size="sm" c={row.profit_pct >= 0 ? 'green' : 'red'}>
                            {formatNullablePercent(row.profit_pct)}
                          </Text>
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {formatNullableNumber(row.profit_abs, 4, ` ${stakeCurrency}`)}
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            )}
          </Card>

          <Card withBorder radius="md" p="sm">
            <Title order={6} mb="xs">
              {t('trade.analyticsExitTags')}
            </Title>
            {exits.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t('trade.analyticsNoData')}
              </Text>
            ) : (
              <Table.ScrollContainer minWidth={480}>
                <Table striped verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colExitReason')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.trades')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.relProfit')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.absProfit')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {exits.map((row) => (
                      <Table.Tr key={row.exit_reason}>
                        <Table.Td fw={600}>{row.exit_reason || '—'}</Table.Td>
                        <Table.Td ff="monospace">{row.count}</Table.Td>
                        <Table.Td ff="monospace">
                          <Text size="sm" c={row.profit_pct >= 0 ? 'green' : 'red'}>
                            {formatNullablePercent(row.profit_pct)}
                          </Text>
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {formatNullableNumber(row.profit_abs, 4, ` ${stakeCurrency}`)}
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            )}
          </Card>

          <Card withBorder radius="md" p="sm">
            <Title order={6} mb="xs">
              {t('trade.analyticsMixTags')}
            </Title>
            {mixTags.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t('trade.analyticsNoData')}
              </Text>
            ) : (
              <Table.ScrollContainer minWidth={480}>
                <Table striped verticalSpacing="xs">
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.analyticsMixTags')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.trades')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.relProfit')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('dashboard.absProfit')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {mixTags.map((row) => (
                      <Table.Tr key={row.mix_tag}>
                        <Table.Td fw={600}>{row.mix_tag || '—'}</Table.Td>
                        <Table.Td ff="monospace">{row.count}</Table.Td>
                        <Table.Td ff="monospace">
                          <Text size="sm" c={row.profit_pct >= 0 ? 'green' : 'red'}>
                            {formatNullablePercent(row.profit_pct)}
                          </Text>
                        </Table.Td>
                        <Table.Td ff="monospace">
                          {formatNullableNumber(row.profit_abs, 4, ` ${stakeCurrency}`)}
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            )}
          </Card>
        </Stack>
      ) : null}

      {subView === 'stats' ? (
        !stats ? (
          <Text size="sm" c="dimmed">
            {t('trade.analyticsNoData')}
          </Text>
        ) : (
          <Stack gap="md">
            <Card withBorder radius="md" p="sm">
              <Title order={6} mb="xs">
                {t('trade.analyticsDurations')}
              </Title>
              <SimpleGrid cols={{ base: 1, sm: 3 }}>
                {Object.entries(stats.durations ?? {}).map(([bucket, val]) => {
                  const label =
                    bucket === 'wins'
                      ? t('trade.analyticsWins')
                      : bucket === 'losses'
                        ? t('trade.analyticsLosses')
                        : bucket === 'draws'
                          ? t('trade.analyticsDraws')
                          : bucket;
                  return (
                    <Stack key={bucket} gap={2}>
                      <Text size="xs" c="dimmed">
                        {label}
                      </Text>
                      <Text size="md" fw={700} ff="monospace">
                        {formatDurationSeconds(val)}
                      </Text>
                    </Stack>
                  );
                })}
              </SimpleGrid>
            </Card>

            <Card withBorder radius="md" p="sm">
              <Title order={6} mb="xs">
                {t('trade.colExitReason')}
              </Title>
              {Object.keys(stats.exit_reasons ?? {}).length === 0 ? (
                <Text size="sm" c="dimmed">
                  {t('trade.analyticsNoData')}
                </Text>
              ) : (
                <Table.ScrollContainer minWidth={480}>
                  <Table striped verticalSpacing="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colExitReason')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.analyticsWins')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.analyticsDraws')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.analyticsLosses')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {Object.entries(stats.exit_reasons).map(([reason, counts]) => (
                        <Table.Tr key={reason}>
                          <Table.Td fw={600}>{reason}</Table.Td>
                          <Table.Td ff="monospace">
                            <Text size="sm" c="green">
                              {counts.wins}
                            </Text>
                          </Table.Td>
                          <Table.Td ff="monospace">{counts.draws}</Table.Td>
                          <Table.Td ff="monospace">
                            <Text size="sm" c="red">
                              {counts.losses}
                            </Text>
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              )}
            </Card>
          </Stack>
        )
      ) : null}
    </Stack>
  );
}
