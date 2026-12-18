import { Alert, Progress, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { selectWickBanner } from '@/core/wick/selectors';
import { useWickStore } from '@/store/wickStore';
import { useNow } from './useNow';

/** One banner at most; a thin progress bar while resyncing or connecting. */
export function WickBannerView() {
  const { t } = useTranslation('wick');
  const stream = useWickStore((s) => s.stream);
  const conn = useWickStore((s) => s.conn);
  const lastFrameAtMs = useWickStore((s) => s.lastFrameAtMs);
  const now = useNow(1000);
  const banner = selectWickBanner(stream, conn, lastFrameAtMs, now);
  const isObserveOnly = stream.executionPolicy === 'observe_only';

  return (
    <>
      {conn === 'resyncing' || conn === 'connecting' ? (
        <Progress value={100} animated size="xs" aria-label={t(`shell.conn.${conn}`)} />
      ) : null}
      {banner !== null ? (
        <BannerBody banner={banner} />
      ) : isObserveOnly ? (
        <Alert
          color="blue"
          variant="light"
          title={t('shell.banner.observeOnlyTitle')}
          data-testid="wick-observe-banner"
        >
          <Text size="sm">{t('shell.banner.observeOnlyBody')}</Text>
        </Alert>
      ) : null}
    </>
  );
}

function BannerBody({ banner }: { banner: NonNullable<ReturnType<typeof selectWickBanner>> }) {
  const { t } = useTranslation('wick');
  switch (banner.kind) {
    case 'engine_boot':
      return (
        <Alert color="yellow" variant="light" title={t('shell.banner.engineBootTitle')} data-testid="wick-banner" data-kind="engine_boot">
          <Text size="sm">{t('shell.banner.engineBootBody')}</Text>
        </Alert>
      );
    case 'engine_halt':
      return (
        <Alert color="red" variant="light" title={t('shell.banner.engineHaltTitle')} data-testid="wick-banner" data-kind="engine_halt">
          <Text size="sm">
            {banner.symbols && banner.symbols.length > 0
              ? t('shell.banner.engineHaltStale', { symbols: banner.symbols.join(', ') })
              : banner.reason
                ? t('shell.banner.engineHaltReason', { reason: banner.reason })
                : t('shell.banner.engineHaltFeed')}
          </Text>
        </Alert>
      );
    case 'ref_stale':
      return (
        <Alert color="yellow" variant="light" title={t('shell.banner.refStaleTitle')} data-testid="wick-banner" data-kind="ref_stale">
          <Text size="sm">{t('shell.banner.refStaleBody')}</Text>
        </Alert>
      );
    case 'link_stale':
      return (
        <Alert color="gray" variant="light" title={t('shell.banner.linkStaleTitle')} data-testid="wick-banner" data-kind="link_stale">
          <Text size="sm">{t('shell.banner.linkStaleBody', { seconds: banner.ageSeconds ?? 0 })}</Text>
        </Alert>
      );
    default: {
      const _never: never = banner.kind;
      void _never;
      return null;
    }
  }
}
