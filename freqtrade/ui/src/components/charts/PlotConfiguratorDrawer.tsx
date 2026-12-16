import { useEffect, useMemo, useState } from 'react';
import {
  Accordion,
  ActionIcon,
  Alert,
  Badge,
  Button,
  Divider,
  Drawer,
  Group,
  Select,
  Stack,
  Text,
  Textarea,
  TextInput,
} from '@mantine/core';
import { IconPlus, IconTrash } from '@tabler/icons-react';
import { useTranslation } from 'react-i18next';
import type { IndicatorPlotConfig, PlotConfig } from '@/core/api/types';
import { useUiStore } from '@/store/uiStore';

const STANDARD_SERIES_COLORS = [
  'cyan',
  'orange',
  'yellow',
  'violet',
  'pink',
  'lime',
  'teal',
  'blue',
  'red',
  'green',
];

export interface PlotConfiguratorDrawerProps {
  opened: boolean;
  onClose: () => void;
  plotConfig: PlotConfig;
  allColumns: string[];
  onApply: (nextConfig: PlotConfig) => void;
  onResetFromStrategy?: () => void;
}

function getColorOptions(currentColor?: string): string[] {
  if (currentColor && !STANDARD_SERIES_COLORS.includes(currentColor)) {
    return [...STANDARD_SERIES_COLORS, currentColor];
  }
  return STANDARD_SERIES_COLORS;
}

