import { memo, type ReactNode } from 'react';
import { Group, Progress, SimpleGrid, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { NUM } from '../renderHints';
import { fmtPercent, fmtPrice } from '../format';

/** Basis points shown as a signed percent; beginners read percent, not bps. */
function fmtSpread(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) {
    return '--';
  }
  const sign = bps >= 0 ? '+' : '';
  return `${sign}${(bps / 100).toFixed(3)}%`;
}

function Column({ title, children }: { title: string; children: ReactNode }) {
  return (
    <Stack gap={4} style={NUM}>
      <Text size="xs" c="dimmed">
        {title}
      </Text>
      {children}
    </Stack>
  );
}

/** Context for the verdict: cross-venue check, market breadth, and the three catch prices. */
export const WickRadarStrip = memo(function WickRadarStrip({ frame }: { frame: WickStateFrame }) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  if (!radar) {
    return null;
  }
  const breadthRatio = radar.basket_breadth ?? 0;
  const breadthColor = breadthRatio >= 0.3 ? 'red' : breadthRatio >= 0.15 ? 'yellow' : 'teal';
  const breadthHint =
    breadthRatio >= 0.3
      ? t('inspector.radar.breadthPanic')
      : breadthRatio >= 0.15
        ? t('inspector.radar.breadthMixed')
        : t('inspector.radar.breadthCalm');
  const rho =
    radar.rho_venue_live !== null && Number.isFinite(radar.rho_venue_live)
      ? fmtPercent(radar.rho_venue_live, 0)
      : t('inspector.radar.noData');

  return (
    <SimpleGrid cols={{ base: 1, lg: 3 }} spacing="xl" data-testid="wick-radar-strip">
      <Column title={t('inspector.radar.venueTitle')}>
        <Text size="sm" fw={600}>
          {t('inspector.radar.venueOwn', { price: fmtPrice(radar.own_price ?? frame.price) })}
        </Text>
        <Text size="sm">{t('inspector.radar.venueRef', { price: fmtPrice(radar.ref_price) })}</Text>
        <Text size="xs" c="dimmed">
          {t('inspector.radar.venueSpread', { spread: fmtSpread(radar.venue_spread_bps), rho })}
        </Text>
      </Column>

      <Column title={t('inspector.radar.breadthTitle')}>
        <Text size="sm" fw={600} c={breadthRatio >= 0.3 ? 'red' : undefined}>
          {t('inspector.radar.breadthCount', {
            dropping: radar.basket_dropping,
            total: radar.basket_total,
          })}
        </Text>
        <Progress
          value={Math.min(100, breadthRatio * 100)}
          size={4}
          color={breadthColor}
          aria-label={t('inspector.radar.breadthTitle')}
        />
        <Text size="xs" c="dimmed">
          {breadthHint}
        </Text>
      </Column>

      <Column title={t('inspector.radar.ladderTitle')}>
        {radar.theoretical_ladder.length === 0 ? (
          <>
            <Text size="sm">
              {t('inspector.radar.ladderWarmup', {
                zCount: radar.warmup.z_count,
                zReq: radar.warmup.z_required,
              })}
            </Text>
            <Progress
              value={
                radar.warmup.z_required > 0
                  ? Math.min(100, (radar.warmup.z_count / radar.warmup.z_required) * 100)
                  : 0
              }
              size={4}
              color="blue"
              aria-label={t('inspector.radar.ladderTitle')}
            />
          </>
        ) : (
          radar.theoretical_ladder.map((rung) => (
            <Group key={rung.tier} justify="space-between" gap="xs" wrap="nowrap" maw={280}>
              <Text size="sm" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
                {t('inspector.radar.ladderRow', { tier: rung.tier + 1 })}
              </Text>
              <Text size="sm" fw={600} style={{ whiteSpace: 'nowrap' }}>
                {fmtPrice(rung.limit_price)}
              </Text>
              <Text size="xs" c="dimmed" style={{ whiteSpace: 'nowrap' }}>
                {t('inspector.radar.ladderDist', { dist: fmtPercent(rung.distance_pct, 2) })}
              </Text>
            </Group>
          ))
        )}
      </Column>
    </SimpleGrid>
  );
});
