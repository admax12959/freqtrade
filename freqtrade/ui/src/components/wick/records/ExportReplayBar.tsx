import { useEffect, useState } from 'react';
import { Anchor, Button, Group, Stack, Text } from '@mantine/core';
import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { isAbortError } from '@/components/llm/formatters';
import { wickApi } from '@/core/api/wickApi';
import type { WickEpisodeFilter, WickReplayResult } from '@/core/api/wickTypes';
import { resourceCoordinator } from '@/core/state/epochResource';
import { useBotStore } from '@/store/botStore';
import { EXPORT_MAX, exportFilename, recordsPath } from './recordsFormat';

const EXPORT_KEY = 'wick:records:export';
const REPLAY_KEY = 'wick:records:replay';

function downloadText(body: string, filename: string): void {
  const url = URL.createObjectURL(new Blob([body], { type: 'application/x-ndjson' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export interface ExportReplayBarProps {
  botId: string;
  filter: WickEpisodeFilter;
  /** Server total for this exact filter; null while it is loading. */
  total: number | null;
}

/** Mount with key=<filter> so a filter change drops pending requests and old results. */
export function ExportReplayBar({ botId, filter, total }: ExportReplayBarProps) {
  const { t } = useTranslation('wick');
  const [exporting, setExporting] = useState(false);
  const [exportFailed, setExportFailed] = useState(false);
  const [replaying, setReplaying] = useState(false);
  const [replayFailed, setReplayFailed] = useState(false);
  const [replay, setReplay] = useState<WickReplayResult | null>(null);

  useEffect(
    () => () => {
      resourceCoordinator.abort(EXPORT_KEY);
      resourceCoordinator.abort(REPLAY_KEY);
    },
    [],
  );

  const current = (token: Parameters<typeof resourceCoordinator.isCurrent>[0]) =>
    resourceCoordinator.isCurrent(token, useBotStore.getState().activeBotId ?? undefined);

  const tooMany = total !== null && total > EXPORT_MAX;
  const canExport = total !== null && total > 0 && !tooMany && !exporting;

  const runExport = async () => {
    const token = resourceCoordinator.begin(EXPORT_KEY, botId);
    setExporting(true);
    setExportFailed(false);
    try {
      const body = await wickApi.exportEpisodes(botId, filter, { signal: token.signal });
      if (!current(token)) return;
      downloadText(body, exportFilename(filter.mode ?? null));
    } catch (err) {
      if (isAbortError(err) || !current(token)) return;
      setExportFailed(true);
    } finally {
      if (resourceCoordinator.isCurrent(token)) setExporting(false);
    }
  };

  const runReplay = async () => {
    const token = resourceCoordinator.begin(REPLAY_KEY, botId);
    setReplaying(true);
    setReplayFailed(false);
    setReplay(null);
    try {
      const res = await wickApi.replayEpisodes(botId, { filter }, { signal: token.signal });
      if (!current(token)) return;
      setReplay(res);
    } catch (err) {
      if (isAbortError(err) || !current(token)) return;
      setReplayFailed(true);
    } finally {
      if (resourceCoordinator.isCurrent(token)) setReplaying(false);
    }
  };

  return (
    <Stack gap={6}>
      <Group gap="sm">
        <Button
          size="xs"
          variant="default"
          disabled={!canExport}
          loading={exporting}
          onClick={runExport}
        >
          {exporting
            ? t('records.export.pending')
            : t('records.export.button', { total: total ?? 0 })}
        </Button>
        <Button
          size="xs"
          variant="default"
          disabled={total === null || replaying}
          loading={replaying}
          onClick={runReplay}
        >
          {replaying ? t('records.replay.pending') : t('records.replay.button')}
        </Button>
      </Group>

      {tooMany ? (
        <Text size="xs" c="red">
          {t('records.export.tooMany', { max: EXPORT_MAX })}
        </Text>
      ) : null}
      {exportFailed ? (
        <Text size="xs" c="red" role="alert">
          {t('records.export.failed')}
        </Text>
      ) : null}
      {replayFailed ? (
        <Text size="xs" c="red" role="alert">
          {t('records.replay.failed')}
        </Text>
      ) : null}

      {replay ? (
        <Group gap="sm" data-testid="replay-result">
          {replay.total === 0 ? (
            <Text size="sm" c="dimmed">
              {t('records.replay.empty')}
            </Text>
          ) : (
            <>
              <Text size="sm" style={{ fontVariantNumeric: 'tabular-nums' }}>
                {t('records.replay.result', {
                  identical: replay.identical,
                  diverged: replay.diverged,
                })}
              </Text>
              {replay.diverged === 0 ? (
                <Text size="sm" c="teal">
                  {t('records.replay.allIdentical')}
                </Text>
              ) : (
                <>
                  <Text size="sm" c="red">
                    {t('records.replay.diverged')}
                  </Text>
                  {replay.first_diverged_episode_id ? (
                    <Anchor
                      component={Link}
                      to={recordsPath(replay.first_diverged_episode_id)}
                      size="sm"
                    >
                      {t('records.replay.openFirst')}
                    </Anchor>
                  ) : null}
                </>
              )}
            </>
          )}
        </Group>
      ) : null}
    </Stack>
  );
}