export function PlotConfiguratorDrawer({
  opened,
  onClose,
  plotConfig,
  allColumns,
  onApply,
  onResetFromStrategy,
}: PlotConfiguratorDrawerProps) {
  const { t } = useTranslation('common');
  const customPlotConfigs = useUiStore((s) => s.customPlotConfigs);
  const savePlotConfig = useUiStore((s) => s.savePlotConfig);

  const [draft, setDraft] = useState<PlotConfig>(plotConfig);
  const [newMainCol, setNewMainCol] = useState<string | null>(null);
  const [newSubplotName, setNewSubplotName] = useState('');
  const [subplotColDraft, setSubplotColDraft] = useState<Record<string, string | null>>({});
  const [presetName, setPresetName] = useState('');
  const [jsonText, setJsonText] = useState('');
  const [jsonError, setJsonError] = useState<string | null>(null);

  useEffect(() => {
    if (opened) {
      setDraft({
        main_plot: { ...(plotConfig.main_plot ?? {}) },
        subplots: Object.fromEntries(
          Object.entries(plotConfig.subplots ?? {}).map(([k, v]) => [k, { ...v }]),
        ),
      });
      setJsonText(JSON.stringify(plotConfig, null, 2));
      setJsonError(null);
    }
  }, [opened, plotConfig]);

  const indicatorColumns = useMemo(
    () =>
      allColumns.filter(
        (c) =>
          !['date', 'open', 'high', 'low', 'close', 'volume'].includes(c) &&
          !c.startsWith('__') &&
          !(c.startsWith('_') && c.endsWith('_signal_close')),
      ),
    [allColumns],
  );

  const updateMainIndicator = (col: string, patch: Partial<IndicatorPlotConfig>) => {
    setDraft((prev) => ({
      ...prev,
      main_plot: {
        ...prev.main_plot,
        [col]: { ...(prev.main_plot[col] ?? {}), ...patch },
      },
    }));
  };

  const removeMainIndicator = (col: string) => {
    setDraft((prev) => {
      const next = { ...prev.main_plot };
      delete next[col];
      return { ...prev, main_plot: next };
    });
  };

  const handleAddMain = () => {
    if (!newMainCol) {
      return;
    }
    updateMainIndicator(newMainCol, { type: 'line', color: 'cyan' });
    setNewMainCol(null);
  };

  const handleAddSubplot = () => {
    const trimmed = newSubplotName.trim();
    if (!trimmed || draft.subplots[trimmed]) {
      return;
    }
    setDraft((prev) => ({
      ...prev,
      subplots: { ...prev.subplots, [trimmed]: {} },
    }));
    setNewSubplotName('');
  };

  const removeSubplot = (name: string) => {
    setDraft((prev) => {
      const next = { ...prev.subplots };
      delete next[name];
      return { ...prev, subplots: next };
    });
  };

  const addSubplotIndicator = (subplotName: string) => {
    const col = subplotColDraft[subplotName];
    if (!col) {
      return;
    }
    setDraft((prev) => ({
      ...prev,
      subplots: {
        ...prev.subplots,
        [subplotName]: {
          ...(prev.subplots[subplotName] ?? {}),
          [col]: { type: 'line', color: 'orange' },
        },
      },
    }));
    setSubplotColDraft((prev) => ({ ...prev, [subplotName]: null }));
  };

  const updateSubplotIndicator = (
    subplotName: string,
    col: string,
    patch: Partial<IndicatorPlotConfig>,
  ) => {
    setDraft((prev) => ({
      ...prev,
      subplots: {
        ...prev.subplots,
        [subplotName]: {
          ...(prev.subplots[subplotName] ?? {}),
          [col]: { ...(prev.subplots[subplotName]?.[col] ?? {}), ...patch },
        },
      },
    }));
  };

  const removeSubplotIndicator = (subplotName: string, col: string) => {
    setDraft((prev) => {
      const sub = { ...(prev.subplots[subplotName] ?? {}) };
      delete sub[col];
      return {
        ...prev,
        subplots: { ...prev.subplots, [subplotName]: sub },
      };
    });
  };

  const handleImportJson = () => {
    try {
      const parsed = JSON.parse(jsonText) as Partial<PlotConfig>;
      setDraft({
        main_plot: parsed.main_plot ?? {},
        subplots: parsed.subplots ?? {},
      });
      setJsonError(null);
    } catch (err) {
      setJsonError(err instanceof Error ? err.message : 'Invalid JSON');
    }
  };

  const handleApply = () => {
    onApply(draft);
    onClose();
  };

  return (
    <Drawer
      opened={opened}
      onClose={onClose}
      position="right"
      size="lg"
      title={t('chart.plotConfigTitle')}
    >
      <Stack gap="md">
        <Group align="flex-end" wrap="wrap">
          <Select
            label={t('chart.mainPlot')}
            placeholder={t('chart.column')}
            data={indicatorColumns}
            value={newMainCol}
            onChange={setNewMainCol}
            searchable
            clearable
            flex={1}
            miw={180}
          />
          <Button leftSection={<IconPlus size={14} />} onClick={handleAddMain} disabled={!newMainCol}>
            {t('chart.addIndicator')}
          </Button>
        </Group>

        <Stack gap="xs">
          {Object.entries(draft.main_plot).map(([col, cfg]) => (
            <Group key={col} gap="xs" align="flex-end" wrap="wrap">
              <Badge variant="light" size="lg">
                {col}
              </Badge>
              <Select
                size="xs"
                w={100}
                label={t('chart.seriesType')}
                data={['line', 'bar', 'scatter']}
                value={cfg.type ?? 'line'}
                onChange={(v) =>
                  updateMainIndicator(col, {
                    type: (v as IndicatorPlotConfig['type']) ?? 'line',
                  })
                }
              />
              <Select
                size="xs"
                w={110}
                label={t('chart.color')}
                data={getColorOptions(cfg.color)}
                value={cfg.color ?? null}
                clearable
                onChange={(v) => updateMainIndicator(col, { color: v ?? undefined })}
              />
              <Select
                size="xs"
                w={140}
                label={t('chart.fillTo')}
                data={indicatorColumns}
                value={cfg.fill_to ?? null}
                searchable
                clearable
                onChange={(v) => updateMainIndicator(col, { fill_to: v ?? undefined })}
              />
              <ActionIcon
                color="red"
                variant="subtle"
                onClick={() => removeMainIndicator(col)}
                aria-label={t('app.delete')}
              >
                <IconTrash size={15} />
              </ActionIcon>
            </Group>
          ))}
        </Stack>

        <Divider label={t('chart.subplots')} />

        <Group align="flex-end" wrap="wrap">
          <TextInput
            label={t('chart.subplotName')}
            placeholder="RSI / MACD"
            value={newSubplotName}
            onChange={(e) => setNewSubplotName(e.currentTarget.value)}
            flex={1}
            miw={180}
          />
          <Button
            leftSection={<IconPlus size={14} />}
            onClick={handleAddSubplot}
            disabled={!newSubplotName.trim()}
          >
            {t('chart.addSubplot')}
          </Button>
        </Group>

        <Accordion variant="separated" multiple>
          {Object.entries(draft.subplots).map(([subName, indicators]) => (
            <Accordion.Item key={subName} value={subName}>
              <Accordion.Control>
                <Group justify="space-between" pr="xs">
                  <Text size="sm" fw={600}>
                    {subName}
                  </Text>
                  <Badge size="xs" variant="light">
                    {Object.keys(indicators).length}
                  </Badge>
                </Group>
              </Accordion.Control>
              <Accordion.Panel>
                <Stack gap="xs">
                  <Group align="flex-end" wrap="wrap">
                    <Select
                      size="xs"
                      placeholder={t('chart.column')}
                      data={indicatorColumns}
                      value={subplotColDraft[subName] ?? null}
                      onChange={(v) =>
                        setSubplotColDraft((prev) => ({ ...prev, [subName]: v }))
                      }
                      searchable
                      clearable
                      flex={1}
                    />
                    <Button
                      size="xs"
                      variant="light"
                      onClick={() => addSubplotIndicator(subName)}
                      disabled={!subplotColDraft[subName]}
                    >
                      {t('chart.addIndicator')}
                    </Button>
                    <Button
                      size="xs"
                      color="red"
                      variant="subtle"
                      onClick={() => removeSubplot(subName)}
                    >
                      {t('app.delete')}
                    </Button>
                  </Group>

                  {Object.entries(indicators).map(([col, cfg]) => (
                    <Group key={col} gap="xs" align="flex-end" wrap="wrap">
                      <Badge variant="outline">{col}</Badge>
                      <Select
                        size="xs"
                        w={95}
                        data={['line', 'bar', 'scatter']}
                        value={cfg.type ?? 'line'}
                        onChange={(v) =>
                          updateSubplotIndicator(subName, col, {
                            type: (v as IndicatorPlotConfig['type']) ?? 'line',
                          })
                        }
                      />
                      <Select
                        size="xs"
                        w={105}
                        data={getColorOptions(cfg.color)}
                        value={cfg.color ?? null}
                        clearable
                        onChange={(v) =>
                          updateSubplotIndicator(subName, col, { color: v ?? undefined })
                        }
                      />
                      <Select
                        size="xs"
                        w={130}
                        placeholder={t('chart.fillTo')}
                        data={indicatorColumns}
                        value={cfg.fill_to ?? null}
                        searchable
                        clearable
                        onChange={(v) =>
                          updateSubplotIndicator(subName, col, { fill_to: v ?? undefined })
                        }
                      />
                      <ActionIcon
                        color="red"
                        variant="subtle"
                        onClick={() => removeSubplotIndicator(subName, col)}
                        aria-label={t('app.delete')}
                      >
                        <IconTrash size={14} />
                      </ActionIcon>
                    </Group>
                  ))}
                </Stack>
              </Accordion.Panel>
            </Accordion.Item>
          ))}
        </Accordion>

        <Divider />

        <Accordion variant="default">
          <Accordion.Item value="json">
            <Accordion.Control>{t('chart.importJson')} / {t('chart.exportJson')}</Accordion.Control>
            <Accordion.Panel>
              <Stack gap="xs">
                <Group align="flex-end">
                  <TextInput
                    size="xs"
                    placeholder="Preset name"
                    value={presetName}
                    onChange={(e) => setPresetName(e.currentTarget.value)}
                    flex={1}
                  />
                  <Button
                    size="xs"
                    variant="light"
                    disabled={!presetName.trim()}
                    onClick={() => {
                      savePlotConfig(presetName.trim(), draft);
                      setPresetName('');
                    }}
                  >
                    {t('app.save')}
                  </Button>
                  {Object.keys(customPlotConfigs).length > 0 ? (
                    <Select
                      size="xs"
                      placeholder="Load preset"
                      data={Object.keys(customPlotConfigs)}
                      onChange={(name) => {
                        if (name && customPlotConfigs[name]) {
                          setDraft(customPlotConfigs[name]);
                          setJsonText(JSON.stringify(customPlotConfigs[name], null, 2));
                        }
                      }}
                    />
                  ) : null}
                </Group>
                <Textarea
                  autosize
                  minRows={5}
                  maxRows={12}
                  ff="monospace"
                  value={jsonText}
                  onChange={(e) => setJsonText(e.currentTarget.value)}
                />
                {jsonError ? (
                  <Alert color="red" variant="light">
                    {jsonError}
                  </Alert>
                ) : null}
                <Group justify="flex-end">
                  <Button
                    size="xs"
                    variant="default"
                    onClick={() => setJsonText(JSON.stringify(draft, null, 2))}
                  >
                    {t('chart.exportJson')}
                  </Button>
                  <Button size="xs" variant="light" onClick={handleImportJson}>
                    {t('chart.importJson')}
                  </Button>
                </Group>
              </Stack>
            </Accordion.Panel>
          </Accordion.Item>
        </Accordion>

        <Group justify="flex-end">
          {onResetFromStrategy ? (
            <Button
              variant="subtle"
              color="gray"
              onClick={() => {
                onResetFromStrategy();
                onClose();
              }}
            >
              {t('chart.resetFromStrategy')}
            </Button>
          ) : null}
          <Button variant="default" onClick={onClose}>
            {t('app.cancel')}
          </Button>
          <Button onClick={handleApply}>{t('chart.apply')}</Button>
        </Group>
      </Stack>
    </Drawer>
  );
}
