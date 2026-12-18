import { useEffect } from 'react';
import { Badge, Group, Stack, Text } from '@mantine/core';
import { Outlet } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { HaltControl } from '@/components/wick/HaltControl';
import { ModeBadge } from '@/components/wick/ModeBadge';
import { WickBannerView } from '@/components/wick/WickBannerView';
import { wickStream } from '@/core/wick/WickStream';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';

const CONN_COLOR = {
  live: 'teal',
  stale: 'yellow',
  resyncing: 'yellow',
  connecting: 'gray',
  degraded_rest: 'yellow',
  closed: 'gray',
} as const;

/** Owns the stream lifetime and the persistent mode / link / halt strip for all wick pages. */
export function WickLayout() {
  const { t } = useTranslation('wick');
  const botId = useBotStore((s) => s.activeBotId);
  const conn = useWickStore((s) => s.conn);
  const executionPolicy = useWickStore((s) => s.stream.executionPolicy);

  useEffect(() => {
    if (!botId) {
      return undefined;
    }
    wickStream.start(botId);
    return () => wickStream.stop();
  }, [botId]);

  return (
    <Stack gap="sm" data-testid="wick-layout">
      <Group justify="space-between" wrap="nowrap">
        <Group gap="sm">
          <ModeBadge />
          {executionPolicy === 'observe_only' ? (
            <Badge
              color="indigo"
              variant="light"
              data-testid="wick-policy-badge"
              data-policy={executionPolicy}
            >
              {t('enums.policy.observe_only')}
            </Badge>
          ) : null}
          <Badge color={CONN_COLOR[conn]} variant="dot" data-testid="wick-conn-badge" data-conn={conn}>
            {t(`shell.conn.${conn}`)}
          </Badge>
        </Group>
        <HaltControl />
      </Group>
      <WickBannerView />
      {botId ? <Outlet /> : <Text c="dimmed">{t('shell.conn.closed')}</Text>}
    </Stack>
  );
}
