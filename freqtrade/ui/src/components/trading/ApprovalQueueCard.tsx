import { useCallback, useEffect, useState } from 'react';
import {
  Accordion,
  Alert,
  Badge,
  Button,
  Card,
  Code,
  Grid,
  Group,
  NumberInput,
  ScrollArea,
  SimpleGrid,
  Stack,
  Table,
  Text,
} from '@mantine/core';
import { modals } from '@mantine/modals';
import { notifications } from '@mantine/notifications';
import {
  IconAlertTriangle,
  IconCheck,
  IconClock,
  IconRefresh,
  IconShieldLock,
  IconX,
} from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import {
  extractApiError,
  formatLocalTimestamp,
  isAbortError,
} from '@/components/llm/formatters';
import { approvalsApi } from '@/core/api/approvalsApi';
import type {
  ApprovalPositionFraction,
  ApprovalSignalStatus,
  ApprovalSizingOption,
  ApprovalsResponse,
  ApproveSignalPayload,
  PendingApprovalSignal,
} from '@/core/api/types';
import { resourceCoordinator } from '@/core/state/epochResource';
import { formatNullableNumber } from '@/core/state/selectors';
import { useBotStore } from '@/store/botStore';

const POLL_INTERVAL_MS = 5_000;
const STANDARD_FRACTIONS: readonly ApprovalPositionFraction[] = [1.0, 0.75, 0.5, 0.25];

function toStandardFraction(val: number): ApprovalPositionFraction | null {
  for (const f of STANDARD_FRACTIONS) {
    if (Math.abs(val - f) < 0.001) {
      return f;
    }
  }
  return null;
}

const ENTRY_TAG_ZH_MAP: Record<string, string> = {
  ta_ema_momentum_long: '均线多头动量',
  ta_ema_momentum_short: '均线空头动量',
  ta_ema_cross_exit_long: '均线死叉平多',
  ta_ema_cross_exit_short: '均线金叉平空',
  llm_risk_exit: 'Qwen 风控平仓',
  auto_exit: '策略自动平仓',
  exit_signal: '策略平仓信号',
  roi: '目标止盈',
  stop_loss: '硬止损',
  stoploss_on_exchange: '交易所硬止损',
  trailing_stop_loss: '追踪止损',
  force_exit: '人工强平',
};

function formatEntryTagLabel(tag: string, isZh: boolean): string {
  const trimmed = tag.trim();
  if (!trimmed || !isZh) {
    return trimmed;
  }
  const lower = trimmed.toLowerCase();
  if (lower in ENTRY_TAG_ZH_MAP) {
    return `${ENTRY_TAG_ZH_MAP[lower]} (${trimmed})`;
  }
  if (lower.startsWith('approved:')) {
    return `人工批准 (${trimmed})`;
  }
  return trimmed;
}

function formatRatioPercent(ratio: number, decimals: number, signed = false): string {
  const pct = ratio * 100;
  const sign = signed && pct > 0 ? '+' : '';
  return `${sign}${pct.toFixed(decimals)}%`;
}

function estimateStopDistanceRatio(signal: PendingApprovalSignal): number | null {
  const raw = signal.retreat_plan?.stop_distance_pct;
  if (raw !== null && raw !== undefined && Number.isFinite(raw) && raw !== 0) {
    const absVal = Math.abs(raw);
    if (absVal <= 1) {
      return absVal;
    }
  }
  if (
    signal.stoploss_price !== null &&
    signal.stoploss_price !== undefined &&
    Number.isFinite(signal.stoploss_price) &&
    signal.stoploss_price > 0 &&
    Number.isFinite(signal.ref_price) &&
    signal.ref_price > 0
  ) {
    const isShort = signal.side.toLowerCase() === 'short';
    const validOrder = isShort
      ? signal.stoploss_price > signal.ref_price
      : signal.stoploss_price < signal.ref_price;
    if (validOrder) {
      return Math.abs(signal.ref_price - signal.stoploss_price) / signal.ref_price;
    }
  }
  return null;
}

function resolveSizingOptions(signal: PendingApprovalSignal): ApprovalSizingOption[] {
  const stopDistRatio = estimateStopDistanceRatio(signal);
  if (Array.isArray(signal.sizing_options) && signal.sizing_options.length > 0) {
    return signal.sizing_options.map((opt) => {
      if (opt.max_loss_usdt !== undefined && opt.max_loss_usdt !== null && Number.isFinite(opt.max_loss_usdt)) {
        return opt;
      }
      if (stopDistRatio !== null) {
        const estLoss = Math.min(opt.stake_amount, Math.round(opt.notional * stopDistRatio * 100) / 100);
        return {
          ...opt,
          max_loss_usdt: estLoss,
        };
      }
      return opt;
    });
  }
  const base =
    signal.available_margin !== undefined &&
    Number.isFinite(signal.available_margin) &&
    signal.available_margin > 0
      ? signal.available_margin * 0.95
      : signal.stake_amount;
  const minNotional =
    signal.min_notional !== undefined && Number.isFinite(signal.min_notional)
      ? signal.min_notional
      : undefined;
  return STANDARD_FRACTIONS.map((fraction) => {
    const stake_amount = Math.round(base * fraction * 100) / 100;
    const notional = Math.round(stake_amount * signal.leverage * 100) / 100;
    const meets_min_notional =
      minNotional !== undefined && minNotional > 0 ? notional >= minNotional : true;
    const max_loss_usdt =
      stopDistRatio !== null
        ? Math.min(stake_amount, Math.round(notional * stopDistRatio * 100) / 100)
        : undefined;
    return {
      label: `${Math.round(fraction * 100)}%`,
      fraction,
      stake_amount,
      notional,
      meets_min_notional,
      max_loss_usdt,
      min_notional: minNotional,
    };
  });
}

function ceilUsdt(value: number): number {
  if (!Number.isFinite(value) || value <= 0) {
    return 0;
  }
  return Math.ceil(value * 100 - 1e-9) / 100;
}

