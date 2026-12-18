import { Alert, Anchor, Button, Group, Skeleton, Stack, Table, Text } from '@mantine/core';
import { Link, useNavigate } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import type { WickEpisodeRow } from '@/core/api/wickTypes';
import type { EpisodeListState } from './useEpisodeList';
import {
  DASH,
  formatFixed,
  formatTs,
  outcomeColor,
  recordsPath,
  resultColor,
} from './recordsFormat';
import { useEnumLabel } from './useEnumLabel';

export interface EpisodeTableProps {
  list: EpisodeListState & { reload: () => void; loadMore: () => void };
}

const NUM = { fontVariantNumeric: 'tabular-nums', textAlign: 'right' } as const;

export function EpisodeTable({ list }: EpisodeTableProps) {
  const { t } = useTranslation('wick');
  const label = useEnumLabel();
  const navigate = useNavigate();
  const { items, status, error, errorOnMore, total, cursor } = list;

  if (status === 'loading') {
    return (
      <Stack gap="xs" aria-busy="true" aria-label={t('records.table.loading')}>
        {Array.from({ length: 6 }, (_, i) => (
          <Skeleton key={i} height={28} />
        ))}
      </Stack>
    );
  }

  if (status === 'error' && !errorOnMore) {
    return (
      <Alert color="red" role="alert">
        <Group justify="space-between" wrap="nowrap">
          <div>
            <Text size="sm">{t('records.table.error')}</Text>
            {error ? (
              <Text size="xs" c="dimmed">
                {error}
              </Text>
            ) : null}
          </div>
          <Button size="xs" variant="default" onClick={list.reload}>
            {t('records.table.retry')}
          </Button>
        </Group>
      </Alert>
    );
  }

  if (items.length === 0) {
    return (
      <Text size="sm" c="dimmed" ta="center" py="xl">
        {t('records.table.empty')}
      </Text>
    );
  }

  const row = (r: WickEpisodeRow) => (
    <Table.Tr
      key={r.episode_id}
      style={{ cursor: 'pointer' }}
      onClick={() => navigate(recordsPath(r.episode_id))}
    >
      <Table.Td>
        <Anchor
          component={Link}
          to={recordsPath(r.episode_id)}
          size="sm"
          onClick={(e: React.MouseEvent) => e.stopPropagation()}
        >
          {formatTs(r.ts_ms)}
        </Anchor>
      </Table.Td>
      <Table.Td>{r.symbol}</Table.Td>
      <Table.Td c="dimmed">{label('mode', r.mode)}</Table.Td>
      <Table.Td>{label('regime', r.regime)}</Table.Td>
      <Table.Td c={outcomeColor(r.outcome)}>{label('outcome', r.outcome)}</Table.Td>
      <Table.Td style={NUM}>{formatFixed(r.p_lcb, 3)}</Table.Td>
      <Table.Td style={NUM}>{formatFixed(r.ev_lcb_bps, 2)}</Table.Td>
      <Table.Td style={NUM}>{formatFixed(r.rho_venue, 3)}</Table.Td>
      <Table.Td style={NUM} c={resultColor(r.result_bps)}>
        {formatFixed(r.result_bps, 2)}
      </Table.Td>
      <Table.Td>{r.approval_channel ? label('channel', r.approval_channel) : DASH}</Table.Td>
    </Table.Tr>
  );

  return (
    <Stack gap="sm">
      <Table.ScrollContainer minWidth={900}>
        <Table highlightOnHover verticalSpacing={6} fz="sm">
          <Table.Thead>
            <Table.Tr>
              <Table.Th>{t('records.table.time')}</Table.Th>
              <Table.Th>{t('records.table.symbol')}</Table.Th>
              <Table.Th>{t('records.table.mode')}</Table.Th>
              <Table.Th>{t('records.table.regime')}</Table.Th>
              <Table.Th>{t('records.table.outcome')}</Table.Th>
              <Table.Th style={NUM}>{t('records.table.pLcb')}</Table.Th>
              <Table.Th style={NUM}>{t('records.table.evLcb')}</Table.Th>
              <Table.Th style={NUM}>{t('records.table.rhoVenue')}</Table.Th>
              <Table.Th style={NUM}>{t('records.table.resultBps')}</Table.Th>
              <Table.Th>{t('records.table.channel')}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>{items.map(row)}</Table.Tbody>
        </Table>
      </Table.ScrollContainer>

      <Group justify="space-between">
        <Text size="xs" c="dimmed">
          {total !== null
            ? t('records.table.progress', { shown: items.length, total })
            : t('records.table.shown', { shown: items.length })}
        </Text>
        <Group gap="sm">
          {status === 'error' && errorOnMore ? (
            <Text size="xs" c="red" role="alert">
              {t('records.table.error')}
            </Text>
          ) : null}
          {cursor ? (
            <Button
              size="xs"
              variant="default"
              loading={status === 'more'}
              onClick={list.loadMore}
            >
              {status === 'error' ? t('records.table.retry') : t('records.table.loadMore')}
            </Button>
          ) : null}
        </Group>
      </Group>
    </Stack>
  );
}
