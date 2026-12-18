import { memo } from 'react';
import { Box, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickBasketCoin } from '@/core/api/wickTypes';
import { NUM } from '../renderHints';
import { fmtPercent } from '../format';

type Heat = 'deep' | 'dropping' | 'rising' | 'flat';

function heatOf(coin: WickBasketCoin): Heat {
  if (coin.dd >= 0.005) return 'deep';
  if (coin.dropping || coin.dd >= 0.002) return 'dropping';
  if (coin.change_1m > 0.001) return 'rising';
  return 'flat';
}

/** Fill encodes the only meaning a tile carries; no borders. */
const HEAT_BG: Record<Heat, string> = {
  deep: 'var(--mantine-color-red-light)',
  dropping: 'var(--mantine-color-orange-light)',
  rising: 'var(--mantine-color-teal-light)',
  flat: 'var(--mantine-color-default-hover)',
};
const HEAT_TEXT: Record<Heat, string> = {
  deep: 'red',
  dropping: 'orange',
  rising: 'dimmed',
  flat: 'dimmed',
};

/** Live 15-coin reference basket: one red tile is a lone wick, a red field is a market-wide drop. */
export const MarketBreadthGrid = memo(function MarketBreadthGrid({ coins }: { coins: WickBasketCoin[] }) {
  const { t } = useTranslation('wick');
  return (
    <Stack gap="sm" data-testid="wick-breadth-heatmap">
      <Text size="xs" c="dimmed">
        {t('inspector.heatmap.subtitle')}
      </Text>
      {coins.length === 0 ? (
        <Text size="sm" c="dimmed">
          {t('inspector.heatmap.waiting')}
        </Text>
      ) : (
        <SimpleGrid cols={{ base: 3, sm: 5, lg: 8 }} spacing={6} style={NUM}>
          {coins.map((c) => {
            const heat = heatOf(c);
            return (
              <Box
                key={c.pair}
                px={8}
                py={6}
                data-heat={heat}
                style={{ background: HEAT_BG[heat], borderRadius: 'var(--mantine-radius-sm)' }}
              >
                <Group justify="space-between" gap={4} wrap="nowrap">
                  <Text size="xs" fw={700}>
                    {c.symbol}
                  </Text>
                  <Text size="xs" fw={600} c={HEAT_TEXT[heat]}>
                    -{fmtPercent(c.dd, 2)}
                  </Text>
                </Group>
              </Box>
            );
          })}
        </SimpleGrid>
      )}
    </Stack>
  );
});
