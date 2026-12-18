import { Box, Group, SimpleGrid, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickBasketCoin } from '@/core/api/wickTypes';
import { fmtPercent } from '../format';

function tileBg(coin: WickBasketCoin): string {
  if (coin.dd >= 0.005) return 'rgba(250, 82, 82, 0.24)';
  if (coin.dropping || coin.dd >= 0.002) return 'rgba(253, 126, 20, 0.20)';
  if (coin.change_1m > 0.001) return 'rgba(32, 201, 151, 0.14)';
  return 'var(--mantine-color-default)';
}

function tileBorder(coin: WickBasketCoin): string {
  if (coin.dd >= 0.005) return '1px solid var(--mantine-color-red-6)';
  if (coin.dropping || coin.dd >= 0.002) return '1px solid var(--mantine-color-orange-6)';
  return '1px solid var(--mantine-color-default-border)';
}

/** 15-coin live OKX reference heatmap making isolated wicks vs market-wide cascades visual. */
export function MarketBreadthGrid({ coins }: { coins: WickBasketCoin[] }) {
  const { t } = useTranslation('wick');
  const dropping = coins.filter((c) => c.dropping).length;

  return (
    <Stack gap={6} data-testid="wick-breadth-heatmap">
      <Group justify="space-between" align="baseline" wrap="wrap" gap="xs">
        <div>
          <Text size="sm" fw={600}>
            {t('inspector.heatmap.title')}
          </Text>
          <Text size="xs" c="dimmed">
            {t('inspector.heatmap.subtitle')}
          </Text>
        </div>
        {coins.length > 0 ? (
          <Text size="xs" fw={600} c={dropping / coins.length >= 0.3 ? 'red' : 'dimmed'}>
            {t('inspector.heatmap.summary', { dropping, total: coins.length })}
          </Text>
        ) : null}
      </Group>

      {coins.length === 0 ? (
        <Text size="xs" c="dimmed">
          {t('inspector.heatmap.waiting')}
        </Text>
      ) : (
        <SimpleGrid cols={{ base: 3, sm: 5, md: 5, lg: 8 }} spacing={6}>
          {coins.map((c) => (
            <Box
              key={c.pair}
              px={8}
              py={6}
              style={{
                background: tileBg(c),
                border: tileBorder(c),
                borderRadius: 5,
                fontVariantNumeric: 'tabular-nums',
              }}
            >
              <Group justify="space-between" gap={4} wrap="nowrap">
                <Text size="xs" fw={700}>
                  {c.symbol}
                </Text>
                <Text
                  size="xs"
                  fw={600}
                  c={c.dd >= 0.005 ? 'red' : c.dropping ? 'orange' : 'dimmed'}
                >
                  -{fmtPercent(c.dd, 2)}
                </Text>
              </Group>
            </Box>
          ))}
        </SimpleGrid>
      )}
    </Stack>
  );
}
