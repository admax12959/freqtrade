import { memo, useMemo } from 'react';
import { Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickEventFrame } from '@/core/api/wickTypes';
import { useWickEvents, useWickFrame } from '@/store/wickSelectors';
import { NUM } from '../renderHints';
import { fmtClock, fmtPrice } from '../format';
import { SecondsSince } from '../useNow';
import { FSM_COLOR } from './fsmColor';

const TIMELINE_LEN = 12;

export function transitionEvents(events: WickEventFrame[], symbol: string): WickEventFrame[] {
  return events
    .filter((e) => e.event_kind === 'TRANSITION' && e.symbol === symbol)
    .slice(-TIMELINE_LEN);
}

/** Symbol, current state and the working order or position, in one compact block. */
export const StateHeader = memo(function StateHeader({ symbol }: { symbol: string }) {
  const { t } = useTranslation('wick');
  const frame = useWickFrame(symbol);
  if (!frame) return null;
  return (
    <Stack gap={2}>
      <Group gap="sm" align="baseline" wrap="wrap">
        <Text fz={22} fw={700}>
          {frame.symbol}
        </Text>
        <Text fz={22} fw={700} c={FSM_COLOR[frame.fsm_state]} data-testid="wick-fsm-state">
          {t(`enums.fsm.${frame.fsm_state}`)}
        </Text>
      </Group>
      <Group gap="md" wrap="wrap" style={NUM}>
        <Text size="xs" c="dimmed">
          {t('inspector.header.since', { time: fmtClock(frame.fsm_since_ms) })}
        </Text>
        {frame.fsm_reason ? (
          <Text size="xs" c="dimmed">
            {frame.fsm_reason}
          </Text>
        ) : null}
        <Text size="xs" c="dimmed" data-testid="wick-decided-ago">
          <SecondsSince fromMs={frame.decided_at_ms}>
            {(seconds) => t('inspector.header.decidedAgo', { seconds })}
          </SecondsSince>
        </Text>
      </Group>
      {frame.quote ? (
        <Text size="sm" style={NUM}>
          {t('inspector.header.quote', {
            phase: t(`inspector.header.quotePhase.${frame.quote.phase}`),
            tier: frame.quote.tier,
            qty: fmtPrice(frame.quote.qty),
            price: fmtPrice(frame.quote.price),
          })}
        </Text>
      ) : null}
      {frame.position ? (
        <Text size="sm" style={NUM}>
          {t('inspector.header.position', {
            qty: fmtPrice(frame.position.qty),
            avg: fmtPrice(frame.position.avg_price),
          })}
        </Text>
      ) : null}
    </Stack>
  );
});

/** Recent state changes of one symbol; re-renders only when the event ledger changes. */
export const StateTimeline = memo(function StateTimeline({ symbol }: { symbol: string }) {
  const { t } = useTranslation('wick');
  const events = useWickEvents();
  const timeline = useMemo(() => transitionEvents(events, symbol), [events, symbol]);
  return (
    <Stack gap={6}>
      <Text size="sm" fw={600}>
        {t('inspector.header.timelineTitle')}
      </Text>
      <Group gap="md" wrap="wrap" data-testid="wick-timeline" style={NUM}>
        {timeline.length === 0 ? (
          <Text size="xs" c="dimmed">
            {t('inspector.header.timelineEmpty')}
          </Text>
        ) : (
          timeline.map((e) => {
            const ev = typeof e.payload.event === 'string' ? e.payload.event : null;
            return (
              <Text key={e.seq} size="xs" c="dimmed">
                {fmtClock(e.ts_ms)}{' '}
                <Text span size="xs" c="var(--mantine-color-text)">
                  {ev ? t(`enums.fsmEvent.${ev}`, { defaultValue: ev }) : t('enums.unknown')}
                </Text>
              </Text>
            );
          })
        )}
      </Group>
    </Stack>
  );
});
