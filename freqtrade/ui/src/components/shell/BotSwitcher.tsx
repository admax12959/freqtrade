import { ActionIcon, Group, Select, Tooltip } from '@mantine/core';
import { IconPlus } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { useNavigate } from 'react-router-dom';
import { useBotStore } from '@/store/botStore';

export function BotSwitcher() {
  const { t } = useTranslation('common');
  const navigate = useNavigate();
  const bots = useBotStore((s) => s.bots);
  const activeBotId = useBotStore((s) => s.activeBotId);
  const selectBot = useBotStore((s) => s.selectBot);

  const data = bots.map((b) => ({
    value: b.id,
    label: b.name,
  }));

  return (
    <Group gap="xs" wrap="nowrap" miw={0}>
      <Select
        size="xs"
        w={180}
        aria-label={t('app.switchBot')}
        placeholder={t('app.noBotSelected')}
        data={data}
        value={activeBotId}
        onChange={(value) => {
          if (value) {
            selectBot(value);
          }
        }}
        allowDeselect={false}
      />
      <Tooltip label={t('app.addBot')}>
        <ActionIcon
          size="sm"
          variant="light"
          aria-label={t('app.addBot')}
          onClick={() => navigate('/login?add=1')}
        >
          <IconPlus size={14} />
        </ActionIcon>
      </Tooltip>
    </Group>
  );
}
