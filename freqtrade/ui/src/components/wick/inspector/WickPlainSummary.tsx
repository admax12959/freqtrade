import { Badge, Box, Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickActivityLevel, WickExecutionPolicy, WickStateFrame } from '@/core/api/wickTypes';
import { fmtNumber, fmtPercent, fmtPrice } from '../format';

const ACTIVITY_COLOR: Record<WickActivityLevel, string> = {
  CALM: 'teal',
  RIPPLE: 'yellow',
  ISOLATED_PROBE: 'orange',
  CROSS_VENUE_SPIKE: 'orange',
  MARKET_PANIC_SPIKE: 'red',
};

function fmtSpread(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) {
    return '--';
  }
  const sign = bps >= 0 ? '+' : '';
  return `${sign}${bps.toFixed(1)} bps`;
}

export interface WickPlainSummaryProps {
  frame: WickStateFrame;
  executionPolicy: WickExecutionPolicy | null;
}

/** Beginner-first 3-line plain-language briefing of live wick telemetry and strategy decisions. */
export function WickPlainSummary({ frame, executionPolicy }: WickPlainSummaryProps) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  const activity: WickActivityLevel = radar?.activity ?? 'CALM';
  const color = ACTIVITY_COLOR[activity];
  const tier1 = radar?.theoretical_ladder?.[0] ?? null;
  const warmup = radar?.warmup ?? null;

  const marketText = radar
    ? t('inspector.plain.marketLine', {
        symbol: frame.symbol,
        ownPrice: fmtPrice(radar.own_price ?? frame.price),
        drop: `-${fmtPercent(radar.own_wick_dd, 2)}`,
        z: fmtNumber(radar.own_wick_z, 1),
        rebound: fmtPercent(radar.own_rebound_ratio, 0),
        refPrice: fmtPrice(radar.ref_price),
        spread: fmtSpread(radar.venue_spread_bps),
        total: radar.basket_total,
        dropping: radar.basket_dropping,
      })
    : t('inspector.plain.marketWaiting', { symbol: frame.symbol });

  let gateSentence: string;
  if (frame.gate_reason === 'COLD_START') {
    gateSentence = t('inspector.plain.systemGateColdStart', {
      zCount: warmup?.z_count ?? 0,
      zReq: warmup?.z_required ?? 30,
      obs: warmup?.posterior_obs ?? 0,
    });
  } else if (frame.gate_reason === 'EV_LCB_NONPOSITIVE') {
    gateSentence = t('inspector.plain.systemGateEv');
  } else if (frame.gate_reason === 'ELIGIBLE') {
    gateSentence = t('inspector.plain.systemGateEligible');
  } else {
    gateSentence = t('inspector.plain.systemGateOther', {
      gate: t(`enums.gate.${frame.gate_reason}`),
    });
  }
  const systemText =
    executionPolicy === 'observe_only'
      ? `${t('inspector.plain.systemObservePrefix')} ${gateSentence}`
      : gateSentence;

  const planText = tier1
    ? t('inspector.plain.planWithLadder', {
        tier1Price: fmtPrice(tier1.limit_price),
        tier1Dist: `-${fmtPercent(tier1.distance_pct, 2)}`,
      })
    : t('inspector.plain.planWaiting', { zReq: warmup?.z_required ?? 30 });

  return (
    <Box
      p="sm"
      data-testid="wick-plain-summary"
      data-activity={activity}
      style={{
        borderLeft: `3px solid var(--mantine-color-${color}-6)`,
        background: 'var(--mantine-color-default)',
        borderRadius: 4,
      }}
    >
      <Stack gap={8}>
        <Group justify="space-between" align="center" wrap="wrap" gap="xs">
          <Group gap="xs" align="center">
            <Text size="sm" fw={700}>
              {t('inspector.plain.title')}
            </Text>
            <Badge
              color={color}
              variant={activity === 'CALM' ? 'light' : 'filled'}
              size="sm"
              aria-live="polite"
              data-testid="wick-activity-badge"
            >
              {t(`enums.activity.${activity}`)}
            </Badge>
          </Group>
          {radar ? (
            <Text size="xs" c="dimmed" style={{ fontVariantNumeric: 'tabular-nums' }}>
              {frame.symbol} · {fmtPrice(radar.own_price ?? frame.price)} · -
              {fmtPercent(radar.own_wick_dd, 2)} ({fmtNumber(radar.own_wick_z, 1)}x)
            </Text>
          ) : null}
        </Group>

        <Stack gap={4}>
          <Text size="sm" lh={1.55}>
            <Text span fw={600} c="dimmed" mr={6}>
              {t('inspector.plain.marketLabel')}:
            </Text>
            {marketText}
          </Text>
          <Text size="sm" lh={1.55}>
            <Text span fw={600} c="dimmed" mr={6}>
              {t('inspector.plain.systemLabel')}:
            </Text>
            {systemText}
          </Text>
          <Text size="sm" lh={1.55}>
            <Text span fw={600} c="dimmed" mr={6}>
              {t('inspector.plain.planLabel')}:
            </Text>
            {planText}
          </Text>
        </Stack>
      </Stack>
    </Box>
  );
}
