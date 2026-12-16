import {
  Card,
  Divider,
  Group,
  NumberInput,
  SegmentedControl,
  Stack,
  Switch,
  Text,
  Title,
  useMantineColorScheme,
} from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { changeAppLocale } from '@/i18n';
import { type AppLocale, type TradeLayoutPreset, useUiStore } from '@/store/uiStore';

export function UiPreferencesTab() {
  const { t } = useTranslation('ops');
  const { colorScheme, setColorScheme } = useMantineColorScheme();

  const locale = useUiStore((s) => s.locale);
  const setLocale = useUiStore((s) => s.setLocale);
  const tradeLayout = useUiStore((s) => s.tradeLayout);
  const setTradeLayout = useUiStore((s) => s.setTradeLayout);
  const autoRefreshMs = useUiStore((s) => s.autoRefreshMs);
  const setAutoRefreshMs = useUiStore((s) => s.setAutoRefreshMs);
  const llmLogsAutoRefresh = useUiStore((s) => s.llmLogsAutoRefresh);
  const setLlmLogsAutoRefresh = useUiStore((s) => s.setLlmLogsAutoRefresh);

  const handleLocaleChange = (val: string) => {
    const next: AppLocale = val === 'en' ? 'en' : 'zh-CN';
    setLocale(next);
    changeAppLocale(next);
  };

  return (
    <Card withBorder radius="md" p="lg">
      <Stack gap="md">
        <Stack gap={2}>
          <Title order={5}>{t('settings.ui.sectionTitle')}</Title>
          <Text size="xs" c="dimmed">
            {t('settings.ui.sectionDesc')}
          </Text>
        </Stack>

        <Divider />

        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Stack gap={2} maw={480}>
            <Text size="sm" fw={500}>
              {t('settings.ui.localeLabel')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('settings.ui.localeDesc')}
            </Text>
          </Stack>
          <SegmentedControl
            aria-label={t('settings.ui.localeLabel')}
            value={locale}
            onChange={handleLocaleChange}
            data={[
              { label: t('settings.ui.localeZh'), value: 'zh-CN' },
              { label: t('settings.ui.localeEn'), value: 'en' },
            ]}
          />
        </Group>

        <Divider />

        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Stack gap={2} maw={480}>
            <Text size="sm" fw={500}>
              {t('settings.ui.colorSchemeLabel')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('settings.ui.colorSchemeDesc')}
            </Text>
          </Stack>
          <SegmentedControl
            aria-label={t('settings.ui.colorSchemeLabel')}
            value={colorScheme}
            onChange={(val) => setColorScheme(val as 'dark' | 'light' | 'auto')}
            data={[
              { label: t('settings.ui.schemeDark'), value: 'dark' },
              { label: t('settings.ui.schemeLight'), value: 'light' },
              { label: t('settings.ui.schemeAuto'), value: 'auto' },
            ]}
          />
        </Group>

        <Divider />

        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Stack gap={2} maw={480}>
            <Text size="sm" fw={500}>
              {t('settings.ui.tradeLayoutLabel')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('settings.ui.tradeLayoutDesc')}
            </Text>
          </Stack>
          <SegmentedControl
            aria-label={t('settings.ui.tradeLayoutLabel')}
            value={tradeLayout}
            onChange={(val) => setTradeLayout(val as TradeLayoutPreset)}
            data={[
              { label: t('settings.ui.layoutSplit'), value: 'split' },
              { label: t('settings.ui.layoutTable'), value: 'table' },
              { label: t('settings.ui.layoutChart'), value: 'chart' },
            ]}
          />
        </Group>

        <Divider />

        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Stack gap={2} maw={480}>
            <Text size="sm" fw={500}>
              {t('settings.ui.autoRefreshLabel')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('settings.ui.autoRefreshDesc')}
            </Text>
          </Stack>
          <NumberInput
            aria-label={t('settings.ui.autoRefreshLabel')}
            value={autoRefreshMs}
            onChange={(val) => {
              if (typeof val === 'number' && Number.isFinite(val)) {
                setAutoRefreshMs(val);
              }
            }}
            min={2000}
            max={120000}
            step={1000}
            suffix=" ms"
            w={160}
          />
        </Group>

        <Divider />

        <Group justify="space-between" align="center" wrap="wrap" gap="sm">
          <Stack gap={2} maw={480}>
            <Text size="sm" fw={500}>
              {t('settings.ui.llmAutoRefreshLabel')}
            </Text>
            <Text size="xs" c="dimmed">
              {t('settings.ui.llmAutoRefreshDesc')}
            </Text>
          </Stack>
          <Switch
            aria-label={t('settings.ui.llmAutoRefreshLabel')}
            checked={llmLogsAutoRefresh}
            onChange={(e) => setLlmLogsAutoRefresh(e.currentTarget.checked)}
          />
        </Group>
      </Stack>
    </Card>
  );
}
