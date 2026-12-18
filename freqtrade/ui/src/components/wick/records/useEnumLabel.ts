import { useCallback } from 'react';
import { useTranslation } from 'react-i18next';
import { DASH } from './recordsFormat';

/** Label from wick enums.<group>.<value>; unknown values fall back to the raw wire string. */
export function useEnumLabel() {
  const { t } = useTranslation('wick');
  return useCallback(
    (group: string, value: string | null | undefined): string =>
      value ? t(`enums.${group}.${value}`, { defaultValue: value }) : DASH,
    [t],
  );
}
