import { useEffect, useId, useMemo, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  Group,
  Loader,
  MultiSelect,
  NumberInput,
  SegmentedControl,
  Stack,
  Table,
  Text,
  UnstyledButton,
} from '@mantine/core';
import { useDebouncedValue } from '@mantine/hooks';
import { IconArrowDown, IconArrowUp } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type {
  WickHistoryItem,
  WickHistoryResponse,
  WickLlmAnalysis,
  WickRegime,
} from '@/core/api/wickTypes';
import { fmtNumber, fmtPercent } from '../format';
import { DEFAULT_SYMBOLS, formatTs } from './recordsFormat';
import { WickHistoryAnalytics } from './WickHistoryAnalytics';
import { WickLlmAnalystPanel } from './WickLlmAnalystPanel';
import { WickReplayDrawer } from './WickReplayDrawer';

const REGIME_BADGE: Record<WickRegime, string> = {
  MARKET_PANIC_LIQUIDITY: 'blue',
  ISOLATED_WICK: 'orange',
  ADVERSE_TREND_REGIME: 'red',
};

/** Filter strength presets; dropPct is in percent, z is a multiple of normal volatility. */
export const HISTORY_PRESETS = {
  common: { dropPct: 0.15, z: 2 },
  deep: { dropPct: 0.5, z: 3 },
  extreme: { dropPct: 1, z: 5 },
} as const;
type PresetKey = keyof typeof HISTORY_PRESETS;
type PresetChoice = PresetKey | 'custom';

export const HISTORY_DEBOUNCE_MS = 300;
/**
 * Skip layout and paint of the offscreen table. `contain` is the fallback where
 * content-visibility is unsupported; where it is supported it adds nothing new.
 * Never use on a region that holds an ECharts canvas.
 */
const DEFERRED_STYLE = {
  contentVisibility: 'auto',
  containIntrinsicSize: 'auto 480px',
  contain: 'layout style paint',
} as const;
const HISTORY_LIMIT = 120;

export type HistorySortKey = 'time' | 'drop' | 'z' | 'pnl';
type SortDir = 'asc' | 'desc';

const SORT_VALUE: Record<HistorySortKey, (it: WickHistoryItem) => number> = {
  time: (it) => it.ts_ms,
  drop: (it) => it.drawdown,
  z: (it) => it.z_score,
  pnl: (it) => it.shadow_pnl_bps,
};

/** Pure, stable sort: ties fall back to id so the order never flickers between renders. */
export function sortHistoryItems(
  items: readonly WickHistoryItem[],
  key: HistorySortKey,
  dir: SortDir,
): WickHistoryItem[] {
  const value = SORT_VALUE[key];
  const sign = dir === 'asc' ? 1 : -1;
  return [...items].sort((a, b) => {
    const d = value(a) - value(b);
    if (d !== 0) return sign * d;
    return a.id < b.id ? -1 : a.id > b.id ? 1 : 0;
  });
}

interface HistoryQuery {
  symbols: string[];
  hours: number;
  minDd: number;
  minZ: number;
}

interface HistoryState {
  data: WickHistoryResponse | null;
  loading: boolean;
  error: string | null;
}

/**
 * One request per (query, reload) pair. A newer request aborts the older one, and a late
 * response from an aborted request is dropped even if the transport ignores the signal.
 */
function useHistoryWicks(botId: string, query: HistoryQuery, reloadTick: number): HistoryState {
  const [state, setState] = useState<HistoryState>({ data: null, loading: true, error: null });

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    setState((s) => ({ ...s, loading: true, error: null }));
    wickApi
      .getHistoryWicks(
        botId,
        {
          symbol: query.symbols.length > 0 ? query.symbols : undefined,
          ...(query.hours !== 24 ? { hours: query.hours } : {}),
          min_dd: query.minDd,
          min_z: query.minZ,
          limit: HISTORY_LIMIT,
        },
        { signal },
      )
      .then((data) => {
        if (signal.aborted) return;
        setState({ data, loading: false, error: null });
      })
      .catch((err: unknown) => {
        if (signal.aborted || isAbortError(err)) return;
        setState((s) => ({
          ...s,
          loading: false,
          error: err instanceof Error ? err.message : String(err),
        }));
      });
    return () => controller.abort();
  }, [botId, query, reloadTick]);

  return state;
}

