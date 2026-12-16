import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Group,
  MultiSelect,
  NumberInput,
  Paper,
  Progress,
  SegmentedControl,
  Select,
  SimpleGrid,
  Skeleton,
  Stack,
  Switch,
  Table,
  TagsInput,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { DateInput } from '@mantine/dates';
import { notifications } from '@mantine/notifications';
import {
  IconDownload,
  IconRefresh,
  IconTrash,
  IconTrashX,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  BackgroundTaskStatus,
  DownloadDataPayload,
  ExchangeInfo,
} from '@/core/api/types';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useHitstop } from '@/core/timing/useHitstop';
import { useBotStore } from '@/store/botStore';
import { buildTimerangeFromDateStrings, isDateRangeValid } from './types';

const DOWNLOAD_TIMEFRAMES = [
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

const CANDLE_TYPES = ['spot', 'futures', 'mark', 'index', 'premiumIndex', 'funding_rate'];

interface DeleteJobButtonProps {
  jobId: string;
  disabled: boolean;
  onConfirmDelete: (jobId: string) => Promise<void>;
}

function DeleteJobButton({ jobId, disabled, onConfirmDelete }: DeleteJobButtonProps) {
  const { t } = useTranslation('backtest');
  const { t: tc } = useTranslation('common');
  const hitstop = useHitstop({ durationMs: 400 });

  if (hitstop.isArmed) {
    return (
      <Tooltip label={tc('app.armedAbortHint')}>
        <Button size="xs" color="red" variant="filled" onClick={() => hitstop.cancel()}>
          {t('download.armedDeleteJob')}
        </Button>
      </Tooltip>
    );
  }

  return (
    <Tooltip label={t('download.deleteJob')}>
      <ActionIcon
        color="red"
        variant="subtle"
        size="sm"
        loading={hitstop.isExecuting}
        disabled={disabled}
        aria-label={t('download.deleteJob')}
        onClick={() => hitstop.trigger(() => onConfirmDelete(jobId))}
      >
        <IconTrash size={15} />
      </ActionIcon>
    </Tooltip>
  );
}

export interface DownloadJobsTabProps {
  botId: string;
  canRunWebserver: boolean;
  exchanges: ExchangeInfo[];
  availablePairs: string[];
  defaultExchange?: string;
  defaultTradingMode?: string;
  defaultMarginMode?: string;
  onDataDownloaded?: () => void;
}

export function DownloadJobsTab({
  botId,
  canRunWebserver,
  exchanges,
  availablePairs,
  defaultExchange = '',
  defaultTradingMode = 'spot',
  defaultMarginMode = '',
  onDataDownloaded,
}: DownloadJobsTabProps) {
  const { t } = useTranslation('backtest');
  const setStoreJobs = useBotStore((s) => s.setBackgroundJobs);

  // Download form state
  const [exchange, setExchange] = useState<string | null>(defaultExchange || null);
  const [tradingMode, setTradingMode] = useState<string>(defaultTradingMode || 'spot');
  const [marginMode, setMarginMode] = useState<string>(defaultMarginMode || '');
  const [pairs, setPairs] = useState<string[]>([]);
  const [timeframes, setTimeframes] = useState<string[]>(['5m', '1h']);
  const [rangeMode, setRangeMode] = useState<'days' | 'timerange'>('days');
  const [days, setDays] = useState<number | string>(30);
  const [startDate, setStartDate] = useState<string | null>(null);
  const [endDate, setEndDate] = useState<string | null>(null);
  const [timerange, setTimerange] = useState('');
  const [candleTypes, setCandleTypes] = useState<string[]>([]);
  const [erase, setErase] = useState(false);
  const [downloadTrades, setDownloadTrades] = useState(false);
  const [prependData, setPrependData] = useState(false);
  const [submitting, setSubmitting] = useState(false);

  // Background jobs live list
  const [jobs, setJobs] = useState<BackgroundTaskStatus[]>([]);
  const [loadingJobs, setLoadingJobs] = useState(false);
  const [jobsError, setJobsError] = useState<string | null>(null);

  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollAbortRef = useRef<AbortController | null>(null);
  const hadActiveDownloadRef = useRef(false);
  const hadRunningJobRef = useRef(false);
  const pollFailCountRef = useRef(0);
  const touchedExchangeRef = useRef(false);
  const touchedTradingModeRef = useRef(false);
  const touchedMarginModeRef = useRef(false);

  const showJobsSkeleton = useDelayedBusy(loadingJobs && jobs.length === 0);

  useEffect(() => {
    if (!touchedExchangeRef.current && !exchange && defaultExchange) {
      setExchange(defaultExchange);
    }
  }, [defaultExchange, exchange]);

  useEffect(() => {
    if (!touchedTradingModeRef.current && defaultTradingMode) {
      setTradingMode(defaultTradingMode);
    }
  }, [defaultTradingMode]);

  useEffect(() => {
    if (!touchedMarginModeRef.current && !marginMode && defaultMarginMode) {
      setMarginMode(defaultMarginMode);
    }
  }, [defaultMarginMode, marginMode]);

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

  const fetchJobs = useCallback(async () => {
    if (!canRunWebserver) {
      return;
    }
    stopPolling();
    const controller = new AbortController();
    pollAbortRef.current = controller;
    setLoadingJobs(true);

    try {
      const list = await freqtradeApi.backgroundJobs(botId, {
        signal: controller.signal,
      });
      if (controller.signal.aborted) {
        return;
      }
      pollFailCountRef.current = 0;
      setJobs(list);
      setStoreJobs(botId, list);
      setJobsError(null);

      const hasRunning = list.some((j) => j.running || j.status === 'pending');
      hadRunningJobRef.current = hasRunning;
      const hasActiveDownload = list.some(
        (j) => j.job_category === 'download_data' && (j.running || j.status === 'pending'),
      );
      if (hadActiveDownloadRef.current && !hasActiveDownload) {
        hadActiveDownloadRef.current = false;
        onDataDownloaded?.();
      } else if (hasActiveDownload) {
        hadActiveDownloadRef.current = true;
      }

      if (hasRunning) {
        pollTimerRef.current = setTimeout(() => {
          void fetchJobs();
        }, 1500);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        if ((hadRunningJobRef.current || hadActiveDownloadRef.current) && pollFailCountRef.current < 3) {
          pollFailCountRef.current += 1;
          pollTimerRef.current = setTimeout(() => {
            void fetchJobs();
          }, 1500);
        } else {
          hadRunningJobRef.current = false;
          setJobsError(err instanceof Error ? err.message : String(err));
        }
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoadingJobs(false);
      }
    }
  }, [botId, canRunWebserver, onDataDownloaded, setStoreJobs, stopPolling]);

  useEffect(() => {
    if (!canRunWebserver) {
      stopPolling();
      return;
    }
    void fetchJobs();
    return () => {
      stopPolling();
    };
  }, [botId, canRunWebserver, fetchJobs, stopPolling]);

  const handleStartDownload = async () => {
    if (!canRunWebserver || pairs.length === 0) {
      return;
    }
    if (rangeMode === 'timerange' && !isDateRangeValid(startDate, endDate)) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: t('common.invalidDateRange'),
      });
      return;
    }
    setSubmitting(true);
    try {
      const payload: DownloadDataPayload = {
        pairs,
        timeframes: timeframes.length > 0 ? timeframes : undefined,
        days:
          rangeMode === 'days' && typeof days === 'number' && Number.isFinite(days)
            ? days
            : undefined,
        timerange:
          rangeMode === 'timerange' && timerange.trim() ? timerange.trim() : undefined,
        erase,
        download_trades: downloadTrades,
        prepend_data: prependData,
        candle_types: candleTypes.length > 0 ? candleTypes : undefined,
        exchange: exchange || undefined,
        trading_mode: tradingMode || undefined,
        margin_mode: marginMode || undefined,
      };
      const started = await freqtradeApi.downloadData(botId, payload);
      hadActiveDownloadRef.current = true;
      notifications.show({
        color: 'blue',
        title: t('download.startDownload'),
        message: t('download.downloadQueued', { jobId: started.job_id }),
      });
      void fetchJobs();
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSubmitting(false);
    }
  };

  const handleDeleteJob = async (jobId: string) => {
    if (!canRunWebserver) {
      return;
    }
    try {
      await freqtradeApi.deleteBackgroundJob(botId, jobId);
      setJobs((prev) => {
        const next = prev.filter((j) => j.job_id !== jobId);
        setStoreJobs(botId, next);
        return next;
      });
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const handleClearFinished = async () => {
    if (!canRunWebserver) {
      return;
    }
    try {
      const remaining = await freqtradeApi.clearBackgroundJobs(botId);
      setJobs(remaining);
      setStoreJobs(botId, remaining);
      notifications.show({
        color: 'teal',
        title: t('download.clearFinished'),
        message: t('download.clearSuccess'),
      });
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: err instanceof Error ? err.message : String(err),
      });
    }
  };

  const exchangeOptions = useMemo(
    () => exchanges.map((ex) => ex.name).filter(Boolean),
    [exchanges],
  );

  const renderJobProgress = (job: BackgroundTaskStatus) => {
    const tasks = job.progress_tasks ? Object.values(job.progress_tasks) : [];
    if (tasks.length > 0) {
      return (
        <Stack gap={4} miw={180}>
          {tasks.map((task, idx) => {
            const totalNum = typeof task.total === 'number' && Number.isFinite(task.total) ? task.total : 0;
            const pct =
              totalNum > 0
                ? Math.min(100, Math.max(0, Math.round((task.progress / totalNum) * 100)))
                : 0;
            return (
              <Stack key={`${job.job_id}-t-${idx}`} gap={2}>
                <Group justify="space-between" gap="xs">
                  <Text size="xs" lineClamp={1}>
                    {task.description}
                  </Text>
                  <Text size="xs" c="dimmed" ff="monospace">
                    {task.progress}/{totalNum > 0 ? totalNum : '—'}
                  </Text>
                </Group>
                <Progress value={pct} size="sm" animated={job.running} />
              </Stack>
            );
          })}
        </Stack>
      );
    }
    if (typeof job.progress === 'number' && Number.isFinite(job.progress)) {
      const pct = Math.min(100, Math.max(0, Math.round(job.progress * 100)));
      return <Progress value={pct} size="sm" animated={job.running} miw={120} />;
    }
    return <Text size="xs" c="dimmed">—</Text>;
  };

  return (
    <Stack gap="md">
      {/* Download Historical Data Form */}
      <Paper withBorder p="md" radius="md">
        <Stack gap="md">
          <Group justify="space-between" wrap="wrap">
            <Text fw={600} size="sm">
              {t('download.formTitle')}
            </Text>
            <Button
              size="sm"
              leftSection={<IconDownload size={15} />}
              onClick={() => void handleStartDownload()}
              loading={submitting}
              disabled={!canRunWebserver || pairs.length === 0}
            >
              {t('download.startDownload')}
            </Button>
          </Group>

          <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
            <Select
              label={t('common.exchange')}
              placeholder={t('common.exchangePlaceholder')}
              data={exchangeOptions}
              value={exchange}
              onChange={(v) => {
                touchedExchangeRef.current = true;
                setExchange(v);
              }}
              searchable
              clearable
              disabled={!canRunWebserver}
            />
            <Select
              label={t('common.tradingMode')}
              data={['spot', 'futures', 'margin']}
              value={tradingMode}
              onChange={(v) => {
                touchedTradingModeRef.current = true;
                setTradingMode(v ?? 'spot');
              }}
              disabled={!canRunWebserver}
            />
            <Select
              label={t('common.marginMode')}
              data={[
                { value: '', label: t('common.none') },
                { value: 'isolated', label: 'isolated' },
                { value: 'cross', label: 'cross' },
              ]}
              value={marginMode}
              onChange={(v) => {
                touchedMarginModeRef.current = true;
                setMarginMode(v ?? '');
              }}
              disabled={!canRunWebserver}
            />
          </SimpleGrid>

          <Group align="flex-end" wrap="wrap">
            <TagsInput
              label={t('download.pairsLabel')}
              placeholder={t('download.pairsPlaceholder')}
              data={availablePairs}
              value={pairs}
              onChange={setPairs}
              flex={1}
              miw={240}
              disabled={!canRunWebserver}
            />
            {availablePairs.length > 0 ? (
              <Button
                size="xs"
                variant="light"
                onClick={() =>
                  setPairs((prev) => Array.from(new Set([...prev, ...availablePairs])))
                }
                disabled={!canRunWebserver}
              >
                {t('download.quickAddLocalPairs')} ({availablePairs.length})
              </Button>
            ) : null}
          </Group>

          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="sm">
            <MultiSelect
              label={t('download.timeframesLabel')}
              placeholder={t('download.timeframesPlaceholder')}
              data={DOWNLOAD_TIMEFRAMES}
              value={timeframes}
              onChange={setTimeframes}
              searchable
              disabled={!canRunWebserver}
            />
            <MultiSelect
              label={t('download.candleTypesLabel')}
              data={CANDLE_TYPES}
              value={candleTypes}
              onChange={setCandleTypes}
              searchable
              clearable
              disabled={!canRunWebserver}
            />
          </SimpleGrid>

          <Group align="flex-end" wrap="wrap">
            <Stack gap={4}>
              <Text size="xs" fw={500}>
                {t('download.modeLabel')}
              </Text>
              <SegmentedControl
                size="xs"
                value={rangeMode}
                onChange={(v) => setRangeMode(v as 'days' | 'timerange')}
                data={[
                  { value: 'days', label: t('download.modeDays') },
                  { value: 'timerange', label: t('download.modeTimerange') },
                ]}
              />
            </Stack>

            {rangeMode === 'days' ? (
              <NumberInput
                label={t('download.daysLabel')}
                value={days}
                onChange={setDays}
                min={1}
                allowDecimal={false}
                w={160}
                disabled={!canRunWebserver}
              />
            ) : (
              <>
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
                  error={!isDateRangeValid(startDate, endDate) ? t('common.invalidDateRange') : undefined}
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
                  w={200}
                  disabled={!canRunWebserver}
                />
              </>
            )}
          </Group>

          <Group gap="lg" wrap="wrap">
            <Switch
              label={t('download.eraseLabel')}
              checked={erase}
              onChange={(e) => setErase(e.currentTarget.checked)}
              disabled={!canRunWebserver}
            />
            <Switch
              label={t('download.downloadTradesLabel')}
              checked={downloadTrades}
              onChange={(e) => setDownloadTrades(e.currentTarget.checked)}
              disabled={!canRunWebserver}
            />
            <Switch
              label={t('download.prependDataLabel')}
              checked={prependData}
              onChange={(e) => setPrependData(e.currentTarget.checked)}
              disabled={!canRunWebserver}
            />
          </Group>
        </Stack>
      </Paper>

      {/* Background Jobs Table */}
      <Paper withBorder p="md" radius="md">
        <Stack gap="sm">
          <Group justify="space-between" wrap="wrap">
            <Text fw={600} size="sm">
              {t('download.jobsTitle')}
            </Text>
            <Group gap="xs">
              <Button
                size="xs"
                variant="light"
                color="red"
                leftSection={<IconTrashX size={14} />}
                onClick={() => void handleClearFinished()}
                disabled={!canRunWebserver || jobs.length === 0}
              >
                {t('download.clearFinished')}
              </Button>
              <Button
                size="xs"
                variant="default"
                leftSection={<IconRefresh size={14} />}
                onClick={() => void fetchJobs()}
                disabled={!canRunWebserver}
              >
                {t('common.refresh')}
              </Button>
            </Group>
          </Group>

          {jobsError ? (
            <Alert color="red" variant="light" title={t('common.errorTitle')}>
              {jobsError}
            </Alert>
          ) : null}

          {showJobsSkeleton ? (
            <Stack gap="xs">
              <Skeleton height={32} radius="sm" />
              <Skeleton height={32} radius="sm" />
            </Stack>
          ) : jobs.length === 0 ? (
            <Text size="sm" c="dimmed" py="md" ta="center">
              {t('download.emptyJobs')}
            </Text>
          ) : (
            <Table.ScrollContainer minWidth={680}>
              <Table striped highlightOnHover withTableBorder>
                <Table.Thead>
                  <Table.Tr>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('download.colJobId')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('download.colCategory')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('download.colStatus')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('download.colProgress')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('download.colError')}</Table.Th>
                    <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('common.actions')}</Table.Th>
                  </Table.Tr>
                </Table.Thead>
                <Table.Tbody>
                  {jobs.map((job) => {
                    const statusColor = job.running
                      ? 'blue'
                      : job.status === 'success'
                        ? 'teal'
                        : job.status === 'failed' || job.error
                          ? 'red'
                          : 'gray';
                    return (
                      <Table.Tr key={job.job_id}>
                        <Table.Td ff="monospace" fz="xs">
                          <Tooltip label={job.job_id}>
                            <Text span ff="monospace" fz="xs">
                              {job.job_id.slice(0, 8)}
                            </Text>
                          </Tooltip>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            color="gray"
                            style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                          >
                            {job.job_category}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          <Badge
                            size="xs"
                            variant="light"
                            color={statusColor}
                            style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                          >
                            {job.running ? t('common.running') : job.status}
                          </Badge>
                        </Table.Td>
                        <Table.Td>{renderJobProgress(job)}</Table.Td>
                        <Table.Td maw={260}>
                          <Text size="xs" c={job.error ? 'red' : 'dimmed'} lineClamp={2}>
                            {job.error || '—'}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <DeleteJobButton
                            jobId={job.job_id}
                            disabled={!canRunWebserver || job.running || job.status === 'pending'}
                            onConfirmDelete={handleDeleteJob}
                          />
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
    </Stack>
  );
}
