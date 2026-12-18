import { useCallback, useEffect, useRef, useState } from 'react';
import { approvalsApi } from '@/core/api/approvalsApi';
import type { PendingApprovalSignal } from '@/core/api/types';
import { useWickStore } from '@/store/wickStore';

const POLL_MS = 5_000;
const WICK_TAG_PREFIX = 'wick';

export function isWickSignal(s: PendingApprovalSignal): boolean {
  return s.entry_tag.toLowerCase().startsWith(WICK_TAG_PREFIX);
}

export interface WickApprovalsData {
  pending: PendingApprovalSignal[];
  recent: PendingApprovalSignal[];
  error: boolean;
  refresh: () => Promise<void>;
}

/**
 * Wick-tagged signals from the existing approvals API (single queue, no duplicate).
 * Refetches on every 5s poll AND immediately when an APPROVAL ledger event arrives,
 * so a decision made on Discord or Telegram shows up in under a second.
 */
export function useWickApprovals(botId: string | null): WickApprovalsData {
  const [pending, setPending] = useState<PendingApprovalSignal[]>([]);
  const [recent, setRecent] = useState<PendingApprovalSignal[]>([]);
  const [error, setError] = useState(false);
  const epoch = useRef(0);
  const approvalUpdates = useWickStore((s) => s.approvalUpdates);

  const refresh = useCallback(async () => {
    if (!botId) {
      return;
    }
    const mine = ++epoch.current;
    try {
      const res = await approvalsApi.getApprovals(botId);
      if (mine !== epoch.current) {
        return;
      }
      setPending(res.pending.filter(isWickSignal));
      setRecent(res.recent.filter(isWickSignal));
      setError(false);
    } catch {
      if (mine === epoch.current) {
        setError(true);
      }
    }
  }, [botId]);

  useEffect(() => {
    void refresh();
    const id = setInterval(() => void refresh(), POLL_MS);
    return () => {
      clearInterval(id);
      epoch.current += 1;
    };
  }, [refresh]);

  const updateCount = Object.keys(approvalUpdates).length;
  const latestSeq = Object.values(approvalUpdates).reduce((m, u) => Math.max(m, u.seq), 0);
  useEffect(() => {
    if (updateCount > 0) {
      void refresh();
    }
  }, [updateCount, latestSeq, refresh]);

  return { pending, recent, error, refresh };
}
