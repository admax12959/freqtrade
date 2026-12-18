import { useState } from 'react';
import { Button } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useTranslation } from 'react-i18next';
import { wickApi } from '@/core/api/wickApi';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';
import { ConfirmActionModal } from './ConfirmActionModal';
import { Text } from '@mantine/core';

/** Always available while the REST path works; never claims success before the server answers. */
export function HaltControl() {
  const { t } = useTranslation('wick');
  const botId = useBotStore((s) => s.activeBotId);
  const hb = useWickStore((s) => s.stream.hb);
  const mode = useWickStore((s) => s.stream.mode);
  const [opened, setOpened] = useState(false);
  const halted = hb !== null && hb.halted_reason !== null;

  if (!botId || hb === null) {
    return null;
  }

  const run = async () => {
    try {
      const res = await wickApi.haltOrResume(botId, {
        action: halted ? 'resume' : 'halt',
        confirm_symbol: halted && mode === 'live' ? 'RESUME' : undefined,
      });
      notifications.show({
        color: 'teal',
        message: halted ? t('shell.halt.resumed') : t('shell.halt.done'),
      });
      void res;
    } catch (err) {
      notifications.show({
        color: 'red',
        message: halted ? t('shell.halt.resumeFailed') : t('shell.halt.failed'),
      });
      throw err;
    }
  };

  return (
    <>
      <Button
        size="xs"
        variant={halted ? 'filled' : 'default'}
        color={halted ? 'teal' : undefined}
        onClick={() => setOpened(true)}
        data-testid="wick-halt-button"
      >
        {halted ? t('shell.halt.resumeButton') : t('shell.halt.button')}
      </Button>
      <ConfirmActionModal
        opened={opened}
        onClose={() => setOpened(false)}
        title={halted ? t('shell.halt.resumeTitle') : t('shell.halt.haltTitle')}
        body={
          <Text size="sm">
            {halted
              ? t('shell.halt.resumeBody', { reason: hb.halted_reason ?? '' })
              : t('shell.halt.haltBody')}
          </Text>
        }
        confirmLabel={halted ? t('shell.halt.resumeButton') : t('shell.halt.button')}
        typedText={halted && mode === 'live' ? t('shell.halt.resumeTyped') : undefined}
        danger={!halted}
        onConfirm={run}
      />
    </>
  );
}
