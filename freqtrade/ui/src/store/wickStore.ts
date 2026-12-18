import { create } from 'zustand';
import type { WickServerFrame } from '@/core/api/wickTypes';
import type { WickConnState } from '@/core/wick/connection';
import {
  applyWickFrame,
  initialWickStreamState,
  parseApprovalEvent,
  type WickApplyOutcome,
  type WickApprovalUpdate,
  type WickStreamState,
} from '@/core/wick/reducer';
import { clearAllSeries, recordStateFrame } from '@/core/wick/seriesRegistry';

export interface WickStoreState {
  botId: string | null;
  conn: WickConnState;
  /** Wall-clock ms of the last frame of any kind; null before the first. */
  lastFrameAtMs: number | null;
  stream: WickStreamState;
  /** Latest APPROVAL event per signal id, for sub-second sync with Discord/Telegram. */
  approvalUpdates: Record<string, WickApprovalUpdate>;
  /** Bumped when ring series change, so charts can redraw without React state per point. */
  seriesVersion: number;
  bind: (botId: string | null) => void;
  setConn: (conn: WickConnState) => void;
  ingest: (frame: WickServerFrame, nowMs: number) => WickApplyOutcome;
  reset: () => void;
}

export const useWickStore = create<WickStoreState>()((set, get) => ({
  botId: null,
  conn: 'closed',
  lastFrameAtMs: null,
  stream: initialWickStreamState(),
  approvalUpdates: {},
  seriesVersion: 0,

  bind: (botId) => {
    if (get().botId === botId) {
      return;
    }
    clearAllSeries();
    set({
      botId,
      conn: 'closed',
      lastFrameAtMs: null,
      stream: initialWickStreamState(),
      approvalUpdates: {},
      seriesVersion: 0,
    });
  },

  setConn: (conn) => set({ conn }),

  ingest: (frame, nowMs) => {
    const { stream: prev, approvalUpdates, seriesVersion } = get();
    const { state, outcome } = applyWickFrame(prev, frame);
    if (outcome === 'resync') {
      set({ stream: state, lastFrameAtMs: nowMs });
      return outcome;
    }
    if (outcome === 'ignored') {
      set({ lastFrameAtMs: nowMs });
      return outcome;
    }

    let nextApprovals = approvalUpdates;
    let nextVersion = seriesVersion;
    if (frame.kind === 'snapshot') {
      clearAllSeries();
      for (const s of frame.symbols) {
        recordStateFrame(s);
      }
      nextVersion += 1;
      nextApprovals = {};
      for (const ev of frame.events) {
        const u = parseApprovalEvent(ev);
        if (u) {
          nextApprovals = { ...nextApprovals, [u.signalId]: u };
        }
      }
    } else if (frame.kind === 'state') {
      recordStateFrame(frame);
      nextVersion += 1;
    } else if (frame.kind === 'event') {
      const u = parseApprovalEvent(frame);
      if (u) {
        nextApprovals = { ...nextApprovals, [u.signalId]: u };
      }
    }
    set({
      stream: state,
      lastFrameAtMs: nowMs,
      approvalUpdates: nextApprovals,
      seriesVersion: nextVersion,
    });
    return outcome;
  },

  reset: () => {
    clearAllSeries();
    set({
      stream: initialWickStreamState(),
      lastFrameAtMs: null,
      approvalUpdates: {},
      seriesVersion: 0,
    });
  },
}));
