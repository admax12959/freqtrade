import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  ActionIcon,
  Alert,
  Badge,
  Button,
  Divider,
  Group,
  Loader,
  NumberInput,
  Paper,
  Select,
  SimpleGrid,
  Stack,
  Switch,
  TagsInput,
  Text,
  Textarea,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import {
  IconArrowDown,
  IconArrowUp,
  IconPlayerPlay,
  IconPlus,
  IconTrash,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type {
  ExchangeInfo,
  PairlistSpec,
  WhitelistResponse,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';

interface PairlistItem {
  id: string;
  method: string;
  params: Record<string, unknown>;
}

interface PairlistParamMeta {
  type?: string;
  default?: unknown;
  description?: string;
  options?: string[];
}

function getParamMetaMap(spec: PairlistSpec | undefined): Record<string, PairlistParamMeta> {
  if (!spec?.params || typeof spec.params !== 'object') {
    return {};
  }
  const out: Record<string, PairlistParamMeta> = {};
  for (const [k, v] of Object.entries(spec.params)) {
    if (v && typeof v === 'object') {
      out[k] = v as PairlistParamMeta;
    }
  }
  return out;
}

function defaultParamsFromSpec(spec: PairlistSpec): Record<string, unknown> {
  const out: Record<string, unknown> = {};
  for (const [k, meta] of Object.entries(getParamMetaMap(spec))) {
    if (meta.default !== undefined && meta.default !== null) {
      out[k] = meta.default;
    }
  }
  return out;
}

let itemIdCounter = 0;
function nextItemId(): string {
  itemIdCounter += 1;
  return `pl-${itemIdCounter}`;
}

function itemsToPayload(items: PairlistItem[]): Record<string, unknown>[] {
  return items.map((it) => ({
    method: it.method,
    ...it.params,
  }));
}

export interface PairlistEvalTabProps {
  botId: string;
  canRunWebserver: boolean;
  exchanges: ExchangeInfo[];
  defaultExchange?: string;
  defaultStakeCurrency?: string;
  defaultTradingMode?: string;
  defaultMarginMode?: string;
}

export function PairlistEvalTab({
  botId,
  canRunWebserver,
  exchanges,
  defaultExchange = '',
  defaultStakeCurrency = 'USDT',
  defaultTradingMode = 'spot',
  defaultMarginMode = '',
}: PairlistEvalTabProps) {
  const { t } = useTranslation('backtest');

  const [specs, setSpecs] = useState<PairlistSpec[]>([]);
  const [selectedHandler, setSelectedHandler] = useState<string | null>(null);
  const [chain, setChain] = useState<PairlistItem[]>([
    { id: nextItemId(), method: 'VolumePairList', params: { number_assets: 20, sort_key: 'quoteVolume' } },
  ]);
  const [jsonText, setJsonText] = useState<string>(() =>
    JSON.stringify(
      [{ method: 'VolumePairList', number_assets: 20, sort_key: 'quoteVolume' }],
      null,
      2,
    ),
  );
  const [jsonError, setJsonError] = useState<string | null>(null);

  const [blacklist, setBlacklist] = useState<string[]>([]);
  const [stakeCurrency, setStakeCurrency] = useState(defaultStakeCurrency || 'USDT');
  const [exchange, setExchange] = useState<string | null>(defaultExchange || null);
  const [tradingMode, setTradingMode] = useState<string>(defaultTradingMode || 'spot');
  const [marginMode, setMarginMode] = useState<string>(defaultMarginMode || '');

  const [jobId, setJobId] = useState<string | null>(null);
  const [evaluating, setEvaluating] = useState(false);
  const [evalError, setEvalError] = useState<string | null>(null);
  const [result, setResult] = useState<WhitelistResponse | null>(null);
  const [jsonDirty, setJsonDirty] = useState(false);

  const pollTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pollAbortRef = useRef<AbortController | null>(null);
  const pollFailCountRef = useRef(0);
  const touchedStakeRef = useRef(false);
  const touchedExchangeRef = useRef(false);
  const touchedTradingModeRef = useRef(false);
  const touchedMarginModeRef = useRef(false);

  useEffect(() => {
    if (!touchedStakeRef.current && defaultStakeCurrency) {
      setStakeCurrency(defaultStakeCurrency);
    }
  }, [defaultStakeCurrency]);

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

  useEffect(() => {
    if (!canRunWebserver) {
      return;
    }
    const token = resourceCoordinator.begin(`bt:pairlistsAvailable:${botId}`, botId);
    freqtradeApi
      .availablePairlists(botId, { signal: token.signal })
      .then((res) => {
        if (resourceCoordinator.isCurrent(token)) {
          setSpecs(res.pairlists ?? []);
        }
      })
      .catch(() => {
        // Silent fallback: users can still edit JSON directly
      });
    return () => {
      resourceCoordinator.abort(`bt:pairlistsAvailable:${botId}`);
      stopPolling();
    };
  }, [botId, canRunWebserver, stopPolling]);

  const specMap = useMemo(() => new Map(specs.map((s) => [s.name, s])), [specs]);

  const syncJsonFromChain = (nextChain: PairlistItem[]) => {
    setChain(nextChain);
    setJsonText(JSON.stringify(itemsToPayload(nextChain), null, 2));
    setJsonError(null);
    setJsonDirty(false);
  };

  const handleAddHandler = () => {
    if (!selectedHandler) {
      return;
    }
    const spec = specMap.get(selectedHandler);
    const nextItem: PairlistItem = {
      id: nextItemId(),
      method: selectedHandler,
      params: spec ? defaultParamsFromSpec(spec) : {},
    };
    syncJsonFromChain([...chain, nextItem]);
    setSelectedHandler(null);
  };

  const handleRemoveHandler = (id: string) => {
    syncJsonFromChain(chain.filter((it) => it.id !== id));
  };

  const handleMove = (index: number, delta: -1 | 1) => {
    const target = index + delta;
    if (target < 0 || target >= chain.length) {
      return;
    }
    const next = [...chain];
    const [moved] = next.splice(index, 1);
    next.splice(target, 0, moved);
    syncJsonFromChain(next);
  };

  const handleParamChange = (id: string, key: string, value: unknown) => {
    const next = chain.map((it) => {
      if (it.id !== id) {
        return it;
      }
      const nextParams = { ...it.params };
      if (value === undefined || value === null || value === '') {
        delete nextParams[key];
      } else {
        nextParams[key] = value;
      }
      return { ...it, params: nextParams };
    });
    syncJsonFromChain(next);
  };

  const parseJsonToChain = (): PairlistItem[] | null => {
    try {
      const parsed = JSON.parse(jsonText);
      if (
        !Array.isArray(parsed) ||
        parsed.some((row) => !row || typeof row !== 'object' || typeof row.method !== 'string')
      ) {
        setJsonError(t('pairlist.jsonInvalid'));
        return null;
      }
      const nextChain: PairlistItem[] = parsed.map((row: Record<string, unknown>) => {
        const { method, ...rest } = row;
        return {
          id: nextItemId(),
          method: String(method),
          params: rest,
        };
      });
      setChain(nextChain);
      setJsonError(null);
      setJsonDirty(false);
      return nextChain;
    } catch {
      setJsonError(t('pairlist.jsonInvalid'));
      return null;
    }
  };

  const handleApplyJson = () => {
    parseJsonToChain();
  };

  const pollEvaluation = useCallback(
    async (activeJobId: string) => {
      stopPolling();
      const controller = new AbortController();
      pollAbortRef.current = controller;
      try {
        const job = await freqtradeApi.backgroundJob(botId, activeJobId, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) {
          return;
        }
        pollFailCountRef.current = 0;
        if (job.running || job.status === 'pending') {
          pollTimerRef.current = setTimeout(() => {
            void pollEvaluation(activeJobId);
          }, 1000);
          return;
        }

        const evalRes = await freqtradeApi.getPairlistEvaluation(botId, activeJobId, {
          signal: controller.signal,
        });
        if (controller.signal.aborted) {
          return;
        }
        if (evalRes.error || evalRes.status === 'failed') {
          setEvalError(evalRes.error || job.error || 'Pairlist evaluation failed');
          setResult(null);
        } else {
          setResult(evalRes.result ?? null);
          setEvalError(null);
        }
        setEvaluating(false);
      } catch (err) {
        if (controller.signal.aborted) {
          return;
        }
        if (pollFailCountRef.current < 3) {
          pollFailCountRef.current += 1;
          pollTimerRef.current = setTimeout(() => {
            void pollEvaluation(activeJobId);
          }, 1500);
          return;
        }
        setEvalError(err instanceof Error ? err.message : String(err));
        setEvaluating(false);
      }
    },
    [botId, stopPolling],
  );

  // Recover active pairlist evaluation job on mount
  useEffect(() => {
    if (!canRunWebserver) {
      return;
    }
    const controller = new AbortController();
    freqtradeApi
      .backgroundJobs(botId, { signal: controller.signal })
      .then((jobs) => {
        if (controller.signal.aborted) {
          return;
        }
        const activeJob = jobs.find(
          (j) => j.job_category === 'pairlist' && (j.running || j.status === 'pending'),
        );
        if (activeJob) {
          setJobId(activeJob.job_id);
          setEvaluating(true);
          void pollEvaluation(activeJob.job_id);
        }
      })
      .catch(() => {
        // Silent fallback
      });
    return () => {
      controller.abort();
    };
  }, [botId, canRunWebserver, pollEvaluation]);

  const handleEvaluate = async () => {
    if (!canRunWebserver) {
      return;
    }
    let effectiveChain = chain;
    if (jsonDirty) {
      const parsed = parseJsonToChain();
      if (!parsed) {
        return;
      }
      effectiveChain = parsed;
    }
    if (effectiveChain.length === 0) {
      return;
    }
    setEvaluating(true);
    setEvalError(null);
    setResult(null);
    pollFailCountRef.current = 0;
    try {
      const started = await freqtradeApi.evaluatePairlists(botId, {
        pairlists: itemsToPayload(effectiveChain),
        blacklist,
        stake_currency: stakeCurrency.trim() || 'USDT',
        exchange: exchange || undefined,
        trading_mode: tradingMode || undefined,
        margin_mode: marginMode || undefined,
      });
      setJobId(started.job_id);
      pollTimerRef.current = setTimeout(() => {
        void pollEvaluation(started.job_id);
      }, 800);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setEvalError(msg);
      setEvaluating(false);
      notifications.show({
        color: 'red',
        title: t('common.errorTitle'),
        message: msg,
      });
    }
  };

  const handlerSelectData = useMemo(
    () =>
      specs.map((s) => ({
        value: s.name,
        label: `${s.name} (${s.is_pairlist_generator ? t('pairlist.generatorBadge') : t('pairlist.filterBadge')})`,
      })),
    [specs, t],
  );

  const exchangeOptions = useMemo(
    () => exchanges.map((ex) => ex.name).filter(Boolean),
    [exchanges],
  );

  return (
    <Stack gap="md">
      {/* Exchange & Context Bar */}
      <Paper withBorder p="md" radius="md">
        <Stack gap="sm">
          <Group justify="space-between" wrap="wrap">
            <Text fw={600} size="sm">
              {t('pairlist.builderTitle')}
            </Text>
            <Button
              size="sm"
              leftSection={<IconPlayerPlay size={15} />}
              onClick={() => void handleEvaluate()}
              loading={evaluating}
              disabled={!canRunWebserver || (chain.length === 0 && !jsonDirty)}
            >
              {t('pairlist.evaluateBtn')}
            </Button>
          </Group>

          <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm">
            <TextInput
              label={t('common.stakeCurrency')}
              value={stakeCurrency}
              onChange={(e) => {
                touchedStakeRef.current = true;
                setStakeCurrency(e.currentTarget.value);
              }}
              disabled={!canRunWebserver}
            />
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

          <TagsInput
            label={t('pairlist.blacklistLabel')}
            placeholder={t('pairlist.blacklistPlaceholder')}
            value={blacklist}
            onChange={setBlacklist}
            disabled={!canRunWebserver}
          />
        </Stack>
      </Paper>

      <SimpleGrid cols={{ base: 1, lg: 2 }} spacing="md">
        {/* Interactive Pipeline Builder */}
        <Paper withBorder p="md" radius="md">
          <Stack gap="sm">
            <Group align="flex-end" wrap="wrap">
              <Select
                label={t('pairlist.addHandler')}
                placeholder={t('pairlist.selectHandlerPlaceholder')}
                data={handlerSelectData}
                value={selectedHandler}
                onChange={setSelectedHandler}
                searchable
                clearable
                flex={1}
                miw={200}
                disabled={!canRunWebserver}
              />
              <Button
                size="sm"
                leftSection={<IconPlus size={14} />}
                onClick={handleAddHandler}
                disabled={!canRunWebserver || !selectedHandler}
              >
                {t('pairlist.addHandler')}
              </Button>
            </Group>

            {chain.length === 0 ? (
              <Text size="xs" c="dimmed" py="sm">
                {t('pairlist.emptyChain')}
              </Text>
            ) : (
              <Stack gap="xs">
                {chain.map((item, idx) => {
                  const spec = specMap.get(item.method);
                  const paramMeta = getParamMetaMap(spec);
                  const paramKeys = Array.from(
                    new Set([...Object.keys(paramMeta), ...Object.keys(item.params)]),
                  );
                  return (
                    <Paper key={item.id} withBorder p="sm" radius="sm">
                      <Stack gap="xs">
                        <Group justify="space-between" wrap="nowrap">
                          <Group gap="xs">
                            <Badge
                              size="xs"
                              variant="outline"
                              color="gray"
                              style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                            >
                              #{idx + 1}
                            </Badge>
                            <Text fw={600} size="sm">
                              {item.method}
                            </Text>
                            {spec ? (
                              <Badge
                                size="xs"
                                variant="light"
                                color={spec.is_pairlist_generator ? 'blue' : 'violet'}
                                style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                              >
                                {spec.is_pairlist_generator
                                  ? t('pairlist.generatorBadge')
                                  : t('pairlist.filterBadge')}
                              </Badge>
                            ) : null}
                          </Group>
                          <Group gap={4}>
                            <Tooltip label={t('pairlist.moveUp')}>
                              <ActionIcon
                                size="xs"
                                variant="subtle"
                                disabled={idx === 0}
                                onClick={() => handleMove(idx, -1)}
                                aria-label={t('pairlist.moveUp')}
                              >
                                <IconArrowUp size={14} />
                              </ActionIcon>
                            </Tooltip>
                            <Tooltip label={t('pairlist.moveDown')}>
                              <ActionIcon
                                size="xs"
                                variant="subtle"
                                disabled={idx === chain.length - 1}
                                onClick={() => handleMove(idx, 1)}
                                aria-label={t('pairlist.moveDown')}
                              >
                                <IconArrowDown size={14} />
                              </ActionIcon>
                            </Tooltip>
                            <Tooltip label={t('pairlist.removeHandler')}>
                              <ActionIcon
                                size="xs"
                                color="red"
                                variant="subtle"
                                onClick={() => handleRemoveHandler(item.id)}
                                aria-label={t('pairlist.removeHandler')}
                              >
                                <IconTrash size={14} />
                              </ActionIcon>
                            </Tooltip>
                          </Group>
                        </Group>

                        {spec?.description ? (
                          <Text size="xs" c="dimmed">
                            {spec.description}
                          </Text>
                        ) : null}

                        {paramKeys.length > 0 ? (
                          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
                            {paramKeys.map((pKey) => {
                              const meta = paramMeta[pKey];
                              const val = item.params[pKey];
                              if (meta?.type === 'boolean' || typeof val === 'boolean') {
                                return (
                                  <Switch
                                    key={pKey}
                                    size="xs"
                                    label={pKey}
                                    checked={Boolean(val)}
                                    onChange={(e) =>
                                      handleParamChange(item.id, pKey, e.currentTarget.checked)
                                    }
                                  />
                                );
                              }
                              if (meta?.type === 'option' && Array.isArray(meta.options)) {
                                const nonEmptyOpts = meta.options.filter((o) => o !== '');
                                return (
                                  <Select
                                    key={pKey}
                                    size="xs"
                                    label={pKey}
                                    data={nonEmptyOpts}
                                    value={typeof val === 'string' && val !== '' ? val : null}
                                    clearable
                                    onChange={(v) => handleParamChange(item.id, pKey, v ?? undefined)}
                                  />
                                );
                              }
                              if (meta?.type === 'number' || typeof val === 'number') {
                                return (
                                  <NumberInput
                                    key={pKey}
                                    size="xs"
                                    label={pKey}
                                    value={typeof val === 'number' ? val : ''}
                                    onChange={(v) =>
                                      handleParamChange(
                                        item.id,
                                        pKey,
                                        typeof v === 'number' ? v : undefined,
                                      )
                                    }
                                  />
                                );
                              }
                              if (Array.isArray(val) || meta?.type === 'list') {
                                const arrVal = Array.isArray(val) ? val.map(String) : [];
                                return (
                                  <TagsInput
                                    key={pKey}
                                    size="xs"
                                    label={pKey}
                                    value={arrVal}
                                    onChange={(tags) => handleParamChange(item.id, pKey, tags)}
                                  />
                                );
                              }
                              return (
                                <TextInput
                                  key={pKey}
                                  size="xs"
                                  label={pKey}
                                  value={val !== undefined && val !== null ? String(val) : ''}
                                  onChange={(e) =>
                                    handleParamChange(item.id, pKey, e.currentTarget.value)
                                  }
                                />
                              );
                            })}
                          </SimpleGrid>
                        ) : null}
                      </Stack>
                    </Paper>
                  );
                })}
              </Stack>
            )}
          </Stack>
        </Paper>

        {/* JSON Editor & Evaluation Result */}
        <Stack gap="md">
          <Paper withBorder p="md" radius="md">
            <Stack gap="xs">
              <Group justify="space-between">
                <Text fw={600} size="sm">
                  {t('pairlist.jsonEditorTitle')}
                </Text>
                <Button size="xs" variant="light" onClick={handleApplyJson}>
                  {t('pairlist.applyJson')}
                </Button>
              </Group>
              <Textarea
                autosize
                minRows={8}
                maxRows={16}
                ff="monospace"
                value={jsonText}
                onChange={(e) => {
                  setJsonText(e.currentTarget.value);
                  setJsonDirty(true);
                }}
              />
              {jsonError ? (
                <Alert color="red" variant="light">
                  {jsonError}
                </Alert>
              ) : null}
            </Stack>
          </Paper>

          <Paper withBorder p="md" radius="md">
            <Stack gap="sm">
              <Group justify="space-between">
                <Text fw={600} size="sm">
                  {t('pairlist.resultTitle')}
                </Text>
                {result ? (
                  <Badge
                    color="teal"
                    variant="light"
                    style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                  >
                    {t('pairlist.resultCount', { count: result.length })}
                  </Badge>
                ) : null}
              </Group>

              {evaluating && jobId ? (
                <Alert color="blue" variant="light" icon={<Loader size={16} />}>
                  <Text size="xs">{t('pairlist.evaluating', { jobId })}</Text>
                </Alert>
              ) : null}

              {evalError ? (
                <Alert color="red" variant="light" title={t('common.errorTitle')}>
                  {evalError}
                </Alert>
              ) : null}

              {result ? (
                <Stack gap="xs">
                  {result.method && result.method.length > 0 ? (
                    <Group gap="xs" wrap="wrap">
                      <Text size="xs" c="dimmed">
                        {t('pairlist.resultMethods')}:
                      </Text>
                      {result.method.map((m, i) => (
                        <Badge
                          key={`${m}-${i}`}
                          size="xs"
                          variant="outline"
                          color="gray"
                          style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                        >
                          {m}
                        </Badge>
                      ))}
                    </Group>
                  ) : null}
                  <Divider />
                  {result.whitelist.length === 0 ? (
                    <Text size="xs" c="dimmed">
                      {t('pairlist.resultEmptyWhitelist')}
                    </Text>
                  ) : (
                    <Group gap="xs" wrap="wrap">
                      {result.whitelist.map((pair) => (
                        <Badge
                          key={pair}
                          size="sm"
                          variant="light"
                          color="blue"
                          style={{ whiteSpace: 'nowrap', flexShrink: 0 }}
                        >
                          {pair}
                        </Badge>
                      ))}
                    </Group>
                  )}
                </Stack>
              ) : !evaluating ? (
                <Text size="xs" c="dimmed">
                  {t('pairlist.resultEmpty')}
                </Text>
              ) : null}
            </Stack>
          </Paper>
        </Stack>
      </SimpleGrid>
    </Stack>
  );
}
