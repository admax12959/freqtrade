import { Alert, Progress, Text } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import { useShallow } from 'zustand/react/shallow';
import { selectWickBanner, type WickBanner } from '@/core/wick/selectors';
import { useWickStore } from '@/store/wickStore';
import { SecondsSince } from './useNow';

/** One banner at most; a thin progress bar while resyncing or connecting. */
export function WickBannerView() {
  const { t } = useTranslation('wick');
  const conn = useWickStore((s) => s.conn);
  const isObserveOnly = useWickStore((s) => s.stream.executionPolicy === 'observe_only');
  // Flattened to primitives so the banner re-renders only when what it says changes.
  const flat = useWickStore(
    useShallow((s) => {
      const b = selectWickBanner(s.stream, s.conn, s.lastFrameAtMs);
      return {
        kind: b?.kind ?? null,
        reason: b?.reason,
        symbols: b?.symbols?.join(', '),
        lastFrameAtMs: b?.lastFrameAtMs,
      };
    }),
  );
  const banner: FlatBanner | null = flat.kind === null ? null : { ...flat, kind: flat.kind };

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

/** WickBanner with its symbol list pre-joined, so it compares shallowly. */
interface FlatBanner {
  kind: WickBanner['kind'];
  reason?: string;
  symbols?: string;
  lastFrameAtMs?: number;
}

function BannerBody({ banner }: { banner: FlatBanner }) {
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
            {banner.symbols
              ? t('shell.banner.engineHaltStale', { symbols: banner.symbols })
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
          <Text size="sm">
            <SecondsSince fromMs={banner.lastFrameAtMs ?? Date.now()}>
              {(seconds) => t('shell.banner.linkStaleBody', { seconds })}
            </SecondsSince>
          </Text>
        </Alert>
      );
    default: {
      const _never: never = banner.kind;
      void _never;
      return null;
    }
  }
}
