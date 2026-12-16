import { useCallback, useEffect, useState } from 'react';
import {
  ActionIcon,
  Badge,
  Button,
  Card,
  Grid,
  Group,
  Stack,
  Text,
  TextInput,
  Title,
  Tooltip,
} from '@mantine/core';
import { IconPlus, IconRefresh, IconTrash } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import type { BlacklistResponse, WhitelistResponse } from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';

export interface PairlistsTabProps {
  botId: string;
  onFocusPair?: (pair: string) => void;
}

export function PairlistsTab({ botId, onFocusPair }: PairlistsTabProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');

  const storeWhitelist = useBotStore((s) => s.runtimeByBot[botId]?.whitelist ?? []);
  const setWhitelist = useBotStore((s) => s.setWhitelist);

  const [wlMeta, setWlMeta] = useState<WhitelistResponse | null>(null);
  const [blData, setBlData] = useState<BlacklistResponse | null>(null);
  const [newEntry, setNewEntry] = useState('');
  const [loading, setLoading] = useState(false);

  const fetchLists = useCallback(async (targetBotId: string) => {
    const key = `trade:pairlists:${targetBotId}`;
    const token = resourceCoordinator.begin(key, targetBotId);
    setLoading(true);
    try {
      const [wlRes, blRes] = await Promise.allSettled([
        freqtradeApi.whitelist(targetBotId, { signal: token.signal }),
        freqtradeApi.blacklist(targetBotId, { signal: token.signal }),
      ]);
      if (!resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined)) {
        return;
      }
      if (wlRes.status === 'fulfilled') {
        setWlMeta(wlRes.value);
        setWhitelist(targetBotId, wlRes.value.whitelist);
      }
      if (blRes.status === 'fulfilled') {
        setBlData(blRes.value);
      }
    } finally {
      if (resourceCoordinator.isCurrent(token)) {
        setLoading(false);
      }
    }
  }, [setWhitelist]);

  useEffect(() => {
    void fetchLists(botId);
    return () => {
      resourceCoordinator.abort(`trade:pairlists:${botId}`);
    };
  }, [botId, fetchLists]);

  const whitelist = wlMeta?.whitelist ?? storeWhitelist;
  const blacklist = blData?.blacklist ?? [];

  const handleOptimisticAddBlacklist = () => {
    const entry = newEntry.trim();
    if (!entry) {
      return;
    }
    setNewEntry('');

    void runOptimisticEntityMutation({
      entityKey: `blacklist:${botId}:${entry}`,
      applyOptimistic: () => {
        setBlData((prev) => {
          const base = prev ?? {
            blacklist: [],
            blacklist_expanded: [],
            errors: {},
            length: 0,
            method: [],
          };
          if (base.blacklist.includes(entry)) {
            return base;
          }
          const next = [...base.blacklist, entry];
          return { ...base, blacklist: next, length: next.length };
        });
      },
      rollbackEntity: () => {
        setBlData((prev) => {
          if (!prev) {
            return prev;
          }
          const next = prev.blacklist.filter((item) => item !== entry);
          return { ...prev, blacklist: next, length: next.length };
        });
      },
      execute: () => freqtradeApi.addBlacklist(botId, [entry]),
      onSuccess: (res) => {
        setBlData(res);
      },
      errorTitle: t('trade.blacklistAddFailed'),
    });
  };

  const handleOptimisticDeleteBlacklist = (entry: string) => {
    void runOptimisticEntityMutation({
      entityKey: `blacklist:${botId}:${entry}`,
      applyOptimistic: () => {
        setBlData((prev) => {
          if (!prev) {
            return prev;
          }
          const next = prev.blacklist.filter((item) => item !== entry);
          return { ...prev, blacklist: next, length: next.length };
        });
      },
      rollbackEntity: () => {
        setBlData((prev) => {
          const base = prev ?? {
            blacklist: [],
            blacklist_expanded: [],
            errors: {},
            length: 0,
            method: [],
          };
          if (base.blacklist.includes(entry)) {
            return base;
          }
          const next = [...base.blacklist, entry];
          return { ...base, blacklist: next, length: next.length };
        });
      },
      execute: () => freqtradeApi.deleteBlacklist(botId, [entry]),
      onSuccess: (res) => {
        setBlData(res);
      },
      errorTitle: t('trade.blacklistDeleteFailed'),
    });
  };

  return (
    <Stack gap="sm">
      <Group justify="flex-end">
        <Button
          size="xs"
          variant="subtle"
          leftSection={<IconRefresh size={14} />}
          loading={loading}
          onClick={() => void fetchLists(botId)}
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      <Grid gutter="md">
        <Grid.Col span={{ base: 12, md: 6 }}>
          <Card withBorder radius="md" p="md" h="100%">
            <Stack gap="sm">
              <Group justify="space-between" wrap="wrap">
                <Title order={5}>
                  {t('trade.whitelistTitle', { count: whitelist.length })}
                </Title>
                {wlMeta?.method && wlMeta.method.length > 0 ? (
                  <Group gap={4}>
                    {wlMeta.method.map((m) => (
                      <Badge key={m} size="xs" variant="outline" color="gray">
                        {m}
                      </Badge>
                    ))}
                  </Group>
                ) : null}
              </Group>

              {whitelist.length === 0 ? (
                <Text size="sm" c="dimmed">
                  {t('trade.whitelistEmpty')}
                </Text>
              ) : (
                <Group gap="xs" wrap="wrap">
                  {whitelist.map((pair) => (
                    <Badge
                      key={pair}
                      variant="light"
                      color="teal"
                      style={{ cursor: onFocusPair ? 'pointer' : 'default' }}
                      onClick={() => onFocusPair?.(pair)}
                    >
                      {pair}
                    </Badge>
                  ))}
                </Group>
              )}
            </Stack>
          </Card>
        </Grid.Col>

        <Grid.Col span={{ base: 12, md: 6 }}>
          <Card withBorder radius="md" p="md" h="100%">
            <Stack gap="sm">
              <Group justify="space-between" wrap="wrap">
                <Title order={5}>
                  {t('trade.blacklistTitle', { count: blacklist.length })}
                </Title>
                {blData && blData.blacklist_expanded.length > 0 ? (
                  <Badge size="xs" variant="light" color="red">
                    {t('trade.blacklistExpanded', { count: blData.blacklist_expanded.length })}
                  </Badge>
                ) : null}
              </Group>

              <Group gap="xs" align="flex-end">
                <TextInput
                  size="xs"
                  flex={1}
                  placeholder={t('trade.blacklistInputPlaceholder')}
                  value={newEntry}
                  onChange={(e) => setNewEntry(e.currentTarget.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      handleOptimisticAddBlacklist();
                    }
                  }}
                />
                <Button
                  size="xs"
                  color="red"
                  variant="light"
                  leftSection={<IconPlus size={14} />}
                  disabled={!newEntry.trim()}
                  onClick={handleOptimisticAddBlacklist}
                >
                  {t('trade.blacklistAdd')}
                </Button>
              </Group>

              {blacklist.length === 0 ? (
                <Text size="sm" c="dimmed">
                  {t('trade.blacklistEmpty')}
                </Text>
              ) : (
                <Group gap="xs" wrap="wrap">
                  {blacklist.map((entry) => (
                    <Badge
                      key={entry}
                      color="red"
                      variant="light"
                      pr={4}
                      rightSection={
                        <Tooltip label={tCommon('app.delete')}>
                          <ActionIcon
                            size="xs"
                            color="red"
                            variant="transparent"
                            aria-label={tCommon('app.delete')}
                            onClick={() => handleOptimisticDeleteBlacklist(entry)}
                          >
                            <IconTrash size={12} />
                          </ActionIcon>
                        </Tooltip>
                      }
                    >
                      {entry}
                    </Badge>
                  ))}
                </Group>
              )}
            </Stack>
          </Card>
        </Grid.Col>
      </Grid>
    </Stack>
  );
}
