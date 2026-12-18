import { describe, expect, it } from 'vitest';
import { resources } from '@/i18n';

const NAMESPACES = ['common', 'trading', 'backtest', 'llm', 'ops', 'wick'] as const;

function flattenLocaleLeaves(
  obj: unknown,
  prefix = '',
): Array<{ key: string; value: string }> {
  if (typeof obj === 'string') {
    return [{ key: prefix, value: obj }];
  }
  if (!obj || typeof obj !== 'object' || Array.isArray(obj)) {
    throw new Error(`Invalid locale node at "${prefix}": expected string or plain object`);
  }
  const entries: Array<{ key: string; value: string }> = [];
  for (const [k, v] of Object.entries(obj)) {
    const nextPrefix = prefix ? `${prefix}.${k}` : k;
    entries.push(...flattenLocaleLeaves(v, nextPrefix));
  }
  return entries;
}

function extractPlaceholders(text: string): string[] {
  const matches = text.matchAll(/\{\{\s*([^}\s]+)\s*\}\}/g);
  return Array.from(new Set(Array.from(matches, (m) => m[1]))).sort();
}

describe('i18n Locale Parity (zh-CN <-> en across all 6 namespaces)', () => {
  it('exposes exactly the 6 required namespaces on both zh-CN and en', () => {
    expect(Object.keys(resources['zh-CN']).sort()).toEqual([...NAMESPACES].sort());
    expect(Object.keys(resources.en).sort()).toEqual([...NAMESPACES].sort());
  });

  for (const ns of NAMESPACES) {
    it(`namespace "${ns}" has 100% identical key trees, identical {{param}} placeholders, and zero empty strings`, () => {
      const zhLeaves = flattenLocaleLeaves(resources['zh-CN'][ns]);
      const enLeaves = flattenLocaleLeaves(resources.en[ns]);

      const zhMap = new Map(zhLeaves.map((entry) => [entry.key, entry.value]));
      const enMap = new Map(enLeaves.map((entry) => [entry.key, entry.value]));

      const zhKeys = Array.from(zhMap.keys()).sort();
      const enKeys = Array.from(enMap.keys()).sort();

      const missingInEn = zhKeys.filter((k) => !enMap.has(k));
      const missingInZh = enKeys.filter((k) => !zhMap.has(k));
      expect(missingInEn, `Keys in zh-CN/${ns} missing in en/${ns}`).toEqual([]);
      expect(missingInZh, `Keys in en/${ns} missing in zh-CN/${ns}`).toEqual([]);
      expect(zhKeys).toEqual(enKeys);

      for (const key of enKeys) {
        const zhVal = zhMap.get(key)!;
        const enVal = enMap.get(key)!;

        expect(zhVal.trim().length, `Empty zh-CN/${ns} value at "${key}"`).toBeGreaterThan(0);
        expect(enVal.trim().length, `Empty en/${ns} value at "${key}"`).toBeGreaterThan(0);

        const zhParams = extractPlaceholders(zhVal);
        const enParams = extractPlaceholders(enVal);
        expect(zhParams, `Placeholder mismatch at ${ns}.${key}`).toEqual(enParams);
      }
    });
  }
});