interface SortThProps {
  label: string;
  sortKey: HistorySortKey;
  active: HistorySortKey;
  dir: SortDir;
  onSort: (key: HistorySortKey) => void;
  align?: 'left' | 'right';
}

function SortTh({ label, sortKey, active, dir, onSort, align = 'left' }: SortThProps) {
  const isActive = active === sortKey;
  const Arrow = dir === 'asc' ? IconArrowUp : IconArrowDown;
  return (
    <Table.Th
      scope="col"
      ta={align}
      aria-sort={isActive ? (dir === 'asc' ? 'ascending' : 'descending') : 'none'}
    >
      <UnstyledButton
        onClick={() => onSort(sortKey)}
        data-testid={`wick-history-sort-${sortKey}`}
        fz="inherit"
        fw="inherit"
        style={{ display: 'inline-flex', alignItems: 'center', gap: 4 }}
      >
        {label}
        <Arrow size={12} aria-hidden style={{ visibility: isActive ? 'visible' : 'hidden' }} />
      </UnstyledButton>
    </Table.Th>
  );
}

export function WickHistoryView({ botId }: { botId: string }) {
  const { t } = useTranslation('wick');
  const captionId = useId();

  const [symbols, setSymbols] = useState<string[]>([]);
  const [hours, setHours] = useState<number>(24);
  const [backfilling, setBackfilling] = useState(false);
  const [preset, setPreset] = useState<PresetChoice>('common');
  const [custom, setCustom] = useState<{ dropPct: number; z: number }>({
    ...HISTORY_PRESETS.common,
  });
  const [reloadTick, setReloadTick] = useState(0);
  const [sortKey, setSortKey] = useState<HistorySortKey>('time');
  const [sortDir, setSortDir] = useState<SortDir>('desc');
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [drawerAnalyses, setDrawerAnalyses] = useState<WickLlmAnalysis[]>([]);

  const thresholds = preset === 'custom' ? custom : HISTORY_PRESETS[preset];
  const query = useMemo<HistoryQuery>(
    () => ({
      symbols,
      hours,
      minDd: Math.max(0.0005, thresholds.dropPct / 100),
      minZ: Math.max(0.5, thresholds.z),
    }),
    [symbols, hours, thresholds.dropPct, thresholds.z],
  );
  const [debouncedQuery] = useDebouncedValue(query, HISTORY_DEBOUNCE_MS);
  const { data, loading, error } = useHistoryWicks(botId, debouncedQuery, reloadTick);
  const busy = loading || debouncedQuery !== query;

  const sorted = useMemo(
    () => (data ? sortHistoryItems(data.items, sortKey, sortDir) : []),
    [data, sortKey, sortDir],
  );
  const selectedIndex = selectedId === null ? -1 : sorted.findIndex((it) => it.id === selectedId);

  const choosePreset = (value: string) => {
    const next = value as PresetChoice;
    if (next === 'custom' && preset !== 'custom') {
      setCustom({ ...HISTORY_PRESETS[preset] });
    }
    setPreset(next);
  };

  const toggleSort = (key: HistorySortKey) => {
    if (key === sortKey) {
      setSortDir((d) => (d === 'asc' ? 'desc' : 'asc'));
    } else {
      setSortKey(key);
      setSortDir('desc');
    }
  };

  const backfillActive = backfilling || data?.backfill?.state === 'running';

  const triggerBackfill = async () => {
    if (typeof wickApi.triggerHistoryBackfill !== 'function' || backfillActive) return;
    setBackfilling(true);
    try {
      await wickApi.triggerHistoryBackfill(botId, {
        days: 14,
        ...(symbols.length > 0 ? { symbols } : {}),
      });
      setReloadTick((n) => n + 1);
    } finally {
      setBackfilling(false);
    }
  };

  const metaLine = [
    t('records.history.thresholdLine', {
      drop: fmtNumber(thresholds.dropPct, 2),
      z: fmtNumber(thresholds.z, 1),
    }),
    data
      ? t('records.history.scannedMeta', {
          symbols: data.symbols_scanned.join(', ') || '-',
          okx: data.okx_aligned ? t('records.snapshot.yes') : t('records.snapshot.no'),
        })
      : null,
    data?.coverage
      ? t('records.history.coverageMeta', {
          hours: fmtNumber(data.coverage.min_coverage_hours, 1),
        })
      : null,
  ]
    .filter(Boolean)
    .join(' · ');

  return (
    <Stack gap="lg" data-testid="wick-history-view">
      <Stack gap={6}>
        <Group gap="sm" align="flex-end" wrap="wrap">
          <MultiSelect
            size="xs"
            w={240}
            label={t('records.filters.symbol')}
            placeholder={t('records.filters.symbol')}
            data={DEFAULT_SYMBOLS}
            value={symbols}
            onChange={setSymbols}
            clearable
          />
          <Stack gap={4}>
            <Text size="xs" fw={500} component="span" id={`${captionId}-preset`}>
              {t('records.history.presets.label')}
            </Text>
            <SegmentedControl
              size="xs"
              value={preset}
              onChange={choosePreset}
              aria-labelledby={`${captionId}-preset`}
              data-testid="wick-history-presets"
              data={(['common', 'deep', 'extreme', 'custom'] as const).map((k) => ({
                value: k,
                label: t(`records.history.presets.${k}`),
              }))}
            />
          </Stack>
          {preset === 'custom' ? (
            <>
              <NumberInput
                size="xs"
                w={120}
                label={`${t('records.history.minDrop')} (%)`}
                value={custom.dropPct}
                onChange={(v) =>
                  setCustom((c) => ({ ...c, dropPct: typeof v === 'number' ? v : c.dropPct }))
                }
                min={0.05}
                max={20}
                step={0.05}
                decimalScale={2}
              />
              <NumberInput
                size="xs"
                w={140}
                label={t('records.history.minZ')}
                value={custom.z}
                onChange={(v) => setCustom((c) => ({ ...c, z: typeof v === 'number' ? v : c.z }))}
                min={0.5}
                max={15}
                step={0.5}
                decimalScale={1}
              />
            </>
          ) : null}
          <Stack gap={4}>
            <Text size="xs" fw={500} component="span" id={`${captionId}-window`}>
              {t('records.history.windowLabel')}
            </Text>
            <SegmentedControl
              size="xs"
              value={String(hours)}
              onChange={(v) => setHours(Number(v) || 24)}
              aria-labelledby={`${captionId}-window`}
              data-testid="wick-history-window"
              data={[
                { value: '24', label: t('records.history.window24h') },
                { value: '168', label: t('records.history.window7d') },
                { value: '336', label: t('records.history.window14d') },
                { value: '720', label: t('records.history.window30d') },
              ]}
            />
          </Stack>
          <Button
            size="xs"
            variant="subtle"
            loading={busy}
            onClick={() => setReloadTick((n) => n + 1)}
          >
            {t('records.history.refresh')}
          </Button>
          {typeof wickApi.triggerHistoryBackfill === 'function' ? (
            <Button
              size="xs"
              variant="light"
              loading={backfillActive}
              onClick={() => void triggerBackfill()}
              data-testid="wick-history-backfill-btn"
            >
              {backfillActive
                ? t('records.history.backfillRunning')
                : t('records.history.backfillBtn')}
            </Button>
          ) : null}
        </Group>
        <Text size="xs" c="dimmed">
          {metaLine}
        </Text>
      </Stack>

      {!data && busy ? (
        <Group gap="xs" py="md" aria-busy="true">
          <Loader size="xs" />
          <Text size="sm" c="dimmed">
            {t('records.history.loading')}
          </Text>
        </Group>
      ) : null}

      {error ? (
        <Alert color="red" role="alert">
          {t('records.history.error')}: {error}
        </Alert>
      ) : null}

      {data ? (
        <Stack
          gap="xl"
          aria-busy={busy}
          data-busy={busy}
          style={{ opacity: busy ? 0.6 : 1 }}
        >
          <WickHistoryAnalytics
            summary={data.summary}
            items={data.items}
            onSelectWick={(it) => setSelectedId(it.id)}
          />
          <WickLlmAnalystPanel
            botId={botId}
            symbols={debouncedQuery.symbols}
            hours={debouncedQuery.hours}
            minZ={debouncedQuery.minZ}
            minDd={debouncedQuery.minDd}
            externalAnalyses={drawerAnalyses}
          />

          <Stack gap={6} style={DEFERRED_STYLE}>
            <Text size="sm" fw={600} id={captionId}>
              {t('records.history.tableTitle')} ({sorted.length})
            </Text>
            {sorted.length === 0 ? (
              <Text size="sm" c="dimmed">
                {t('records.history.empty')}
              </Text>
            ) : (
              <Box
                tabIndex={0}
                role="region"
                aria-labelledby={captionId}
                style={{ overflowX: 'auto', fontVariantNumeric: 'tabular-nums' }}
              >
                <Table
                  miw={840}
                  verticalSpacing={5}
                  highlightOnHover
                  data-testid="wick-history-table"
                  style={{ whiteSpace: 'nowrap' }}
                >
                  <caption
                    style={{
                      textAlign: 'left',
                      fontSize: 'var(--mantine-font-size-xs)',
                      color: 'var(--mantine-color-dimmed)',
                      marginBottom: 4,
                    }}
                  >
                    {t('records.history.tableCaption')}
                  </caption>
                  <Table.Thead>
                    <Table.Tr>
                      <SortTh
                        label={t('records.history.cols.time')}
                        sortKey="time"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                      />
                      <Table.Th scope="col">{t('records.history.cols.symbol')}</Table.Th>
                      <SortTh
                        label={t('records.history.cols.drop')}
                        sortKey="drop"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                        align="right"
                      />
                      <SortTh
                        label={t('records.history.cols.z')}
                        sortKey="z"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                        align="right"
                      />
                      <Table.Th scope="col" ta="right">
                        {t('records.history.cols.rho')}
                      </Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.tier1')}</Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.regime')}</Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.exit')}</Table.Th>
                      <SortTh
                        label={t('records.history.cols.pnl')}
                        sortKey="pnl"
                        active={sortKey}
                        dir={sortDir}
                        onSort={toggleSort}
                        align="right"
                      />
                      <Table.Th scope="col">{t('records.history.cols.action')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {sorted.map((it) => (
                      <Table.Tr
                        key={it.id}
                        data-testid="wick-history-row"
                        bg={it.id === selectedId ? 'var(--mantine-color-default-hover)' : undefined}
                      >
                        <Table.Td>{formatTs(it.ts_ms)}</Table.Td>
                        <Table.Td fw={600}>{it.symbol}</Table.Td>
                        <Table.Td ta="right">-{fmtPercent(it.drawdown, 2)}</Table.Td>
                        <Table.Td ta="right">{fmtNumber(it.z_score, 1)}x</Table.Td>
                        <Table.Td ta="right">
                          {it.rho_venue !== null ? fmtPercent(it.rho_venue, 0) : '-'}
                        </Table.Td>
                        <Table.Td>
                          {it.touched_tier1 ? t('records.snapshot.yes') : t('records.snapshot.no')}
                        </Table.Td>
                        <Table.Td>
                          <Badge size="xs" variant="light" color={REGIME_BADGE[it.regime]}>
                            {t(`enums.regime.${it.regime}`)}
                          </Badge>
                        </Table.Td>
                        <Table.Td>
                          {t(`records.history.exitLabels.${it.shadow_exit_reason}`, {
                            defaultValue: it.shadow_exit_reason,
                          })}
                        </Table.Td>
                        <Table.Td ta="right">
                          <Text
                            size="sm"
                            fw={600}
                            c={it.shadow_pnl_bps >= 0 ? 'teal' : 'red'}
                            component="span"
                          >
                            {it.shadow_pnl_bps >= 0 ? '+' : ''}
                            {it.shadow_pnl_bps.toFixed(1)}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Button
                            size="compact-xs"
                            variant="light"
                            onClick={() => setSelectedId(it.id)}
                          >
                            {t('records.history.replayBtn')}
                          </Button>
                        </Table.Td>
                      </Table.Tr>
                    ))}
                  </Table.Tbody>
                </Table>
              </Box>
            )}
          </Stack>
        </Stack>
      ) : null}

      <WickReplayDrawer
        botId={botId}
        items={sorted}
        index={selectedIndex}
        onIndexChange={(i) => setSelectedId(sorted[i]?.id ?? null)}
        onClose={() => setSelectedId(null)}
        onAnalyzed={(a) => setDrawerAnalyses((prev) => [a, ...prev])}
      />
    </Stack>
  );
}
