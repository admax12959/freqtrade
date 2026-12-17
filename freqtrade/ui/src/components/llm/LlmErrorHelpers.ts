import { ApiError } from '@/core/api/client';
import type {
  CertificateStatus,
  GateCheckOut,
  StructuredApiErrorPayload,
} from '@/core/api/types';

export interface ParsedStructuredError {
  code: string | null;
  message: string;
  gates: GateCheckOut[];
}

export function parseLlmStructuredError(
  err: unknown,
  t: (key: string, opts?: Record<string, unknown>) => string,
): ParsedStructuredError {
  if (err instanceof ApiError) {
    const payload = err.payload as StructuredApiErrorPayload | undefined;
    const code = typeof payload?.code === 'string' && payload.code ? payload.code : null;
    const gates = Array.isArray(payload?.gates) ? payload.gates : [];
    if (code) {
      const translated = t(`errors.${code}`, { defaultValue: '' });
      if (translated) {
        return { code, message: translated, gates };
      }
    }
    return {
      code,
      message: err.detail || err.message || t('common.unknownError'),
      gates,
    };
  }
  if (err instanceof Error && err.message) {
    return { code: null, message: err.message, gates: [] };
  }
  return { code: null, message: t('common.unknownError'), gates: [] };
}

export function resolveCertificateBadge(
  status: CertificateStatus | string | undefined,
  t: (key: string) => string,
): { color: string; label: string } {
  switch (status) {
    case 'passed':
      return { color: 'teal', label: t('bindings.certPassed') };
    case 'legacy_migrated':
      return { color: 'yellow', label: t('bindings.certLegacyMigrated') };
    case 'cold_start_override':
      return { color: 'orange', label: t('bindings.certPendingReeval') };
    case 'failed':
      return { color: 'red', label: t('bindings.certFailed') };
    case 'missing':
    default:
      return { color: 'gray', label: t('bindings.certMissing') };
  }
}
