import { Box, Group, Progress, SimpleGrid, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { fmtNumber, fmtPercent, fmtPrice } from '../format';

function fmtSpread(bps: number | null | undefined): string {
  if (bps === null || bps === undefined || !Number.isFinite(bps)) {
    return '--';
  }
  const sign = bps >= 0 ? '+' : '';
  return `${sign}${bps.toFixed(1)} bps`;
}

export function WickRadarStrip({ frame }: { frame: WickStateFrame }) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  if (!radar) {
    return null;
  }
  const tier1 = radar.theoretical_ladder[0] ?? null;
  const depthProgress =
    tier1 && tier1.depth > 0 ? Math.min(100, (radar.own_wick_dd / tier1.depth) * 100) : 0;
  const breadthRatio = radar.basket_breadth ?? 0;
  const breadthPct = Math.min(100, breadthRatio * 100);
  const breadthColor = breadthRatio >= 0.3 ? 'red' : breadthRatio >= 0.15 ? 'yellow' : 'teal';
  const breadthHint =
    breadthRatio >= 0.3
      ? t('inspector.radar.breadthPanic')
      : breadthRatio >= 0.15
        ? t('inspector.radar.breadthMixed')
        : t('inspector.radar.breadthCalm');

  const cellStyle = {
    padding: '10px 12px',
    border: '1px solid var(--mantine-color-default-border)',
    borderRadius: 6,
    fontVariantNumeric: 'tabular-nums' as const,
  };

  return (
    <SimpleGrid cols={{ base: 1, sm: 2, lg: 4 }} spacing="sm" data-testid="wick-radar-strip">
      <Box style={cellStyle}>
        <Stack gap={4}>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.depthTitle')}
          </Text>
          <Text fz={22} fw={700} c={radar.own_wick_z >= 2.5 ? 'red' : undefined}>
            -{fmtPercent(radar.own_wick_dd, 2)}
          </Text>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.depthSub', {
              z: fmtNumber(radar.own_wick_z, 1),
              rebound: fmtPercent(radar.own_rebound_ratio, 0),
            })}
          </Text>
          <Progress
            value={depthProgress}
            size={4}
            color={depthProgress >= 80 ? 'red' : depthProgress >= 40 ? 'orange' : 'blue'}
            aria-label={t('inspector.radar.depthProgressLabel')}
          />
        </Stack>
      </Box>

      <Box style={cellStyle}>
        <Stack gap={4}>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.venueTitle')}
          </Text>
          <Group justify="space-between" gap="xs">
            <Text size="sm" fw={600}>
              {t('inspector.radar.venueOwn', { price: fmtPrice(radar.own_price ?? frame.price) })}
            </Text>
          </Group>
          <Text size="sm" c="dimmed">
            {t('inspector.radar.venueRef', { price: fmtPrice(radar.ref_price) })}
          </Text>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.venueSpread', {
              spread: fmtSpread(radar.venue_spread_bps),
              rho:
                radar.rho_venue_live !== null && Number.isFinite(radar.rho_venue_live)
                  ? fmtPercent(radar.rho_venue_live, 0)
                  : t('inspector.radar.noData'),
            })}
          </Text>
        </Stack>
      </Box>

      <Box style={cellStyle}>
        <Stack gap={4}>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.breadthTitle')}
          </Text>
          <Text fz={18} fw={700} c={breadthRatio >= 0.3 ? 'red' : undefined}>
            {t('inspector.radar.breadthCount', {
              dropping: radar.basket_dropping,
              total: radar.basket_total,
            })}
          </Text>
          <Progress
            value={breadthPct}
            size={4}
            color={breadthColor}
            aria-label={t('inspector.radar.breadthTitle')}
          />
          <Text size="xs" c="dimmed">
            {breadthHint}
          </Text>
        </Stack>
      </Box>

      <Box style={cellStyle}>
        <Stack gap={4}>
          <Text size="xs" c="dimmed">
            {t('inspector.radar.ladderTitle')}
          </Text>
          {radar.theoretical_ladder.length === 0 ? (
            <>
              <Text size="sm" fw={600}>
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
              <Group key={rung.tier} justify="space-between" gap="xs" wrap="nowrap">
                <Text size="xs" c="dimmed">
                  {t('inspector.radar.ladderRow', {
                    tier: rung.tier + 1,
                    pct: `${(rung.alpha * 100).toFixed(rung.alpha >= 0.995 ? 1 : 0)}%`,
                  })}
                </Text>
                <Text size="xs" fw={600}>
                  {fmtPrice(rung.limit_price)} ({t('inspector.radar.ladderDist', { dist: fmtPercent(rung.distance_pct, 2) })})
                </Text>
              </Group>
            ))
          )}
        </Stack>
      </Box>
    </SimpleGrid>
  );
}
