import { useEffect, useState } from 'react';
import {
  Alert,
  Badge,
  Button,
  Group,
  Modal,
  NumberInput,
  Select,
  Stack,
  Text,
} from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { IconAlertTriangle } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import { freqtradeApi } from '@/core/api/freqtradeApi';
import type { ForceExitPayload, TradeSchema } from '@/core/api/types';
import { formatNullableNumber, formatNullablePercent } from '@/core/state/selectors';
import { useHitstop } from '@/core/timing/useHitstop';
import { useBotStore } from '@/store/botStore';

export interface ForceExitModalProps {
  trade: TradeSchema | null;
  botId: string;
  onClose: () => void;
}

export function ForceExitModal({ trade, botId, onClose }: ForceExitModalProps) {
  const { t } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);

  const [orderType, setOrderType] = useState<string>('');
  const [amount, setAmount] = useState<number | string>('');
  const [price, setPrice] = useState<number | string>('');
  const hitstop = useHitstop({ durationMs: 400 });

  useEffect(() => {
    if (trade) {
      setOrderType('');
      setAmount('');
      setPrice('');
      hitstop.cancel();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [trade?.trade_id]);

  const handleConfirm = () => {
    if (!trade) {
      return;
    }
    hitstop.trigger(async () => {
      const payload: ForceExitPayload = {
        tradeid: trade.trade_id,
      };
      if (orderType === 'limit' || orderType === 'market') {
        payload.ordertype = orderType;
      }
      if (typeof amount === 'number' && Number.isFinite(amount) && amount > 0) {
        payload.amount = amount;
      }
      if (typeof price === 'number' && Number.isFinite(price) && price > 0) {
        payload.price = price;
      }
      try {
        await freqtradeApi.forceExit(botId, payload);
        notifications.show({
          color: 'green',
          title: t('trade.actionForceExit'),
          message: t('trade.forceExitSuccess', { id: trade.trade_id }),
        });
        await refreshLiveSnapshot(botId);
        onClose();
      } catch (err) {
        notifications.show({
          color: 'red',
          title: t('trade.actionFailed', { action: 'ForceExit' }),
          message: err instanceof Error ? err.message : String(err),
        });
      }
    });
  };

  const pnlPct =
    trade?.profit_pct ??
    (trade?.profit_ratio !== null && trade?.profit_ratio !== undefined
      ? trade.profit_ratio * 100
      : null);

  return (
    <Modal
      opened={Boolean(trade)}
      onClose={() => {
        hitstop.cancel();
        onClose();
      }}
      title={
        trade ? t('trade.forceExitTitle', { id: trade.trade_id, pair: trade.pair }) : ''
      }
      size="md"
    >
      {trade ? (
        <Stack gap="sm">
          <Group gap="xs" wrap="wrap">
            <Badge
              color={trade.is_short ? 'orange' : 'green'}
              variant="light"
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {trade.is_short ? t('trade.sideShort') : t('trade.sideLong')}
            </Badge>
            <Badge variant="outline" style={{ flexShrink: 0, whiteSpace: 'nowrap' }}>
              {t('trade.colAmount')}: {formatNullableNumber(trade.amount, 6)}
            </Badge>
            <Badge
              variant="light"
              color={(pnlPct ?? 0) >= 0 ? 'green' : 'red'}
              style={{ flexShrink: 0, whiteSpace: 'nowrap' }}
            >
              {t('trade.colPnl')}: {formatNullablePercent(pnlPct)}
            </Badge>
          </Group>

          <Select
            label={t('trade.forceExitOrderType')}
            value={orderType}
            onChange={(v) => setOrderType(v ?? '')}
            data={[
              { value: '', label: t('trade.forceExitOrderDefault') },
              { value: 'market', label: 'market' },
              { value: 'limit', label: 'limit' },
            ]}
          />

          <NumberInput
            label={t('trade.forceExitAmount')}
            value={amount}
            onChange={setAmount}
            min={0}
            max={trade.amount}
            decimalScale={8}
            hideControls
          />

          {orderType === 'limit' ? (
            <NumberInput
              label={t('trade.forceExitPrice')}
              value={price}
              onChange={setPrice}
              min={0}
              decimalScale={8}
              hideControls
            />
          ) : null}

          {hitstop.isArmed ? (
            <Alert color="orange" variant="light" icon={<IconAlertTriangle size={16} />}>
              <Text size="sm">{tCommon('app.armedAbortHint')}</Text>
            </Alert>
          ) : null}

          <Group justify="flex-end" mt="xs">
            <Button
              variant="default"
              onClick={() => {
                hitstop.cancel();
                onClose();
              }}
              disabled={hitstop.isExecuting}
            >
              {tCommon('app.cancel')}
            </Button>
            <Button
              color={hitstop.isArmed ? 'orange' : 'red'}
              loading={hitstop.isExecuting}
              onClick={handleConfirm}
              data-testid="force-exit-confirm-btn"
            >
              {hitstop.isArmed ? t('trade.forceExitArmed') : t('trade.forceExitConfirm')}
            </Button>
          </Group>
        </Stack>
      ) : null}
    </Modal>
  );
}
