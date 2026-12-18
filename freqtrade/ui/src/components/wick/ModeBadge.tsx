import { Badge } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import type { WickMode } from '@/core/api/wickTypes';
import { isModeConfirmed } from '@/core/wick/reducer';
import { useWickStore } from '@/store/wickStore';

const MODE_COLOR: Record<WickMode, string> = {
  test: 'gray',
  dry_run: 'blue',
  live: 'red',
};

/** Reads the one backend-owned mode field; shows "unconfirmed" when snapshot and heartbeat disagree. */
export function ModeBadge() {
  const { t } = useTranslation('wick');
  const stream = useWickStore((s) => s.stream);
  const confirmed = isModeConfirmed(stream);
  if (!confirmed || stream.mode === null) {
    return (
      <Badge color="gray" variant="outline" data-testid="wick-mode-badge" data-mode="unconfirmed">
        {t('enums.mode.unconfirmed')}
      </Badge>
    );
  }
  return (
    <Badge
      color={MODE_COLOR[stream.mode]}
      variant={stream.mode === 'live' ? 'filled' : 'light'}
      data-testid="wick-mode-badge"
      data-mode={stream.mode}
    >
      {t(`enums.mode.${stream.mode}`)}
    </Badge>
  );
}
