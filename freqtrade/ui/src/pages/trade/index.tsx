import { useCallback, useEffect, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Card,
  Grid,
  Group,
  SegmentedControl,
  Select,
  Skeleton,
  Stack,
  Tabs,
  Text,
  Title,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconAdjustments,
  IconChartBar,
  IconInfoCircle,
  IconList,
  IconLock,
  IconPlayerPause,
  IconPlayerPlay,
  IconPlayerStop,
  IconPlus,
  IconRefresh,
  IconReload,
  IconTrendingUp,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useSearchParams } from 'react-router-dom';
import { CandleChart } from '@/components/charts/CandleChart';
import { PlotConfiguratorDrawer } from '@/components/charts/PlotConfiguratorDrawer';
import { ApprovalQueueCard } from '@/components/trading/ApprovalQueueCard';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { PairHistory, PlotConfig, TradeSchema } from '@/core/api/types';
import {
  BotCapabilityGuard,
  PageErrorBoundary,
} from '@/core/capability/BotCapabilityGuard';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { makeDfBufferKey } from '@/core/ws/dfPatcher';
import { useBotStore } from '@/store/botStore';
import { useUiStore, type TradeLayoutPreset } from '@/store/uiStore';
import { AnalyticsTab } from './AnalyticsTab';
import { ClosedTradesTab } from './ClosedTradesTab';
import { ForceEnterModal } from './ForceEnterModal';
import { ForceExitModal } from './ForceExitModal';
import { OpenTradesTab } from './OpenTradesTab';
import { PairlistsTab } from './PairlistsTab';
import { PairLocksTab } from './PairLocksTab';
import { TradeDetailDrawer } from './TradeDetailDrawer';

const EMPTY_PLOT_CONFIG: PlotConfig = { main_plot: {}, subplots: {} };
const COMMON_TIMEFRAMES = ['1m', '3m', '5m', '15m', '30m', '1h', '2h', '4h', '1d'];

