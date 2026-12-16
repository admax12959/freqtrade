import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { CodeHighlight } from '@mantine/code-highlight';
import dayjs from 'dayjs';
import {
  Alert,
  Badge,
  Button,
  Card,
  Divider,
  Group,
  Progress,
  SimpleGrid,
  Skeleton,
  Stack,
  Text,
  Title,
} from '@mantine/core';
import { IconAlertCircle, IconRefresh } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { ApiError } from '@/core/api/client';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { HealthResponse, ShowConfig, SysInfo } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useDelayedBusy } from '@/core/timing/useDelayedBusy';
import { useBotStore } from '@/store/botStore';

const SYS_RESOURCE_KEY = 'ops:system';
const SENSITIVE_KEY_PATTERN = /password|secret|token|api_?key|private_?key|passphrase/i;

function sanitizeValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map(sanitizeValue);
  }
  if (value && typeof value === 'object') {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      out[k] = SENSITIVE_KEY_PATTERN.test(k) ? '[REDACTED]' : sanitizeValue(v);
    }
    return out;
  }
  return value;
}

function progressColor(pct: number): string {
  if (pct >= 85) {
    return 'red';
  }
  if (pct >= 65) {
    return 'yellow';
  }
  return 'teal';
}

export function SystemInfoTab() {
  const { t } = useTranslation('ops');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const runtime = useBotStore((s) => (s.activeBotId ? s.runtimeByBot[s.activeBotId] : undefined));

  const [config, setConfig] = useState<ShowConfig | null>(null);
  const [sysinfo, setSysinfo] = useState<SysInfo | null>(null);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [uiVersion, setUiVersion] = useState<string | null>(null);
  const [hasLoaded, setHasLoaded] = useState(false);
  const [isFetching, setIsFetching] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const mountedRef = useRef(true);
  const showSkeleton = useDelayedBusy(isFetching && !hasLoaded);

  const fetchSystemData = useCallback(async () => {
    if (!activeBotId) {
      return;
    }
    setIsFetching(true);
    try {
      await resourceCoordinator.run(
        SYS_RESOURCE_KEY,
        activeBotId,
        async (signal) => {
          const isWebserver =
            useBotStore.getState().runtimeByBot[activeBotId]?.runMode === 'webserver';
          const [cfgRes, sysRes, uiVerRes, healthRes] = await Promise.allSettled([
            freqtradeApi.showConfig(activeBotId, { signal }),
            freqtradeApi.sysinfo(activeBotId, { signal }),
            freqtradeApi.uiVersion(activeBotId, { signal }),
            isWebserver
              ? Promise.resolve(null)
              : freqtradeApi.health(activeBotId, { signal }),
          ]);
          return { cfgRes, sysRes, uiVerRes, healthRes };
        },
        ({ cfgRes, sysRes, uiVerRes, healthRes }) => {
          if (!mountedRef.current) {
            return;
          }
          const errors: string[] = [];
          if (cfgRes.status === 'fulfilled') {
            setConfig(cfgRes.value);
          } else if (!(cfgRes.reason instanceof ApiError && cfgRes.reason.isAbort)) {
            errors.push(
              cfgRes.reason instanceof Error ? cfgRes.reason.message : 'show_config failed',
            );
          }

          if (sysRes.status === 'fulfilled') {
            setSysinfo(sysRes.value);
          } else {
            setSysinfo(null);
          }

          if (uiVerRes.status === 'fulfilled') {
            setUiVersion(uiVerRes.value.version);
          }

          if (healthRes.status === 'fulfilled') {
            setHealth(healthRes.value);
          } else {
            setHealth(null);
          }

          setHasLoaded(true);
          setError(errors.length > 0 ? errors.join('; ') : null);
        },
        () => useBotStore.getState().activeBotId,
      );
    } catch (err) {
      if (err instanceof ApiError && err.isAbort) {
        return;
      }
      if (mountedRef.current) {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      if (mountedRef.current) {
        setIsFetching(false);
      }
    }
  }, [activeBotId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      resourceCoordinator.abort(SYS_RESOURCE_KEY);
    };
  }, []);

  useEffect(() => {
    const initialRt = activeBotId ? useBotStore.getState().runtimeByBot[activeBotId] : undefined;
    setConfig(initialRt?.showConfig ?? null);
    setSysinfo(null);
    setHealth(null);
    setUiVersion(initialRt?.uiVersion ?? null);
    setHasLoaded(Boolean(initialRt?.showConfig));
    setError(null);
    if (activeBotId) {
      void fetchSystemData();
    } else {
      resourceCoordinator.abort(SYS_RESOURCE_KEY);
    }
  }, [activeBotId, fetchSystemData]);

  const sanitizedJson = useMemo(() => {
    if (!config) {
      return '';
    }
    return JSON.stringify(sanitizeValue(config), null, 2);
  }, [config]);

  if (!activeBotId) {
    return (
      <Alert color="blue" variant="light" icon={<IconAlertCircle size={18} />}>
        {t('settings.system.noBot')}
      </Alert>
    );
  }

  return (
    <Stack gap="md">
      <Group justify="space-between" align="center">
        <Title order={5}>{t('settings.system.configCardTitle')}</Title>
        <Button
          size="xs"
          variant="light"
          loading={isFetching}
          leftSection={<IconRefresh size={14} />}
          onClick={() => void fetchSystemData()}
        >
          {t('settings.system.refresh')}
        </Button>
      </Group>

      {error ? (
        <Alert
          color="yellow"
          variant="light"
          title={t('settings.system.partialError')}
          icon={<IconAlertCircle size={18} />}
        >
          {error}
        </Alert>
      ) : null}

      {showSkeleton ? (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
          <Skeleton height={84} radius="md" />
          <Skeleton height={84} radius="md" />
          <Skeleton height={84} radius="md" />
          <Skeleton height={84} radius="md" />
        </SimpleGrid>
      ) : config ? (
        <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.botVersion')}
            </Text>
            <Text fw={600} ff="monospace" size="sm" mt={4}>
              {config.version || '—'}
            </Text>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.uiVersion')}
            </Text>
            <Text fw={600} ff="monospace" size="sm" mt={4}>
              {uiVersion || runtime?.uiVersion || '—'}
            </Text>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.runmode')}
            </Text>
            <Group gap="xs" mt={4}>
              <Badge size="sm" color={config.dry_run ? 'blue' : 'red'} variant="light">
                {config.runmode || '—'}
              </Badge>
              {config.state ? (
                <Badge size="sm" variant="outline" color="gray">
                  {config.state}
                </Badge>
              ) : null}
            </Group>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.tradingMode')}
            </Text>
            <Text fw={600} size="sm" mt={4}>
              {config.trading_mode} / {config.margin_mode || '—'}
            </Text>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.exchangeStrategy')}
            </Text>
            <Text fw={600} size="sm" mt={4} truncate>
              {config.exchange} · {config.strategy || '—'}
            </Text>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.timeframeStake')}
            </Text>
            <Text fw={600} size="sm" mt={4}>
              {config.timeframe || '—'} · {config.stake_currency}
            </Text>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.stoploss')}
            </Text>
            <Group gap="xs" mt={4}>
              <Text fw={600} ff="monospace" size="sm">
                {formatNullablePercent(config.stoploss, { isRatio: true })}
              </Text>
              <Badge
                size="xs"
                variant="light"
                color={config.stoploss_on_exchange ? 'teal' : 'gray'}
              >
                {t('settings.system.stoplossOnExchange')}:{' '}
                {config.stoploss_on_exchange
                  ? t('settings.system.enabled')
                  : t('settings.system.disabled')}
              </Badge>
            </Group>
          </Card>

          <Card withBorder radius="md" p="sm">
            <Text size="xs" c="dimmed">
              {t('settings.system.minimalRoi')}
            </Text>
            <Text fw={500} ff="monospace" size="xs" mt={4} truncate>
              {JSON.stringify(config.minimal_roi ?? {})}
            </Text>
          </Card>
        </SimpleGrid>
      ) : null}

      {config?.order_types ? (
        <Card withBorder radius="md" p="md">
          <Stack gap="xs">
            <Text size="sm" fw={600}>
              {t('settings.system.orderTypes')}
            </Text>
            <Group gap="xs" wrap="wrap">
              {Object.entries(config.order_types).map(([key, val]) => (
                <Badge key={key} variant="light" color="gray" size="sm">
                  {key}: {String(val)}
                </Badge>
              ))}
            </Group>
          </Stack>
        </Card>
      ) : null}

      {health ? (
        <Card withBorder radius="md" p="md">
          <Stack gap="sm">
            <Title order={5}>{t('settings.system.healthTitle')}</Title>
            <SimpleGrid cols={{ base: 1, sm: 3 }} spacing="sm">
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('settings.system.lastProcess')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {health.last_process_ts
                    ? dayjs(health.last_process_ts * 1000).format('YYYY-MM-DD HH:mm:ss')
                    : health.last_process || '—'}
                </Text>
              </Stack>
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('settings.system.botStart')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {health.bot_start_ts
                    ? dayjs(health.bot_start_ts * 1000).format('YYYY-MM-DD HH:mm:ss')
                    : health.bot_start || '—'}
                </Text>
              </Stack>
              <Stack gap={2}>
                <Text size="xs" c="dimmed">
                  {t('settings.system.botStartup')}
                </Text>
                <Text size="sm" fw={600} ff="monospace">
                  {health.bot_startup_ts
                    ? dayjs(health.bot_startup_ts * 1000).format('YYYY-MM-DD HH:mm:ss')
                    : health.bot_startup || '—'}
                </Text>
              </Stack>
            </SimpleGrid>
          </Stack>
        </Card>
      ) : null}

      <Card withBorder radius="md" p="md">
        <Stack gap="md">
          <Group justify="space-between" align="center" wrap="wrap" gap="xs">
            <Title order={5}>{t('settings.system.sysinfoCardTitle')}</Title>
            {sysinfo ? (
              <Group gap="xs" wrap="wrap">
                <Badge variant="light" color="blue">
                  {t('settings.system.cpuCores', { count: sysinfo.cpu_count })}
                </Badge>
                {sysinfo.cpu_load_avg ? (
                  <Badge variant="outline" color="gray">
                    {t('settings.system.loadAvg')}:{' '}
                    {formatNullableNumber(sysinfo.cpu_load_avg['1m'], 2)} /{' '}
                    {formatNullableNumber(sysinfo.cpu_load_avg['5m'], 2)} /{' '}
                    {formatNullableNumber(sysinfo.cpu_load_avg['15m'], 2)}
                  </Badge>
                ) : null}
              </Group>
            ) : null}
          </Group>

          {!sysinfo ? (
            <Text size="sm" c="dimmed">
              {t('settings.system.sysinfoUnavailable')}
            </Text>
          ) : (
            <Stack gap="md">
              <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="md">
                <Stack gap={6}>
                  <Group justify="space-between">
                    <Text size="sm" fw={500}>
                      {t('settings.system.cpuAvg')}
                    </Text>
                    <Text size="sm" ff="monospace" fw={600}>
                      {formatNullablePercent(sysinfo.cpu_avg, { decimals: 1 })}
                    </Text>
                  </Group>
                  <Progress
                    value={Math.min(100, Math.max(0, sysinfo.cpu_avg ?? 0))}
                    color={progressColor(sysinfo.cpu_avg ?? 0)}
                    size="lg"
                    radius="sm"
                  />
                </Stack>

                <Stack gap={6}>
                  <Group justify="space-between">
                    <Text size="sm" fw={500}>
                      {t('settings.system.ramPct')}
                    </Text>
                    <Text size="sm" ff="monospace" fw={600}>
                      {formatNullablePercent(sysinfo.ram_pct, { decimals: 1 })}
                    </Text>
                  </Group>
                  <Progress
                    value={Math.min(100, Math.max(0, sysinfo.ram_pct ?? 0))}
                    color={progressColor(sysinfo.ram_pct ?? 0)}
                    size="lg"
                    radius="sm"
                  />
                </Stack>
              </SimpleGrid>

              {sysinfo.cpu_load && sysinfo.cpu_load.length > 0 ? (
                <>
                  <Divider />
                  <SimpleGrid cols={{ base: 2, sm: 4, md: 6 }} spacing="xs">
                    {sysinfo.cpu_load.map((core) => (
                      <Stack key={core.cpu} gap={4}>
                        <Group justify="space-between">
                          <Text size="xs" c="dimmed">
                            {t('settings.system.coreLabel', { index: core.cpu })}
                          </Text>
                          <Text size="xs" ff="monospace">
                            {formatNullablePercent(core.pct, { decimals: 0 })}
                          </Text>
                        </Group>
                        <Progress
                          value={Math.min(100, Math.max(0, core.pct))}
                          color={progressColor(core.pct)}
                          size="sm"
                          radius="sm"
                        />
                      </Stack>
                    ))}
                  </SimpleGrid>
                </>
              ) : null}
            </Stack>
          )}
        </Stack>
      </Card>

      {sanitizedJson ? (
        <Card withBorder radius="md" p="md">
          <Stack gap="sm">
            <Title order={5}>{t('settings.system.rawConfigTitle')}</Title>
            <CodeHighlight
              code={sanitizedJson}
              language="json"
              withBorder
              radius="sm"
              withExpandButton
              defaultExpanded={false}
              maxCollapsedHeight={280}
            />
          </Stack>
        </Card>
      ) : null}
    </Stack>
  );
}
