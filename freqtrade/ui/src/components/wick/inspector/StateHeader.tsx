import { Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickEventFrame, WickStateFrame } from '@/core/api/wickTypes';
import { fmtClock, fmtPrice } from '../format';
import { FSM_COLOR } from './fsmColor';

const TIMELINE_LEN = 12;

export function transitionEvents(events: WickEventFrame[], symbol: string): WickEventFrame[] {
  return events
    .filter((e) => e.event_kind === 'TRANSITION' && e.symbol === symbol)
    .slice(-TIMELINE_LEN);
}

export interface StateHeaderProps {
  frame: WickStateFrame;
  events: WickEventFrame[];
  nowMs: number;
}

export function StateHeader({ frame, events, nowMs }: StateHeaderProps) {
  const { t } = useTranslation('wick');
  const timeline = transitionEvents(events, frame.symbol);
  const decidedAgo = Math.max(0, Math.round((nowMs - frame.decided_at_ms) / 1000));
  return (
    <Stack gap={6}>
      <Group gap="md" align="baseline" wrap="wrap">
        <Text fz={26} fw={700} c={FSM_COLOR[frame.fsm_state]} data-testid="wick-fsm-state">
          {t(`enums.fsm.${frame.fsm_state}`)}
        </Text>
        <Text size="sm" c="dimmed">
          {t('inspector.header.since', { time: fmtClock(frame.fsm_since_ms) })}
        </Text>
        {frame.fsm_reason ? (
          <Text size="sm" c="dimmed">
            {frame.fsm_reason}
          </Text>
        ) : null}
        <Text size="sm" c="dimmed" data-testid="wick-decided-ago">
          {t('inspector.header.decidedAgo', { seconds: decidedAgo })}
        </Text>
      </Group>
      {frame.quote ? (
        <Text size="sm">
          {t('inspector.header.quote', {
            phase: t(`inspector.header.quotePhase.${frame.quote.phase}`),
            tier: frame.quote.tier,
            qty: fmtPrice(frame.quote.qty),
            price: fmtPrice(frame.quote.price),
          })}
        </Text>
      ) : null}
      {frame.position ? (
        <Text size="sm">
          {t('inspector.header.position', {
            qty: fmtPrice(frame.position.qty),
            avg: fmtPrice(frame.position.avg_price),
          })}
        </Text>
      ) : null}
      <Group gap={6} wrap="wrap" data-testid="wick-timeline">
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
}
