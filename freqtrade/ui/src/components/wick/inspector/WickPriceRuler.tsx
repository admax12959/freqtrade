import { Box, Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { fmtPercent, fmtPrice } from '../format';

interface Marker {
  key: string;
  label: string;
  price: number;
  color: string;
  emphasis?: boolean;
  top?: boolean;
}

/** Spatial horizontal price ruler showing spot, 1m wick tip, OKX ref, and 3-tier bid defenses. */
export function WickPriceRuler({ frame }: { frame: WickStateFrame }) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  const spot = radar?.own_price ?? frame.price;
  if (!radar || spot === null || !Number.isFinite(spot) || spot <= 0) {
    return null;
  }

  const markers: Marker[] = [];
  for (const rung of radar.theoretical_ladder) {
    markers.push({
      key: `tier-${rung.tier}`,
      label: t('inspector.ruler.tierLabel', { tier: rung.tier + 1 }),
      price: rung.limit_price,
      color: rung.tier === 0 ? 'var(--mantine-color-cyan-5)' : 'var(--mantine-color-blue-6)',
      top: false,
    });
  }
  if (radar.own_candle_low && radar.own_candle_low > 0) {
    markers.push({
      key: 'low',
      label: t('inspector.ruler.lowLabel'),
      price: radar.own_candle_low,
      color: 'var(--mantine-color-orange-5)',
      top: false,
    });
  }
  if (radar.ref_price && radar.ref_price > 0) {
    markers.push({
      key: 'ref',
      label: t('inspector.ruler.refLabel'),
      price: radar.ref_price,
      color: 'var(--mantine-color-violet-4)',
      top: true,
    });
  }
  markers.push({
    key: 'live',
    label: t('inspector.ruler.liveLabel'),
    price: spot,
    color: 'var(--mantine-color-teal-4)',
    emphasis: true,
    top: true,
  });
  if (radar.own_candle_high && radar.own_candle_high > spot) {
    markers.push({
      key: 'high',
      label: t('inspector.ruler.highLabel'),
      price: radar.own_candle_high,
      color: 'var(--mantine-color-gray-5)',
      top: true,
    });
  }

  const prices = markers.map((m) => m.price);
  const rawMin = Math.min(...prices);
  const rawMax = Math.max(...prices);
  const span = Math.max(rawMax - rawMin, spot * 0.005);
  const lo = rawMin - span * 0.08;
  const hi = rawMax + span * 0.08;
  const pos = (p: number) => Math.max(2, Math.min(98, ((p - lo) / (hi - lo)) * 100));

  const tier1 = radar.theoretical_ladder[0] ?? null;
  const lowPos = radar.own_candle_low ? pos(radar.own_candle_low) : pos(spot);
  const spotPos = pos(spot);
  const tier1Pos = tier1 ? pos(tier1.limit_price) : null;
  const gapToT1 = tier1 && spot > 0 ? Math.max(0, (spot - tier1.limit_price) / spot) : null;

  return (
    <Box
      p="sm"
      data-testid="wick-price-ruler"
      style={{
        border: '1px solid var(--mantine-color-default-border)',
        borderRadius: 6,
        fontVariantNumeric: 'tabular-nums',
      }}
    >
      <Stack gap={6}>
        <Group justify="space-between" align="baseline" wrap="wrap" gap="xs">
          <div>
            <Text size="sm" fw={600}>
              {t('inspector.ruler.title')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('inspector.ruler.subtitle')}
            </Text>
          </div>
          {gapToT1 !== null ? (
            <Text size="xs" fw={600} c="cyan">
              {t('inspector.ruler.gapToTier1', { dist: fmtPercent(gapToT1, 2) })}
            </Text>
          ) : null}
        </Group>

        <Box pos="relative" h={68} my={4}>
          {/* Base track */}
          <Box
            pos="absolute"
            top={32}
            left={0}
            right={0}
            h={6}
            style={{ background: 'var(--mantine-color-dark-5)', borderRadius: 3 }}
          />
          {/* Catch zone left of Tier 1 */}
          {tier1Pos !== null ? (
            <Box
              pos="absolute"
              top={32}
              left={0}
              w={`${tier1Pos}%`}
              h={6}
              style={{
                background: 'rgba(21, 170, 191, 0.28)',
                borderRadius: '3px 0 0 3px',
              }}
            />
          ) : null}
          {/* Active 1m lower wick tail between 1m low and live spot */}
          {spotPos > lowPos ? (
            <Box
              pos="absolute"
              top={31}
              left={`${lowPos}%`}
              w={`${spotPos - lowPos}%`}
              h={8}
              style={{ background: 'rgba(253, 126, 20, 0.7)', borderRadius: 2 }}
            />
          ) : null}

          {markers.map((m) => {
            const x = pos(m.price);
            return (
              <Box
                key={m.key}
                pos="absolute"
                left={`${x}%`}
                top={m.top ? 2 : 28}
                style={{ transform: 'translateX(-50%)', pointerEvents: 'none', whiteSpace: 'nowrap' }}
              >
                {m.top ? (
                  <Stack gap={1} align="center">
                    <Text fz={10} fw={m.emphasis ? 700 : 500} c={m.color} lh={1.1}>
                      {m.label}
                    </Text>
                    <Box
                      w={m.emphasis ? 10 : 6}
                      h={m.emphasis ? 10 : 6}
                      mt={6}
                      style={{
                        borderRadius: '50%',
                        background: m.color,
                        border: m.emphasis ? '2px solid var(--mantine-color-body)' : undefined,
                      }}
                    />
                  </Stack>
                ) : (
                  <Stack gap={2} align="center">
                    <Box w={2} h={14} style={{ background: m.color }} />
                    <Text fz={10} fw={600} c={m.color} lh={1.1}>
                      {m.label}
                    </Text>
                    <Text fz={10} c="dimmed" lh={1}>
                      {fmtPrice(m.price)}
                    </Text>
                  </Stack>
                )}
              </Box>
            );
          })}
        </Box>
      </Stack>
    </Box>
  );
}
