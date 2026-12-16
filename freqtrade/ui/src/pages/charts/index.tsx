import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Autocomplete,
  Badge,
  Button,
  Card,
  Group,
  NumberInput,
  SegmentedControl,
  Select,
  Skeleton,
  Stack,
  Switch,
  Text,
  TextInput,
  Title,
} from '@mantine/core';
import {
  IconAdjustments,
  IconChartCandle,
  IconInfoCircle,
  IconRefresh,
} from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { CandleChart } from '@/components/charts/CandleChart';
import { PlotConfiguratorDrawer } from '@/components/charts/PlotConfiguratorDrawer';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  AvailablePairsResponse,
  PairHistory,
  PlotConfig,
  TradeSchema,
} from '@/core/api/types';
import { PageErrorBoundary } from '@/core/capability/BotCapabilityGuard';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { makeDfBufferKey } from '@/core/ws/dfPatcher';
import { useBotStore } from '@/store/botStore';

type ChartSourceMode = 'live' | 'history';

const EMPTY_PLOT_CONFIG: PlotConfig = { main_plot: {}, subplots: {} };
const DEFAULT_TIMEFRAMES = ['1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '1d'];

function makeTimerangeDaysAgo(days: number): string {
  return `${dayjs().subtract(days, 'day').format('YYYYMMDD')}-`;
}

export function ChartsPage() {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));
  const setCandleHistory = useBotStore((s) => s.setCandleHistory);

  const runMode = runtime?.runMode ?? 'unknown';
  const isWebserver = runMode === 'webserver';
  const isTrading = runMode === 'live' || runMode === 'dry_run';
  const showConfig = runtime?.showConfig ?? null;
  const openTrades = runtime?.openTrades ?? [];
  const whitelist = runtime?.whitelist ?? [];

  const [mode, setMode] = useState<ChartSourceMode>(() => (isWebserver ? 'history' : 'live'));
  const [pair, setPair] = useState<string>('');
  const [timeframe, setTimeframe] = useState<string>(showConfig?.timeframe ?? '5m');
  const [candleLimit, setCandleLimit] = useState<number>(500);

  // History mode parameters
  const [strategy, setStrategy] = useState<string>(showConfig?.strategy ?? '');
  const [timerange, setTimerange] = useState<string>(() => makeTimerangeDaysAgo(30));
  const [freqaiModel, setFreqaiModel] = useState<string | null>(null);
  const [historyLiveMode, setHistoryLiveMode] = useState<boolean>(false);

  // Discovery lists for history mode
  const [strategies, setStrategies] = useState<string[]>([]);
  const [freqaiModels, setFreqaiModels] = useState<string[]>([]);
  const [availablePairs, setAvailablePairs] = useState<AvailablePairsResponse | null>(null);

  // Trade overlays
  const [showOpenTrades, setShowOpenTrades] = useState(true);
  const [showClosedTrades, setShowClosedTrades] = useState(true);
  const [closedTrades, setClosedTrades] = useState<TradeSchema[]>([]);

  // Plot config & chart payloads
  const [plotConfig, setPlotConfig] = useState<PlotConfig>(EMPTY_PLOT_CONFIG);
  const [plotDrawerOpen, setPlotDrawerOpen] = useState(false);
  const [liveMeta, setLiveMeta] = useState<PairHistory | null>(null);
  const [historyPayload, setHistoryPayload] = useState<PairHistory | null>(null);

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const showSkeleton = useDelayedBusy(loading);

  // Switch default mode when bot changes between trading and webserver
  useEffect(() => {
    if (isWebserver) {
      setMode('history');
    } else if (isTrading) {
      setMode('live');
    }
  }, [activeBotId, isTrading, isWebserver]);

  useEffect(() => {
    if (showConfig?.timeframe) {
      setTimeframe(showConfig.timeframe);
    }
    if (showConfig?.strategy) {
      setStrategy(showConfig.strategy);
    }
  }, [activeBotId, showConfig?.strategy, showConfig?.timeframe]);

  // Reset chart payload when switching bots so zero cross-bot bleed occurs
  useEffect(() => {
    setPlotConfig(EMPTY_PLOT_CONFIG);
    setPair('');
    setStrategy(showConfig?.strategy ?? '');
    setLiveMeta(null);
    setHistoryPayload(null);
    setClosedTrades([]);
    setStrategies([]);
    setFreqaiModels([]);
    setAvailablePairs(null);
    setErrorMsg(null);
    return () => {
      if (activeBotId) {
        resourceCoordinator.abort(`charts:candles:${activeBotId}`);
        resourceCoordinator.abort(`charts:meta:${activeBotId}`);
        resourceCoordinator.abort(`charts:plotcfg:${activeBotId}`);
      }
    };
  }, [activeBotId]);

  // Discover strategies/models/pairs (webserver only) and closed trades (trading only)
  useEffect(() => {
    if (!activeBotId || runMode === 'unknown') {
      return;
    }
    const key = `charts:meta:${activeBotId}`;
    const token = resourceCoordinator.begin(key, activeBotId);

    if (isWebserver) {
      void Promise.allSettled([
        freqtradeApi.strategies(activeBotId, { signal: token.signal }),
        freqtradeApi.freqaiModels(activeBotId, { signal: token.signal }),
        freqtradeApi.availablePairs(activeBotId, undefined, { signal: token.signal }),
      ]).then(([stratRes, modelRes, availRes]) => {
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        if (stratRes.status === 'fulfilled') {
          const list = stratRes.value.strategies ?? [];
          setStrategies(list);
          setStrategy((prev) => prev || showConfig?.strategy || list[0] || '');
        }
        if (modelRes.status === 'fulfilled') {
          setFreqaiModels(modelRes.value.freqaimodels ?? []);
        }
        if (availRes.status === 'fulfilled') {
          setAvailablePairs(availRes.value);
        }
      });
    } else if (isTrading) {
      void freqtradeApi
        .trades(activeBotId, { limit: 200, offset: 0 }, { signal: token.signal })
        .then((tradesRes) => {
          if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
            return;
          }
          setClosedTrades(tradesRes.trades.filter((tr) => !tr.is_open));
        })
        .catch(() => {
          // Ignore transient closed-trades discovery failure cleanly
        });
    }

    return () => {
      resourceCoordinator.abort(key);
    };
  }, [activeBotId, isTrading, isWebserver, runMode, showConfig?.strategy]);

  const loadStrategyPlotConfig = useCallback(
    async (targetBotId: string, activeStrategy?: string, signal?: AbortSignal) => {
      try {
        const cfg = await freqtradeApi.plotConfig(targetBotId, activeStrategy, { signal });
        setPlotConfig({
          main_plot: cfg.main_plot ?? {},
          subplots: cfg.subplots ?? {},
        });
      } catch {
        // Keep empty plotConfig cleanly when strategy has no plot_config
      }
    },
    [],
  );

  // Load strategy plotConfig whenever bot or strategy changes
  useEffect(() => {
    setPlotConfig(EMPTY_PLOT_CONFIG);
    if (!activeBotId || runMode === 'unknown') {
      return;
    }
    const activeStrategy = mode === 'history' ? strategy || undefined : showConfig?.strategy || undefined;
    if (isWebserver && !activeStrategy) {
      return;
    }
    const key = `charts:plotcfg:${activeBotId}`;
    const token = resourceCoordinator.begin(key, activeBotId);

    void loadStrategyPlotConfig(activeBotId, activeStrategy, token.signal);

    return () => {
      resourceCoordinator.abort(key);
    };
  }, [activeBotId, isWebserver, loadStrategyPlotConfig, mode, runMode, showConfig?.strategy, strategy]);

  // Build deduplicated pair & timeframe options
  const pairOptions = useMemo(() => {
    const set = new Set<string>();
    if (mode === 'live') {
      for (const tr of openTrades) {
        set.add(tr.pair);
      }
      for (const p of whitelist) {
        set.add(p);
      }
    }
    for (const p of availablePairs?.pairs ?? []) {
      set.add(p);
    }
    if (mode === 'history') {
      for (const p of whitelist) {
        set.add(p);
      }
    }
    if (pair && !set.has(pair)) {
      set.add(pair);
    }
    return Array.from(set);
  }, [availablePairs?.pairs, mode, openTrades, pair, whitelist]);

  const timeframeOptions = useMemo(() => {
    const set = new Set<string>(DEFAULT_TIMEFRAMES);
    if (showConfig?.timeframe) {
      set.add(showConfig.timeframe);
    }
    for (const entry of availablePairs?.pair_interval ?? []) {
      if (entry[1]) {
        set.add(entry[1]);
      }
    }
    return Array.from(set);
  }, [availablePairs?.pair_interval, showConfig?.timeframe]);

  // Auto-select first available pair if none chosen
  useEffect(() => {
    if (!pair && pairOptions.length > 0) {
      setPair(pairOptions[0]);
    }
  }, [pair, pairOptions]);

  // Fetch live pairCandles with (botId, epoch) linearizability
  const loadLiveCandles = useCallback(
    async (targetBotId: string, targetPair: string, targetTf: string, limit: number) => {
      if (!targetPair || !targetTf) {
        return;
      }
      const key = `charts:candles:${targetBotId}`;
      const token = resourceCoordinator.begin(key, targetBotId);
      setLoading(true);
      setErrorMsg(null);
      try {
        const res = await freqtradeApi.pairCandles(
          targetBotId,
          { pair: targetPair, timeframe: targetTf, limit },
          { signal: token.signal },
        );
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setCandleHistory(targetBotId, res);
        setLiveMeta(res);
      } catch (err) {
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setErrorMsg(err instanceof Error ? err.message : t('charts.loadFailed'));
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }
    },
    [setCandleHistory, t],
  );

  // Fetch offline pairHistory with (botId, epoch) linearizability
  const loadOfflineHistory = useCallback(
    async (
      targetBotId: string,
      targetPair: string,
      targetTf: string,
      targetStrategy: string,
      targetTimerange: string,
      targetFreqai: string | null,
      targetLiveMode: boolean,
    ) => {
      if (!targetPair || !targetTf) {
        return;
      }
      const key = `charts:candles:${targetBotId}`;
      const token = resourceCoordinator.begin(key, targetBotId);
      setLoading(true);
      setErrorMsg(null);
      try {
        const res = await freqtradeApi.pairHistory(
          targetBotId,
          {
            pair: targetPair,
            timeframe: targetTf,
            timerange: targetTimerange.trim() || makeTimerangeDaysAgo(30),
            strategy: targetStrategy || undefined,
            freqaimodel: targetFreqai || undefined,
            live_mode: targetLiveMode,
          },
          { signal: token.signal },
        );
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setHistoryPayload(res);
      } catch (err) {
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setErrorMsg(err instanceof Error ? err.message : t('charts.loadFailed'));
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }
    },
    [t],
  );

  // Auto-load on live mode pair/timeframe/bot switch (only in trading mode)
  useEffect(() => {
    if (!activeBotId || !isTrading || mode !== 'live' || !pair || !timeframe) {
      return;
    }
    void loadLiveCandles(activeBotId, pair, timeframe, candleLimit);
  }, [activeBotId, candleLimit, isTrading, loadLiveCandles, mode, pair, timeframe]);

  // Read live WS-patched candle buffer
  const liveBuffer = useMemo(() => {
    if (!activeBotId || !pair || !timeframe) {
      return null;
    }
    const key = makeDfBufferKey(activeBotId, pair, timeframe);
    return runtime?.candlesByKey[key] ?? null;
  }, [activeBotId, pair, runtime?.candlesByKey, timeframe]);

  const activeColumns = useMemo(() => {
    if (mode === 'history') {
      return historyPayload?.columns ?? [];
    }
    return liveBuffer?.columns ?? liveMeta?.columns ?? [];
  }, [historyPayload?.columns, liveBuffer?.columns, liveMeta?.columns, mode]);

  const activeAllColumns = useMemo(() => {
    if (mode === 'history') {
      return historyPayload?.all_columns ?? historyPayload?.columns ?? [];
    }
    return liveMeta?.all_columns ?? liveBuffer?.all_columns ?? liveBuffer?.columns ?? [];
  }, [historyPayload, liveBuffer, liveMeta?.all_columns, mode]);

  const activeData = useMemo(() => {
    if (mode === 'history') {
      return historyPayload?.data ?? [];
    }
    return liveBuffer?.data ?? liveMeta?.data ?? [];
  }, [historyPayload?.data, liveBuffer?.data, liveMeta?.data, mode]);

  const activeMeta = mode === 'history' ? historyPayload : liveMeta;

  const overlayTrades = useMemo(() => {
    const combined: TradeSchema[] = [];
    if (showOpenTrades) {
      combined.push(...openTrades);
    }
    if (showClosedTrades) {
      combined.push(...closedTrades);
    }
    return combined;
  }, [closedTrades, openTrades, showClosedTrades, showOpenTrades]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light" icon={<IconInfoCircle size={16} />}>
        <Text size="sm">{tCommon('app.noBotSelected')}</Text>
      </Alert>
    );
  }

  const enterLongCount = activeMeta?.enter_long_signals ?? activeMeta?.buy_signals;
  const exitLongCount = activeMeta?.exit_long_signals ?? activeMeta?.sell_signals;
  const enterShortCount = activeMeta?.enter_short_signals;
  const exitShortCount = activeMeta?.exit_short_signals;
  const annotationsCount = activeMeta?.annotations?.length ?? 0;

  return (
    <PageErrorBoundary fallbackTitle={t('charts.title')}>
      <Stack gap="md" miw={0}>
        <Group justify="space-between" wrap="wrap" gap="sm">
          <Group gap="xs" wrap="wrap">
            <IconChartCandle size={20} />
            <Title order={3}>{t('charts.title')}</Title>
            {mode === 'live' ? (
              <Badge
                size="sm"
                variant="light"
                color={runtime?.wsStatus === 'connected' ? 'green' : 'blue'}
              >
                {runtime?.wsStatus === 'connected'
                  ? t('charts.wsLiveBadge')
                  : t('charts.restSnapshotBadge')}
              </Badge>
            ) : (
              <Badge size="sm" variant="light" color="violet">
                {t('charts.historyModeBadge')}
              </Badge>
            )}
          </Group>

          <SegmentedControl
            size="sm"
            value={mode}
            onChange={(v) => {
              setErrorMsg(null);
              setMode(v as ChartSourceMode);
            }}
            data={[
              {
                value: 'live',
                label: t('charts.modeLive'),
                disabled: !isTrading,
              },
              {
                value: 'history',
                label: t('charts.modeHistory'),
                disabled: !isWebserver,
              },
            ]}
          />
        </Group>

        {/* Controls Card */}
        <Card withBorder radius="md" p="sm">
          <Stack gap="sm">
            <Group align="flex-end" wrap="wrap" gap="sm">
              <Autocomplete
                size="xs"
                w={190}
                label={t('charts.pair')}
                placeholder="BTC/USDT"
                data={pairOptions}
                value={pair}
                onChange={setPair}
              />

              <Select
                size="xs"
                w={105}
                label={t('charts.timeframe')}
                data={timeframeOptions}
                value={timeframe}
                onChange={(v) => {
                  if (v) {
                    setTimeframe(v);
                  }
                }}
              />

              {mode === 'live' ? (
                <NumberInput
                  size="xs"
                  w={105}
                  label={t('charts.candleLimit')}
                  value={candleLimit}
                  onChange={(v) => {
                    if (typeof v === 'number' && v >= 20) {
                      setCandleLimit(v);
                    }
                  }}
                  min={20}
                  max={1500}
                  step={50}
                />
              ) : (
                <>
                  <Select
                    size="xs"
                    w={190}
                    label={t('charts.strategy')}
                    data={strategies.length > 0 ? strategies : strategy ? [strategy] : []}
                    value={strategy || null}
                    onChange={(v) => setStrategy(v ?? '')}
                    searchable
                    clearable
                  />

                  <TextInput
                    size="xs"
                    w={210}
                    label={t('charts.timerange')}
                    placeholder={t('charts.timerangePlaceholder')}
                    ff="monospace"
                    value={timerange}
                    onChange={(e) => setTimerange(e.currentTarget.value)}
                  />

                  <Group gap={4}>
                    <Button
                      size="xs"
                      variant="default"
                      onClick={() => setTimerange(makeTimerangeDaysAgo(7))}
                    >
                      {t('charts.preset7d')}
                    </Button>
                    <Button
                      size="xs"
                      variant="default"
                      onClick={() => setTimerange(makeTimerangeDaysAgo(30))}
                    >
                      {t('charts.preset30d')}
                    </Button>
                    <Button
                      size="xs"
                      variant="default"
                      onClick={() => setTimerange(makeTimerangeDaysAgo(90))}
                    >
                      {t('charts.preset90d')}
                    </Button>
                  </Group>

                  {freqaiModels.length > 0 ? (
                    <Select
                      size="xs"
                      w={180}
                      label={t('charts.freqaiModel')}
                      data={freqaiModels}
                      value={freqaiModel}
                      onChange={setFreqaiModel}
                      searchable
                      clearable
                    />
                  ) : null}

                  <Switch
                    size="xs"
                    label={t('charts.liveModeSwitch')}
                    checked={historyLiveMode}
                    onChange={(e) => setHistoryLiveMode(e.currentTarget.checked)}
                  />
                </>
              )}

              <Button
                size="xs"
                leftSection={<IconRefresh size={14} />}
                loading={loading}
                disabled={!pair || !timeframe}
                onClick={() => {
                  if (mode === 'live') {
                    void loadLiveCandles(activeBotId, pair, timeframe, candleLimit);
                  } else {
                    void loadOfflineHistory(
                      activeBotId,
                      pair,
                      timeframe,
                      strategy,
                      timerange,
                      freqaiModel,
                      historyLiveMode,
                    );
                  }
                }}
              >
                {mode === 'live' ? t('charts.loadCandles') : t('charts.loadHistory')}
              </Button>

              <Button
                size="xs"
                variant="light"
                leftSection={<IconAdjustments size={14} />}
                onClick={() => setPlotDrawerOpen(true)}
              >
                {t('charts.plotConfig')}
              </Button>
            </Group>

            <Group justify="space-between" wrap="wrap" gap="sm">
              <Group gap="md" wrap="wrap">
                <Switch
                  size="xs"
                  label={`${t('charts.showOpenTrades')} (${openTrades.length})`}
                  checked={showOpenTrades}
                  onChange={(e) => setShowOpenTrades(e.currentTarget.checked)}
                />
                <Switch
                  size="xs"
                  label={`${t('charts.showClosedTrades')} (${closedTrades.length})`}
                  checked={showClosedTrades}
                  onChange={(e) => setShowClosedTrades(e.currentTarget.checked)}
                />
              </Group>

              <Group gap="xs" wrap="wrap">
                {enterLongCount !== undefined ? (
                  <Badge size="xs" color="green" variant="light">
                    {t('charts.signalsEnterLong')}: {enterLongCount}
                  </Badge>
                ) : null}
                {exitLongCount !== undefined ? (
                  <Badge size="xs" color="teal" variant="light">
                    {t('charts.signalsExitLong')}: {exitLongCount}
                  </Badge>
                ) : null}
                {enterShortCount !== undefined && enterShortCount > 0 ? (
                  <Badge size="xs" color="orange" variant="light">
                    {t('charts.signalsEnterShort')}: {enterShortCount}
                  </Badge>
                ) : null}
                {exitShortCount !== undefined && exitShortCount > 0 ? (
                  <Badge size="xs" color="red" variant="light">
                    {t('charts.signalsExitShort')}: {exitShortCount}
                  </Badge>
                ) : null}
                {annotationsCount > 0 ? (
                  <Badge size="xs" color="blue" variant="outline">
                    {t('charts.annotationsCount', { count: annotationsCount })}
                  </Badge>
                ) : null}
                {activeMeta?.last_analyzed ? (
                  <Text size="xs" c="dimmed" ff="monospace">
                    {t('charts.lastAnalyzed')}: {activeMeta.last_analyzed}
                  </Text>
                ) : null}
              </Group>
            </Group>
          </Stack>
        </Card>

        {errorMsg ? (
          <Alert color="red" variant="light" icon={<IconInfoCircle size={16} />}>
            <Text size="sm">{errorMsg}</Text>
          </Alert>
        ) : null}

        {showSkeleton ? (
          <Skeleton h={620} radius="md" />
        ) : (
          <CandleChart
            columns={activeColumns}
            data={activeData}
            plotConfig={plotConfig}
            trades={overlayTrades}
            annotations={
              activeMeta?.annotations ?? (mode === 'live' ? liveBuffer?.annotations : null) ?? null
            }
            pair={pair || undefined}
            timeframe={timeframe}
            height={620}
            onOpenPlotConfig={() => setPlotDrawerOpen(true)}
          />
        )}

        <PlotConfiguratorDrawer
          opened={plotDrawerOpen}
          onClose={() => setPlotDrawerOpen(false)}
          plotConfig={plotConfig}
          allColumns={activeAllColumns}
          onApply={setPlotConfig}
          onResetFromStrategy={
            activeBotId
              ? () => {
                  const activeStrategy =
                    mode === 'history' ? strategy || undefined : showConfig?.strategy || undefined;
                  if (isWebserver && !activeStrategy) {
                    return;
                  }
                  void loadStrategyPlotConfig(activeBotId, activeStrategy);
                }
              : undefined
          }
        />
      </Stack>
    </PageErrorBoundary>
  );
}
