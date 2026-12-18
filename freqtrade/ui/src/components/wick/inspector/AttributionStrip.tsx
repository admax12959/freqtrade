import { memo } from 'react';
import { Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickAttribution } from '@/core/api/wickTypes';
import { fmtNumber, fmtPercent } from '../format';

function Item({ label, value }: { label: string; value: string }) {
  return (
    <Stack gap={0}>
      <Text size="xs" c="dimmed">
        {label}
      </Text>
      <Text size="sm" fw={600}>
        {value}
      </Text>
    </Stack>
  );
}

export const AttributionStrip = memo(function AttributionStrip({ attribution }: { attribution: WickAttribution }) {
  const { t } = useTranslation('wick');
  return (
    <Stack gap={4} data-testid="wick-attribution" data-status={attribution.status}>
      <Text size="sm" fw={600}>
        {t('inspector.attribution.title')}
      </Text>
      {attribution.status === 'NONE' ? (
        <Text size="sm" c="dimmed">
          {t('inspector.attribution.none')}
        </Text>
      ) : (
        <Group gap="xl" wrap="wrap">
          <Item label={t('inspector.attribution.rLocal')} value={fmtPercent(attribution.r_local, 2)} />
          {attribution.status === 'PENDING' ? (
            <Text size="sm" c="dimmed">
              {t('inspector.attribution.pending', { seconds: Math.max(0, Math.round(attribution.remaining_s ?? 0)) })}
            </Text>
          ) : (
            <>
              <Item label={t('inspector.attribution.rRef')} value={fmtPercent(attribution.r_ref, 2)} />
              <Item label={t('inspector.attribution.rho')} value={fmtNumber(attribution.rho_venue, 2)} />
              <Item label={t('inspector.attribution.breadth')} value={fmtPercent(attribution.breadth, 0)} />
              <Item label={t('inspector.attribution.majorZ')} value={fmtNumber(attribution.major_z, 2)} />
              <Item
                label={t('inspector.attribution.regime')}
                value={attribution.regime ? t(`enums.regime.${attribution.regime}`) : '-'}
              />
            </>
          )}
        </Group>
      )}
    </Stack>
  );
});
