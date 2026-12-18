import { useCallback, useEffect, useRef, useState } from 'react';
import { Alert, Button, Group, Loader, Progress, Stack, Switch, Table, Text, Tooltip } from '@mantine/core';
import { notifications } from '@mantine/notifications';
import { useTranslation } from 'react-i18next';
import { ConfirmActionModal } from '@/components/wick/ConfirmActionModal';
import { fmtClock, fmtPrice } from '@/components/wick/format';
import { FSM_COLOR } from '@/components/wick/inspector/fsmColor';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import { wickApi } from '@/core/api/wickApi';
import type {
  WickAdmission,
  WickOpenOrderRef,
  WickStatus,
  WickSymbolRow,
} from '@/core/api/wickTypes';
import { BUDGET_WARN_RATIO, budgetRatio, selectWriteGuard } from '@/core/wick/selectors';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';

const POLL_MS = 5_000;

interface PendingChange {
  symbol: string;
  to: WickAdmission;
  row: WickSymbolRow;
}

interface PendingCancel {
  symbol: string;
  orders: WickOpenOrderRef[];
}

export function SymbolsPage() {
  const { t } = useTranslation('wick');
  const botId = useBotStore((s) => s.activeBotId);
  const stream = useWickStore((s) => s.stream);
  const conn = useWickStore((s) => s.conn);
  const guard = selectWriteGuard(stream, conn);
  const live = stream.mode === 'live';

  const [status, setStatus] = useState<WickStatus | null>(null);
  const [loadFailed, setLoadFailed] = useState(false);
  const [optimistic, setOptimistic] = useState<Record<string, WickAdmission>>({});
  const [change, setChange] = useState<PendingChange | null>(null);
  const [cancel, setCancel] = useState<PendingCancel | null>(null);
  const epoch = useRef(0);

  const load = useCallback(async () => {
    if (!botId) {
      return;
    }
    const mine = ++epoch.current;
    try {
      const res = await wickApi.getStatus(botId);
      if (mine === epoch.current) {
        setStatus(res);
        setLoadFailed(false);
      }
    } catch {
      if (mine === epoch.current) {
        setLoadFailed(true);
      }
    }
  }, [botId]);

  useEffect(() => {
    void load();
    const id = setInterval(() => void load(), POLL_MS);
    return () => {
      clearInterval(id);
      epoch.current += 1;
    };
  }, [load]);

  const applyChange = async (c: PendingChange) => {
    if (!botId) {
      return;
    }
    const result = await runOptimisticEntityMutation({
      entityKey: `wick-symbol:${botId}:${c.symbol}`,
      applyOptimistic: () => setOptimistic((p) => ({ ...p, [c.symbol]: c.to })),
      rollbackEntity: () =>
        setOptimistic((p) => {
          const n = { ...p };
          delete n[c.symbol];
          return n;
        }),
      execute: () =>
        wickApi.setAdmission(botId, {
          symbol: c.symbol,
          state: c.to,
          confirm_symbol: live ? c.symbol : undefined,
        }),
      notifyOnError: false,
    });
    if (!result.ok) {
      throw result.error;
    }
    setOptimistic((p) => {
      const n = { ...p };
      delete n[c.symbol];
      return n;
    });
    await load();
    if (c.to === 'DRAINING' && result.data.open_orders.length > 0) {
      setCancel({ symbol: c.symbol, orders: result.data.open_orders });
    }
  };

  const runCancel = async (c: PendingCancel) => {
    if (!botId) {
      return;
    }
    const res = await wickApi.cancelOrders(botId, {
      order_ids: c.orders.map((o) => o.order_id),
      confirm_symbol: live ? c.symbol : undefined,
    });
    notifications.show({
      color: res.failed.length > 0 ? 'yellow' : 'teal',
      message:
        res.failed.length > 0
          ? t('symbols.cancel.partial', { count: res.failed.length })
          : t('symbols.cancel.done', { count: res.cancelled.length }),
    });
    await load();
  };

  const rows = status?.symbols ?? [];

  return (
    <Stack gap="md" data-testid="wick-symbols">
      {loadFailed ? (
        <Alert color="red" variant="light">
          <Group justify="space-between">
            <Text size="sm">{t('symbols.loadFailed')}</Text>
            <Button size="xs" variant="default" onClick={() => void load()}>
              {t('symbols.retry')}
            </Button>
          </Group>
        </Alert>
      ) : null}
      {status === null && !loadFailed ? <Loader size="sm" /> : null}
      {status !== null ? (
        <Table verticalSpacing="sm" highlightOnHover>
          <Table.Thead>
            <Table.Tr>
              <Table.Th>{t('symbols.columns.symbol')}</Table.Th>
              <Table.Th>{t('symbols.columns.quoting')}</Table.Th>
              <Table.Th>{t('symbols.columns.state')}</Table.Th>
              <Table.Th ta="right">{t('symbols.columns.position')}</Table.Th>
              <Table.Th ta="right">{t('symbols.columns.openOrders')}</Table.Th>
              <Table.Th>{t('symbols.columns.budget')}</Table.Th>
              <Table.Th>{t('symbols.columns.lastWick')}</Table.Th>
            </Table.Tr>
          </Table.Thead>
          <Table.Tbody>
            {rows.map((row) => {
              const live_ = stream.symbols[row.symbol];
              const fsm = live_?.fsm_state ?? row.fsm_state;
              const budgetUsed = live_?.budget_used ?? row.budget_used;
              const ratio = budgetRatio(budgetUsed, stream.hb?.portfolio_budget.limit ?? 0);
              const shown = optimistic[row.symbol] ?? row.admission;
              const applying = optimistic[row.symbol] !== undefined;
              const removed = row.effective_admission === 'DRAINING' && row.admission === 'OPEN';
              const disabled = !guard.canWrite || applying || removed;
              const toggle = (
                <Switch
                  checked={shown === 'OPEN' && !removed}
                  disabled={disabled}
                  onChange={(e) =>
                    setChange({
                      symbol: row.symbol,
                      to: e.currentTarget.checked ? 'OPEN' : 'DRAINING',
                      row,
                    })
                  }
                  aria-label={`${t('symbols.columns.quoting')} ${row.symbol}`}
                  data-testid={`wick-symbol-toggle-${row.symbol}`}
                />
              );
              return (
                <Table.Tr key={row.symbol} data-testid={`wick-symbol-row-${row.symbol}`}>
                  <Table.Td fw={600}>{row.symbol}</Table.Td>
                  <Table.Td>
                    <Group gap="xs" wrap="nowrap">
                      {guard.canWrite ? (
                        toggle
                      ) : (
                        <Tooltip label={t(`shell.guard.${guard.reason === 'ok' ? 'link_not_live' : guard.reason}`)}>
                          <span>{toggle}</span>
                        </Tooltip>
                      )}
                      {applying ? (
                        <Text size="xs" c="dimmed">
                          {t('symbols.applying')}
                        </Text>
                      ) : null}
                    </Group>
                    {removed ? (
                      <Text size="xs" c="yellow">
                        {t('symbols.removedFromWhitelist')}
                      </Text>
                    ) : shown === 'DRAINING' && row.position_qty > 0 ? (
                      <Text size="xs" c="dimmed">
                        {t('symbols.drainingHint')}
                      </Text>
                    ) : null}
                  </Table.Td>
                  <Table.Td>
                    <Text size="sm" c={FSM_COLOR[fsm]}>
                      {t(`enums.fsm.${fsm}`)}
                    </Text>
                  </Table.Td>
                  <Table.Td ta="right">{fmtPrice(row.position_qty)}</Table.Td>
                  <Table.Td ta="right">{row.open_order_count}</Table.Td>
                  <Table.Td w={140}>
                    <Progress
                      value={Math.min(100, ratio * 100)}
                      size="sm"
                      color={ratio >= BUDGET_WARN_RATIO ? 'red' : 'gray'}
                    />
                  </Table.Td>
                  <Table.Td>
                    <Text size="sm" c={row.last_episode_ts_ms ? undefined : 'dimmed'}>
                      {row.last_episode_ts_ms ? fmtClock(row.last_episode_ts_ms) : t('symbols.never')}
                    </Text>
                  </Table.Td>
                </Table.Tr>
              );
            })}
          </Table.Tbody>
        </Table>
      ) : null}
      <Text size="xs" c="dimmed">
        {t('symbols.footer')}
      </Text>

      {change ? (
        <ConfirmActionModal
          opened
          onClose={() => setChange(null)}
          title={t(change.to === 'DRAINING' ? 'symbols.stop.title' : 'symbols.start.title', { symbol: change.symbol })}
          confirmLabel={t(change.to === 'DRAINING' ? 'symbols.stop.confirm' : 'symbols.start.confirm')}
          typedText={live ? change.symbol : undefined}
          danger={change.to === 'DRAINING'}
          body={
            <>
              <Text size="sm">
                {t(change.to === 'DRAINING' ? 'symbols.stop.effect' : 'symbols.start.effect', {
                  symbol: change.symbol,
                })}
              </Text>
              {change.to === 'DRAINING' && change.row.position_qty > 0 ? (
                <Text size="sm">{t('symbols.stop.position', { qty: fmtPrice(change.row.position_qty) })}</Text>
              ) : null}
              {change.to === 'DRAINING' && change.row.open_order_count > 0 ? (
                <Text size="sm">{t('symbols.stop.orders', { count: change.row.open_order_count })}</Text>
              ) : null}
            </>
          }
          onConfirm={() => applyChange(change)}
        />
      ) : null}

      {cancel ? (
        <ConfirmActionModal
          opened
          onClose={() => setCancel(null)}
          title={t('symbols.cancel.title', { symbol: cancel.symbol })}
          confirmLabel={t('symbols.cancel.confirm')}
          typedText={live ? cancel.symbol : undefined}
          danger
          body={
            <>
              <Text size="sm">{t('symbols.cancel.intro')}</Text>
              {cancel.orders.map((o) => (
                <Text size="sm" key={o.order_id} data-testid={`wick-cancel-order-${o.order_id}`}>
                  {t('symbols.cancel.order', {
                    side: t(`symbols.cancel.side.${o.side}`),
                    qty: fmtPrice(o.qty),
                    price: fmtPrice(o.price),
                    tier: o.tier ?? t('symbols.cancel.noTier'),
                  })}
                </Text>
              ))}
              <Button variant="subtle" size="xs" onClick={() => setCancel(null)} w="fit-content">
                {t('symbols.cancel.keep')}
              </Button>
            </>
          }
          onConfirm={() => runCancel(cancel)}
        />
      ) : null}
    </Stack>
  );
}
