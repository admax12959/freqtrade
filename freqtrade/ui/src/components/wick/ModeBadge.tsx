import { Badge } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickMode } from '@/core/api/wickTypes';
import { useWickMode, useWickModeConfirmed } from '@/store/wickSelectors';

const MODE_COLOR: Record<WickMode, string> = {
  test: 'gray',
  dry_run: 'blue',
  live: 'red',
};

/** Reads the one backend-owned mode field; shows "unconfirmed" when snapshot and heartbeat disagree. */
export function ModeBadge() {
  const { t } = useTranslation('wick');
  const mode = useWickMode();
  const confirmed = useWickModeConfirmed();
  if (!confirmed || mode === null) {
    return (
      <Badge color="gray" variant="outline" data-testid="wick-mode-badge" data-mode="unconfirmed">
        {t('enums.mode.unconfirmed')}
      </Badge>
    );
  }
  return (
    <Badge
      color={MODE_COLOR[mode]}
      variant={mode === 'live' ? 'filled' : 'light'}
      data-testid="wick-mode-badge"
      data-mode={mode}
    >
      {t(`enums.mode.${mode}`)}
    </Badge>
  );
}
