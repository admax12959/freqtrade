import { useEffect, useState } from 'react';
import {
  Button,
  Group,
  Modal,
  NumberInput,
  SegmentedControl,
  Select,
  Stack,
  TextInput,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { ForceEnterPayload, ShowConfig } from '@/core/api/types';
import { useBotStore } from '@/store/botStore';

export interface ForceEnterModalProps {
  opened: boolean;
  onClose: () => void;
  botId: string;
  whitelist: string[];
  showConfig: ShowConfig | null;
  defaultPair?: string | null;
}

export function ForceEnterModal({
  opened,
  onClose,
  botId,
  whitelist,
  showConfig,
  defaultPair,
}: ForceEnterModalProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);

  const [pair, setPair] = useState<string>(defaultPair ?? '');
  const [side, setSide] = useState<'long' | 'short'>('long');
  const [orderType, setOrderType] = useState<string>('');
  const [price, setPrice] = useState<number | string>('');
  const [stakeAmount, setStakeAmount] = useState<number | string>('');
  const [entryTag, setEntryTag] = useState<string>('');
  const [leverage, setLeverage] = useState<number | string>('');
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    if (opened) {
      setPair(defaultPair ?? whitelist[0] ?? '');
      setSide('long');
      setOrderType('');
      setPrice('');
      setStakeAmount('');
      setEntryTag('');
      setLeverage('');
    }
  }, [defaultPair, opened, whitelist]);

  const shortAllowed = Boolean(showConfig?.short_allowed);
  const isFutures = showConfig?.trading_mode === 'futures';

  const handleSubmit = async () => {
    const trimmedPair = pair.trim();
    if (!trimmedPair) {
      return;
    }
    const payload: ForceEnterPayload = {
      pair: trimmedPair,
      side,
    };
    if (orderType === 'limit' || orderType === 'market') {
      payload.ordertype = orderType;
    }
    if (typeof price === 'number' && Number.isFinite(price) && price > 0) {
      payload.price = price;
    }
    if (typeof stakeAmount === 'number' && Number.isFinite(stakeAmount) && stakeAmount > 0) {
      payload.stakeamount = stakeAmount;
    }
    if (entryTag.trim()) {
      payload.entry_tag = entryTag.trim();
    }
    if (typeof leverage === 'number' && Number.isFinite(leverage) && leverage > 0) {
      payload.leverage = leverage;
    }

    setSubmitting(true);
    try {
      await freqtradeApi.forceEnter(botId, payload);
      notifications.show({
        color: 'green',
        title: t('trade.forceEnter'),
        message: t('trade.forceEnterSuccess', { pair: trimmedPair }),
      });
      await refreshLiveSnapshot(botId);
      onClose();
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('trade.actionFailed', { action: 'ForceEnter' }),
        message: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Modal opened={opened} onClose={onClose} title={t('trade.forceEnterTitle')} size="md">
      <Stack gap="sm">
        {whitelist.length > 0 ? (
          <Select
            label={t('trade.forceEnterPair')}
            placeholder={t('trade.forceEnterPairPlaceholder')}
            data={whitelist}
            value={whitelist.includes(pair) ? pair : null}
            onChange={(v) => {
              if (v) {
                setPair(v);
              }
            }}
            searchable
            clearable
          />
        ) : null}

        <TextInput
          label={whitelist.length > 0 ? undefined : t('trade.forceEnterPair')}
          placeholder={t('trade.forceEnterPairPlaceholder')}
          value={pair}
          onChange={(e) => setPair(e.currentTarget.value)}
          required
        />

        <Stack gap={4}>
          <SegmentedControl
            fullWidth
            value={side}
            onChange={(v) => setSide(v as 'long' | 'short')}
            data={[
              { value: 'long', label: t('trade.sideLong') },
              { value: 'short', label: t('trade.sideShort'), disabled: !shortAllowed },
            ]}
          />
        </Stack>

        <Select
          label={t('trade.forceEnterOrderType')}
          value={orderType}
          onChange={(v) => setOrderType(v ?? '')}
          data={[
            { value: '', label: t('trade.forceExitOrderDefault') },
            { value: 'limit', label: 'limit' },
            { value: 'market', label: 'market' },
          ]}
        />

        <Group grow align="flex-start">
          <NumberInput
            label={t('trade.forceEnterPrice')}
            value={price}
            onChange={setPrice}
            min={0}
            decimalScale={8}
            hideControls
          />
          <NumberInput
            label={t('trade.forceEnterStake')}
            value={stakeAmount}
            onChange={setStakeAmount}
            min={0}
            decimalScale={4}
            hideControls
          />
        </Group>

        <Group grow align="flex-start">
          <TextInput
            label={t('trade.forceEnterTag')}
            value={entryTag}
            onChange={(e) => setEntryTag(e.currentTarget.value)}
          />
          {isFutures || shortAllowed ? (
            <NumberInput
              label={t('trade.forceEnterLeverage')}
              value={leverage}
              onChange={setLeverage}
              min={1}
              max={125}
              decimalScale={1}
            />
          ) : null}
        </Group>

        <Group justify="flex-end" mt="xs">
          <Button variant="default" onClick={onClose} disabled={submitting}>
            {tCommon('app.cancel')}
          </Button>
          <Button
            color={side === 'short' ? 'orange' : 'green'}
            loading={submitting}
            disabled={!pair.trim()}
            onClick={() => void handleSubmit()}
          >
            {t('trade.forceEnterSubmit')}
          </Button>
        </Group>
      </Stack>
    </Modal>
  );
}
