import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  Accordion,
  Alert,
  Badge,
  Button,
  Divider,
  Drawer,
  Group,
  NumberInput,
  Pagination,
  Paper,
  Progress,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
} from '@mantine/core';
import { DateInput } from '@mantine/dates';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconPlayerPlay,
  IconPlayerStop,
  IconRefresh,
  IconSearch,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  BacktestRequest,
  BacktestResponse,
  StrategyDetailResponse,
  StrategyParameter,
  StrategyParameterInput,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import {
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { BacktestEquityAndDistCharts, MarketAndWalletCharts } from './BacktestCharts';
import {
  buildTimerangeFromDateStrings,
  formatDurationMinutes,
  isDateRangeValid,
  parseBacktestStrategyResult,
  type ParsedBacktestTrade,
  type ParsedStrategyResult,
} from './types';
import type { BacktestMarketChange, WalletHistoryResponse } from '@/core/api/types';

const COMMON_TIMEFRAMES = [
  '1m',
  '3m',
  '5m',
  '15m',
  '30m',
  '1h',
  '2h',
  '4h',
  '6h',
  '8h',
  '12h',
  '1d',
  '3d',
  '1w',
];

const TRADES_PAGE_SIZE = 25;

export interface BacktestRunnerTabProps {
  botId: string;
  canRunWebserver: boolean;
  strategies: string[];
  freqaiModels: string[];
  availablePairs: string[];
  defaultTimeframe?: string | null;
  defaultStakeAmount?: string | number | null;
  defaultMaxOpenTrades?: number | null;
  onBacktestCompleted?: () => void;
}

export function BacktestRunnerTab({
  botId,
  canRunWebserver,
  strategies,
  freqaiModels,
  availablePairs,
  defaultTimeframe,
  defaultStakeAmount,
  defaultMaxOpenTrades,
  onBacktestCompleted,
}: BacktestRunnerTabProps) {
  const { t } = useTranslation('backtest');
  const { t: tc } = useTranslation('common');

  // Tier 1 core inputs
  const [strategy, setStrategy] = useState<string | null>(strategies[0] ?? null);
  const [timeframe, setTimeframe] = useState<string | null>(defaultTimeframe ?? null);
  const [startDate, setStartDate] = useState<string | null>(null);
  const [endDate, setEndDate] = useState<string | null>(null);
  const [timerangeText, setTimerangeText] = useState('');
  const [stakeAmount, setStakeAmount] = useState<string>(
    defaultStakeAmount !== undefined && defaultStakeAmount !== null
      ? String(defaultStakeAmount)
      : '',
  );
  const [maxOpenTrades, setMaxOpenTrades] = useState<number | string>(
    defaultMaxOpenTrades ?? '',
  );
  const [dryRunWallet, setDryRunWallet] = useState<number | string>('');

  // Tier 2 overrides
  const [enableProtections, setEnableProtections] = useState(false);
  const [backtestCache, setBacktestCache] = useState<string>('day');
  const [detailTimeframe, setDetailTimeframe] = useState<string | null>(null);
  const [strategyDetail, setStrategyDetail] = useState<StrategyDetailResponse | null>(null);
  const [loadingDetail, setLoadingDetail] = useState(false);
  const [paramValues, setParamValues] = useState<Record<string, unknown>>({});

  // Tier 3 FreqAI
  const [freqaiModel, setFreqaiModel] = useState<string | null>(null);
  const [freqaiIdentifier, setFreqaiIdentifier] = useState('');

  // Execution & polling state
  const [btState, setBtState] = useState<BacktestResponse | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [pollError, setPollError] = useState<string | null>(null);
  const [marketChange, setMarketChange] = useState<BacktestMarketChange | null>(null);
  const [walletHistory, setWalletHistory] = useState<WalletHistoryResponse | null>(null);

  // Trades filter & pagination & detail drawer
  const [tradeFilter, setTradeFilter] = useState('');
  const [tradesPage, setTradesPage] = useState(1);
  const [selectedTrade, setSelectedTrade] = useState<ParsedBacktestTrade | null>(null);

  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollAbortRef = useRef<AbortController | null>(null);
  const wasRunningRef = useRef(false);
  const pollFailCountRef = useRef(0);
  const touchedTimeframeRef = useRef(false);
  const touchedStakeRef = useRef(false);
  const touchedMaxTradesRef = useRef(false);

  const showDetailSkeleton = useDelayedBusy(loadingDetail);

  // Sync default strategy once strategies load
  useEffect(() => {
    if (!strategy && strategies.length > 0) {
      setStrategy(strategies[0]);
    }
  }, [strategies, strategy]);

  // Sync async showConfig defaults while untouched
  useEffect(() => {
    if (!touchedTimeframeRef.current && !timeframe && defaultTimeframe) {
      setTimeframe(defaultTimeframe);
    }
  }, [defaultTimeframe, timeframe]);

  useEffect(() => {
    if (
      !touchedStakeRef.current &&
      stakeAmount === '' &&
      defaultStakeAmount !== undefined &&
      defaultStakeAmount !== null
    ) {
      setStakeAmount(String(defaultStakeAmount));
    }
  }, [defaultStakeAmount, stakeAmount]);

  useEffect(() => {
    if (
      !touchedMaxTradesRef.current &&
      maxOpenTrades === '' &&
      defaultMaxOpenTrades !== undefined &&
      defaultMaxOpenTrades !== null
    ) {
      setMaxOpenTrades(defaultMaxOpenTrades);
    }
  }, [defaultMaxOpenTrades, maxOpenTrades]);

  // Sync date picker string | null changes directly into timerange text
  const handleStartDateChange = (val: string | null) => {
    setStartDate(val);
    setTimerangeText(buildTimerangeFromDateStrings(val, endDate));
  };

  const handleEndDateChange = (val: string | null) => {
    setEndDate(val);
    setTimerangeText(buildTimerangeFromDateStrings(startDate, val));
  };

  // Load strategy detail & initialize hyperopt parameter overrides
  useEffect(() => {
    if (!canRunWebserver || !strategy) {
      setStrategyDetail(null);
      setParamValues({});
      return;
    }

    let active = true;
    setLoadingDetail(true);
    const token = resourceCoordinator.begin(`bt:strategyDetail:${botId}`, botId);
    freqtradeApi
      .strategyDetail(botId, strategy, { signal: token.signal })
      .then((detail) => {
        if (!active || !resourceCoordinator.isCurrent(token)) {
          return;
        }
        setStrategyDetail(detail);
        const initial: Record<string, unknown> = {};
        for (const p of detail.params ?? []) {
          initial[`${p.space}:${p.name}`] = p.value;
        }
        setParamValues(initial);
        if (!timeframe && detail.timeframe) {
          setTimeframe(detail.timeframe);
        }
      })
      .catch(() => {
        if (active && resourceCoordinator.isCurrent(token)) {
          setStrategyDetail(null);
        }
      })
      .finally(() => {
        if (active && resourceCoordinator.isCurrent(token)) {
          setLoadingDetail(false);
        }
      });

    return () => {
      active = false;
      resourceCoordinator.abort(`bt:strategyDetail:${botId}`);
    };
  }, [botId, canRunWebserver, strategy]);

  const stopPolling = useCallback(() => {
    if (pollTimerRef.current !== null) {
      clearTimeout(pollTimerRef.current);
      pollTimerRef.current = null;
    }
    if (pollAbortRef.current) {
      pollAbortRef.current.abort();
      pollAbortRef.current = null;
    }
  }, []);

  const pollStatus = useCallback(async () => {
    if (!canRunWebserver) {
      return;
    }
    stopPolling();
    const controller = new AbortController();
    pollAbortRef.current = controller;

    try {
      const res = await freqtradeApi.getBacktest(botId, { signal: controller.signal });
      if (controller.signal.aborted) {
        return;
      }
      pollFailCountRef.current = 0;
      setBtState(res);
      setPollError(null);

      if (res.running || res.status === 'stopping') {
        wasRunningRef.current = true;
        pollTimerRef.current = setTimeout(() => {
          void pollStatus();
        }, 1200);
      } else if (wasRunningRef.current) {
        wasRunningRef.current = false;
        onBacktestCompleted?.();
      }
    } catch (err) {
      if (controller.signal.aborted) {
        return;
      }
      const msg = err instanceof Error ? err.message : String(err);
      setPollError(msg);
      if (wasRunningRef.current && pollFailCountRef.current < 3) {
        pollFailCountRef.current += 1;
        pollTimerRef.current = setTimeout(() => {
          void pollStatus();
        }, 1500);
      } else {
        wasRunningRef.current = false;
        setBtState((prev) =>
          prev && (prev.running || prev.status === 'stopping')
            ? { ...prev, running: false, status: 'error', status_msg: msg }
            : prev,
        );
      }
    }
  }, [botId, canRunWebserver, onBacktestCompleted, stopPolling]);

  // Initial status fetch + bounded cleanup on unmount / bot change
  useEffect(() => {
    if (!canRunWebserver) {
      stopPolling();
      return;
    }
    void pollStatus();
    return () => {
      stopPolling();
    };
  }, [botId, canRunWebserver, pollStatus, stopPolling]);

  const parsedResult = useMemo<ParsedStrategyResult | null>(
    () => parseBacktestStrategyResult(btState?.backtest_result, strategy ?? undefined),
    [btState?.backtest_result, strategy],
  );

  // Load market change + wallet history if the finished backtest was archived with a filename
  useEffect(() => {
    if (!canRunWebserver || !parsedResult?.filename) {
      setMarketChange(null);
      setWalletHistory(null);
      return;
    }
    const token = resourceCoordinator.begin(`bt:runnerCharts:${botId}`, botId);
    const fn = parsedResult.filename;
    const stratName = parsedResult.strategyName;

    Promise.allSettled([
      freqtradeApi.backtestMarketChange(botId, fn, { signal: token.signal }),
      freqtradeApi.backtestWallet(botId, fn, stratName, { signal: token.signal }),
    ]).then(([mcRes, wRes]) => {
      if (!resourceCoordinator.isCurrent(token)) {
        return;
      }
      setMarketChange(mcRes.status === 'fulfilled' ? mcRes.value : null);
      setWalletHistory(wRes.status === 'fulfilled' ? wRes.value : null);
    });

    return () => {
      resourceCoordinator.abort(`bt:runnerCharts:${botId}`);
    };
  }, [botId, canRunWebserver, parsedResult?.filename, parsedResult?.strategyName]);

  const buildStrategyParamsPayload = (): StrategyParameterInput[] | null => {
    if (!strategyDetail?.params || strategyDetail.params.length === 0) {
      return null;
    }
    const overrides: StrategyParameterInput[] = [];
    for (const p of strategyDetail.params) {
      if (!p.load) {
        continue;
      }
      const key = `${p.space}:${p.name}`;
      const val = paramValues[key];
      if (val === undefined || val === '' || val === p.value) {
        continue;
      }
      if (
        p.param_type === 'IntParameter' ||
        p.param_type === 'RealParameter' ||
        p.param_type === 'DecimalParameter'
      ) {
        const num = Number(val);
        if (Number.isFinite(num) && num !== p.value) {
          overrides.push({
            name: p.name,
            space: p.space,
            param_type: p.param_type,
            value: p.param_type === 'IntParameter' ? Math.trunc(num) : num,
          });
        }
      } else if (p.param_type === 'BooleanParameter') {
        overrides.push({
          name: p.name,
          space: p.space,
          param_type: 'BooleanParameter',
          value: Boolean(val),
        });
      } else if (p.param_type === 'CategoricalParameter') {
        overrides.push({
          name: p.name,
          space: p.space,
          param_type: 'CategoricalParameter',
          value: val,
        });
      }
    }
    return overrides.length > 0 ? overrides : null;
  };

  const handleStart = async () => {
    if (!canRunWebserver || !strategy) {
      return;
    }
    if (!isDateRangeValid(startDate, endDate)) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: t('common.invalidDateRange'),
      });
      return;
    }
    setSubmitting(true);
    setPollError(null);
    pollFailCountRef.current = 0;
    try {
      const stakeTrimmed = stakeAmount.trim();
      const stakeParsed =
        stakeTrimmed === ''
          ? null
          : stakeTrimmed.toLowerCase() === 'unlimited'
            ? 'unlimited'
            : Number.isFinite(Number(stakeTrimmed))
              ? Number(stakeTrimmed)
              : stakeTrimmed;

      const payload: BacktestRequest = {
        strategy,
        timeframe: timeframe || null,
        timeframe_detail: detailTimeframe || null,
        timerange: timerangeText.trim() || null,
        max_open_trades:
          typeof maxOpenTrades === 'number' && Number.isFinite(maxOpenTrades)
            ? maxOpenTrades
            : null,
        stake_amount: stakeParsed,
        enable_protections: enableProtections,
        dry_run_wallet:
          typeof dryRunWallet === 'number' && Number.isFinite(dryRunWallet)
            ? dryRunWallet
            : null,
        backtest_cache: backtestCache || 'none',
        freqaimodel: freqaiModel || null,
        freqai: freqaiIdentifier.trim() ? { identifier: freqaiIdentifier.trim() } : null,
        strategy_params: buildStrategyParamsPayload(),
      };

      const res = await freqtradeApi.startBacktest(botId, payload);
      setBtState(res);
      wasRunningRef.current = true;
      notifications.show({
        color: 'blue',
        title: t('runner.backtestStarted'),
        message: strategy,
      });
      pollTimerRef.current = setTimeout(() => {
        void pollStatus();
      }, 900);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setPollError(msg);
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: msg,
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleAbort = async () => {
    if (!canRunWebserver) {
      return;
    }
    stopPolling();
    try {
      const res = await freqtradeApi.abortBacktest(botId);
      setBtState(res);
      wasRunningRef.current = res.status === 'stopping' || res.running;
      notifications.show({
        color: 'yellow',
        title: t('runner.abortBacktest'),
        message: t('runner.backtestAborted'),
      });
      if (res.status === 'stopping' || res.running) {
        pollTimerRef.current = setTimeout(() => {
          void pollStatus();
        }, 800);
      }
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const handleReset = async () => {
    if (!canRunWebserver) {
      return;
    }
    stopPolling();
    try {
      const res = await freqtradeApi.resetBacktest(botId);
      setBtState(res);
      setMarketChange(null);
      setWalletHistory(null);
      wasRunningRef.current = false;
      notifications.show({
        color: 'gray',
        title: t('runner.resetBacktest'),
        message: t('runner.backtestReset'),
      });
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const resetParamOverrides = () => {
    const initial: Record<string, unknown> = {};
    for (const p of strategyDetail?.params ?? []) {
      initial[`${p.space}:${p.name}`] = p.value;
    }
    setParamValues(initial);
  };

  const renderParamInput = (p: StrategyParameter) => {
    const key = `${p.space}:${p.name}`;
    const current = paramValues[key] !== undefined ? paramValues[key] : p.value;
    const paramDisabled = !p.load || !canRunWebserver || isRunning;

    if (p.param_type === 'BooleanParameter') {
      return (
        <Paper key={key} withBorder p="xs" radius="sm">
          <Group justify="space-between" wrap="nowrap">
            <Stack gap={2}>
              <Text size="xs" fw={600}>
                {p.name}
              </Text>
              <Group gap={4}>
                <Badge
                  size="xs"
                  variant="light"
                  color="gray"
                  style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                >
                  {p.space}
                </Badge>
                {!p.load ? (
                  <Badge
                    size="xs"
                    variant="outline"
                    color="yellow"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {t('runner.paramReadOnly')}
                  </Badge>
                ) : null}
              </Group>
            </Stack>
            <Switch
              checked={Boolean(current)}
              disabled={paramDisabled}
              onChange={(e) => {
                const checked = e.currentTarget.checked;
                setParamValues((prev) => ({ ...prev, [key]: checked }));
              }}
            />
          </Group>
        </Paper>
      );
    }

    if (p.param_type === 'CategoricalParameter') {
      const opts = (p.opt_range ?? []).map((opt) => ({
        value: JSON.stringify(opt),
        label: String(opt),
      }));
      return (
        <Select
          key={key}
          size="xs"
          label={`${p.name} (${p.space})`}
          description={!p.load ? t('runner.paramReadOnly') : undefined}
          data={opts}
          value={current !== undefined ? JSON.stringify(current) : null}
          disabled={paramDisabled}
          onChange={(v) => {
            if (v === null) {
              return;
            }
            try {
              setParamValues((prev) => ({ ...prev, [key]: JSON.parse(v) }));
            } catch {
              setParamValues((prev) => ({ ...prev, [key]: v }));
            }
          }}
        />
      );
    }

    const decimals =
      p.param_type === 'IntParameter'
        ? 0
        : p.param_type === 'DecimalParameter'
          ? p.decimals
          : 4;
    const step =
      p.param_type === 'IntParameter'
        ? 1
        : p.param_type === 'DecimalParameter'
          ? Math.pow(10, -p.decimals)
          : 0.01;

    return (
      <NumberInput
        key={key}
        size="xs"
        label={`${p.name} (${p.space})`}
        description={
          !p.load
            ? t('runner.paramReadOnly')
            : t('runner.paramRange', { low: p.low, high: p.high })
        }
        value={typeof current === 'number' || typeof current === 'string' ? current : ''}
        min={p.low}
        max={p.high}
        step={step}
        decimalScale={decimals}
        disabled={paramDisabled}
        onChange={(val) =>
          setParamValues((prev) => ({
            ...prev,
            [key]: val,
          }))
        }
      />
    );
  };

  // Filtered & paginated trades
  const filteredTrades = useMemo(() => {
    if (!parsedResult) {
      return [];
    }
    const q = tradeFilter.trim().toLowerCase();
    if (!q) {
      return parsedResult.trades;
    }
    return parsedResult.trades.filter(
      (tr) =>
        tr.pair.toLowerCase().includes(q) ||
        (tr.enter_tag ?? '').toLowerCase().includes(q) ||
        tr.exit_reason.toLowerCase().includes(q),
    );
  }, [parsedResult, tradeFilter]);

  const totalTradePages = Math.max(1, Math.ceil(filteredTrades.length / TRADES_PAGE_SIZE));
  const pagedTrades = useMemo(() => {
    const start = (tradesPage - 1) * TRADES_PAGE_SIZE;
    return filteredTrades.slice(start, start + TRADES_PAGE_SIZE);
  }, [filteredTrades, tradesPage]);

  useEffect(() => {
    setTradesPage(1);
  }, [tradeFilter, parsedResult?.strategyName, parsedResult?.totalTrades]);

  const isStopping = btState?.status === 'stopping';
  const isRunning = Boolean(btState?.running) || isStopping;
  const dateRangeInvalid = !isDateRangeValid(startDate, endDate);
  const hasTrades = (parsedResult?.totalTrades ?? 0) > 0;
  const winRateRatio = parsedResult
    ? safeRatio(parsedResult.wins, parsedResult.totalTrades)
    : null;

  const rawJsonText = useMemo(() => {
    if (!btState?.backtest_result) {
      return '';
    }
    try {
      return JSON.stringify(btState.backtest_result, null, 2);
    } catch {
      return '';
    }
  }, [btState?.backtest_result]);

  return (
    <Stack gap="md">
      {/* Tier 1: Core Backtest Configuration */}
      <Paper withBorder p="md" radius="md">
        <Stack gap="md">
          <Group justify="space-between" wrap="wrap">
            <Group gap="xs">
              <Text fw={600} size="sm">
                {t('runner.tier1Title')}
              </Text>
              <Badge
                size="sm"
                variant="light"
                color="gray"
                style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
              >
                {t('page.availablePairsBadge', { count: availablePairs.length })}
              </Badge>
            </Group>
            <Group gap="xs">
              <Button
                size="sm"
                leftSection={<IconPlayerPlay size={15} />}
                onClick={handleStart}
                loading={submitting}
                disabled={!canRunWebserver || !strategy || isRunning || dateRangeInvalid}
              >
                {t('runner.startBacktest')}
              </Button>
              {isRunning ? (
                <Button
                  size="sm"
                  color="red"
                  variant="light"
                  leftSection={<IconPlayerStop size={15} />}
                  onClick={handleAbort}
                  disabled={isStopping}
                >
                  {t('runner.abortBacktest')}
                </Button>
              ) : (
                <Button
                  size="sm"
                  variant="default"
                  leftSection={<IconRefresh size={15} />}
                  onClick={handleReset}
                  disabled={!canRunWebserver}
                >
                  {t('runner.resetBacktest')}
                </Button>
              )}
            </Group>
          </Group>

          <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm">
            <Select
              label={t('common.strategy')}
              placeholder={t('common.strategyPlaceholder')}
              data={strategies}
              value={strategy}
              onChange={setStrategy}
              searchable
              disabled={!canRunWebserver || isRunning}
            />

            <Select
              label={t('common.timeframe')}
              placeholder={t('common.timeframePlaceholder')}
              data={COMMON_TIMEFRAMES}
              value={timeframe}
              onChange={(v) => {
                touchedTimeframeRef.current = true;
                setTimeframe(v);
              }}
              searchable
              clearable
              disabled={!canRunWebserver || isRunning}
            />

            <TextInput
              label={t('common.timerange')}
              placeholder={t('common.timerangePlaceholder')}
              value={timerangeText}
              onChange={(e) => setTimerangeText(e.currentTarget.value)}
              disabled={!canRunWebserver || isRunning}
            />

            <DateInput
              label={t('common.startDate')}
              placeholder={t('common.datePlaceholder')}
              valueFormat="YYYY-MM-DD"
              value={startDate}
              onChange={handleStartDateChange}
              clearable
              disabled={!canRunWebserver || isRunning}
            />

            <DateInput
              label={t('common.endDate')}
              placeholder={t('common.datePlaceholder')}
              valueFormat="YYYY-MM-DD"
              value={endDate}
              onChange={handleEndDateChange}
              error={dateRangeInvalid ? t('common.invalidDateRange') : undefined}
              clearable
              disabled={!canRunWebserver || isRunning}
            />

            <TextInput
              label={t('runner.stakeAmount')}
              placeholder={t('runner.stakeAmountPlaceholder')}
              value={stakeAmount}
              onChange={(e) => {
                touchedStakeRef.current = true;
                setStakeAmount(e.currentTarget.value);
              }}
              disabled={!canRunWebserver || isRunning}
            />

            <NumberInput
              label={t('runner.maxOpenTrades')}
              value={maxOpenTrades}
              onChange={(v) => {
                touchedMaxTradesRef.current = true;
                setMaxOpenTrades(v);
              }}
              min={-1}
              allowDecimal={false}
              disabled={!canRunWebserver || isRunning}
            />

            <NumberInput
              label={t('runner.dryRunWallet')}
              value={dryRunWallet}
              onChange={setDryRunWallet}
              min={0}
              decimalScale={4}
              disabled={!canRunWebserver || isRunning}
            />
          </SimpleGrid>

          {/* Tier 2 & Tier 3 Progressive Disclosure Accordions */}
          <Accordion variant="separated" multiple>
            <Accordion.Item value="tier2">
              <Accordion.Control>
                <Group justify="space-between" pr="sm">
                  <Text size="sm" fw={500}>
                    {t('runner.tier2Title')}
                  </Text>
                  <Badge
                    size="xs"
                    variant="light"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {strategyDetail?.params?.length ?? 0} params
                  </Badge>
                </Group>
              </Accordion.Control>
              <Accordion.Panel>
                <Stack gap="md">
                  <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
                    <Select
                      label={t('runner.backtestCache')}
                      data={[
                        { value: 'none', label: t('runner.cacheNone') },
                        { value: 'day', label: t('runner.cacheDay') },
                        { value: 'week', label: t('runner.cacheWeek') },
                        { value: 'month', label: t('runner.cacheMonth') },
                      ]}
                      value={backtestCache}
                      onChange={(v) => setBacktestCache(v ?? 'day')}
                      disabled={!canRunWebserver || isRunning}
                    />

                    <Select
                      label={t('runner.detailTimeframe')}
                      placeholder={t('runner.detailTimeframePlaceholder')}
                      data={COMMON_TIMEFRAMES}
                      value={detailTimeframe}
                      onChange={setDetailTimeframe}
                      searchable
                      clearable
                      disabled={!canRunWebserver || isRunning}
                    />

                    <Switch
                      mt="lg"
                      label={t('runner.enableProtections')}
                      description={t('runner.enableProtectionsDesc')}
                      checked={enableProtections}
                      onChange={(e) => setEnableProtections(e.currentTarget.checked)}
                      disabled={!canRunWebserver || isRunning}
                    />
                  </SimpleGrid>

                  <Divider label={t('runner.strategyParamsTitle')} labelPosition="left" />

                  {showDetailSkeleton ? (
                    <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="xs">
                      <Skeleton height={48} radius="sm" />
                      <Skeleton height={48} radius="sm" />
                      <Skeleton height={48} radius="sm" />
                    </SimpleGrid>
                  ) : strategyDetail && strategyDetail.params.length > 0 ? (
                    <Stack gap="xs">
                      <Group justify="flex-end">
                        <Button size="xs" variant="subtle" onClick={resetParamOverrides}>
                          {t('runner.resetParamOverrides')}
                        </Button>
                      </Group>
                      <SimpleGrid cols={{ base: 1, sm: 2, lg: 3 }} spacing="sm">
                        {strategyDetail.params.map((p) => renderParamInput(p))}
                      </SimpleGrid>
                    </Stack>
                  ) : (
                    <Text size="xs" c="dimmed">
                      {t('runner.strategyParamsEmpty')}
                    </Text>
                  )}

                  <Divider label={t('runner.strategySourceTitle')} labelPosition="left" />

                  {showDetailSkeleton ? (
                    <Skeleton height={160} radius="sm" />
                  ) : strategyDetail?.code ? (
                    <CodeHighlight
                      code={strategyDetail.code}
                      language="python"
                      withBorder
                      radius="sm"
                      withCopyButton
                      withExpandButton
                      maxCollapsedHeight={240}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                      expandCodeLabel={t('common.expand')}
                      collapseCodeLabel={t('common.collapse')}
                    />
                  ) : (
                    <Text size="xs" c="dimmed">
                      {t('runner.strategySourceEmpty')}
                    </Text>
                  )}
                </Stack>
              </Accordion.Panel>
            </Accordion.Item>

            <Accordion.Item value="tier3">
              <Accordion.Control>
                <Text size="sm" fw={500}>
                  {t('runner.tier3Title')}
                </Text>
              </Accordion.Control>
              <Accordion.Panel>
                <Stack gap="md">
                  <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
                    <Select
                      label={t('runner.freqaiModel')}
                      placeholder={t('runner.freqaiModelPlaceholder')}
                      data={freqaiModels}
                      value={freqaiModel}
                      onChange={setFreqaiModel}
                      searchable
                      clearable
                      disabled={!canRunWebserver || isRunning}
                    />
                    <TextInput
                      label={t('runner.freqaiIdentifier')}
                      placeholder={t('runner.freqaiIdentifierPlaceholder')}
                      value={freqaiIdentifier}
                      onChange={(e) => setFreqaiIdentifier(e.currentTarget.value)}
                      disabled={!canRunWebserver || isRunning}
                    />
                  </SimpleGrid>

                  <Divider label={t('runner.rawJsonTitle')} labelPosition="left" />

                  {rawJsonText ? (
                    <CodeHighlight
                      code={rawJsonText}
                      language="json"
                      withBorder
                      radius="sm"
                      withCopyButton
                      withExpandButton
                      maxCollapsedHeight={220}
                      copyLabel={t('common.copy')}
                      copiedLabel={t('common.copied')}
                      expandCodeLabel={t('common.expand')}
                      collapseCodeLabel={t('common.collapse')}
                    />
                  ) : (
                    <Text size="xs" c="dimmed">
                      {t('runner.rawJsonEmpty')}
                    </Text>
                  )}
                </Stack>
              </Accordion.Panel>
            </Accordion.Item>
          </Accordion>
        </Stack>
      </Paper>

      {/* Live Execution Progress / Error Banner */}
      {pollError ? (
        <Alert color="red" variant="light" title={t('common.errorTitle')} icon={<IconAlertTriangle size={16} />}>
          <Text size="sm">{pollError}</Text>
        </Alert>
      ) : null}

      {btState && (btState.running || isStopping || btState.status === 'error') ? (
        <Paper withBorder p="md" radius="md">
          <Stack gap="xs">
            <Group justify="space-between" wrap="wrap">
              <Group gap="xs">
                <Text fw={600} size="sm">
                  {t('runner.progressTitle')}
                </Text>
                <Badge
                  color={btState.running ? 'blue' : isStopping ? 'yellow' : 'red'}
                  variant="light"
                  style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                >
                  {btState.status}
                </Badge>
                {btState.step ? (
                  <Badge
                    variant="outline"
                    color="gray"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {t('runner.stepLabel')}: {btState.step}
                  </Badge>
                ) : null}
              </Group>
              {typeof btState.trade_count === 'number' ? (
                <Text size="xs" c="dimmed">
                  {t('runner.tradesFound', { count: btState.trade_count })}
                </Text>
              ) : null}
            </Group>
            {btState.running ? (
              <Progress
                value={Math.max(2, Math.min(100, Math.round((btState.progress ?? 0) * 100)))}
                animated
                striped
                size="lg"
              />
            ) : null}
            <Text size="xs" c={btState.status === 'error' ? 'red' : 'dimmed'}>
              {btState.status_msg}
            </Text>
          </Stack>
        </Paper>
      ) : null}

      {/* Backtest Results */}
      {parsedResult ? (
        <Stack gap="md">
          {!hasTrades ? (
            <Alert color="yellow" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text size="sm">{t('runner.zeroTradesWarning')}</Text>
            </Alert>
          ) : null}

          {/* KPI Summary Grid (Zero-trade vacuously-true safe) */}
          <SimpleGrid cols={{ base: 2, sm: 3, lg: 6 }} spacing="sm">
            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiTotalProfit')}
              </Text>
              <Text
                fw={700}
                size="lg"
                c={
                  !hasTrades
                    ? undefined
                    : parsedResult.profitTotalAbs >= 0
                      ? 'teal'
                      : 'red'
                }
              >
                {formatNullableNumber(
                  parsedResult.profitTotalAbs,
                  parsedResult.stakeCurrencyDecimals,
                  parsedResult.stakeCurrency ? ` ${parsedResult.stakeCurrency}` : '',
                )}
              </Text>
              <Text size="xs" c="dimmed">
                {t('runner.kpiTotalProfitPct')}:{' '}
                {formatNullablePercent(parsedResult.profitTotal, { isRatio: true })}
              </Text>
            </Paper>

            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiTotalTrades')}
              </Text>
              <Text fw={700} size="lg">
                {parsedResult.totalTrades}
              </Text>
              <Text size="xs" c="dimmed">
                {t('runner.kpiLongShort')}: {parsedResult.tradeCountLong} / {parsedResult.tradeCountShort}
              </Text>
            </Paper>

            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiWinRate')}
              </Text>
              <Text fw={700} size="lg">
                {formatNullablePercent(winRateRatio, { isRatio: true })}
              </Text>
              <Text size="xs" c="dimmed">
                {t('runner.kpiWinsDrawsLosses')}: {parsedResult.wins} / {parsedResult.draws} / {parsedResult.losses}
              </Text>
            </Paper>

            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiProfitFactor')}
              </Text>
              <Text fw={700} size="lg">
                {hasTrades ? formatNullableNumber(parsedResult.profitFactor, 2) : '—'}
              </Text>
              <Text size="xs" c="dimmed">
                {t('runner.kpiExpectancy')}:{' '}
                {hasTrades ? formatNullableNumber(parsedResult.expectancy, 3) : '—'}
              </Text>
            </Paper>

            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiMaxDrawdown')}
              </Text>
              <Text fw={700} size="lg" c={hasTrades ? 'red' : undefined}>
                {hasTrades
                  ? formatNullablePercent(parsedResult.maxDrawdownAccount, { isRatio: true })
                  : '—'}
              </Text>
              <Text size="xs" c="dimmed">
                {hasTrades
                  ? formatNullableNumber(
                      parsedResult.maxDrawdownAbs,
                      parsedResult.stakeCurrencyDecimals,
                      parsedResult.stakeCurrency ? ` ${parsedResult.stakeCurrency}` : '',
                    )
                  : '—'}
              </Text>
            </Paper>

            <Paper withBorder p="sm" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiSharpe')}
              </Text>
              <Text fw={700} size="lg">
                {hasTrades
                  ? `${formatNullableNumber(parsedResult.sharpe, 2)} / ${formatNullableNumber(parsedResult.sortino, 2)}`
                  : '—'}
              </Text>
              <Text size="xs" c="dimmed">
                {t('runner.kpiCagr')}:{' '}
                {hasTrades ? formatNullablePercent(parsedResult.cagr, { isRatio: true }) : '—'}
              </Text>
            </Paper>
          </SimpleGrid>

          <SimpleGrid cols={{ base: 2, sm: 4 }} spacing="sm">
            <Paper withBorder p="xs" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiFinalBalance')}
              </Text>
              <Text fw={600} size="sm">
                {formatNullableNumber(
                  parsedResult.finalBalance,
                  parsedResult.stakeCurrencyDecimals,
                  parsedResult.stakeCurrency ? ` ${parsedResult.stakeCurrency}` : '',
                )}
              </Text>
            </Paper>
            <Paper withBorder p="xs" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiMarketChange')}
              </Text>
              <Text fw={600} size="sm">
                {formatNullablePercent(parsedResult.marketChange, { isRatio: true })}
              </Text>
            </Paper>
            <Paper withBorder p="xs" radius="md">
              <Text size="xs" c="dimmed">
                {t('runner.kpiAvgDuration')}
              </Text>
              <Text fw={600} size="sm">
                {hasTrades ? parsedResult.holdingAvg : '—'}
              </Text>
            </Paper>
            <Paper withBorder p="xs" radius="md">
              <Text size="xs" c="dimmed">
                {t('common.strategy')} / {t('common.timeframe')}
              </Text>
              <Text fw={600} size="sm">
                {parsedResult.strategyName} · {parsedResult.timeframe || '—'}
              </Text>
            </Paper>
          </SimpleGrid>

          {/* Charts */}
          <BacktestEquityAndDistCharts
            dailyProfit={parsedResult.dailyProfit}
            trades={parsedResult.trades}
            stakeCurrency={parsedResult.stakeCurrency}
          />

          {marketChange || walletHistory ? (
            <MarketAndWalletCharts
              marketChange={marketChange}
              walletHistory={walletHistory}
            />
          ) : null}

          {/* Exit Reasons Table */}
          <Paper withBorder p="md" radius="md">
            <Stack gap="xs">
              <Text fw={600} size="sm">
                {t('runner.sectionExitReasons')}
              </Text>
              <Table.ScrollContainer minWidth={640}>
                <Table striped highlightOnHover withTableBorder>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colExitReason')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colTrades')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colWdl')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colWinRate')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colAvgProfit')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colTotProfitAbs')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colAvgDuration')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {parsedResult.exitReasonSummary.length === 0 ? (
                      <Table.Tr>
                        <Table.Td colSpan={7}>
                          <Text size="xs" c="dimmed" ta="center">
                            {tc('app.noData')}
                          </Text>
                        </Table.Td>
                      </Table.Tr>
                    ) : (
                      parsedResult.exitReasonSummary.map((row) => (
                        <Table.Tr key={row.key}>
                          <Table.Td fw={500}>{row.key}</Table.Td>
                          <Table.Td>{row.trades}</Table.Td>
                          <Table.Td>{`${row.wins} / ${row.draws} / ${row.losses}`}</Table.Td>
                          <Table.Td>
                            {formatNullablePercent(safeRatio(row.wins, row.trades), {
                              isRatio: true,
                            })}
                          </Table.Td>
                          <Table.Td>
                            {row.trades > 0 ? formatNullablePercent(row.profit_mean_pct) : '—'}
                          </Table.Td>
                          <Table.Td>
                            {formatNullableNumber(
                              row.profit_total_abs,
                              parsedResult.stakeCurrencyDecimals,
                            )}
                          </Table.Td>
                          <Table.Td>{row.duration_avg}</Table.Td>
                        </Table.Tr>
                      ))
                    )}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>
            </Stack>
          </Paper>

          {/* Per-Pair Breakdown */}
          {parsedResult.resultsPerPair.length > 0 ? (
            <Paper withBorder p="md" radius="md">
              <Stack gap="xs">
                <Text fw={600} size="sm">
                  {t('runner.sectionPairMetrics')}
                </Text>
                <Table.ScrollContainer minWidth={640}>
                  <Table striped highlightOnHover withTableBorder>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colPair')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colTrades')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colWinRate')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colAvgProfit')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colTotProfitAbs')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colTotProfitPct')}</Table.Th>
                        <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colAvgDuration')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {parsedResult.resultsPerPair.map((row) => (
                        <Table.Tr key={row.key}>
                          <Table.Td fw={row.key === 'TOTAL' ? 700 : 500}>{row.key}</Table.Td>
                          <Table.Td>{row.trades}</Table.Td>
                          <Table.Td>
                            {formatNullablePercent(safeRatio(row.wins, row.trades), {
                              isRatio: true,
                            })}
                          </Table.Td>
                          <Table.Td>
                            {row.trades > 0 ? formatNullablePercent(row.profit_mean_pct) : '—'}
                          </Table.Td>
                          <Table.Td>
                            {formatNullableNumber(
                              row.profit_total_abs,
                              parsedResult.stakeCurrencyDecimals,
                            )}
                          </Table.Td>
                          <Table.Td>
                            {row.trades > 0 ? formatNullablePercent(row.profit_total_pct) : '—'}
                          </Table.Td>
                          <Table.Td>{row.duration_avg}</Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              </Stack>
            </Paper>
          ) : null}

          {/* Trades Table (6 crisp columns + Drawer disclosure) */}
          <Paper withBorder p="md" radius="md">
            <Stack gap="sm">
              <Group justify="space-between" wrap="wrap">
                <Text fw={600} size="sm">
                  {t('runner.sectionTrades')}
                </Text>
                <Group gap="sm">
                  <Text size="xs" c="dimmed">
                    {t('runner.showingTrades', {
                      shown: pagedTrades.length,
                      total: filteredTrades.length,
                    })}
                  </Text>
                  <TextInput
                    size="xs"
                    w={240}
                    leftSection={<IconSearch size={14} />}
                    placeholder={t('runner.filterTradesPlaceholder')}
                    value={tradeFilter}
                    onChange={(e) => setTradeFilter(e.currentTarget.value)}
                  />
                </Group>
              </Group>

              <Table.ScrollContainer minWidth={660}>
                <Table striped highlightOnHover withTableBorder>
                  <Table.Thead>
                    <Table.Tr>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colPair')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colSide')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colCloseDate')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colProfit')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colDuration')}</Table.Th>
                      <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('runner.colExitReason')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {pagedTrades.length === 0 ? (
                      <Table.Tr>
                        <Table.Td colSpan={6}>
                          <Text size="xs" c="dimmed" ta="center">
                            {tc('app.noData')}
                          </Text>
                        </Table.Td>
                      </Table.Tr>
                    ) : (
                      pagedTrades.map((tr, idx) => (
                        <Table.Tr
                          key={`${tr.pair}-${tr.open_date}-${idx}`}
                          onClick={() => setSelectedTrade(tr)}
                          style={{ cursor: 'pointer' }}
                        >
                          <Table.Td fw={500}>{tr.pair}</Table.Td>
                          <Table.Td>
                            <Badge
                              size="xs"
                              variant="light"
                              color={tr.is_short ? 'orange' : 'teal'}
                              style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                            >
                              {tr.is_short ? t('runner.sideShort') : t('runner.sideLong')}
                            </Badge>
                          </Table.Td>
                          <Table.Td fz="xs" ff="monospace">
                            {tr.close_date}
                          </Table.Td>
                          <Table.Td>
                            <Group gap={6} wrap="nowrap">
                              <Text
                                size="xs"
                                fw={600}
                                c={tr.profit_ratio >= 0 ? 'teal' : 'red'}
                              >
                                {formatNullablePercent(tr.profit_ratio, { isRatio: true })}
                              </Text>
                              <Text size="xs" c="dimmed">
                                ({formatNullableNumber(
                                  tr.profit_abs,
                                  parsedResult.stakeCurrencyDecimals,
                                )})
                              </Text>
                            </Group>
                          </Table.Td>
                          <Table.Td>{formatDurationMinutes(tr.trade_duration)}</Table.Td>
                          <Table.Td>
                            <Badge
                              size="xs"
                              variant="outline"
                              color="gray"
                              style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                            >
                              {tr.exit_reason}
                            </Badge>
                          </Table.Td>
                        </Table.Tr>
                      ))
                    )}
                  </Table.Tbody>
                </Table>
              </Table.ScrollContainer>

              {totalTradePages > 1 ? (
                <Group justify="flex-end">
                  <Pagination
                    size="sm"
                    total={totalTradePages}
                    value={tradesPage}
                    onChange={setTradesPage}
                  />
                </Group>
              ) : null}
            </Stack>
          </Paper>

          <Drawer
            opened={selectedTrade !== null}
            onClose={() => setSelectedTrade(null)}
            position="right"
            size="md"
            title={
              selectedTrade
                ? `${t('runner.tradeDetailTitle')} — ${selectedTrade.pair}`
                : t('runner.tradeDetailTitle')
            }
          >
            {selectedTrade ? (
              <Stack gap="sm">
                <Group gap="xs">
                  <Badge
                    variant="light"
                    color={selectedTrade.is_short ? 'orange' : 'teal'}
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {selectedTrade.is_short ? t('runner.sideShort') : t('runner.sideLong')}
                  </Badge>
                  <Badge
                    variant="outline"
                    color="gray"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {selectedTrade.exit_reason}
                  </Badge>
                  {selectedTrade.enter_tag ? (
                    <Badge
                      variant="light"
                      color="blue"
                      style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                    >
                      {selectedTrade.enter_tag}
                    </Badge>
                  ) : null}
                </Group>

                <SimpleGrid cols={2} spacing="xs">
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colProfitPct')}</Text>
                    <Text fw={700} c={selectedTrade.profit_ratio >= 0 ? 'teal' : 'red'}>
                      {formatNullablePercent(selectedTrade.profit_ratio, { isRatio: true })}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colProfitAbs')}</Text>
                    <Text fw={700} c={selectedTrade.profit_abs >= 0 ? 'teal' : 'red'}>
                      {formatNullableNumber(
                        selectedTrade.profit_abs,
                        parsedResult.stakeCurrencyDecimals,
                        parsedResult.stakeCurrency ? ` ${parsedResult.stakeCurrency}` : '',
                      )}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colOpenDate')}</Text>
                    <Text size="xs" ff="monospace">{selectedTrade.open_date}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colCloseDate')}</Text>
                    <Text size="xs" ff="monospace">{selectedTrade.close_date}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colOpenRate')}</Text>
                    <Text size="sm" ff="monospace">{formatNullableNumber(selectedTrade.open_rate, 6)}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colCloseRate')}</Text>
                    <Text size="sm" ff="monospace">{formatNullableNumber(selectedTrade.close_rate, 6)}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colStake')}</Text>
                    <Text size="sm">
                      {formatNullableNumber(
                        selectedTrade.stake_amount,
                        parsedResult.stakeCurrencyDecimals,
                        parsedResult.stakeCurrency ? ` ${parsedResult.stakeCurrency}` : '',
                      )}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colAmount')}</Text>
                    <Text size="sm" ff="monospace">{formatNullableNumber(selectedTrade.amount, 6)}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colDuration')}</Text>
                    <Text size="sm">{formatDurationMinutes(selectedTrade.trade_duration)}</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colLeverage')}</Text>
                    <Text size="sm">{selectedTrade.leverage ?? 1}x</Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colOpenFee')}</Text>
                    <Text size="xs" ff="monospace">
                      {selectedTrade.fee_open !== undefined
                        ? formatNullablePercent(selectedTrade.fee_open, { isRatio: true, decimals: 3 })
                        : '—'}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">{t('runner.colCloseFee')}</Text>
                    <Text size="xs" ff="monospace">
                      {selectedTrade.fee_close !== undefined
                        ? formatNullablePercent(selectedTrade.fee_close, { isRatio: true, decimals: 3 })
                        : '—'}
                    </Text>
                  </Paper>
                </SimpleGrid>
              </Stack>
            ) : null}
          </Drawer>
        </Stack>
      ) : null}
    </Stack>
  );
}
