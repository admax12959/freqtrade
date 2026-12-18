import { useCallback, useEffect, useId, useState } from 'react';
import {
  Alert,
  Badge,
  Box,
  Button,
  Group,
  Loader,
  MultiSelect,
  NumberInput,
  Stack,
  Table,
  Text,
} from '@mantine/core';
import { useTranslation } from 'react-i18next';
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

export function WickHistoryView({ botId }: { botId: string }) {
  const { t } = useTranslation('wick');
  const captionId = useId();

  const [symbols, setSymbols] = useState<string[]>([]);
  const [minDropPct, setMinDropPct] = useState<number>(0.15);
  const [minZ, setMinZ] = useState<number>(2.0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [data, setData] = useState<WickHistoryResponse | null>(null);
  const [selected, setSelected] = useState<WickHistoryItem | null>(null);
  const [drawerAnalyses, setDrawerAnalyses] = useState<WickLlmAnalysis[]>([]);

  const available = typeof wickApi.getHistoryWicks === 'function';

  const load = useCallback(async () => {
    if (!available) return;
    setLoading(true);
    setError(null);
    try {
      const res = await wickApi.getHistoryWicks(botId, {
        symbol: symbols.length > 0 ? symbols : undefined,
        min_dd: Math.max(0.0005, minDropPct / 100),
        min_z: Math.max(0.5, minZ),
        limit: 120,
      });
      setData(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setLoading(false);
    }
  }, [available, botId, symbols, minDropPct, minZ]);

  useEffect(() => {
    void load();
  }, [load]);

  if (!available) {
    return null;
  }

  return (
    <Stack gap="md" data-testid="wick-history-view">
      <Group gap="sm" align="flex-end" wrap="wrap">
        <MultiSelect
          size="xs"
          w={240}
          label={t('records.filters.symbol')}
          data={DEFAULT_SYMBOLS}
          value={symbols}
          onChange={setSymbols}
          clearable
        />
        <NumberInput
          size="xs"
          w={120}
          label={`${t('records.history.minDrop')} (%)`}
          value={minDropPct}
          onChange={(v) => setMinDropPct(typeof v === 'number' ? v : 0.15)}
          min={0.05}
          max={20}
          step={0.05}
          decimalScale={2}
        />
        <NumberInput
          size="xs"
          w={120}
          label={t('records.history.minZ')}
          value={minZ}
          onChange={(v) => setMinZ(typeof v === 'number' ? v : 2.0)}
          min={0.5}
          max={15}
          step={0.5}
          decimalScale={1}
        />
        <Button size="xs" variant="default" loading={loading} onClick={() => void load()}>
          {t('records.history.refresh')}
        </Button>
        {data ? (
          <Text size="xs" c="dimmed">
            {t('records.history.scannedMeta', {
              symbols: data.symbols_scanned.join(', ') || '-',
              okx: data.okx_aligned ? t('records.snapshot.yes') : t('records.snapshot.no'),
            })}
          </Text>
        ) : null}
      </Group>

      {loading && !data ? (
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
        <>
          <WickHistoryAnalytics
            summary={data.summary}
            items={data.items}
            onSelectWick={setSelected}
          />
          <WickLlmAnalystPanel
            botId={botId}
            symbols={symbols}
            minZ={minZ}
            minDd={Math.max(0.0005, minDropPct / 100)}
            externalAnalyses={drawerAnalyses}
          />

          <Stack gap={6}>
            <Text size="sm" fw={600} id={captionId}>
              {t('records.history.tableTitle')} ({data.items.length})
            </Text>
            {data.items.length === 0 ? (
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
                <Table verticalSpacing={5} withRowBorders highlightOnHover>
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
                      <Table.Th scope="col">{t('records.history.cols.time')}</Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.symbol')}</Table.Th>
                      <Table.Th scope="col" ta="right">
                        {t('records.history.cols.drop')}
                      </Table.Th>
                      <Table.Th scope="col" ta="right">
                        {t('records.history.cols.z')}
                      </Table.Th>
                      <Table.Th scope="col" ta="right">
                        {t('records.history.cols.rho')}
                      </Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.tier1')}</Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.regime')}</Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.exit')}</Table.Th>
                      <Table.Th scope="col" ta="right">
                        {t('records.history.cols.pnl')}
                      </Table.Th>
                      <Table.Th scope="col">{t('records.history.cols.action')}</Table.Th>
                    </Table.Tr>
                  </Table.Thead>
                  <Table.Tbody>
                    {data.items.map((it) => (
                      <Table.Tr key={it.id}>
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
                          <Text size="sm" fw={600} c={it.shadow_pnl_bps >= 0 ? 'teal' : 'red'}>
                            {it.shadow_pnl_bps >= 0 ? '+' : ''}
                            {it.shadow_pnl_bps.toFixed(1)}
                          </Text>
                        </Table.Td>
                        <Table.Td>
                          <Button
                            size="compact-xs"
                            variant="light"
                            onClick={() => setSelected(it)}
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
        </>
      ) : null}

      <WickReplayDrawer
        botId={botId}
        item={selected}
        onClose={() => setSelected(null)}
        onAnalyzed={(a) => setDrawerAnalyses((prev) => [a, ...prev])}
      />
    </Stack>
  );
}
