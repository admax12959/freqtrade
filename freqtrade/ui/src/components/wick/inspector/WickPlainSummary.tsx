import { memo, type ReactNode } from 'react';
import { Badge, Box, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickActivityLevel, WickExecutionPolicy, WickStateFrame } from '@/core/api/wickTypes';
import { NUM } from '../renderHints';
import { fmtNumber, fmtPercent, fmtPrice } from '../format';

const ACTIVITY_COLOR: Record<WickActivityLevel, string> = {
  CALM: 'teal',
  RIPPLE: 'yellow',
  ISOLATED_PROBE: 'orange',
  CROSS_VENUE_SPIKE: 'orange',
  MARKET_PANIC_SPIKE: 'red',
};

/** z at or above this is an abnormal move; the same threshold the spike tape uses. */
const Z_ALERT = 2.5;

export interface WickPlainSummaryProps {
  frame: WickStateFrame;
  executionPolicy: WickExecutionPolicy | null;
}

function Stat({ label, value, color }: { label: string; value: ReactNode; color?: string }) {
  return (
    <Stack gap={2}>
      <Text size="xs" c="dimmed">
        {label}
      </Text>
      <Text fz={22} fw={700} lh={1.2} c={color} style={NUM}>
        {value}
      </Text>
    </Stack>
  );
}

/**
 * The page's answer to "is anything happening, and what will the system do?":
 * one verdict sentence, three load-bearing numbers, then the decision and the plan.
 * Every number here appears nowhere else above the fold.
 */
export const WickPlainSummary = memo(function WickPlainSummary({
  frame,
  executionPolicy,
}: WickPlainSummaryProps) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  const activity: WickActivityLevel = radar?.activity ?? 'CALM';
  const color = ACTIVITY_COLOR[activity];
  const tier1 = radar?.theoretical_ladder?.[0] ?? null;
  const warmup = radar?.warmup ?? null;

  const verdict = radar
    ? t(`inspector.plain.verdict.${activity}`, { symbol: frame.symbol })
    : t('inspector.plain.verdictWaiting', { symbol: frame.symbol });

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
      ? `${t('inspector.plain.systemObservePrefix')}${gateSentence}`
      : gateSentence;

  const planText = tier1
    ? t('inspector.plain.planWithLadder', {
        tier1Price: fmtPrice(tier1.limit_price),
        tier1Dist: fmtPercent(tier1.distance_pct, 2),
      })
    : t('inspector.plain.planWaiting', { zReq: warmup?.z_required ?? 30 });

  const zAlert = radar !== null && radar.own_wick_z >= Z_ALERT;

  return (
    <Box
      component="section"
      aria-label={t('inspector.plain.title')}
      pl="md"
      data-testid="wick-plain-summary"
      data-activity={activity}
      style={{ borderLeft: `3px solid var(--mantine-color-${color}-6)` }}
    >
      <Stack gap="md">
        <Group gap="sm" align="center" wrap="wrap">
          <Badge
            color={color}
            variant={activity === 'CALM' ? 'light' : 'filled'}
            size="md"
            aria-live="polite"
            data-testid="wick-activity-badge"
          >
            {t(`enums.activity.${activity}`)}
          </Badge>
          <Text fz={18} fw={600} lh={1.4}>
            {verdict}
          </Text>
        </Group>

        {radar ? (
          <SimpleGrid cols={3} spacing="lg" maw={560}>
            <Stat
              label={t('inspector.plain.stats.drop')}
              value={`-${fmtPercent(radar.own_wick_dd, 2)}`}
              color={zAlert ? 'red' : undefined}
            />
            <Stat
              label={t('inspector.plain.stats.z')}
              value={t('inspector.plain.stats.zValue', { z: fmtNumber(radar.own_wick_z, 1) })}
              color={zAlert ? 'red' : undefined}
            />
            <Stat
              label={t('inspector.plain.stats.tier1')}
              value={tier1 ? `-${fmtPercent(tier1.distance_pct, 2)}` : t('inspector.plain.stats.warmup')}
            />
          </SimpleGrid>
        ) : null}

        <Stack gap={4} maw={760}>
          <Text size="sm" lh={1.6}>
            {systemText}
          </Text>
          <Text size="sm" lh={1.6} c="dimmed">
            {planText}
          </Text>
        </Stack>
      </Stack>
    </Box>
  );
});
