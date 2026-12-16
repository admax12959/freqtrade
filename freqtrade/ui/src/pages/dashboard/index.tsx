import { useState } from 'react';
import { Alert, Group, SegmentedControl, Stack, Text, Title } from '@mantine/core';
import { IconInfoCircle } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { BotCapabilityGuard, PageErrorBoundary } from '@/core/capability/BotCapabilityGuard';
import { useBotStore } from '@/store/botStore';
import { MultiBotDashboard } from './MultiBotDashboard';
import { SingleBotDashboard } from './SingleBotDashboard';

type DashboardViewMode = 'single' | 'multi';

export function DashboardPage() {
  const { t } = useTranslation('trading');
  const activeBotId = useBotStore((s) => s.activeBotId);
  const bots = useBotStore((s) => s.bots);
  const activeRunMode = useBotStore((s) =>
    s.activeBotId ? (s.runtimeByBot[s.activeBotId]?.runMode ?? 'unknown') : 'unknown',
  );
  const [viewMode, setViewMode] = useState<DashboardViewMode>('single');

  return (
    <PageErrorBoundary fallbackTitle={t('dashboard.title')}>
      <Stack gap="md">
        <Group justify="space-between" wrap="wrap" gap="sm">
          <Title order={3}>{t('dashboard.title')}</Title>
          <SegmentedControl
            size="sm"
            value={viewMode}
            onChange={(v) => setViewMode(v as DashboardViewMode)}
            data={[
              { value: 'single', label: t('dashboard.modeSingle') },
              {
                value: 'multi',
                label: `${t('dashboard.modeMulti')} (${bots.length})`,
                disabled: bots.length === 0,
              },
            ]}
          />
        </Group>

        {bots.length === 0 ? (
          <Alert color="blue" variant="light" icon={<IconInfoCircle size={16} />}>
            <Text size="sm">{t('dashboard.noBotsConfigured')}</Text>
          </Alert>
        ) : viewMode === 'multi' ? (
          <MultiBotDashboard />
        ) : activeBotId ? (
          <BotCapabilityGuard required="trading" runMode={activeRunMode}>
            <SingleBotDashboard botId={activeBotId} />
          </BotCapabilityGuard>
        ) : (
          <Alert color="blue" variant="light" icon={<IconInfoCircle size={16} />}>
            <Text size="sm">{t('dashboard.noBotsConfigured')}</Text>
          </Alert>
        )}
      </Stack>
    </PageErrorBoundary>
  );
}
