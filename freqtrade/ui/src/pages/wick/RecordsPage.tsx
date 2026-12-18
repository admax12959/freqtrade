import { useMemo, useState } from 'react';
import { Stack, Tabs, Text } from '@mantine/core';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { useTranslation } from 'react-i18next';
import { wickApi } from '@/core/api/wickApi';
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

type RecordsTab = 'lab' | 'episodes';

const EPISODES_PATH = `${recordsPath()}?tab=episodes`;

function EpisodesSection({ botId, episodeId }: { botId: string; episodeId: string | null }) {
  const navigate = useNavigate();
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

  return (
    <Stack gap="md">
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
        onClose={() => navigate(EPISODES_PATH)}
      />
    </Stack>
  );
}

export function RecordsPage() {
  const { t } = useTranslation('wick');
  const navigate = useNavigate();
  const [params, setParams] = useSearchParams();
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
  const labAvailable = typeof wickApi.getHistoryWicks === 'function';
  const tab: RecordsTab =
    !labAvailable || episodeId !== null || params.get('tab') === 'episodes' ? 'episodes' : 'lab';

  /** Panels mount on first visit and then stay mounted, so filters survive tab switches. */
  const [visited, setVisited] = useState<ReadonlySet<RecordsTab>>(() => new Set([tab]));
  if (!visited.has(tab)) {
    setVisited(new Set([...visited, tab]));
  }

  if (!botId) {
    return (
      <Text size="sm" c="dimmed">
        {t('records.noBot')}
      </Text>
    );
  }

  if (!labAvailable) {
    return <EpisodesSection botId={botId} episodeId={episodeId} />;
  }

  const selectTab = (value: string | null) => {
    const next: RecordsTab = value === 'episodes' ? 'episodes' : 'lab';
    if (episodeId !== null) {
      navigate(`${recordsPath()}?tab=${next}`);
      return;
    }
    setParams(next === 'lab' ? {} : { tab: next }, { replace: true });
  };

  return (
    <Tabs value={tab} onChange={selectTab} keepMounted>
      <Tabs.List mb="md">
        <Tabs.Tab value="lab">{t('records.tabs.history')}</Tabs.Tab>
        <Tabs.Tab value="episodes">{t('records.tabs.episodes')}</Tabs.Tab>
      </Tabs.List>
      <Tabs.Panel value="lab">
        {visited.has('lab') ? <WickHistoryView botId={botId} /> : null}
      </Tabs.Panel>
      <Tabs.Panel value="episodes">
        {visited.has('episodes') ? <EpisodesSection botId={botId} episodeId={episodeId} /> : null}
      </Tabs.Panel>
    </Tabs>
  );
}