function resolveMinExecutableOption(
  signal: PendingApprovalSignal,
  options: ApprovalSizingOption[],
): ApprovalSizingOption | null {
  if (signal.kind !== 'entry' || options.length === 0) {
    return null;
  }
  const minNotional =
    signal.min_notional !== undefined && Number.isFinite(signal.min_notional) && signal.min_notional > 0
      ? signal.min_notional
      : Math.max(...options.map((o) => (Number.isFinite(o.min_notional ?? 0) ? (o.min_notional ?? 0) : 0)), 0);
  if (minNotional <= 0) {
    return null;
  }
  if (options.every((o) => o.meets_min_notional)) {
    return null;
  }
  const maxTradable = Math.max(...options.map((o) => (Number.isFinite(o.stake_amount) ? o.stake_amount : 0)), 0);
  const effLev = Number.isFinite(signal.leverage) && signal.leverage >= 1 ? signal.leverage : 1;
  if (maxTradable <= 0) {
    return null;
  }
  const rawMinStake = ceilUsdt(minNotional / effLev);
  if (rawMinStake <= 0 || rawMinStake > maxTradable + 1e-9) {
    return null;
  }
  const minStake = Math.min(rawMinStake, Math.round(maxTradable * 100) / 100);
  const notional = Math.round(minStake * effLev * 100) / 100;
  if (notional + 1e-9 < minNotional) {
    return null;
  }
  const stopDistRatio = estimateStopDistanceRatio(signal);
  const maxLossUsdt =
    stopDistRatio !== null
      ? Math.min(minStake, Math.round(notional * stopDistRatio * 100) / 100)
      : undefined;
  return {
    label: 'min',
    fraction: Math.min(1, Math.round((minStake / maxTradable) * 10000) / 10000),
    stake_amount: minStake,
    notional,
    max_loss_usdt: maxLossUsdt,
    min_notional: Math.round(minNotional * 100) / 100,
    meets_min_notional: true,
  };
}

function formatCompactUsdt(value: number): string {
  if (!Number.isFinite(value)) {
    return '—';
  }
  return Math.abs(value) < 100 ? value.toFixed(2) : value.toFixed(0);
}

function formatMaxLossUsdt(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  return `-${Math.abs(value).toFixed(2)} U`;
}

export interface ApprovalQueueCardProps {
  botId?: string | null;
  onDecisionSettled?: () => void;
}

function formatSignalTag(id: string): string {
  const upper = id.trim().toUpperCase();
  if (!upper) {
    return 'SIG-UNKNOWN';
  }
  return upper.startsWith('SIG-') ? upper : `SIG-${upper.slice(0, 8)}`;
}

function formatPrice(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return '—';
  }
  const abs = Math.abs(value);
  const decimals = abs >= 1000 ? 2 : abs >= 1 ? 4 : 6;
  return value.toFixed(decimals);
}

function formatConfidence(value: number | null | undefined): string | null {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return null;
  }
  const pct = value <= 1 ? value * 100 : value;
  return `${Math.round(pct)}%`;
}

function statusBadgeColor(status: ApprovalSignalStatus): string {
  switch (status) {
    case 'executed':
    case 'approved':
      return 'teal';
    case 'executing':
      return 'cyan';
    case 'rejected':
      return 'red';
    case 'expired':
      return 'gray';
    case 'failed':
      return 'orange';
    case 'pending':
    default:
      return 'blue';
  }
}

function directionBadgeProps(signal: PendingApprovalSignal): {
  color: string;
  labelKey: string;
} {
  if (signal.kind === 'exit') {
    return { color: 'orange', labelKey: 'approvals.directionExit' };
  }
  if (signal.side === 'short') {
    return { color: 'red', labelKey: 'approvals.directionShort' };
  }
  return { color: 'teal', labelKey: 'approvals.directionLong' };
}

function computeRemainingSecs(
  signal: PendingApprovalSignal,
  fetchedAtMs: number,
  nowMs: number,
): number {
  const elapsed = Math.max(0, (nowMs - fetchedAtMs) / 1000);
  return Math.max(0, Math.round(signal.ttl_remaining_secs - elapsed));
}

