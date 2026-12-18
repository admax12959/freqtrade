import { useMemo, useState } from 'react';
import { Divider, Stack, Text, Title } from '@mantine/core';
import { useNavigate, useParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { EpisodeDrawer } from '@/components/wick/records/EpisodeDrawer';
import { EpisodeFilters } from '@/components/wick/records/EpisodeFilters';
import { EpisodeTable } from '@/components/wick/records/EpisodeTable';
import { ExportReplayBar } from '@/components/wick/records/ExportReplayBar';
import { WickHistoryView } from '@/components/wick/records/WickHistoryView';
import {
  buildFilter,
  DEFAULT_SYMBOLS,
  EMPTY_DRAFT,
  recordsPath,
  type FilterDraft,
  type ModeChoice,
} from '@/components/wick/records/recordsFormat';
import { useEpisodeList } from '@/components/wick/records/useEpisodeList';
import { useBotStore } from '@/store/botStore';
import { useWickStore } from '@/store/wickStore';

export function RecordsPage() {
  const { t } = useTranslation('wick');
  const navigate = useNavigate();
  const { episodeId: rawEpisodeId } = useParams<{ episodeId: string }>();
  const episodeId = useMemo(() => {
    if (!rawEpisodeId) return null;
    try {
      return decodeURIComponent(rawEpisodeId);
    } catch {
      return rawEpisodeId;
    }
  }, [rawEpisodeId]);

  const botId = useBotStore((s) => s.activeBotId);
  const streamMode = useWickStore((s) => s.stream.mode);

  const [draft, setDraft] = useState<FilterDraft>(EMPTY_DRAFT);
  /** undefined = follow the current mode; any explicit choice (including all) sticks. */
  const [modeChoice, setModeChoice] = useState<ModeChoice | undefined>(undefined);
  const mode: ModeChoice = modeChoice ?? streamMode ?? 'all';

  const filter = useMemo(
    () => buildFilter(draft, mode === 'all' ? null : mode),
    [draft, mode],
  );
  const filterKey = JSON.stringify(filter);

  const list = useEpisodeList(botId, filter);

  const symbolOptions = useMemo(() => {
    const set = new Set<string>(DEFAULT_SYMBOLS);
    for (const r of list.items) set.add(r.symbol);
    for (const s of draft.symbol) set.add(s);
    return [...set].sort();
  }, [list.items, draft.symbol]);

  if (!botId) {
    return (
      <Text size="sm" c="dimmed">
        {t('records.noBot')}
      </Text>
    );
  }

  return (
    <Stack gap="lg">
      <Title order={3}>{t('records.tabs.history')}</Title>
      <WickHistoryView botId={botId} />
      <Divider />
      <Title order={4}>{t('records.title')}</Title>
      <EpisodeFilters
        draft={draft}
        onDraftChange={setDraft}
        mode={mode}
        onModeChange={setModeChoice}
        symbolOptions={symbolOptions}
      />
      <ExportReplayBar
        key={`${botId}|${filterKey}`}
        botId={botId}
        filter={filter}
        total={list.total}
      />
      <EpisodeTable list={list} />
      <EpisodeDrawer
        botId={botId}
        episodeId={episodeId}
        onClose={() => navigate(recordsPath())}
      />
    </Stack>
  );
}
