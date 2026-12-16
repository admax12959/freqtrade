import { useState } from 'react';
import {
  ActionIcon,
  Autocomplete,
  Badge,
  Button,
  Group,
  Modal,
  SegmentedControl,
  Stack,
  Table,
  Text,
  TextInput,
  Tooltip,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconLockPlus, IconRefresh, IconTrash } from '@tabler/icons-react';
import dayjs from 'dayjs';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import type { LockModel } from '@/core/api/types';
import { useBotStore } from '@/store/botStore';

export interface PairLocksTabProps {
  botId: string;
}

export function PairLocksTab({ botId }: PairLocksTabProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');

  const locks = useBotStore((s) => s.runtimeByBot[botId]?.locks ?? []);
  const whitelist = useBotStore((s) => s.runtimeByBot[botId]?.whitelist ?? []);
  const setLocks = useBotStore((s) => s.setLocks);

  const [modalOpen, setModalOpen] = useState(false);
  const [pair, setPair] = useState('');
  const [side, setSide] = useState('*');
  const [untilIso, setUntilIso] = useState(() =>
    dayjs().add(6, 'hour').toISOString().replace(/\.\d{3}Z$/, 'Z'),
  );
  const [reason, setReason] = useState('');
  const [creating, setCreating] = useState(false);
  const [refreshing, setRefreshing] = useState(false);

  const handleRefresh = async () => {
    setRefreshing(true);
    try {
      const res = await freqtradeApi.locks(botId);
      setLocks(botId, res.locks);
    } finally {
      setRefreshing(false);
    }
  };

  const applyDurationPreset = (hours: number) => {
    setUntilIso(dayjs().add(hours, 'hour').toISOString().replace(/\.\d{3}Z$/, 'Z'));
  };

  const handleCreateLock = async () => {
    const trimmedPair = pair.trim();
    const trimmedUntil = untilIso.trim();
    if (!trimmedPair || !trimmedUntil) {
      return;
    }
    setCreating(true);
    try {
      const res = await freqtradeApi.createLocks(botId, [
        {
          pair: trimmedPair,
          side,
          until: trimmedUntil,
          reason: reason.trim() || undefined,
        },
      ]);
      setLocks(botId, res.locks);
      notifications.show({
        color: 'green',
        title: t('trade.locksAdd'),
        message: t('trade.lockCreateSuccess', { pair: trimmedPair }),
      });
      setModalOpen(false);
      setReason('');
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('trade.actionFailed', { action: 'createLocks' }),
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setCreating(false);
    }
  };

  const handleOptimisticDelete = (lock: LockModel) => {
    void runOptimisticEntityMutation({
      entityKey: `lock:${botId}:${lock.id}`,
      applyOptimistic: () => {
        const current = useBotStore.getState().runtimeByBot[botId]?.locks ?? [];
        setLocks(
          botId,
          current.filter((item) => item.id !== lock.id),
        );
      },
      rollbackEntity: () => {
        const current = useBotStore.getState().runtimeByBot[botId]?.locks ?? [];
        if (!current.some((item) => item.id === lock.id)) {
          setLocks(botId, [lock, ...current]);
        }
      },
      execute: () => freqtradeApi.deleteLock(botId, lock.id),
      onSuccess: (res) => {
        setLocks(botId, res.locks);
      },
      errorTitle: t('trade.lockDeleteFailed'),
    });
  };

  return (
    <Stack gap="sm">
      <Group justify="space-between" wrap="wrap">
        <Button
          size="xs"
          leftSection={<IconLockPlus size={14} />}
          onClick={() => {
            setPair(whitelist[0] ?? '*');
            applyDurationPreset(6);
            setModalOpen(true);
          }}
        >
          {t('trade.locksAdd')}
        </Button>
        <Button
          size="xs"
          variant="subtle"
          leftSection={<IconRefresh size={14} />}
          loading={refreshing}
          onClick={() => void handleRefresh()}
        >
          {tCommon('app.refresh')}
        </Button>
      </Group>

      {locks.length === 0 ? (
        <Text size="sm" c="dimmed" py="sm">
          {t('trade.locksEmpty')}
        </Text>
      ) : (
        <Table.ScrollContainer minWidth={620}>
          <Table striped highlightOnHover verticalSpacing="xs">
            <Table.Thead>
              <Table.Tr>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColPair')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColSide')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColFrom')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColUntil')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColReason')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.lockColStatus')}</Table.Th>
                <Table.Th style={{ whiteSpace: 'nowrap' }}>{t('trade.colActions')}</Table.Th>
              </Table.Tr>
            </Table.Thead>
            <Table.Tbody>
              {locks.map((lock) => (
                <Table.Tr key={lock.id}>
                  <Table.Td fw={600}>{lock.pair}</Table.Td>
                  <Table.Td>
                    <Badge
                      size="xs"
                      variant="light"
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                    >
                      {lock.side}
                    </Badge>
                  </Table.Td>
                  <Table.Td ff="monospace">
                    {lock.lock_timestamp
                      ? dayjs(lock.lock_timestamp).format('MM-DD HH:mm')
                      : lock.lock_time}
                  </Table.Td>
                  <Table.Td ff="monospace">
                    {lock.lock_end_timestamp
                      ? dayjs(lock.lock_end_timestamp).format('MM-DD HH:mm')
                      : lock.lock_end_time}
                  </Table.Td>
                  <Table.Td>{lock.reason || '—'}</Table.Td>
                  <Table.Td>
                    <Badge
                      size="xs"
                      color={lock.active ? 'orange' : 'gray'}
                      variant="light"
                      style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
                    >
                      {lock.active ? t('trade.lockActive') : t('trade.lockExpired')}
                    </Badge>
                  </Table.Td>
                  <Table.Td>
                    <Tooltip label={tCommon('app.delete')}>
                      <ActionIcon
                        size="sm"
                        color="red"
                        variant="subtle"
                        aria-label={tCommon('app.delete')}
                        onClick={() => handleOptimisticDelete(lock)}
                      >
                        <IconTrash size={14} />
                      </ActionIcon>
                    </Tooltip>
                  </Table.Td>
                </Table.Tr>
              ))}
            </Table.Tbody>
          </Table>
        </Table.ScrollContainer>
      )}

      <Modal opened={modalOpen} onClose={() => setModalOpen(false)} title={t('trade.lockModalTitle')}>
        <Stack gap="sm">
          <Autocomplete
            label={t('trade.lockColPair')}
            placeholder="* or BTC/USDT"
            data={['*', ...whitelist]}
            value={pair}
            onChange={setPair}
            required
          />

          <SegmentedControl
            fullWidth
            value={side}
            onChange={setSide}
            data={[
              { value: '*', label: t('trade.lockSideAll') },
              { value: 'long', label: t('trade.sideLong') },
              { value: 'short', label: t('trade.sideShort') },
            ]}
          />

          <Stack gap={4}>
            <Text size="xs" fw={500}>
              {t('trade.lockDurationPreset')}
            </Text>
            <Group gap="xs">
              <Button size="xs" variant="default" onClick={() => applyDurationPreset(1)}>
                {t('trade.lockDuration1h')}
              </Button>
              <Button size="xs" variant="default" onClick={() => applyDurationPreset(6)}>
                {t('trade.lockDuration6h')}
              </Button>
              <Button size="xs" variant="default" onClick={() => applyDurationPreset(24)}>
                {t('trade.lockDuration24h')}
              </Button>
              <Button size="xs" variant="default" onClick={() => applyDurationPreset(168)}>
                {t('trade.lockDuration7d')}
              </Button>
            </Group>
          </Stack>

          <TextInput
            label={t('trade.lockUntilIso')}
            ff="monospace"
            value={untilIso}
            onChange={(e) => setUntilIso(e.currentTarget.value)}
            required
          />

          <TextInput
            label={t('trade.lockColReason')}
            placeholder={t('trade.lockReasonPlaceholder')}
            value={reason}
            onChange={(e) => setReason(e.currentTarget.value)}
          />

          <Group justify="flex-end" mt="xs">
            <Button variant="default" onClick={() => setModalOpen(false)} disabled={creating}>
              {tCommon('app.cancel')}
            </Button>
            <Button
              loading={creating}
              disabled={!pair.trim() || !untilIso.trim()}
              onClick={() => void handleCreateLock()}
            >
              {t('trade.locksAdd')}
            </Button>
          </Group>
        </Stack>
      </Modal>
    </Stack>
  );
}
