import { memo, useId, useMemo } from 'react';
import { Badge, Box, Stack, Table, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickActivityLevel } from '@/core/api/wickTypes';
import { useWickSpikes } from '@/store/wickSelectors';
import { fmtClock, fmtNumber, fmtPercent } from '../format';
import { NUM } from '../renderHints';

/** Rows shown; the store keeps a larger dedicated buffer so routine events never evict spikes. */
const MAX_ROWS = 50;

const VERDICT_COLOR: Record<string, string> = {
  ISOLATED_PROBE: 'orange',
  CROSS_VENUE_SPIKE: 'orange',
  MARKET_PANIC_SPIKE: 'red',
};

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/** Newest-first live spike list. Re-renders only when a spike lands. */
export const WickSpikeTape = memo(function WickSpikeTape() {
  const { t } = useTranslation('wick');
  const captionId = useId();
  const buffer = useWickSpikes();
  const spikes = useMemo(() => buffer.slice(-MAX_ROWS).reverse(), [buffer]);

  return (
    <Stack gap={6} data-testid="wick-spike-tape">
      <Text size="xs" c="dimmed" id={captionId}>
        {t('inspector.spikeTape.caption')}
      </Text>
      {spikes.length === 0 ? (
        <Text size="sm" c="dimmed">
          {t('inspector.spikeTape.empty')}
        </Text>
      ) : (
        <Box
          tabIndex={0}
          role="region"
          aria-labelledby={captionId}
          style={{ ...NUM, overflow: 'auto', maxHeight: 420 }}
        >
          <Table
            miw={680}
            verticalSpacing={4}
            withRowBorders
            stickyHeader
            aria-labelledby={captionId}
            style={{ whiteSpace: 'nowrap' }}
          >
            <Table.Thead>
              <Table.Tr>
                <Table.Th scope="col">{t('inspector.spikeTape.columns.time')}</Table.Th>
                <Table.Th scope="col">{t('inspector.spikeTape.columns.symbol')}</Table.Th>
                <Table.Th scope="col" ta="right">
                  {t('inspector.spikeTape.columns.drop')}
                </Table.Th>
                <Table.Th scope="col" ta="right">
                  {t('inspector.spikeTape.columns.z')}
                </Table.Th>
                <Table.Th scope="col" ta="right">
                  {t('inspector.spikeTape.columns.rebound')}
                </Table.Th>
                <Table.Th scope="col" ta="right">
                  {t('inspector.spikeTape.columns.rho')}
                </Table.Th>
                <Table.Th scope="col" ta="right">
                  {t('inspector.spikeTape.columns.breadth')}
                </Table.Th>
                <Table.Th scope="col">{t('inspector.spikeTape.columns.verdict')}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {spikes.map((e) => {
                const activity =
                  typeof e.payload.activity === 'string'
                    ? (e.payload.activity as WickActivityLevel)
                    : 'ISOLATED_PROBE';
                return (
                  <Table.Tr key={e.seq}>
                    <Table.Td>{fmtClock(e.ts_ms)}</Table.Td>
                    <Table.Td fw={600}>{e.symbol ?? '-'}</Table.Td>
                    <Table.Td ta="right">-{fmtPercent(num(e.payload.own_wick_dd), 2)}</Table.Td>
                    <Table.Td ta="right">{fmtNumber(num(e.payload.own_wick_z), 1)}x</Table.Td>
                    <Table.Td ta="right">{fmtPercent(num(e.payload.own_rebound_ratio), 0)}</Table.Td>
                    <Table.Td ta="right">{fmtPercent(num(e.payload.rho_venue), 0)}</Table.Td>
                    <Table.Td ta="right">{fmtPercent(num(e.payload.basket_breadth), 0)}</Table.Td>
                    <Table.Td>
                      <Badge size="xs" variant="light" color={VERDICT_COLOR[activity] ?? 'gray'}>
                        {t(`enums.activity.${activity}`, { defaultValue: activity })}
                      </Badge>
                    </Table.Td>
                  </Table.Tr>
                );
              })}
            </Table.Tbody>
          </Table>
        </Box>
      )}
    </Stack>
  );
});
