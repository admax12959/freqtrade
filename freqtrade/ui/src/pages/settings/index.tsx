import { useState } from 'react';
import { Stack, Tabs, Text, Title } from '@mantine/core';
import { IconAdjustments, IconCpu, IconServer } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { BotManagerTab } from './BotManagerTab';
import { SystemInfoTab } from './SystemInfoTab';
import { UiPreferencesTab } from './UiPreferencesTab';

type SettingsTabKey = 'ui' | 'bots' | 'system';

export function SettingsPage() {
  const { t } = useTranslation('ops');
  const [activeTab, setActiveTab] = useState<SettingsTabKey>('ui');

  return (
    <Stack gap="md">
      <Stack gap={2}>
        <Title order={3}>{t('settings.title')}</Title>
        <Text size="sm" c="dimmed">
          {t('settings.subtitle')}
        </Text>
      </Stack>

      <Tabs
        value={activeTab}
        onChange={(val) => setActiveTab((val as SettingsTabKey) || 'ui')}
        keepMounted={false}
      >
        <Tabs.List mb="md">
          <Tabs.Tab value="ui" leftSection={<IconAdjustments size={15} />}>
            {t('settings.tabs.ui')}
          </Tabs.Tab>
          <Tabs.Tab value="bots" leftSection={<IconServer size={15} />}>
            {t('settings.tabs.bots')}
          </Tabs.Tab>
          <Tabs.Tab value="system" leftSection={<IconCpu size={15} />}>
            {t('settings.tabs.system')}
          </Tabs.Tab>
        </Tabs.List>

        <Tabs.Panel value="ui">
          <UiPreferencesTab />
        </Tabs.Panel>

        <Tabs.Panel value="bots">
          <BotManagerTab />
        </Tabs.Panel>

        <Tabs.Panel value="system">
          <SystemInfoTab />
        </Tabs.Panel>
      </Tabs>
    </Stack>
  );
}
