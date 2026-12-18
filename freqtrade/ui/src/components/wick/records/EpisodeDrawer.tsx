import { useCallback, useEffect, useState } from 'react';
import { Alert, Button, Drawer, Group, Loader, SimpleGrid, Stack, Text } from '@mantine/core';
import { IconArrowRight } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type { WickEpisodeDetail } from '@/core/api/wickTypes';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { SnapshotView } from './SnapshotView';
import {
  DASH,
  formatFixed,
  formatTs,
  outcomeColor,
  resultColor,
  toTransitions,
} from './recordsFormat';
import { useEnumLabel } from './useEnumLabel';

const DETAIL_KEY = 'wick:records:detail';

type DetailState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ready'; detail: WickEpisodeDetail };

function useEpisodeDetail(botId: string | null, episodeId: string | null) {
  const [state, setState] = useState<DetailState>({ status: 'loading' });

  const load = useCallback(() => {
    if (!botId || !episodeId) return;
    const token = resourceCoordinator.begin(DETAIL_KEY, botId);
    setState({ status: 'loading' });
    wickApi
      .getEpisode(botId, episodeId, { signal: token.signal })
      .then((detail) => {
        if (resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
          setState({ status: 'ready', detail });
        }
      })
      .catch((err: unknown) => {
        if (isAbortError(err) || !resourceCoordinator.isCurrent(token)) return;
        setState({ status: 'error', message: err instanceof Error ? err.message : String(err) });
      });
  }, [botId, episodeId]);

  useEffect(() => {
    load();
    return () => resourceCoordinator.abort(DETAIL_KEY);
  }, [load]);

  return { state, reload: load };
}

function Field({ name, children, color }: { name: string; children: React.ReactNode; color?: string }) {
  return (
    <div>
      <Text size="xs" c="dimmed">
        {name}
      </Text>
      <Text size="sm" c={color} style={{ fontVariantNumeric: 'tabular-nums' }}>
        {children}
      </Text>
    </div>
  );
}

function DrawerBody({ botId, episodeId }: { botId: string | null; episodeId: string }) {
  const { t } = useTranslation('wick');
  const label = useEnumLabel();
  const { state, reload } = useEpisodeDetail(botId, episodeId);

  if (state.status === 'loading') {
    return (
      <Group justify="center" py="xl" aria-busy="true" aria-label={t('records.drawer.loading')}>
        <Loader size="sm" />
      </Group>
    );
  }
  if (state.status === 'error') {
    return (
      <Alert color="red" role="alert">
        <Group justify="space-between" wrap="nowrap">
          <div>
            <Text size="sm">{t('records.drawer.error')}</Text>
            <Text size="xs" c="dimmed">
              {state.message}
            </Text>
          </div>
          <Button size="xs" variant="default" onClick={reload}>
            {t('records.drawer.retry')}
          </Button>
        </Group>
      </Alert>
    );
  }

  const { row, events, snapshot } = state.detail;
  const transitions = toTransitions(events);

  return (
    <Stack gap="lg">
      <SimpleGrid cols={2} spacing="sm" verticalSpacing="sm">
        <Field name={t('records.table.time')}>{formatTs(row.ts_ms)}</Field>
        <Field name={t('records.table.symbol')}>{row.symbol}</Field>
        <Field name={t('records.table.mode')}>{label('mode', row.mode)}</Field>
        <Field name={t('records.table.regime')}>{label('regime', row.regime)}</Field>
        <Field name={t('records.table.outcome')} color={outcomeColor(row.outcome)}>
          {label('outcome', row.outcome)}
        </Field>
        <Field name={t('records.drawer.gate')}>{label('gate', row.gate_reason)}</Field>
        <Field name={t('records.table.pLcb')}>{formatFixed(row.p_lcb, 3)}</Field>
        <Field name={t('records.table.evLcb')}>{formatFixed(row.ev_lcb_bps, 2)}</Field>
        <Field name={t('records.table.rhoVenue')}>{formatFixed(row.rho_venue, 3)}</Field>
        <Field name={t('records.table.resultBps')} color={resultColor(row.result_bps)}>
          {formatFixed(row.result_bps, 2)}
        </Field>
        <Field name={t('records.table.channel')}>
          {row.approval_channel ? label('channel', row.approval_channel) : DASH}
        </Field>
        <Field name={t('records.drawer.episodeId')}>
          <span style={{ wordBreak: 'break-all' }}>{row.episode_id}</span>
        </Field>
      </SimpleGrid>

      <div>
        <Text size="sm" fw={600} mb="xs">
          {t('records.drawer.timeline')}
        </Text>
        {transitions.length === 0 ? (
          <Text size="sm" c="dimmed">
            {t('records.drawer.noTransitions')}
          </Text>
        ) : (
          <Stack gap={6} component="ol" m={0} p={0} style={{ listStyle: 'none' }}>
            {transitions.map((tr) => (
              <li key={tr.seq} data-testid="transition-row">
                <Group gap="xs" wrap="nowrap" align="baseline">
                  <Text size="xs" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
                    {formatTs(tr.ts_ms)}
                  </Text>
                  <Group gap={4} wrap="nowrap">
                    <Text size="sm">{label('fsm', tr.prev)}</Text>
                    <IconArrowRight size={12} aria-hidden />
                    <Text size="sm">{label('fsm', tr.next)}</Text>
                  </Group>
                  <Text size="sm" c="dimmed">
                    {label('fsmEvent', tr.event)}
                  </Text>
                </Group>
                {tr.reason ? (
                  <Text size="xs" c="dimmed" pl="xs">
                    {t('records.drawer.reason')}: {tr.reason}
                  </Text>
                ) : null}
              </li>
            ))}
          </Stack>
        )}
      </div>

      <div>
        <Text size="sm" fw={600} mb="xs">
          {t('records.drawer.snapshot')}
        </Text>
        <SnapshotView snapshot={snapshot} />
      </div>
    </Stack>
  );
}

export interface EpisodeDrawerProps {
  botId: string | null;
  episodeId: string | null;
  onClose: () => void;
}

export function EpisodeDrawer({ botId, episodeId, onClose }: EpisodeDrawerProps) {
  const { t } = useTranslation('wick');
  return (
    <Drawer
      opened={episodeId !== null}
      onClose={onClose}
      position="right"
      size="xl"
      title={t('records.drawer.title')}
      closeButtonProps={{ 'aria-label': t('records.drawer.close') }}
    >
      {episodeId !== null ? <DrawerBody key={episodeId} botId={botId} episodeId={episodeId} /> : null}
    </Drawer>
  );
}
