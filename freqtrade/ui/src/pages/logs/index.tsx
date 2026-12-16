import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Card,
  Collapse,
  CopyButton,
  Group,
  SegmentedControl,
  Select,
  Skeleton,
  Stack,
  Switch,
  Table,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import {
  IconAlertCircle,
  IconCheck,
  IconChevronDown,
  IconChevronUp,
  IconCopy,
  IconPlayerPause,
  IconPlayerPlay,
  IconRefresh,
  IconSearch,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { ApiError } from '@/core/api/client';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';
import { useUiStore } from '@/store/uiStore';

type LogLevelFilter = 'ALL' | 'ERROR' | 'WARNING' | 'INFO' | 'DEBUG';

interface ParsedLogEntry {
  key: string;
  datetime: string;
  timestamp: number;
  logger: string;
  level: string;
  message: string;
  isExpandable: boolean;
  firstLine: string;
}

const LOG_RESOURCE_KEY = 'ops:logs';

function resolveLevelBadgeColor(level: string): string {
  const upper = level.toUpperCase();
  if (upper === 'ERROR' || upper === 'CRITICAL' || upper === 'FATAL') {
    return 'red';
  }
  if (upper === 'WARNING' || upper === 'WARN') {
    return 'yellow';
  }
  if (upper === 'INFO') {
    return 'blue';
  }
  return 'gray';
}

function matchesLevelFilter(level: string, filter: LogLevelFilter): boolean {
  if (filter === 'ALL') {
    return true;
  }
  const upper = level.toUpperCase();
  if (filter === 'ERROR') {
    return upper === 'ERROR' || upper === 'CRITICAL' || upper === 'FATAL';
  }
  if (filter === 'WARNING') {
    return upper === 'WARNING' || upper === 'WARN';
  }
  return upper === filter;
}

export function LogsPage() {
  const { t } = useTranslation('ops');
  const { t: tCommon } = useTranslation('common');

  const activeBotId = useBotStore((s) => s.activeBotId);
  const autoRefreshMs = useUiStore((s) => s.autoRefreshMs);

  const [limit, setLimit] = useState<string>('200');
  const [levelFilter, setLevelFilter] = useState<LogLevelFilter>('ALL');
  const [search, setSearch] = useState('');
  const [liveRefresh, setLiveRefresh] = useState(true);

  const [rawLogs, setRawLogs] = useState<[string, number, string, string, string][]>([]);
  const [serverLogCount, setServerLogCount] = useState(0);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [isFetching, setIsFetching] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [expandedKeys, setExpandedKeys] = useState<Record<string, boolean>>({});

  const mountedRef = useRef(true);
  const showSkeleton = useDelayedBusy(isFetching && !hasLoaded);

  const fetchLogs = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    const parsedLimit = Number.parseInt(limit, 10) || 200;
    setIsFetching(true);
    try {
      await resourceCoordinator.run(
        LOG_RESOURCE_KEY,
        activeBotId,
        (signal) => freqtradeApi.logs(activeBotId, parsedLimit, { signal }),
        (res) => {
          if (!mountedRef.current) {
            return;
          }
          setRawLogs(res.logs ?? []);
          setServerLogCount(res.log_count ?? res.logs?.length ?? 0);
          setHasLoaded(true);
          setError(null);
        },
        () => useBotStore.getState().activeBotId,
      );
    } catch (err) {
      if (err instanceof ApiError && err.isAbort) {
        return;
      }
      if (!mountedRef.current) {
        return;
      }
      setError(err instanceof Error ? err.message : t('logs.fetchError'));
    } finally {
      if (mountedRef.current) {
        setIsFetching(false);
      }
    }
  }, [activeBotId, limit, t]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resourceCoordinator.abort(LOG_RESOURCE_KEY);
    };
  }, []);

  // Reset and fetch whenever bot or limit changes
  useEffect(() => {
    setRawLogs([]);
    setServerLogCount(0);
    setHasLoaded(false);
    setError(null);
    setExpandedKeys({});
    if (activeBotId) {
      void fetchLogs();
    } else {
      resourceCoordinator.abort(LOG_RESOURCE_KEY);
    }
  }, [activeBotId, limit, fetchLogs]);

  // Bounded live auto-refresh timer with deterministic cleanup
  useEffect(() => {
    if (!activeBotId || !liveRefresh) {
      return;
    }
    const interval = setInterval(() => {
      void fetchLogs();
    }, Math.max(2_000, autoRefreshMs));
    return () => clearInterval(interval);
  }, [activeBotId, liveRefresh, autoRefreshMs, fetchLogs]);

  const parsedEntries = useMemo<ParsedLogEntry[]>(() => {
    // Show newest entries first while keeping deterministic row keys across sliding-window polls
    const seenCounts = new Map<string, number>();
    const entries: ParsedLogEntry[] = [];
    for (let i = rawLogs.length - 1; i >= 0; i -= 1) {
      const [datetime, timestamp, logger, level, message] = rawLogs[i];
      const msg = typeof message === 'string' ? message : String(message ?? '');
      const nlIdx = msg.indexOf('\n');
      const isExpandable = nlIdx !== -1 || msg.length > 140;
      const firstLine = nlIdx !== -1 ? msg.slice(0, nlIdx) : msg;
      const baseKey = `${timestamp}-${logger}-${msg.slice(0, 40)}`;
      const occ = seenCounts.get(baseKey) ?? 0;
      seenCounts.set(baseKey, occ + 1);
      entries.push({
        key: `${baseKey}-${occ}`,
        datetime: String(datetime ?? ''),
        timestamp: Number(timestamp ?? 0),
        logger: String(logger ?? ''),
        level: String(level ?? 'INFO'),
        message: msg,
        isExpandable,
        firstLine,
      });
    }
    return entries;
  }, [rawLogs]);

  const filteredEntries = useMemo(() => {
    const query = search.trim().toLowerCase();
    return parsedEntries.filter((entry) => {
      if (!matchesLevelFilter(entry.level, levelFilter)) {
        return false;
      }
      if (!query) {
        return true;
      }
      return (
        entry.message.toLowerCase().includes(query) ||
        entry.logger.toLowerCase().includes(query) ||
        entry.datetime.toLowerCase().includes(query)
      );
    });
  }, [parsedEntries, levelFilter, search]);

  const copyPayload = useMemo(
    () =>
      filteredEntries
        .map((e) => `[${e.datetime}] [${e.level}] ${e.logger}: ${e.message}`)
        .join('\n'),
    [filteredEntries],
  );

  const toggleExpand = (key: string) => {
    setExpandedKeys((prev) => ({ ...prev, [key]: !prev[key] }));
  };

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light" icon={<IconAlertCircle size={18} />}>
        {t('logs.noBot')}
      </Alert>
    );
  }

  return (
    <Stack gap="md">
      <Group justify="space-between" align="center" wrap="wrap" gap="sm">
        <Group gap="xs">
          <Title order={3}>{t('logs.title')}</Title>
          <Badge
            size="sm"
            variant="light"
            color={liveRefresh ? 'green' : 'gray'}
            leftSection={liveRefresh ? <IconPlayerPlay size={12} /> : <IconPlayerPause size={12} />}
          >
            {liveRefresh ? t('logs.liveBadge') : t('logs.pausedBadge')}
          </Badge>
        </Group>

        <Group gap="xs" wrap="wrap">
          <Switch
            label={t('logs.autoRefresh')}
            checked={liveRefresh}
            onChange={(e) => setLiveRefresh(e.currentTarget.checked)}
          />
          <CopyButton value={copyPayload} timeout={1500}>
            {({ copied, copy }) => (
              <Button
                size="xs"
                variant="default"
                disabled={filteredEntries.length === 0}
                color={copied ? 'teal' : undefined}
                leftSection={copied ? <IconCheck size={14} /> : <IconCopy size={14} />}
                onClick={copy}
              >
                {copied ? t('logs.copied') : t('logs.copyFiltered')}
              </Button>
            )}
          </CopyButton>
          <Button
            size="xs"
            variant="light"
            loading={isFetching && hasLoaded}
            leftSection={<IconRefresh size={14} />}
            onClick={() => void fetchLogs()}
          >
            {t('logs.refresh')}
          </Button>
        </Group>
      </Group>

      <Card withBorder radius="md" p="sm">
        <Stack gap="sm">
          <Group justify="space-between" align="flex-end" wrap="wrap" gap="sm">
            <SegmentedControl
              size="xs"
              aria-label={t('logs.levelFilter')}
              value={levelFilter}
              onChange={(v) => setLevelFilter(v as LogLevelFilter)}
              data={[
                { label: t('logs.levels.ALL'), value: 'ALL' },
                { label: t('logs.levels.ERROR'), value: 'ERROR' },
                { label: t('logs.levels.WARNING'), value: 'WARNING' },
                { label: t('logs.levels.INFO'), value: 'INFO' },
                { label: t('logs.levels.DEBUG'), value: 'DEBUG' },
              ]}
            />

            <Group gap="xs" wrap="wrap" style={{ flex: 1, justifyContent: 'flex-end' }}>
              <TextInput
                size="xs"
                placeholder={t('logs.searchPlaceholder')}
                leftSection={<IconSearch size={14} />}
                value={search}
                onChange={(e) => setSearch(e.currentTarget.value)}
                miw={240}
                style={{ flex: '1 1 240px', maxWidth: 420 }}
              />
              <Select
                size="xs"
                aria-label={t('logs.limitLabel')}
                value={limit}
                onChange={(v) => {
                  if (v) {
                    setLimit(v);
                  }
                }}
                allowDeselect={false}
                w={110}
                data={[
                  { label: '50', value: '50' },
                  { label: '200', value: '200' },
                  { label: '500', value: '500' },
                ]}
              />
            </Group>
          </Group>

          <Text size="xs" c="dimmed">
            {t('logs.countSummary', {
              shown: filteredEntries.length,
              total: parsedEntries.length,
              totalServer: serverLogCount,
            })}
          </Text>
        </Stack>
      </Card>

      {error ? (
        <Alert
          color="red"
          variant="light"
          title={t('logs.fetchError')}
          icon={<IconAlertCircle size={18} />}
        >
          <Group justify="space-between" align="center">
            <Text size="sm">{error}</Text>
            <Button size="xs" variant="light" color="red" onClick={() => void fetchLogs()}>
              {tCommon('app.retry')}
            </Button>
          </Group>
        </Alert>
      ) : null}

      <Card withBorder radius="md" p={0}>
        {showSkeleton ? (
          <Stack p="md" gap="xs">
            <Skeleton height={28} radius="sm" />
            <Skeleton height={28} radius="sm" />
            <Skeleton height={28} radius="sm" />
            <Skeleton height={28} radius="sm" />
            <Skeleton height={28} radius="sm" />
          </Stack>
        ) : filteredEntries.length === 0 ? (
          <Text size="sm" c="dimmed" ta="center" py="xl">
            {t('logs.empty')}
          </Text>
        ) : (
          <Table.ScrollContainer minWidth={760}>
            <Table striped highlightOnHover verticalSpacing="xs">
              <Table.Thead>
                <Table.Tr>
                  <Table.Th w={170}>{t('logs.columns.time')}</Table.Th>
                  <Table.Th w={100}>{t('logs.columns.level')}</Table.Th>
                  <Table.Th w={210}>{t('logs.columns.logger')}</Table.Th>
                  <Table.Th>{t('logs.columns.message')}</Table.Th>
                  <Table.Th w={48} />
                </Table.Tr>
              </Table.Thead>
              <Table.Tbody>
                {filteredEntries.map((entry) => {
                  const isOpen = Boolean(expandedKeys[entry.key]);
                  return (
                    <Table.Tr key={entry.key}>
                      <Table.Td style={{ verticalAlign: 'top' }}>
                        <Text size="xs" ff="monospace" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
                          {entry.datetime}
                        </Text>
                      </Table.Td>
                      <Table.Td style={{ verticalAlign: 'top' }}>
                        <Badge
                          size="xs"
                          variant="light"
                          color={resolveLevelBadgeColor(entry.level)}
                        >
                          {entry.level}
                        </Badge>
                      </Table.Td>
                      <Table.Td style={{ verticalAlign: 'top' }}>
                        <Tooltip label={entry.logger} openDelay={350}>
                          <Text size="xs" ff="monospace" truncate maw={200}>
                            {entry.logger}
                          </Text>
                        </Tooltip>
                      </Table.Td>
                      <Table.Td style={{ verticalAlign: 'top' }}>
                        <Stack gap="xs" miw={0}>
                          <Text
                            size="xs"
                            ff="monospace"
                            lineClamp={isOpen ? undefined : 2}
                            style={{ overflowWrap: 'anywhere' }}
                          >
                            {entry.isExpandable && !isOpen ? entry.firstLine : entry.message}
                          </Text>
                          {entry.isExpandable ? (
                            <Collapse in={isOpen}>
                              <CodeHighlight
                                code={entry.message}
                                language="python"
                                withBorder
                                radius="sm"
                                withCopyButton
                              />
                            </Collapse>
                          ) : null}
                        </Stack>
                      </Table.Td>
                      <Table.Td style={{ verticalAlign: 'top' }}>
                        {entry.isExpandable ? (
                          <Tooltip label={isOpen ? t('logs.collapseDetail') : t('logs.expandDetail')}>
                            <ActionIcon
                              size="sm"
                              variant="subtle"
                              aria-label={isOpen ? t('logs.collapseDetail') : t('logs.expandDetail')}
                              onClick={() => toggleExpand(entry.key)}
                            >
                              {isOpen ? <IconChevronUp size={14} /> : <IconChevronDown size={14} />}
                            </ActionIcon>
                          </Tooltip>
                        ) : null}
                      </Table.Td>
                    </Table.Tr>
                  );
                })}
              </Table.Tbody>
            </Table>
          </Table.ScrollContainer>
        )}
      </Card>
    </Stack>
  );
}
