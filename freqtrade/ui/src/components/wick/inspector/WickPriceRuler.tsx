import { memo } from 'react';
import { Box, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickStateFrame } from '@/core/api/wickTypes';
import { NUM } from '../renderHints';
import { fmtPrice } from '../format';

interface Marker {
  key: string;
  label: string;
  price: number;
  color: string;
  emphasis?: boolean;
  top?: boolean;
}

interface PositionedMarker extends Marker {
  x: number;
  labelX: number;
}

/**
 * 1D collision avoidance: keep real price dot/tick at `x`, while spreading labels
 * monotonically apart by at least `minGap` percent within [6, 94].
 */
function spreadMarkers(items: Marker[], pos: (p: number) => number, minGap = 16): PositionedMarker[] {
  const ordered: PositionedMarker[] = items
    .map((m) => {
      const x = pos(m.price);
      return { ...m, x, labelX: Math.max(6, Math.min(94, x)) };
    })
    .sort((a, b) => a.x - b.x);
  for (let i = 1; i < ordered.length; i++) {
    if (ordered[i].labelX - ordered[i - 1].labelX < minGap) {
      ordered[i].labelX = ordered[i - 1].labelX + minGap;
    }
  }
  const n = ordered.length;
  if (n > 0 && ordered[n - 1].labelX > 94) {
    ordered[n - 1].labelX = 94;
    for (let i = n - 2; i >= 0; i--) {
      if (ordered[i + 1].labelX - ordered[i].labelX < minGap) {
        ordered[i].labelX = Math.max(6, ordered[i + 1].labelX - minGap);
      }
    }
  }
  return ordered;
}

/** Spatial horizontal price ruler showing spot, 1m wick tip, OKX ref, and 3-tier bid defenses. */
export const WickPriceRuler = memo(function WickPriceRuler({ frame }: { frame: WickStateFrame }) {
  const { t } = useTranslation('wick');
  const radar = frame.wick_radar ?? null;
  const spot = radar?.own_price ?? frame.price;
  if (!radar || spot === null || !Number.isFinite(spot) || spot <= 0) {
    return null;
  }

  const markers: Marker[] = [];
  // Coalesce identical-price ladder tiers so overlapping T1/T2/T3 never ghost-print on top of each other.
  const ladderGroups: Array<{ tiers: number[]; price: number }> = [];
  for (const rung of radar.theoretical_ladder) {
    const existing = ladderGroups.find(
      (g) => Math.abs(g.price - rung.limit_price) <= Math.max(1e-9, rung.limit_price * 1e-5),
    );
    if (existing) {
      existing.tiers.push(rung.tier);
    } else {
      ladderGroups.push({ tiers: [rung.tier], price: rung.limit_price });
    }
  }
  for (const g of ladderGroups) {
    const first = g.tiers[0];
    const last = g.tiers[g.tiers.length - 1];
    const label =
      g.tiers.length === 1
        ? t('inspector.ruler.tierLabel', { tier: first + 1 })
        : `T${first + 1}-T${last + 1}`;
    markers.push({
      key: `tier-${g.tiers.join('-')}`,
      label,
      price: g.price,
      color: first === 0 ? 'var(--mantine-color-cyan-5)' : 'var(--mantine-color-blue-6)',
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
  const topMarkers = spreadMarkers(
    markers.filter((m) => m.top),
    pos,
    18,
  );
  const bottomMarkers = spreadMarkers(
    markers.filter((m) => !m.top),
    pos,
    18,
  );

  return (
    <Box data-testid="wick-price-ruler" style={NUM}>
      <Stack gap={6}>
        <Text size="xs" c="dimmed">
          <Text span size="xs" fw={600} c="var(--mantine-color-text)" mr={8}>
            {t('inspector.ruler.title')}
          </Text>
          {t('inspector.ruler.subtitle')}
        </Text>

        <Box pos="relative" h={76} my={4}>
          {/* Base track */}
          <Box
            pos="absolute"
            top={34}
            left={0}
            right={0}
            h={6}
            style={{ background: 'var(--mantine-color-default-border)', borderRadius: 3 }}
          />
          {/* Catch zone left of Tier 1 */}
          {tier1Pos !== null ? (
            <Box
              pos="absolute"
              top={34}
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
              top={33}
              left={`${lowPos}%`}
              w={`${spotPos - lowPos}%`}
              h={8}
              style={{ background: 'rgba(253, 126, 20, 0.7)', borderRadius: 2 }}
            />
          ) : null}

          {topMarkers.map((m) => (
            <Box key={m.key}>
              <Box
                pos="absolute"
                left={`${m.x}%`}
                top={m.emphasis ? 32 : 34}
                w={m.emphasis ? 10 : 6}
                h={m.emphasis ? 10 : 6}
                style={{
                  transform: 'translateX(-50%)',
                  borderRadius: '50%',
                  background: m.color,
                  border: m.emphasis ? '2px solid var(--mantine-color-body)' : undefined,
                  pointerEvents: 'none',
                }}
              />
              <Text
                pos="absolute"
                left={`${m.labelX}%`}
                top={4}
                fz={10}
                fw={m.emphasis ? 700 : 500}
                c={m.color}
                lh={1.1}
                style={{
                  transform: 'translateX(-50%)',
                  whiteSpace: 'nowrap',
                  pointerEvents: 'none',
                }}
              >
                {m.label}
              </Text>
            </Box>
          ))}

          {bottomMarkers.map((m) => (
            <Box key={m.key}>
              <Box
                pos="absolute"
                left={`${m.x}%`}
                top={30}
                w={2}
                h={14}
                style={{
                  transform: 'translateX(-50%)',
                  background: m.color,
                  pointerEvents: 'none',
                }}
              />
              <Stack
                pos="absolute"
                left={`${m.labelX}%`}
                top={46}
                gap={1}
                align="center"
                style={{
                  transform: 'translateX(-50%)',
                  whiteSpace: 'nowrap',
                  pointerEvents: 'none',
                }}
              >
                <Text fz={10} fw={600} c={m.color} lh={1.1}>
                  {m.label}
                </Text>
                <Text fz={10} c="dimmed" lh={1}>
                  {fmtPrice(m.price)}
                </Text>
              </Stack>
            </Box>
          ))}
        </Box>
      </Stack>
    </Box>
  );
});