export function TradePage() {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const [searchParams, setSearchParams] = useSearchParams();

  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (activeBotId ? s.runtimeByBot[activeBotId] : undefined));
  const bootstrapBot = useBotStore((s) => s.bootstrapBot);
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);
  const setCandleHistory = useBotStore((s) => s.setCandleHistory);

  const tradeLayout = useUiStore((s) => s.tradeLayout);
  const setTradeLayout = useUiStore((s) => s.setTradeLayout);

  const runMode = runtime?.runMode ?? 'unknown';
  const showConfig = runtime?.showConfig ?? null;
  const openTrades = runtime?.openTrades ?? [];
  const whitelist = runtime?.whitelist ?? [];

  const [activeTab, setActiveTab] = useState<string>('open');
  const [cmdBusy, setCmdBusy] = useState<string | null>(null);
  const [closedRefreshNonce, setClosedRefreshNonce] = useState(0);
  const stopHitstop = useHitstop({ durationMs: 400 });
  const forceExitAllHitstop = useHitstop({ durationMs: 400 });

  // Modals & Drawers
  const [forceEnterOpen, setForceEnterOpen] = useState(false);
  const [forceExitTrade, setForceExitTrade] = useState<TradeSchema | null>(null);
  const [drawerTradeId, setDrawerTradeId] = useState<number | null>(null);
  const [drawerInitialTrade, setDrawerInitialTrade] = useState<TradeSchema | null>(null);

  // Embedded Live CandleChart state
  const [selectedPair, setSelectedPair] = useState<string | null>(null);
  const [selectedTimeframe, setSelectedTimeframe] = useState<string>(
    showConfig?.timeframe ?? '5m',
  );
  const [plotConfig, setPlotConfig] = useState<PlotConfig>(EMPTY_PLOT_CONFIG);
  const [liveMeta, setLiveMeta] = useState<PairHistory | null>(null);
  const [plotDrawerOpen, setPlotDrawerOpen] = useState(false);
  const [chartLoading, setChartLoading] = useState(false);
  const showChartSkeleton = useDelayedBusy(chartLoading);

  // Sync ?tradeId= URL param into TradeDetailDrawer (without re-triggering on WS openTrades ticks)
  const queryTradeIdRaw = searchParams.get('tradeId');
  useEffect(() => {
    if (!queryTradeIdRaw) {
      return;
    }
    const parsed = Number(queryTradeIdRaw);
    if (Number.isInteger(parsed) && parsed > 0) {
      setDrawerTradeId(parsed);
      const currentOpen =
        (activeBotId ? useBotStore.getState().runtimeByBot[activeBotId]?.openTrades : undefined) ??
        [];
      const match = currentOpen.find((tr) => tr.trade_id === parsed) ?? null;
      setDrawerInitialTrade(match);
    }
  }, [activeBotId, queryTradeIdRaw]);

  const openTradeDrawer = useCallback(
    (trade: TradeSchema) => {
      setDrawerTradeId(trade.trade_id);
      setDrawerInitialTrade(trade);
      const next = new URLSearchParams(searchParams);
      next.set('tradeId', String(trade.trade_id));
      setSearchParams(next, { replace: true });
    },
    [searchParams, setSearchParams],
  );

  const closeTradeDrawer = useCallback(() => {
    setDrawerTradeId(null);
    setDrawerInitialTrade(null);
    if (searchParams.has('tradeId')) {
      const next = new URLSearchParams(searchParams);
      next.delete('tradeId');
      setSearchParams(next, { replace: true });
    }
  }, [searchParams, setSearchParams]);

  // Keep default pair & timeframe synchronized with bot config/trades/whitelist
  const pairOptions = useMemo(() => {
    const set = new Set<string>();
    for (const tr of openTrades) {
      set.add(tr.pair);
    }
    for (const p of whitelist) {
      set.add(p);
    }
    return Array.from(set);
  }, [openTrades, whitelist]);

  useEffect(() => {
    if (showConfig?.timeframe) {
      setSelectedTimeframe(showConfig.timeframe);
    }
  }, [activeBotId, showConfig?.timeframe]);

  useEffect(() => {
    if ((!selectedPair || !pairOptions.includes(selectedPair)) && pairOptions.length > 0) {
      setSelectedPair(pairOptions[0]);
    }
  }, [pairOptions, selectedPair]);

  const loadStrategyPlotConfig = useCallback(
    async (targetBotId: string, strat?: string | null, signal?: AbortSignal) => {
      try {
        const cfg = await freqtradeApi.plotConfig(targetBotId, strat ?? undefined, { signal });
        setPlotConfig({
          main_plot: cfg.main_plot ?? {},
          subplots: cfg.subplots ?? {},
        });
      } catch {
        // Strategy may not define plot_config — keep empty cleanly
      }
    },
    [],
  );

  // Fetch strategy plot_config once per bot / strategy
  useEffect(() => {
    setPlotConfig(EMPTY_PLOT_CONFIG);
    setLiveMeta(null);
    if (!activeBotId || (runMode !== 'live' && runMode !== 'dry_run')) {
      return;
    }
    const key = `trade:plotconfig:${activeBotId}`;
    const token = resourceCoordinator.begin(key, activeBotId);
    void loadStrategyPlotConfig(activeBotId, showConfig?.strategy, token.signal);
    return () => {
      resourceCoordinator.abort(key);
    };
  }, [activeBotId, loadStrategyPlotConfig, runMode, showConfig?.strategy]);

  // Fetch live pairCandles for embedded chart
  const loadEmbeddedCandles = useCallback(
    async (botId: string, pair: string, timeframe: string) => {
      const key = `trade:candles:${botId}`;
      const token = resourceCoordinator.begin(key, botId);
      setChartLoading(true);
      try {
        const res = await freqtradeApi.pairCandles(
          botId,
          { pair, timeframe, limit: 300 },
          { signal: token.signal },
        );
        if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          return;
        }
        setCandleHistory(botId, res);
        setLiveMeta(res);
      } catch {
        // Ignore abort / transient errors cleanly
      } finally {
        if (resourceCoordinator.isCurrent(token)) {
          setChartLoading(false);
        }
      }
    },
    [setCandleHistory],
  );

  useEffect(() => {
    if (
      !activeBotId ||
      !selectedPair ||
      !selectedTimeframe ||
      tradeLayout === 'table' ||
      (runMode !== 'live' && runMode !== 'dry_run')
    ) {
      return;
    }
    void loadEmbeddedCandles(activeBotId, selectedPair, selectedTimeframe);
    return () => {
      resourceCoordinator.abort(`trade:candles:${activeBotId}`);
    };
  }, [activeBotId, loadEmbeddedCandles, runMode, selectedPair, selectedTimeframe, tradeLayout]);

  const candleEntry = useMemo(() => {
    if (!activeBotId || !selectedPair || !selectedTimeframe) {
      return null;
    }
    const key = makeDfBufferKey(activeBotId, selectedPair, selectedTimeframe);
    return runtime?.candlesByKey[key] ?? null;
  }, [activeBotId, runtime?.candlesByKey, selectedPair, selectedTimeframe]);

  const runBotCommand = async (action: 'start' | 'pause' | 'reload_config') => {
    if (!activeBotId) {
      return;
    }
    setCmdBusy(action);
    try {
      if (action === 'start') {
        await freqtradeApi.start(activeBotId);
      } else if (action === 'pause') {
        await freqtradeApi.pause(activeBotId);
      } else {
        await freqtradeApi.reloadConfig(activeBotId);
      }
      notifications.show({
        color: 'green',
        title: t('trade.title'),
        message: t('trade.actionDispatched', { action }),
      });
      await bootstrapBot(activeBotId);
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('trade.actionFailed', { action }),
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setCmdBusy(null);
    }
  };

  const handleStopBot = () => {
    if (!activeBotId) {
      return;
    }
    stopHitstop.trigger(async () => {
      try {
        await freqtradeApi.stop(activeBotId);
        notifications.show({
          color: 'yellow',
          title: t('trade.stopBot'),
          message: t('trade.actionDispatched', { action: 'stop' }),
        });
        await bootstrapBot(activeBotId);
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'stop' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  const handleForceExitAll = () => {
    if (!activeBotId || openTrades.length === 0) {
      return;
    }
    forceExitAllHitstop.trigger(async () => {
      try {
        await freqtradeApi.forceExit(activeBotId, { tradeid: 'all' });
        notifications.show({
          color: 'orange',
          title: t('trade.forceExitAll'),
          message: t('trade.forceExitAllSuccess'),
        });
        await refreshLiveSnapshot(activeBotId);
        setClosedRefreshNonce((n) => n + 1);
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'forceExitAll' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  const timeframeOptions = useMemo(() => {
    const set = new Set<string>(COMMON_TIMEFRAMES);
    if (showConfig?.timeframe) {
      set.add(showConfig.timeframe);
    }
    return Array.from(set);
  }, [showConfig?.timeframe]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light" icon={<IconInfoCircle size={16} />}>
        <Text size="sm">{tCommon('app.noBotSelected')}</Text>
      </Alert>
    );
  }

  const tabsPanel = (
    <Card withBorder radius="md" p="md" miw={0}>
      <Tabs value={activeTab} onChange={(v) => setActiveTab(v ?? 'open')}>
        <Tabs.List mb="sm">
          <Tabs.Tab value="open" leftSection={<IconTrendingUp size={14} />}>
            {t('trade.tabOpenTrades')} ({openTrades.length})
          </Tabs.Tab>
          <Tabs.Tab value="closed" leftSection={<IconList size={14} />}>
            {t('trade.tabClosedTrades')}
          </Tabs.Tab>
          <Tabs.Tab value="locks" leftSection={<IconLock size={14} />}>
            {t('trade.tabLocks')} ({runtime?.locks.length ?? 0})
          </Tabs.Tab>
          <Tabs.Tab value="pairlists">{t('trade.tabPairlists')}</Tabs.Tab>
          <Tabs.Tab value="analytics" leftSection={<IconChartBar size={14} />}>
            {t('trade.tabAnalytics')}
          </Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="open">
          <OpenTradesTab
            botId={activeBotId}
            onInspectTrade={openTradeDrawer}
            onRequestForceExit={setForceExitTrade}
            onFocusPair={(pair) => {
              setSelectedPair(pair);
              if (tradeLayout === 'table') {
                setTradeLayout('split');
              }
            }}
          />
        </Tabs.Panel>

        <Tabs.Panel value="closed">
          <ClosedTradesTab
            botId={activeBotId}
            onInspectTrade={openTradeDrawer}
            refreshSignal={closedRefreshNonce}
          />
        </Tabs.Panel>

        <Tabs.Panel value="locks">
          <PairLocksTab botId={activeBotId} />
        </Tabs.Panel>

        <Tabs.Panel value="pairlists">
          <PairlistsTab
            botId={activeBotId}
            onFocusPair={(pair) => {
              setSelectedPair(pair);
              if (tradeLayout === 'table') {
                setTradeLayout('split');
              }
            }}
          />
        </Tabs.Panel>

        <Tabs.Panel value="analytics">
          <AnalyticsTab botId={activeBotId} />
        </Tabs.Panel>
      </Tabs>
    </Card>
  );

  const chartPanel = (
    <Stack gap="xs" miw={0}>
      <Card withBorder radius="md" p="sm">
        <Group justify="space-between" wrap="wrap" gap="xs">
          <Group gap="xs" wrap="wrap">
            <Select
              size="xs"
              w={170}
              placeholder={t('trade.selectPair')}
              data={pairOptions}
              value={selectedPair}
              onChange={setSelectedPair}
              searchable
            />
            <Select
              size="xs"
              w={95}
              placeholder={t('trade.selectTimeframe')}
              data={timeframeOptions}
              value={selectedTimeframe}
              onChange={(v) => {
                if (v) {
                  setSelectedTimeframe(v);
                }
              }}
            />
          </Group>
          <Group gap="xs">
            <Button
              size="xs"
              variant="subtle"
              leftSection={<IconRefresh size={14} />}
              loading={chartLoading}
              disabled={!selectedPair}
              onClick={() => {
                if (selectedPair) {
                  void loadEmbeddedCandles(activeBotId, selectedPair, selectedTimeframe);
                }
              }}
            >
              {tCommon('app.refresh')}
            </Button>
            <Button
              size="xs"
              variant="light"
              leftSection={<IconAdjustments size={14} />}
              onClick={() => setPlotDrawerOpen(true)}
            >
              {tCommon('chart.openPlotConfig')}
            </Button>
          </Group>
        </Group>
      </Card>

      {showChartSkeleton && !candleEntry ? (
        <Skeleton h={tradeLayout === 'chart' ? 560 : 460} radius="md" />
      ) : (
        <CandleChart
          columns={candleEntry?.columns ?? []}
          data={candleEntry?.data ?? []}
          plotConfig={plotConfig}
          trades={openTrades}
          annotations={liveMeta?.annotations ?? candleEntry?.annotations ?? null}
          pair={selectedPair ?? undefined}
          timeframe={selectedTimeframe}
          height={tradeLayout === 'chart' ? 560 : 460}
          onOpenPlotConfig={() => setPlotDrawerOpen(true)}
        />
      )}
    </Stack>
  );

  return (
    <PageErrorBoundary fallbackTitle={t('trade.title')}>
      <BotCapabilityGuard required="trading" runMode={runMode}>
        <Stack gap="md" miw={0}>
          {/* Top Bot Control Bar */}
          <Card withBorder radius="md" p="sm">
            <Group justify="space-between" wrap="wrap" gap="sm">
              <Group gap="xs" wrap="wrap">
                <Title order={4}>{t('trade.title')}</Title>
                <Badge
                  size="sm"
                  variant="light"
                  color={runtime?.botState === 'running' ? 'green' : 'yellow'}
                >
                  {t('trade.botState')}: {runtime?.botState ?? 'unknown'}
                </Badge>
                {showConfig?.strategy ? (
                  <Badge size="sm" variant="outline">
                    {showConfig.strategy}
                  </Badge>
                ) : null}
                <Badge size="sm" variant="light" color="blue">
                  {t('trade.openSlots')}: {openTrades.length} / {showConfig?.max_open_trades ?? '—'}
                </Badge>
              </Group>

              <Group gap="xs" wrap="wrap">
                <Button
                  size="xs"
                  color="green"
                  variant="light"
                  leftSection={<IconPlayerPlay size={14} />}
                  loading={cmdBusy === 'start'}
                  onClick={() => void runBotCommand('start')}
                >
                  {t('trade.startBot')}
                </Button>
                <Button
                  size="xs"
                  color="yellow"
                  variant="light"
                  leftSection={<IconPlayerPause size={14} />}
                  loading={cmdBusy === 'pause'}
                  onClick={() => void runBotCommand('pause')}
                >
                  {t('trade.pauseBot')}
                </Button>
                <Button
                  size="xs"
                  color={stopHitstop.isArmed ? 'orange' : 'red'}
                  variant={stopHitstop.isArmed ? 'filled' : 'light'}
                  leftSection={<IconPlayerStop size={14} />}
                  loading={stopHitstop.isExecuting}
                  onClick={handleStopBot}
                  data-testid="bot-stop-btn"
                >
                  {stopHitstop.isArmed ? t('trade.armedStopLabel') : t('trade.stopBot')}
                </Button>
                <Button
                  size="xs"
                  variant="default"
                  leftSection={<IconReload size={14} />}
                  loading={cmdBusy === 'reload_config'}
                  onClick={() => void runBotCommand('reload_config')}
                >
                  {t('trade.reloadConfig')}
                </Button>

                <Tooltip
                  label={t('trade.forceEnterDisabledHint')}
                  disabled={Boolean(showConfig?.force_entry_enable)}
                >
                  <Button
                    size="xs"
                    leftSection={<IconPlus size={14} />}
                    disabled={!showConfig?.force_entry_enable}
                    onClick={() => setForceEnterOpen(true)}
                  >
                    {t('trade.forceEnter')}
                  </Button>
                </Tooltip>

                {openTrades.length > 0 ? (
                  <Button
                    size="xs"
                    color={forceExitAllHitstop.isArmed ? 'orange' : 'red'}
                    variant={forceExitAllHitstop.isArmed ? 'filled' : 'light'}
                    loading={forceExitAllHitstop.isExecuting}
                    onClick={handleForceExitAll}
                  >
                    {forceExitAllHitstop.isArmed
                      ? t('trade.forceExitAllArmed')
                      : t('trade.forceExitAll')}
                  </Button>
                ) : null}

                <Button
                  size="xs"
                  variant="subtle"
                  leftSection={<IconRefresh size={14} />}
                  onClick={() => void refreshLiveSnapshot(activeBotId)}
                >
                  {tCommon('app.refresh')}
                </Button>

                <SegmentedControl
                  size="xs"
                  value={tradeLayout}
                  onChange={(v) => setTradeLayout(v as TradeLayoutPreset)}
                  data={[
                    { value: 'split', label: t('trade.layoutSplit') },
                    { value: 'table', label: t('trade.layoutTable') },
                    { value: 'chart', label: t('trade.layoutChart') },
                  ]}
                />
              </Group>
            </Group>
          </Card>

          <ApprovalQueueCard
            botId={activeBotId}
            onDecisionSettled={() => {
              void refreshLiveSnapshot(activeBotId);
            }}
          />

          {/* Layout views */}
          {tradeLayout === 'split' ? (
            <Grid gutter="md">
              <Grid.Col span={{ base: 12, xl: 7 }}>{tabsPanel}</Grid.Col>
              <Grid.Col span={{ base: 12, xl: 5 }}>{chartPanel}</Grid.Col>
            </Grid>
          ) : tradeLayout === 'table' ? (
            tabsPanel
          ) : (
            <Stack gap="md">
              {chartPanel}
              {openTrades.length > 0 ? (
                <Card withBorder radius="md" p="sm">
                  <Group gap="xs" wrap="wrap">
                    <Text size="xs" c="dimmed">
                      {t('trade.tabOpenTrades')}:
                    </Text>
                    {openTrades.map((tr) => (
                      <Badge
                        key={tr.trade_id}
                        variant={selectedPair === tr.pair ? 'filled' : 'light'}
                        color={tr.is_short ? 'orange' : 'teal'}
                        style={{ cursor: 'pointer' }}
                        onClick={() => setSelectedPair(tr.pair)}
                      >
                        #{tr.trade_id} {tr.pair}
                      </Badge>
                    ))}
                  </Group>
                </Card>
              ) : null}
            </Stack>
          )}
        </Stack>

        <ForceEnterModal
          opened={forceEnterOpen}
          onClose={() => setForceEnterOpen(false)}
          botId={activeBotId}
          whitelist={whitelist}
          showConfig={showConfig}
          defaultPair={selectedPair}
        />

        <ForceExitModal
          trade={forceExitTrade}
          botId={activeBotId}
          onClose={() => setForceExitTrade(null)}
        />

        <TradeDetailDrawer
          opened={drawerTradeId !== null}
          botId={activeBotId}
          tradeId={drawerTradeId}
          initialTrade={drawerInitialTrade}
          onClose={closeTradeDrawer}
          onRequestForceExit={(tr) => {
            closeTradeDrawer();
            setForceExitTrade(tr);
          }}
          onFocusPair={(p) => {
            setSelectedPair(p);
            if (tradeLayout === 'table') {
              setTradeLayout('split');
            }
          }}
          onTradeChanged={() => setClosedRefreshNonce((n) => n + 1)}
        />

        <PlotConfiguratorDrawer
          opened={plotDrawerOpen}
          onClose={() => setPlotDrawerOpen(false)}
          plotConfig={plotConfig}
          allColumns={liveMeta?.all_columns ?? candleEntry?.all_columns ?? candleEntry?.columns ?? []}
          onApply={setPlotConfig}
          onResetFromStrategy={
            activeBotId
              ? () => {
                  void loadStrategyPlotConfig(activeBotId, showConfig?.strategy);
                }
              : undefined
          }
        />
      </BotCapabilityGuard>
    </PageErrorBoundary>
  );
}