export function ApprovalQueueCard({ botId, onDecisionSettled }: ApprovalQueueCardProps) {
  const { t, i18n } = useTranslation('trading');
  const { t: tCommon } = useTranslation('common');
  const isZhLocale = (i18n.language || '').startsWith('zh');

  const activeBotId = useBotStore((s) => s.activeBotId);
  const targetBotId = botId !== undefined ? botId : activeBotId;
  const runMode = useBotStore((s) =>
    targetBotId ? (s.runtimeByBot[targetBotId]?.runMode ?? 'unknown') : 'unknown',
  );
  const refreshLiveSnapshot = useBotStore((s) => s.refreshLiveSnapshot);

  const isTradingMode = runMode === 'live' || runMode === 'dry_run';

  const [data, setData] = useState<ApprovalsResponse | null>(null);
  const [fetchedAtMs, setFetchedAtMs] = useState<number>(() => Date.now());
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [loading, setLoading] = useState(false);
  const [busySignalId, setBusySignalId] = useState<string | null>(null);
  const [stakeOverrides, setStakeOverrides] = useState<Record<string, number | string>>({});
  const [selectedFractions, setSelectedFractions] = useState<
    Record<string, ApprovalPositionFraction | null>
  >({});
  const [selectedMinStakes, setSelectedMinStakes] = useState<Record<string, boolean>>({});
  const [actionErrors, setActionErrors] = useState<Record<string, string>>({});

  const fetchApprovals = useCallback(
    async (id: string, silent = false) => {
      const resourceKey = `approvals:${id}`;
      const token = resourceCoordinator.begin(resourceKey, id);
      if (!silent) {
        setLoading(true);
      }
      try {
        const res = await approvalsApi.getApprovals(id, { signal: token.signal });
        if (!resourceCoordinator.isCurrent(token)) {
          return;
        }
        const stamp = Date.now();
        setData(res);
        setFetchedAtMs(stamp);
        setNowMs(stamp);
      } catch (err) {
        if (isAbortError(err)) {
          return;
        }
        // Keep last known snapshot on transient poll errors; do not spam notifications during polling
      } finally {
        if (!silent && resourceCoordinator.isCurrent(token)) {
          setLoading(false);
        }
      }
    },
    [],
  );

  // Poll every 5s when active bot is in trading mode (live / dry_run)
  useEffect(() => {
    setData(null);
    setStakeOverrides({});
    setSelectedFractions({});
    setSelectedMinStakes({});
    setActionErrors({});
    setBusySignalId(null);

    if (!targetBotId || !isTradingMode) {
      return;
    }

    const resourceKey = `approvals:${targetBotId}`;
    void fetchApprovals(targetBotId, false);

    const intervalId = window.setInterval(() => {
      void fetchApprovals(targetBotId, true);
    }, POLL_INTERVAL_MS);

    return () => {
      window.clearInterval(intervalId);
      resourceCoordinator.abort(resourceKey);
    };
  }, [fetchApprovals, isTradingMode, targetBotId]);

  const pendingCount = data?.pending.length ?? 0;

  // Live 1s countdown while pending signals exist
  useEffect(() => {
    if (pendingCount === 0) {
      return;
    }
    const timer = window.setInterval(() => {
      setNowMs(Date.now());
    }, 1_000);
    return () => {
      window.clearInterval(timer);
    };
  }, [pendingCount]);

  if (!targetBotId || !isTradingMode || !data) {
    return null;
  }

  if (!data.manual_approval_required && data.pending.length === 0) {
    return null;
  }

  const getEffectiveStake = (signal: PendingApprovalSignal): number | null => {
    const raw = stakeOverrides[signal.id];
    if (raw === undefined) {
      return signal.stake_amount;
    }
    if (raw === '') {
      return null;
    }
    const parsed = typeof raw === 'number' ? raw : Number(raw);
    if (Number.isFinite(parsed) && parsed > 0) {
      return parsed;
    }
    return null;
  };

  const getTierLabel = (fraction: number, fallbackLabel: string): string => {
    if (Math.abs(fraction - 1.0) < 0.001) {
      return t('approvals.tierFull');
    }
    if (Math.abs(fraction - 0.75) < 0.001) {
      return t('approvals.tierThreeQuarter');
    }
    if (Math.abs(fraction - 0.5) < 0.001) {
      return t('approvals.tierHalf');
    }
    if (Math.abs(fraction - 0.25) < 0.001) {
      return t('approvals.tierQuarter');
    }
    return fallbackLabel;
  };

  const getSelectionSummary = (signal: PendingApprovalSignal) => {
    const activeFraction = selectedFractions[signal.id] ?? null;
    const isMinSelected = Boolean(selectedMinStakes[signal.id]);
    const options = resolveSizingOptions(signal);
    const minOption = resolveMinExecutableOption(signal, options);
    const stopDistRatio = estimateStopDistanceRatio(signal);
    const effLev = Number.isFinite(signal.leverage) && signal.leverage >= 1 ? signal.leverage : 1;
    const minNotionalVal =
      signal.min_notional !== undefined && Number.isFinite(signal.min_notional) && signal.min_notional > 0
        ? signal.min_notional
        : 0;
    const minRequiredStake = minNotionalVal > 0 ? ceilUsdt(minNotionalVal / effLev) : null;

    if (isMinSelected && minOption) {
      return {
        positionFraction: null as ApprovalPositionFraction | null,
        useMinStake: true,
        stakeAmount: minOption.stake_amount,
        notional: minOption.notional,
        maxLossUsdt:
          minOption.max_loss_usdt !== undefined && Number.isFinite(minOption.max_loss_usdt)
            ? minOption.max_loss_usdt
            : null,
        tierText: t('approvals.tierMinExecutable'),
        meetsMinNotional: true,
        isValid: true,
        options,
        minOption,
        minNotionalVal,
        minRequiredStake,
      };
    }

    const activeOption =
      activeFraction !== null
        ? (options.find((o) => Math.abs(o.fraction - activeFraction) < 0.001) ?? null)
        : null;

    if (activeOption) {
      return {
        positionFraction: activeFraction,
        useMinStake: false,
        stakeAmount: activeOption.stake_amount,
        notional: activeOption.notional,
        maxLossUsdt:
          activeOption.max_loss_usdt !== undefined && Number.isFinite(activeOption.max_loss_usdt)
            ? activeOption.max_loss_usdt
            : null,
        tierText: getTierLabel(activeOption.fraction, activeOption.label),
        meetsMinNotional: activeOption.meets_min_notional,
        isValid: true,
        options,
        minOption,
        minNotionalVal,
        minRequiredStake,
      };
    }

    const effectiveStake = getEffectiveStake(signal);
    const hasCustomOverride = stakeOverrides[signal.id] !== undefined;
    const isStakeValid =
      signal.kind === 'exit' ||
      (effectiveStake !== null && Number.isFinite(effectiveStake) && effectiveStake > 0);
    const effectiveNotional =
      effectiveStake === null
        ? null
        : hasCustomOverride
          ? Math.round(effectiveStake * signal.leverage * 100) / 100
          : signal.notional;
    const maxLossUsdt =
      effectiveStake !== null && effectiveNotional !== null && stopDistRatio !== null
        ? Math.min(effectiveStake, Math.round(effectiveNotional * stopDistRatio * 100) / 100)
        : null;
    const meetsMinNotional =
      minNotionalVal > 0 && effectiveNotional !== null
        ? effectiveNotional + 1e-9 >= minNotionalVal
        : true;

    return {
      positionFraction: null as ApprovalPositionFraction | null,
      useMinStake: false,
      stakeAmount: effectiveStake,
      notional: effectiveNotional,
      maxLossUsdt,
      tierText: null as string | null,
      meetsMinNotional,
      isValid: isStakeValid,
      options,
      minOption,
      minNotionalVal,
      minRequiredStake,
    };
  };

  const clearSignalError = (signalId: string) => {
    setActionErrors((prev) => {
      if (!(signalId in prev)) {
        return prev;
      }
      const next = { ...prev };
      delete next[signalId];
      return next;
    });
  };

  const executeApprove = async (signal: PendingApprovalSignal) => {
    setBusySignalId(signal.id);
    clearSignalError(signal.id);
    try {
      const selection = getSelectionSummary(signal);
      if (signal.kind === 'entry' && !selection.isValid) {
        return;
      }
      let payload: ApproveSignalPayload = {};
      if (signal.kind === 'entry') {
        if (selection.useMinStake) {
          payload = { use_min_stake: true };
        } else if (selection.positionFraction !== null) {
          payload = { position_fraction: selection.positionFraction };
        } else if (
          selection.stakeAmount !== null &&
          Number.isFinite(selection.stakeAmount) &&
          selection.stakeAmount > 0
        ) {
          payload = { stake_amount: selection.stakeAmount };
        }
      }
      const res = await approvalsApi.approveSignal(targetBotId, signal.id, payload);
      if (res.ok) {
        notifications.show({
          color: 'teal',
          title: t('approvals.approveSuccess', { pair: signal.pair }),
          message: res.detail || formatSignalTag(signal.id),
        });
        void refreshLiveSnapshot(targetBotId);
        onDecisionSettled?.();
      } else {
        const msg = res.detail || t('approvals.approveFailed');
        setActionErrors((prev) => ({ ...prev, [signal.id]: msg }));
        notifications.show({
          color: 'yellow',
          title: t('approvals.approveFailed'),
          message: res.detail || formatSignalTag(signal.id),
        });
      }
      await fetchApprovals(targetBotId, true);
    } catch (err) {
      const msg = extractApiError(err, t('approvals.approveFailed'));
      setActionErrors((prev) => ({ ...prev, [signal.id]: msg }));
      notifications.show({
        color: 'red',
        title: t('approvals.approveFailed'),
        message: msg,
      });
      await fetchApprovals(targetBotId, true);
    } finally {
      setBusySignalId(null);
    }
  };

  const handleApproveClick = (signal: PendingApprovalSignal) => {
    const selection = getSelectionSummary(signal);
    if (signal.kind === 'entry' && !selection.isValid) {
      return;
    }
    const dir = directionBadgeProps(signal);
    modals.openConfirmModal({
      title: t('approvals.confirmApproveTitle', { pair: signal.pair }),
      children: (
        <Stack gap="xs">
          <Text size="sm">{t('approvals.confirmApproveWarning')}</Text>
          {!selection.meetsMinNotional ? (
            <Alert color="orange" variant="light" py={4} px="xs">
              <Text size="xs" fw={600}>
                {t('approvals.tierMinNotionalWarn')}
              </Text>
            </Alert>
          ) : null}
          <Card withBorder radius="sm" p="xs">
            <SimpleGrid cols={2} spacing="xs">
              <Text size="xs" c="dimmed">
                {t('approvals.colId')}
              </Text>
              <Text size="xs" ff="monospace" fw={600}>
                [{formatSignalTag(signal.id)}]
              </Text>
              <Text size="xs" c="dimmed">
                {t('approvals.colPair')}
              </Text>
              <Text size="xs" fw={600}>
                {signal.pair} ({t(dir.labelKey)})
              </Text>
              {selection.tierText ? (
                <>
                  <Text size="xs" c="dimmed">
                    {t('approvals.paramTier')}
                  </Text>
                  <Text size="xs" fw={600}>
                    {selection.tierText}
                  </Text>
                </>
              ) : null}
              <Text size="xs" c="dimmed">
                {t('approvals.paramStake')}
              </Text>
              <Text size="xs" ff="monospace" fw={600}>
                {formatNullableNumber(selection.stakeAmount, 2, ' USDT')}
              </Text>
              <Text size="xs" c="dimmed">
                {t('approvals.paramNotional')}
              </Text>
              <Text size="xs" ff="monospace" fw={600}>
                {formatNullableNumber(selection.notional, 2, ' USDT')}
              </Text>
              <Text size="xs" c="dimmed">
                {t('approvals.paramLeverage')}
              </Text>
              <Text size="xs" ff="monospace" fw={600}>
                {signal.leverage}x
              </Text>
              <Text size="xs" c="dimmed">
                {t('approvals.paramStoploss')}
              </Text>
              <Text size="xs" ff="monospace" fw={600}>
                {formatPrice(signal.stoploss_price)}
              </Text>
              {selection.maxLossUsdt !== null ? (
                <>
                  <Text size="xs" c="dimmed">
                    {t('approvals.paramMaxLoss')}
                  </Text>
                  <Text size="xs" ff="monospace" fw={700} c="red">
                    {formatMaxLossUsdt(selection.maxLossUsdt)}
                  </Text>
                </>
              ) : null}
            </SimpleGrid>
          </Card>
        </Stack>
      ),
      labels: {
        confirm: t('approvals.confirmApproveAction'),
        cancel: tCommon('app.cancel'),
      },
      confirmProps: { color: 'teal' },
      onConfirm: () => {
        void executeApprove(signal);
      },
    });
  };

  const handleReject = async (signal: PendingApprovalSignal) => {
    setBusySignalId(signal.id);
    clearSignalError(signal.id);
    try {
      const res = await approvalsApi.rejectSignal(targetBotId, signal.id, {});
      if (res.ok) {
        notifications.show({
          color: 'gray',
          title: t('approvals.rejectSuccess', { pair: signal.pair }),
          message: res.detail || formatSignalTag(signal.id),
        });
        onDecisionSettled?.();
      } else {
        notifications.show({
          color: 'yellow',
          title: t('approvals.rejectFailed'),
          message: res.detail || formatSignalTag(signal.id),
        });
      }
      await fetchApprovals(targetBotId, true);
    } catch (err) {
      notifications.show({
        color: 'red',
        title: t('approvals.rejectFailed'),
        message: extractApiError(err, t('approvals.rejectFailed')),
      });
      await fetchApprovals(targetBotId, true);
    } finally {
      setBusySignalId(null);
    }
  };

  const statusLabel = (status: ApprovalSignalStatus): string => {
    switch (status) {
      case 'pending':
        return t('approvals.statusPending');
      case 'executing':
        return t('approvals.statusExecuting');
      case 'approved':
        return t('approvals.statusApproved');
      case 'rejected':
        return t('approvals.statusRejected');
      case 'expired':
        return t('approvals.statusExpired');
      case 'executed':
        return t('approvals.statusExecuted');
      case 'failed':
      default:
        return t('approvals.statusFailed');
    }
  };

  return (
    <Card withBorder radius="md" p="md" data-testid="approval-queue-card">
      <Stack gap="sm">
        {/* Top bar */}
        <Group justify="space-between" wrap="wrap" gap="xs">
          <Group gap="xs" wrap="wrap">
            <IconShieldLock size={16} />
            <Badge
              color="orange"
              variant="filled"
              size="sm"
              data-testid="approval-mode-badge"
            >
              {t('approvals.modeBadge')}
            </Badge>
            <Badge
              color={data.pending.length > 0 ? 'red' : 'gray'}
              variant="light"
              size="sm"
              data-testid="approval-pending-count"
            >
              {t('approvals.pendingCount', { count: data.pending.length })}
            </Badge>
          </Group>

          <Button
            size="xs"
            variant="subtle"
            leftSection={<IconRefresh size={14} />}
            loading={loading}
            onClick={() => void fetchApprovals(targetBotId, false)}
            data-testid="approval-refresh-btn"
          >
            {tCommon('app.refresh')}
          </Button>
        </Group>

        {/* Empty pending state */}
        {data.pending.length === 0 ? (
          <Text size="sm" c="dimmed" data-testid="approval-empty-status">
            {t('approvals.emptyStatus')}
          </Text>
        ) : (
          <Stack gap="sm">
            {data.pending.map((signal) => {
              const dir = directionBadgeProps(signal);
              const remainingSecs = computeRemainingSecs(signal, fetchedAtMs, nowMs);
              const confidenceText = formatConfidence(signal.confidence);
              const selection = getSelectionSummary(signal);
              const isBusy = busySignalId === signal.id;
              const inlineError = actionErrors[signal.id];
              const coreText =
                signal.bluf && signal.bluf.trim().length > 0
                  ? signal.bluf.trim()
                  : signal.kind === 'exit'
                    ? t('approvals.coreExitSummary', {
                        direction: t(dir.labelKey),
                        pair: signal.pair,
                        price: formatPrice(signal.ref_price),
                      })
                    : signal.stoploss_price !== null
                      ? t('approvals.coreSummary', {
                          direction: t(dir.labelKey),
                          pair: signal.pair,
                          price: formatPrice(signal.ref_price),
                          leverage: signal.leverage,
                          stoploss: formatPrice(signal.stoploss_price),
                        })
                      : t('approvals.coreSummaryNoStop', {
                          direction: t(dir.labelKey),
                          pair: signal.pair,
                          price: formatPrice(signal.ref_price),
                          leverage: signal.leverage,
                        });
              const retreatPlan = signal.retreat_plan ?? null;

              return (
                <Card
                  key={signal.id}
                  withBorder
                  radius="sm"
                  p="sm"
                  data-testid={`approval-signal-${signal.id}`}
                >
                  <Stack gap="xs">
                    {/* Header row */}
                    <Group justify="space-between" wrap="wrap" gap="xs">
                      <Group gap="xs" wrap="wrap">
                        <Badge variant="outline" color="gray" ff="monospace" size="sm">
                          [{t('approvals.signalPrefix')} // {formatSignalTag(signal.id)}]
                        </Badge>
                        <Text fw={700} size="sm">
                          {signal.pair}
                        </Text>
                        <Badge color={dir.color} variant="light" size="sm">
                          {t(dir.labelKey)}
                        </Badge>
                        {signal.timeframe ? (
                          <Badge variant="dot" color="blue" size="sm">
                            {signal.timeframe}
                          </Badge>
                        ) : null}
                        {signal.strategy_name ? (
                          <Badge variant="outline" color="gray" size="xs">
                            {signal.strategy_name}
                          </Badge>
                        ) : null}
                      </Group>

                      <Group gap="xs" wrap="wrap">
                        <Text
                          size="xs"
                          c="dimmed"
                          ff="monospace"
                          data-testid={`approval-time-${signal.id}`}
                        >
                          {formatLocalTimestamp(signal.created_at)}
                        </Text>
                        {confidenceText ? (
                          <Badge variant="light" color="indigo" size="sm">
                            {t('approvals.confidence')}: {confidenceText}
                          </Badge>
                        ) : null}
                        <Badge
                          variant="light"
                          size="sm"
                          color={
                            remainingSecs <= 30 ? 'red' : remainingSecs <= 90 ? 'yellow' : 'blue'
                          }
                          leftSection={<IconClock size={12} />}
                          data-testid={`approval-ttl-${signal.id}`}
                        >
                          {remainingSecs > 0
                            ? t('approvals.ttlRemaining', { secs: remainingSecs })
                            : t('approvals.expiredLabel')}
                        </Badge>
                      </Group>
                    </Group>

                    {/* Signal Analysis & Risk Summary */}
                    <Grid gutter="xs" align="flex-start">
                      <Grid.Col span={{ base: 12, sm: 3, md: 2 }}>
                        <Text size="xs" fw={700} c="dimmed">
                          {t('approvals.rowCoreLogic')}
                        </Text>
                      </Grid.Col>
                      <Grid.Col span={{ base: 12, sm: 9, md: 10 }}>
                        <Stack gap={4}>
                          <Text size="sm" fw={600}>
                            {coreText}
                          </Text>
                          {signal.reasoning ? (
                            <Text size="xs" c="dimmed">
                              {signal.reasoning}
                            </Text>
                          ) : null}
                          {signal.entry_tag || signal.trace_id ? (
                            <Group gap="xs" wrap="wrap">
                              {signal.entry_tag ? (
                                <Badge variant="outline" color="gray" size="xs">
                                  {formatEntryTagLabel(signal.entry_tag, isZhLocale)}
                                </Badge>
                              ) : null}
                              {signal.trace_id ? (
                                <Text size="xs" c="dimmed" ff="monospace">
                                  Trace: {signal.trace_id}
                                </Text>
                              ) : null}
                            </Group>
                          ) : null}
                        </Stack>
                      </Grid.Col>

                      <Grid.Col span={{ base: 12, sm: 3, md: 2 }}>
                        <Text size="xs" fw={700} c="dimmed">
                          {t('approvals.rowMarketData')}
                        </Text>
                      </Grid.Col>
                      <Grid.Col span={{ base: 12, sm: 9, md: 10 }}>
                        <Stack gap={2}>
                          <Text size="xs" ff="monospace">
                            {signal.ta_summary || '—'}
                          </Text>
                          {signal.account_summary ? (
                            <Text size="xs" c="dimmed" ff="monospace">
                              {signal.account_summary}
                            </Text>
                          ) : null}
                        </Stack>
                      </Grid.Col>

                      <Grid.Col span={{ base: 12, sm: 3, md: 2 }}>
                        <Text size="xs" fw={700} c="dimmed">
                          {t('approvals.rowParamsRisk')}
                        </Text>
                      </Grid.Col>
                      <Grid.Col span={{ base: 12, sm: 9, md: 10 }}>
                        <SimpleGrid
                          cols={{
                            base: 2,
                            sm: 3,
                            md: signal.take_profit_price !== null ? 6 : 5,
                          }}
                          spacing="xs"
                        >
                          <Stack gap={0}>
                            <Text size="xs" c="dimmed">
                              {t('approvals.paramRefPrice')}
                            </Text>
                            <Text size="xs" fw={600} ff="monospace">
                              {formatPrice(signal.ref_price)}
                            </Text>
                          </Stack>
                          <Stack gap={0}>
                            <Text size="xs" c="dimmed">
                              {t('approvals.paramStake')}
                            </Text>
                            <Text size="xs" fw={600} ff="monospace">
                              {formatNullableNumber(selection.stakeAmount, 2, ' USDT')}
                            </Text>
                          </Stack>
                          <Stack gap={0}>
                            <Text size="xs" c="dimmed">
                              {t('approvals.paramLeverage')}
                            </Text>
                            <Text size="xs" fw={600} ff="monospace">
                              {signal.leverage}x
                            </Text>
                          </Stack>
                          <Stack gap={0}>
                            <Text size="xs" c="dimmed">
                              {t('approvals.paramNotional')}
                            </Text>
                            <Text size="xs" fw={600} ff="monospace">
                              {formatNullableNumber(selection.notional, 2, ' USDT')}
                            </Text>
                          </Stack>
                          <Stack gap={0}>
                            <Text size="xs" c="dimmed">
                              {t('approvals.paramStoploss')}
                            </Text>
                            <Text size="xs" fw={600} ff="monospace" c="red">
                              {formatPrice(signal.stoploss_price)}
                            </Text>
                          </Stack>
                          {signal.take_profit_price !== null ? (
                            <Stack gap={0}>
                              <Text size="xs" c="dimmed">
                                {t('approvals.paramTakeProfit')}
                              </Text>
                              <Text size="xs" fw={600} ff="monospace" c="teal">
                                {formatPrice(signal.take_profit_price)}
                              </Text>
                            </Stack>
                          ) : null}
                        </SimpleGrid>
                      </Grid.Col>
                    </Grid>

                    {/* Stop & Retreat Plan */}
                    {retreatPlan ? (
                      <Card
                        withBorder
                        radius="sm"
                        p="xs"
                        data-testid={`approval-retreat-plan-${signal.id}`}
                      >
                        <Stack gap="xs">
                          <Group justify="space-between" wrap="wrap" gap="xs">
                            <Text size="xs" fw={700} c="dimmed">
                              {t('approvals.rowRetreatPlan')}
                            </Text>
                            <Group gap="xs" wrap="wrap">
                              {retreatPlan.risk_reward_ratio !== null &&
                              retreatPlan.risk_reward_ratio !== undefined &&
                              Number.isFinite(retreatPlan.risk_reward_ratio) ? (
                                <Badge size="xs" variant="light" color="teal">
                                  {t('approvals.retreatRiskReward')}:{' '}
                                  {retreatPlan.risk_reward_ratio.toFixed(2)}
                                </Badge>
                              ) : null}
                              {retreatPlan.stop_distance_pct !== null &&
                              retreatPlan.stop_distance_pct !== undefined &&
                              Number.isFinite(retreatPlan.stop_distance_pct) ? (
                                <Badge size="xs" variant="light" color="red">
                                  {t('approvals.retreatStopDist')}:{' '}
                                  {formatRatioPercent(retreatPlan.stop_distance_pct, 2, true)}
                                </Badge>
                              ) : null}
                              {retreatPlan.tp_distance_pct !== null &&
                              retreatPlan.tp_distance_pct !== undefined &&
                              Number.isFinite(retreatPlan.tp_distance_pct) ? (
                                <Badge size="xs" variant="light" color="teal">
                                  {t('approvals.retreatTpDist')}:{' '}
                                  {formatRatioPercent(retreatPlan.tp_distance_pct, 2, true)}
                                </Badge>
                              ) : null}
                              {retreatPlan.max_margin_loss_pct !== null &&
                              retreatPlan.max_margin_loss_pct !== undefined &&
                              Number.isFinite(retreatPlan.max_margin_loss_pct) ? (
                                <Badge size="xs" variant="light" color="orange">
                                  {t('approvals.retreatMaxMarginLoss')}:{' '}
                                  {formatRatioPercent(retreatPlan.max_margin_loss_pct, 1)}
                                </Badge>
                              ) : null}
                              {signal.kind === 'entry' &&
                              retreatPlan.breakeven_price !== null &&
                              retreatPlan.breakeven_price !== undefined &&
                              Number.isFinite(retreatPlan.breakeven_price) ? (
                                <Badge size="xs" variant="outline" color="gray">
                                  {t('approvals.retreatBreakeven')}:{' '}
                                  {formatPrice(retreatPlan.breakeven_price)}
                                </Badge>
                              ) : null}
                            </Group>
                          </Group>
                          <SimpleGrid cols={{ base: 1, sm: 2 }} spacing="xs">
                            <Stack gap={2}>
                              <Text size="xs" fw={600} c="red">
                                {t('approvals.retreatHardStop')}
                              </Text>
                              <Text size="xs">{retreatPlan.hard_stop || '—'}</Text>
                            </Stack>
                            <Stack gap={2}>
                              <Text size="xs" fw={600} c="orange">
                                {t('approvals.retreatInvalidation')}
                              </Text>
                              <Text size="xs">{retreatPlan.invalidation_exit || '—'}</Text>
                            </Stack>
                            <Stack gap={2}>
                              <Text size="xs" fw={600} c="teal">
                                {t('approvals.retreatProfitProtection')}
                              </Text>
                              <Text size="xs">{retreatPlan.profit_protection || '—'}</Text>
                            </Stack>
                            <Stack gap={2}>
                              <Text size="xs" fw={600} c="blue">
                                {t('approvals.retreatTimeFallback')}
                              </Text>
                              <Text size="xs">{retreatPlan.time_and_fallback || '—'}</Text>
                            </Stack>
                          </SimpleGrid>
                        </Stack>
                      </Card>
                    ) : null}

                    {signal.risk_note && signal.risk_note.trim().length > 0 ? (
                      <Alert
                        color="orange"
                        variant="light"
                        py={6}
                        px="sm"
                        icon={<IconAlertTriangle size={14} />}
                        data-testid={`approval-risk-note-${signal.id}`}
                      >
                        <Text size="xs" fw={600}>
                          {t('approvals.rowRiskNote')}: {signal.risk_note}
                        </Text>
                      </Alert>
                    ) : null}

                    {/* Optional full signal text */}
                    {signal.brief_text && signal.brief_text.trim().length > 0 ? (
                      <Accordion variant="contained" chevronPosition="left">
                        <Accordion.Item value="brief">
                          <Accordion.Control py={4}>
                            <Text size="xs" fw={600}>
                              {t('approvals.verbatimText')}
                            </Text>
                          </Accordion.Control>
                          <Accordion.Panel>
                            <ScrollArea.Autosize mah={220} type="auto">
                              <Code block>{signal.brief_text}</Code>
                            </ScrollArea.Autosize>
                          </Accordion.Panel>
                        </Accordion.Item>
                      </Accordion>
                    ) : null}

                    {/* 4-Tier Position Sizing Selector (entry only) */}
                    {signal.kind === 'entry' ? (
                      <Stack gap={6} data-testid={`approval-tier-selector-${signal.id}`}>
                        <Group justify="space-between" wrap="wrap" gap="xs">
                          <Text size="xs" fw={700} c="dimmed">
                            {t('approvals.tierSelectorLabel')}
                          </Text>
                          <Group gap="md" wrap="wrap">
                            {signal.min_notional !== undefined &&
                            Number.isFinite(signal.min_notional) &&
                            signal.min_notional > 0 ? (
                              <Text size="xs" c="dimmed" ff="monospace">
                                {t('approvals.minNotionalLabel')}:{' '}
                                {formatNullableNumber(signal.min_notional, 2, ' USDT')}
                              </Text>
                            ) : null}
                            {signal.available_margin !== undefined &&
                            Number.isFinite(signal.available_margin) ? (
                              <Text size="xs" c="dimmed" ff="monospace">
                                {t('approvals.availableMargin')}:{' '}
                                {formatNullableNumber(signal.available_margin, 2, ' USDT')}
                              </Text>
                            ) : null}
                          </Group>
                        </Group>
                        <SimpleGrid cols={{ base: 1, xs: 2, md: 4 }} spacing="xs">
                          {selection.options.map((opt) => {
                            const frac = toStandardFraction(opt.fraction);
                            const isSelected =
                              frac !== null &&
                              selection.positionFraction !== null &&
                              Math.abs(selection.positionFraction - frac) < 0.001;
                            const pctSlug = Math.round(opt.fraction * 100);
                            return (
                              <Button
                                key={opt.fraction}
                                fullWidth
                                size="xs"
                                h="auto"
                                py={8}
                                px="xs"
                                styles={{ label: { whiteSpace: 'normal', width: '100%' } }}
                                variant={isSelected ? 'filled' : 'outline'}
                                disabled={!opt.meets_min_notional}
                                color={
                                  !opt.meets_min_notional
                                    ? 'orange'
                                    : isSelected
                                      ? 'teal'
                                      : 'gray'
                                }
                                onClick={() => {
                                  if (frac !== null && opt.meets_min_notional) {
                                    clearSignalError(signal.id);
                                    setSelectedMinStakes((prev) => ({
                                      ...prev,
                                      [signal.id]: false,
                                    }));
                                    setSelectedFractions((prev) => ({
                                      ...prev,
                                      [signal.id]: frac,
                                    }));
                                    setStakeOverrides((prev) => {
                                      const next = { ...prev };
                                      delete next[signal.id];
                                      return next;
                                    });
                                  }
                                }}
                                data-testid={`approval-tier-${signal.id}-${pctSlug}`}
                              >
                                <Stack gap={3} align="stretch" w="100%">
                                  <Group justify="space-between" gap={4} wrap="nowrap">
                                    <Text size="xs" fw={700}>
                                      {getTierLabel(opt.fraction, opt.label)}
                                    </Text>
                                    <Text
                                      size="xs"
                                      fw={600}
                                      c={
                                        isSelected
                                          ? undefined
                                          : opt.meets_min_notional
                                            ? 'teal'
                                            : 'orange'
                                      }
                                    >
                                      {opt.meets_min_notional
                                        ? t('approvals.tierExecutable')
                                        : t('approvals.tierMinNotionalWarn')}
                                    </Text>
                                  </Group>
                                  <Group justify="space-between" gap={4} wrap="nowrap">
                                    <Text size="xs" c={isSelected ? undefined : 'dimmed'}>
                                      {t('approvals.tierMarginShort')}
                                    </Text>
                                    <Text size="xs" ff="monospace" fw={600}>
                                      {formatCompactUsdt(opt.stake_amount)}U
                                    </Text>
                                  </Group>
                                  <Group justify="space-between" gap={4} wrap="nowrap">
                                    <Text size="xs" c={isSelected ? undefined : 'dimmed'}>
                                      {t('approvals.tierNotionalShort')}
                                    </Text>
                                    <Text size="xs" ff="monospace" fw={600}>
                                      {formatCompactUsdt(opt.notional)}U
                                    </Text>
                                  </Group>
                                  <Group justify="space-between" gap={4} wrap="nowrap">
                                    <Text size="xs" c={isSelected ? undefined : 'dimmed'}>
                                      {t('approvals.tierMaxLossShort')}
                                    </Text>
                                    <Text
                                      size="xs"
                                      ff="monospace"
                                      fw={700}
                                      c={isSelected ? undefined : 'red'}
                                    >
                                      {formatMaxLossUsdt(opt.max_loss_usdt)}
                                    </Text>
                                  </Group>
                                </Stack>
                              </Button>
                            );
                          })}
                        </SimpleGrid>
                        {selection.minOption ? (
                          <Button
                            size="xs"
                            variant={selection.useMinStake ? 'filled' : 'light'}
                            color="teal"
                            onClick={() => {
                              clearSignalError(signal.id);
                              setSelectedFractions((prev) => ({
                                ...prev,
                                [signal.id]: null,
                              }));
                              setSelectedMinStakes((prev) => ({
                                ...prev,
                                [signal.id]: true,
                              }));
                              setStakeOverrides((prev) => {
                                const next = { ...prev };
                                delete next[signal.id];
                                return next;
                              });
                            }}
                            data-testid={`approval-tier-${signal.id}-min`}
                          >
                            {t('approvals.tierMinExecutable')}:{' '}
                            {formatCompactUsdt(selection.minOption.stake_amount)}U ({' '}
                            {t('approvals.tierNotionalShort')}{' '}
                            {formatCompactUsdt(selection.minOption.notional)}U
                            {selection.minOption.max_loss_usdt !== undefined
                              ? ` · ${formatMaxLossUsdt(selection.minOption.max_loss_usdt)}`
                              : ''}
                            )
                          </Button>
                        ) : null}
                      </Stack>
                    ) : null}

                    {signal.kind === 'entry' &&
                    selection.isValid &&
                    !selection.meetsMinNotional &&
                    selection.minRequiredStake !== null ? (
                      <Alert
                        color="orange"
                        variant="light"
                        py={4}
                        px="sm"
                        icon={<IconAlertTriangle size={14} />}
                        data-testid={`approval-min-notional-hint-${signal.id}`}
                      >
                        <Text size="xs" fw={600}>
                          {t('approvals.minStakeRequiredHint', {
                            minNotional: formatCompactUsdt(selection.minNotionalVal),
                            minStake: formatCompactUsdt(selection.minRequiredStake),
                          })}
                        </Text>
                      </Alert>
                    ) : null}

                    {inlineError ? (
                      <Alert
                        color="orange"
                        variant="light"
                        py={6}
                        px="sm"
                        icon={<IconAlertTriangle size={14} />}
                        data-testid={`approval-action-error-${signal.id}`}
                      >
                        <Text size="xs" fw={600}>
                          {inlineError}
                        </Text>
                      </Alert>
                    ) : null}

                    {/* Action Command */}
                    <Group justify="space-between" align="flex-end" wrap="wrap" gap="xs">
                      <Group gap="xs" align="flex-end" wrap="wrap">
                        {signal.kind === 'entry' ? (
                          <NumberInput
                            size="xs"
                            w={170}
                            label={t('approvals.stakeOverrideLabel')}
                            min={0}
                            decimalScale={2}
                            value={
                              stakeOverrides[signal.id] !== undefined
                                ? stakeOverrides[signal.id]
                                : (selection.stakeAmount ?? '')
                            }
                            onChange={(val) => {
                              clearSignalError(signal.id);
                              setSelectedMinStakes((prev) => ({
                                ...prev,
                                [signal.id]: false,
                              }));
                              setSelectedFractions((prev) => ({
                                ...prev,
                                [signal.id]: null,
                              }));
                              setStakeOverrides((prev) => ({
                                ...prev,
                                [signal.id]: val,
                              }));
                            }}
                            data-testid={`approval-stake-input-${signal.id}`}
                          />
                        ) : null}
                      </Group>

                      <Group gap="xs">
                        <Button
                          size="xs"
                          color="red"
                          variant="light"
                          leftSection={<IconX size={14} />}
                          loading={isBusy}
                          onClick={() => void handleReject(signal)}
                          data-testid={`approval-reject-btn-${signal.id}`}
                        >
                          {t('approvals.rejectBtn')}
                        </Button>
                        <Button
                          size="xs"
                          color="teal"
                          variant="filled"
                          leftSection={<IconCheck size={14} />}
                          loading={isBusy}
                          disabled={
                            signal.kind === 'entry' &&
                            (!selection.isValid || !selection.meetsMinNotional)
                          }
                          onClick={() => handleApproveClick(signal)}
                          data-testid={`approval-approve-btn-${signal.id}`}
                        >
                          {t('approvals.approveBtn')}
                        </Button>
                      </Group>
                    </Group>
                  </Stack>
                </Card>
              );
            })}
          </Stack>
        )}

        {/* Recent settled signals */}
        {data.recent.length > 0 ? (
          <Accordion variant="separated">
            <Accordion.Item value="recent">
              <Accordion.Control py={4}>
                <Text size="xs" fw={600}>
                  {t('approvals.recentTitle', { count: data.recent.length })}
                </Text>
              </Accordion.Control>
              <Accordion.Panel>
                <Table.ScrollContainer minWidth={420}>
                  <Table highlightOnHover withTableBorder fz="xs">
                    <Table.Thead>
                      <Table.Tr>
                        <Table.Th>{t('approvals.colId')}</Table.Th>
                        <Table.Th>{t('approvals.colPair')}</Table.Th>
                        <Table.Th>{t('approvals.colStatus')}</Table.Th>
                        <Table.Th>{t('approvals.colTime')}</Table.Th>
                      </Table.Tr>
                    </Table.Thead>
                    <Table.Tbody>
                      {data.recent.map((item) => (
                        <Table.Tr key={item.id}>
                          <Table.Td ff="monospace">[{formatSignalTag(item.id)}]</Table.Td>
                          <Table.Td fw={600}>{item.pair}</Table.Td>
                          <Table.Td>
                            <Badge size="xs" variant="light" color={statusBadgeColor(item.status)}>
                              {statusLabel(item.status)}
                            </Badge>
                          </Table.Td>
                          <Table.Td ff="monospace">
                            {formatLocalTimestamp(item.created_at)}
                          </Table.Td>
                        </Table.Tr>
                      ))}
                    </Table.Tbody>
                  </Table>
                </Table.ScrollContainer>
              </Accordion.Panel>
            </Accordion.Item>
          </Accordion>
        ) : null}
      </Stack>
    </Card>
  );
}
