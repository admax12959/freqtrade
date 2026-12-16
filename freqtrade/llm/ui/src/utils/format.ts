export function formatDateTime(value: string | number | null | undefined): string {
  if (value === null || value === undefined || value === '') {
    return '-';
  }
  const d = typeof value === 'number' ? new Date(value > 1e12 ? value : value * 1000) : new Date(value);
  if (Number.isNaN(d.getTime())) {
    return String(value);
  }
  return d.toLocaleString('zh-CN', { hour12: false });
}

export function formatMs(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '-';
  }
  return `${Math.round(value)} ms`;
}

export function formatPct(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '-';
  }
  return `${value.toFixed(digits)}%`;
}

export function formatRatioPct(ratio: number | null | undefined, digits = 2): string {
  if (ratio === null || ratio === undefined || Number.isNaN(ratio)) {
    return '-';
  }
  return `${(ratio * 100).toFixed(digits)}%`;
}

export function formatNum(value: number | null | undefined, digits = 2): string {
  if (value === null || value === undefined || Number.isNaN(value)) {
    return '-';
  }
  return value.toFixed(digits);
}

export function shortHash(hash: string | null | undefined, len = 8): string {
  if (!hash) {
    return '-';
  }
  return hash.slice(0, len);
}

export function formatVersion(version: string | number | null | undefined): string {
  if (version === null || version === undefined || version === '') {
    return '-';
  }
  const s = String(version);
  return s.startsWith('v') ? s : `v${s}`;
}

export function hasErrorClass(errorClass: string | null | undefined): boolean {
  return Boolean(errorClass && errorClass.toUpperCase() !== 'NONE');
}

export function actionTagMeta(action: string | null | undefined): { color: string; label: string } {
  const norm = (action || '').toLowerCase();
  switch (norm) {
    case 'long':
      return { color: 'green', label: '做多 (long)' };
    case 'short':
      return { color: 'red', label: '做空 (short)' };
    case 'exit':
    case 'close':
      return { color: 'orange', label: `平仓 (${norm})` };
    case 'hold':
    case 'wait':
      return { color: 'blue', label: `观望 (${norm})` };
    default:
      return { color: 'default', label: action || '未知' };
  }
}

export function gateTagMeta(outcome: string | null | undefined): { color: string; label: string } {
  const norm = (outcome || '').toLowerCase();
  switch (norm) {
    case 'approved':
      return { color: 'success', label: '已放行 (approved)' };
    case 'blocked':
      return { color: 'error', label: '已拦截 (blocked)' };
    case 'degraded':
      return { color: 'warning', label: '降级处理 (degraded)' };
    case 'none':
      return { color: 'default', label: '非候选 (none)' };
    case 'skipped':
      return { color: 'default', label: '已跳过 (skipped)' };
    default:
      return { color: 'default', label: outcome || '-' };
  }
}

export function circuitTagMeta(state: string | null | undefined): {
  status: 'success' | 'error' | 'warning' | 'default';
  color: string;
  label: string;
} {
  const norm = (state || '').toLowerCase();
  switch (norm) {
    case 'closed':
      return { status: 'success', color: 'success', label: '正常闭合 (CLOSED)' };
    case 'open':
      return { status: 'error', color: 'error', label: '已熔断 (OPEN)' };
    case 'half_open':
      return { status: 'warning', color: 'warning', label: '半开试探 (HALF_OPEN)' };
    default:
      return { status: 'default', color: 'default', label: state || '未知' };
  }
}

export function evalStatusMeta(status: string | null | undefined): {
  color: string;
  label: string;
  isTerminal: boolean;
} {
  const norm = (status || '').toLowerCase();
  switch (norm) {
    case 'pending':
    case 'queued':
      return { color: 'default', label: '排队中', isTerminal: false };
    case 'running':
      return { color: 'processing', label: '回放测评中', isTerminal: false };
    case 'completed':
    case 'succeeded':
    case 'done':
      return { color: 'success', label: '已完成', isTerminal: true };
    case 'failed':
      return { color: 'error', label: '执行失败', isTerminal: true };
    case 'cancelled':
    case 'canceled':
      return { color: 'warning', label: '已取消', isTerminal: true };
    default:
      return { color: 'default', label: status || '未知', isTerminal: true };
  }
}

export function safeJsonStringify(value: unknown): string {
  if (value === null || value === undefined) {
    return '';
  }
  if (typeof value === 'string') {
    return value;
  }
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
