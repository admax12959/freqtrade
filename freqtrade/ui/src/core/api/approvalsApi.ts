import { botFetch } from './client';
import type { RequestOpts } from './freqtradeApi';
import type {
  ApprovalActionResponse,
  ApprovalsResponse,
  ApproveSignalPayload,
  RejectSignalPayload,
} from './types';

export const approvalsApi = {
  getApprovals: (botId: string, opts?: RequestOpts) =>
    botFetch<ApprovalsResponse>(botId, '/approvals', opts),

  approveSignal: (
    botId: string,
    signalId: string,
    payload: ApproveSignalPayload = {},
    opts?: RequestOpts,
  ) =>
    botFetch<ApprovalActionResponse>(
      botId,
      `/approvals/${encodeURIComponent(signalId)}/approve`,
      {
        method: 'POST',
        body: payload,
        ...opts,
      },
    ),

  rejectSignal: (
    botId: string,
    signalId: string,
    payload: RejectSignalPayload = {},
    opts?: RequestOpts,
  ) =>
    botFetch<ApprovalActionResponse>(
      botId,
      `/approvals/${encodeURIComponent(signalId)}/reject`,
      {
        method: 'POST',
        body: payload,
        ...opts,
      },
    ),
};
