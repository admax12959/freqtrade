import { useState } from 'react';
import { Button, Group, Stack, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { approvalsApi } from '@/core/api/approvalsApi';
import { runOptimisticEntityMutation } from '@/core/api/optimistic';
import type { PendingApprovalSignal } from '@/core/api/types';
import type { WickApprovalChannel } from '@/core/api/wickTypes';
import { useWickStore } from '@/store/wickStore';
import { fmtClock, fmtPrice } from '../format';
import { useNow } from '../useNow';

interface LocalDecision {
  status: 'approved' | 'rejected';
  channel: WickApprovalChannel;
  /** true until the server answers */
  optimistic: boolean;
}

export interface ApprovalPanelProps {
  botId: string;
  pending: PendingApprovalSignal[];
  recent: PendingApprovalSignal[];
  refresh: () => Promise<void>;
}

function channelOf(s: PendingApprovalSignal): WickApprovalChannel | null {
  return s.decision_channel ?? null;
}

export function ApprovalPanel({ botId, pending, recent, refresh }: ApprovalPanelProps) {
  const { t } = useTranslation('wick');
  const now = useNow(1000);
  const updates = useWickStore((s) => s.approvalUpdates);
  const [local, setLocal] = useState<Record<string, LocalDecision>>({});
  const [notes, setNotes] = useState<Record<string, string>>({});

  const decide = async (signal: PendingApprovalSignal, action: 'approve' | 'reject') => {
    const status = action === 'approve' ? 'approved' : 'rejected';
    const clear = () =>
      setLocal((prev) => {
        const next = { ...prev };
        delete next[signal.id];
        return next;
      });
    const result = await runOptimisticEntityMutation({
      entityKey: `wick-approval:${botId}:${signal.id}`,
      applyOptimistic: () => {
        setNotes((p) => ({ ...p, [signal.id]: '' }));
        setLocal((prev) => ({ ...prev, [signal.id]: { status, channel: 'web', optimistic: true } }));
      },
      rollbackEntity: clear,
      execute: () =>
        action === 'approve'
          ? approvalsApi.approveSignal(botId, signal.id)
          : approvalsApi.rejectSignal(botId, signal.id),
      errorTitle: t('inspector.approval.failed'),
    });
    if (!result.ok) {
      return;
    }
    const res = result.data;
    if (!res.ok) {
      const final = res.signal;
      if (final && final.status !== 'pending') {
        clear();
        setNotes((p) => ({
          ...p,
          [signal.id]: t('inspector.approval.alreadyDecided', {
            status: t(`inspector.approval.status.${final.status}`),
            channel: t(`enums.channel.${channelOf(final) ?? 'system'}`),
          }),
        }));
      } else {
        clear();
        setNotes((p) => ({ ...p, [signal.id]: t('inspector.approval.failed') }));
      }
    } else {
      setLocal((prev) => ({ ...prev, [signal.id]: { status, channel: 'web', optimistic: false } }));
    }
    await refresh();
  };

  const rows = pending.filter((s) => {
    const upd = updates[s.id];
    return !(upd && upd.status !== 'pending');
  });

  return (
    <Stack gap="xs" data-testid="wick-approvals">
      <Text size="sm" fw={600}>
        {t('inspector.approval.title')}
      </Text>
      {rows.length === 0 ? (
        <Text size="sm" c="dimmed">
          {t('inspector.approval.empty')}
        </Text>
      ) : (
        rows.map((s) => {
          const l = local[s.id];
          const expiresMs = Date.parse(s.expires_at);
          const secondsLeft = Number.isFinite(expiresMs) ? Math.round((expiresMs - now) / 1000) : null;
          const expired = secondsLeft !== null && secondsLeft <= 0;
          return (
            <Stack gap={2} key={s.id} data-testid={`wick-approval-${s.id}`}>
              <Group justify="space-between" wrap="nowrap" align="center">
                <Stack gap={0}>
                  <Text size="sm">
                    {s.kind === 'cancel'
                      ? t('inspector.approval.cancelLine', {
                          pair: s.pair,
                          price: fmtPrice(s.limit_price ?? s.ref_price),
                        })
                      : t('inspector.approval.line', {
                          pair: s.pair,
                          price: fmtPrice(s.limit_price ?? s.ref_price),
                          notional: fmtPrice(s.notional),
                        })}
                  </Text>
                  <Text size="xs" c={expired ? 'red' : 'dimmed'}>
                    {expired
                      ? t('inspector.approval.expired')
                      : secondsLeft !== null
                        ? t('inspector.approval.expiresIn', { seconds: secondsLeft })
                        : ''}
                  </Text>
                </Stack>
                {l ? (
                  <Text size="sm" c="dimmed" data-testid={`wick-approval-state-${s.id}`}>
                    {l.optimistic
                      ? t('inspector.approval.submitting')
                      : t('inspector.approval.decidedBy', {
                          channel: t(`enums.channel.${l.channel}`),
                          status: t(`inspector.approval.status.${l.status}`),
                        })}
                  </Text>
                ) : (
                  <Group gap="xs" wrap="nowrap">
                    <Button
                      size="xs"
                      onClick={() => void decide(s, 'approve')}
                      disabled={expired}
                      data-testid={`wick-approve-${s.id}`}
                    >
                      {t('inspector.approval.approve')}
                    </Button>
                    <Button
                      size="xs"
                      variant="default"
                      onClick={() => void decide(s, 'reject')}
                      disabled={expired}
                      data-testid={`wick-reject-${s.id}`}
                    >
                      {t('inspector.approval.reject')}
                    </Button>
                  </Group>
                )}
              </Group>
              {notes[s.id] ? (
                <Text size="xs" c="yellow" data-testid={`wick-approval-note-${s.id}`}>
                  {notes[s.id]}
                </Text>
              ) : null}
            </Stack>
          );
        })
      )}
      {recent.length > 0 ? (
        <Stack gap={2} data-testid="wick-approvals-recent">
          <Text size="xs" c="dimmed">
            {t('inspector.approval.recent')}
          </Text>
          {recent.slice(0, 5).map((s) => {
            const ch = channelOf(s);
            const upd = updates[s.id];
            const channel = upd?.channel ?? ch;
            const when = s.decided_at ? Date.parse(s.decided_at) : Number.NaN;
            return (
              <Text size="xs" key={s.id}>
                {s.pair} {t(`inspector.approval.status.${s.status}`)}
                {channel ? ` / ${t(`enums.channel.${channel}`)}` : ''}
                {Number.isFinite(when) ? ` / ${fmtClock(when)}` : ''}
              </Text>
            );
          })}
        </Stack>
      ) : null}
    </Stack>
  );
}
