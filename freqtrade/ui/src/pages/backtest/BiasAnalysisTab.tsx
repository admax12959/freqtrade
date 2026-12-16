import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Group,
  Loader,
  NumberInput,
  Paper,
  ScrollArea,
  Select,
  SimpleGrid,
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
  IconCheck,
  IconPlayerPlay,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  LookaheadAnalysisResponse,
  RecursiveAnalysisResponse,
} from '@/core/api/types';
import {
  formatNullableNumber,
  formatNullablePercent,
  safeRatio,
} from '@/core/state/selectors';
import { buildTimerangeFromDateStrings } from './types';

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
  '12h',
  '1d',
];

export interface BiasAnalysisTabProps {
  botId: string;
  canRunWebserver: boolean;
  strategies: string[];
  defaultTimeframe?: string | null;
}

export function BiasAnalysisTab({
  botId,
  canRunWebserver,
  strategies,
  defaultTimeframe,
}: BiasAnalysisTabProps) {
  const { t } = useTranslation('backtest');

  // Shared inputs
  const [strategy, setStrategy] = useState<string | null>(strategies[0] ?? null);
  const [timeframe, setTimeframe] = useState<string | null>(defaultTimeframe ?? null);
  const [startDate, setStartDate] = useState<string | null>(null);
  const [endDate, setEndDate] = useState<string | null>(null);
  const [timerange, setTimerange] = useState('');

  // Lookahead settings & job state
  const [minTradeAmount, setMinTradeAmount] = useState<number | string>(1);
  const [targetedTradeAmount, setTargetedTradeAmount] = useState<number | string>(20);
  const [allowLimitOrders, setAllowLimitOrders] = useState(false);
  const [lookaheadJobId, setLookaheadJobId] = useState<string | null>(null);
  const [lookaheadResp, setLookaheadResp] = useState<LookaheadAnalysisResponse | null>(null);
  const [lookaheadError, setLookaheadError] = useState<string | null>(null);
  const [startingLookahead, setStartingLookahead] = useState(false);

  // Recursive settings & job state
  const [startupCandlesText, setStartupCandlesText] = useState('20, 50, 100, 200');
  const [recursiveJobId, setRecursiveJobId] = useState<string | null>(null);
  const [recursiveResp, setRecursiveResp] = useState<RecursiveAnalysisResponse | null>(null);
  const [recursiveError, setRecursiveError] = useState<string | null>(null);
  const [startingRecursive, setStartingRecursive] = useState(false);

  const lookaheadTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lookaheadAbortRef = useRef<AbortController | null>(null);
  const recursiveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const recursiveAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    if (!strategy && strategies.length > 0) {
      setStrategy(strategies[0]);
    }
  }, [strategies, strategy]);

  const stopLookaheadPoll = useCallback(() => {
    if (lookaheadTimerRef.current !== null) {
      clearTimeout(lookaheadTimerRef.current);
      lookaheadTimerRef.current = null;
    }
    if (lookaheadAbortRef.current) {
      lookaheadAbortRef.current.abort();
      lookaheadAbortRef.current = null;
    }
  }, []);

  const stopRecursivePoll = useCallback(() => {
    if (recursiveTimerRef.current !== null) {
      clearTimeout(recursiveTimerRef.current);
      recursiveTimerRef.current = null;
    }
    if (recursiveAbortRef.current) {
      recursiveAbortRef.current.abort();
      recursiveAbortRef.current = null;
    }
  }, []);

  useEffect(() => {
    return () => {
      stopLookaheadPoll();
      stopRecursivePoll();
    };
  }, [botId, stopLookaheadPoll, stopRecursivePoll]);

  const pollLookahead = useCallback(
    async (jobId: string) => {
      stopLookaheadPoll();
      const controller = new AbortController();
      lookaheadAbortRef.current = controller;
      try {
        const res = await freqtradeApi.getLookaheadAnalysis(botId, jobId, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) {
          return;
        }
        setLookaheadResp(res);
        setLookaheadError(null);
        if (res.running) {
          lookaheadTimerRef.current = setTimeout(() => {
            void pollLookahead(jobId);
          }, 1500);
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setLookaheadError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [botId, stopLookaheadPoll],
  );

  const pollRecursive = useCallback(
    async (jobId: string) => {
      stopRecursivePoll();
      const controller = new AbortController();
      recursiveAbortRef.current = controller;
      try {
        const res = await freqtradeApi.getRecursiveAnalysis(botId, jobId, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) {
          return;
        }
        setRecursiveResp(res);
        setRecursiveError(null);
        if (res.running) {
          recursiveTimerRef.current = setTimeout(() => {
            void pollRecursive(jobId);
          }, 1500);
        }
      } catch (err) {
        if (!controller.signal.aborted) {
          setRecursiveError(err instanceof Error ? err.message : String(err));
        }
      }
    },
    [botId, stopRecursivePoll],
  );

  const handleStartLookahead = async () => {
    if (!canRunWebserver || !strategy) {
      return;
    }
    setStartingLookahead(true);
    setLookaheadError(null);
    setLookaheadResp(null);
    try {
      const started = await freqtradeApi.startLookaheadAnalysis(botId, {
        strategy,
        timeframe: timeframe || null,
        timerange: timerange.trim() || null,
        minimum_trade_amount:
          typeof minTradeAmount === 'number' ? minTradeAmount : undefined,
        targeted_trade_amount:
          typeof targetedTradeAmount === 'number' ? targetedTradeAmount : undefined,
        lookahead_allow_limit_orders: allowLimitOrders,
      });
      setLookaheadJobId(started.job_id);
      setLookaheadResp({
        status: 'running',
        running: true,
        status_msg: started.status,
      });
      lookaheadTimerRef.current = setTimeout(() => {
        void pollLookahead(started.job_id);
      }, 1000);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setLookaheadError(msg);
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: msg,
      });
    } finally {
      setStartingLookahead(false);
    }
  };

  const handleStartRecursive = async () => {
    if (!canRunWebserver || !strategy) {
      return;
    }
    setStartingRecursive(true);
    setRecursiveError(null);
    setRecursiveResp(null);
    try {
      const parsedCandles = startupCandlesText
        .split(',')
        .map((s) => Number(s.trim()))
        .filter((n) => Number.isFinite(n) && n > 0);

      const started = await freqtradeApi.startRecursiveAnalysis(botId, {
        strategy,
        timeframe: timeframe || null,
        timerange: timerange.trim() || null,
        startup_candle: parsedCandles.length > 0 ? parsedCandles : null,
      });
      setRecursiveJobId(started.job_id);
      setRecursiveResp({
        status: 'running',
        running: true,
        status_msg: started.status,
      });
      recursiveTimerRef.current = setTimeout(() => {
        void pollRecursive(started.job_id);
      }, 1000);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setRecursiveError(msg);
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: msg,
      });
    } finally {
      setStartingRecursive(false);
    }
  };

  const lookaheadResult = lookaheadResp?.result ?? null;
  const lookaheadRunning = Boolean(lookaheadResp?.running);
  const recursiveResult = recursiveResp?.result ?? null;
  const recursiveRunning = Boolean(recursiveResp?.running);

  const biasedTotal = lookaheadResult
    ? lookaheadResult.biased_entry_signals + lookaheadResult.biased_exit_signals
    : 0;
  const biasedRatio = lookaheadResult
    ? safeRatio(biasedTotal, lookaheadResult.total_signals)
    : null;

  return (
    <Stack gap="md">
      {/* Shared Scope Bar */}
      <Paper withBorder p="md" radius="md">
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 5 }} spacing="sm">
          <Select
            label={t('common.strategy')}
            placeholder={t('common.strategyPlaceholder')}
            data={strategies}
            value={strategy}
            onChange={setStrategy}
            searchable
            disabled={!canRunWebserver}
          />
          <Select
            label={t('common.timeframe')}
            placeholder={t('common.timeframePlaceholder')}
            data={COMMON_TIMEFRAMES}
            value={timeframe}
            onChange={setTimeframe}
            searchable
            clearable
            disabled={!canRunWebserver}
          />
          <DateInput
            label={t('common.startDate')}
            placeholder={t('common.datePlaceholder')}
            valueFormat="YYYY-MM-DD"
            value={startDate}
            onChange={(val) => {
              setStartDate(val);
              setTimerange(buildTimerangeFromDateStrings(val, endDate));
            }}
            clearable
            disabled={!canRunWebserver}
          />
          <DateInput
            label={t('common.endDate')}
            placeholder={t('common.datePlaceholder')}
            valueFormat="YYYY-MM-DD"
            value={endDate}
            onChange={(val) => {
              setEndDate(val);
              setTimerange(buildTimerangeFromDateStrings(startDate, val));
            }}
            clearable
            disabled={!canRunWebserver}
          />
          <TextInput
            label={t('common.timerange')}
            placeholder={t('common.timerangePlaceholder')}
            value={timerange}
            onChange={(e) => setTimerange(e.currentTarget.value)}
            disabled={!canRunWebserver}
          />
        </SimpleGrid>
      </Paper>

      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        {/* Lookahead Analysis Card */}
        <Paper withBorder p="md" radius="md">
          <Stack gap="md">
            <Stack gap={2}>
              <Text fw={600} size="sm">
                {t('bias.lookaheadTitle')}
              </Text>
              <Text size="xs" c="dimmed">
                {t('bias.lookaheadSubtitle')}
              </Text>
            </Stack>

            <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
              <NumberInput
                label={t('bias.minTradeAmount')}
                value={minTradeAmount}
                onChange={setMinTradeAmount}
                min={1}
                allowDecimal={false}
                disabled={!canRunWebserver || lookaheadRunning}
              />
              <NumberInput
                label={t('bias.targetedTradeAmount')}
                value={targetedTradeAmount}
                onChange={setTargetedTradeAmount}
                min={1}
                allowDecimal={false}
                disabled={!canRunWebserver || lookaheadRunning}
              />
            </SimpleGrid>

            <Group justify="space-between" wrap="wrap">
              <Switch
                label={t('bias.allowLimitOrders')}
                checked={allowLimitOrders}
                onChange={(e) => setAllowLimitOrders(e.currentTarget.checked)}
                disabled={!canRunWebserver || lookaheadRunning}
              />
              <Button
                size="sm"
                leftSection={<IconPlayerPlay size={15} />}
                onClick={() => void handleStartLookahead()}
                loading={startingLookahead || lookaheadRunning}
                disabled={!canRunWebserver || !strategy || recursiveRunning}
              >
                {t('bias.startLookahead')}
              </Button>
            </Group>

            {lookaheadRunning && lookaheadJobId ? (
              <Alert color="blue" variant="light" icon={<Loader size={16} />}>
                <Text size="xs">
                  {t('bias.lookaheadRunning', { jobId: lookaheadJobId })}
                </Text>
              </Alert>
            ) : null}

            {lookaheadError ? (
              <Alert color="red" variant="light" title={t('common.errorTitle')}>
                {lookaheadError}
              </Alert>
            ) : null}

            {lookaheadResp?.status === 'error' ? (
              <Alert color="red" variant="light">
                {lookaheadResp.status_msg}
              </Alert>
            ) : null}

            {lookaheadResult ? (
              <Stack gap="sm">
                <Group gap="xs">
                  {lookaheadResult.total_signals === 0 ? (
                    <Badge
                      size="lg"
                      color="yellow"
                      variant="light"
                      leftSection={<IconAlertTriangle size={14} />}
                    >
                      {t('bias.lookaheadZeroSignals')}
                    </Badge>
                  ) : lookaheadResult.has_bias ? (
                    <Badge
                      size="lg"
                      color="red"
                      variant="filled"
                      leftSection={<IconAlertTriangle size={14} />}
                    >
                      {t('bias.lookaheadFail')}
                    </Badge>
                  ) : (
                    <Badge
                      size="lg"
                      color="teal"
                      variant="light"
                      leftSection={<IconCheck size={14} />}
                    >
                      {t('bias.lookaheadPass')}
                    </Badge>
                  )}
                  <Badge size="md" variant="outline" color="gray">
                    {lookaheadResult.strategy}
                  </Badge>
                </Group>

                <SimpleGrid cols={2} spacing="xs">
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">
                      {t('bias.totalSignals')}
                    </Text>
                    <Text fw={700} size="md">
                      {lookaheadResult.total_signals}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">
                      {t('bias.biasedRatio')}
                    </Text>
                    <Text fw={700} size="md">
                      {formatNullablePercent(biasedRatio, { isRatio: true })}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">
                      {t('bias.biasedEntrySignals')}
                    </Text>
                    <Text
                      fw={700}
                      size="md"
                      c={lookaheadResult.biased_entry_signals > 0 ? 'red' : undefined}
                    >
                      {lookaheadResult.biased_entry_signals}
                    </Text>
                  </Paper>
                  <Paper withBorder p="xs" radius="sm">
                    <Text size="xs" c="dimmed">
                      {t('bias.biasedExitSignals')}
                    </Text>
                    <Text
                      fw={700}
                      size="md"
                      c={lookaheadResult.biased_exit_signals > 0 ? 'red' : undefined}
                    >
                      {lookaheadResult.biased_exit_signals}
                    </Text>
                  </Paper>
                </SimpleGrid>

                <Text size="xs" fw={600}>
                  {t('bias.biasedIndicators')}
                </Text>
                {lookaheadResult.biased_indicators.length === 0 ? (
                  <Text size="xs" c="dimmed">
                    {t('bias.noBiasedIndicators')}
                  </Text>
                ) : (
                  <Table withTableBorder striped>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('bias.colIndicator')}</Table.Th>
                        <Table.Th>{t('bias.colBiasStatus')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {lookaheadResult.biased_indicators.map((ind) => (
                        <Table.Tr key={ind}>
                          <Table.Td ff="monospace" fz="xs">
                            {ind}
                          </Table.Td>
                          <Table.Td>
                            <Badge size="xs" color="red" variant="light">
                              {t('bias.lookaheadFail')}
                            </Badge>
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                )}
              </Stack>
            ) : null}
          </Stack>
        </Paper>

        {/* Recursive Analysis Card */}
        <Paper withBorder p="md" radius="md">
          <Stack gap="md">
            <Stack gap={2}>
              <Text fw={600} size="sm">
                {t('bias.recursiveTitle')}
              </Text>
              <Text size="xs" c="dimmed">
                {t('bias.recursiveSubtitle')}
              </Text>
            </Stack>

            <Group align="flex-end" wrap="wrap">
              <TextInput
                label={t('bias.startupCandles')}
                placeholder={t('bias.startupCandlesPlaceholder')}
                value={startupCandlesText}
                onChange={(e) => setStartupCandlesText(e.currentTarget.value)}
                flex={1}
                miw={200}
                disabled={!canRunWebserver || recursiveRunning}
              />
              <Button
                size="sm"
                leftSection={<IconPlayerPlay size={15} />}
                onClick={() => void handleStartRecursive()}
                loading={startingRecursive || recursiveRunning}
                disabled={!canRunWebserver || !strategy || lookaheadRunning}
              >
                {t('bias.startRecursive')}
              </Button>
            </Group>

            {recursiveRunning && recursiveJobId ? (
              <Alert color="blue" variant="light" icon={<Loader size={16} />}>
                <Text size="xs">
                  {t('bias.recursiveRunning', { jobId: recursiveJobId })}
                </Text>
              </Alert>
            ) : null}

            {recursiveError ? (
              <Alert color="red" variant="light" title={t('common.errorTitle')}>
                {recursiveError}
              </Alert>
            ) : null}

            {recursiveResp?.status === 'error' ? (
              <Alert color="red" variant="light">
                {recursiveResp.status_msg}
              </Alert>
            ) : null}

            {recursiveResult ? (
              <Stack gap="sm">
                <Group gap="xs">
                  <Badge variant="outline" color="gray">
                    {recursiveResult.strategy}
                  </Badge>
                  {typeof recursiveResult.strategy_scc === 'number' ? (
                    <Badge variant="light" color="blue">
                      {t('bias.strategyScc', { count: recursiveResult.strategy_scc })}
                    </Badge>
                  ) : null}
                </Group>

                <ScrollArea>
                  <Table striped highlightOnHover withTableBorder>
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('bias.colIndicator')}</Table.Th>
                        {recursiveResult.startup_candles.map((c) => (
                          <Table.Th key={c}>{c}</Table.Th>
                        ))}
                        <Table.Th>{t('bias.colBiasStatus')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {Object.entries(recursiveResult.results).length === 0 ? (
                        <Table.Tr>
                          <Table.Td colSpan={recursiveResult.startup_candles.length + 2}>
                            <Text size="xs" c="dimmed" ta="center">
                              {t('common.noData')}
                            </Text>
                          </Table.Td>
                        </Table.Tr>
                      ) : (
                        Object.entries(recursiveResult.results).map(([ind, vals]) => {
                          const hasDrift = Object.values(vals).some(
                            (v) => Number.isFinite(v) && Math.abs(v) > 1e-6,
                          );
                          return (
                            <Table.Tr key={ind}>
                              <Table.Td ff="monospace" fz="xs">
                                {ind}
                              </Table.Td>
                              {recursiveResult.startup_candles.map((c) => {
                                const diff = vals[String(c)];
                                return (
                                  <Table.Td key={c} ff="monospace" fz="xs">
                                    {formatNullableNumber(diff, 4, '%')}
                                  </Table.Td>
                                );
                              })}
                              <Table.Td>
                                <Badge
                                  size="xs"
                                  variant="light"
                                  color={hasDrift ? 'yellow' : 'teal'}
                                >
                                  {hasDrift
                                    ? t('bias.statusDrift')
                                    : t('bias.statusStable')}
                                </Badge>
                              </Table.Td>
                            </Table.Tr>
                          );
                        })
                      )}
                    </Table.Tbody>
                  </Table>
                </ScrollArea>
              </Stack>
            ) : (
              <Text size="xs" c="dimmed">
                {t('bias.recursiveEmpty')}
              </Text>
            )}
          </Stack>
        </Paper>
      </SimpleGrid>
    </Stack>
  );
}
