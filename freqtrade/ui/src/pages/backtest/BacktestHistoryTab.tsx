import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Checkbox,
  Divider,
  Group,
  Modal,
  Paper,
  Select,
  Skeleton,
  Stack,
  Table,
  TagsInput,
  Text,
  Textarea,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconChartCandle,
  IconEdit,
  IconGitCompare,
  IconRefresh,
  IconTrash,
} from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { CandleChart } from '@/components/charts/CandleChart';
import { PlotConfiguratorDrawer } from '@/components/charts/PlotConfiguratorDrawer';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import type {
  BacktestHistoryEntry,
  BacktestMarketChange,
  PairHistory,
  PlotConfig,
  WalletHistoryResponse,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { MarketAndWalletCharts } from './BacktestCharts';
import {
  backtestTradeToTradeSchema,
  parseBacktestStrategyResult,
  type ParsedStrategyResult,
} from './types';

function entryKey(entry: BacktestHistoryEntry): string {
  return `${entry.filename}::${entry.strategy}`;
}

interface DeleteHistoryButtonProps {
  entry: BacktestHistoryEntry;
  disabled: boolean;
  onConfirmDelete: (entry: BacktestHistoryEntry) => Promise<void>;
}

function DeleteHistoryButton({
  entry,
  disabled,
  onConfirmDelete,
}: DeleteHistoryButtonProps) {
  const { t } = useTranslation('backtest');
  const { t: tc } = useTranslation('common');
  const hitstop = useHitstop({ durationMs: 400 });

  if (hitstop.isArmed) {
    return (
      <Tooltip label={tc('app.armedAbortHint')}>
        <Button
          size="xs"
          color="red"
          variant="filled"
          onClick={() => hitstop.cancel()}
        >
          {t('history.armedDelete')}
        </Button>
      </Tooltip>
    );
  }

  return (
    <Tooltip label={t('history.deleteRun')}>
      <ActionIcon
        color="red"
        variant="subtle"
        size="sm"
        loading={hitstop.isExecuting}
        disabled={disabled}
        aria-label={t('history.deleteRun')}
        onClick={() => hitstop.trigger(() => onConfirmDelete(entry))}
      >
        <IconTrash size={15} />
      </ActionIcon>
    </Tooltip>
  );
}

export interface BacktestHistoryTabProps {
  botId: string;
  canRunWebserver: boolean;
  refreshSignal: number;
}

export function BacktestHistoryTab({
  botId,
  canRunWebserver,
  refreshSignal,
}: BacktestHistoryTabProps) {
  const { t } = useTranslation('backtest');
  const { t: tc } = useTranslation('common');

  const [entries, setEntries] = useState<BacktestHistoryEntry[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [listError, setListError] = useState<string | null>(null);

  // Multi-select comparison
  const [selectedKeys, setSelectedKeys] = useState<string[]>([]);
  const [comparedResults, setComparedResults] = useState<
    Array<{ key: string; entry: BacktestHistoryEntry; parsed: ParsedStrategyResult }>
  >([]);
  const [loadingCompare, setLoadingCompare] = useState(false);

  // Notes editor modal (optimistic mutation)
  const [notesTarget, setNotesTarget] = useState<BacktestHistoryEntry | null>(null);
  const [notesDraft, setNotesDraft] = useState('');

  // Archive inspection & .zip replay
  const [inspectedEntry, setInspectedEntry] = useState<BacktestHistoryEntry | null>(null);
  const [inspectedResult, setInspectedResult] = useState<ParsedStrategyResult | null>(null);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [marketChange, setMarketChange] = useState<BacktestMarketChange | null>(null);
  const [marketChangeError, setMarketChangeError] = useState<string | null>(null);
  const [walletHistory, setWalletHistory] = useState<WalletHistoryResponse | null>(null);
  const [walletError, setWalletError] = useState<string | null>(null);
  const [loadingInspect, setLoadingInspect] = useState(false);

  // .zip pair history replay inside CandleChart
  const [replayPair, setReplayPair] = useState<string | null>(null);
  const [replayColumns, setReplayColumns] = useState<string[]>([]);
  const [replayHistory, setReplayHistory] = useState<PairHistory | null>(null);
  const [loadingReplay, setLoadingReplay] = useState(false);
  const [replayError, setReplayError] = useState<string | null>(null);
  const [plotConfig, setPlotConfig] = useState<PlotConfig>({
    main_plot: {},
    subplots: {},
  });
  const [plotDrawerOpen, setPlotDrawerOpen] = useState(false);

  const showListSkeleton = useDelayedBusy(loadingList);
  const showInspectSkeleton = useDelayedBusy(loadingInspect);

  const loadHistory = useCallback(async () => {
    if (!canRunWebserver) {
      return;
    }
    setLoadingList(true);
    setListError(null);
    const token = resourceCoordinator.begin(`bt:history:${botId}`, botId);
    try {
      const list = await freqtradeApi.backtestHistory(botId, { signal: token.signal });
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      const sorted = [...list].sort(
        (a, b) => (b.backtest_start_time ?? 0) - (a.backtest_start_time ?? 0),
      );
      setEntries(sorted);
    } catch (err) {
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      setListError(err instanceof Error ? err.message : String(err));
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoadingList(false);
      }
    }
  }, [botId, canRunWebserver]);

  useEffect(() => {
    void loadHistory();
    return () => {
      resourceCoordinator.abort(`bt:history:${botId}`);
    };
  }, [botId, loadHistory, refreshSignal]);

  const toggleSelect = (key: string) => {
    setSelectedKeys((prev) =>
      prev.includes(key) ? prev.filter((k) => k !== key) : [...prev, key],
    );
  };

  const handleCompareSelected = async () => {
    if (!canRunWebserver || selectedKeys.length === 0) {
      return;
    }
    const targetEntries = entries.filter((e) => selectedKeys.includes(entryKey(e)));
    if (targetEntries.length === 0) {
      return;
    }
    setLoadingCompare(true);
    const token = resourceCoordinator.begin(`bt:compare:${botId}`, botId);
    try {
      const settled = await Promise.allSettled(
        targetEntries.map((entry) =>
          freqtradeApi
            .backtestHistoryResult(botId, entry.filename, entry.strategy, {
              signal: token.signal,
            })
            .then((res) => ({
              key: entryKey(entry),
              entry,
              parsed: parseBacktestStrategyResult(res.backtest_result, entry.strategy),
            })),
        ),
      );
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      const loaded: Array<{
        key: string;
        entry: BacktestHistoryEntry;
        parsed: ParsedStrategyResult;
      }> = [];
      let failedCount = 0;
      for (const r of settled) {
        if (r.status === 'fulfilled' && r.value.parsed) {
          loaded.push({
            key: r.value.key,
            entry: r.value.entry,
            parsed: r.value.parsed,
          });
        } else {
          failedCount += 1;
        }
      }
      if (failedCount > 0) {
        notifications.show({
          color: 'yellow',
          title: t('common.errorTitle'),
          message: t('history.comparePartialError', { count: failedCount }),
        });
      }
      setComparedResults(loaded);
    } catch (err) {
      if (resourceCoordinator.isCurrent(token)) {
        notifications.show({
          color: 'red',
          title: t('common.errorTitle'),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoadingCompare(false);
      }
    }
  };

  const handleOpenNotes = (entry: BacktestHistoryEntry) => {
    setNotesTarget(entry);
    setNotesDraft(entry.notes ?? '');
  };

  const handleSaveNotes = async () => {
    if (!notesTarget || !canRunWebserver) {
      return;
    }
    const target = notesTarget;
    const prevNotes = target.notes ?? '';
    const nextNotes = notesDraft;
    const key = entryKey(target);
    setNotesTarget(null);

    const outcome = await runOptimisticEntityMutation({
      entityKey: `bt-notes:${botId}:${key}`,
      applyOptimistic: () => {
        setEntries((prev) =>
          prev.map((e) => (entryKey(e) === key ? { ...e, notes: nextNotes } : e)),
        );
      },
      rollbackEntity: () => {
        setEntries((prev) =>
          prev.map((e) => (entryKey(e) === key ? { ...e, notes: prevNotes } : e)),
        );
      },
      execute: () =>
        freqtradeApi.patchBacktestNotes(botId, target.filename, target.strategy, nextNotes),
      onSuccess: (updatedEntries) => {
        if (Array.isArray(updatedEntries) && updatedEntries.length > 0) {
          const updatedMap = new Map(updatedEntries.map((u) => [entryKey(u), u]));
          setEntries((prev) =>
            prev.map((e) => updatedMap.get(entryKey(e)) ?? e),
          );
        }
      },
      errorTitle: t('history.notesRollback'),
    });

    if (outcome.ok) {
      notifications.show({
        color: 'teal',
        title: t('history.notesSaved'),
        message: `${target.strategy} (${target.filename})`,
      });
    }
  };

  const handleDeleteEntry = async (entry: BacktestHistoryEntry) => {
    if (!canRunWebserver) {
      return;
    }
    try {
      const updated = await freqtradeApi.deleteBacktestHistory(botId, entry.filename);
      const sorted = [...updated].sort(
        (a, b) => (b.backtest_start_time ?? 0) - (a.backtest_start_time ?? 0),
      );
      setEntries(sorted);
      setSelectedKeys((prev) =>
        prev.filter((k) => !k.startsWith(`${entry.filename}::`)),
      );
      setComparedResults((prev) =>
        prev.filter((r) => r.entry.filename !== entry.filename),
      );
      if (inspectedEntry?.filename === entry.filename) {
        setInspectedEntry(null);
        setInspectedResult(null);
        setMarketChange(null);
        setWalletHistory(null);
        setReplayHistory(null);
      }
      notifications.show({
        color: 'teal',
        title: t('history.deleteSuccess'),
        message: entry.filename,
      });
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const handleInspectEntry = async (entry: BacktestHistoryEntry) => {
    if (!canRunWebserver) {
      return;
    }
    setInspectedEntry(entry);
    setLoadingInspect(true);
    setInspectError(null);
    setInspectedResult(null);
    setReplayHistory(null);
    setReplayError(null);
    setPlotConfig({ main_plot: {}, subplots: {} });
    setMarketChange(null);
    setMarketChangeError(null);
    setWalletHistory(null);
    setWalletError(null);

    const token = resourceCoordinator.begin(`bt:inspect:${botId}`, botId);
    try {
      const [resResult, mcResult, walletResult, plotCfgResult] = await Promise.allSettled([
        freqtradeApi.backtestHistoryResult(botId, entry.filename, entry.strategy, {
          signal: token.signal,
        }),
        freqtradeApi.backtestMarketChange(botId, entry.filename, {
          signal: token.signal,
        }),
        freqtradeApi.backtestWallet(botId, entry.filename, entry.strategy, {
          signal: token.signal,
        }),
        freqtradeApi.plotConfig(botId, entry.strategy, { signal: token.signal }),
      ]);

      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }

      if (resResult.status === 'fulfilled') {
        const parsed = parseBacktestStrategyResult(
          resResult.value.backtest_result,
          entry.strategy,
        );
        setInspectedResult(parsed);
        const firstPair = parsed?.pairlist[0] ?? parsed?.trades[0]?.pair ?? null;
        setReplayPair(firstPair);
      } else {
        setInspectedResult(null);
        const reason =
          resResult.reason instanceof Error ? resResult.reason.message : String(resResult.reason);
        setInspectError(t('history.inspectError', { message: reason }));
      }

      if (mcResult.status === 'fulfilled') {
        setMarketChange(mcResult.value);
      } else {
        setMarketChangeError(t('history.marketChangeUnavailable'));
      }

      if (walletResult.status === 'fulfilled') {
        setWalletHistory(walletResult.value);
      } else {
        setWalletError(t('history.walletUnavailable'));
      }

      if (plotCfgResult.status === 'fulfilled' && plotCfgResult.value) {
        setPlotConfig({
          main_plot: plotCfgResult.value.main_plot ?? {},
          subplots: plotCfgResult.value.subplots ?? {},
        });
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoadingInspect(false);
      }
    }
  };

  const handleLoadReplay = async () => {
    if (!canRunWebserver || !inspectedEntry || !replayPair) {
      return;
    }
    setLoadingReplay(true);
    setReplayError(null);
    const token = resourceCoordinator.begin(`bt:replay:${botId}`, botId);
    try {
      const plotCols = [
        ...Object.keys(plotConfig.main_plot ?? {}),
        ...Object.values(plotConfig.subplots ?? {}).flatMap((sub) => Object.keys(sub)),
      ];
      const mergedCols = Array.from(new Set([...plotCols, ...replayColumns])).filter(Boolean);
      const history = await freqtradeApi.backtestPairHistory(
        botId,
        inspectedEntry.filename,
        inspectedEntry.strategy,
        {
          pair: replayPair,
          columns: mergedCols.length > 0 ? mergedCols : undefined,
        },
        { signal: token.signal },
      );
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      setReplayHistory(history);
      notifications.show({
        color: 'teal',
        title: t('history.replaySectionTitle'),
        message: t('history.replayLoaded', {
          pair: history.pair,
          count: history.data.length,
        }),
      });
    } catch (err) {
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      const msg = err instanceof Error ? err.message : String(err);
      setReplayError(msg);
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoadingReplay(false);
      }
    }
  };

  const replayTrades = useMemo(() => {
    if (!inspectedResult || !replayPair) {
      return [];
    }
    return inspectedResult.trades
      .filter((tr) => tr.pair === replayPair)
      .map((tr, idx) => backtestTradeToTradeSchema(tr, idx, inspectedResult.strategyName));
  }, [inspectedResult, replayPair]);

  const replayPairOptions = useMemo(() => {
    if (!inspectedResult) {
      return [];
    }
    return Array.from(
      new Set([
        ...inspectedResult.pairlist,
        ...inspectedResult.trades.map((tr) => tr.pair),
      ]),
    ).filter(Boolean);
  }, [inspectedResult]);

  return (
    <Stack gap="md">
      {/* History Table */}
      <Paper withBorder p="md" radius="md">
        <Stack gap="sm">
          <Group justify="space-between" wrap="wrap">
            <Stack gap={2}>
              <Text fw={600} size="sm">
                {t('history.listTitle')}
              </Text>
            </Stack>
            <Group gap="xs">
              <Button
                size="xs"
                leftSection={<IconGitCompare size={14} />}
                onClick={handleCompareSelected}
                loading={loadingCompare}
                disabled={!canRunWebserver || selectedKeys.length === 0}
              >
                {t('history.compareSelected', { count: selectedKeys.length })}
              </Button>
              {selectedKeys.length > 0 ? (
                <Button
                  size="xs"
                  variant="subtle"
                  onClick={() => {
                    setSelectedKeys([]);
                    setComparedResults([]);
                  }}
                >
                  {t('history.clearSelection')}
                </Button>
              ) : null}
              <Button
                size="xs"
                variant="default"
                leftSection={<IconRefresh size={14} />}
                onClick={() => void loadHistory()}
                disabled={!canRunWebserver}
              >
                {t('common.refresh')}
              </Button>
            </Group>
          </Group>

          {listError ? (
            <Alert color="red" variant="light" title={t('common.errorTitle')}>
              {listError}
            </Alert>
          ) : null}

          {showListSkeleton ? (
            <Stack gap="xs">
              <Skeleton height={34} radius="sm" />
              <Skeleton height={34} radius="sm" />
              <Skeleton height={34} radius="sm" />
            </Stack>
          ) : entries.length === 0 ? (
            <Text size="sm" c="dimmed" py="md" ta="center">
              {t('history.emptyHistory')}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={720}>
              <Table striped highlightOnHover withTableBorder>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th w={40} style={{ whiteSpace: 'nowrap' }} />
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colStrategy')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colFilename')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colTimeframe')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colRunTime')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colNotes')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('common.actions')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {entries.map((entry) => {
                    const key = entryKey(entry);
                    const checked = selectedKeys.includes(key);
                    const isInspected =
                      inspectedEntry && entryKey(inspectedEntry) === key;
                    return (
                      <Table.Tr key={key}>
                        <Table.Td>
                          <Checkbox
                            checked={checked}
                            onChange={() => toggleSelect(key)}
                            aria-label={entry.filename}
                          />
                        </Table.Td>
                        <Table.Td fw={600}>{entry.strategy}</Table.Td>
                        <Table.Td ff="monospace" fz="xs">
                          {entry.filename}
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                          >
                            {entry.timeframe || '—'}
                          </Badge>
                        </Table.Td>
                        <Table.Td fz="xs">
                          {entry.backtest_start_time
                            ? dayjs(entry.backtest_start_time * 1000).format(
                                'YYYY-MM-DD HH:mm',
                              )
                            : '—'}
                        </Table.Td>
                        <Table.Td maw={240}>
                          <Text size="xs" lineClamp={2} c={entry.notes ? undefined : 'dimmed'}>
                            {entry.notes || '—'}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Group gap={6} wrap="nowrap">
                            <Button
                              size="xs"
                              variant={isInspected ? 'filled' : 'light'}
                              leftSection={<IconChartCandle size={14} />}
                              onClick={() => void handleInspectEntry(entry)}
                              disabled={!canRunWebserver}
                            >
                              {t('history.inspectRun')}
                            </Button>
                            <Tooltip label={t('history.editNotes')}>
                              <ActionIcon
                                variant="subtle"
                                size="sm"
                                aria-label={t('history.editNotes')}
                                onClick={() => handleOpenNotes(entry)}
                                disabled={!canRunWebserver}
                              >
                                <IconEdit size={15} />
                              </ActionIcon>
                            </Tooltip>
                            <DeleteHistoryButton
                              entry={entry}
                              disabled={!canRunWebserver}
                              onConfirmDelete={handleDeleteEntry}
                            />
                          </Group>
                        </Table.Td>
                      </Table.Tr>
                    );
                  })}
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          )}
        </Stack>
      </Paper>

      {/* Multi-Select Comparison Table */}
      {comparedResults.length > 0 ? (
        <Paper withBorder p="md" radius="md">
          <Stack gap="xs">
            <Text fw={600} size="sm">
              {t('history.comparisonTitle')}
            </Text>
            <Table.ScrollContainer minWidth={560}>
              <Table striped withTableBorder>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('history.colMetric')}</Table.Th>
                    {comparedResults.map((item) => (
                      <Table.Th key={item.key} style={{ whiteSpace: 'nowrap' }}>
                        <Tooltip label={item.entry.filename}>
                          <Text size="xs" fw={700}>
                            {item.entry.strategy}
                          </Text>
                        </Tooltip>
                      </Table.Th>
                    ))}
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiTotalTrades')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>{item.parsed.totalTrades}</Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiTotalProfit')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {formatNullableNumber(
                          item.parsed.profitTotalAbs,
                          item.parsed.stakeCurrencyDecimals,
                          item.parsed.stakeCurrency ? ` ${item.parsed.stakeCurrency}` : '',
                        )}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiTotalProfitPct')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {formatNullablePercent(item.parsed.profitTotal, { isRatio: true })}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiWinRate')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {formatNullablePercent(
                          safeRatio(item.parsed.wins, item.parsed.totalTrades),
                          { isRatio: true },
                        )}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiProfitFactor')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {item.parsed.totalTrades > 0
                          ? formatNullableNumber(item.parsed.profitFactor, 2)
                          : '—'}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiSharpe')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {item.parsed.totalTrades > 0
                          ? `${formatNullableNumber(item.parsed.sharpe, 2)} / ${formatNullableNumber(item.parsed.sortino, 2)}`
                          : '—'}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiMaxDrawdown')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {item.parsed.totalTrades > 0
                          ? formatNullablePercent(item.parsed.maxDrawdownAccount, {
                              isRatio: true,
                            })
                          : '—'}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiCagr')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {item.parsed.totalTrades > 0
                          ? formatNullablePercent(item.parsed.cagr, { isRatio: true })
                          : '—'}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                  <Table.Tr>
                    <Table.Td fw={500}>{t('runner.kpiMarketChange')}</Table.Td>
                    {comparedResults.map((item) => (
                      <Table.Td key={item.key}>
                        {formatNullablePercent(item.parsed.marketChange, { isRatio: true })}
                      </Table.Td>
                    ))}
                  </Table.Tr>
                </Table.Tbody>
              </Table>
            </Table.ScrollContainer>
          </Stack>
        </Paper>
      ) : null}

      {/* Archive Analytics & .zip Candle Replay */}
      {inspectedEntry ? (
        <Paper withBorder p="md" radius="md">
          <Stack gap="md">
            <Group justify="space-between" wrap="wrap">
              <Stack gap={2}>
                <Text fw={600} size="sm">
                  {t('history.replaySectionTitle')}
                </Text>
                <Text size="xs" c="dimmed">
                  {t('history.replaySelectedRun', {
                    strategy: inspectedEntry.strategy,
                    filename: inspectedEntry.filename,
                  })}
                </Text>
              </Stack>
              {inspectedResult ? (
                <Group gap="xs">
                  <Badge
                    variant="light"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {t('runner.kpiTotalTrades')}: {inspectedResult.totalTrades}
                  </Badge>
                  <Badge
                    variant="light"
                    color={inspectedResult.profitTotal >= 0 ? 'teal' : 'red'}
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {formatNullablePercent(inspectedResult.profitTotal, { isRatio: true })}
                  </Badge>
                </Group>
              ) : null}
            </Group>

            {inspectError ? (
              <Alert color="red" variant="light" title={t('common.errorTitle')}>
                {inspectError}
              </Alert>
            ) : null}

            {showInspectSkeleton ? (
              <Skeleton height={220} radius="md" />
            ) : (
              <>
                <MarketAndWalletCharts
                  marketChange={marketChange}
                  walletHistory={walletHistory}
                  marketChangeError={marketChangeError}
                  walletError={walletError}
                />

                <Divider />

                <Group align="flex-end" wrap="wrap">
                  <Select
                    label={t('history.replayPairLabel')}
                    placeholder={t('history.replayPairPlaceholder')}
                    data={replayPairOptions}
                    value={replayPair}
                    onChange={(v) => {
                      setReplayPair(v);
                      setReplayHistory(null);
                      setReplayError(null);
                    }}
                    searchable
                    w={220}
                  />
                  <TagsInput
                    label={t('history.replayColumnsLabel')}
                    placeholder={t('history.replayColumnsPlaceholder')}
                    value={replayColumns}
                    onChange={setReplayColumns}
                    flex={1}
                    miw={220}
                  />
                  <Button
                    leftSection={<IconChartCandle size={15} />}
                    onClick={() => void handleLoadReplay()}
                    loading={loadingReplay}
                    disabled={!canRunWebserver || !replayPair}
                  >
                    {t('history.replayLoadBtn')}
                  </Button>
                </Group>

                {replayError ? (
                  <Alert color="red" variant="light" title={t('common.errorTitle')}>
                    {replayError}
                  </Alert>
                ) : null}

                {replayHistory ? (
                  <CandleChart
                    columns={replayHistory.columns}
                    data={replayHistory.data}
                    plotConfig={plotConfig}
                    trades={replayTrades}
                    annotations={replayHistory.annotations}
                    pair={replayHistory.pair}
                    timeframe={replayHistory.timeframe}
                    height={520}
                    onOpenPlotConfig={() => setPlotDrawerOpen(true)}
                  />
                ) : null}
              </>
            )}
          </Stack>
        </Paper>
      ) : null}

      <PlotConfiguratorDrawer
        opened={plotDrawerOpen}
        onClose={() => setPlotDrawerOpen(false)}
        plotConfig={plotConfig}
        allColumns={replayHistory?.all_columns ?? replayHistory?.columns ?? []}
        onApply={(next) => setPlotConfig(next)}
      />

      {/* Notes Edit Modal */}
      <Modal
        opened={notesTarget !== null}
        onClose={() => setNotesTarget(null)}
        title={t('history.notesModalTitle')}
      >
        <Stack gap="md">
          {notesTarget ? (
            <Text size="xs" c="dimmed" ff="monospace">
              {notesTarget.strategy} · {notesTarget.filename}
            </Text>
          ) : null}
          <Textarea
            autosize
            minRows={4}
            maxRows={10}
            placeholder={t('history.notesPlaceholder')}
            value={notesDraft}
            onChange={(e) => setNotesDraft(e.currentTarget.value)}
          />
          <Group justify="flex-end">
            <Button variant="default" onClick={() => setNotesTarget(null)}>
              {tc('app.cancel')}
            </Button>
            <Button onClick={() => void handleSaveNotes()}>{tc('app.save')}</Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
