import { Group, MultiSelect, Select, TextInput } from '@mantine/core';
import { useTranslation } from 'react-i18next';
import {
  WICK_OUTCOMES,
  WICK_REGIMES,
  type WickMode,
  type WickOutcome,
  type WickRegime,
} from '@/core/api/wickTypes';
import type { FilterDraft, ModeChoice } from './recordsFormat';
import { useEnumLabel } from './useEnumLabel';

const MODES: readonly WickMode[] = ['test', 'dry_run', 'live'];

export interface EpisodeFiltersProps {
  draft: FilterDraft;
  onDraftChange: (next: FilterDraft) => void;
  mode: ModeChoice;
  onModeChange: (next: ModeChoice) => void;
  symbolOptions: string[];
}

export function EpisodeFilters({
  draft,
  onDraftChange,
  mode,
  onModeChange,
  symbolOptions,
}: EpisodeFiltersProps) {
  const { t } = useTranslation('wick');
  const label = useEnumLabel();

  return (
    <Group align="flex-end" gap="sm" wrap="wrap">
      <MultiSelect
        label={t('records.filters.symbol')}
        data={symbolOptions}
        value={draft.symbol}
        onChange={(symbol) => onDraftChange({ ...draft, symbol })}
        clearable
        w={220}
      />
      <MultiSelect
        label={t('records.filters.regime')}
        data={WICK_REGIMES.map((v) => ({ value: v, label: label('regime', v) }))}
        value={draft.regime}
        onChange={(regime) => onDraftChange({ ...draft, regime: regime as WickRegime[] })}
        clearable
        w={220}
      />
      <MultiSelect
        label={t('records.filters.outcome')}
        data={WICK_OUTCOMES.map((v) => ({ value: v, label: label('outcome', v) }))}
        value={draft.outcome}
        onChange={(outcome) => onDraftChange({ ...draft, outcome: outcome as WickOutcome[] })}
        clearable
        w={220}
      />
      <TextInput
        type="date"
        label={t('records.filters.from')}
        value={draft.from}
        max={draft.to || undefined}
        onChange={(e) => onDraftChange({ ...draft, from: e.currentTarget.value })}
      />
      <TextInput
        type="date"
        label={t('records.filters.to')}
        value={draft.to}
        min={draft.from || undefined}
        onChange={(e) => onDraftChange({ ...draft, to: e.currentTarget.value })}
      />
      <Select
        label={t('records.filters.mode')}
        data={[
          { value: 'all', label: t('records.filters.modeAll') },
          ...MODES.map((m) => ({ value: m, label: label('mode', m) })),
        ]}
        value={mode}
        onChange={(v) => v && onModeChange(v as ModeChoice)}
        allowDeselect={false}
        w={150}
      />
    </Group>
  );
}
